"""Cut a tape's videos somewhere else: the changes ``homevideo move-clips`` makes that are
no whole clip (``clipmoves``), asked for on the family site's page of a whole tape.

Two kinds, each about one moment of the tape (``at``, in seconds):

    {"kind": "edge",  "tape", "scene", "other", "at"}
        the video ``scene`` ends there and the next one on the tape, ``other``, starts there
    {"kind": "split", "tape", "scene", "other", "at", "side", "title", "blank"}
        the part of ``scene`` after ``at`` (``side: "before"``: before it) becomes a video of
        its own with the new number ``other``. ``blank``: a part to leave out of every video,
        which the site hides like other footage with nothing on it

A moment inside a clip cuts that clip in two: both halves are encoded from the tape's own
file, which is only ever read, with the settings the clip was made with, and joined to the
clips around them like any other. The clip's old file is kept and listed
(``replaced_clip_files`` in clips.json). Every video of a tape still covers its own stretch
of it and all of them together the whole tape, so nothing is lost by a cut and any of it can
be cut otherwise later.
"""

from __future__ import annotations

import copy
import re
import math
import shutil
import subprocess
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

from .events import scene_numbers, validate
from .site.library import used_part
from .stills import grab_frame, keyframe_times

SNAP = 0.1  # a cut this close to one that is there already is that one
SHORTEST = 0.5  # seconds: no video shorter than this comes of a cut (the site, which asks
SLIVER = 0.05  # `plan` too, wants a little more: SNAP can go the other way once another change
                    # is taken back), but a part left out of every video may be a stray moment
KINDS = ("edge", "split")


class Refused(RuntimeError):
    """This change can't be made (any more), and why."""


def is_recut(item: dict) -> bool:
    return item.get("kind") in KINDS


# ---- working it out (nothing is written) ------------------------------------------

def _frame(at: float, fps: float | None) -> float:
    """``at`` moved to just between two frames, so each lands in one half for certain."""
    if not fps:
        return round(at, 3)
    fps = _rate(fps)
    return round((round(at * fps) - 0.5) / fps, 3)


def _rate(fps: float) -> float:
    # (A file's own average is a hair off the real rate, half a frame by the end of a tape.)
    return next((r for r in (30000 / 1001, 25.0, 30.0, 24000 / 1001) if abs(r - fps) < 0.004), fps)


def _on_frames(start: float, end: float, fps: float | None) -> tuple[float, float]:
    """What to ask ffmpeg for to get every frame of a half once: from just before its first
    frame (from half a frame before, it shows that one twice) to well before the frame after
    its last (asked for the very time of that one, it is there or not by rounding)."""
    if not fps:
        return start, end
    fps = _rate(fps)
    return max(0.0, math.ceil(start * fps - 0.1) / fps - 0.002), end - 0.25 / fps


def _timecode(seconds: float) -> str:
    from .scenes import _timecode as written
    return written(seconds)


def _later(stamp, seconds: float):
    """A recording time as it was ``seconds`` later (a bare date stays)."""
    if not stamp or "T" not in str(stamp):
        return stamp
    try:
        return (datetime.fromisoformat(stamp) + timedelta(seconds=int(seconds))).isoformat()
    except ValueError:
        return stamp


def still_times(clip: dict) -> list[float]:
    """Where each of a clip's stills was taken, in seconds from its start: said by the clip
    itself after a cut, else spread evenly (``stills.keyframe_times``)."""
    if clip.get("keyframe_times") is not None:
        return [float(t) for t in clip["keyframe_times"]]
    start = float(clip.get("start", 0))
    end = float(clip["end"]) if "end" in clip else start + float(clip.get("duration") or 0)
    return [t - start for t in keyframe_times(start, end)]


def halve(clip: dict, at: float, stem: str) -> tuple[dict, dict]:
    """The two clips ``clip`` becomes when it is cut at ``at`` (seconds on the tape). What
    is known about it goes to both; its stills to the half each was taken in."""
    start, end, into = float(clip["start"]), float(clip["end"]), at - float(clip["start"])
    head, tail = used_part(clip)
    if not head < into < tail:
        raise Refused("that part of the tape is left out of the video")
    suffix = Path(clip["file"]).suffix
    stills = list(zip(clip.get("keyframes") or [], still_times(clip)))
    out = []
    for lo, hi in ((start, at), (at, end)):
        half = copy.deepcopy(clip)
        half.pop("embedded_tags", None)
        half.pop("keep", None)
        offset = lo - start
        mine = [(k, t - offset) for k, t in stills if lo <= start + t < hi]
        half.update(
            file=f"{stem}_cut{round(lo * 1000):08d}-{round(hi * 1000):08d}{suffix}",
            start=round(lo, 3), end=round(hi, 3), duration=round(hi - lo, 3),
            start_timecode=_timecode(lo), end_timecode=_timecode(hi),
            keyframes=[k for k, _ in mine], keyframe_times=[round(t, 3) for _, t in mine])
        if offset:
            for key in ("recorded_at", "dv_timestamp"):
                if key in half and (key == "dv_timestamp"
                                    or half.get("recorded_at_source") == "dv-timestamp"):
                    half[key] = _later(half[key], offset)
        out.append(half)
    keep = clip.get("keep") or {}
    if keep.get("from") is not None:
        out[0]["keep"] = {"from": keep["from"]}
    if keep.get("to") is not None:
        out[1]["keep"] = {"to": round(keep["to"] - into, 6)}
    return out[0], out[1]


def _seconds(clips: list[dict], event: dict) -> float:
    return sum(b - a for a, b in map(used_part, clips[event["first_clip"] - 1:event["last_clip"]]))


def _shifted(first: int, last: int, cut: int) -> tuple[int, int]:
    """A run of clips once clip ``cut`` has become two (both stay in its run)."""
    return first + (first > cut), last + (last >= cut)


def plan(doc: dict, manifest: dict, item: dict, shortest: float = SHORTEST,
         sliver: float = SLIVER) -> tuple[str, dict | None]:
    """What a change comes to: ("ok" | "done" | why not, and for "ok" the tape's events
    and manifest as they will be, which clip is cut in two and its halves)."""
    try:
        return _plan(doc, manifest, item, shortest, sliver)
    except Refused as why:
        return str(why), None


def _plan(doc: dict, manifest: dict, item: dict, shortest: float, sliver: float) -> tuple[str, dict | None]:
    doc, manifest = copy.deepcopy(doc), copy.deepcopy(manifest)
    events, clips = doc["events"], manifest["clips"]
    if (manifest.get("settings") or {}).get("compilation"):
        raise Refused("this video was not cut from a tape")
    numbers = scene_numbers(events)
    for event, number in zip(events, numbers):  # (a new one must not renumber the rest)
        event["scene"] = number
    where = {n: i for i, n in enumerate(numbers)}
    at, scene, other = float(item["at"]), int(item["scene"]), int(item["other"])
    if scene not in where:
        raise Refused("that event is gone")
    i = where[scene]
    if item["kind"] == "edge":
        if other not in where:
            raise Refused("the event next to it is gone")
        if where[other] != i + 1:
            raise Refused("the two events are not next to each other any more")
        run = [events[i], events[i + 1]]
    else:
        if other in where:
            return "done", None
        if other < 1:
            raise Refused("a new event needs a number from 1")
        run = [events[i]]
    before = {e["scene"]: (e["first_clip"], e["last_clip"]) for e in events}

    # The clip whose start is the cut: there already, or the second half of one cut in two.
    first, last = run[0]["first_clip"], run[-1]["last_clip"]
    cut = halves = None
    starts = {n: float(clips[n - 1]["start"]) for n in range(first + 1, last + 1)}
    near = min(starts, key=lambda n: abs(starts[n] - at), default=None)
    if near is not None and abs(starts[near] - at) <= SNAP:
        edge = near
    else:
        inside = [n for n in range(first, last + 1)
                  if float(clips[n - 1]["start"]) < at < float(clips[n - 1]["end"])]
        if not inside:
            raise Refused("that moment is not in the video any more")
        cut = inside[0]
        whole = clips[cut - 1]
        halves = halve(whole, _frame(at, (manifest.get("source") or {}).get("fps")),
                       Path(manifest["source"]["file"]).stem)
        # (No file is ever deleted here: the old one is listed, its removal is the owner's.)
        manifest["replaced_clip_files"] = [
            *(manifest.get("replaced_clip_files") or []), whole["file"]]
        clips[cut - 1:cut] = list(halves)
        edge = cut + 1
        for n, clip in enumerate(clips, start=1):
            clip["index"] = n
        for event in events:
            event["first_clip"], event["last_clip"] = _shifted(
                event["first_clip"], event["last_clip"], cut)
        for record in manifest.get("scenes") or []:  # (the videos as they are until joined again)
            if record.get("first_clip") and record.get("last_clip"):
                a, b = record["first_clip"], record["last_clip"] = _shifted(
                    record["first_clip"], record["last_clip"], cut)
                if record.get("left_out"):
                    record["left_out"] = [{"clip": n, **clips[n - 1]["keep"]}
                                          for n in range(a, b + 1) if clips[n - 1].get("keep")]

    if item["kind"] == "edge":
        left, right = run
        if halves is None and right["first_clip"] == edge:
            return "done", None
        left["last_clip"], right["first_clip"] = edge - 1, edge
        touched = [left, right]
    else:
        old = run[0]
        new = copy.deepcopy(old)
        new["scene"] = other
        if item.get("title"):
            new["title"] = str(item["title"])
        if item.get("blank"):
            new = {"first_clip": 0, "last_clip": 0, "scene": other, "title": "Blank or noise",
                   "description": None, "setting": None, "location_guess": None,
                   "on_screen_date": None, "people_summary": None, "confidence": "high",
                   "left_out_of": scene}
        after = item.get("side") != "before"
        a, b = (old, new) if after else (new, old)
        a["first_clip"], a["last_clip"], b["first_clip"], b["last_clip"] = (
            old["first_clip"], edge - 1, edge, old["last_clip"])
        events.insert(i + 1 if after else i, new)
        touched = [old, new]
    for event in touched:
        least = sliver if item.get("blank") and event["scene"] == other else shortest
        if event["last_clip"] < event["first_clip"] or _seconds(clips, event) < least:
            raise Refused("that would leave a video with nothing in it")
    problems = validate(doc, len(clips))
    if problems:
        raise Refused("; ".join(problems))

    # A reviewed date belongs to the clips it was given for: it goes along with them.
    reviewed = manifest.get("reviewed_dates") or {}
    for event in events:
        entry = reviewed.get(str(event["scene"]))
        if entry and event["scene"] in before and entry.get("clips") == list(before[event["scene"]]):
            entry["clips"] = [event["first_clip"], event["last_clip"]]
            if item["kind"] == "split" and event["scene"] == scene and not item.get("blank"):
                reviewed[str(other)] = {**entry, "clips": [touched[1]["first_clip"],
                                                           touched[1]["last_clip"]]}
    return "ok", {"doc": doc, "manifest": manifest, "cut": cut, "halves": halves,
                  "whole": whole if cut else None,
                  "scenes": [e["scene"] for e in touched]}


# ---- cutting a clip in two ----------------------------------------------------------

# How hard x264 worked, as its own note in a file says it (subme), by the name of the preset.
PRESETS = {0: "ultrafast", 1: "superfast", 2: "veryfast", 4: "faster", 6: "fast", 7: "medium",
           8: "slow", 9: "slower", 10: "veryslow"}


def made_with(clip: Path) -> dict:
    """The quality settings a clip was encoded with, read from the note x264 leaves at the
    start of the picture: {"crf", "preset"} (what it doesn't say is left out)."""
    with clip.open("rb") as fh:
        found = re.search(rb"x264 - core [^\0]*? options: ([^\0]*)", fh.read(8 * 1024 * 1024))
    said = dict(re.findall(rb"(\w+)=([\d.]+)", found.group(1))) if found else {}
    out: dict = {}
    if b"crf" in said:
        out["crf"] = round(float(said[b"crf"]))
    if int(said.get(b"subme", b"-1")) in PRESETS:
        out["preset"] = PRESETS[int(said[b"subme"])]
    return out


def _joinable(path: Path) -> list:
    """What has to be the same for clips to be joined without encoding them again: the
    streams' settings and the decoder's set-up (which a joined file has only once)."""
    from .probe import require_tool
    from .scenes import _streams

    out = subprocess.run([require_tool("ffprobe"), "-v", "error", "-show_data_hash", "md5",
                          "-show_entries", "stream=codec_type,extradata_hash", "-of", "csv=p=0",
                          str(path)], capture_output=True, text=True, check=True).stdout
    return [_streams(path), sorted(line for line in out.splitlines()
                                   if line.startswith(("video", "audio")))]


def cut_halves(tape_dir: Path, planned: dict) -> None:
    """Make the files of a clip's two halves beside it, and a still for a half that has
    none. Raises ``Refused`` (having left nothing behind) when they would not join up."""
    from .batch import BatchOptions
    from .probe import probe
    from .split import cut_clip
    from .tagging import clip_tags

    manifest, halves, whole = planned["manifest"], planned["halves"], planned["whole"]
    if not halves:
        return
    source = Path(manifest["source"].get("path") or "")
    if not source.is_file():
        raise Refused(f"the tape's own file is not there ({source.name or 'no path'})")
    clip_dir = Path(manifest.get("clips_dir") or tape_dir)
    old = clip_dir / whole["file"]
    if not old.is_file():
        raise Refused(f"the clip's file is not there ({old.name})")
    info = probe(source)
    mode = (manifest.get("settings") or {}).get("mode") or "reencode"
    if mode == "copy" and not info.intra_only:
        raise Refused("this tape's clips can only be cut where they are cut already")
    settings = {"crf": BatchOptions.crf, "preset": BatchOptions.preset} | made_with(old)
    made: list[Path] = []
    work = Path(tempfile.mkdtemp(prefix="homevideo-recut-"))
    try:
        want = _joinable(old)
        for half in halves:
            dest = clip_dir / half["file"]
            tags = clip_tags(half, source.name)
            if not dest.exists():
                made.append(dest)
                cut_clip(source, dest, *_on_frames(half["start"], half["end"],
                                                   manifest["source"].get("fps")),
                         mode, metadata=tags,
                         join_mono_pair=mode == "reencode" and info.audio_channels == [1, 1],
                         work_dir=work, **settings)
            if _joinable(dest) != want:
                raise Refused("the new cut can't be joined to the clips around it: this "
                              "machine's ffmpeg writes other video settings than theirs")
            if abs(probe(dest).duration - half["duration"]) > 0.25:
                raise Refused(f"{dest.name} did not come out as long as it should")
            half["embedded_tags"] = tags
            if not half["keyframes"]:
                still = tape_dir / "keyframes" / f"{dest.stem}_1.jpg"
                still.parent.mkdir(exist_ok=True)
                if not still.exists():
                    grab_frame(source, half["start"] + half["duration"] / 2, still)
                half["keyframes"] = [f"keyframes/{still.name}"]
                half["keyframe_times"] = [round(half["duration"] / 2, 3)]
    except BaseException as exc:
        for path in made:
            path.unlink(missing_ok=True)
        if isinstance(exc, (RuntimeError, OSError, subprocess.SubprocessError)) \
                and not isinstance(exc, Refused):
            raise Refused(str(exc)) from exc
        raise
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ---- faces found on the videos ------------------------------------------------------

def _pieces(clips: list[dict], event: dict, padding: float) -> list[tuple[float, float, float]]:
    """A video as stretches of the tape: [(from, to on the tape, where that starts in it)].
    ``padding``: how much longer a joined file runs per clip than its picture."""
    out, at = [], 0.0
    for clip in clips[event["first_clip"] - 1:event["last_clip"]]:
        a, b = used_part(clip)
        out.append((float(clip["start"]) + a, float(clip["start"]) + b, at))
        at += b - a + padding
    return out


def face_rules(before: tuple[list, dict], after: tuple[list, dict],
               lengths: dict[int, float]) -> tuple[list[tuple], dict[int, float]]:
    """How times on the old videos become times on the new ones: [(old scene, from ms, to ms
    or None for the end, new scene, shift in ms)], leaving out what stays as it is, and the
    new videos' lengths. ``before`` and ``after``: (clips, {scene: event}); ``lengths``: the
    old videos' own, in seconds."""
    padding, new = {}, {}
    for scene, event in before[1].items():
        n = event["last_clip"] - event["first_clip"] + 1
        over = (lengths.get(scene, 0) - _seconds(before[0], event)) / n if lengths.get(scene) else 0
        padding[scene] = over if abs(over) < 0.5 else 0.0
    usual = max(padding.values(), key=abs, default=0.0)
    for scene, event in after[1].items():
        new[scene] = _pieces(after[0], event, padding.get(scene, usual))
    rules: list[list] = []
    for scene, event in before[1].items():
        mine = []
        for lo, hi, at in _pieces(before[0], event, padding[scene]):
            for other, pieces in new.items():
                for a, b, t in pieces:
                    x, y = max(lo, a), min(hi, b)
                    if y - x > 0.0005:
                        mine.append([scene, round((at + x - lo) * 1000), None, other,
                                     round((t + x - a - (at + x - lo)) * 1000)])
        mine.sort(key=lambda r: r[1])
        kept: list[list] = []
        for rule in mine:  # (one after the other that move alike are one)
            if kept and kept[-1][3] == rule[3] and abs(kept[-1][4] - rule[4]) <= 5:
                continue
            if kept:
                kept[-1][2] = rule[1]
            kept.append(rule)
        if kept:
            kept[0][1] = 0
        rules += [r for r in kept if not (r[3] == scene and abs(r[4]) <= 5)]
    ends = {scene: round((pieces[-1][2] + pieces[-1][1] - pieces[-1][0]
                          + padding.get(scene, usual)) * 1000) for scene, pieces in new.items()}
    return [tuple(r) for r in rules], ends


def describe(move: dict) -> str:
    """One of these changes in words, for the report of ``move-clips``."""
    if move["kind"] == "edge":
        return f"scene {move.get('scene')} ends and {move.get('other')} starts at {move.get('at')} s"
    return (f"scene {move.get('other')} is what lies {move.get('side') or 'after'} {move.get('at')} s"
            f" in scene {move.get('scene')}")
