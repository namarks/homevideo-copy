"""Reading pictures Pillow cannot open by itself (HEIC from iPhones, some RAW).

Pillow reads JPEG, PNG and TIFF. For HEIC/HEIF it needs the ``pillow-heif``
plugin (``pip install "homevideo[heic]"``), which works on macOS, Linux and
Windows. On a Mac, ``sips`` also converts HEIC and most RAW files, and is used
when the plugin is missing or cannot read a file.

``register_heif()`` adds the plugin to Pillow once (a no-op without it), so
``Image.open`` reads HEIC from then on. ``convert_to_jpeg()`` is the fallback
for a file Pillow still cannot open: ``sips`` on a Mac, else ffmpeg.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

_HEIF: bool | None = None

HEIF_SUFFIXES = {".heic", ".heif", ".hif"}
RAW_SUFFIXES = {".arw", ".cr2", ".cr3", ".dng", ".nef", ".orf", ".raf", ".rw2"}


def register_heif() -> bool:
    """Teach Pillow to open HEIC/HEIF, if ``pillow-heif`` is installed. True if it is."""
    global _HEIF
    if _HEIF is None:
        try:
            from pillow_heif import register_heif_opener
        except ImportError:
            _HEIF = False
        else:
            register_heif_opener()
            _HEIF = True
    return _HEIF


def _sips() -> str | None:
    return shutil.which("sips") or ("/usr/bin/sips" if Path("/usr/bin/sips").exists() else None)


def convert_to_jpeg(src: Path | str, out: Path | str, edge: int | None = None,
                    quality: int = 90, timeout: float = 120) -> bool:
    """Write ``src`` as a JPEG to ``out`` (at most ``edge`` px on its long side when
    given) with whatever this machine has: ``sips`` on a Mac, else ffmpeg. False when
    neither could read it. (Pillow, with pillow-heif for HEIC, is tried by callers
    first: it keeps the EXIF orientation handling in one place.)"""
    src, out = str(src), str(out)
    sips = _sips()
    if sips:
        cmd = [sips, "-s", "format", "jpeg", "-s", "formatOptions", str(quality)]
        if edge:
            cmd += ["-Z", str(edge)]
        if _run(cmd + [src, "--out", out], timeout):
            return True
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        scale = (f"scale='min({edge},iw)':'min({edge},ih)':force_original_aspect_ratio=decrease"
                 if edge else "scale=iw:ih")
        q = max(2, min(31, round((100 - quality) / 3)))
        if _run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", src, "-frames:v", "1",
                 "-vf", scale, "-q:v", str(q), out], timeout):
            return True
    return False


def missing_reader_hint(path: Path | str) -> str:
    """What to install when a picture could not be read, or '' when nothing would help."""
    if Path(path).suffix.lower() in HEIF_SUFFIXES and not register_heif() and not _sips():
        return 'HEIC needs pillow-heif: pip install "homevideo[heic]"'
    return ""


def _run(cmd: list[str], timeout: float) -> bool:
    try:
        subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                       check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False
