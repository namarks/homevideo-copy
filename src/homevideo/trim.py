"""Leave a stray fragment out of a scene: ``homevideo trim TAPE_DIR --clip N``.

A tape that was recorded over can keep a second or so of the older recording
at a seam. The splitter folds anything shorter than the minimum clip length
into a neighbour, so such a fragment ends up at the start or end of a clip of
something else entirely, and a scene opens with a flash of unrelated footage.

This step does not touch the clip file: nothing is cut out of the archive. It
records on the clip which part belongs to it (``keep``: ``from`` and ``to``,
seconds into the clip file, with a ``reason``), and ``homevideo scenes`` then
joins only that part into the scene video, still by stream copy.

Stream copy can only start on a keyframe, so ``--from`` must fall on one (it
is snapped to a keyframe within a frame of the time given, and refused
otherwise: that fragment would need a re-encode). The end needs no keyframe.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .batch import save_manifest
from .probe import require_tool


def video_packets(path: Path) -> list[tuple[float, float, bool]]:
    """(pts, dts, is keyframe) of every video packet, in decode order."""
    ffprobe = require_tool("ffprobe")
    out = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_entries",
         "packet=pts_time,dts_time,flags", "-of", "json", str(path)],
        capture_output=True, text=True, check=True).stdout
    packets = []
    for p in json.loads(out).get("packets") or []:
        if p.get("pts_time") is None:
            continue
        pts = float(p["pts_time"])
        dts = float(p["dts_time"]) if p.get("dts_time") is not None else pts
        packets.append((pts, dts, "K" in (p.get("flags") or "")))
    return packets


def frame_seconds(packets: list[tuple[float, float, bool]]) -> float:
    times = sorted(p[0] for p in packets)
    gaps = [b - a for a, b in zip(times, times[1:]) if b > a]
    return min(gaps) if gaps else 1 / 30


def keyframe_near(packets: list[tuple[float, float, bool]], when: float) -> float | None:
    """The keyframe within a frame of ``when``, or None."""
    keys = [pts for pts, _, key in packets if key]
    if not keys:
        return None
    nearest = min(keys, key=lambda k: abs(k - when))
    return nearest if abs(nearest - when) <= frame_seconds(packets) else None


def out_point(packets: list[tuple[float, float, bool]], until: float) -> float | None:
    """Where to stop reading so that no frame shown at or after ``until`` is kept.

    ffmpeg ends a file at a decoding time, and frames are stored out of
    display order, so the stop is the decoding time of the first stored frame
    that is shown at or after ``until`` (less half a frame). A frame or two
    shown just before ``until`` but stored later goes too. None when nothing
    is shown that late.
    """
    half = frame_seconds(packets) / 2
    late = [dts for pts, dts, _ in packets if pts >= until - half]
    # Half a frame early: ffmpeg still keeps a frame stored exactly at the stop.
    return min(late) - half if late else None


def run(tape_dir: Path, clip: int, start: float | None, end: float | None,
        reason: str | None, clear: bool = False, dry_run: bool = False) -> int:
    manifest_path = tape_dir / "clips.json"
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError) as exc:
        print(f"error: {manifest_path}: {exc}", flush=True)
        return 2
    records = [c for c in manifest.get("clips") or [] if c.get("index") == clip]
    if not records or not records[0].get("file"):
        print(f"error: no clip {clip} with a file in {manifest_path}", flush=True)
        return 2
    record = records[0]
    if clear:
        if start is not None or end is not None:
            print("error: --clear takes no --from or --to", flush=True)
            return 2
        had = record.pop("keep", None)
        print(f"[{record['file']}] {'whole clip kept again' if had else 'nothing to clear'}"
              + (" (dry run)" if dry_run else ""), flush=True)
        if had and not dry_run:
            save_manifest(tape_dir, manifest)
        return 0
    if start is None and end is None:
        print("error: give --from, --to or --clear", flush=True)
        return 2
    if not (reason or "").strip():
        print("error: --reason is required (what the left-out part is)", flush=True)
        return 2
    path = Path(manifest.get("clips_dir") or tape_dir) / record["file"]
    try:
        packets = video_packets(path)
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"error: cannot read {path}: {exc}", flush=True)
        return 2
    if not packets:
        print(f"error: {path} has no video packets", flush=True)
        return 2
    first, last = min(p[0] for p in packets), max(p[0] for p in packets)
    keep: dict = {}
    if start is not None:
        key = keyframe_near(packets, start)
        if key is None:
            print(f"error: {record['file']} has no keyframe at {start:.3f} s, so a stream "
                  "copy cannot start there; leaving this part out needs a re-encode",
                  flush=True)
            return 2
        if key > first:
            keep["from"] = round(key, 6)
    if end is not None:
        if not first < end <= last or (keep.get("from") is not None and end <= keep["from"]):
            print(f"error: --to {end:.3f} is not inside the kept part of {record['file']} "
                  f"({first:.3f} to {last:.3f} s)", flush=True)
            return 2
        keep["to"] = round(end, 6)
    if not keep:
        print(f"[{record['file']}] nothing to leave out", flush=True)
        return 0
    keep["reason"] = reason.strip()
    span = f"{keep.get('from', first):.3f} to {keep.get('to', last):.3f} s"
    print(f"[{record['file']}] scenes will use {span} of the clip; the file itself is "
          "untouched" + (" (dry run)" if dry_run else ""), flush=True)
    if not dry_run and record.get("keep") != keep:
        record["keep"] = keep
        save_manifest(tape_dir, manifest)
    return 0
