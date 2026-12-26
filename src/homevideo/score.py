"""Score a cut list against hand-timed reference events.

``homevideo score clips.json reference.json`` answers one question: does every
event start in the reference fall on a cut the tool found? Extra cuts inside an
event are expected (one event is many camera shots) and are only counted.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class EventScore:
    title: str
    start: float
    nearest_cut: float
    offset: float  # nearest_cut - start, seconds
    found: bool


def score(clips: list[dict], reference: dict, tolerance: float | None = None) -> list[EventScore]:
    tolerance = reference.get("tolerance_seconds", 0.1) if tolerance is None else tolerance
    cuts = sorted(float(c["start"]) for c in clips)
    results = []
    for event in reference["events"]:
        start = float(event["start"])
        nearest = min(cuts, key=lambda c: abs(c - start)) if cuts else float("nan")
        offset = nearest - start
        results.append(
            EventScore(event.get("title", ""), start, nearest, offset, abs(offset) <= tolerance)
        )
    return results


def run(clips_path: Path, reference_path: Path, tolerance: float | None = None) -> int:
    clips = json.loads(clips_path.read_text())["clips"]
    reference = json.loads(reference_path.read_text())
    results = score(clips, reference, tolerance)
    for r in results:
        mark = "ok  " if r.found else "MISS"
        print(f"{mark} {r.start:9.2f}s  nearest cut {r.nearest_cut:9.2f}s "
              f"({r.offset:+.2f}s)  {r.title}")
    found = sum(r.found for r in results)
    print(f"{found}/{len(results)} event starts found; {len(clips)} clips for "
          f"{len(results)} events ({len(clips) / max(len(results), 1):.1f} clips per event)")
    return 0 if found == len(results) else 1
