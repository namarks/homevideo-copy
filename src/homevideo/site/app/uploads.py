"""Movies and TV being sent to the library (homevideo.site.uploads): who may, and how
each one is getting on; and who may add things of their own (homevideo.site.added). One part of ``App`` (homevideo.site.app)."""

from __future__ import annotations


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
        found = self.uploads.listed()
        if any(u["stage"] == "added" for u in found):
            self.media.refresh()
        for u in found:
            item = (u.get("status") or {}).get("item")
            movie = self.media.movies.get(item) if u["stage"] == "added" and isinstance(item, str) else None
            if movie:
                # (Its lighter versions are made by another job, after it is in.)
                u["lighter"] = bool(self.media.streams and self.media.streams.describe(movie))
                u["to_name"] = sum(not x["named"] for x in self.named_extras(item))
        return {"uploads": found, "there": self.uploads.there(), "importer": self.uploads.importer()}
