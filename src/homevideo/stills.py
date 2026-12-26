"""Still frames per clip and contact sheets per tape, for review and tagging."""

from __future__ import annotations

import math
import os
import subprocess
from pathlib import Path

from .probe import require_tool

# Deinterlace, then stretch DV's non-square pixels to a normal 4:3 or 16:9 picture.
STILL_FILTER = "bwdif=mode=send_frame:deint=interlaced,scale=trunc(iw*sar/2)*2:ih,setsar=1"


def keyframe_times(start: float, end: float, every: float = 15.0, most: int = 6) -> list[float]:
    """Evenly spaced sample times inside a clip: one per ``every`` seconds."""
    duration = max(end - start, 0.0)
    count = min(max(1, math.ceil(duration / every)), most)
    return [start + duration * (k + 0.5) / count for k in range(count)]


def grab_frame(source: Path, at_seconds: float, dest: Path) -> None:
    """Write one deinterlaced JPEG of ``source`` at ``at_seconds``."""
    ffmpeg = require_tool("ffmpeg")
    part = dest.with_name(dest.stem + ".part" + dest.suffix)
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-ss", f"{at_seconds:.3f}",
         "-i", str(source), "-map", "0:v:0", "-frames:v", "1", "-vf", STILL_FILTER,
         "-q:v", "3", "-f", "image2", str(part)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0 or not part.exists() or part.stat().st_size == 0:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg could not grab a frame at {at_seconds:.3f}s: "
                           f"{result.stderr.strip()[-200:]}")
    os.replace(part, dest)


def contact_sheets(
    items: list[tuple[Path, str]],
    out_dir: Path,
    stem: str,
    *,
    columns: int = 6,
    rows: int = 5,
    thumb_width: int = 320,
) -> list[Path]:
    """Lay stills out on labelled grid pages. ``items`` is (image, label) pairs.

    Returns the pages written, ``<stem>_sheet01.jpg`` onwards. Needs Pillow.
    """
    from PIL import Image, ImageDraw, ImageFont

    if not items:
        return []
    try:
        font = ImageFont.load_default(size=15)
    except TypeError:  # Pillow < 10.1 has one fixed size
        font = ImageFont.load_default()
    label_h = 22
    thumb_h = thumb_width * 3 // 4
    per_page = columns * rows
    out_dir.mkdir(parents=True, exist_ok=True)
    pages = []
    for page_no, offset in enumerate(range(0, len(items), per_page), start=1):
        chunk = items[offset : offset + per_page]
        used_rows = math.ceil(len(chunk) / columns)
        sheet = Image.new("RGB", (columns * thumb_width, used_rows * (thumb_h + label_h)), "black")
        draw = ImageDraw.Draw(sheet)
        for i, (image_path, label) in enumerate(chunk):
            x = (i % columns) * thumb_width
            y = (i // columns) * (thumb_h + label_h)
            try:
                with Image.open(image_path) as im:
                    im = im.convert("RGB")
                    im.thumbnail((thumb_width, thumb_h))
                    sheet.paste(im, (x + (thumb_width - im.width) // 2, y + label_h))
            except OSError:
                pass  # leave the cell black; the label still shows which clip it is
            draw.text((x + 4, y + 3), label, fill="white", font=font)
        dest = out_dir / f"{stem}_sheet{page_no:02d}.jpg"
        sheet.save(dest, quality=85)
        pages.append(dest)
    return pages
