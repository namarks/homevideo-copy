"""Who is asking, and what they may see.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

from ..access import Access
from ..library import apply_edits
from ..store import name_key
from .base import HiddenNames, NOBODY


class Viewer:
    """The login a request is for, and which people and videos it may see."""

    # ---- who may see what (homevideo.site.access) ---------------------------

    def set_viewer(self, user: dict | None) -> None:
        """Called by the handler for each request: whose view to give."""
        state = self.store.visibility_state()  # (first: a change after this is noticed)
        owners = self.store.owners() if user else {}
        self._req.access = Access(self.store.visibility(), user, owners,
                                  self.store.keeper() if owners else None,
                                  self.store, state, self.store.deleted()) if user else None
        self._req.hidden = self._req.hidden_ids = self._req.hidden_merged = None
        self._req.login_names = None
        self._req.whole = 0
        if user is None:  # (a new request: see `followed_rules`)
            self._req.followed = self._follow_no

    def logins(self) -> list[dict]:
        """For admins: every login and its state (``Store.users``), with whether it may
        watch movies and TV shows as things stand, and whether it has only those (both
        left out on a site without them)."""
        return [{k: self.can_watch_media(u) if k == "can_watch" else v for k, v in u.items()
                 if k not in ("can_watch", "movies_only") or self.media} for u in self.store.users()]

    def sharing(self) -> dict:
        """For admins: every login, and whether the other ones see shared photos at all.
        ``follows``: the person whose photos are shared with a login by themselves."""
        keys = ("username", "display_name", "is_admin", "disabled", "can_watch", "movies_only")
        follows = self.store.photo_follows() if self.faces is not None else {}
        ids = self.faces.survivors({f["person_id"] for f in follows.values()}) if follows else {}
        names = self.people_index()["now"] if follows else {}
        who = {login: names.get(ids[f["person_id"]]) for login, f in follows.items()}
        return {"logins": [{k: u[k] for k in keys if k in u}
                           | ({"follows": "" if self.is_hidden(who[u["username"]]) else who[u["username"]] or ""}
                              if u["username"] in who else {}) for u in self.logins()],
                "photos_family": self.store.setting("photos_family") == "1"}

    def circle(self) -> dict:
        """For whoever has things of their own here (and admins): who they can share
        them with, and who sees them in any case (``keeper``). ``movies_only``: the names of
        those who can sign in and see none of it, whoever it is shared with."""
        keeper, users = self.store.keeper(), self.store.users()
        return {"keeper": keeper,
                "logins": [{"username": u["username"], "display_name": u["display_name"]} for u in users
                           if not u["movies_only"] and (not u["disabled"] or u["username"] == keeper)],
                "movies_only": [u["display_name"] for u in users if u["movies_only"] and not u["disabled"]]}

    def owns_any(self) -> bool:
        acc = self.access()
        return acc is not None and acc.username in acc.owners.values()

    def who_sees(self, key: str) -> dict:
        """What an item's row says about who sees it: ``visibility``, the rule, for
        whoever may change it; and for something that belongs to someone, ``owner``:
        their login and name, and ``level``: private | logins | family (and for the
        keeper and admins, ``logins``: whom they chose; for everyone it was shared with,
        ``since``: when)."""
        acc = self.access()
        out: dict = {}
        if acc is None or acc.may_share(key):
            out["visibility"] = acc.rule(key) if acc else None
        whose = acc.owners.get(key) if acc else None
        if whose is not None:
            names = getattr(self._req, "login_names", None)
            if names is None:
                names = self._req.login_names = {
                    u["username"]: u["display_name"] for u in self.store.users()}
            rule = acc.rules.get(key)
            out["owner"] = {"login": whose, "name": names.get(whose, whose),
                            "level": rule["level"] if rule else "private"}
            if (acc.username == acc.keeper or acc.admin) and rule:  # (Manage counts who sees what)
                out["owner"]["logins"] = rule["logins"]
            if rule and rule["level"] != "private" and acc.username != whose:
                out["owner"]["since"] = rule["at"]
        return out

    def access(self) -> Access | None:
        return getattr(self._req, "access", None)

    def movies_only(self) -> bool:
        """Whether whoever asks has movies and TV shows, and nothing else here."""
        acc = self.access()
        return acc is not None and acc.movies_only

    # People an admin keeps from some logins (rules on ``person:<id>``). A hidden
    # person is left out of everything such a login is sent; nothing stored changes.

    def hidden_ids(self) -> frozenset[int]:
        """faces.db ids of the people this login may not see, as they are now: a
        rule set on someone since merged into another person is on that person."""
        cached = getattr(self._req, "hidden_ids", None)
        if cached is not None:
            return cached
        acc = self.access()
        out: frozenset[int] = frozenset()
        if acc is not None and self.faces is not None:
            blocked = acc.hidden_persons()
            # (Of the rules on them, one that leaves this login out is enough.)
            out = frozenset(now for now, owners in self.rules_in_force(acc).items()
                            if any(o in blocked for o in owners))
        self._req.hidden_ids = out
        return out

    def rules_in_force(self, acc: Access) -> dict[int, list[int]]:
        """{person (as they are now): the person ids whose rules apply to them}:
        their own rule (first), and the rules that came with people merged into
        them. They all hold: a login sees the person only if every one lets it."""
        ruled = {int(item[7:]) for item in acc.rules
                 if item.startswith("person:") and item[7:].isdigit()}
        if not ruled:
            return {}
        now = self.faces.survivors(ruled)
        out: dict[int, list[int]] = {}
        for pid in sorted(ruled, key=lambda i: (now[i] != i, i)):
            out.setdefault(now[pid], []).append(pid)
        return out

    @staticmethod
    def rules_together(rules: list[dict]) -> dict:
        """What several rules on one person come to, as one rule to show an admin:
        the logins every one of them lets in."""
        if len(rules) == 1:
            return {"level": rules[0]["level"], "logins": rules[0]["logins"]}
        logins = sorted(set.intersection(*(set(r["logins"] or []) for r in rules)))
        return {"level": "logins" if len(logins) > 1 else "private", "logins": logins}

    def person_rule(self, person_id: int | None) -> dict | None:
        """For admins: the rule in force on this person (see ``rules_in_force``)."""
        acc = self.access()
        if person_id is None or acc is None or not acc.admin or self.faces is None:
            return None
        owners = self.rules_in_force(acc).get(person_id)
        return self.rules_together([acc.rules[f"person:{o}"] for o in owners]) if owners else None

    def names_of(self, person_ids) -> set[str]:
        """Every name these people go by or went by: what the faces database knows
        (``FaceStore.names_of``) and the renames only the site knows of, those of
        names that were only typed into People lists (site.db ``name_changes``)."""
        return self.faces.names_of(person_ids, self.store.name_changes())

    def hidden_people(self) -> HiddenNames:
        """The names (every name they go by) of the people this login may not see
        (nobody, inside the site's own bookkeeping: ``whole_truth``). Ask it
        ``.has(name)``: see ``HiddenNames``."""
        if getattr(self._req, "whole", 0):
            return NOBODY
        cached = getattr(self._req, "hidden", None)
        if cached is not None:
            return cached
        ids = self.hidden_ids()
        out = HiddenNames.of(self.names_of(ids)) if ids else NOBODY
        self._req.hidden = out
        return out

    def out_of_reach(self, face_ids=(), batch: str | None = None) -> bool:
        """Whether these faces, or the changes of this batch, touch someone this
        login may not see. Asked before any change addressed by a number (a face
        or an Undo kept from before the person was hidden): such a change is
        answered as if the thing did not exist."""
        hidden = self.hidden_ids()
        if not hidden or self.faces is None:
            return False
        # A rename kept only here (People lists typed by hand: no row in the faces
        # database) is out of reach when either of its names is a hidden person's
        # now: taking it back would put their People entries under another name.
        renamed = self.people_undo.get(batch) if batch else None
        if renamed and (self.is_hidden(renamed["old"]) or self.is_hidden(renamed["new"])):
            return True
        touched = set()
        if face_ids:
            touched |= self.faces.people_of_faces(face_ids)
        if batch:
            touched |= self.faces.people_of_batch(batch)
        return bool(touched & hidden)

    def edits_out_of_reach(self, ids) -> set[int]:
        """The ones of these edits to a video's details (by edit id) that this
        login may neither be told of nor take back: on a video it may not see, or
        a People list that differs from the one before it in someone it may not
        see (taking it back would put that person on the video, or take them off)."""
        gone = set()
        hidden = self.hidden_people()
        for step in self.store.edit_steps(ids):
            scene = self.visible_scene(step["scene"])
            if scene is None:
                gone.add(step["id"])
            elif step["field"] == "people" and hidden:
                base = apply_edits(scene, {})["people"]
                # (Each list as it reads today: a person it names by id counts
                # under their name now, whatever the list was written with.)
                lists = [base if step[k] is None else self.named(step[k], step.get(k + "_ids"))
                         for k in ("before", "value")]
                was, now = ({name_key(p) for p in names if hidden.has(p)} for names in lists)
                if was != now:
                    gone.add(step["id"])
        return gone

    def is_hidden(self, name: str | None) -> bool:
        return self.hidden_people().has(name)

    def seen(self, names) -> list[str]:
        """These names without the people this login may not see."""
        hidden = self.hidden_people()
        return list(names) if not hidden else [n for n in names if not hidden.has(n)]

    def seen_faces(self, faces: list[dict]) -> list[dict]:
        """These faces without the ones named as someone this login may not see
        (left out altogether: shown as "Who?" they would only be named again)."""
        hidden = self.hidden_people()
        if not hidden:
            return faces
        memo: dict[str, bool] = {}
        def gone(name):
            if name not in memo:
                memo[name] = hidden.has(name)
            return memo[name]
        return [f for f in faces if not (f["name"] and gone(f["name"]))]

    def edits_out(self, edits: dict) -> dict:
        """A video's current edits (`Store.current_edits`) as this login is sent
        them: People by the names of today, without the people it may not see."""
        out = {k: v for k, v in edits.items() if k != "people_ids"}
        if out.get("people"):
            out["people"] = self.seen(self.named(out["people"], edits.get("people_ids")))
        return out

    def history_out(self, sid: str) -> list[dict]:
        """Who changed what on a video (`Store.history`), as this login is sent
        it: each People list by the names its people go by today, without the
        ones it may not see."""
        out = []
        for row in self.store.history(sid):
            ids = row.pop("people_ids", None)
            if row["field"] == "people" and isinstance(row["value"], list):
                row["value"] = self.seen(self.named(row["value"], ids))
            out.append(row)
        return out

    def shown_out(self, scene: dict, edits: dict | None = None) -> dict:
        """The scene as this login is sent it (``shown`` is the whole truth, for the
        server's own reasoning)."""
        shown = self.shown(scene, edits)
        suggested = self.suggested_title(scene, shown)
        if suggested:
            shown["title"] = suggested
            shown["title_suggested"] = True
        if self.hidden_people():
            shown["people"] = self.seen(shown["people"])
        if self.faces is not None:  # who each name is (``Names.person_ids``)
            shown["people_ids"] = self.person_ids(shown["people"])
        return shown

    # ---- suggested titles (serve --titles, homevideo.site.titles) ------------

    def suggested_title(self, scene: dict, shown: dict | None = None) -> str | None:
        """The title this login is sent for a video in place of the pipeline's,
        when the titles file has one: never over a title someone typed on the
        site, and never one that names a person this login may not see."""
        if self.titles is None:
            return None
        shown = shown if shown is not None else self.shown(scene)
        if "title" in shown["edited"] or shown.get("blank"):
            return None
        entry = self.titles.scene(scene["id"])
        if entry is None or self.title_hides(entry["people"]):
            return None
        return entry["title"]

    def scene_title(self, scene: dict) -> str:
        """A video's title as this login is sent it (``shown_out``'s, cheaply)."""
        shown = self.shown(scene)
        return self.suggested_title(scene, shown) or shown["title"]

    def photo_title(self, media_id: int) -> str | None:
        """A photo's suggested title as this login is sent it (None: none). Logins
        other than admins get its ``family_title`` when the file gives one (a
        title naming the town is for admins, like the town itself)."""
        if self.titles is None:
            return None
        entry = self.titles.photo(media_id)
        if entry is None or self.title_hides(entry["people"]):
            return None
        acc = self.access()
        if acc is not None and not acc.admin and "family_title" in entry:
            return entry["family_title"] or None
        return entry["title"]

    def title_hides(self, people: list) -> bool:
        """Whether a suggested title naming these people (faces.db ids, or names
        only typed into People lists) would name someone this login may not see."""
        hidden = self.hidden_people()
        if hidden is NOBODY:
            return False
        if any(isinstance(p, int) and p in self.hidden_with_merged() for p in people):
            return True
        return any(isinstance(p, str) and hidden.has(p) for p in people)

    def hidden_with_merged(self) -> frozenset[int]:
        """``hidden_ids`` plus everyone merged into them: any id kept from before
        a merge that is a hidden person now (once per request)."""
        ids = self.hidden_ids()
        cached = getattr(self._req, "hidden_merged", None)
        if cached is not None and cached[0] is ids:
            return cached[1]
        out = set(ids)
        if ids and self.faces is not None:
            for pid in ids:
                out |= self.faces.merged_ids(pid)
        self._req.hidden_merged = (ids, frozenset(out))
        return self._req.hidden_merged[1]

    def person_rules(self) -> dict[str, dict]:
        """For admins: {name key: {"id", "level", "logins"}} of people with a rule."""
        acc = self.access()
        if acc is None or not acc.admin or self.faces is None:
            return {}
        out = {}
        for now, owners in self.rules_in_force(acc).items():
            rule = self.rules_together([acc.rules[f"person:{o}"] for o in owners])
            for n in self.names_of({now}):
                out.setdefault(name_key(n), {"id": now, "level": rule["level"],
                                             "logins": rule["logins"]})
        return out

    def scene_visible(self, sid: str) -> bool:
        acc = self.access()
        return acc is None or acc.scene(sid)

    def visible_scene(self, sid: str) -> dict | None:
        """The scene, or None when it doesn't exist or this login may not see it."""
        scene = self.library.get(sid)
        return scene if scene is not None and self.scene_visible(sid) else None

    def visible_scenes(self):
        """(scene id, scene) for every scene this login may see."""
        acc = self.access()
        if self.movies_only():
            return []
        hidden = acc.hidden_scenes() if acc else frozenset()
        return [(sid, scene) for sid, scene in self.library.scenes.items() if sid not in hidden]
