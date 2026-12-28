"""Changes to videos and other items: details, clip moves, who may see what,
Highlights, family questions, albums, comments.

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations

from ..library import apply_edits, check_edit
from ..store import name_key

SHARE_MOST = 20_000  # items one change of who may see them can name...
SHARE_BYTES = 2 * 1024 * 1024  # ...and the bytes that takes


class Edits:
    """Changes to items."""

    def move_clip(self, sid: str, user: dict):
        if not user["can_edit"]:
            return self.error(403, "this login cannot edit")
        scene = self.app.visible_scene(sid)
        if scene is None:
            return self.error(404, "no such scene")
        data = self.read_json()
        if data is None:
            return
        try:
            move = self.app.move_clip(scene, int(data.get("clip")), str(data.get("to") or ""),
                                      user["username"])
        except (TypeError, ValueError) as exc:
            return self.error(400, str(exc))
        return self.send_json({"move": move, "clip_moves": self.app.visible_clip_moves()})

    def recut(self, sid: str, user: dict):
        if not user["can_edit"]:
            return self.error(403, "this login cannot edit")
        scene = self.app.visible_scene(sid)
        if scene is None:
            return self.error(404, "no such scene")
        data = self.read_json()
        if data is None:
            return
        try:
            asked = self.app.recut(scene, data, user["username"])
        except ValueError as exc:
            return self.error(400, str(exc))
        return self.send_json({"asked": [r["id"] for r in asked], "recuts": self.app.visible_recuts()})

    def undo_recut(self, recut_id: str, user: dict):
        # (As for a clip move: too late once it has happened, and one about a video this
        # login may not see isn't there.)
        waiting = self.app.recuts()
        seen = {r["id"] for r in self.app.visible_recuts(waiting)}
        if not recut_id.isdigit() or int(recut_id) in {r["id"] for r in waiting} - seen:
            return self.error(404, "no such change")
        try:
            self.app.store.undo_recut(int(recut_id), user["username"], bool(user["is_admin"]))
        except KeyError:
            return self.error(404, "no such change")
        except PermissionError as exc:
            return self.error(403, str(exc))
        except ValueError as exc:
            return self.error(409, str(exc))
        return self.send_json({"recuts": self.app.visible_recuts()})

    def edit(self, sid: str, user: dict):
        if not user["can_edit"]:
            return self.error(403, "this login cannot edit")
        scene = self.app.visible_scene(sid)
        if scene is None:
            return self.error(404, "no such scene")
        data = self.read_json()
        if data is None:
            return
        try:
            changes = {k: check_edit(k, v) for k, v in data.items()}
        except ValueError as exc:
            return self.error(400, str(exc))
        if "people" in changes:
            # This login was sent the list without the people it may not see:
            # they stay on it, whatever came back.
            asked = changes["people"]
            changes["people"] = self.app.people_to_store(scene, asked)
            # (For the face-name bookkeeping below, a reset still names nobody
            # but the people it could not take off.)
            data["people"] = (changes["people"] if asked is not None else
                              [p for p in changes["people"] or [] if self.app.is_hidden(p)])
        # An edit equal to the pipeline's own value is no edit at all.
        base = apply_edits(scene, {})
        for field, value in list(changes.items()):
            if field not in ("date", "date_approximate") and value == base.get(field):
                changes[field] = None
        # So is the suggested title this login was shown (serve --titles), sent
        # back unchanged: the video keeps following the titles file. Only when the
        # video shows that suggestion now: a title someone typed earlier that
        # happens to read the same stays theirs.
        if (changes.get("title") is not None
            and changes["title"] == self.app.suggested_title(scene)):
            changes["title"] = None
        if "date" in changes and "date_approximate" in changes:
            if (changes["date"] == base["date"]
                and changes["date_approximate"] == base["approximate"]
                and base["date_precision"] != "guess"):
                changes["date"] = changes["date_approximate"] = None
        dropped = set()
        if "people" in data:
            # A face-given name someone takes off People by hand is theirs
            # from now on: if they add it back, faces never remove it. (Unless
            # they take the edit itself back: `App.mark_again`.)
            kept = {name_key(p) for p in (data["people"] or [])}
            dropped = self.app.given(sid) - kept
            for name in dropped:
                self.app.mark(sid, name, False)
        self.app.add_edits(scene, changes, user["username"], unmarked=dropped)
        shown = self.app.shown_out(scene)
        shown["comments"] = self.app.store.comments().get(sid, [])
        return self.send_json(shown)

    def visibility_edit(self, what: str, user: dict):
        """Who may see items, said by their owner, or by an admin for what is nobody's
        (POST /api/visibility {items, level, logins};
        level null = back to the default; or {undo: <the ``undo`` of such a change>}:
        take that one back), who may see a person (POST
        /api/person-visibility {name, level, logins}), whose photos are suggested (POST
        /api/photo-people {name, on}), and photos on for the family (POST
        /api/photo-settings {family: bool}), and whose photos a login is shown by
        themselves (POST /api/photo-follow {login, name, dry})."""
        data = self.read_json(most=SHARE_BYTES if what == "visibility" else 64 * 1024)
        if data is None:
            return
        who = user["username"]
        if what == "visibility" and "undo" in data:
            at = data["undo"]
            if not isinstance(at, (int, float)) or isinstance(at, bool):
                return self.error(400, "undo says which change to take back")
            items = self.app.store.undo_visibility(at, who, self.app.access().may_share)
            return self.send_json({"rules": self.rules_now(items, user)})
        if what == "visibility":
            items, seen = data.get("items"), self.app.access()
            if not (isinstance(items, list) and items and len(items) <= SHARE_MOST
                    and all(isinstance(i, str) for i in items)):
                return self.error(400, "items must be a list of item keys")
            photos = self.app.photos.catalog() if self.app.photos is not None else {}
            for item in items:
                kind, _, rest = item.partition(":")
                ok = ((kind == "scene" and self.app.library.get(rest) is not None)
                      or (kind == "photo" and rest.isdigit() and int(rest) in photos)
                      or (kind == "media" and self.app.media is not None
                          and self.app.media.item(rest) is not None)
                      or (kind == "doc" and rest.isdigit()
                          and self.app.store.item(int(rest)) is not None)
                      or (kind == "recipe" and self.app.recipes is not None
                          and self.app.recipes.get(rest) is not None))
                # A person is not an item: who may see them is set by name
                # (/api/person-visibility, which a login left out of them cannot
                # reach), never here by a number kept from before.
                # (What another admin keeps to themselves is not there for this one.)
                if not ok or not seen.can_see(item):
                    return self.error(404, f"no such item: {item}")
                if not seen.may_share(item):
                    return self.error(403, "only the person whose it is can choose who sees it")
            logins = data.get("logins") or []
            if not (isinstance(logins, list) and all(isinstance(u, str) for u in logins)):
                return self.error(400, "logins must be a list of login names")
            try:
                at = self.app.store.set_visibility_of(items, data.get("level"), logins, who)
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json({"rules": self.rules_now(items, user), "undo": at})
        if what == "person-visibility":
            # Who may see a person, by name (a name only typed into People lists
            # so far becomes a person in the faces database, as in the tree).
            name = " ".join(str(data.get("name") or "").split())[:80]
            if not name:
                return self.error(400, "a name is needed")
            if self.app.faces is None:
                return self.error(404, "faces are not set up on this site")
            logins = data.get("logins") or []
            if not (isinstance(logins, list) and all(isinstance(u, str) for u in logins)):
                return self.error(400, "logins must be a list of login names")
            level = data.get("level")
            with self.app.faces.connect(write=True) as db:
                pid = self.app.faces.person_id(db, self.app.spelling(name), who,
                                               create=level is not None)
            if pid is None:
                return self.send_json({"name": name, "rule": None})
            try:
                # "family" is what no rule means for a person: keep none.
                # The rule goes on the people merged into them as well, in place
                # of whatever came along with them: "Everyone" ends those too,
                # and a merge taken back later leaves each of them as hidden as
                # the merged person was.
                for one in (pid, *sorted(self.app.faces.merged_ids(pid))):
                    self.app.store.set_visibility(f"person:{one}",
                                                  None if level == "family" else level, logins, who)
            except ValueError as exc:
                return self.error(400, str(exc))
            self.app.set_viewer(user)
            return self.send_json({"name": name, "id": pid, "rule": self.app.person_rule(pid)})
        if what == "photo-people":
            name = " ".join(str(data.get("name") or "").split())
            if not name:
                return self.error(400, "a name is needed")
            self.app.share_person(name, bool(data.get("on")), who)
            return self.send_json({"share_people": sorted(self.app.share_people().values(),
                                                          key=str.lower)})
        if what == "photo-follow":
            return self.photo_follow(data, user)
        self.app.store.set_setting("photos_family", "1" if data.get("family") else None)
        return self.send_json({"family_on": bool(data.get("family"))})

    def rules_now(self, items: list[str], user: dict) -> dict:
        """The rules on these items, just changed. (A repeat made private takes the photo
        shared by itself back: `App.follow_photos`.)"""
        if self.app.photos is not None and any(i.startswith("photo:") for i in items):
            self.app.photos.tell()
        self.app.set_viewer(user)
        acc = self.app.access()
        return {i: acc.rule(i) for i in items}

    def photo_follow(self, data: dict, user: dict):
        """Admins: POST /api/photo-follow (`App.follow_photos`)."""
        if self.app.photos is None:
            return self.error(404, "photos are not set up on this site")
        login, name, pid = data.get("login"), data.get("name"), None
        if not isinstance(login, str):
            return self.error(400, "login says whom to share with")
        whom = self.app.store.get_user(login) if name is not None else None
        if whom and whom["movies_only"]:
            return self.error(400, f"{whom['display_name']} has movies and TV shows only.")
        if name is not None:
            pid = self.app.people_index()["ids"].get(name_key(name))
            if pid is None:
                return self.error(404, "Nobody here has that name.")
        self.app.photos.catalog()  # (nothing is shared before it is there)
        who, follows = user["username"], self.app.store.photo_follows()
        follows.pop(login, None)
        if pid is not None:
            follows[login] = {"person_id": pid, "by": who}
        if data.get("dry"):
            changes = self.app.follow_photos(follows, who, dry=True)
            return self.send_json({"photos": sum(login in to for to in changes.values())})
        try:
            self.app.store.set_photo_follow(login, pid, who)
        except ValueError as exc:
            return self.error(400, str(exc))
        self.app.follow_photos(by=who)
        return self.send_json({"sharing": self.app.sharing()})

    def photo_class_edit(self, user: dict):
        """Admins: POST /api/photo-class {ids, highlight}: show these photos in
        Highlights (true), keep them out (false) or leave it to the classifier
        (null). Answers {classes: {id: where it is filed now}}."""
        if self.app.photos is None or self.app.photos.classes is None:
            return self.error(404, "Highlights are not set up (serve --photo-classes)")
        data = self.read_json()
        if data is None:
            return
        ids = data.get("ids")
        if not (isinstance(ids, list) and ids and len(ids) <= 5000
                and all(isinstance(i, int) and not isinstance(i, bool) for i in ids)):
            return self.error(400, "ids must be a list of photo ids")
        highlight = data.get("highlight")
        if highlight not in (True, False, None):
            return self.error(400, "highlight must be true, false or null")
        missing = [i for i in ids if self.app.photo_for(i) is None]  # also: not this login's to see
        if missing:
            return self.error(404, f"no such photo: {missing[0]}")
        self.app.store.set_photo_highlight(ids, highlight, user["username"])
        self.app.photos.tell()  # (a screenshot after all, or not one)
        return self.send_json({"classes": {str(i): self.app.photo_class(i) for i in ids}})

    def answer(self, qid: str, user: dict):
        if not user["can_edit"]:
            return self.error(403, "this login cannot edit")
        if qid not in {q["id"] for q in self.app.questions()}:
            return self.error(404, "no such question")
        data = self.read_json()
        if data is None:
            return
        answer = " ".join(str(data.get("answer") or "").split())[:200]
        note = str(data.get("note") or "").strip()[:4000]
        dont_know = bool(data.get("dont_know"))
        if not (answer or note or dont_know):
            return self.error(400, "write an answer, or say you don't know")
        self.app.store.add_answer(qid, answer, note, dont_know, user["username"])
        return self.send_json({"answers": self.app.visible_answers()})

    def album_edit(self, album_id: str | None, user: dict):
        """POST /api/albums {title, description, items}: a new album. POST
        /api/albums/<n> {title, description, add, remove, deleted}: change one.
        Editors make albums and put things in or take them out; its name, its
        words and deleting it are for whoever made it, or an admin."""
        if not user["can_edit"]:
            return self.error(403, "this login cannot edit")
        data = self.read_json()
        if data is None:
            return
        who = user["username"]

        def keys(field):
            got = data.get(field) or []
            if not (isinstance(got, list) and len(got) <= 2000
                    and all(isinstance(k, str) for k in got)):
                raise ValueError(f"{field} is a list of items")
            return self.app.visible_keys(dict.fromkeys(got))
        try:
            if album_id is None:
                add = keys("items")
                new = self.app.store.add_album(data.get("title"), data.get("description") or "", who)
                self.app.store.change_album_items(new, add, [], who)
            else:
                if not album_id.isdigit():
                    return self.error(404, "no such album")
                new = int(album_id)
                every = {a["id"]: a for a in self.app.store.albums(deleted=True)}
                album = every.get(new)
                # (A deleted album is only there for bringing it back.)
                if album is None or self.app.album_out(album, user) is None \
                        or (album["deleted_at"] and data.get("deleted") is not False):
                    return self.error(404, "no such album")
                own = {"title", "description", "deleted"} & set(data)
                if own and album["created_by"] != who and not user["is_admin"]:
                    return self.error(403, "only whoever made the album, or an admin, can do that")
                add, remove = keys("add"), keys("remove")
                deleted = data.get("deleted")
                self.app.store.update_album(
                    new, who, title=data.get("title") if "title" in data else None,
                    description=data.get("description") if "description" in data else None,
                    deleted=deleted if isinstance(deleted, bool) else None)
                self.app.store.change_album_items(new, add, remove, who)
        except ValueError as exc:
            return self.error(400, str(exc))
        album = next((a for a in self.app.store.albums() if a["id"] == new), None)
        return self.send_json({"album": self.app.album_out(album, user) if album else None,
                               "id": new})

    def comment(self, sid: str, user: dict):
        if self.app.visible_scene(sid) is None:
            return self.error(404, "no such scene")
        data = self.read_json()
        if data is None:
            return
        try:
            self.app.store.add_comment(sid, user["username"], str(data.get("text") or ""))
        except ValueError as exc:
            return self.error(400, str(exc))
        return self.send_json({"comments": self.app.store.comments().get(sid, [])})
