"""Sending movies and TV to the library (homevideo.site.uploads), and what anyone in
the family adds (homevideo.site.added).

One part of the request handler (homevideo.site.web).
"""

from __future__ import annotations

import re
import traceback
from urllib.parse import parse_qs, urlsplit

from .. import added
from ..uploads import AWAY, PIECE, PIECE_MAX, Refused


class UploadEdits:
    """The Uploads page's requests (admins; Slipcase and other senders use them too)."""

    def uploads_get(self, rest: list[str], user: dict):
        if not self.app.can_upload(user):
            return self.error(404, "not found")
        if not rest:
            try:
                return self.send_json(self.app.uploads_payload())
            except Refused as exc:
                return self.error(exc.status, str(exc))
            except OSError as exc:  # (the storage went away while it was read)
                print(f"uploads: {exc}", flush=True)
                return self.error(503, AWAY)
        if rest == ["search"]:
            q = parse_qs(urlsplit(self.path).query)
            kind, name = q.get("kind", ["movie"])[0], q.get("name", [""])[0][:300]
            if kind not in ("movie", "tv"):
                return self.error(400, "movie or tv")
            try:
                return self.send_json(self.app.uploads.search(self.app.media, kind, name))
            except Refused as exc:
                return self.error(exc.status, str(exc))
        if rest in (["shows"], ["episodes"]):
            number = parse_qs(urlsplit(self.path).query).get("id", [""])[0]
            if rest == ["episodes"] and not re.fullmatch(r"[1-9][0-9]{0,8}", number):
                return self.error(400, "say which show, by TVDB's number")
            uploads, media = self.app.uploads, self.app.media
            try:
                return self.send_json({"shows": uploads.shows(media)} if rest == ["shows"]
                                      else uploads.episodes(media, int(number)))
            except Refused as exc:
                return self.error(exc.status, str(exc))
        if len(rest) == 3 and rest[0] == "poster":
            data = self.app.uploads.poster(rest[1], rest[2])
            return self.send_bytes(data, "image/jpeg", "private, max-age=86400") if data \
                else self.error(404, "no picture")
        return self.error(404, "not found")

    def uploads_change(self, method: str, rest: list[str], user: dict):
        if not self.app.can_upload(user):
            return self.error(404, "not found")
        uploads = self.app.uploads
        try:
            if method == "DELETE" and len(rest) == 1:
                return self.send_json({"gone": uploads.cancel(rest[0])})
            if method != "POST":
                return self.error(404, "not found")
            if len(rest) == 3 and rest[1] == "files":
                return self.take_piece(rest[0], rest[2])
            if not rest or (len(rest) == 2 and rest[1] in ("finish", "again")):
                data = self.read_json(names=False)
                if data is None:
                    return None
                one = uploads.start(data, user["username"]) if not rest else \
                    uploads.finish(rest[0]) if rest[1] == "finish" else \
                    uploads.again(rest[0], data.get("match"))
                return self.send_json({"upload": one, "piece": PIECE})
        except Refused as exc:
            return self.refuse(exc)
        except OSError as exc:  # (the storage went away, or is full)
            # (All of it: a network share can fail at any step, also when a file is closed.)
            print(f"upload: {''.join(traceback.format_exception(exc))}", end="", flush=True)
            return self.refuse(Refused("the server couldn't save that; it will work again "
                                       "once its storage is back", 503))
        return self.error(404, "not found")

    def refuse(self, exc: Refused):
        if exc.more and getattr(self, "_body_read", False):
            return self.send_json({"error": str(exc), **exc.more}, exc.status)
        return self.error(exc.status, str(exc))

    def take_piece(self, upload_id: str, n: str):
        piece = self.read_piece(n)
        if piece is None:
            return None
        at, data = piece
        have = self.app.uploads.add_piece(upload_id, int(n), at, data,
                                          self.headers.get("X-Piece-SHA256"))
        return self.send_json({"have": have})

    def read_piece(self, n: str = "0") -> tuple[int, bytes] | None:
        """(where it goes, the piece itself), or None once an error is sent."""
        at = parse_qs(urlsplit(self.path).query).get("at", [""])[0]
        length = self.headers.get("Content-Length") or ""
        if not all(x.isascii() and x.isdigit() and len(x) < 16 for x in (n, at, length)) or not int(length):
            self.error(400, "say which piece this is")
            return None
        if int(length) > PIECE_MAX:
            self.error(413, f"send at most {PIECE_MAX} bytes at a time")
            return None
        # (Read whole before anything is locked or written: a sender whose
        # connection hangs holds up nobody, itself included when it tries again.)
        data = self.rfile.read(int(length))
        if len(data) != int(length):
            self.close_connection = True
            return None
        self._body_read = True
        return int(at), data

    # ---- what anyone in the family adds --------------------------------------------

    def deleted_get(self, parts: list[str], user: dict):
        """GET /api/deleted, /media/deleted/<item>."""
        if not self.app.can_add(user):
            return self.error(404, "not found")
        store, who = self.app.added, user["username"]
        if parts == ["api", "deleted"]:
            return self.send_json({"items": store.deleted_by(who)})
        try:
            path = store.deleted_picture(who, parts[2]) if len(parts) == 3 else None
            body = path and path.read_bytes()
        except (added.Refused, OSError):
            body = None
        return self.send_bytes(body, "image/jpeg", "private, no-cache") if body else self.error(404, "no picture")

    def deleted_change(self, user: dict):
        """POST /api/deleted {items, do: delete | back | erase}."""
        if not self.app.can_add(user):
            return self.error(404, "not found")
        data = self.read_json(names=False)
        if data is None:
            return None
        store, who = self.app.added, user["username"]
        do = {"delete": store.delete, "back": store.put_back, "erase": store.erase}.get(str(data.get("do")))
        if do is None:
            return self.error(400, "do: delete, back or erase")
        try:
            do(who, data.get("items"))
        except added.Refused as exc:
            return self.refuse(exc)
        except OSError as exc:
            print(f"add: {exc}", flush=True)
            return self.refuse(added.Refused(added.AWAY, 503))
        return self.send_json({"items": store.deleted_by(who)})

    def add_change(self, method: str, rest: list[str], user: dict):
        """POST /api/add, /api/add/<id>?at=, /api/add/<id>/finish; DELETE /api/add/<id>."""
        if not self.app.can_add(user):
            return self.error(404, "not found")
        store, who = self.app.added, user["username"]
        try:
            if method == "DELETE" and len(rest) == 1:
                store.cancel(who, rest[0])
                return self.send_json({"ok": True})
            if method == "POST" and len(rest) == 1:
                piece = self.read_piece()
                if piece is None:
                    return None
                return self.send_json({"have": store.add_piece(
                    who, rest[0], *piece, self.headers.get("X-Piece-SHA256"))})
            if method == "POST" and (not rest or (len(rest) == 2 and rest[1] == "finish")):
                data = self.read_json(names=False)
                if data is None:
                    return None
                return self.send_json(store.start(who, data) if not rest else store.finish(who, rest[0], data))
        except added.Refused as exc:
            return self.refuse(exc)
        except OSError as exc:  # (the storage went away, or is full)
            print(f"add: {exc}", flush=True)
            return self.refuse(added.Refused(added.AWAY, 503))
        return self.error(404, "not found")
