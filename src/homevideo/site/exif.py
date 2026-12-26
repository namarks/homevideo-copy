"""A photo's details read from the file itself (standard library only).

``read(path)`` finds the EXIF block and any XMP packet in JPEG, HEIC/HEIF/AVIF,
PNG and TIFF-based files (DNG, Panasonic RW2 and most camera raws), reading only
the parts it needs. ``summary(raw)`` turns them into what a person wants to see:
when, where (GPS), camera and lens, settings, caption and keywords.

Nothing here raises on a broken or unknown file: it just finds less.
"""

from __future__ import annotations

import html
import re
import struct
from pathlib import Path

LIMIT = 8 << 20  # never read more than this from one file

# EXIF tag numbers -> names (only the ones shown).
TAGS = {
    0x010E: "ImageDescription", 0x010F: "Make", 0x0110: "Model", 0x0112: "Orientation",
    0x0100: "ImageWidth", 0x0101: "ImageLength", 0x0131: "Software", 0x0132: "DateTime",
    0x013B: "Artist", 0x02BC: "XMP", 0x8769: "ExifIFD", 0x8825: "GPSIFD", 0x002E: "JpgFromRaw",
    0x829A: "ExposureTime", 0x829D: "FNumber", 0x8827: "ISO", 0x9003: "DateTimeOriginal",
    0x9011: "OffsetTimeOriginal", 0x9291: "SubSecTimeOriginal", 0x9209: "Flash",
    0x920A: "FocalLength", 0xA002: "PixelXDimension", 0xA003: "PixelYDimension",
    0xA405: "FocalLengthIn35mmFilm", 0xA433: "LensMake", 0xA434: "LensModel",
}
GPS_TAGS = {1: "GPSLatitudeRef", 2: "GPSLatitude", 3: "GPSLongitudeRef", 4: "GPSLongitude",
            5: "GPSAltitudeRef", 6: "GPSAltitude"}
SIZES = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8}
TIFF_MAGIC = (b"II*\x00", b"MM\x00*", b"IIU\x00", b"IIRO", b"IIRS")


def read(path: str | Path, strict: bool = False) -> dict:
    """{"exif": {name: value}, "xmp": str | None} from the file (empty when unknown).
    ``strict``: a file that cannot be opened or read through raises OSError, so a
    caller that keeps the answer can tell "nothing in it" from "could not look"."""
    out: dict = {"exif": {}, "xmp": None}
    try:
        with open(path, "rb") as fh:
            head = fh.read(16)
            fh.seek(0)
            if head[:2] == b"\xff\xd8":
                _jpeg(fh, out)
            elif head[4:8] == b"ftyp":
                _isobmff(fh, out)
            elif head[:8] == b"\x89PNG\r\n\x1a\n":
                _png(fh, out)
            elif head[:4] in TIFF_MAGIC:
                data = fh.read(LIMIT)
                out["exif"] = parse_tiff(data)
                raw_jpeg = out["exif"].pop("JpgFromRaw", None)  # RW2: EXIF sits in its JPEG
                if isinstance(raw_jpeg, bytes):
                    inner = _jpeg_bytes(raw_jpeg)
                    out["exif"] = {**inner["exif"], **{k: v for k, v in out["exif"].items()
                                                       if k not in inner["exif"]}}
    except OSError:
        if strict:
            raise
    except (ValueError, struct.error, IndexError):
        pass
    packet = out["exif"].pop("XMP", None)  # TIFF/DNG keep XMP in tag 700
    if isinstance(packet, bytes) and out["xmp"] is None:
        out["xmp"] = packet.decode("utf-8", "replace").strip("\x00 \n") or None
    return out


# ---- containers --------------------------------------------------------------

def _jpeg(fh, out: dict) -> None:
    fh.seek(2)
    for _ in range(200):
        marker = fh.read(2)
        if len(marker) < 2 or marker[0] != 0xFF:
            return
        if marker[1] in (0xD9, 0xDA):  # end of image / start of the picture data
            return
        if 0xD0 <= marker[1] <= 0xD7 or marker[1] == 0x01:
            continue
        size = struct.unpack(">H", fh.read(2))[0]
        if size < 2:
            return
        if marker[1] == 0xE1:
            seg = fh.read(size - 2)
            _app1(seg, out)
        else:
            fh.seek(size - 2, 1)


def _jpeg_bytes(data: bytes) -> dict:
    import io
    out: dict = {"exif": {}, "xmp": None}
    try:
        _jpeg(io.BytesIO(data), out)
    except (ValueError, struct.error, IndexError):
        pass
    return out


def _app1(seg: bytes, out: dict) -> None:
    if seg.startswith(b"Exif\x00\x00") and not out["exif"]:
        out["exif"] = parse_tiff(seg[6:])
    elif seg.startswith(b"http://ns.adobe.com/xap/1.0/\x00") and out["xmp"] is None:
        out["xmp"] = seg.split(b"\x00", 1)[1].decode("utf-8", "replace")


def _boxes(data: bytes, start: int = 0, end: int | None = None):
    """(type, payload start, payload end) for each ISO box in data[start:end]."""
    end = len(data) if end is None else end
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        head = 8
        if size == 1:
            size = struct.unpack(">Q", data[pos + 8:pos + 16])[0]
            head = 16
        elif size == 0:
            size = end - pos
        if size < head:
            return
        yield kind.decode("latin-1"), pos + head, min(pos + size, end)
        pos += size


def _isobmff(fh, out: dict) -> None:
    """HEIC/HEIF/AVIF: the Exif item (and an XMP "mime" item) located through the
    meta box's iinf and iloc."""
    meta = None
    pos = 0
    for _ in range(64):  # top-level boxes: find "meta"
        fh.seek(pos)
        head = fh.read(16)
        if len(head) < 8:
            return
        size, kind = struct.unpack(">I4s", head[:8])
        hlen = 8
        if size == 1:
            size, hlen = struct.unpack(">Q", head[8:16])[0], 16
        if kind == b"meta":
            if size > LIMIT:
                return
            fh.seek(pos)
            meta = fh.read(size)[hlen + 4:]  # full box: skip version + flags
            break
        if size < hlen:
            return
        pos += size
    if meta is None:
        return
    items: dict[int, tuple[str, str]] = {}
    locs: dict[int, tuple[int, list[tuple[int, int]]]] = {}
    idat = None
    for kind, a, b in _boxes(meta):
        if kind == "iinf":
            version = meta[a]
            count_size = 2 if version == 0 else 4
            for k2, c, d in _boxes(meta, a + 4 + count_size, b):
                if k2 == "infe" and meta[c] >= 2:
                    v = meta[c]
                    p = c + 4
                    if v == 2:
                        item_id = struct.unpack(">H", meta[p:p + 2])[0]
                        p += 2
                    else:
                        item_id = struct.unpack(">I", meta[p:p + 4])[0]
                        p += 4
                    p += 2  # protection index
                    item_type = meta[p:p + 4].decode("latin-1")
                    p += 4
                    rest = meta[p:d].split(b"\x00")
                    content = rest[1].decode("latin-1") if item_type == "mime" and len(rest) > 1 else ""
                    items[item_id] = (item_type, content)
        elif kind == "iloc":
            locs = _iloc(meta[a:b])
        elif kind == "idat":
            idat = (a, b)
    for item_id, (item_type, content) in items.items():
        want_exif = item_type == "Exif" and not out["exif"]
        want_xmp = item_type == "mime" and ("xmp" in content.lower() or "rdf+xml" in content.lower())
        if not (want_exif or want_xmp) or item_id not in locs:
            continue
        method, extents = locs[item_id]
        parts = []
        for off, length in extents:
            if length > LIMIT:
                break
            if method == 1 and idat:
                parts.append(meta[idat[0] + off:idat[0] + off + length])
            elif method == 0:
                fh.seek(off)
                parts.append(fh.read(length))
        data = b"".join(parts)
        if want_exif and len(data) > 4:
            skip = struct.unpack(">I", data[:4])[0]
            tiff = data[4 + skip:]
            if tiff[:4] not in TIFF_MAGIC:  # some writers leave "Exif\0\0" in front
                at = min((i for i in (tiff.find(b"II*\x00"), tiff.find(b"MM\x00*")) if i >= 0),
                         default=-1)
                tiff = tiff[at:] if 0 <= at < 32 else b""
            if tiff:
                out["exif"] = parse_tiff(tiff)
        elif want_xmp and out["xmp"] is None:
            out["xmp"] = data.decode("utf-8", "replace")


def _iloc(b: bytes) -> dict[int, tuple[int, list[tuple[int, int]]]]:
    version = b[0]
    p = 4
    sizes = b[p] << 8 | b[p + 1]
    p += 2
    off_size, len_size, base_size = sizes >> 12, (sizes >> 8) & 15, (sizes >> 4) & 15
    index_size = sizes & 15 if version in (1, 2) else 0

    def num(n: int) -> int:
        nonlocal p
        v = int.from_bytes(b[p:p + n], "big") if n else 0
        p += n
        return v

    count = num(2 if version < 2 else 4)
    out = {}
    for _ in range(min(count, 10000)):
        item_id = num(2 if version < 2 else 4)
        method = num(2) & 15 if version in (1, 2) else 0
        num(2)  # data reference index
        base = num(base_size)
        extents = []
        for _ in range(num(2)):
            num(index_size)
            off = num(off_size)
            extents.append((base + off, num(len_size)))
        out[item_id] = (method, extents)
    return out


def _png(fh, out: dict) -> None:
    # eXIf and iTXt may come before or after the picture data (IDAT), so the
    # picture chunks are skipped with a seek, not read, all the way to IEND.
    fh.seek(8)
    for _ in range(100_000):
        head = fh.read(8)
        if len(head) < 8:
            return
        size, kind = struct.unpack(">I4s", head)
        if kind == b"IEND" or (out["exif"] and out["xmp"] is not None):
            return
        if kind not in (b"eXIf", b"iTXt") or size > LIMIT:
            fh.seek(size + 4, 1)  # chunk data + CRC
            continue
        data = fh.read(size)
        fh.seek(4, 1)  # CRC
        if kind == b"eXIf" and not out["exif"]:
            out["exif"] = parse_tiff(data)
        elif kind == b"iTXt" and data.startswith(b"XML:com.adobe.xmp\x00"):
            # keyword, NUL, compression flag, method, language NUL, translated NUL, text
            rest = data.split(b"\x00", 1)[1]
            if rest[:1] == b"\x00":
                parts = rest[2:].split(b"\x00", 2)
                if len(parts) == 3:
                    out["xmp"] = parts[2].decode("utf-8", "replace")


# ---- TIFF/EXIF ------------------------------------------------------------------

def parse_tiff(b: bytes) -> dict:
    """The tags named in TAGS/GPS_TAGS from a TIFF structure (an EXIF block)."""
    if len(b) < 8:
        return {}
    bo = "<" if b[:2] == b"II" else ">"
    out: dict = {}
    seen: set[int] = set()

    def value(kind: int, count: int, raw: bytes):
        if kind == 2:
            return raw.split(b"\x00", 1)[0].decode("utf-8", "replace").strip()
        if kind in (1, 7):
            return raw if count != 1 else raw[0]
        fmt = {3: "H", 4: "I", 5: "I", 6: "b", 8: "h", 9: "i", 10: "i", 11: "f", 12: "d"}[kind]
        if kind in (5, 10):
            vals = struct.unpack(f"{bo}{2 * count}{'I' if kind == 5 else 'i'}", raw)
            vals = [vals[i] / vals[i + 1] if vals[i + 1] else 0.0 for i in range(0, len(vals), 2)]
        else:
            vals = list(struct.unpack(f"{bo}{count}{fmt}", raw))
        return vals[0] if count == 1 else vals

    def ifd(off: int, names: dict, depth: int) -> None:
        if off in seen or depth > 3 or off <= 0 or off + 2 > len(b):
            return
        seen.add(off)
        n = struct.unpack(bo + "H", b[off:off + 2])[0]
        for i in range(min(n, 512)):
            e = off + 2 + 12 * i
            if e + 12 > len(b):
                return
            tag, kind, count = struct.unpack(bo + "HHI", b[e:e + 8])
            if tag not in names or kind not in SIZES:
                continue
            size = SIZES[kind] * count
            if size <= 4:
                raw = b[e + 8:e + 8 + size]
            else:
                at = struct.unpack(bo + "I", b[e + 8:e + 12])[0]
                if at + size > len(b) or size > LIMIT:
                    continue
                raw = b[at:at + size]
            name = names[tag]
            if name in ("JpgFromRaw", "XMP"):  # kept as bytes
                out[name] = raw
                continue
            try:
                v = value(kind, count, raw)
            except (struct.error, KeyError):
                continue
            if name == "ExifIFD":
                ifd(v if isinstance(v, int) else v[0], TAGS, depth + 1)
            elif name == "GPSIFD":
                ifd(v if isinstance(v, int) else v[0], GPS_TAGS, depth + 1)
            elif name not in out:
                out[name] = v

    ifd(struct.unpack(bo + "I", b[4:8])[0], TAGS, 0)
    return out


# ---- what people see -------------------------------------------------------------

def _num(v) -> float | None:
    if isinstance(v, list):
        v = v[0] if v else None
    return float(v) if isinstance(v, (int, float)) else None


def _deg(v, ref) -> float | None:
    if not isinstance(v, list) or len(v) != 3:
        return None
    d = v[0] + v[1] / 60 + v[2] / 3600
    return -d if str(ref).upper() in ("S", "W") else d


def _short(v: float) -> str:
    return f"{v:.1f}".rstrip("0").rstrip(".")


DULL_CAPTIONS = {"", "olympus digital camera", "default", "sony dsc", "image", "untitled"}


def summary(raw: dict) -> dict:
    """{"taken", "camera", "lens", "aperture", "shutter", "iso", "focal", "flash",
    "gps": {"lat", "lon", "alt"}, "caption", "keywords", "w", "h", "software"},
    leaving out what the file doesn't say."""
    e, xmp = raw.get("exif") or {}, raw.get("xmp") or ""
    out: dict = {}
    taken = e.get("DateTimeOriginal") or e.get("DateTime")
    if isinstance(taken, str) and re.match(r"\d{4}:\d\d:\d\d \d\d:\d\d", taken):
        iso = taken[:10].replace(":", "-") + "T" + taken[11:19]
        if not iso.startswith("0000"):
            sub = e.get("SubSecTimeOriginal")
            if isinstance(sub, str) and sub.isdigit():
                iso += "." + sub
            off = e.get("OffsetTimeOriginal")
            if isinstance(off, str) and re.fullmatch(r"[+-]\d\d:\d\d", off):
                iso += off
            out["taken"] = iso
    make = str(e.get("Make") or "").strip()
    model = str(e.get("Model") or "").strip()
    if model:
        out["camera"] = model if not make or model.lower().startswith(make.lower().split()[0]) \
            else f"{make} {model}"
    elif make:
        out["camera"] = make
    if isinstance(e.get("LensModel"), str) and e["LensModel"]:
        out["lens"] = e["LensModel"]
    f = _num(e.get("FNumber"))
    if f:
        out["aperture"] = f"f/{_short(f)}"
    t = _num(e.get("ExposureTime"))
    if t:
        out["shutter"] = f"1/{round(1 / t)} s" if t < 0.5 else f"{_short(t)} s"
    iso_speed = _num(e.get("ISO"))
    if iso_speed:
        out["iso"] = int(iso_speed)
    fl = _num(e.get("FocalLength"))
    if fl:
        out["focal"] = f"{_short(fl)} mm"
        eq = _num(e.get("FocalLengthIn35mmFilm"))
        if eq and round(eq) != round(fl):
            out["focal"] += f" ({int(eq)} mm equivalent)"
    flash = e.get("Flash")
    if isinstance(flash, int):
        out["flash"] = bool(flash & 1)
    lat = _deg(e.get("GPSLatitude"), e.get("GPSLatitudeRef"))
    lon = _deg(e.get("GPSLongitude"), e.get("GPSLongitudeRef"))
    if lat is not None and lon is not None and -90 <= lat <= 90 and -180 <= lon <= 180 \
            and (abs(lat) > 1e-6 or abs(lon) > 1e-6):
        gps = {"lat": round(lat, 6), "lon": round(lon, 6)}
        alt = _num(e.get("GPSAltitude"))
        if alt is not None:
            gps["alt"] = round(-alt if e.get("GPSAltitudeRef") == 1 else alt, 1)
        out["gps"] = gps
    w, h = _num(e.get("PixelXDimension")), _num(e.get("PixelYDimension"))
    if w and h:
        if e.get("Orientation") in (5, 6, 7, 8):
            w, h = h, w
        out["w"], out["h"] = int(w), int(h)
    if isinstance(e.get("Software"), str) and e["Software"]:
        out["software"] = e["Software"]
    caption = _xmp_alt(xmp, "dc:description") or e.get("ImageDescription")
    if isinstance(caption, str) and caption.strip().lower() not in DULL_CAPTIONS:
        out["caption"] = caption.strip()
    keywords = _xmp_bag(xmp, "dc:subject")
    if keywords:
        out["keywords"] = keywords
    return out


def _xmp_items(xmp: str, prop: str) -> list[str]:
    m = re.search(rf"<{prop}\b[^>]*>(.*?)</{prop}>", xmp, re.DOTALL)
    if m:
        return [html.unescape(re.sub(r"<[^>]+>", "", x)).strip()
                for x in re.findall(r"<rdf:li\b[^>]*>(.*?)</rdf:li>", m.group(1), re.DOTALL)]
    m = re.search(rf'\b{prop}="([^"]*)"', xmp)  # written as an attribute
    return [html.unescape(m.group(1)).strip()] if m else []


def _xmp_alt(xmp: str, prop: str) -> str | None:
    items = [x for x in _xmp_items(xmp, prop) if x]
    return items[0] if items else None


def _xmp_bag(xmp: str, prop: str) -> list[str]:
    return list(dict.fromkeys(x for x in _xmp_items(xmp, prop) if x))[:50]
