"""Reviewed date estimates: ``homevideo estimates OUT --file FILE``.

An event with no date of its own gets an automatic estimate from tape order
(see ``scenes``). That is often all there is, but a person looking at the
footage can usually do better: an egg hunt is Easter Sunday, a T-shirt carries
a year, a snowstorm is in the weather records. This step records such
reviewed estimates in each tape's ``clips.json`` under ``reviewed_dates``;
``homevideo scenes`` then uses them in place of the automatic estimate. They are still estimates: the scene keeps its
``Date/Approximate`` tag, and a date on the clips themselves always wins.

The file is JSON, one object per tape, keyed by scene (event) number::

    {"30": {"2": {"date": "2004-03-04",
                  "between": ["2002-11-03", "2004-05-09"],
                  "basis": "a kite, recorded over a cooking class",
                  "confidence": "low"}},
     "old film": {"1": {"between": ["1940-01-01", "1959-12-31"],
                     "basis": "black and white film"}}}

``between`` is the range the date certainly falls in; ``date`` is the best
single day within it (left out, the scene is filed at the middle of the range
and described by the range alone). A tape named in the file has its whole set
replaced, so an empty object clears that tape; tapes not named are untouched.

Each entry remembers which clips its scene covered. If the events are later
redrawn so that the scene number means different clips, the entry no longer
applies and the automatic estimate comes back.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

CONFIDENCES = ("low", "medium", "high")


def _day(value, what: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{what}: expected a YYYY-MM-DD date, got {value!r}")
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f"{what}: expected a YYYY-MM-DD date, got {value!r}") from None


def _middle(low: str, high: str) -> str:
    a, b = date.fromisoformat(low), date.fromisoformat(high)
    return date.fromordinal((a.toordinal() + b.toordinal()) // 2).isoformat()


def check_entry(entry, what: str) -> dict:
    """One reviewed estimate, validated and in the shape ``scenes`` uses."""
    if not isinstance(entry, dict):
        raise ValueError(f"{what}: expected an object")
    unknown = set(entry) - {"date", "between", "basis", "confidence"}
    if unknown:
        raise ValueError(f"{what}: unknown key(s) {sorted(unknown)}")
    basis = entry.get("basis")
    if not isinstance(basis, str) or not basis.strip():
        raise ValueError(f"{what}: a basis (why this date) is required")
    between = entry.get("between")
    when = entry.get("date")
    if between is None and when is not None:
        between = [when, when]
    if not isinstance(between, list) or len(between) != 2:
        raise ValueError(f"{what}: between must be [earliest, latest]")
    low, high = _day(between[0], f"{what} between"), _day(between[1], f"{what} between")
    if low > high:
        raise ValueError(f"{what}: between runs backwards ({low} to {high})")
    era = when is None
    when = _middle(low, high) if era else _day(when, f"{what} date")
    if not low <= when <= high:
        raise ValueError(f"{what}: date {when} is outside {low} to {high}")
    if low[:7] == high[:7]:
        precision = "month"
    elif low[:4] == high[:4]:
        precision = "year"
    else:
        precision = "range"
    out = {"date": when, "precision": precision, "between": [low, high],
           "basis": basis.strip(), "reviewed": True}
    if era:
        out["era"] = True
    confidence = entry.get("confidence")
    if confidence is not None:
        if confidence not in CONFIDENCES:
            raise ValueError(f"{what}: confidence must be one of {', '.join(CONFIDENCES)}")
        out["confidence"] = confidence
    return out


def load_file(path: Path) -> dict[str, dict[int, dict]]:
    """``{tape: {scene number: estimate}}`` from a reviewed-estimates file."""
    doc = json.loads(Path(path).read_text())
    if not isinstance(doc, dict):
        raise ValueError("expected {\"tape\": {\"scene\": {...}}}")
    out: dict[str, dict[int, dict]] = {}
    for tape, scenes in doc.items():
        if not isinstance(scenes, dict):
            raise ValueError(f"tape {tape}: expected an object of scenes")
        out[tape] = {}
        for number, entry in scenes.items():
            try:
                scene = int(number)
            except (TypeError, ValueError):
                raise ValueError(f"tape {tape}: {number!r} is not a scene number") from None
            out[tape][scene] = check_entry(entry, f"tape {tape} scene {scene}")
    return out


def reviewed_dates(manifest: dict) -> dict[int, dict]:
    """The reviewed estimates that still apply to this tape's events.

    An entry applies only while its scene number covers the clips it was
    reviewed for.
    """
    spans = {e["event"]: [e["first_clip"], e["last_clip"]]
             for e in manifest.get("events") or []}
    out = {}
    for number, entry in (manifest.get("reviewed_dates") or {}).items():
        scene = int(number)
        if spans.get(scene) == entry.get("clips"):
            out[scene] = {k: v for k, v in entry.items() if k != "clips"}
    return out


def note(estimate: dict) -> str:
    """The sentence a scene's description carries for a reviewed estimate."""
    low, high = estimate["between"]
    if estimate.get("era"):
        when = (f"between {low[:4]} and {high[:4]}" if low[:4] != high[:4]
                else f"between {low} and {high}")
    elif low == high:
        when = estimate["date"]
    else:
        when = f"about {estimate['date']}, between {low} and {high}"
    return f"Date estimated: {when} ({estimate['basis']})."


def run(out_root: Path, path: Path, dry_run: bool = False) -> int:
    from .batch import save_manifest
    from .scenes import load_manifests  # scenes imports this module

    try:
        wanted = load_file(path)
    except (OSError, ValueError) as exc:
        print(f"error: {path}: {exc}", flush=True)
        return 2
    manifests = load_manifests(out_root)
    unknown = [t for t in wanted if t not in manifests]
    if unknown:
        print(f"error: no such tape(s) in {out_root}: {', '.join(unknown)}", flush=True)
        return 2
    plans = []
    for tape, scenes in wanted.items():
        tape_dir, manifest = manifests[tape]
        events = {e["event"]: e for e in manifest.get("events") or []}
        missing = sorted(set(scenes) - set(events))
        if missing:
            print(f"error: tape {tape} has no scene {', '.join(map(str, missing))}", flush=True)
            return 2
        clips = manifest["clips"]
        entries, dated = {}, []
        for scene, estimate in sorted(scenes.items()):
            event = events[scene]
            if any(c.get("recorded_at") for c in
                   clips[event["first_clip"] - 1: event["last_clip"]]):
                dated.append(scene)
            entries[str(scene)] = {**estimate,
                                   "clips": [event["first_clip"], event["last_clip"]]}
        plans.append((tape, tape_dir, entries, dated))
    for tape, tape_dir, entries, dated in plans:
        manifest_path = tape_dir / "clips.json"
        manifest = json.loads(manifest_path.read_text())
        before = manifest.get("reviewed_dates") or {}
        changed = sum(1 for k in set(before) | set(entries) if before.get(k) != entries.get(k))
        line = f"[{tape}] {len(entries)} reviewed estimate(s), {changed} changed"
        if dated:
            line += (f"; scene {', '.join(map(str, dated))} has a date on its clips, "
                     "which wins")
        print(line + (" (dry run)" if dry_run else ""), flush=True)
        if dry_run or before == entries:
            continue
        if entries:
            manifest["reviewed_dates"] = entries
        else:
            manifest.pop("reviewed_dates", None)
        save_manifest(tape_dir, manifest)
    return 0
