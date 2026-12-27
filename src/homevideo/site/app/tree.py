"""The family tree for drawing, and one person's place in it.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

import time

from ..store import name_key
from .base import whole_truth


class Tree:
    """The family tree."""

    TREE_WAIT = 2.0

    def family_tree(self) -> dict:
        """The family tree for drawing (FaceStore.tree), each person with their
        clearest face and how many videos they're in, and which of them the login
        asking is (``me``, or None), whose family "My family" is."""
        if self.faces is None:
            return {"people": [], "families": [], "off": True}
        tree = self.faces.tree()
        if self.hidden_people():
            # People this login may not see are not in its tree: their cards go, and
            # so do the lines through them (a family left with one person links nobody).
            gone = {p["id"] for p in tree["people"] if self.is_hidden(p["name"])}
            families = []
            for fam in tree["families"]:
                parents = [i for i in fam["parents"] if i not in gone]
                children = [c for c in fam["children"] if c[0] not in gone]
                if len(parents) + len(children) >= 2:
                    families.append({**fam, "parents": parents, "children": children})
            kept = {i for fam in families for i in fam["parents"]}
            kept |= {c[0] for fam in families for c in fam["children"]}
            tree = {"people": [p for p in tree["people"] if p["id"] in kept],
                    "families": families}
        access = self.access()
        user = access.user if access else {}
        # Who they said they are, else whoever goes by the login's name.
        said = user.get("person_id")
        said = self.faces.survivors([said])[said] if said else None
        tree["me"] = said if said in {p["id"] for p in tree["people"]} else self.faces.own_person(
            [user.get("display_name") or "", user.get("username") or ""], tree)
        if not self.family_ready():
            self.warm_soon()  # it may well be done within a couple of seconds
            deadline = time.monotonic() + self.TREE_WAIT
            while not self.family_ready() and time.monotonic() < deadline:
                time.sleep(0.1)
        if not self.family_ready():
            # Never work faces out inside this request (on a busy Mac that can take
            # many seconds): draw the tree now, with faces and counts a moment later.
            self.warm_soon()
            for person in tree["people"]:
                person["cover"], person["videos"] = None, 0
            tree["others"] = []
            tree["aside"] = []
            tree["warming"] = True
            return tree
        named = {name_key(p["name"]): p for p in self.people_payload()["named"]}
        for person in tree["people"]:
            entry = named.get(name_key(person["name"])) if person["name"] else None
            person["cover"] = entry and entry["cover"]
            person["videos"] = entry["videos"] if entry else 0
        # Everyone the site knows by name who isn't in the tree yet, to place.
        placed = {name_key(p["name"]) for p in tree["people"] if p["name"]}
        # Pets (set on their page) and people someone said are not family (a
        # friend, a neighbour: "Not family" in the list) aren't offered.
        with self.faces.connect() as db:
            # A pet merged into another name makes that one a pet too (person_info).
            maybe = {self.faces._survivor(db, r[0]) for r in db.execute(
                "SELECT person_id FROM person_info WHERE kind IN ('pet', 'friend')")}
        # What person_info says now counts (a survivor set back to "person" isn't a pet).
        kinds = {pid: self.faces.person_info(pid)["kind"] for pid in maybe}
        apart: dict[str, str] = {}
        with self.faces.connect() as db:
            for pid, kind in kinds.items():
                if kind in ("pet", "friend"):
                    for r in db.execute(
                            "SELECT name FROM person WHERE id = ? AND name IS NOT NULL", (pid,)):
                        apart[name_key(r[0])] = kind
        row = lambda e: {"name": e["name"], "cover": e["cover"], "videos": e["videos"],
                         **({"id": e["id"]} if e.get("id") is not None else {})}
        tree["others"] = [row(e) for key, e in named.items()
                          if key not in placed and key not in apart]
        # Said to be not family: listed apart, so the answer can be taken back.
        tree["aside"] = [row(e) for key, e in named.items()
                         if key not in placed and apart.get(key) == "friend"]
        return tree

    def tree_name(self, name: str) -> str | None:
        """The name of a person known only to the family tree (details or a family
        link, no face and no video), else None."""
        if self.faces is None:
            return None
        with self.faces.connect() as db:
            pid = self.faces.person_id(db, name, "", create=False)
            row = pid and db.execute("SELECT name FROM person WHERE id = ?", (pid,)).fetchone()
        if pid is None or not row or not row[0] or pid not in self.faces.related_ids():
            return None
        return row[0]

    @whole_truth
    def named_elsewhere(self, person_id: int) -> bool:
        """Whether the site itself says anything about this person beside what the
        faces database holds: on a video's People list, a document or a recipe
        (whoever may see it), in a rule on who may see them, or on the list of
        people whose photos are shared. Asked before their name goes with their
        place in the tree (`FaceStore.detach`)."""
        name = self.person_named(person_id)
        if name is None:
            return True
        key = name_key(name)
        if (f"person:{person_id}" in self.store.visibility()
            or key in self.store.photo_people(self.people_index()["now"])
            or any(f["person_id"] == person_id for f in self.store.photo_follows().values())):
            return True
        edits = self.store.current_edits()
        if any(name_key(p) == key for sid, scene in self.library.scenes.items()
               for p in self.shown(scene, edits.get(sid, {}))["people"]):
            return True
        if self.items is not None and any(
                name_key(p) == key for i in self.listed_items() for p in i["people"]):
            return True
        return self.recipes is not None and any(
            name_key(p) == key for slug, (folder, recipe) in self.recipes.catalog().items()
            for p in self.recipes.row(slug, folder, recipe)["people"])

    def person_tree(self, name: str) -> dict:
        """{"info", "family"} for a named person (defaults when the faces database
        has no such person yet)."""
        with self.faces.connect() as db:
            pid = self.faces.person_id(db, name, "", create=False)
        if pid is None:
            empty = {k: [] for k in ("parents", "partners", "children", "siblings",
                                     "grandparents", "grandchildren", "aunts_uncles",
                                     "nieces_nephews", "cousins")}
            return {"info": self.faces._info_defaults(), "family": empty}
        family = self.faces.family_of(pid)
        if self.hidden_people():
            family = {k: [e for e in v if not self.is_hidden(e.get("name"))]
                      for k, v in family.items()}
        return {"info": self.faces.person_info(pid), "family": family}
