"""A disc's picture subtitles, Blu-ray (PGS, a .sup file) and DVD (VobSub in an .mks) -> cues with
a picture each, dark letters on white. lines.py is tuned on pictures made just this way."""
from __future__ import annotations

import json
import re
import struct
import subprocess
import zlib
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

PAD = 24


@dataclass
class Cue:
    start: float
    end: float
    size: tuple[int, int]
    packed: bytes  # (a film's worth of them unpacked would fill the machine's memory)
    forced: bool

    @property
    def picture(self) -> Image.Image:
        return Image.frombytes("L", self.size, zlib.decompress(self.packed))


def _cue(start: float, end: float, picture: Image.Image, forced: bool) -> Cue:
    return Cue(start, end, picture.size, zlib.compress(picture.tobytes(), 1), forced)


def cues(path: Path) -> list[Cue]:
    """Of a file with one such track, as appletv.save_image_subs writes it."""
    found = _pgs(path.read_bytes()) if path.suffix == ".sup" else _dvd(path)
    return [c for c in found if c.end - c.start > 0.05]


# ---- Blu-ray --------------------------------------------------------------------


def unpack(data: bytes, w: int, h: int) -> bytes:
    """The run-length coding of an object: one palette number per pixel."""
    out, i, row, n = bytearray(), 0, 0, len(data)
    while i < n and row < h:
        c = data[i]; i += 1
        if c:
            out.append(c)
            continue
        if i >= n:
            break
        flags = data[i]; i += 1
        if flags == 0:  # end of the line
            row += 1
            out += b"\0" * (row * w - len(out))
            del out[row * w:]
            continue
        run = flags & 0x3F
        if flags & 0x40:
            run = run << 8 | data[i]; i += 1
        color = 0
        if flags & 0x80:
            color = data[i]; i += 1
        out += bytes([color]) * run
    out += b"\0" * (w * h - len(out))
    return bytes(out[:w * h])


def draw(items, objects, palette) -> Image.Image | None:
    """The objects of one display set on one canvas, cut to what they cover."""
    shade = bytes(255 - (max(0, min(255, (palette[c][0] - 16) * 255 // 219)) * palette[c][1] // 255)
                  if c in palette else 255 for c in range(256))
    parts = []
    for oid, x, y, _, crop in items:
        if oid not in objects:
            continue
        w, h, data = objects[oid]
        im = Image.frombytes("L", (w, h), unpack(data, w, h).translate(shade))
        if crop:
            im = im.crop((crop[0], crop[1], crop[0] + crop[2], crop[1] + crop[3]))
        parts.append((x, y, im))
    if not parts:
        return None
    left, top = min(p[0] for p in parts), min(p[1] for p in parts)
    size = (max(x + im.width for x, _, im in parts) - left + 2 * PAD, max(y + im.height for _, y, im in parts) - top + 2 * PAD)
    canvas = Image.new("L", size, 255)
    for x, y, im in parts:
        canvas.paste(im, (x - left + PAD, y - top + PAD))
    return canvas if canvas.getextrema()[0] < 128 else None


def _pgs(data: bytes) -> list[Cue]:
    out: list[Cue] = []
    objects: dict[int, tuple[int, int, bytes]] = {}
    palettes: dict[int, dict[int, tuple[int, int]]] = {}
    now, items, pal, open_cue = 0.0, [], 0, None
    i = 0
    while i + 13 <= len(data):
        if data[i:i + 2] != b"PG":
            raise ValueError(f"not a PGS file at byte {i}")
        pts, _, kind, size = struct.unpack(">IIBH", data[i + 2:i + 13])
        seg = data[i + 13:i + 13 + size]
        i += 13 + size
        if kind == 0x16:  # what is on screen from now on
            now, state, pal, count = pts / 90000, seg[7], seg[9], seg[10]
            if state & 0x80:
                objects, palettes = {}, {}
            items, at = [], 11
            for _ in range(count):
                oid, _, flags, x, y = struct.unpack(">HBBHH", seg[at:at + 8])
                at += 8
                crop = None
                if flags & 0x80:
                    crop = struct.unpack(">HHHH", seg[at:at + 8])
                    at += 8
                items.append((oid, x, y, bool(flags & 0x40), crop))
        elif kind == 0x14:
            p = palettes.setdefault(seg[0], {})
            for k in range(2, len(seg) - 4, 5):
                p[seg[k]] = (seg[k + 1], seg[k + 4])  # brightness, opacity
        elif kind == 0x15:
            oid, first = struct.unpack(">H", seg[:2])[0], seg[3] & 0x80
            if first:
                w, h = struct.unpack(">HH", seg[7:11])
                objects[oid] = (w, h, seg[11:])
            elif oid in objects:
                w, h, had = objects[oid]
                objects[oid] = (w, h, had + seg[4:])
        elif kind == 0x80:
            picture = draw(items, objects, palettes.get(pal, {})) if items else None
            shown = _cue(now, now + 4, picture, all(f for *_, f, _ in items)) if picture else None
            if open_cue and shown and (open_cue.size, open_cue.packed) == (shown.size, shown.packed):
                continue  # the same picture sent again
            if open_cue:
                open_cue.end = now
                out.append(open_cue)
            open_cue = shown
    if open_cue:
        out.append(open_cue)
    return out


# ---- DVD ------------------------------------------------------------------------


def unhex(dump: str) -> bytes:
    """The bytes of ffprobe's -show_data listing."""
    return bytes.fromhex("".join(line[10:49].replace(" ", "") for line in dump.strip().splitlines()))


def packets(mkv: Path) -> tuple[str, list[tuple[float, float, bytes]]]:
    """(the .idx text with the palette, [(time, length, picture data)])."""
    info = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "s:0", "-show_streams", "-show_packets", "-show_data",
         "-of", "json", str(mkv)], capture_output=True, text=True, check=True).stdout)
    return (unhex(info["streams"][0]["extradata"]).decode("latin-1"),
            [(float(p["pts_time"]), float(p.get("duration_time") or 0), unhex(p["data"])) for p in info["packets"]])


def rows(data: bytes, at: int, w: int, count: int) -> list[bytes]:
    """One field's lines: runs of 4, 8, 12 or 16 bits, the last two of them the color."""
    out, half = [], at * 2

    def nibble():
        nonlocal half
        b = data[half // 2] if half // 2 < len(data) else 0
        half += 1
        return b >> 4 if half % 2 else b & 15

    for _ in range(count):
        line = bytearray()
        while len(line) < w:
            v = nibble()
            for least in (4, 16, 64):
                if v >= least:
                    break
                v = v << 4 | nibble()
            run = v >> 2 or w - len(line)  # (no length: to the end of the line)
            line += bytes([v & 3]) * min(run, w - len(line))
        half += half % 2
        out.append(bytes(line))
    return out


def shown(spu: bytes, shades: list[int]) -> tuple[Image.Image | None, float, float | None, bool]:
    """(dark letters on white, shown after, hidden after, forced) of one subtitle."""
    at, begin, end, forced = struct.unpack(">H", spu[2:4])[0], 0.0, None, False
    colors = alpha = area = fields = None
    while at + 4 <= len(spu):
        delay, following = struct.unpack(">HH", spu[at:at + 4])
        i, when = at + 4, delay * 1024 / 90000
        while i < len(spu) and spu[i] != 0xFF:
            c = spu[i]; i += 1
            if c in (0, 1):
                begin, forced = when, c == 0
            elif c == 2:
                end = when
            elif c in (3, 4):
                four = [spu[i + 1] & 15, spu[i + 1] >> 4, spu[i] & 15, spu[i] >> 4]
                colors, alpha = (four, alpha) if c == 3 else (colors, alpha or four)
                i += 2
            elif c == 5:
                b = spu[i:i + 6]
                area = (b[0] << 4 | b[1] >> 4, (b[1] & 15) << 8 | b[2], b[3] << 4 | b[4] >> 4, (b[4] & 15) << 8 | b[5])
                i += 6
            elif c == 6:
                fields = struct.unpack(">HH", spu[i:i + 4])
                i += 4
            else:
                break
        if following == at:
            break
        at = following
    if not (colors and alpha and area and fields):
        return None, begin, end, forced
    w, h = area[1] - area[0] + 1, area[3] - area[2] + 1
    odd, even = rows(spu, fields[0], w, (h + 1) // 2), rows(spu, fields[1], w, h // 2)
    lines = b"".join(odd[n // 2] if n % 2 == 0 else even[n // 2] for n in range(h))
    tone = bytes(255 - shades[colors[c]] * alpha[c] // 15 if c < 4 else 255 for c in range(256))
    im = Image.frombytes("L", (w, h), lines.translate(tone))
    ink = im.point(lambda v: 255 - v).getbbox()  # (a DVD often sends the whole screen)
    if not ink:
        return None, begin, end, forced
    im = im.crop(ink)
    canvas = Image.new("L", (im.width + 2 * PAD, im.height + 2 * PAD), 255)
    canvas.paste(im, (PAD, PAD))
    return (canvas if canvas.getextrema()[0] < 128 else None), begin, end, forced


def _dvd(mkv: Path) -> list[Cue]:
    idx, got = packets(mkv)
    found = re.search(r"palette:\s*(.+)", idx)
    rgb = [int(x, 16) for x in re.findall(r"[0-9a-fA-F]{6}", found[1])] if found else [0xFFFFFF] * 16
    shades = [(299 * (c >> 16) + 587 * (c >> 8 & 255) + 114 * (c & 255)) // 1000 for c in rgb]
    out: list[Cue] = []
    for t, length, spu in got:
        try:
            im, begin, end, forced = shown(spu, shades)
        except (IndexError, struct.error):  # cut off
            continue
        if out and out[-1].end > t + begin:  # the next one takes its place
            out[-1].end = t + begin
        if im:
            out.append(_cue(t + begin, t + (end if end else begin + (length or 4)), im, forced))
    return out
