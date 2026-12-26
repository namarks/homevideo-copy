"""What else came on a movie's disc: its extras, its chapters, and a picture of each.

An extra (a trailer, a deleted scene, a documentary) is a video in the ``Extras``
folder inside the movie's own folder, which Radarr leaves alone. ``extras.json``
beside them, written by whatever put them there, says what each one is::

    {"v": 1, "extras": [{"file": "Extra 01.mp4", "title": "Outtakes", "row": "bloopers",
                         "seconds": 298.2, "video": "h264", "audio": "aac",
                         "resolution": "1920x1080"}, ...]}

``title: null`` means nobody knows yet: it shows as "Extra 3" until an admin names it
on the site (site.db ``extra_names``; nothing is ever written to the library). A file
the list leaves out goes by its file name.

Ids: ``x<radarr id>-<8 hex of the file name>``. An extra is seen by whoever may see
its movie. Folders are read when someone opens the movie, not with the catalog.

Chapters are the movie file's own. Pictures are made once and kept in the art cache.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from .photos import _tool, make_cover

FOLDER = "Extras"
LISTING = "extras.json"
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv"}
# The rows of a movie's page, in the order they are shown.
ROWS = ("bloopers", "deleted", "trailers", "documentaries", "more")
EXTRA_ID = re.compile(r"^x(\d+)-[0-9a-f]{8}$")
# A name that only counts ("Chapter 04", "12"): the page counts for itself.
COUNTED = re.compile(r"^\W*(chapter|kapitel|chapitre|cap[ií]tulo|scene)?\W*\d*\W*$", re.I)
PICTURE_EDGE = 640
MAX_AGE = 60.0  # seconds a folder's list is kept
RETRY = 600.0  # seconds before a picture that failed is tried again


def movie_of(item_id: str) -> str | None:
    """"m12" for an extra of movie 12; None for any other id."""
    found = EXTRA_ID.match(item_id)
    return f"m{found[1]}" if found else None


def extra_id(movie_id: str, name: str) -> str:
    return f"x{movie_id[1:]}-{hashlib.sha256(name.encode()).hexdigest()[:8]}"


def _listing(folder: Path) -> list[dict]:
    try:
        data = json.loads((folder / LISTING).read_text("utf-8"))
        rows = data.get("extras") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return []
    return [r for r in rows if isinstance(r, dict) and isinstance(r.get("file"), str)] \
        if isinstance(rows, list) else []


def read_extras(movie: dict) -> list[dict]:
    """The extras in a movie's folder, in the listing's order, then any others by name."""
    from .media import playability
    folder = Path(movie["file"]["_path"]).parent / FOLDER
    try:
        found = {e.name: e.stat().st_size for e in os.scandir(folder)
                 if not e.name.startswith(".") and Path(e.name).suffix.lower() in VIDEO_EXT
                 and e.is_file(follow_symlinks=False)}
    except OSError:
        return []
    out, unknown, listed = [], 0, {}
    for row in _listing(folder):
        listed.setdefault(row["file"], row)
    for name in [*(n for n in listed if n in found), *sorted(set(found) - set(listed))]:
        row = listed.get(name, {"title": Path(name).stem})
        title = row.get("title") if isinstance(row.get("title"), str) else ""
        title = " ".join(title.split())
        if not title:  # (counted whether or not it is named on the site: the others keep theirs)
            unknown += 1
        info = {"videoCodec": row.get("video"), "audioCodec": row.get("audio"),
                "resolution": row.get("resolution")}
        ok, why = playability(name, info)
        seconds = row.get("seconds")
        out.append({"id": extra_id(movie["id"], name), "kind": "extra", "movie": movie["id"],
                    "title": title or f"Extra {unknown}", "named": bool(title),
                    "row": row.get("row") if row.get("row") in ROWS else "more",
                    "overview": "", "art": movie["art"],
                    "runtime": seconds if isinstance(seconds, (int, float)) and seconds > 0 else 0,
                    "file": {"_path": str(folder / name), "size": found[name],
                             "container": Path(name).suffix.lstrip(".").lower(),
                             "video": info["videoCodec"], "audio": info["audioCodec"],
                             "resolution": info["resolution"], "hdr": None,
                             "playable": ok, "why_not": why},
                    "_arr": movie["_arr"]})
    return out


def read_chapters(path: str) -> list[dict] | None:
    """The chapters in a movie file; None when it could not be read. A file with
    fewer than two has none worth showing."""
    tool = _tool("ffprobe")
    if not tool:
        return None
    try:
        done = subprocess.run([tool, "-v", "error", "-print_format", "json", "-show_chapters", path],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=60, check=True)
        rows = json.loads(done.stdout or "{}").get("chapters") or []
        out = []
        for row in rows:
            title = " ".join(str((row.get("tags") or {}).get("title") or "").split())
            out.append({"title": None if COUNTED.match(title) else title,
                        "start": round(float(row["start_time"]), 3),
                        "end": round(float(row["end_time"]), 3)})
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError):
        return None
    return out if len(out) > 1 else []


class DiscExtras:
    """Extras, chapters and their pictures, for the movies of a ``MediaLibrary``."""

    def __init__(self, cache: Path | None):
        self.cache = Path(cache) if cache else None
        self._lock = threading.Lock()
        self._lists: dict[str, tuple[float, str, list[dict]]] = {}
        self._chapters: dict[tuple[str, int | None], list[dict]] = {}
        self._failed: dict[str, float] = {}
        self._making: dict[str, threading.Lock] = {}
        self._slots = threading.Semaphore(2)  # pictures made at once

    def of(self, movie: dict) -> list[dict]:
        path, now = movie["file"]["_path"], time.monotonic()
        kept = self._lists.get(movie["id"])
        if kept and kept[1] == path and now - kept[0] < MAX_AGE:
            return kept[2]
        found = read_extras(movie)
        self._lists[movie["id"]] = (now, path, found)
        return found

    def chapters(self, movie: dict) -> list[dict]:
        key = (movie["file"]["_path"], movie["file"].get("size"))
        if key not in self._chapters:
            found = read_chapters(key[0])
            if found is None:  # (asked again next time: the library may be away)
                return []
            self._chapters[key] = found
        return self._chapters[key]

    def _moment(self, item: dict, n: int) -> float | None:
        """Where in the file picture ``n`` is taken; None when there is no such picture."""
        if item["kind"] == "episode":  # (past the opening titles)
            return min((item["runtime"] or 600) * 0.2, 400.0) if n == 0 else None
        if item["kind"] == "extra":
            return min(item["runtime"] * 0.2, 120.0) if n == 0 else None
        if item["kind"] != "movie":
            return None
        chapters = self.chapters(item)
        if not 0 <= n < len(chapters):
            return None
        start, end = chapters[n]["start"], chapters[n]["end"]
        return start + min(8.0, max(0.0, end - start) / 4)  # past a fade from black

    def picture(self, item: dict, n: int) -> Path | None:
        """A frame of an extra or episode (n = 0) or of a movie's n-th chapter, as a JPEG file."""
        if not self.cache or "file" not in item:
            return None
        at = self._moment(item, n)
        if at is None:
            return None
        name = f"{item['id']}-{item['file'].get('size') or 0}-{n}.jpg"
        out = self.cache / "stills" / name
        if out.is_file():
            return out
        with self._lock:
            if time.monotonic() - self._failed.get(name, -RETRY) < RETRY:
                return None
            lock = self._making.setdefault(name, threading.Lock())
        try:
            with lock:
                if out.is_file():
                    return out
                with self._slots:
                    return out if self._make(Path(item["file"]["_path"]), out, at) else self._fail(name)
        finally:
            with self._lock:
                self._making.pop(name, None)

    def _fail(self, name: str) -> None:
        with self._lock:
            self._failed[name] = time.monotonic()

    @staticmethod
    def _make(src: Path, out: Path, at: float) -> bool:
        tmp = None
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=out.parent, prefix=out.name, suffix=".part")
            os.close(fd)
            if not make_cover(src, Path(tmp), PICTURE_EDGE, at):
                return False
            os.replace(tmp, out)
            return True
        except OSError:
            return False
        finally:
            if tmp:
                Path(tmp).unlink(missing_ok=True)
