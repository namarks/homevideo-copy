"""Run the whole archive: ``homevideo batch TAPES_DIR -o OUT``.

Two stages, both safe to stop and start again:

  index  Per tape: find the cuts, write ``clips.json``/``clips.csv``, grab still
         frames of every clip, read DV recording timestamps, and lay the stills
         out on contact sheets. Nothing here cuts video.
  clips  Per tape: cut every clip listed in ``clips.json`` that is not on disk
         yet.

Source tapes are only ever opened for reading, and the output folder must be
outside the folder that holds them.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

from .detect import Scene, detect_scenes, merge_short_scenes
from .dvmeta import recording_time_at
from .probe import ProbeResult, probe
from .split import clip_extension, cut_clip
from .stills import contact_sheets, grab_frame, keyframe_times
from .tagging import clip_tags

VIDEO_EXTENSIONS = {".mov", ".dv", ".dif", ".avi", ".mp4", ".mkv", ".mpg", ".m2t", ".mts"}
STAGES = ("index", "clips")


@dataclass
class BatchOptions:
    out: Path
    mode: str = "reencode"
    threshold: float = 27.0
    min_clip_seconds: float = 2.0
    crf: int = 18
    preset: str = "medium"
    jobs: int = 2
    stages: tuple[str, ...] = STAGES
    # Where clip files go, when not beside the sidecars in ``out``: for example
    # a network share, while cut lists and stills stay on the local disk.
    clips_out: Path | None = None
    # In the clips stage, pass over tapes whose index is not finished yet
    # instead of counting them as failures (for running beside an index run).
    skip_unindexed: bool = False


def log(message: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {message}", flush=True)


def expand_inputs(inputs: list[Path]) -> list[Path]:
    """Files as given; a folder becomes the video files directly inside it."""
    tapes: list[Path] = []
    for item in inputs:
        if item.is_dir():
            tapes += sorted(
                p for p in item.iterdir()
                if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS
                and not p.name.startswith(".")
            )
        else:
            tapes.append(item)
    return tapes


def check_out_root(out: Path, tapes: list[Path]) -> None:
    """The raw tapes are read-only: never write beside or below them."""
    out = out.resolve()
    for tape in tapes:
        folder = tape.resolve().parent
        if out == folder or folder in out.parents:
            raise RuntimeError(
                f"output folder {out} is inside the tape folder {folder}; "
                "choose a folder outside the raw tapes"
            )


def load_manifest(out_dir: Path) -> dict | None:
    path = out_dir / "clips.json"
    if not path.exists():
        return None
    return json.loads(path.read_text())


def save_manifest(out_dir: Path, manifest: dict) -> None:
    """Replace ``clips.json`` in one step.

    The temporary file is created new and never through a link: whatever sits
    at its name (a leftover, or a link that points elsewhere, even at a source
    tape) is removed first, so the write lands nowhere but in ``out_dir``.
    """
    tmp = out_dir / "clips.json.part"
    if os.path.lexists(tmp):
        tmp.unlink()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(tmp, flags, 0o644), "w") as out:
        out.write(json.dumps(manifest, indent=2) + "\n")
    tmp.replace(out_dir / "clips.json")


def _settings_match(manifest: dict, opts: BatchOptions) -> bool:
    settings = manifest.get("settings", {})
    return (
        settings.get("threshold") == opts.threshold
        and settings.get("min_clip_seconds") == opts.min_clip_seconds
        and settings.get("mode") == opts.mode
    )


def usable_dv_timestamp(stamp: datetime, info: ProbeResult) -> bool:
    """Is a DV recording timestamp a shooting date rather than the capture date?

    A tape digitized from analog carries the converter's clock, which matches
    the day the file was made. Only trust a timestamp clearly before that.
    """
    if not info.creation_time:
        return True
    try:
        created = datetime.fromisoformat(info.creation_time.replace("Z", "+00:00"))
    except ValueError:
        return True
    return (created.replace(tzinfo=None) - stamp).days > 2


def index_tape(source: Path, opts: BatchOptions) -> dict:
    """Stage 1 for one tape. Returns a short summary for the status file."""
    from .cli import ClipRecord, build_records, check_output_owner, write_sidecars

    started = time.monotonic()
    info = probe(source)
    if info.video_codec is None:
        raise RuntimeError(f"{source} has no video stream")
    out_dir = opts.out / source.stem
    check_output_owner(out_dir, source)
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest = load_manifest(out_dir)
    if manifest and manifest.get("stages", {}).get("index") == "done" and _settings_match(
        manifest, opts
    ):
        return {"index": "done", "clips_total": len(manifest["clips"]), "skipped": True}

    settings = SimpleNamespace(threshold=opts.threshold, min_clip_seconds=opts.min_clip_seconds)
    stages = {"index": "cuts", "clips": "pending"}
    if manifest and manifest.get("stages", {}).get("index") == "cuts" and _settings_match(
        manifest, opts
    ):
        # An earlier run found the cuts and stopped during the stills. Detection
        # is the slow full read of the tape, so keep its result.
        records = [
            ClipRecord(**{k: c[k] for k in ("index", "file", "start", "end", "duration",
                                            "start_timecode", "end_timecode")})
            for c in manifest["clips"]
        ]
        log(f"[{source.name}] index: reusing {len(records)} cuts from an earlier run; "
            "grabbing stills")
    else:
        log(f"[{source.name}] index: detecting cuts "
            f"({info.duration / 60:.1f} min of {info.video_codec})")
        scenes = detect_scenes(source, threshold=opts.threshold)
        if not scenes:
            scenes = [Scene(0.0, info.duration)]
        scenes = merge_short_scenes(scenes, opts.min_clip_seconds)
        if info.duration > scenes[-1].end:
            scenes[-1] = Scene(scenes[-1].start, info.duration)
        records = build_records(scenes, source.stem, clip_extension(opts.mode, source))
        write_sidecars(out_dir, info, opts.mode, settings, records, extra={"stages": stages})
        log(f"[{source.name}] index: {len(records)} clips in "
            f"{time.monotonic() - started:.0f}s; grabbing stills")

    frames_dir = out_dir / "keyframes"
    frames_dir.mkdir(exist_ok=True)
    sheet_items: list[tuple[Path, str]] = []
    dv_stamps = 0
    for rec in records:
        for k, at in enumerate(keyframe_times(rec.start, rec.end), start=1):
            dest = frames_dir / f"{source.stem}_clip{rec.index:03d}_{k}.jpg"
            try:
                if not dest.exists():
                    grab_frame(source, at, dest)
                rec.keyframes.append(f"keyframes/{dest.name}")
            except RuntimeError as exc:
                log(f"[{source.name}] clip {rec.index}: {exc}")
        if rec.keyframes:
            minutes, seconds = divmod(int(rec.start), 60)
            label = f"{rec.index:03d}  {minutes}:{seconds:02d}  {rec.duration:.0f}s"
            sheet_items.append((out_dir / rec.keyframes[0], label))
        if info.video_codec == "dvvideo":
            stamp = recording_time_at(source, rec.start + min(0.5, rec.duration / 2))
            if stamp is not None:
                dv_stamps += 1
                rec.dv_timestamp = stamp.isoformat()
                if usable_dv_timestamp(stamp, info):
                    rec.recorded_at = stamp.isoformat()
                    rec.recorded_at_source = "dv-timestamp"

    sheets = contact_sheets(sheet_items, out_dir / "sheets", source.stem)
    stages["index"] = "done"
    write_sidecars(
        out_dir, info, opts.mode, settings, records,
        extra={"stages": stages, "sheets": [f"sheets/{p.name}" for p in sheets]},
    )
    dated = sum(1 for r in records if r.recorded_at)
    log(f"[{source.name}] index done: {len(records)} clips, {dv_stamps} DV timestamps "
        f"({dated} usable), {len(sheets)} sheets, {time.monotonic() - started:.0f}s")
    return {
        "index": "done",
        "clips_total": len(records),
        "dv_timestamps": dv_stamps,
        "recorded_at_filled": dated,
        "index_seconds": round(time.monotonic() - started),
    }


def encode_tape(source: Path, opts: BatchOptions, on_progress=None) -> dict:
    """Stage 2 for one tape: cut every clip in clips.json that is missing."""
    from .cli import check_output_owner

    started = time.monotonic()
    out_dir = opts.out / source.stem
    manifest = load_manifest(out_dir)
    if manifest is None or manifest.get("stages", {}).get("index") != "done":
        raise RuntimeError(f"{source.name} has no finished index; run the index stage first")
    info = probe(source)
    clips = manifest["clips"]
    clip_dir = out_dir
    work_dir = None
    if opts.clips_out is not None:
        clip_dir = opts.clips_out / source.stem
        check_output_owner(clip_dir, source)
        clip_dir.mkdir(parents=True, exist_ok=True)
        work_dir = out_dir / ".work"  # encode locally, then copy the finished file over
        work_dir.mkdir(exist_ok=True)
    todo = [c for c in clips if c["file"] and not (clip_dir / c["file"]).exists()]
    log(f"[{source.name}] clips: {len(clips) - len(todo)} of {len(clips)} already in {clip_dir}")
    join = opts.mode == "reencode" and info.audio_channels == [1, 1]
    errors: list[str] = []
    done = len(clips) - len(todo)

    cut_tags: dict[int, dict] = {}

    def cut(clip: dict) -> None:
        tags = clip_tags(clip, source.name)
        cut_clip(
            source, clip_dir / clip["file"], clip["start"], clip["end"], opts.mode,
            metadata=tags, crf=opts.crf, preset=opts.preset, join_mono_pair=join,
            work_dir=work_dir,
        )
        cut_tags[clip["index"]] = tags

    with ThreadPoolExecutor(max_workers=max(1, opts.jobs)) as pool:
        futures = {pool.submit(cut, clip): clip for clip in todo}
        for future in as_completed(futures):
            clip = futures[future]
            try:
                future.result()
                done += 1
            except Exception as exc:  # keep cutting the rest of the tape
                errors.append(f"clip {clip['index']}: {exc}")
                log(f"[{source.name}] clip {clip['index']} failed: {exc}")
            if on_progress and (done % 20 == 0):
                on_progress({"clips": f"{done}/{len(clips)}"})

    manifest = load_manifest(out_dir) or manifest
    for clip in manifest["clips"]:
        if clip["index"] in cut_tags:  # what `homevideo tag` compares against later
            clip["embedded_tags"] = cut_tags[clip["index"]]
    manifest.setdefault("stages", {})["clips"] = "done" if not errors else "partial"
    manifest["clips_dir"] = str(clip_dir.resolve())
    if errors:
        manifest["clip_errors"] = errors
    else:
        manifest.pop("clip_errors", None)
    save_manifest(out_dir, manifest)
    if clip_dir != out_dir:
        # Keep the sidecars beside the clips too, so that folder explains itself.
        for name in ("clips.json", "clips.csv"):
            if (out_dir / name).exists():
                part = clip_dir / (name + ".part")
                shutil.copyfile(out_dir / name, part)
                part.replace(clip_dir / name)
    log(f"[{source.name}] clips done: {done}/{len(clips)}, {len(errors)} failed, "
        f"{time.monotonic() - started:.0f}s")
    return {
        "clips": f"{done}/{len(clips)}",
        "clips_state": manifest["stages"]["clips"],
        "clips_seconds": round(time.monotonic() - started),
    }


class Status:
    """``batch-status.json`` in the output root: one entry per tape."""

    def __init__(self, out: Path):
        self.path = out / "batch-status.json"
        self.tapes: dict[str, dict] = {}
        self._load()

    def _load(self) -> None:
        if self.path.exists():
            try:
                self.tapes = json.loads(self.path.read_text()).get("tapes", {})
            except ValueError:
                pass

    def update(self, stem: str, **fields) -> None:
        # Another batch (say, a clips run beside an index run) may have written
        # since we last looked; start from the file so its entries survive.
        self._load()
        self.tapes.setdefault(stem, {}).update(fields)
        payload = {
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "tapes": self.tapes,
        }
        tmp = self.path.with_suffix(".json.part")
        tmp.write_text(json.dumps(payload, indent=2) + "\n")
        tmp.replace(self.path)


def run_batch(inputs: list[Path], opts: BatchOptions) -> int:
    tapes = expand_inputs(inputs)
    if not tapes:
        print("no tapes found", file=sys.stderr)
        return 1
    check_out_root(opts.out, tapes)
    if opts.clips_out is not None:
        check_out_root(opts.clips_out, tapes)
    stems = [t.stem for t in tapes]
    clashes = {s for s in stems if stems.count(s) > 1}
    if clashes:
        print(f"tapes share a name: {sorted(clashes)}", file=sys.stderr)
        return 1
    opts.out.mkdir(parents=True, exist_ok=True)
    status = Status(opts.out)
    failures = 0
    log(f"batch: {len(tapes)} tape(s), stages={','.join(opts.stages)}, jobs={opts.jobs}")

    if "index" in opts.stages:
        with ProcessPoolExecutor(max_workers=max(1, opts.jobs)) as pool:
            futures = {pool.submit(index_tape, tape, opts): tape for tape in tapes}
            for tape in tapes:
                status.update(tape.stem, index=status.tapes.get(tape.stem, {}).get("index", "queued"))
            for future in as_completed(futures):
                tape = futures[future]
                try:
                    summary = future.result()
                    summary.pop("skipped", None)
                    status.update(tape.stem, **summary)
                except Exception as exc:
                    failures += 1
                    status.update(tape.stem, index=f"error: {exc}")
                    log(f"[{tape.name}] index failed: {exc}")

    if "clips" in opts.stages:
        for tape in tapes:
            if opts.skip_unindexed:
                manifest = load_manifest(opts.out / tape.stem)
                if manifest is None or manifest.get("stages", {}).get("index") != "done":
                    continue
            try:
                summary = encode_tape(
                    tape, opts, on_progress=lambda f, stem=tape.stem: status.update(stem, **f)
                )
                status.update(tape.stem, **summary)
                if summary["clips_state"] != "done":
                    failures += 1
            except Exception as exc:
                failures += 1
                status.update(tape.stem, clips_state=f"error: {exc}")
                log(f"[{tape.name}] clips failed: {exc}")

    log(f"batch finished with {failures} failure(s)")
    return 1 if failures else 0
