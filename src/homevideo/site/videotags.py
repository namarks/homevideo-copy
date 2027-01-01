"""What a phone's or a camera's video says about itself: when, with what and where.

Phones write it as tags that ffprobe shows. Cameras (Sony's) write an XML text of their
own at the end of an MP4, which ffprobe passes over, so that is read here, and only it:
a video of many gigabytes takes a few short reads.
"""

from __future__ import annotations

import json
import re
import struct
import subprocess
import xml.etree.ElementTree as ET

from ..tools import find_tool

LIMIT = 4 << 20  # never read more than this of one box

# ISO 6709, as phones write where a video was taken: "+37.7749-122.4194+050.000/".
_ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")
_WHEN = re.compile(r"(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d(?:\.\d+)?)(?:([+-]\d\d):?(\d\d))?$")


def says(path: str) -> dict:
    """{"taken", "camera", "lens", "software", "gps": {"lat", "lon"}} as homevideo.site.exif
    says it of a photo, leaving out what the video doesn't say. ``taken`` is what the clock
    read where it was taken: a time that is only given in UTC (every MP4 has one) is no
    answer, as nothing says where that was. OSError: it could not be read, so ask again."""
    tool = find_tool("ffprobe")
    if not tool:
        raise OSError("ffprobe is needed to read what a video says")
    with open(path, "rb") as fh:  # (unreachable share: OSError, not "it says nothing")
        own = _camera(fh)
    try:
        done = subprocess.run([tool, "-v", "error", "-print_format", "json",
                               "-show_entries", "format_tags", str(path)],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=60, check=True)
        tags = (json.loads(done.stdout or "{}").get("format") or {}).get("tags") or {}
    except (subprocess.SubprocessError, ValueError) as exc:
        raise OSError(f"ffprobe could not read {path}") from exc
    return {**own, **_phone({k.lower(): str(v).strip() for k, v in tags.items()})}


def _phone(tags: dict) -> dict:
    """iPhone: com.apple.quicktime.*; Android and others: location."""
    apple = {k[20:]: v for k, v in tags.items() if k.startswith("com.apple.quicktime.")}
    points = (parse_iso6709(v or "") for v in
              (apple.get("location.iso6709"), tags.get("location"), tags.get("location-eng")))
    return _some(taken=_when(apple.get("creationdate")), camera=_name(apple.get("make"), apple.get("model")),
                 software=apple.get("software"), gps=next((p for p in points if p), None))


def _some(**values) -> dict:
    return {k: v for k, v in values.items() if v}


def _when(text: str | None) -> str | None:
    """"2026-03-03T08:30:00+0900" -> "2026-03-03T08:30:00+09:00"; None for UTC ("...Z")."""
    m = _WHEN.match((text or "").strip())
    if not m or m[1].startswith("0000"):
        return None
    return f"{m[1]}T{m[2]}" + (f"{m[3]}:{m[4]}" if m[3] else "")


def _name(make: str | None, model: str | None) -> str | None:
    make, model = (make or "").strip(), (model or "").strip()
    if not make or not model:
        return model or make or None
    return model if model.lower().startswith(make.lower().split()[0]) else f"{make} {model}"


def parse_iso6709(text: str) -> dict | None:
    """{"lat", "lon"} from an ISO 6709 point in decimal degrees, or None."""
    m = _ISO6709.match((text or "").strip())
    return _point(float(m.group(1)), float(m.group(2))) if m else None


def _point(lat: float, lon: float) -> dict | None:
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return {"lat": round(lat, 6), "lon": round(lon, 6)}


# ---- a camera's own text -----------------------------------------------------

def _boxes(fh, pos: int, end: int):
    """(kind, where what is in it starts, where it ends) of each box from ``pos``."""
    for _ in range(1000):
        if pos + 8 > end:
            return
        fh.seek(pos)
        head = fh.read(16)
        if len(head) < 8:
            return
        size, kind = struct.unpack(">I4s", head[:8])
        start = 8
        if size == 1 and len(head) == 16:
            size, start = struct.unpack(">Q", head[8:])[0], 16
        elif size == 0:
            size = end - pos
        if size < start or pos + size > end:
            return
        yield kind, pos + start, pos + size
        pos += size


def _camera(fh) -> dict:
    """What the XML in a camera's MP4 says ({} when there is none, or it isn't whole)."""
    end = fh.seek(0, 2)
    for kind, start, stop in _boxes(fh, 0, end):
        if kind != b"meta":
            continue
        for inner, at, to in _boxes(fh, start + 4, stop):  # (after its version and flags)
            if inner == b"xml " and 4 < to - at <= LIMIT:
                fh.seek(at + 4)
                text = fh.read(to - at - 4).strip(b"\0 \r\n")
                # (A camera's text has no document type: one that does is not opened.)
                if b"NonRealTimeMeta" not in text or b"<!DOCTYPE" in text or b"<!ENTITY" in text:
                    continue
                try:
                    return _xml(ET.fromstring(text))
                except (ET.ParseError, ValueError, LookupError):
                    return {}
    return {}


def _xml(root: ET.Element) -> dict:
    named: dict[str, dict] = {}
    place: dict[str, str] = {}
    for el in root.iter():
        name = el.tag.rpartition("}")[2]
        named.setdefault(name, el.attrib)
        if name == "Group" and el.get("name") == "ExifGPS":
            place = {item.get("name", ""): item.get("value", "") for item in el}
    device = named.get("Device", {})
    lat, lon = (_degrees(place.get(k), place.get(f"{k}Ref")) for k in ("Latitude", "Longitude"))
    # (Status V: the camera had no fix.)
    at = None if lat is None or lon is None or place.get("Status") == "V" else _point(lat, lon)
    return _some(taken=_when(named.get("CreationDate", {}).get("value")),
                 camera=_name(device.get("manufacturer"), device.get("modelName")),
                 lens=named.get("Lens", {}).get("modelName", "").strip(), gps=at)


def _degrees(text: str | None, ref: str | None) -> float | None:
    """"10:30:00.000", "S" -> -10.5"""
    try:
        d, m, s = (float(x) for x in (text or "").split(":"))
    except ValueError:
        return None
    value = d + m / 60 + s / 3600
    return -value if (ref or "").upper() in ("S", "W") else value
