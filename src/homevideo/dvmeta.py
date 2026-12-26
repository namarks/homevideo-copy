"""Read the recording date and time a DV camcorder stamps into every frame.

DV video carries small metadata "packs" beside the picture. Two of them hold
the wall-clock date (pack 0x62) and time (pack 0x63) at which the frame was
recorded. A tape shot on a DV camcorder has the real date there. A tape that
was digitized from analog through a DV converter usually has nothing, or the
converter's clock, so treat the value as a candidate and sanity-check it.
"""

from __future__ import annotations

import subprocess
from datetime import datetime
from pathlib import Path

from .probe import require_tool

DIF_BLOCK = 80
DIF_SEQUENCE = 150 * DIF_BLOCK  # 12000 bytes
PACK_REC_DATE = 0x62
PACK_REC_TIME = 0x63


def _bcd(value: int, mask: int) -> int | None:
    value &= mask
    tens, units = value >> 4, value & 0x0F
    if units > 9 or tens > 9:
        return None
    return tens * 10 + units


def _iter_packs(frame: bytes):
    """Yield every 5-byte pack in the subcode and VAUX blocks of a DV frame."""
    for seq_start in range(0, len(frame) - DIF_SEQUENCE + 1, DIF_SEQUENCE):
        # Blocks 1-2: subcode, six 8-byte sync blocks each (3 id bytes + pack).
        for block in (1, 2):
            base = seq_start + block * DIF_BLOCK + 3
            for i in range(6):
                yield frame[base + i * 8 + 3 : base + i * 8 + 8]
        # Blocks 3-5: VAUX, fifteen 5-byte packs each.
        for block in (3, 4, 5):
            base = seq_start + block * DIF_BLOCK + 3
            for i in range(15):
                yield frame[base + i * 5 : base + i * 5 + 5]


def _decode_date(pack: bytes) -> tuple[int, int, int] | None:
    day = _bcd(pack[2], 0x3F)
    month = _bcd(pack[3], 0x1F)
    year = _bcd(pack[4], 0xFF)
    if day is None or month is None or year is None:
        return None
    if not (1 <= day <= 31 and 1 <= month <= 12):
        return None
    # Two-digit year. DV launched in 1995, so 75-99 is 19xx and the rest 20xx.
    return (1900 + year if year >= 75 else 2000 + year, month, day)


def _decode_time(pack: bytes) -> tuple[int, int, int] | None:
    second = _bcd(pack[2], 0x7F)
    minute = _bcd(pack[3], 0x7F)
    hour = _bcd(pack[4], 0x3F)
    if second is None or minute is None or hour is None:
        return None
    if not (hour <= 23 and minute <= 59 and second <= 59):
        return None
    return (hour, minute, second)


def parse_recording_time(frame: bytes) -> datetime | None:
    """Recording date-time stamped in one raw DV frame, or None if absent.

    Returns a naive datetime in the camcorder's local time. A frame with a date
    but no time gives midnight on that date.
    """
    date = time = None
    for pack in _iter_packs(frame):
        if len(pack) < 5:
            continue
        if date is None and pack[0] == PACK_REC_DATE:
            date = _decode_date(pack)
        elif time is None and pack[0] == PACK_REC_TIME:
            time = _decode_time(pack)
        if date and time:
            break
    if date is None:
        return None
    try:
        return datetime(*date, *(time or (0, 0, 0)))
    except ValueError:
        return None


def read_raw_frame(path: Path, at_seconds: float) -> bytes:
    """Copy one undecoded video frame out of ``path`` near ``at_seconds``."""
    ffmpeg = require_tool("ffmpeg")
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{at_seconds:.3f}",
         "-i", str(path), "-map", "0:v:0", "-c", "copy", "-frames:v", "1",
         "-f", "rawvideo", "-"],
        capture_output=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"ffmpeg could not read a frame at {at_seconds:.3f}s of {path.name}")
    return result.stdout


def recording_time_at(path: Path, at_seconds: float) -> datetime | None:
    """Recording date-time of the DV frame near ``at_seconds``, or None."""
    try:
        return parse_recording_time(read_raw_frame(path, at_seconds))
    except RuntimeError:
        return None
