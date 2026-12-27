"""Signing in to iCloud for a daily copy of someone's photos (homevideo.site.icloud).

The page (``/icloud``) stands apart from the rest of the site on purpose: someone types their
Apple password into it. It loads two small scripts and nothing else, no text that anyone in
the family wrote is ever on it, and its rules for the browser (below) let it talk to this
site only, send no form anywhere and be put in no other page. The password stays in the
browser (static/icloud.js); a request that carries one is a fault, so nothing here takes one.

One part of the request handler (homevideo.site.web).
"""

from __future__ import annotations

from ..added import Refused
from .common import STATIC

RULES = ("default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
         "form-action 'none'; base-uri 'none'; frame-ancestors 'none'")


class ICloudSignIn:
    """/icloud and /api/icloud."""

    def icloud_can(self, user: dict) -> bool:
        return self.app.icloud is not None and self.app.icloud.can(user)

    def icloud_page(self, user: dict):
        """GET /icloud."""
        if not self.icloud_can(user):
            return self.error(404, "not found")
        body = (STATIC / "icloud.html").read_bytes()
        self.send_response(200)
        for name, value in (("Content-Type", "text/html; charset=utf-8"), ("Content-Length", str(len(body))),
                            ("Cache-Control", "no-store"), ("Content-Security-Policy", RULES),
                            ("Referrer-Policy", "no-referrer"), ("X-Content-Type-Options", "nosniff"),
                            ("Cross-Origin-Opener-Policy", "same-origin")):
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)
        return None

    def icloud_get(self, user: dict):
        """GET /api/icloud."""
        if not self.icloud_can(user):
            return self.error(404, "not found")
        keeper = self.app.store.keeper()
        name = next((u["display_name"] for u in self.app.store.users() if u["username"] == keeper), None)
        return self.send_json(self.app.icloud.said(user["username"])
                              | {"keeper": None if keeper == user["username"] else name})

    def icloud_change(self, method: str, rest: list[str], user: dict):
        """POST /api/icloud/start, /cancel, /disconnect, /<id of the sign-in>."""
        if not self.icloud_can(user) or method != "POST" or len(rest) != 1:
            return self.error(404, "not found")
        data = self.read_json(names=False, most=8 * 1024)
        if data is None:
            return None
        icloud, who = self.app.icloud, user["username"]
        try:
            if rest == ["start"]:
                return self.send_json(icloud.start(who, data))
            if rest == ["cancel"]:
                icloud.cancel(who)
                return self.send_json({"ok": True})
            if rest == ["disconnect"]:
                return self.send_json(icloud.disconnect(who))
            return self.send_json(icloud.answer(who, rest[0], data))
        except Refused as exc:
            return self.error(exc.status, str(exc))
        except OSError as exc:
            print(f"icloud: {type(exc).__name__}", flush=True)
            return self.error(503, "That didn't work. Try again in a little while.")
