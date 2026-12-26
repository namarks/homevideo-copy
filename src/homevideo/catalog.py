"""One readable page for the whole archive: ``homevideo catalog OUT``.

Lists every tape with its events (time on tape, date, title, description),
from the ``clips.json`` files under OUT. Writes ``catalog.md`` and
``catalog.csv`` into OUT unless told otherwise.
"""

from __future__ import annotations

import csv
import json
import re
from collections import Counter
from pathlib import Path

# How sure a date is, by where it came from. The first match wins.
CERTAINTY = (
    ("confirmed", ("manual",)),
    ("camera data", ("dv-timestamp",)),
    ("read on screen", ("on-screen", "on-screen-event", "on-screen-described")),
)


def certainty(sources: set) -> str:
    """Label for an event's date from the sources of its clips' dates."""
    for label, names in CERTAINTY:
        if sources & set(names):
            return label
    return "approximate"


def _clock(seconds: float) -> str:
    seconds = int(seconds)
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _natural(name: str):
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def event_rows(manifest: dict) -> list[dict]:
    """One row per event; a tape that has not been described gets a single row."""
    clips = manifest["clips"]
    events = manifest.get("events") or [{
        "event": None, "first_clip": 1, "last_clip": len(clips), "start": clips[0]["start"],
        "end": clips[-1]["end"], "title": "(not described yet)", "description": None,
        "setting": None, "location": None, "people_summary": None,
    }]
    rows = []
    for event in events:
        inside = clips[event["first_clip"] - 1 : event["last_clip"]]
        dates = Counter(c["recorded_at"][:10] for c in inside if c.get("recorded_at"))
        date = min(dates) if dates else None
        date_to = max(dates) if len(dates) > 1 else None
        sources = {c.get("recorded_at_source") for c in inside if c.get("recorded_at")}
        rows.append({
            "tape": Path(manifest["source"]["file"]).stem,
            "event": event.get("event"),
            "start": _clock(event["start"]),
            "end": _clock(event["end"]),
            "minutes": round((event["end"] - event["start"]) / 60, 1),
            "clips": f"{event['first_clip']}-{event['last_clip']}",
            "date": date,
            "date_to": date_to,
            "date_certainty": certainty(sources) if dates else None,
            "title": event.get("title"),
            "description": event.get("description"),
            "setting": event.get("setting"),
            "location": event.get("location"),
            "people": ", ".join(sorted({p for c in inside for p in (c.get("people") or [])}))
                      or None,
            "people_summary": event.get("people_summary"),
        })
    return rows


def build(out_root: Path) -> tuple[str, list[dict]]:
    manifests = []
    for path in out_root.glob("*/clips.json"):
        try:
            manifest = json.loads(path.read_text())
        except ValueError:
            continue
        if manifest.get("clips"):
            manifests.append(manifest)
    manifests.sort(key=lambda m: _natural(Path(m["source"]["file"]).stem))

    all_rows: list[dict] = []
    lines = ["# Home videos: what is on each tape", ""]
    total_clips = sum(len(m["clips"]) for m in manifests)
    total_hours = sum(m["source"]["duration"] for m in manifests) / 3600
    described = sum(1 for m in manifests if m.get("events"))
    lines += [
        f"{len(manifests)} tapes, {total_hours:.1f} hours, {total_clips} clips. "
        f"{described} tapes described. Dates marked ~ are approximate: carried over from an "
        "earlier part of the tape, not read on screen for that event. A date from camera data is "
        "the day the tape was recorded, which for a copy of older film is the day it was copied.",
        "",
    ]
    for manifest in manifests:
        rows = event_rows(manifest)
        all_rows += rows
        stem = Path(manifest["source"]["file"]).stem
        dated = [r["date"] for r in rows if r["date"]]
        span = f", {min(dated)} to {max(dated)}" if dated else ""
        lines += [
            f"## Tape {stem}",
            "",
            f"{_clock(manifest['source']['duration'])} long, {len(manifest['clips'])} clips, "
            f"{len(rows)} events{span}.",
            "",
            "| On tape | Date | Event | What happens | Clips |",
            "| --- | --- | --- | --- | --- |",
        ]
        for row in rows:
            date = row["date"] or ""
            if row["date_to"]:
                date += f" to {row['date_to']}"
            if row["date_certainty"] == "approximate":
                date = "~" + date
            what = (row["description"] or "").replace("|", "/")
            if row["location"]:
                what += f" ({row['location']})"
            if row["people"]:
                what += f" People: {row['people']}."
            title = (row["title"] or "").replace("|", "/")
            lines.append(f"| {row['start']} to {row['end']} | {date} | {title} | {what} | {row['clips']} |")
        lines.append("")
    return "\n".join(lines), all_rows


def run(out_root: Path, dest: Path | None = None) -> int:
    text, rows = build(out_root)
    dest = dest or out_root / "catalog.md"
    dest.write_text(text)
    with dest.with_suffix(".csv").open("w", newline="") as fh:
        fields = ["tape", "event", "start", "end", "minutes", "clips", "date", "date_to",
                  "date_certainty", "title", "description", "setting", "location", "people",
                  "people_summary"]
        writer = csv.DictWriter(fh, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
    print(f"wrote {dest} and {dest.with_suffix('.csv')}: {len(rows)} events")
    return 0
