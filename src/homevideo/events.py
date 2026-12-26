"""Fold a tape's events (occasions) into its clip metadata.

A camera cut is not an event: one birthday party is dozens of clips. Someone,
a person or an AI model looking at the contact sheets, writes ``events.json``
beside ``clips.json``, grouping consecutive clips and describing each group.
``homevideo events TAPE_DIR`` checks that file and copies each event's title,
description and place onto its clips, so every clip carries its own context.

events.json:

    {"tape": "03", "described_by": "...", "events": [
      {"first_clip": 1, "last_clip": 4, "title": "...", "description": "...",
       "setting": "...", "location_guess": null, "on_screen_date": "1991-05-23",
       "people_summary": "...", "confidence": "high"}]}

An event may carry ``"scene": n``, its stable scene number. Without it the
event is numbered by its place in the list. Once scenes exist, other tools
(the family site, the TV app) know them by number, so when two events
are merged the survivor keeps its number and the next events keep theirs:
the numbers leave a gap instead of shifting. An event cut off another one later
(``recut``) gets a number nothing on the tape ever had, so numbers need not rise along
the tape: where a video is on it is what its clips say.
"""

from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# Where a clip's recorded_at can come from, strongest first:
#   manual               a person entered it
#   dv-timestamp         stamped in the DV stream
#   on-screen            OCR read the burned-in date in this clip
#   on-screen-event      OCR read it in another clip of the same event
#   on-screen-described  whoever described the event read it off a still
#   on-screen-inherited  carried forward from an earlier clip; a guess
# This step sets the two event-level sources and never touches the first three.
DESCRIBED = "on-screen-described"
SAME_EVENT = "on-screen-event"
DERIVED = (DESCRIBED, SAME_EVENT)
FIRM = ("manual", "dv-timestamp", "on-screen")
CONFIDENCE = ("high", "medium", "low")


def _is_date(value) -> bool:
    if not (isinstance(value, str) and DATE.match(value)):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def validate(doc: dict, clip_count: int) -> list[str]:
    """Problems that make an events file unusable; empty when it is fine."""
    events = doc.get("events")
    if not isinstance(events, list) or not events:
        return ["no events listed"]
    problems = []
    expected = 1
    for n, event in enumerate(events, start=1):
        first, last = event.get("first_clip"), event.get("last_clip")
        if not isinstance(first, int) or not isinstance(last, int) or last < first:
            problems.append(f"event {n}: first_clip/last_clip must be whole numbers in order")
            continue
        if first != expected:
            problems.append(f"event {n}: starts at clip {first}, expected clip {expected}")
        expected = last + 1
        if not str(event.get("title") or "").strip():
            problems.append(f"event {n}: no title")
        if event.get("on_screen_date") is not None and not _is_date(event["on_screen_date"]):
            problems.append(f"event {n}: on_screen_date must be a real YYYY-MM-DD date or null")
        if event.get("confidence", "medium") not in CONFIDENCE:
            problems.append(f"event {n}: confidence must be one of {CONFIDENCE}")
    numbers = scene_numbers(events)
    for n, (number, event) in enumerate(zip(numbers, events), start=1):
        if "scene" in event and not (isinstance(number, int) and not isinstance(number, bool)
                                     and number >= 1):
            problems.append(f"event {n}: scene must be a whole number from 1")
    if len(set(map(str, numbers))) < len(numbers):
        problems.append("scene numbers must each be used once")
    elif all(isinstance(x, int) for x in numbers) and any("scene" not in e for e in events) \
            and any(b <= a for a, b in zip(numbers, numbers[1:])):
        problems.append("scene numbers must rise along the tape where an event is numbered "
                        "by its place")
    if expected != clip_count + 1:
        problems.append(f"events end at clip {expected - 1}, the tape has {clip_count} clips")
    return problems


def scene_numbers(events: list[dict]) -> list:
    """Each event's scene number: its own ``scene`` if given, else its place."""
    return [event.get("scene", n) for n, event in enumerate(events, start=1)]


def _date_event(inside: list[dict], described_date: str | None) -> None:
    """Share a date across the clips of one event (one occasion, one day)."""
    read = [c for c in inside if c.get("recorded_at_source") == "on-screen" and c.get("recorded_at")]
    if read:
        for clip in inside:
            if clip.get("recorded_at_source") in FIRM:
                continue
            # The reading at or before this clip; before the first one, the first.
            earlier = [c for c in read if c["index"] <= clip["index"]]
            clip["recorded_at"] = (earlier[-1] if earlier else read[0])["recorded_at"][:10]
            clip["recorded_at_source"] = SAME_EVENT
    elif described_date:
        for clip in inside:
            if clip.get("recorded_at_source") not in FIRM:
                clip["recorded_at"] = described_date
                clip["recorded_at_source"] = DESCRIBED


def apply_events(tape_dir: Path) -> int:
    """Write event fields onto the clips of one tape. Returns the event count."""
    from .cli import write_csv

    manifest_path = tape_dir / "clips.json"
    manifest = json.loads(manifest_path.read_text())
    doc = json.loads((tape_dir / "events.json").read_text())
    clips = manifest["clips"]
    problems = validate(doc, len(clips))
    if problems:
        raise RuntimeError(f"{tape_dir.name}/events.json: " + "; ".join(problems))

    # Dates an earlier run derived from events are worked out again, so a
    # corrected or removed event date never leaves a stale value on the clips.
    for clip in clips:
        if clip.get("recorded_at_source") in DERIVED:
            clip["recorded_at"] = clip["recorded_at_source"] = None

    summary = []
    for number, event in zip(scene_numbers(doc["events"]), doc["events"]):
        inside = clips[event["first_clip"] - 1 : event["last_clip"]]
        for clip in inside:
            clip["event"] = number
            clip["title"] = event["title"].strip()
            clip["description"] = event.get("description")
            clip["setting"] = event.get("setting")
            clip["location"] = event.get("location_guess")
            clip["people_summary"] = event.get("people_summary")
        _date_event(inside, event.get("on_screen_date"))
        summary.append({
            "event": number,
            "first_clip": event["first_clip"],
            "last_clip": event["last_clip"],
            "start": inside[0]["start"],
            "end": inside[-1]["end"],
            "title": event["title"].strip(),
            "description": event.get("description"),
            "setting": event.get("setting"),
            "location": event.get("location_guess"),
            "on_screen_date": event.get("on_screen_date"),
            "people_summary": event.get("people_summary"),
            "confidence": event.get("confidence", "medium"),
        })
    manifest["events"] = summary
    manifest["events_described_by"] = doc.get("described_by")
    tmp = tape_dir / "clips.json.part"
    tmp.write_text(json.dumps(manifest, indent=2) + "\n")
    tmp.replace(manifest_path)
    write_csv(tape_dir, clips)
    return len(summary)
