"""Reading a request and sending an answer: JSON, cookies, who is signed in,
timing, and the checks every change goes through.

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import time
from http.cookies import SimpleCookie
from urllib.parse import parse_qs, unquote, urlsplit

from .common import (COOKIE, NAME_REFUSED, OLD_COOKIES, NO_PERSON, SLOW, name_fault, names_by_id,
                     typed_names)


class Plumbing:
    """Requests in, answers out."""

    # Apps tell this server apart from another device at the same home-network
    # address by this name.
    server_version = "homevideo/1"
    protocol_version = "HTTP/1.1"

    # ---- plumbing --------------------------------------------------------

    def log_message(self, fmt, *args):  # quieter: no query strings, no tokens
        pass

    def finish(self):
        try:
            super().finish()
        finally:
            self.app.store.release()

    def client_addr(self) -> str:
        addr = self.client_address[0]
        forwarded = self.headers.get("X-Forwarded-For")
        if forwarded and addr in self.app.trusted_proxies:
            return forwarded.split(",")[-1].strip()
        return addr

    def send_kept(self, data: dict, user: dict):
        """Answer with one of the big lists the page starts with, which the browser may
        keep to draw from at once the next time (static/js/session.js, ``kept``): only
        when the page asks for it by the login it is for (``?as=<login>``), so that no
        login is ever shown what another one was sent. The browser asks again each
        time all the same, and is told "still the same" (304) when it is."""
        asked = parse_qs(urlsplit(self.path).query).get("as", [""])[0]
        keep = asked == user["username"] and not data.get("warming")
        if keep:  # (the time of the answer is no part of what it says)
            data = {k: v for k, v in data.items() if k != "generated_at"}
        self.send_json(data, keep=keep)

    def send_json(self, data, status: int = 200, cookie: str | list[str] | None = None,
                  keep: bool = False, headers: dict[str, str] | None = None):
        followed = self.app.followed_rules()
        if followed and isinstance(data, dict):  # what this change shared by itself, or took back
            data = {**data, "rules": {**followed, **data.get("rules", {})}}
        body = json.dumps(data, separators=(",", ":")).encode()
        etag = f'W/"{hashlib.sha256(body).hexdigest()[:32]}"' if keep else None
        if etag and etag in (self.headers.get("If-None-Match") or ""):
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, no-cache")
            self.end_headers()
            return
        gz = "gzip" in (self.headers.get("Accept-Encoding") or "") and len(body) > 2048
        if gz:
            body = gzip.compress(body, 5)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        # (no-cache: kept, but asked about each time.)
        self.send_header("Cache-Control", "private, no-cache" if etag else "no-store")
        if etag:
            self.send_header("ETag", etag)
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        if gz:
            self.send_header("Content-Encoding", "gzip")
        for one in [cookie] if isinstance(cookie, str) else cookie or []:
            self.send_header("Set-Cookie", one)
        self.send_header("Content-Length", str(len(body)))
        if self.close_connection:
            self.send_header("Connection", "close")  # so the client knows
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def error(self, status: int, message: str):
        if self.command in ("POST", "PATCH", "DELETE") and not getattr(self, "_body_read", True) \
                and (self.headers.get("Transfer-Encoding") or int(self.headers.get("Content-Length") or 0)):
            # Refused before reading what was sent: those bytes would be read
            # as the next request on this connection. Close it instead.
            self.close_connection = True
        self.send_json({"error": message}, status)

    def read_json(self, names: bool = True, one: bool = True,
                  most: int = 64 * 1024) -> dict | None:
        """The request's JSON object, or None once an error is sent. ``names``:
        the body may name people (everything but a password form), so its name
        fields are checked: ``name_fault``, and none may be a person this login
        is not allowed to see. ``one``: nor may one be a bare name that several
        people share (409 with ``choices``, their labels): the handler would have
        to guess whom it means. A handler that asks which itself says False.
        ``most``: the bytes it may have (a list of thousands of items needs more)."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > most:
            self.error(413, "request too large")
            return None
        self._body_read = True
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            self.error(400, "invalid JSON")
            return None
        if not isinstance(data, dict):
            self.error(400, "expected a JSON object")
            return None
        # (A movies-only login is told nothing about names either, not even which there are.)
        if not names or self.app.movies_only():
            return data
        # People given by id are named first: the rest of the request reads the
        # name each of them goes by now, as if the page had sent that.
        hidden = self.app.hidden_people()

        def named(pid):
            name = self.app.person_named(pid)
            return None if name is None or hidden.has(name) else name
        fault = names_by_id(data, named)
        if fault:
            self.error(404 if fault == NO_PERSON else 400, fault)
            return None
        fault = name_fault(data)
        if fault:
            self.error(400, fault)
            return None
        # Nothing a login sends may name someone it is not allowed to see: the
        # name would be taken as that person (one person per name), and the
        # change would land on them unseen. (The page was never sent the name,
        # so only someone typing it gets here.)
        if hidden and any(hidden.has(n) for n in typed_names(data)):
            self.error(400, NAME_REFUSED)
            return None
        if one:
            for name in typed_names(data):
                if self.several(name):
                    return None
        return data

    def several(self, name: str) -> bool:
        """Answer 409 when ``name`` is a bare name several people share (see
        ``read_json``): True once that is sent."""
        who = self.app.several(name)
        if not who:
            return False
        self.send_json({"error": f"More than one person is called {' '.join(name.split())}. "
                                 "Pick one of them.",
                        "choices": self.app.seen([p["name"] for p in who])}, 409)
        return True

    def token(self) -> str | None:
        cookie = SimpleCookie(self.headers.get("Cookie") or "")
        for name in (COOKIE, *OLD_COOKIES):
            if cookie.get(name) and cookie[name].value:
                return cookie[name].value
        # An iPhone's own background sending (web/phone.py) carries no cookies of ours.
        if self.path_parts()[:2] == ["api", "phone"]:
            kind, _, token = (self.headers.get("Authorization") or "").partition(" ")
            if kind.lower() == "bearer":
                return token.strip() or None
        return None

    def user(self) -> dict | None:
        user = self.app.store.session_user(self.token())
        self.app.set_viewer(user)  # everything this request lists is as this login sees it
        return user

    def cookie(self, value: str, max_age: int) -> list[str]:
        """Set-Cookie lines for the session: the cookie, and the same value under
        its earlier names (OLD_COOKIES) for apps and pages from before a rename."""
        proto = self.headers.get("X-Forwarded-Proto")
        secure = self.app.secure_cookies or (proto == "https" and
                                             self.client_address[0] in self.app.trusted_proxies)
        lines = []
        for name in (COOKIE, *OLD_COOKIES):
            parts = [f"{name}={value}", "Path=/", "HttpOnly", "SameSite=Lax", f"Max-Age={max_age}"]
            if secure:
                parts.append("Secure")
            lines.append("; ".join(parts))
        return lines

    def path_parts(self) -> list[str]:
        return [unquote(p) for p in urlsplit(self.path).path.split("/") if p]

    # ---- dispatch --------------------------------------------------------

    def do_HEAD(self):
        self.do_GET()

    def timed(self, run):
        """Run a request; one that takes over SLOW seconds goes in the log
        (path only, no query string), so slowness can be found later."""
        self.app.set_viewer(None)  # a reused thread never keeps the last login
        start = time.monotonic()
        try:
            run()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            took = time.monotonic() - start
            if took > SLOW:
                print(f"slow: {self.command} {urlsplit(self.path).path} {took:.1f} s",
                      flush=True)

    def do_GET(self):
        self.timed(lambda: self.route_get(self.path_parts()))

    def face_path(self) -> bool:
        """Whether this request may change faces (not a family-tree or details edit)."""
        parts = self.path_parts()
        return ((parts[:2] in (["api", "faces"], ["api", "people"]) or parts[-1:] == ["faces"])
                and parts not in (["api", "people", "family"], ["api", "people", "info"]))

    def changing(self, method: str):
        self._body_read = False  # see error()
        self.app._local.fresh = True  # see App.faces_version
        faces = method == "POST" and self.face_path()
        self.app._local.exact = faces  # a face change reads the newest faces (App._stale_ok)
        try:
            self.timed(lambda: self.mutate(method))
        finally:
            self.app._local.fresh = self.app._local.exact = False
            self.app._version_cache = None
            if faces:
                # Counted once it's written, so a build made before the change
                # (e.g. while checking the request) can't pass for a newer one.
                self.app.face_changed()

    def do_POST(self):
        self.changing("POST")
        if self.face_path():
            self.app.warm_soon()  # a face changed: redo faces and People now, not on the next visit

    def do_PATCH(self):
        self.changing("PATCH")

    def do_DELETE(self):
        self.changing("DELETE")

    def do_OPTIONS(self):
        """An iPhone asks this before it sends a photo by itself: whether a file that was cut
        off can carry on where it stopped. Not here (501): it sends it again from the start."""
        self.close_connection = True  # (whatever came with the question is not read)
        self.error(501, "a file is sent whole")
