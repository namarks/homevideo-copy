"""Changes from the People page and the family tree.

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations

import uuid

from ...faces.family import INFO_FIELDS
from ...faces.labels import AmbiguousName
from ..store import name_key
from .common import NAME_REFUSED


class PeopleEdits:
    """Changes to people and the tree."""

    def people_edit(self, action: str, user: dict):
        """The People page: name or move faces (``assign``), say they are not
        that person (``reject``), rename / merge a person (``rename``, admins), or
        add someone else of a name a person already has (``new``)."""
        if not user["can_edit"]:
            return self.error(403, "this login cannot edit")
        # (A rename and a new person ask themselves whom a shared name means.)
        data = self.read_json(one=action not in ("rename", "new"))
        if data is None:
            return
        who = user["username"]
        if action == "rename":
            if not user["is_admin"]:
                return self.error(403, "only an admin can rename or merge people")
            old = " ".join(str(data.get("name") or "").split())
            new = " ".join(str(data.get("new") or "").split())[:80]
            if not old or not new:
                return self.error(400, "a name and a new name are needed")
            if old == new:
                return self.error(409, "that is already their name")
            # ``apart``: the name is someone else's too and they are not the same
            # person: nobody is merged, there is one more person of that name.
            apart = data.get("apart") is True
            if self.several(old) or (not apart and self.several(new)):
                return
            batch = renamed = None
            before = self.app.people_index()  # who was called what, before this
            if self.app.faces is not None:
                with self.app.faces.connect() as db:
                    pid = self.app.faces.person_id(db, old, who, create=False)
                    target = self.app.faces.person_id(db, new, who, create=False)
                    current = pid and db.execute("SELECT name_key FROM person WHERE id = ?",
                                                 (pid,)).fetchone()
                # A name merged into someone else is only typed text now: renaming it
                # must not rename the person it was merged into.
                if pid is not None and current and current[0] != name_key(old):
                    pid = None
                if pid is not None:
                    try:
                        batch = self.app.faces.rename_person(pid, new, who, apart=apart)
                    except AmbiguousName as exc:
                        return self.send_json({
                            "error": f"More than one person is called {new}. Pick one of them.",
                            "choices": self.app.seen([p["name"] for p in exc.people])}, 409)
                    except (KeyError, ValueError) as exc:
                        return self.error(400, str(exc))
                    # Merged: the name they already go by wins. One more person of
                    # the name: what they are told apart by is part of it.
                    renamed = pid
                    new = (self.app.faces.named_person(pid) or {"name": new})["name"]
                elif apart and target is not None:
                    return self.error(400, "only a person the site knows can be told apart "
                                           "from someone else of the name")
            if self.app.faces is not None and batch is None:
                known = {name_key(p["name"]): p["name"] for p in self.app.faces.people()}
                new = known.get(name_key(new), new)
            # The videos and the documents, and with them whoever shares the name,
            # old or new, and goes by another label now: one change, in an order
            # that keeps everyone apart.
            changed, items, moved = self.app.rename_all(
                (old, new), before, who, batch, skip=() if renamed is None else (renamed,))
            if batch is None and not changed and not items:
                return self.error(404, "no such person")
            if batch is None:
                # No person row was renamed, so nothing in the faces database
                # says these two names are one person's: the site keeps it.
                self.app.store.add_name_change(old, new, who)
            batch = batch or uuid.uuid4().hex
            self.app.people_undo[batch] = {"user": who, "old": old, "new": new,
                                           "changed": changed, "items": items}
            while len(self.app.people_undo) > 200:
                self.app.people_undo.pop(next(iter(self.app.people_undo)))
            others = [self.app.visible_scene(c["scene"]) for c in changed]
            others += [self.app.visible_scene(s["id"]) for s in moved
                       if all(s["id"] != c["scene"] for c in changed)]
            return self.send_json({"batch": batch, "name": new, "videos": len(changed),
                                   "items_changed": len(items),
                                   "others": self.app.shown_many([s for s in others if s])})
        if self.app.faces is None:
            return self.error(404, "faces are not set up on this site")
        if action in ("info", "family"):
            return self.person_tree_edit(action, data, user)
        if action == "new":
            # Someone else called what a person is called already (or simply a
            # new person): never the same person as anyone there is.
            name = " ".join(str(data.get("name") or "").split())[:80]
            if not name:
                return self.error(400, "a name is needed")
            before = self.app.people_index()
            try:
                pid, batch = self.app.faces.new_person(name, who, str(data.get("born") or ""),
                                                       bool(data.get("born_approx")))
            except ValueError as exc:
                return self.error(400, str(exc))
            moved = self.app.labels_moved(before, who, batch)
            return self.send_json({"batch": batch, "id": pid,
                                   "name": self.app.faces.named_person(pid)["name"],
                                   "others": self.app.shown_many(moved)})
        if action == "picture":
            return self.person_picture(data, user)
        if action == "not-family":
            groups = data.get("groups")
            if not (isinstance(groups, list) and groups and len(groups) <= 500
                    and all(isinstance(g, int) and not isinstance(g, bool) for g in groups)):
                return self.error(400, "groups must be a list of group numbers")
            on = bool(data.get("on", True))
            # Only groups with a face on a video this login may see, or (admins,
            # who are sent every face on the photos) on a photo: nobody else can
            # hide (or learn about) a group known only from someone's photos.
            seen = ({f["person_id"] for f in self.app.family_view()["faces"]}
                    | self.app.photo_groups_seen())
            if any(g not in seen for g in groups):
                return self.error(404, "no such group on the family videos")
            try:
                batch = self.app.faces.set_hidden(groups, on, who)
            except (KeyError, ValueError) as exc:
                return self.error(400, str(exc))
            return self.send_json({"batch": batch, "groups": len(groups), "on": on})
        ids = data.get("ids")
        if not (isinstance(ids, list) and ids and len(ids) <= 2000
                and all(isinstance(i, int) for i in ids)):
            return self.error(400, "ids must be a list of face numbers")
        paths = self.app.family_face_paths(ids)
        if paths is None:
            return self.error(404, "some of those faces are not on the family videos")
        if action == "assign":
            name = " ".join(str(data.get("name") or "").split())[:80]
            if not name:
                return self.error(400, "a name is needed")
            name = self.app.spelling(name)
            batch = self.app.faces.assign(ids, name, who, reason="people page")
            stored = self.app.faces.face(ids[0])["name"]
            others = self.app.sync_paths(set(paths.values()), who, [stored], follows=batch)
            if self.app.photos is not None:  # faces on photos show the name at once
                self.app.photos.refresh_paths(set(paths.values()))
            return self.send_json({"batch": batch, "named": len(ids), "name": stored,
                                   "others": others})
        if action == "reject":
            batch = self.app.faces.reject(ids, who)
            others = self.app.sync_paths(set(paths.values()), who, [], follows=batch)
            if self.app.photos is not None:
                self.app.photos.refresh_paths(set(paths.values()))
            return self.send_json({"batch": batch, "rejected": len(ids), "others": others})
        return self.error(404, "not found")

    def person_tree_edit(self, action: str, data: dict, user: dict):
        """Details on a person (any editor) or a family link (admins)."""
        who = user["username"]
        name = " ".join(str(data.get("name") or "").split())[:80]
        detail = self.app.person_detail(name=name, limit=1) if name else None
        if detail is None:
            return self.error(404, "no such person")
        name = detail["name"]  # as the site spells them
        # A relative's name already on the site keeps its spelling.
        known = {name_key(p["name"]): p["name"] for p in self.app.people_payload()["named"]}

        def pid_of(text, create=True):
            text = " ".join(str(text or "").split())[:80]
            if not text:
                raise ValueError("a name is needed")
            text = known.get(name_key(text)) or self.app.spelling(text)
            with self.app.faces.connect(write=create) as db:
                return self.app.faces.person_id(db, text, who, create=create)
        before = self.app.people_index()
        try:
            me = pid_of(name)
            if action == "info":
                fields = {k: data[k] for k in INFO_FIELDS if k in data}
                # The names among a person's details are names typed in like
                # any other: none may be someone this login may not see.
                hidden = self.app.hidden_people()

                def none_hidden(names):
                    if any(hidden.has(n) for n in names):
                        raise ValueError(NAME_REFUSED)
                batch = self.app.faces.set_person_info(me, fields, who, check=none_hidden)
            else:
                # Any login that can edit builds the tree; every change is in
                # edit_history with its batch, so it can be undone.
                if not user["can_edit"]:
                    return self.error(403, "this login cannot edit")
                kind = str(data.get("action") or "")
                if kind in ("parent", "child", "sibling", "partner"):
                    with_id = pid_of(data["with"]) if data.get("with") else None
                    batch = self.app.faces.link(kind, me, pid_of(data.get("other")), who,
                                                child_kind=str(data.get("child_kind") or ""),
                                                with_id=with_id, about=data.get("about")
                                                if isinstance(data.get("about"), dict) else None)
                elif kind == "change":
                    # Two people who are linked already, but not like that.
                    other = pid_of(data.get("other"), create=False)
                    with_id = pid_of(data["with"], create=False) if data.get("with") else None
                    if other is None or (data.get("with") and with_id is None):
                        return self.error(404, "no such person")
                    batch = self.app.faces.change_link(
                        str(data.get("to") or ""), me, other, who,
                        child_kind=str(data.get("child_kind") or ""), with_id=with_id)
                elif kind == "remove":
                    other = pid_of(data.get("other"), create=False)
                    if other is None:
                        return self.error(404, "no such person")
                    batch = self.app.faces.unlink(me, other, who)
                elif kind == "detach":
                    # Someone who was only ever in the tree (a name typed by
                    # mistake) goes from the site with their links.
                    batch = self.app.faces.detach(me, who, forget=not self.app.named_elsewhere(me))
                elif kind == "couple":
                    fid = data.get("family")
                    if not isinstance(fid, int):
                        return self.error(400, "which couple (family number)")
                    fields = {k: str(data[k] or "") for k in ("kind", "since", "until")
                              if k in data}
                    mine = {e["family"] for e in self.app.faces.family_of(me)["partners"]
                            if not self.app.is_hidden(e.get("name"))}
                    if fid not in mine:
                        return self.error(404, "no such couple for this person")
                    batch = self.app.faces.set_family(fid, who, **fields)
                else:
                    return self.error(400, "unknown family change")
        except (KeyError, ValueError) as exc:
            return self.error(400, str(exc).strip("'\""))
        # A birth year can change what two people of one name are told apart by:
        # their faces go by another name then, like after a rename (a details
        # edit otherwise leaves the faces as they were last worked out).
        if self.app.people_index()["names"] != before["names"]:
            self.app.names_changed()
        moved = self.app.labels_moved(before, who, batch)
        name = self.app.person_named(me) or name
        out = {"batch": batch, "name": name, **self.app.person_tree(name)}
        if action == "family" and kind == "detach":
            # Whether this login still finds them here: on something it saw them on
            # before (asking afresh would work every face out again), or by details.
            out["gone"] = (not any(detail.get(k) for k in ("total", "videos", "photos", "items",
                                                           "recipes"))
                           and self.app.tree_name(name) is None)
        if moved:
            out["others"] = self.app.shown_many(moved)
        return self.send_json(out)

    def person_picture(self, data: dict, user: dict):
        """Choose the face shown as someone's picture (``face``: a face of theirs
        this login may see), or ``face`` null to let the site pick again. Any editor."""
        name = " ".join(str(data.get("name") or "").split())[:80]
        face = data.get("face")
        if face is not None and (not isinstance(face, int) or isinstance(face, bool)):
            return self.error(400, "face must be a face number or null")
        pics = self.app.person_pictures(name, None) if name else None
        if pics is None or "id" not in (detail := self.app.person_detail(name=name, limit=1)):
            return self.error(404, "no such person")
        if face is not None and not any(p["face"] == face for p in pics["pictures"]):
            return self.error(404, "that is not a face of theirs you can see")
        try:
            batch = self.app.faces.set_portrait(detail["id"], face, user["username"])
        except (KeyError, ValueError) as exc:
            return self.error(400, str(exc).strip("'\""))
        cover = self.app.person_detail(name=name, limit=1).get("cover")
        return self.send_json({"batch": batch, "name": pics["name"], "cover": cover,
                               "chosen": face})
