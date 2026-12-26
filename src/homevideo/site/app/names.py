"""People's names on the videos: renaming someone everywhere, and keeping each
video's People list in step with its faces.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

from ...faces.store import name_key as face_key
from ..library import apply_edits
from ..store import name_key
from .base import whole_truth


def read_people(faces) -> dict:
    """``Names.people_index`` read from a faces database (None: nobody)."""
    if faces is None:
        return {"ids": {}, "names": {}, "into": {}, "now": {}, "shared": frozenset()}
    with faces.connect() as db:
        rows = db.execute("SELECT id, name, merged_into FROM person").fetchall()
    merged = {r["id"]: r["merged_into"] for r in rows if r["merged_into"] is not None}

    def now(pid):
        seen = set()
        while pid in merged and pid not in seen:
            seen.add(pid)
            pid = merged[pid]
        return pid
    names = {r["id"]: r["name"] for r in rows if r["name"] and r["id"] not in merged}
    into = {pid: now(pid) for pid in merged if now(pid) in names}
    # Names more than one person has: each of them goes by a label that tells
    # them apart (homevideo.faces.labels), and the bare name may mean any of them.
    shared = frozenset(face_key(plain) for pid, plain in faces.plain_names().items()
                       if pid in names)
    return {"ids": {name_key(name): pid for pid, name in sorted(names.items(), reverse=True)},
            "names": names, "into": into, "shared": shared,
            "now": {**names, **{pid: names[to] for pid, to in into.items()}}}


def names_now(names, ids, now: dict) -> list[str]:
    """A stored People list as it reads today: ``names`` as they were written,
    ``ids`` who each is where the list says (a person's id, else None), ``now``
    {person id: their name now}. A known person reads by their name of today,
    once (two people since merged are one name); a name whose person is gone,
    or that never was anyone's, reads as written."""
    out, seen = [], set()
    ids = list(ids or [])
    for i, name in enumerate(names):
        name = (now.get(ids[i]) if i < len(ids) and ids[i] is not None else None) or name
        if name_key(name) not in seen:
            seen.add(name_key(name))
            out.append(name)
    return out


def renamed(names, ids, was: dict | None, now: dict, old: str, new: str,
            was_ids: dict | None = None):
    """A stored People list (``names`` as written, ``ids`` who each is) through a
    rename of ``old`` to ``new``: (how it read before, how it reads after, the
    list to store: (names, ids)), or None when it did not hold ``old``. ``was``
    / ``now``: {person id: name} before the rename and today (``was`` None:
    nothing but this name changed). Everyone else on the list reads by their
    name of today, whatever they were called before: more than one label can
    change at once.

    ``was_ids``: {name key: person id} from before the rename: an entry kept as
    typed text meant whoever had that name then. The list to store says so (the
    entry gets that person's id), so it reads by what they are called today and
    a label one person leaves and another takes never makes two entries one;
    two people who are one since (a merge) stay two entries that read as one
    name, and are two again when that is undone."""
    ids = list(ids or [])
    old_key = name_key(old)
    before, after, rows, hit = [], [], [], False
    for i, name in enumerate(names):
        pid = ids[i] if i < len(ids) else None
        typed = pid is None
        if typed and was is not None and was_ids:
            pid = was_ids.get(name_key(name))
        then = (was.get(pid) if was is not None and pid is not None else None) or name
        today = (now.get(pid) if pid is not None else None) or name
        if typed:  # (as it was typed, where it reads the same)
            then = name
            today = name if name_key(today) == name_key(name) else today
        if was is None:
            then = today
        before.append(then)
        mine = name_key(then) == old_key
        hit = hit or mine
        after.append(new if mine else today)
        rows.append((name, pid, mine))
    if not hit:
        return None

    def once(names):
        out, seen = [], set()
        for n in names:
            if name_key(n) not in seen:
                seen.add(name_key(n))
                out.append(n)
        return out
    # To store: each person once, and each typed name once that is not what a
    # person on the list reads as. The renamed entry is written as ``new``,
    # unless another entry is written that way already (it keeps what it said:
    # who it is says what it reads as).
    others = {name_key(name) for name, _, mine in rows if not mine}
    reads = {name_key(today) for today, (_, pid, _) in zip(after, rows) if pid is not None}
    kept, seen = [], set()
    for today, (name, pid, mine) in zip(after, rows):
        key = pid if pid is not None else name_key(today)
        if key in seen or (pid is None and name_key(today) in reads):
            continue
        seen.add(key)
        if mine and (pid is None or name_key(new) not in others):
            name = new
        kept.append((name, pid))
    return once(before), once(after), ([n for n, _ in kept], [p for _, p in kept])


class Names:
    """Renames and People lists."""

    # ---- who a name means ---------------------------------------------------
    # A People list holds names, and beside each name that is a known person's
    # that person's id in the faces database (site.db ``edit_people``). What is
    # shown is the person's name as it is now, so a rename or a merge changes no
    # list that knows whose name it holds; a name without an id is typed text and
    # means whoever is called that today. What a login is sent carries the ids
    # beside the names (``people_ids``).

    def people_index(self) -> dict:
        """Who each name is, from the faces database: ``ids`` {name key: person id}
        for the name every named person has now, ``names`` {person id: that name},
        ``into`` {the id of someone merged away: who they are now}, ``now`` {any
        person id, merged away or not: the name they go by now}, ``shared`` the
        names (face store keys) that more than one person has. Kept until names
        or faces change.

        A name here is a person's label: their name, or, for one of several
        people of one name, the name with what tells them apart ("Oscar Calloway
        (b. 1920)"), so no two people have the same.

        A name is looked up the way the site compares names everywhere else
        (``name_key``), and only a person's own name now is in it, so a list
        entry has a person's id exactly when that person's page lists it: the
        page, the People list and the filters all go by the same comparison. (A
        name someone had before a merge, typed again, is a typed name like any
        other.)"""
        if self.faces is None:
            return read_people(None)
        version = self.faces_version()
        cached = self._people_index
        if cached is not None and cached[0] == version:
            return cached[1]
        index = read_people(self.faces)
        self._people_index = (version, index)
        return index

    def person_ids(self, names, index: dict | None = None) -> list[int | None]:
        """The person behind each of these names (None: a name with nobody of that
        name in the faces database, only typed). ``index``: ``people_index()``,
        for a caller with many rows."""
        ids = (index or self.people_index())["ids"]
        return [ids.get(name_key(n)) for n in names]

    def person_named(self, person_id: int) -> str | None:
        """The name, as it is now, of the person with this id (someone merged away:
        the person they became). None when there is no such named person."""
        return self.people_index()["now"].get(person_id)

    def birth_dates(self) -> dict[int, tuple[str, bool]]:
        """{person id: (birth date as far as it is known, "1967" or "1967-05-17",
        whether that is a guess)} (their own, else one from someone merged into them)."""
        if self.faces is None:
            return {}
        index = self.people_index()
        with self.faces.connect() as db:
            rows = db.execute("SELECT person_id, born, born_approx FROM person_info WHERE born <> '' "
                              "ORDER BY person_id").fetchall()
        out: dict[int, tuple[str, bool]] = {}
        for r in rows:
            pid = index["into"].get(r["person_id"], r["person_id"])
            if pid in index["names"] and (pid == r["person_id"] or pid not in out):
                out[pid] = (r["born"], bool(r["born_approx"]))
        return out

    def several(self, name) -> list[dict]:
        """Whom a bare name could mean when more than one person is called that
        and none of them goes by just the name: [{"id", "name"}], else []."""
        if self.faces is None or not name:
            return []
        if face_key(str(name)) not in self.people_index()["shared"]:
            return []
        return self.faces.several(str(name))

    def labels_moved(self, was: dict, user: str, follows: str | None = None,
                     skip=()) -> list[dict]:
        """After a change in the faces database: the people who go by another
        label than before, though nobody renamed them (a second person of their
        name came or went, a birth year now tells them apart). ``was``:
        ``people_index()`` from before the change; ``skip``: people whose own
        rename the caller sees to. Every People list that holds the old label as
        typed text reads the new one (`rename_everywhere`, `rename_on_items`;
        the lists that know whose name they hold read it by themselves). Returns
        the scenes whose People changed.

        The photo share list goes by person: a name still on it as text that
        was a person's before the change is that person's from here on."""
        return self.rename_all(None, was, user, follows, skip)[2]

    def rename_all(self, own: tuple[str, str] | None, was: dict, user: str,
                   follows: str | None = None, skip=()) -> tuple[list, list, list]:
        """A rename (``own``: (old, new), None: none) together with every label
        that moved with it (`labels_moved`), as one change: the one who leaves a
        label goes first, so no step meets, as typed text, a label that is about
        to be someone else's (renaming Buster to a name two others share makes
        him "Gilbert (1)" and the one who was that "Gilbert (2)": a list or a mark
        holding both as text keeps both). Returns what `rename_everywhere` and
        `rename_on_items` say for the rename itself, and the scenes whose
        People changed with the labels. The photos of everyone who is called
        something else now read their names again (`Photos.refresh_people`)."""
        index = self.people_index()
        self.store.share_by_person(was["ids"])
        if self.photos is not None:  # the photos read their people's names of now
            self.photos.refresh_people(pid for pid in {*was["now"], *index["now"]}
                                       if was["now"].get(pid) != index["now"].get(pid))
        moves = [(was["names"][pid], index["names"][pid]) for pid in sorted(was["names"])
                 if pid not in skip and pid in index["names"]
                 and was["names"][pid] != index["names"][pid]]
        if own is not None:
            moves.append(own)
        changed, items, scenes = [], [], {}
        while moves:
            taken = {name_key(old) for old, _ in moves}
            pick = next((m for m in moves if name_key(m[1]) not in taken), moves[0])
            moves.remove(pick)
            if pick is own:
                changed = self.rename_everywhere(*own, user, follows, was["now"], was["ids"])
                items = self.rename_on_items(*own, was["now"], was["ids"])
            else:
                for scene in self._label_moved(pick, was, user, follows):
                    scenes[scene["id"]] = scene
        return changed, items, list(scenes.values())

    @whole_truth
    def _label_moved(self, move: tuple[str, str], was: dict, user: str,
                     follows: str | None) -> list[dict]:
        scenes = []
        for c in self.rename_everywhere(*move, user, follows, was["now"], was["ids"]):
            scene = self.library.get(c["scene"])
            if scene is not None and c["before"] != c["after"]:
                scenes.append(scene)
        self.rename_on_items(*move, was["now"], was["ids"])
        return scenes

    def named(self, names, ids, now: dict | None = None) -> list[str]:
        """A stored People list as it reads today (see ``names_now``)."""
        return names_now(names, ids, self.people_index()["now"] if now is None else now)

    def add_edits(self, scene: dict, changes: dict, user: str, follows: str | None = None,
                  unmarked=(), ids=None) -> int:
        """Record a video's changed fields (`Store.add_edits`): every edit to a
        video is written here, so a People list is kept with who its names are.
        A list that reads as the video's People do now is no change. ``ids``:
        who the names of ``people`` are where the caller knows better than the
        names say (a person's id or None per name: `renamed`); never a login's."""
        changes = dict(changes)
        changes.pop("people_ids", None)
        index = self.people_index()
        people = changes.get("people")
        if people is not None:
            known = list(ids or [])
            ids = [known[i] if i < len(known) and known[i] is not None else pid
                   for i, pid in enumerate(self.person_ids(people, index))]
            # (As it would read once written: a known person typed in another
            # case is the same entry.)
            if self.named(people, ids, index["now"]) == self.shown(scene)["people"]:
                del changes["people"]
            else:
                changes["people_ids"] = ids
        whose = {name: index["ids"].get(name_key(name)) for name in unmarked}
        return self.store.add_edits(scene["id"], changes, user, follows=follows, unmarked=whose)

    # Names a face put on People (site.db ``face_names``), each with whose it is,
    # so a mark stays with the person through a rename.

    def given(self, sid: str) -> set[str]:
        """The face-given names on a video's People, as name keys of today."""
        return self.store.face_names(sid, self.people_index()["now"])

    def mark(self, sid: str, name: str, on: bool) -> None:
        """Mark ``name`` as face-given on a video, or no longer."""
        index = self.people_index()
        self.store.set_face_name(sid, name, on, index["ids"].get(name_key(name)), index["now"])

    def rename_everywhere(self, old: str, new: str, user: str,
                          follows: str | None = None, was: dict | None = None,
                          was_ids: dict | None = None) -> list[tuple]:
        """A person was renamed ``old`` to ``new`` (or merged into ``new``): every
        video's People list reads so. A list that knows whose name it holds
        already does, by itself; one that holds ``old`` as typed text (hand-typed
        names, the tape's own list) is written again with ``new``. Returns, per
        video whose People changed, its scene id, People before and after, and
        how the face-given marks changed (for Undo). ``follows``: the rename in
        the faces database this goes with, when there was one. ``was``:
        ``people_index()["now"]`` from just before that rename, to tell what
        each list read then, and ``was_ids`` its ``["ids"]``, to tell whom a
        name kept as typed text meant then (`renamed`)."""
        old_key, new_key = name_key(old), name_key(new)
        edits = self.store.current_edits()
        now = self.people_index()["now"]
        changed = []
        for sid, scene in self.library.scenes.items():
            mine = edits.get(sid, {})
            people = self.shown(scene, mine)["people"]  # as it reads now
            if mine.get("people_ids") and mine.get("people") is not None:
                moved = renamed(mine["people"], mine["people_ids"], was, now, old, new, was_ids)
            else:
                moved = renamed(people, None, was if was_ids else None, now, old, new, was_ids)
            if moved is None:
                continue
            before, after, (names, who) = moved
            if after != people:
                self.set_people(sid, scene, names, user, follows, who)
            # (The marks as they counted before the rename: one that says whose
            # it is reads under the new name by now.)
            given = self.store.face_names(sid, was)
            was_given = old_key in given and old_key != new_key
            # A target name typed by hand stays hand-typed: a face-given name merged
            # into it must not make it removable when that face goes.
            target_typed = (any(name_key(p) == new_key for p in before)
                            and new_key not in given)
            marked_new = False
            if was_given:
                self.store.set_face_name(sid, old, False, names=was)
                if not target_typed and new_key not in given:
                    self.mark(sid, new, True)
                    marked_new = True
            changed.append({"scene": sid, "before": list(before), "after": after,
                            "old_given": was_given, "marked_new": marked_new})
        return changed

    def shown_many(self, scenes: list[dict]) -> list[dict]:
        """These scenes as shown (the ones this login may see)."""
        comments = self.store.comments()
        out = []
        for scene in scenes:
            if not self.scene_visible(scene["id"]):
                continue
            shown = self.shown_out(scene)
            shown["comments"] = comments.get(scene["id"], [])
            shown["on_faces"] = self.scene_names(scene)
            out.append(shown)
        return out

    def undo_rename(self, record: dict, user: str, follows: str | None = None) -> list[dict]:
        """Put back the People lists a rename changed, where nobody changed them since."""
        back = []
        for c in record["changed"]:
            scene = self.library.get(c["scene"])
            if scene is None:
                continue
            restored = self.shown(scene)["people"] == c["after"]
            if restored:
                self.set_people(c["scene"], scene, c["before"], user, follows)
            if c["marked_new"] and restored:
                self.mark(c["scene"], record["new"], False)
            # (Edited since: the new name stays marked face-given, so the face sync
            # that follows takes it out once no face carries it, keeping other edits.)
            if c["old_given"]:
                self.mark(c["scene"], record["old"], True)
            back.append(scene)
        for c in record.get("items", []):  # documents, where nobody changed them since
            item = self.store.item(c["item"])
            if item is not None and self.item_named(item)["people"] == c["after"]:
                self.store.set_item_people(c["item"], c["before"], self.person_ids(c["before"]))
        return self.shown_many(back)

    def rename_on_items(self, old: str, new: str, was: dict | None = None,
                        was_ids: dict | None = None) -> list[dict]:
        """`rename_everywhere` for the documents: every item's People reads ``new``
        where it read ``old``. An entry that knows whose name it holds already
        does; one that holds ``old`` as typed text is written again. Returns
        [{"item", "before", "after"}] for every item whose People changed."""
        now = self.people_index()["now"]
        changed = []
        for item in self.store.items():
            people = self.item_named(item)["people"]  # as it reads now
            if item.get("people_ids"):
                moved = renamed(item["people"], item["people_ids"], was, now, old, new, was_ids)
            else:
                moved = renamed(people, None, was if was_ids else None, now, old, new, was_ids)
            if moved is None:
                continue
            before, after, (names, who) = moved
            if after != people:
                who = [pid if pid is not None else by_name
                       for pid, by_name in zip(who, self.person_ids(names))]
                self.store.set_item_people(item["id"], names, who)
            changed.append({"item": item["id"], "before": list(before), "after": after})
        return changed

    def face_scene(self, scene: dict, face_id: int) -> dict | None:
        """The face if it sits on this scene's stills or video, else None."""
        face = self.faces.face(face_id)
        if face is None or self.out_of_reach([face_id]):
            return None  # (someone this login may not see: no such face)
        allowed = set(self.still_paths(scene))
        if scene.get("_video"):
            allowed.add(str(scene["_video"]))
        return face if face["path"] in allowed else None

    def keep_hidden(self, current: list[str], people: list[str], *, last: bool = False) -> list[str]:
        """``people`` (a People list this login sends) with the names on ``current``
        that this login may not see: it was sent the list without them, so they stay,
        where they were (``last``: after the others). Every People list a login
        saves goes through here."""
        out = list(people)
        have = {name_key(p) for p in out}
        for i, p in enumerate(current):
            if self.is_hidden(p) and name_key(p) not in have:
                out.insert(len(out) if last else min(i, len(out)), p)
        return out

    def people_to_store(self, scene: dict, people: list[str] | None) -> list[str] | None:
        """A video's People list as this login saves it (None: back to what the tape
        says): see ``keep_hidden``; on a reset the kept names follow the tape's own."""
        current = self.shown(scene)["people"]
        if not any(self.is_hidden(p) for p in current):
            return people
        if people is None:
            return self.keep_hidden(current, apply_edits(scene, {})["people"], last=True)
        return self.keep_hidden(current, people)

    def set_people(self, sid: str, scene: dict, people: list[str], user: str,
                   follows: str | None = None, ids=None) -> None:
        """Write a video's People for the site itself. ``follows``: the change to
        faces or people (its faces.db batch) this keeps the video in step with;
        Recent changes then lists that change and not this edit. ``ids``: as
        `add_edits` takes them."""
        base = apply_edits(scene, {})["people"]
        # (The tape's own list again, unless the list says more than its names
        # do about who they are.)
        plain = self.person_ids(people)
        same = people == base and all(i is None or i == p for i, p in zip(ids or [], plain))
        self.add_edits(scene, {"people": None if same else people}, user,
                       follows=follows, ids=ids)

    @whole_truth
    def sync_people(self, sid: str, scene: dict, user: str, named: list[str],
                    follows: str | None = None) -> None:
        """Keep the video's People in step with its faces (``follows``: after which
        change to them, as `set_people` takes it).

        ``named``: names faces were just given (as the faces database spells
        them, after merges): each joins People if it isn't there, and is
        remembered as face-given. A face-given name whose last face on this
        video was corrected, rejected or undone leaves People again. Names
        typed into People by hand are never removed here.
        """
        faces = self.scene_faces(scene)
        on_faces = {name_key(f["name"]) for group in [*faces["stills"], faces["video"]]
                    for f in group if f["name"]}
        given = self.given(sid)
        people = list(self.shown(scene)["people"])
        changed = False
        for name in named:
            if name_key(name) in on_faces and all(name_key(p) != name_key(name) for p in people):
                people.append(name)
                self.mark(sid, name, True)
                changed = True
        for key in given - on_faces:
            self.mark(sid, key, False)
            if any(name_key(p) == key for p in people):
                people = [p for p in people if name_key(p) != key]
                changed = True
        if changed:
            self.set_people(sid, scene, people, user, follows)

    @whole_truth
    def mark_again(self, sid: str, names: set[str]) -> None:
        """An Undo put a video's People back to what they were before someone took
        names off by hand. ``names`` were face-given until then (`Store.taken_marks`):
        the ones back on People that a face on the video still carries are
        face-given again, so they leave with that face as they would have. (One no
        face carries any more stays as typed: there is nothing left to follow.)"""
        scene = self.library.get(sid)
        if scene is None or self.faces is None or not names:
            return
        faces = self.scene_faces(scene)
        on_faces = {name_key(f["name"]) for group in [*faces["stills"], faces["video"]]
                    for f in group if f["name"]}
        people = {name_key(p) for p in self.shown(scene)["people"]}
        for name in names & on_faces & people:
            self.mark(sid, name, True)
