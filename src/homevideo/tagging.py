"""Write what we know about a clip into the clip file itself.

Photo libraries (Immich, Apple Photos, Synology Photos, Plex) sort and label
videos by the tags inside the file, not by a sidecar. ``homevideo tag TAPE_DIR``
copies each clip's date, title and description from ``clips.json`` into its
MP4/MOV tags. Video and audio are stream-copied, never re-encoded, and a clip
whose tags are already current is left alone.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from .probe import require_tool


def clip_tags(clip: dict, source_name: str) -> dict[str, str]:
    """Container tags for one clip, from its clips.json entry."""
    stem = Path(source_name).stem
    where = f"tape {stem} clip {clip['index']}"
    tags = {
        "title": f"{clip['title']} ({where})" if clip.get("title") else f"{stem} clip {clip['index']}",
        "comment": f"From {source_name} at {clip['start_timecode']}-{clip['end_timecode']}",
    }
    described = clip.get("description") or ""
    if clip.get("people"):
        described = (described + " People: " + ", ".join(clip["people"]) + ".").strip()
    if described:
        tags["description"] = described
    recorded = clip.get("recorded_at")
    if recorded:
        if clip.get("recorded_at_source") == "on-screen-inherited":
            tags["comment"] += ". Date is approximate: carried over from an earlier clip"
        # A bare date gets noon, so no time zone shift can move it to another day.
        tags["creation_time"] = recorded if "T" in recorded else f"{recorded}T12:00:00"
    return tags


def withdrawn_tags(previous: dict | None, tags: dict[str, str],
                   source_created: str | None) -> dict[str, str]:
    """Tags the file still carries from an earlier run that ``tags`` no longer sets.

    ffmpeg copies the file's existing tags along, so a tag that is merely left
    out stays in the file. A withdrawn date goes back to what an undated clip
    carries, the tape file's own creation time; anything else is emptied, which
    removes it.
    """
    gone = {key: "" for key in (previous or {}) if key not in tags}
    if "creation_time" in gone and source_created:
        gone["creation_time"] = source_created
    return gone


def retag_file(path: Path, tags: dict[str, str], work_dir: Path | None = None,
               withdrawn: dict[str, str] | None = None) -> None:
    """Rewrite ``path`` with ``tags``, copying the streams untouched.

    ``withdrawn`` holds tags to take back out of the file (see ``withdrawn_tags``).
    """
    ffmpeg = require_tool("ffmpeg")
    part_name = path.stem + ".tag" + path.suffix
    local = (work_dir or path.parent) / part_name
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-i", str(path),
           "-map", "0", "-map", "-0:d", "-c", "copy", "-map_metadata", "0",
           "-movflags", "+faststart"]
    for key, value in {**(withdrawn or {}), **tags}.items():
        cmd += ["-metadata", f"{key}={value}"]
    cmd.append(str(local))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        local.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed on {path.name}: {result.stderr.strip()}")
    if work_dir is None:
        os.replace(local, path)
        return
    remote_part = path.with_name(part_name)
    try:
        shutil.copyfile(local, remote_part)
        os.replace(remote_part, path)
    except OSError:
        remote_part.unlink(missing_ok=True)
        raise
    finally:
        local.unlink(missing_ok=True)


def tag_tape(tape_dir: Path) -> tuple[int, int]:
    """Bring every clip file of one tape up to date. Returns (retagged, total)."""
    manifest_path = tape_dir / "clips.json"
    manifest = json.loads(manifest_path.read_text())
    clip_dir = Path(manifest.get("clips_dir") or tape_dir)
    work_dir = None
    if clip_dir.resolve() != tape_dir.resolve():
        work_dir = tape_dir / ".work"
        work_dir.mkdir(exist_ok=True)
    source_name = manifest["source"]["file"]
    source_created = manifest["source"].get("creation_time")
    retagged = total = 0
    for clip in manifest["clips"]:
        if not clip.get("file") or not (clip_dir / clip["file"]).exists():
            continue
        total += 1
        tags = clip_tags(clip, source_name)
        if clip.get("embedded_tags") == tags:
            continue
        withdrawn = withdrawn_tags(clip.get("embedded_tags"), tags, source_created)
        retag_file(clip_dir / clip["file"], tags, work_dir, withdrawn)
        clip["embedded_tags"] = tags
        retagged += 1
    if retagged:
        # Re-read before saving: another step may have updated other fields.
        latest = json.loads(manifest_path.read_text())
        done = {c["index"]: c.get("embedded_tags") for c in manifest["clips"]}
        for clip in latest["clips"]:
            if done.get(clip["index"]):
                clip["embedded_tags"] = done[clip["index"]]
        tmp = tape_dir / "clips.json.part"
        tmp.write_text(json.dumps(latest, indent=2) + "\n")
        tmp.replace(manifest_path)
    if clip_dir.resolve() != tape_dir.resolve() and clip_dir.is_dir():
        sync_sidecars(tape_dir, clip_dir)
    return retagged, total


def sync_sidecars(tape_dir: Path, clip_dir: Path) -> list[str]:
    """Copy clips.json and clips.csv beside the clips when the copies there differ.

    Other steps (dates, events, people) change the sidecars without changing
    any clip's tags, so this runs on every ``tag``, not only after a retag.
    """
    copied = []
    for name in ("clips.json", "clips.csv"):
        source, target = tape_dir / name, clip_dir / name
        if not source.exists():
            continue
        if target.exists() and target.read_bytes() == source.read_bytes():
            continue
        part = clip_dir / (name + ".part")
        shutil.copyfile(source, part)
        part.replace(target)
        copied.append(name)
    return copied
