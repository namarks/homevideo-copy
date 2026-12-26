"""The scenes, as the site shows them: pipeline records plus the family's edits.

The pipeline records live in ``OUT/<tape>/clips.json``: events give the title
and description, the ``scenes`` list says which scene videos were written,
with their date (or date estimate), people and tags. A scene is shown only if
its video was written without a problem.

Edits made on the site are layered on top, field by field, so a later run of
the pipeline still shows through wherever nobody has edited.
"""

from __future__ import annotations

import json
import re
import threading
import time
from datetime import date
from pathlib import Path

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]

# Fields the family can edit, and how each is checked.
EDITABLE = ("title", "description", "location", "area", "gps", "date", "date_approximate",
            "people", "occasions")
DATE_RE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?$")


def natural_key(text: str) -> list:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", text)]


def scene_id(tape: str, scene: int) -> str:
    return f"{tape}:{scene}"


def _check_date(value: str) -> str:
    if not DATE_RE.match(value):
        raise ValueError("date must look like 1994, 1994-07 or 1994-07-04")
    parts = [int(p) for p in value.split("-")]
    date(parts[0], parts[1] if len(parts) > 1 else 1, parts[2] if len(parts) > 2 else 1)
    if not 1900 <= parts[0] <= date.today().year:
        raise ValueError("year out of range")
    return value


def _names(value, what: str, limit: int = 40) -> list[str]:
    if not isinstance(value, list) or len(value) > limit:
        raise ValueError(f"{what} must be a list of at most {limit} names")
    out = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{what} must be text")
        item = " ".join(item.split())
        if not item or len(item) > 60:
            raise ValueError(f"each of {what} must be 1-60 characters")
        if item.lower() not in (o.lower() for o in out):
            out.append(item)
    return out


_NUM = r"[-+]?\d{1,3}(?:\.\d+)?"
_DMS = re.compile(r"(\d{1,3})\s*°\s*(?:(\d{1,2}(?:\.\d+)?)\s*['′]\s*)?"
                  r"(?:(\d{1,2}(?:\.\d+)?)\s*[\"″]\s*)?([NSEW])", re.IGNORECASE)


def parse_gps(value) -> list[float]:
    """[lat, lon] from "34.1478, -118.1445", a maps link holding them
    (Google "@lat,lon" or "q=lat,lon", Apple "ll=lat,lon"), or degrees,
    minutes and seconds such as 34°08'52.1"N 118°08'40.2"W."""
    if isinstance(value, list) and len(value) == 2:
        lat, lon = (float(v) for v in value)
    else:
        text = str(value).strip()
        dms = _DMS.findall(text)
        m = re.search(rf"(?:@|[?&](?:q|ll|query|sll)=)({_NUM}),\s*({_NUM})", text)
        m = m or re.fullmatch(rf"\s*({_NUM})\s*[, ]\s*({_NUM})\s*", text)
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
        elif len(dms) == 2:
            vals = {}
            for deg, mins, secs, hemi in dms:
                v = float(deg) + float(mins or 0) / 60 + float(secs or 0) / 3600
                hemi = hemi.upper()
                vals["lat" if hemi in "NS" else "lon"] = -v if hemi in "SW" else v
            if set(vals) != {"lat", "lon"}:
                raise ValueError("GPS needs one N/S and one E/W value")
            lat, lon = vals["lat"], vals["lon"]
        else:
            raise ValueError("GPS should look like 34.1478, -118.1445 or be a maps link")
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        raise ValueError("GPS is out of range")
    return [round(lat, 6), round(lon, 6)]


def check_edit(field: str, value):
    """The cleaned value for an edit, or ValueError."""
    if field not in EDITABLE:
        raise ValueError(f"{field} cannot be edited")
    if value is None:
        return None  # back to the pipeline's value
    if field in ("people", "occasions"):
        return _names(value, field)
    if field == "gps":
        return parse_gps(value) if value not in ("", []) else None
    if field == "date_approximate":
        if not isinstance(value, bool):
            raise ValueError("date_approximate must be true or false")
        return value
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    value = value.strip()
    if field == "date":
        return _check_date(value) if value else None
    limit = 200 if field in ("title", "location", "area") else 4000
    if len(value) > limit:
        raise ValueError(f"{field} is longer than {limit} characters")
    return value


def date_label(when: str | None, precision: str | None) -> str:
    """How a date reads on a card: 'Sep 14, 1996', 'about Sep 1996', 'Date unknown'."""
    if not when or precision in (None, "guess"):
        return "Date unknown"
    parts = when.split("-")
    year = parts[0]
    month = MONTHS[int(parts[1]) - 1] if len(parts) > 1 else None
    day = int(parts[2]) if len(parts) > 2 else None
    if precision == "day":
        exact = f"{month} {day}, {year}" if day else (f"{month} {year}" if month else year)
        return exact
    if precision == "month":
        return f"about {month} {year}" if month else f"about {year}"
    if precision == "before":
        return f"before {month} {day}, {year}"
    if precision == "after":
        return f"after {month} {day}, {year}"
    return f"about {year}"


def _pipeline_date(record: dict) -> tuple[str | None, str | None]:
    """(date, precision) from a scene record.

    precision: 'day' for a date read from the tape, 'month'/'year'/'before'/
    'after' for an estimate, 'guess' for a placeholder from tape order only.
    """
    if record.get("date"):
        if record.get("date_source") == "on-screen-inherited":
            return record["date"][:10], "month"
        return record["date"][:10], "day"
    est = record.get("date_estimate") or {}
    if not est.get("date"):
        return None, None
    precision = est.get("precision")
    if precision == "range":
        precision = "year"
    return est["date"][:10], precision


def _tag_values(tags: list[str], kind: str) -> list[str]:
    return [t.split("/", 1)[1] for t in tags or [] if t.startswith(kind + "/")]


def _clock(clip: dict) -> str | None:
    """When a clip was filmed, to the second, if the camera recorded it.

    Only DV timestamps carry a real time of day; dates read off the screen
    or estimated have none worth showing."""
    when = clip.get("recorded_at") or ""
    if clip.get("recorded_at_source") == "dv-timestamp" and len(when) >= 19 and "T" in when:
        return when[:19]
    return None


def _timecode(seconds: float) -> str:
    seconds = int(round(seconds))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _cover(thumbs: list[str | None]) -> int:
    """Which clip's keyframe to show for a scene: the largest JPEG.

    A dark or blank frame compresses to almost nothing, so file size is a
    cheap stand-in for "has something to see". Ties go to the middle clip."""
    middle = (len(thumbs) - 1) // 2
    best, best_size = middle, -1
    for i in sorted(range(len(thumbs)), key=lambda i: abs(i - middle)):
        try:
            size = Path(thumbs[i]).stat().st_size if thumbs[i] else -1
        except OSError:
            size = -1
        if size > best_size:
            best, best_size = i, size
    return best


class Library:
    """Scenes read from the pipeline output, reloaded when a clips.json changes."""

    def __init__(self, out_root: Path, media_root: Path | None = None,
                 exclude: list[str] | None = None):
        self.out_root = Path(out_root)
        self.media_root = Path(media_root) if media_root else None
        self.exclude = set(exclude or [])
        self._lock = threading.Lock()
        self._tapes: dict[Path, tuple[int, list[dict]]] = {}  # clips.json -> (mtime, scenes)
        self._checked = 0.0
        self.min_interval = 2.0  # seconds between looks at the manifests
        self.scenes: dict[str, dict] = {}

    def _manifests(self) -> list[Path]:
        return sorted(self.out_root.glob("*/clips.json"), key=lambda p: natural_key(p.parent.name))

    def refresh(self) -> bool:
        """Reload the tapes whose clips.json changed. True when anything changed.

        Cheap enough to call on every request: it looks at the files at most
        every ``min_interval`` seconds, re-reads only changed manifests, and a
        request that arrives while another one reloads keeps the current
        scenes instead of waiting. A manifest that can't be read (say, half
        written) keeps its tape's previous scenes and is tried again later."""
        now = time.monotonic()
        if now - self._checked < self.min_interval and self._tapes:
            return False
        if not self._lock.acquire(blocking=not self._tapes):
            return False
        try:
            self._checked = time.monotonic()
            changed = False
            seen = set()
            for path in self._manifests():
                seen.add(path)
                try:
                    mtime = path.stat().st_mtime_ns
                except OSError:
                    continue
                cached = self._tapes.get(path)
                if cached and cached[0] == mtime:
                    continue
                try:
                    manifest = json.loads(path.read_text())
                except (OSError, ValueError):
                    continue  # mid-write: keep what we had, look again next time
                self._tapes[path] = (mtime, self._tape_scenes(path.parent, manifest))
                changed = True
            for gone in set(self._tapes) - seen:
                del self._tapes[gone]
                changed = True
            if changed:
                self.scenes = {s["id"]: s for _, (_, scenes) in
                               sorted(self._tapes.items(), key=lambda kv: natural_key(kv[0].parent.name))
                               for s in scenes}
            return changed
        finally:
            self._lock.release()

    def _tape_scenes(self, tape_dir: Path, manifest: dict) -> list[dict]:
        stem = Path((manifest.get("source") or {}).get("file") or tape_dir.name).stem
        if stem in self.exclude or tape_dir.name in self.exclude:
            return []
        clips = manifest.get("clips") or []
        events = {e["event"]: e for e in manifest.get("events") or []}
        scenes_dir = manifest.get("scenes_dir")
        out = []
        for record in manifest.get("scenes") or []:
            if not record.get("file") or record.get("problem"):
                continue
            event = events.get(record["scene"], {})
            first = record.get("first_clip") or event.get("first_clip")
            last = record.get("last_clip") or event.get("last_clip")
            if not first or not last:
                continue
            inside = clips[first - 1:last]
            offsets, durations, clocks, at = [], [], [], 0.0
            thumbs, frames, frame_paths, on_tape = [], [], [], []
            in_video, before = [], 0.0
            for ci, clip in enumerate(inside):
                part = used_part(clip)
                on_tape.append([round(float(clip.get("start", 0)) + part[0], 2),
                                round(part[1] - part[0], 2)])
                length = float(clip.get("duration") or (clip.get("end", 0) - clip.get("start", 0)))
                offsets.append(round(at, 2))
                durations.append(round(length, 2))
                clocks.append(_clock(clip))
                stills = clip.get("keyframes") or []
                thumbs.append(str(tape_dir / stills[0]) if stills else None)
                # Keyframes sit evenly inside each clip (batch's keyframe_times; one cut in
                # two later says where its own are), so their place in the scene is known
                # without reading the video.
                said = clip.get("keyframe_times")
                for k, still in enumerate(stills):
                    into = said[k] if said else length * (k + 0.5) / len(stills)
                    frames.append([round(at + into, 2), ci])
                    frame_paths.append(str(tape_dir / still))
                    in_video.append(round(before + into - part[0], 2)
                                    if part[0] <= into < part[1] else None)
                at += length
                before += part[1] - part[0]
            when, precision = _pipeline_date(record)
            title = (event.get("title") or "").strip()
            source = record.get("source") or {}
            tags = record.get("tags") or []
            out.append({
                "id": scene_id(stem, record["scene"]),
                "tape": stem,
                "scene": record["scene"],
                "title": title or f"Tape {stem} scene {record['scene']}",
                "blank": title.lower() == "blank or noise",
                "cover": _cover(thumbs),
                "description": (event.get("description") or "").strip(),
                "setting": (event.get("setting") or "").strip(),
                "location": (event.get("location") or "").strip(),
                "area": "",
                "gps": None,
                "people": list(record.get("people") or []),
                "occasions": _tag_values(tags, "Occasion"),
                "activities": _tag_values(tags, "Activity"),
                "date": when,
                "date_precision": precision,
                # Why the pipeline thinks so, for the labelling screen.
                "date_source": record.get("date_source") if record.get("date") else None,
                "date_basis": (record.get("date_estimate") or {}).get("basis")
                if not record.get("date") else None,
                "date_between": (record.get("date_estimate") or {}).get("between")
                if not record.get("date") else None,
                "date_confidence": (record.get("date_estimate") or {}).get("confidence")
                if not record.get("date") else None,
                "duration": round(at, 1),
                "first_clip": first,
                "last_clip": last,
                "clip_offsets": offsets,
                "clip_durations": durations,
                "clip_clock": clocks,
                "frames": frames,
                "source": {"file": source.get("file"),
                           "start": _timecode(source["start"]) if "start" in source else None,
                           "end": _timecode(source["end"]) if "end" in source else None},
                # Server-side only (stripped before sending):
                "_thumbs": thumbs,
                "_frames": frame_paths,
                "_in_video": in_video,  # each still's second in the video (None: trimmed away)
                "_on_tape": on_tape,  # each clip's place on the tape: [start, seconds]
                "_video": self._video_path(stem, scenes_dir, record["file"]),
            })
        return out

    def _video_path(self, stem: str, scenes_dir: str | None, name: str) -> Path | None:
        if self.media_root:
            folder = Path(scenes_dir).name if scenes_dir else stem
            return self.media_root / folder / name
        return Path(scenes_dir) / name if scenes_dir else None

    def folders(self) -> list[Path]:
        """Where the tapes' videos are kept: ``media_root``, or the folders the tapes'
        own folders are in."""
        if self.media_root:
            return [self.media_root]
        return sorted({s["_video"].parent.parent for s in self.scenes.values() if s["_video"]})

    def manifest(self, tape: str) -> dict:
        """What clips.json says of a tape the library shows, read now."""
        path = next(p for p, (_, scenes) in self._tapes.items() if scenes and scenes[0]["tape"] == tape)
        return json.loads(path.read_text())

    def cut_from(self, tape: str) -> tuple[int, bool]:
        """The highest scene number a tape has ever used, and whether it is a tape its
        videos were cut from (not a compilation taken over as it was)."""
        manifest = self.manifest(tape)
        records = manifest.get("scenes") or []
        files = [r.get("file") for r in records] + (manifest.get("stale_scene_files") or [])
        numbers = [*(r["scene"] for r in records), *(e["event"] for e in manifest.get("events") or []),
                   *(int(m[1]) for m in (re.search(r"_scene(\d+)\.\w+$", str(f)) for f in files) if m)]
        return max(numbers), not (manifest.get("settings") or {}).get("compilation")

    def get(self, sid: str) -> dict | None:
        self.refresh()
        return self.scenes.get(sid)


def used_part(clip: dict) -> tuple[float, float]:
    """Which part of a clip (seconds from its start) its scene video has: all of it,
    or what ``keep`` says to use when a stray fragment is left out."""
    length = float(clip.get("duration") or (clip.get("end", 0) - clip.get("start", 0)))
    keep = clip.get("keep") or {}
    start = float(keep.get("from") or 0.0)
    stop = float(keep["to"]) if keep.get("to") is not None else length
    return start, max(start, stop)


def apply_edits(scene: dict, edits: dict) -> dict:
    """Scene as shown: pipeline values with the family's edits on top."""
    shown = {k: v for k, v in scene.items() if not k.startswith("_")}
    edited = []
    for field, value in edits.items():
        # (``people_ids`` is no field: it says who the names of ``people`` are,
        # `Store.current_edits`; the site puts their names of today in the list.)
        if field in ("date", "date_approximate", "people_ids"):
            continue
        shown[field] = value
        edited.append(field)
    if "title" in edits:
        shown["blank"] = False
    if "date" in edits or "date_approximate" in edits:
        when = edits.get("date", scene["date"])
        if "date" in edits:
            edited.append("date")
        approx = edits.get("date_approximate")
        if when is None:
            precision = None
        elif approx is True:
            precision = "month" if len(when) > 4 else "year"
        elif approx is False or "date" in edits:
            precision = "day"
        else:
            precision = scene["date_precision"]
        shown["date"], shown["date_precision"] = when, precision
    precision = shown["date_precision"]
    when = shown["date"] if precision not in (None, "guess") else None
    shown["year"] = int(when[:4]) if when else None
    shown["decade"] = f"{when[:3]}0s" if when else None
    shown["date_label"] = date_label(shown["date"], precision)
    shown["approximate"] = precision not in ("day", None)
    shown["edited"] = sorted(set(edited))
    return shown
