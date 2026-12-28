"""What a login that has movies and TV shows only (``users.movies_only``) may ask for.

Such a login is no member of the family's library: not of its videos, photos, documents,
people or trees, nor of what is shared with everyone. So this is a list of what is
answered, not of what is kept back: an address that isn't here, a new one too, is a 404
for it, before any handler is asked.

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations

import hashlib
import re

_NAME = r"[^/]+"
# Method -> the addresses answered, their parts joined with "/". Each handler still
# decides for itself (who may watch, which movies are private, what is for admins).
ANSWERED = {
    "GET": (
        "api/library", "api/items", "api/collections",  # (empty: what the page and the apps start with)
        "api/progress",
        "api/media", f"api/media/(series|movie)/{_NAME}", f"api/media/{_NAME}/(download|stream)",
        f"media/(file|download)/{_NAME}", f"media/(art|still)/{_NAME}/{_NAME}",
        f"media/stream/{_NAME}/{_NAME}/{_NAME}",
        "api/discs", "api/requests/search", f"api/requests/poster/{_NAME}/{_NAME}",
        r"media/(disc|request)/\d+",
    ),
    "POST": (
        "api/progress", "api/password", "api/reports",
        f"api/media/{_NAME}/download",
        "api/requests", r"api/requests/\d+",
    ),
}
_ANSWERED = {method: re.compile("|".join(f"(?:{a})" for a in some)) for method, some in ANSWERED.items()}


class MoviesOnly:
    """The one gate such a login goes through."""

    @staticmethod
    def theirs(method: str, parts: list[str]) -> bool:
        """Whether this address is answered for a login that has only movies and TV shows."""
        found = _ANSWERED.get("GET" if method == "HEAD" else method)
        # (A part with a slash in it, sent as %2F, is no address of ours.)
        return bool(found and not any("/" in p for p in parts) and found.fullmatch("/".join(parts)))

    def not_theirs(self):
        """(Said why, so that a page still open from before starts over: js/session.js.)"""
        if self.command in ("POST", "PATCH", "DELETE"):
            self.close_connection = True  # (what was sent is not read)
        return self.send_json({"error": "not found", "movies_only": True}, 404)

    def sweep(self, user: dict | None) -> dict[str, str] | None:
        """With the first answer to "who am I" of such a login's session, its browser is told
        to let go of what it kept: pictures and lists from before, when it saw more. Once per
        session (and again after a restart of the server), or posters would never be kept."""
        if not user or not user["movies_only"]:
            return None
        session = hashlib.sha256((self.token() or "").encode()).hexdigest()
        if session in self.app.swept:
            return None
        self.app.swept.add(session)
        return {"Clear-Site-Data": '"cache"'}
