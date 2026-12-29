"""Movies and TV being sent to the library (homevideo.site.uploads): who may, and how
each one is getting on; and who may add things of their own (homevideo.site.added). One part of ``App`` (homevideo.site.app)."""

from __future__ import annotations

import time

from ..uploads import Latest

SLOW = 5.0  # seconds before reading them is noted in the log
LIGHTER_AGE = 60.0  # seconds before it is looked up again whether a movie has its lighter versions


class Uploading:
    """The Uploads page."""

    def can_upload(self, user: dict) -> bool:
        return self.uploads is not None and bool(user.get("is_admin")) and self.can_watch_media(user)

    def can_add(self, user: dict | None) -> bool:
        """Every login but the view-only ones (or only those it is tried out with)."""
        return self.added is not None and bool(user) and bool(user.get("can_edit")) \
            and (self.added.logins is None or user["username"] in self.added.logins)

    def icloud_said(self, user: dict) -> dict:
        """What the page needs to know of the daily iCloud copies (homevideo.site.icloud):
        ``can`` this login have one, and ``stopped``: whose has stopped."""
        return {"can": self.icloud.can(user), "stopped": self.icloud.attention(user)}

    def uploads_payload(self) -> dict:
        """GET /api/uploads. Nothing here reads the storage, which can take minutes while
        something big is copied there: that is ``_uploads_read``'s, in a thread of its own.
        ``age``: how many seconds ago it began to read this."""
        if self._uploads_latest is None:
            self._uploads_latest = Latest(self._uploads_read)
        read, began = self._uploads_latest()
        found = self.uploads.brought_up(read["uploads"], began)
        for u in found:
            extras = read["extras"].get(u["id"])
            if extras is not None and u["stage"] == "added":
                u["to_name"] = sum(not x["named"] for x in self.named_extras(u["status"]["item"], extras))
        return {"uploads": found, "there": read["there"], "importer": read["importer"],
                "age": round(time.monotonic() - began)}

    def _uploads_read(self) -> dict:
        """What the uploads page needs from the storage, the same for every login."""
        began = time.monotonic()
        found, extras = self.uploads.listed(), {}
        if any(u["stage"] == "added" for u in found):
            self.media.refresh()
        for u in found:
            item = (u.get("status") or {}).get("item")
            movie = self.media.movies.get(item) if u["stage"] == "added" and isinstance(item, str) else None
            if movie:
                u["lighter"] = self._has_lighter(movie)
                extras[u["id"]] = self.media.extras_of(item)
        out = {"uploads": found, "extras": extras, "there": self.uploads.there(),
               "importer": self.uploads.importer()}
        if time.monotonic() - began > SLOW:  # (no request waits for it, so none is logged as slow)
            print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} the uploads took {time.monotonic() - began:.1f}s to read",
                  flush=True)
        return out

    def _has_lighter(self, movie: dict) -> bool:
        """(They are made by another job, after the movie is in.)"""
        when, has = self._lighter.get(movie["id"], (0.0, None))
        if has is None or time.monotonic() - when > LIGHTER_AGE:
            has = bool(self.media.streams and self.media.streams.describe(movie))
            self._lighter[movie["id"]] = time.monotonic(), has
        return has
