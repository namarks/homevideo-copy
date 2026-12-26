"""Suggested titles (``serve --titles FILE``): better titles for videos and photos,
written from what the site knows (who is in them, the family tree's birthdays,
dates, places), shown wherever nobody in the family typed a title of their own.

The file is one JSON object::

    {"_meta": {...},
     "scenes": {"02:7": {"title": "Ben's 6th birthday: a cake and a kite",
                          "people": [4]}},
     "photos": {"123": {"title": "Vera in Lisbon, Portugal",
                         "family_title": "Vera in Portugal", "people": [12]}}}

``people`` are the people the title names: faces.db person ids (numbers), or
names (text) for someone only typed into a People list. A login that may not see
one of them is sent the old title instead, so a title never gives away a hidden
person. ``family_title`` (photos, optional): what logins other than admins are
sent, for a title that says something only admins are told (the town a photo was
taken near); an empty one sends them no title.

Order of who wins, for a video: a title typed on the site, then this file, then
the pipeline's own. For a photo: a caption the family wrote, then this file.

The file is read again when it changes (checked at most every few seconds), so a
new run lands without a restart. A file that can't be read keeps what was read
before.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path

MAX_TITLE = 200  # as long as a title typed on the site may be


def _entry(val) -> dict | None:
    """One title from the file, checked; None for anything malformed."""
    if not isinstance(val, dict):
        return None
    title = val.get("title")
    if not isinstance(title, str) or not " ".join(title.split()):
        return None
    people = val.get("people") or []
    if not isinstance(people, list) or not all(
            (isinstance(p, int) and not isinstance(p, bool)) or isinstance(p, str)
            for p in people):
        return None
    out = {"title": " ".join(title.split())[:MAX_TITLE], "people": list(people)}
    family = val.get("family_title")
    if isinstance(family, str):
        out["family_title"] = " ".join(family.split())[:MAX_TITLE]
    return out


class Titles:
    """The suggested titles file, read again when it changes."""

    CHECK_EVERY = 5.0

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._stamp = None
        self._checked = 0.0
        self._scenes: dict[str, dict] = {}
        self._photos: dict[int, dict] = {}
        self._load()

    def _load(self) -> None:
        try:
            st = self.path.stat()
        except OSError:
            return  # keep what we had (none on a first miss)
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == self._stamp:
            return
        try:
            raw = json.loads(self.path.read_text())
        except (OSError, ValueError) as exc:  # half-written: try again on the next check
            print(f"titles not read: {exc}", flush=True)
            return
        if not isinstance(raw, dict):
            print("titles not read: the file must be one JSON object", flush=True)
            return
        scenes, photos = {}, {}
        for key, val in (raw.get("scenes") or {}).items():
            entry = _entry(val)
            if entry is not None:
                scenes[str(key)] = entry
        for key, val in (raw.get("photos") or {}).items():
            entry = _entry(val)
            if entry is not None and str(key).isdigit():
                photos[int(key)] = entry
        self._scenes, self._photos, self._stamp = scenes, photos, stamp

    def _fresh(self) -> None:
        now = time.monotonic()
        if now - self._checked < self.CHECK_EVERY:
            return
        with self._lock:
            if now - self._checked < self.CHECK_EVERY:
                return
            self._checked = now
            self._load()

    def scene(self, sid: str) -> dict | None:
        self._fresh()
        return self._scenes.get(sid)

    def photo(self, media_id: int) -> dict | None:
        self._fresh()
        return self._photos.get(media_id)
