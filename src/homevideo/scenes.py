"""One video per event: ``homevideo scenes OUT --dest DIR``.

Five thousand camera cuts make a cluttered timeline; one birthday party is
dozens of them. This step joins each event's clips into a single scene video,
by stream copy (no re-encode, so no quality loss), and writes beside it an XMP
sidecar that photo apps read:

- ``dc:title`` / ``dc:description`` and the date (``exif:DateTimeOriginal``),
- ``Iptc4xmpExt:PersonInImage``: the standard "who is shown" list,
- ``digiKam:TagsList`` / ``lr:hierarchicalSubject``: tags such as
  ``People/Josephine Calloway``, ``Occasion/Christmas``, ``Tape/07`` and
  ``Date/Approximate``. Immich shows these as browsable, searchable tags, which
  reach every login that owns a library of the scenes.

Dates come from the clips. An event with no date of its own gets an estimate,
marked as one: the dated events before and after it on the same tape bound it,
since a tape is recorded in order; a tape with no dates at all falls between
its numbered neighbours (their whole span, if they were filmed out of order).
Anything else stays undated (tag ``Date/Undated``), unless ``--undated-span``
is given: then those tapes get a placeholder date spread over that span in
tape order, tagged both ``Date/Undated`` and ``Date/Approximate``. A reviewed
estimate recorded by ``homevideo estimates`` replaces the automatic one.

What was written is recorded per tape in ``clips.json`` under ``scenes``, so a
later run only redoes scenes whose clips or metadata changed.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from .batch import check_out_root
from .catalog import _natural
from .estimates import note as reviewed_note
from .estimates import reviewed_dates
from .probe import require_tool
from .trim import out_point, video_packets

# Keyword -> tag. Matched on whole words in an event's title and description.
OCCASIONS = {
    "Christmas": r"christmas|xmas",
    "Birthday": r"birthday|birthday cake|candles",
    "Halloween": r"halloween",
    "Easter": r"easter",
    "Thanksgiving": r"thanksgiving",
    "Wedding": r"wedding|bride|groom",
    "Graduation": r"graduation",
}
ACTIVITIES = {
    "Swimming": r"pool|swim\w*",
    "Beach": r"beach|ocean",
    "Lake": r"lake",
    "Boating": r"boat\w*|canoe\w*|kayak\w*",
    "Snow": r"snow\w*|sled\w*|ski|skiing",
    "Music": r"piano|recital|concert|violin|band",
    "Sports": r"soccer|baseball|basketball|tennis|football|hockey",
}

# Stream properties that must match for a stream-copy join to play cleanly.
JOIN_KEYS = ("codec_name", "width", "height", "pix_fmt", "sample_aspect_ratio",
             "r_frame_rate", "time_base", "sample_rate", "channels")


def _matches(pattern: str, text: str) -> bool:
    return re.search(rf"\b(?:{pattern})\b", text, re.IGNORECASE) is not None


def subject_tags(title: str, description: str) -> list[str]:
    text = f"{title or ''} {description or ''}"
    tags = [f"Occasion/{name}" for name, pat in OCCASIONS.items() if _matches(pat, text)]
    tags += [f"Activity/{name}" for name, pat in ACTIVITIES.items() if _matches(pat, text)]
    return tags


# ---- dates -------------------------------------------------------------------

def _event_date(inside: list[dict]) -> tuple[str | None, str | None]:
    """Earliest date among an event's clips, and the strongest source for it."""
    dated = sorted((c["recorded_at"][:10], c.get("recorded_at_source")) for c in inside
                   if c.get("recorded_at"))
    return dated[0] if dated else (None, None)


def _between(first: str, last: str, share: float) -> str:
    """The date ``share`` of the way from ``first`` to ``last``."""
    a, b = date.fromisoformat(first[:10]), date.fromisoformat(last[:10])
    return date.fromordinal(a.toordinal() + round((b - a).days * share)).isoformat()


def _bound(before: str | None, after: str | None, share: float = 0.5) -> dict | None:
    """Estimate for an undated event between two dated ones on its tape.

    A tape is recorded in order, so the event is placed ``share`` of the way
    from the earlier date to the later one, by its position on the tape. With
    only one side known, all that is certain is "before" or "after" that date.
    """
    if before and after:
        if before[:7] == after[:7]:
            precision = "month"
        elif before[:4] == after[:4]:
            precision = "year"
        else:
            precision = "range"
        return {"date": _between(before, after, share), "precision": precision,
                "between": [before, after]}
    if after:
        return {"date": after, "precision": "before", "between": [None, after]}
    if before:
        return {"date": before, "precision": "after", "between": [before, None]}
    return None


def tape_estimate(stem: str, spans: dict[str, tuple[str, str]]) -> dict | None:
    """Date estimate for an undated numbered tape, from its dated neighbours.

    Tapes are numbered roughly in the order they were filmed, so an undated
    tape falls between the last date on the nearest lower-numbered dated tape
    and the first date on the nearest higher-numbered one.
    """
    match = re.fullmatch(r"(\d+)[a-z]?", stem)
    if not match:
        return None
    number = int(match.group(1))
    numbered: dict[int, list[tuple[str, str]]] = {}
    for other, span in spans.items():
        m = re.fullmatch(r"(\d+)[a-z]?", other)
        if m and other != stem:
            numbered.setdefault(int(m.group(1)), []).append(span)
    lower = [n for n in numbered if n < number]
    higher = [n for n in numbered if n > number]
    if not lower and not higher:
        return None
    below = numbered[max(lower)] if lower else []
    above = numbered[min(higher)] if higher else []
    last_before = max(s[1] for s in below) if below else None
    first_after = min(s[0] for s in above) if above else None
    if last_before and first_after and first_after < last_before:
        # Neighbours filmed out of order: the tape falls somewhere within the
        # whole span the two of them cover.
        low = min(s[0] for s in below + above)
        high = max(s[1] for s in below + above)
        estimate = _bound(low, high)
        estimate["basis"] = "neighbouring tapes, which were filmed out of order"
        return estimate
    estimate = _bound(last_before, first_after)
    estimate["basis"] = "neighbouring tapes"
    return estimate


def decade_guesses(stems: list[str], sizes: dict[str, int],
                   span: tuple[str, str]) -> dict[str, dict]:
    """Rough guesses for tapes nothing else can date, spread over ``span``.

    The tapes are taken in their natural order and each gets a slice of the
    span sized by its number of scenes, so a timeline keeps tape order. These
    are marked ``precision: "guess"``: a placeholder, not evidence.
    """
    low, high = (date.fromisoformat(d) for d in span)
    total = sum(sizes[s] for s in stems) or 1
    days = (high - low).days
    guesses, done = {}, 0
    for stem in stems:
        start = low.toordinal() + round(days * done / total)
        done += sizes[stem]
        end = low.toordinal() + round(days * done / total)
        guesses[stem] = {"date": date.fromordinal(start).isoformat(), "precision": "guess",
                         "between": [date.fromordinal(start).isoformat(),
                                     date.fromordinal(end).isoformat()],
                         "span": [span[0], span[1]],
                         "basis": "tape order only; nothing on these tapes gives a date"}
    return guesses


def _timecode(seconds: float) -> str:
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def _source_span(manifest: dict, inside: list[dict]) -> dict | None:
    """Where in the original tape file a scene's footage sits."""
    if not inside or inside[0].get("start") is None or inside[-1].get("end") is None:
        return None
    start, end = float(inside[0]["start"]), float(inside[-1]["end"])
    head = (inside[0].get("keep") or {}).get("from")
    tail = (inside[-1].get("keep") or {}).get("to")
    if head is None and tail is None:
        return {"file": manifest["source"]["file"], "start": start, "end": end,
                "start_timecode": inside[0].get("start_timecode") or _timecode(start),
                "end_timecode": inside[-1].get("end_timecode") or _timecode(end)}
    # A stray fragment left out at either end (see ``trim``) is not this scene's.
    if head is not None:
        start = round(start + head, 3)
    if tail is not None:
        end = round(float(inside[-1]["start"]) + tail, 3)
    return {"file": manifest["source"]["file"], "start": start, "end": end,
            "start_timecode": _timecode(start), "end_timecode": _timecode(end)}


def source_note(scene: dict) -> str:
    src = scene.get("source")
    if not src:
        return ""
    return f"Original: {src['file']}, {src['start_timecode']} to {src['end_timecode']}."


# ---- family edits ----------------------------------------------------------------

EDIT_BASIS = "family's edits on the video site"


def load_edits(path: Path | None) -> dict[str, dict[int, dict]]:
    """Edits exported by ``python -m homevideo.site export-edits``:
    ``{"<tape>:<scene>": {field: value}}`` -> ``{tape: {scene: {field: value}}}``."""
    if path is None:
        return {}
    data = json.loads(Path(path).read_text())
    out: dict[str, dict[int, dict]] = {}
    for key, fields in data.items():
        tape, sep, number = key.rpartition(":")
        if not sep or not number.isdigit() or not isinstance(fields, dict):
            raise ValueError(f"bad scene key in edits file: {key!r}")
        out.setdefault(tape, {})[int(number)] = fields
    return out


def apply_edits(scene: dict, edits: dict) -> None:
    """Put the family's edits on a planned scene, in place.

    Title, description and people replace the pipeline's. Occasions replace
    the ones read from the title and description. A full date that is not
    marked approximate becomes the scene's date (source ``manual``); a month,
    a year or an approximate date becomes an estimate with that precision.
    A place (``area`` such as "Pasadena, California", ``location`` for the spot)
    becomes a ``Place/<area>/<spot>`` tag, and ``gps`` ([lat, lon]) goes
    into the sidecar's GPS fields."""
    for field in ("title", "description"):
        if isinstance(edits.get(field), str):
            scene[field] = edits[field]
    if isinstance(edits.get("area"), str):
        scene["area"] = edits["area"]
    if isinstance(edits.get("location"), str):
        scene["place"] = edits["location"]
    gps = edits.get("gps")
    if (isinstance(gps, list) and len(gps) == 2
        and all(isinstance(v, (int, float)) for v in gps)
        and -90 <= gps[0] <= 90 and -180 <= gps[1] <= 180):
        scene["gps"] = [float(gps[0]), float(gps[1])]
    if isinstance(edits.get("people"), list):
        scene["people"] = sorted(dict.fromkeys(edits["people"]))
    if isinstance(edits.get("occasions"), list):
        scene["occasions"] = list(dict.fromkeys(edits["occasions"]))
    when = edits.get("date")
    approx = edits.get("date_approximate")
    if not when and approx is not None and scene["date"]:
        when = scene["date"]
    elif not when and approx is not None and scene["date_estimate"]:
        when = scene["date_estimate"]["date"]
    if not when:
        return
    parts = when.split("-")
    if len(parts) == 3 and not approx:
        scene.update(date=when, date_source="manual", date_estimate=None)
        return
    full = when if len(parts) == 3 else (f"{when}-15" if len(parts) == 2 else f"{when}-07-01")
    precision = "month" if len(parts) >= 2 else "year"
    scene.update(date=None, date_source=None,
                 date_estimate={"date": full, "precision": precision,
                                "between": [full, full], "basis": EDIT_BASIS})


def plan_tape(manifest: dict, tape_guess: dict | None = None,
              edits: dict[int, dict] | None = None) -> list[dict]:
    """One entry per event: its clips, metadata and (possibly estimated) date,
    with the family's edits (``edits``: scene number -> fields) on top."""
    clips = manifest["clips"]
    stem = Path(manifest["source"]["file"]).stem
    scenes = []
    for event in manifest.get("events") or []:
        inside = clips[event["first_clip"] - 1: event["last_clip"]]
        when, source = _event_date(inside)
        people = sorted({p for c in inside for p in (c.get("people") or [])})
        scenes.append({
            "scene": event["event"],
            "first_clip": event["first_clip"],
            "last_clip": event["last_clip"],
            "clip_files": [c["file"] for c in inside],
            "title": (event.get("title") or "").strip(),
            "description": event.get("description") or "",
            "location": event.get("location"),
            "people": people,
            "date": when,
            "date_source": source,
            "date_estimate": None,
            "tape": stem,
            "source": _source_span(manifest, inside),
        })
        if any(c.get("keep") for c in inside):
            scenes[-1]["keep"] = [c.get("keep") for c in inside]
    dated = [(i, s["date"]) for i, s in enumerate(scenes) if s["date"]]
    reviewed = reviewed_dates(manifest)
    for i, scene in enumerate(scenes):
        if scene["date"]:
            continue
        if scene["scene"] in reviewed:
            scene["date_estimate"] = reviewed[scene["scene"]]
            continue
        before = next(((j, d) for j, d in reversed(dated) if j < i), None)
        after = next(((j, d) for j, d in dated if j > i), None)
        share = (i - before[0]) / (after[0] - before[0]) if before and after else 0.5
        estimate = _bound(before and before[1], after and after[1], share)
        if estimate:
            estimate["basis"] = "dated scenes around it on the same tape"
        elif tape_guess:
            low, high = tape_guess["between"]
            estimate = _bound(low, high, (i + 1) / (len(scenes) + 1))
            estimate["basis"] = tape_guess["basis"]
            if tape_guess["precision"] == "guess":
                estimate.update(precision="guess", between=list(tape_guess["between"]),
                                span=list(tape_guess["span"]))
        scene["date_estimate"] = estimate
    # A video cut off another one later has a number out of the tape's order (``recut``): it
    # is put in time right after the one it follows.
    last = 0
    for scene, lowest in zip(scenes, _lowest_after([s["scene"] for s in scenes])):
        if scene["scene"] > lowest:
            scene["order"] = last
        else:
            last = scene["scene"]
    for scene in scenes:
        if edits and scene["scene"] in edits:
            apply_edits(scene, edits[scene["scene"]])
    return scenes


def _lowest_after(numbers: list[int]) -> list[float]:
    """For each number the lowest of those after it."""
    out, low = [], float("inf")
    for n in reversed(numbers):
        out.append(low)
        low = min(low, n)
    return out[::-1]


def scene_date(scene: dict) -> tuple[str | None, bool]:
    """(date to show, whether it is an estimate)."""
    if scene["date"]:
        return scene["date"], scene["date_source"] == "on-screen-inherited"
    if scene["date_estimate"]:
        return scene["date_estimate"]["date"], True
    return None, False


def is_guess(scene: dict) -> bool:
    """True when the date is only a placeholder guess from tape order."""
    est = scene["date_estimate"]
    return bool(not scene["date"] and est and est["precision"] == "guess")


def date_note(scene: dict) -> str:
    est = scene["date_estimate"]
    if scene["date"] or not est:
        return ""
    if est.get("reviewed"):
        return reviewed_note(est)
    if est["precision"] == "guess":
        return (f"Date unknown: placed at a rough guess within {est['span'][0][:4]}-"
                f"{est['span'][1][:4]} by {est['basis']}.")
    if est["precision"] == "month":
        return f"Date estimated: {est['date'][:7]}, from the {est['basis']}."
    if est["precision"] == "range":
        return (f"Date estimated: between {est['between'][0]} and {est['between'][1]}, "
                f"from the {est['basis']}.")
    if est["precision"] in ("before", "after"):
        return (f"Date unknown: recorded {est['precision']} {est['date']}, "
                f"from the {est['basis']}.")
    return f"Date estimated: about {est['date'][:4]}, from the {est['basis']}."


# ---- metadata ----------------------------------------------------------------

def scene_tags(scene: dict) -> list[str]:
    tags = [f"People/{p}" for p in scene["people"]]
    found = subject_tags(scene["title"], scene["description"])
    if scene.get("occasions") is not None:  # set by hand: replaces what the words suggest
        found = ([f"Occasion/{o}" for o in scene["occasions"]] +
                 [t for t in found if not t.startswith("Occasion/")])
    tags += found
    place = [p.replace("/", "-").strip() for p in (scene.get("area"), scene.get("place")) if p]
    if place:
        tags.append("Place/" + "/".join(place))
    tags.append(f"Tape/{scene['tape']}")
    when, estimated = scene_date(scene)
    if not when or is_guess(scene):
        tags.append("Date/Undated")
    if when and estimated:
        tags.append("Date/Approximate")
    return tags


def scene_text(scene: dict, with_source: bool = True) -> tuple[str, str]:
    """Title and description as shown in the apps.

    ``with_source`` adds where the footage sits in the original tape file.
    The video files' own tags are written without it (see container_tags), so
    adding it did not mean rejoining every scene already on the share.
    """
    title = scene["title"] or f"Tape {scene['tape']} scene {scene['scene']}"
    parts = [scene["description"].strip()]
    if scene["people"]:
        parts.append("People: " + ", ".join(scene["people"]) + ".")
    note = date_note(scene)
    if note:
        parts.append(note)
    parts.append(f"From tape {scene['tape']}, scene {scene['scene']}.")
    if with_source:
        parts.append(source_note(scene))
    return title, " ".join(p for p in parts if p)


def _stamp(scene: dict, when: str) -> str:
    """Date and time to store. Midday, so no time zone moves it to another
    day, plus one minute per scene, so scenes that share a date keep their
    tape order in a timeline."""
    minutes = min(scene.get("order", scene["scene"]), 359)
    seconds = 30 if "order" in scene else 0
    return f"{when}T{12 + minutes // 60:02d}:{minutes % 60:02d}:{seconds:02d}"


def _bag(items: list[str], kind: str = "Bag") -> str:
    lis = "".join(f"<rdf:li>{escape(i)}</rdf:li>" for i in items)
    return f"<rdf:{kind}>{lis}</rdf:{kind}>"


def _alt(text: str) -> str:
    return f'<rdf:Alt><rdf:li xml:lang="x-default">{escape(text)}</rdf:li></rdf:Alt>'


def _gps_coord(value: float, hemispheres: str) -> str:
    """XMP's GPS form: degrees, decimal minutes and hemisphere ("34,8.8680N")."""
    hemi = hemispheres[0] if value >= 0 else hemispheres[1]
    value = abs(value)
    degrees = int(value)
    return f"{degrees},{(value - degrees) * 60:.4f}{hemi}"


def face_regions(names: list[str], size: tuple[int, int]) -> str:
    """MWG face regions, one per name, each covering the whole frame.

    The catalog knows who is in a scene, not where, so no position is
    guessed. Immich reads these regions from the sidecar ("import faces
    from metadata"), for videos too, and adds a named face per region,
    joined to the login's existing person of that name. Re-reading the
    sidecar replaces only faces that came from metadata, never the faces
    Immich found itself.
    """
    width, height = size
    lis = "".join(
        '<rdf:li><rdf:Description mwg-rs:Type="Face" '
        f'mwg-rs:Name="{escape(n, {chr(34): "&quot;"})}">'
        '<mwg-rs:Area stArea:x="0.5" stArea:y="0.5" stArea:w="1" stArea:h="1" '
        'stArea:unit="normalized"/></rdf:Description></rdf:li>'
        for n in names)
    return ('<mwg-rs:Regions rdf:parseType="Resource">'
            f'<mwg-rs:AppliedToDimensions stDim:w="{width}" stDim:h="{height}" stDim:unit="pixel"/>'
            f'<mwg-rs:RegionList><rdf:Bag>{lis}</rdf:Bag></mwg-rs:RegionList>'
            '</mwg-rs:Regions>')


def region_names(scene: dict, skip: list[str] | None = None) -> list[str]:
    """The scene's people, minus those whose face Immich already found."""
    leave = {n.casefold() for n in skip or []}
    return [n for n in scene["people"] if n.casefold() not in leave]


def parse_size(text: str) -> tuple[int, int]:
    """``640x480`` -> (640, 480)."""
    width, sep, height = text.lower().partition("x")
    if not sep or not width.isdigit() or not height.isdigit() or not int(width) or not int(height):
        raise ValueError(f"expected WIDTHxHEIGHT, e.g. 640x480, got {text!r}")
    return int(width), int(height)


def xmp_sidecar(scene: dict, with_source: bool = True,
                regions: tuple[tuple[int, int], list[str]] | None = None) -> str:
    """The scene's XMP sidecar. ``regions`` is (frame size, names) for
    whole-frame face regions; without names, no region block is written."""
    title, description = scene_text(scene, with_source)
    tags = scene_tags(scene)
    when, _ = scene_date(scene)
    fields = [f"<dc:title>{_alt(title)}</dc:title>",
              f"<dc:description>{_alt(description)}</dc:description>"]
    src = scene.get("source")
    if with_source and src:
        # dc:source: the resource this one is derived from.
        fields.append(f"<dc:source>{escape(src['file'])} {src['start_timecode']}-"
                      f"{src['end_timecode']}</dc:source>")
    if when:
        stamp = _stamp(scene, when)
        fields += [f"<exif:DateTimeOriginal>{stamp}</exif:DateTimeOriginal>",
                   f"<xmp:CreateDate>{stamp}</xmp:CreateDate>",
                   f"<photoshop:DateCreated>{when}</photoshop:DateCreated>"]
    if scene.get("gps"):
        fields += [f"<exif:GPSLatitude>{_gps_coord(scene['gps'][0], 'NS')}</exif:GPSLatitude>",
                   f"<exif:GPSLongitude>{_gps_coord(scene['gps'][1], 'EW')}</exif:GPSLongitude>"]
    if scene["people"]:
        fields.append(f"<Iptc4xmpExt:PersonInImage>{_bag(scene['people'])}"
                      "</Iptc4xmpExt:PersonInImage>")
    if tags:
        fields += [f"<digiKam:TagsList>{_bag(tags, 'Seq')}</digiKam:TagsList>",
                   f"<lr:hierarchicalSubject>{_bag([t.replace('/', '|') for t in tags])}"
                   "</lr:hierarchicalSubject>",
                   f"<dc:subject>{_bag(sorted({t.split('/', 1)[1] for t in tags}))}</dc:subject>"]
    # Only sidecars with regions declare their namespaces, so sidecars
    # without them stay byte-identical to earlier runs.
    extra = ""
    if regions and regions[1]:
        fields.append(face_regions(regions[1], regions[0]))
        extra = ('\n    xmlns:mwg-rs="http://www.metadataworkinggroup.com/schemas/regions/"'
                 '\n    xmlns:stDim="http://ns.adobe.com/xap/1.0/sType/Dimensions#"'
                 '\n    xmlns:stArea="http://ns.adobe.com/xmp/sType/Area#"')
    body = "\n   ".join(fields)
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<x:xmpmeta xmlns:x="adobe:ns:meta/">\n'
        ' <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">\n'
        '  <rdf:Description rdf:about=""\n'
        '    xmlns:dc="http://purl.org/dc/elements/1.1/"\n'
        '    xmlns:xmp="http://ns.adobe.com/xap/1.0/"\n'
        '    xmlns:exif="http://ns.adobe.com/exif/1.0/"\n'
        '    xmlns:photoshop="http://ns.adobe.com/photoshop/1.0/"\n'
        '    xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/"\n'
        '    xmlns:digiKam="http://www.digikam.org/ns/1.0/"\n'
        f'    xmlns:lr="http://ns.adobe.com/lightroom/1.0/"{extra}>\n'
        f"   {body}\n"
        "  </rdf:Description>\n"
        " </rdf:RDF>\n"
        "</x:xmpmeta>\n"
    )


def container_tags(scene: dict) -> dict[str, str]:
    title, description = scene_text(scene, with_source=False)
    tags = {"title": title, "description": description,
            "comment": f"Tape {scene['tape']}, clips {scene['first_clip']}-{scene['last_clip']}"}
    when, _ = scene_date(scene)
    if when:
        tags["creation_time"] = _stamp(scene, when)
    return tags


# ---- joining -------------------------------------------------------------------

def _streams(path: Path) -> list[dict]:
    ffprobe = require_tool("ffprobe")
    out = subprocess.run([ffprobe, "-v", "error", "-show_streams", "-of", "json", str(path)],
                         capture_output=True, text=True, check=True).stdout
    return [{k: s.get(k) for k in JOIN_KEYS + ("codec_type",)}
            for s in json.loads(out)["streams"] if s.get("codec_type") in ("video", "audio")]


def join_problem(paths: list[Path]) -> str | None:
    """Why the clips can't be joined by stream copy, or None when they can."""
    first = _streams(paths[0])
    for path in paths[1:]:
        if _streams(path) != first:
            return f"{path.name} has different stream settings from {paths[0].name}"
    return None


def _listing(paths: list[Path], keep: list[dict | None] | None = None) -> str:
    """The ffmpeg concat list: each clip, and the part of it to use when a
    stray fragment is left out (``keep``, see ``trim``)."""
    lines = []
    for i, p in enumerate(paths):
        # Absolute paths: ffmpeg resolves list entries against the list's own folder.
        lines.append("file '" + str(p.resolve()).replace("'", r"'\''") + "'")
        part = (keep[i] if keep else None) or {}
        if part.get("from") is not None:
            lines.append(f"inpoint {part['from']:.6f}")
        if part.get("to") is not None:
            stop = out_point(video_packets(p), part["to"])
            if stop is not None:
                lines.append(f"outpoint {stop:.6f}")
    return "".join(line + "\n" for line in lines)


def join_clips(paths: list[Path], dest: Path, tags: dict[str, str], work: Path,
               keep: list[dict | None] | None = None) -> None:
    """Concatenate clips into ``dest`` by stream copy, via a local work file."""
    ffmpeg = require_tool("ffmpeg")
    work.mkdir(parents=True, exist_ok=True)
    listing = work / (dest.stem + ".txt")
    listing.write_text(_listing(paths, keep))
    local = work / dest.name
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "concat", "-safe", "0",
           "-i", str(listing), "-map", "0:v", "-map", "0:a?", "-c", "copy",
           "-map_metadata", "-1", "-movflags", "+faststart"]
    for key, value in tags.items():
        cmd += ["-metadata", f"{key}={value}"]
    cmd.append(str(local))
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
        if result.returncode != 0:
            raise RuntimeError(f"ffmpeg failed on {dest.name}: {result.stderr.strip()}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        part, out = _fresh_part(dest)
        with out, local.open("rb") as src:
            shutil.copyfileobj(src, out, 1024 * 1024)
        os.replace(part, dest)
    finally:
        listing.unlink(missing_ok=True)
        local.unlink(missing_ok=True)


def scene_suffix(clip_files: list[str]) -> str:
    """Container for a joined scene: MOV when the clips are MOV (stream-copied
    DV, which MP4 cannot hold), MP4 otherwise."""
    suffixes = {Path(f).suffix.lower() for f in clip_files if f}
    return ".mov" if ".mov" in suffixes else ".mp4"


def _fresh_part(path: Path):
    """Open ``<path>.part`` as a brand-new file and return (part, file).

    Whatever already sits at that name (a leftover, or a link that points
    elsewhere, even at a source tape) is removed first, and the file is
    created exclusively without following links, so a write never lands
    anywhere but here.
    """
    part = path.with_name(path.name + ".part")
    if os.path.lexists(part):
        part.unlink()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    return part, os.fdopen(os.open(part, flags, 0o644), "wb")


def _write_text(path: Path, text: str) -> None:
    part, out = _fresh_part(path)
    with out:
        out.write(text.encode())
    os.replace(part, path)


def _fingerprint(scene: dict, paths: list[Path], xmp: str, tags: dict) -> str:
    h = hashlib.sha256()
    for p in paths:
        st = p.stat()
        h.update(f"{p.name}:{st.st_size}:{st.st_mtime_ns}".encode())
    h.update(json.dumps(tags, sort_keys=True).encode())
    if scene.get("keep"):  # which part of each clip is joined
        h.update(json.dumps(scene["keep"], sort_keys=True).encode())
    h.update(xmp.encode())
    return h.hexdigest()[:16]


def build_tape(tape_dir: Path, dest_root: Path, tape_guess: dict | None = None,
               dry_run: bool = False, raw_tapes: list[Path] | None = None,
               region_size: tuple[int, int] | None = None,
               skip_faces: dict[str, list[str]] | None = None,
               edits: dict[int, dict] | None = None) -> dict:
    """Write one tape's scene videos and sidecars. Returns counts.

    With ``region_size``, each sidecar also gets whole-frame face regions
    for the scene's people, except names ``skip_faces`` lists for that
    scene file (people Immich already found on it). ``edits`` are the
    family's edits for this tape (scene number -> fields).
    """
    manifest_path = tape_dir / "clips.json"
    manifest = json.loads(manifest_path.read_text())
    clip_dir = Path(manifest.get("clips_dir") or tape_dir)
    stem = Path(manifest["source"]["file"]).stem
    out_dir = dest_root / stem
    # Never write through a linked folder, nor beside or below the raw tapes.
    if out_dir.is_symlink():
        raise RuntimeError(f"{out_dir} is a link; scene folders must be real folders")
    check_out_root(out_dir, raw_tapes or [])
    # Joins happen in a local temp folder: the batch output is scanned by
    # Immich, which must never see a half-written video.
    work = Path(tempfile.mkdtemp(prefix=f"homevideo-scenes-{stem}-"))
    # Fingerprints describe the last build's destination only.
    same_dest = (manifest.get("scenes_dir") and
                 Path(manifest["scenes_dir"]).resolve() == out_dir.resolve())
    previous = {s["scene"]: s for s in manifest.get("scenes") or []} if same_dest else {}
    counts = {"written": 0, "retagged": 0, "unchanged": 0, "skipped": 0, "undated": 0,
              "stale": 0}
    records = []
    for scene in plan_tape(manifest, tape_guess, edits):
        name = f"{stem}_scene{scene['scene']:03d}{scene_suffix(scene['clip_files'])}"
        paths = [clip_dir / f for f in scene["clip_files"] if f]
        missing = [p.name for p in paths if not p.exists()]
        record = {k: scene[k] for k in ("scene", "first_clip", "last_clip", "date",
                                        "date_source", "date_estimate", "people")}
        record.update(file=name, tags=scene_tags(scene), source=scene["source"])
        if scene.get("keep"):
            record["left_out"] = [
                {"clip": scene["first_clip"] + i, **part}
                for i, part in enumerate(scene["keep"]) if part]
        if scene_date(scene)[0] is None:
            counts["undated"] += 1
        if missing or not paths:
            record["problem"] = f"missing clips: {', '.join(missing) or 'none listed'}"
            counts["skipped"] += 1
            records.append(record)
            continue
        regions = None
        if region_size:
            regions = (region_size, region_names(scene, (skip_faces or {}).get(name)))
        xmp = xmp_sidecar(scene, regions=regions)
        tags = container_tags(scene)
        stamp = _fingerprint(scene, paths, xmp, tags)
        # The video depends only on its clips and its own tags; the sidecar
        # can change without a rejoin. Records from before this split carry
        # only the combined stamp, made with a sidecar that had no source line.
        video = _fingerprint(scene, paths, "", tags)
        dest = out_dir / name
        sidecar = out_dir / (name + ".xmp")
        before = previous.get(scene["scene"], {})
        video_ok = ("problem" not in before and dest.exists() and (
            before.get("video_fingerprint") == video or
            ("video_fingerprint" not in before and before.get("fingerprint") ==
             _fingerprint(scene, paths, xmp_sidecar(scene, with_source=False), tags))))
        if video_ok:
            record.update(fingerprint=stamp, video_fingerprint=video)
            if before.get("fingerprint") == stamp and sidecar.exists():
                counts["unchanged"] += 1
            else:
                if not dry_run:
                    _write_text(sidecar, xmp)  # metadata only: no rejoin
                counts["retagged"] += 1
            records.append(record)
            continue
        if not dry_run:
            problem = join_problem(paths)
            if problem:
                record["problem"] = problem
                counts["skipped"] += 1
                records.append(record)
                continue
            join_clips(paths, dest, tags, work, scene.get("keep"))
            _write_text(out_dir / (name + ".xmp"), xmp)
        # Only a scene that was written keeps a fingerprint, so a skipped one
        # is checked again on the next run.
        record.update(fingerprint=stamp, video_fingerprint=video)
        counts["written"] += 1
        records.append(record)
    shutil.rmtree(work, ignore_errors=True)
    # Scene files an earlier run wrote here that the new plan no longer has
    # (events merged or split). Deleting output on the share is the owner's call,
    # so they are listed, kept across runs until gone, and never removed here.
    current = {r["file"] for r in records}
    earlier = set(manifest.get("stale_scene_files") or [])
    if same_dest:
        earlier |= {s.get("file") for s in manifest.get("scenes") or [] if s.get("file")}
    stale = sorted(f for f in earlier - current
                   if (out_dir / f).exists() or (out_dir / (f + ".xmp")).exists())
    counts["stale"] = len(stale)
    if not dry_run:
        latest = json.loads(manifest_path.read_text())
        latest["scenes"] = records
        latest["scenes_dir"] = str(out_dir)
        if stale:
            latest["stale_scene_files"] = stale
        else:
            latest.pop("stale_scene_files", None)
        _write_text(manifest_path, json.dumps(latest, indent=2) + "\n")
    return counts


def load_manifests(out_root: Path) -> dict[str, tuple[Path, dict]]:
    """Tape stem -> (tape folder, manifest), for every tape that has events."""
    manifests = {}
    for path in sorted(out_root.glob("*/clips.json"), key=lambda p: _natural(p.parent.name)):
        try:
            manifest = json.loads(path.read_text())
        except ValueError:
            continue
        if manifest.get("events"):
            manifests[Path(manifest["source"]["file"]).stem] = (path.parent, manifest)
    return manifests


def tape_guesses(manifests: dict[str, tuple[Path, dict]],
                 undated_span: tuple[str, str] | None = None) -> dict[str, dict | None]:
    """Whole-tape date estimate for each tape with no dated clip at all.

    With ``undated_span``, tapes that neither their own clips nor their
    numbered neighbours can date get a rough guess spread over that span.
    """
    spans = {}
    for stem, (_, manifest) in manifests.items():
        days = [c["recorded_at"][:10] for c in manifest["clips"] if c.get("recorded_at")]
        if days:
            spans[stem] = (min(days), max(days))
    guesses = {stem: None if stem in spans else tape_estimate(stem, spans) for stem in manifests}
    if undated_span:
        left = [s for s in manifests if s not in spans and guesses[s] is None]
        sizes = {s: len(manifests[s][1].get("events") or []) for s in left}
        guesses.update(decade_guesses(left, sizes, undated_span))
    return guesses


def parse_span(text: str) -> tuple[str, str]:
    """``1990-01-01:1999-12-31`` -> ("1990-01-01", "1999-12-31")."""
    low, sep, high = text.partition(":")
    if not sep or date.fromisoformat(low) >= date.fromisoformat(high):
        raise ValueError(f"expected START:END dates, START before END, got {text!r}")
    return low, high


def run(out_root: Path, dest_root: Path, tapes: list[str] | None = None,
        dry_run: bool = False, undated_span: tuple[str, str] | None = None,
        region_size: tuple[int, int] | None = None,
        skip_faces: dict[str, list[str]] | None = None,
        edits_file: Path | None = None) -> int:
    manifests = load_manifests(out_root)
    try:
        edits = load_edits(edits_file)
    except (OSError, ValueError) as exc:
        print(f"error: --edits: {exc}", flush=True)
        return 2
    unknown = sorted(set(edits) - set(manifests))
    if unknown:
        print(f"warning: edits name tapes with no clips.json: {', '.join(unknown)}", flush=True)
    # The raw tapes are read-only: never write scenes beside or below them.
    raw = [Path(m["source"].get("path") or m["source"]["file"]) for _, m in manifests.values()]
    try:
        check_out_root(dest_root, raw)
    except RuntimeError as exc:
        print(f"error: {exc}", flush=True)
        return 2
    guesses = tape_guesses(manifests, undated_span)
    failures = 0
    for stem, (tape_dir, _) in manifests.items():
        if tapes and stem not in tapes:
            continue
        guess = guesses[stem]
        try:
            counts = build_tape(tape_dir, dest_root, guess, dry_run, raw,
                                region_size, skip_faces, edits.get(stem))
            note = ""
            if guess:
                kind = "guessed" if guess["precision"] == "guess" else "estimated"
                note = f" (whole tape {kind}: {guess['between'][0]} to {guess['between'][1]})"
            print(f"[{stem}] {counts['written']} written, {counts['retagged']} sidecar-only, "
                  f"{counts['unchanged']} unchanged, "
                  f"{counts['skipped']} skipped, {counts['undated']} undated{note}", flush=True)
            if counts["stale"]:
                print(f"[{stem}] {counts['stale']} old scene file(s) no longer match an event; "
                      "listed in clips.json under stale_scene_files, not deleted", flush=True)
        except (RuntimeError, OSError, ValueError, KeyError) as exc:
            failures += 1
            print(f"[{stem}] error: {exc}", flush=True)
    return 1 if failures else 0
