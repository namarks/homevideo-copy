"""The Discs and requests page (homevideo.site.discs).

One part of the request handler (homevideo.site.web).
"""

from __future__ import annotations

from urllib.parse import parse_qs, urlsplit

from ..discs import disc_fields
from ..uploads import Refused, _clean


class DiscEdits:
    """Everything under /api/discs and /api/requests, and their pictures. For a login
    without Movies on its page none of it is there."""

    def discs_get(self, parts: list[str], user: dict):
        if not self.app.can_see_discs(user):
            return self.error(404, "not found")
        if parts == ["api", "discs"]:
            return self.send_json(self.app.discs_payload(user))
        if parts == ["api", "requests", "search"]:
            q = parse_qs(urlsplit(self.path).query)
            kind, name = q.get("kind", ["movie"])[0], q.get("name", [""])[0][:300]
            if kind not in ("movie", "tv"):
                return self.error(400, "movie or tv")
            try:
                return self.send_json(self.app.search_titles(kind, name))
            except Refused as exc:
                return self.error(exc.status, str(exc))
        data = None
        if len(parts) == 5 and parts[:3] == ["api", "requests", "poster"] and self.app.uploads:
            data = self.app.uploads.poster(parts[3], parts[4])
        elif len(parts) == 3 and parts[0] == "media" and _number(parts[2]):
            store = self.app.store
            data = (store.disc_picture if parts[1] == "disc" else store.request_poster)(int(parts[2]))
        if not data:
            return self.error(404, "not found")
        return self.send_bytes(data, "image/jpeg", "private, max-age=86400")

    def discs_change(self, method: str, parts: list[str], user: dict):
        """Every change answers the page's data as it is now."""
        app, name, admin = self.app, user["username"], bool(user["is_admin"])
        if not app.can_see_discs(user):
            return self.error(404, "not found")
        what, rest = parts[1], parts[2:]
        if len(rest) > 1 or (rest and rest != ["seen"] and not _number(rest[0])):
            return self.error(404, "not found")
        own = what == "requests" and method == "POST"  # (anyone's; the rest is for admins)
        if not admin and (not own or rest == ["seen"]):
            return self.error(403, "only an admin can do that")
        data = self.read_json(names=False) if method != "DELETE" else {}
        if data is None:
            return None
        number = int(rest[0]) if rest and rest != ["seen"] else None
        try:
            if own and rest == ["seen"]:
                app.requests_seen(user)
                return self.send_json({"ok": True})
            if own and number is None:
                app.ask_for(data, user)
                done = True
            elif own:
                done = app.store.join_request(number, name, bool(data.get("on")))
            elif what == "requests" and method == "PATCH" and number is not None:
                if data.get("outcome") not in (None, "added", "no"):
                    return self.error(400, "added, no or null")
                done = app.store.close_request(number, data.get("outcome"), _clean(data.get("answer")), name)
            elif what == "requests" and method == "DELETE" and number is not None:
                done = app.store.drop_request(number)
            elif what == "discs" and method == "POST" and number is None and not rest:
                app.store.add_discs([disc_fields(data)], name)
                done = True
            elif what == "discs" and method == "PATCH" and number is not None:
                changes = disc_fields(data, whole=False)
                # (Another title, year or kind: the number was the old one's.)
                was = next((d for d in app.store.discs() if d["id"] == number), None)
                if was and "number" not in changes and any(
                        k in changes and changes[k] != was[k] for k in ("title", "year", "kind")):
                    changes["number"] = None
                done = bool(changes) and app.store.change_disc(number, changes, name)
            elif what == "discs" and method == "DELETE" and number is not None:
                done = app.store.change_disc(number, None, name)
            else:
                return self.error(404, "not found")
        except Refused as exc:
            return self.error(exc.status, str(exc))
        except ValueError as exc:
            return self.error(400, str(exc))
        return self.send_json(app.discs_payload(user)) if done else self.error(404, "it isn't there any more")


def _number(text: str) -> bool:
    return text.isascii() and text.isdigit() and len(text) < 10
