"""Bring dates from a review export into the live sidecars.

``homevideo dates TAPE_DIR --out EXPORT`` writes a dated copy of a tape's
sidecars under EXPORT, leaving the live folder alone, so a long OCR scan never
collides with other steps that update ``clips.json``. ``homevideo merge-dates
EXPORT OUT`` then copies just the date fields, clip by clip, into the current
``OUT/<tape>/clips.json`` and re-applies the tape's events so event-level dates
are worked out from the new readings.
"""

from __future__ import annotations

import json
from pathlib import Path

DATE_FIELDS = (
    "recorded_at",
    "recorded_at_source",
    "ocr_text",
    "recorded_at_confidence",
    "recorded_at_seconds",
    "date_readings",
)
PROTECTED = ("manual", "dv-timestamp")


def merge_tape(export_dir: Path, tape_dir: Path) -> tuple[int, int]:
    """Copy date fields for one tape. Returns (clips read directly, clips dated)."""
    from .cli import write_csv
    from .events import apply_events

    dated = json.loads((export_dir / "clips.json").read_text())
    if "date_scan" not in dated:
        raise RuntimeError(f"{export_dir} holds no date scan")
    manifest_path = tape_dir / "clips.json"
    manifest = json.loads(manifest_path.read_text())
    by_index = {c["index"]: c for c in dated["clips"]}
    if len(by_index) != len(manifest["clips"]):
        raise RuntimeError(f"{tape_dir.name}: the export has a different number of clips")
    for clip in manifest["clips"]:
        source = by_index.get(clip["index"])
        if source is None or abs(source["start"] - clip["start"]) > 0.01:
            raise RuntimeError(f"{tape_dir.name}: clip {clip['index']} does not line up")
    for clip in manifest["clips"]:
        if clip.get("recorded_at_source") in PROTECTED:
            continue
        source = by_index[clip["index"]]
        for field in DATE_FIELDS:
            if field in source:
                clip[field] = source[field]
    manifest["date_scan"] = dated["date_scan"]
    tmp = tape_dir / "clips.json.part"
    tmp.write_text(json.dumps(manifest, indent=2) + "\n")
    tmp.replace(manifest_path)
    if (tape_dir / "events.json").exists():
        apply_events(tape_dir)  # also rewrites clips.csv
        manifest = json.loads(manifest_path.read_text())
    else:
        write_csv(tape_dir, manifest["clips"])
    read = sum(1 for c in manifest["clips"] if c.get("recorded_at_source") == "on-screen")
    with_date = sum(1 for c in manifest["clips"] if c.get("recorded_at"))
    return read, with_date


def run(export_root: Path, out_root: Path) -> int:
    failures = 0
    for export_dir in sorted(p.parent for p in export_root.glob("*/clips.json")):
        tape_dir = out_root / export_dir.name
        try:
            read, with_date = merge_tape(export_dir, tape_dir)
            print(f"[{export_dir.name}] {read} clips read on screen, {with_date} clips dated",
                  flush=True)
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            failures += 1
            print(f"[{export_dir.name}] error: {exc}", flush=True)
    return 1 if failures else 0
