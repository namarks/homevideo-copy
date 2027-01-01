"""Where the programs this runs are (ffmpeg, ffprobe, exiftool, poppler's)."""

from __future__ import annotations

import shutil
from pathlib import Path

ELSEWHERE = ("/opt/homebrew/bin", "/usr/local/bin")


def find_tool(name: str) -> str | None:
    """A program's path, also for a service with a short PATH (a Mac's LaunchAgent has
    none of Homebrew's folders on it)."""
    return shutil.which(name) or next(
        (str(p) for p in (Path(folder) / name for folder in ELSEWHERE) if p.exists()), None)
