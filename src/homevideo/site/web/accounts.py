"""Signing in, welcome links, passwords, the admins' logins page, the site's name.

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations

from ..store import SESSION_DAYS
from .common import me, site_words

NO_MOVIES = "there are no movies or TV shows on this site"


class Accounts:
    """Logins and the site's name."""

    # ---- handlers --------------------------------------------------------

    def login(self):
        addr = self.client_addr()
        if self.app.throttle.blocked(addr):
            return self.error(429, "too many tries; wait a minute")
        data = self.read_json(names=False)
        if data is None:
            return
        user = self.app.store.check_login(str(data.get("username") or ""),
                                          str(data.get("password") or ""))
        if user is None:
            self.app.throttle.failed(addr)
            return self.error(401, "wrong name or password")
        return self.signed_in(user["username"])

    def signed_in(self, username: str):
        token = self.app.store.new_session(username)
        user = self.app.store.session_user(token)
        more = {}
        if self.app.can_add(user):
            # For a program that sends photos (camera/): who sees private things besides them,
            # by name, or null when that is they themselves.
            keeper = self.app.store.keeper()
            more["keeper"] = None if keeper == username else next(
                (u["display_name"] for u in self.app.store.users() if u["username"] == keeper), None)
        return self.send_json({"user": me(user), **more},
                              cookie=self.cookie(token, SESSION_DAYS * 86400))

    # ---- welcome links and passwords ----

    def invite_info(self, token: str):
        addr = self.client_addr()
        if self.app.throttle.blocked(addr):
            return self.error(429, "too many tries; wait a minute")
        user = self.app.store.invite_user(token)
        if user is None:
            self.app.throttle.failed(addr)
            return self.error(404, "this link has expired or was already used")
        return self.send_json({"username": user["username"],
                               "display_name": user["display_name"],
                               "movies_only": bool(user["movies_only"])})

    def redeem(self, token: str):
        addr = self.client_addr()
        if self.app.throttle.blocked(addr):
            return self.error(429, "too many tries; wait a minute")
        data = self.read_json(names=False)
        if data is None:
            return
        try:
            username = self.app.store.redeem_invite(token, str(data.get("password") or ""))
        except ValueError as exc:
            return self.error(400, str(exc))
        if username is None:
            self.app.throttle.failed(addr)
            return self.error(404, "this link has expired or was already used")
        return self.signed_in(username)

    def change_password(self, user: dict):
        addr = self.client_addr()
        if self.app.throttle.blocked(addr):
            return self.error(429, "too many tries; wait a minute")
        data = self.read_json(names=False)
        if data is None:
            return
        if self.app.store.check_login(user["username"], str(data.get("current") or "")) is None:
            self.app.throttle.failed(addr)
            return self.error(403, "your current password is not right")
        try:
            self.app.store.set_password(user["username"], str(data.get("new") or ""))
        except ValueError as exc:
            return self.error(400, str(exc))
        return self.signed_in(user["username"])  # other devices are signed out

    def say_who(self, user: dict):
        """Who the login asking is on the family tree: someone in it, as this login
        sees it, or nobody (``i_am`` null: asked, and passed over)."""
        data = self.read_json()
        if data is None:
            return
        person = data.get("i_am")
        if person is not None and not any(p["id"] == person and p["kind"] != "pet"
                                          for p in self.app.family_tree()["people"]):
            return self.error(404, "no such person on the family tree")
        self.app.store.say_person(user["username"], person)
        return self.send_json({"user": me(self.app.store.session_user(self.token()))})

    # ---- admin ----

    def admin(self, method: str, rest: list[str], user: dict):
        if method == "POST" and not rest:
            data = self.read_json()
            if data is None:
                return
            if data.get("movies_only") and not self.app.media:
                return self.error(400, NO_MOVIES)
            try:
                name = self.app.store.add_user(str(data.get("username") or ""),
                                               str(data.get("display_name") or ""),
                                               bool(data.get("can_edit", True)),
                                               bool(data.get("is_admin", False)),
                                               bool(data.get("movies_only", False)))
            except ValueError as exc:
                return self.error(400, str(exc))
            self.admins_changed(data)
            return self.send_json({"user": self.login_out(name)})
        if len(rest) == 0 or self.app.store.get_user(rest[0]) is None:
            return self.error(404, "no such login")
        name = rest[0]
        if method == "PATCH" and len(rest) == 1:
            data = self.read_json()
            if data is None:
                return
            if name == user["username"] and (data.get("disabled")
                                             or data.get("is_admin") is False):
                return self.error(400, "you can't turn off or demote your own login")
            if data.get("movies_only") and not self.app.media:
                return self.error(400, NO_MOVIES)
            fields = {k: data.get(k) for k in ("display_name", "can_edit", "is_admin", "can_watch",
                                               "movies_only", "disabled") if k in data}
            try:
                self.app.store.update_user(name, **fields)
            except ValueError as exc:
                return self.error(400, str(exc))
            if data.get("movies_only"):
                self.app.swept.clear()  # (their browsers are to let go of what they kept: `movies_only_me`)
            self.admins_changed(data)
            return self.send_json({"user": self.login_out(name)})
        if method == "POST" and rest[1:] == ["invite"]:
            try:
                token = self.app.store.new_invite(name, user["username"])
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json({"link": f"{self.base_url()}/#welcome={token}",
                                   "user": self.login_out(name)})
        return self.error(404, "not found")

    def admins_changed(self, data: dict) -> None:
        """The photos shared by themselves name the admins of now (`Store.share_followed`)."""
        if self.app.photos is not None and {"is_admin", "disabled"} & data.keys():
            self.app.photos.tell()

    def login_out(self, name: str) -> dict:
        return next(u for u in self.app.logins() if u["username"] == name)

    def base_url(self) -> str:
        if self.app.public_url:
            return self.app.public_url
        proto = self.headers.get("X-Forwarded-Proto")
        secure = self.app.secure_cookies or (proto == "https" and
                                             self.client_address[0] in self.app.trusted_proxies)
        host = self.headers.get("Host") or f"localhost:{self.server.server_port}"
        return f"{'https' if secure else 'http'}://{host}"

    def site_names(self):
        """The site's name, short name, family name and who to ask, and who has Movies
        on the page (admins). A field left out stays as it is; a blank one goes back
        to the default."""
        data = self.read_json()
        if data is None:
            return None
        if "movies_for_all" in data and not isinstance(data["movies_for_all"], bool):
            return self.error(400, "movies_for_all is true or false")
        fields = (("site_title", "title", 60, "name"), ("site_short", "short", 24, "short name"),
                  ("site_family", "family", 40, "family name"), ("site_contact", "contact", 40, "name to ask"))
        values = {f: " ".join(str(data.get(f) or "").split()) for _, f, _, _ in fields if f in data}
        for _, f, limit, what in fields:
            if len(values.get(f, "")) > limit:
                return self.error(400, f"keep the {what} under {limit} letters")
        for key, f, _, _ in fields:
            if f in values:
                self.app.store.set_setting(key, values[f] or None)
        if "movies_for_all" in data:
            self.app.store.set_setting("movies_for_all", "1" if data["movies_for_all"] else None)
        words = site_words(self.app.store.setting)
        return self.send_json({"title": words["TITLE"], "short": words["SHORT"],
                               "family": words["FAMILY"], "contact": words["CONTACT"]}
                              | ({"movies_for_all": data["movies_for_all"]} if "movies_for_all" in data else {}))
