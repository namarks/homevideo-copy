"""Who people are and how they are related: details on a person and a family tree.

Kept in ``faces.db`` next to the people, keyed by ``person.id``, the way
genealogy software (GEDCOM) keeps them:

- ``person_info``: details on one person (or pet): first, middle and last
  name (which make the full name), birth name
  (maiden name), other names (married names, "also known as"), nickname,
  birth and death dates (partial ISO: "1967", "1967-05" or "1967-05-17",
  each with an "about" flag), sex (only ever typed by a person, never
  guessed; it picks words like "son" or "sister"), notes.
- ``family``: one union (a GEDCOM FAM): up to two parents and their
  children. A family may have no parents at all: "Phoebe is Josephine's sister"
  with neither parent known is a family holding just the two of them.
- ``family_member``: a person in a family, as a ``parent`` or a ``child``
  (``child_kind``: birth, adopted, step, foster or unknown).
- ``person_portrait``: the face a person chose to show as someone's picture
  (their main photo on the People list, the tree and their page). Without one
  the site picks a face itself.

Only these primary links are stored. Brothers, grandparents, aunts and
cousins are worked out from them (``family_of``).

A person merged into another still holds its rows: readers resolve every
person id to the person it was merged into, and details of the merged-away
person fill in what the survivor lacks.

Every change is one ``edit_history`` row per table row (the row before and
after, as JSON) in a batch, so ``FaceStore.undo(batch)`` puts it back.
"""

from __future__ import annotations

import json
import re
import sqlite3
import time
import uuid

FAMILY_SCHEMA = """
CREATE TABLE IF NOT EXISTS person_info (
    person_id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT 'person',     -- person | pet
    sex TEXT NOT NULL DEFAULT '',            -- '' | F | M (typed by a person, never guessed)
    full_name TEXT NOT NULL DEFAULT '',
    given_name TEXT NOT NULL DEFAULT '',     -- first name
    middle_name TEXT NOT NULL DEFAULT '',
    surname TEXT NOT NULL DEFAULT '',        -- last name now (birth_name holds the maiden one)
    nickname TEXT NOT NULL DEFAULT '',
    birth_name TEXT NOT NULL DEFAULT '',     -- maiden name: full name at birth
    other_names TEXT NOT NULL DEFAULT '',    -- married names, also known as; "; " between
    born TEXT NOT NULL DEFAULT '',           -- partial ISO date: 1967, 1967-05, 1967-05-17
    born_approx INTEGER NOT NULL DEFAULT 0,
    died TEXT NOT NULL DEFAULT '',
    died_approx INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT '',
    updated_by TEXT,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS family (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL DEFAULT '',           -- married | partners | divorced | separated | ''
    since TEXT NOT NULL DEFAULT '',          -- partial ISO date
    until TEXT NOT NULL DEFAULT '',
    created_by TEXT,
    created_at REAL,
    removed_at REAL
);
CREATE TABLE IF NOT EXISTS family_member (
    id INTEGER PRIMARY KEY,
    family_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    role TEXT NOT NULL,                      -- parent | child
    child_kind TEXT NOT NULL DEFAULT '',     -- birth | adopted | step | foster | ''
    created_by TEXT,
    created_at REAL,
    removed_at REAL
);
CREATE INDEX IF NOT EXISTS family_member_family ON family_member(family_id);
CREATE INDEX IF NOT EXISTS family_member_person ON family_member(person_id);
CREATE TABLE IF NOT EXISTS person_portrait (
    person_id INTEGER PRIMARY KEY,
    face_id INTEGER NOT NULL,                -- a face of theirs (checked when read: faces move)
    set_by TEXT,
    set_at REAL
);
CREATE TABLE IF NOT EXISTS edit_history (
    id INTEGER PRIMARY KEY,
    batch TEXT NOT NULL,
    tbl TEXT NOT NULL,                       -- person_info | family | family_member | person_portrait
    row_id INTEGER NOT NULL,
    before TEXT,                             -- the row as JSON; NULL = it did not exist
    after TEXT,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    undone_at REAL
);
CREATE INDEX IF NOT EXISTS edit_history_batch ON edit_history(batch);
CREATE INDEX IF NOT EXISTS edit_history_row ON edit_history(tbl, row_id);
"""

NAME_PARTS = ("given_name", "middle_name", "surname")
INFO_TEXT = ("full_name", *NAME_PARTS, "birth_name", "other_names", "nickname", "notes")
INFO_FIELDS = ("kind", "sex", "full_name", *NAME_PARTS, "birth_name", "other_names",
               "nickname", "born", "born_approx", "died", "died_approx", "notes")
INFO_COLUMNS = tuple((c, "TEXT NOT NULL DEFAULT ''")  # added after the table
                     for c in (*NAME_PARTS, "birth_name", "other_names"))
KINDS = ("person", "pet", "friend")  # friend: someone on the videos who is not family
SEXES = ("", "F", "M")
CHILD_KINDS = ("", "birth", "adopted", "step", "foster")
UNION_KINDS = ("", "married", "partners", "divorced", "separated")
ENDED_KINDS = ("divorced", "separated")  # a couple that ended, year known or not
KEYS = {"person_info": "person_id", "family": "id", "family_member": "id",
        "person_portrait": "person_id"}
TREE_TABLES = ("family", "family_member")
DATE = re.compile(r"(\d{4})(?:-(0[1-9]|1[0-2])(?:-(0[1-9]|[12]\d|3[01]))?)?")


def clean_date(value) -> str:
    """'1967', '1967-05' or '1967-05-17' (or '' for none); anything else is an error."""
    text = str(value or "").strip()
    if text and not DATE.fullmatch(text):
        raise ValueError("a date is a year (1967), a month (1967-05) or a day (1967-05-17)")
    return text


def split_names(value) -> list[str]:
    """Other names as typed ("Josephine Smith; Dot Calloway", or a list), tidied, no repeats."""
    parts = value if isinstance(value, (list, tuple)) else re.split(r"[;\n]", str(value or ""))
    out = []
    for part in parts:
        text = " ".join(str(part or "").split())
        if text and text.casefold() not in {o.casefold() for o in out}:
            out.append(text)
    return out


def full_name_of(parts: dict) -> str:
    """First, middle and last name as one full name ("Walter Lewis Calloway"); ''
    when none is given (then a full name typed on its own stands)."""
    return " ".join(" ".join(str(parts.get(k) or "").split()) for k in NAME_PARTS
                    if str(parts.get(k) or "").strip())


def _row(db, tbl: str, row_id: int) -> dict | None:
    row = db.execute(f"SELECT * FROM {tbl} WHERE {KEYS[tbl]} = ?", (row_id,)).fetchone()
    return dict(row) if row else None


class FamilyMixin:
    """The details and family-tree half of FaceStore (see the module docstring)."""

    # ------------------------------------------------------------ writes

    def _log(self, db, batch: str, tbl: str, row_id: int, before: dict | None,
             user: str) -> None:
        after = _row(db, tbl, row_id)
        if before == after:
            return
        db.execute("""INSERT INTO edit_history (batch, tbl, row_id, before, after, username,
                      created_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                   (batch, tbl, row_id, json.dumps(before) if before else None,
                    json.dumps(after) if after else None, user, time.time()))

    def set_person_info(self, person_id: int, fields: dict, user: str,
                        check=None) -> str | None:
        """Change some details of a person. Returns the batch (None if nothing changed).

        ``check``: called, before anything is written, with the names this change
        would newly put on the person, exactly as they would be stored: a full
        name (typed, or put together from the name parts), birth name or nickname
        that differs from the one they have, and each other name they do not have
        yet. What it raises stops the change."""
        clean = {}
        for key, value in fields.items():
            if key not in INFO_FIELDS:
                raise ValueError(f"unknown detail {key!r}")
            if key == "kind":
                value = str(value or "person")
                if value not in KINDS:
                    raise ValueError("kind is person, pet or friend")
            elif key == "sex":
                value = str(value or "").upper()[:1]
                if value not in SEXES:
                    raise ValueError("sex is F, M or blank")
            elif key in ("born", "died"):
                value = clean_date(value)
            elif key.endswith("_approx"):
                value = int(bool(value))
            elif key == "other_names":
                value = "; ".join(split_names(value))[:300]
            else:
                value = " ".join(str(value or "").split())[:120] if key != "notes" \
                    else str(value or "").strip()[:2000]
            clean[key] = value
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            person_id = self._survivor(db, person_id)
            if db.execute("SELECT 1 FROM person WHERE id = ?", (person_id,)).fetchone() is None:
                raise KeyError(f"no person {person_id}")
            before = _row(db, "person_info", person_id)
            if before is None:
                db.execute("INSERT INTO person_info (person_id) VALUES (?)", (person_id,))
            current = _row(db, "person_info", person_id)
            if any(k in clean for k in NAME_PARTS):
                full = full_name_of({k: clean.get(k, current[k]) for k in NAME_PARTS})
                if full:
                    clean["full_name"] = full
            if check is not None:
                had = {n.casefold() for n in split_names(current.get("other_names"))}
                check([clean[k] for k in ("full_name", "birth_name", "nickname")
                       if clean.get(k) and clean[k] != current.get(k)]
                      + [n for n in split_names(clean.get("other_names"))
                         if n.casefold() not in had])
            if all(current[k] == v for k, v in clean.items()) and before is not None:
                return None
            sets = ", ".join(f"{k} = ?" for k in clean)
            db.execute(f"UPDATE person_info SET {sets}{', ' if sets else ''}updated_by = ?, "
                       "updated_at = ? WHERE person_id = ?",
                       (*clean.values(), user, time.time(), person_id))
            self._log(db, batch, "person_info", person_id, before, user)
            if "born" in clean:  # a birth year tells two people of one name apart
                self._relabel(db)
        return batch

    def set_portrait(self, person_id: int, face_id: int | None, user: str) -> str | None:
        """Show this face as the person's picture (None: let the site pick one
        again). The face must be one of theirs (or of someone merged into them)
        and a face, not a body. Returns the batch (None if nothing changed)."""
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            person_id = self._survivor(db, person_id)
            if db.execute("SELECT 1 FROM person WHERE id = ? AND name <> ''",
                          (person_id,)).fetchone() is None:
                raise KeyError(f"no person {person_id}")
            before = _row(db, "person_portrait", person_id)
            # Choices made for people merged into them: one picture is chosen at a
            # time, so a new choice (or none) replaces those too, in this batch.
            inherited = [r["person_id"] for r in db.execute(
                "SELECT r.person_id FROM person_portrait r JOIN person p ON p.id = r.person_id"
                " WHERE p.merged_into IS NOT NULL").fetchall()
                         if self._survivor(db, r["person_id"]) == person_id]
            if face_id is None:
                if before is None and not inherited:
                    return None
                db.execute("DELETE FROM person_portrait WHERE person_id = ?", (person_id,))
            else:
                face = db.execute("SELECT person_id, kind FROM face WHERE id = ? "
                                  "AND deleted_at IS NULL", (face_id,)).fetchone()
                if (face is None or face["person_id"] is None
                    or self._survivor(db, face["person_id"]) != person_id):
                    raise ValueError("that face is not one of theirs")
                if (face["kind"] or "face") != "face":
                    raise ValueError("pick a face, not a body")
                if before is not None and before["face_id"] == face_id and not inherited:
                    return None
                db.execute("""INSERT INTO person_portrait (person_id, face_id, set_by, set_at)
                              VALUES (?, ?, ?, ?) ON CONFLICT(person_id) DO UPDATE SET
                              face_id = excluded.face_id, set_by = excluded.set_by,
                              set_at = excluded.set_at""",
                           (person_id, face_id, user, time.time()))
            self._log(db, batch, "person_portrait", person_id, before, user)
            for pid in inherited:
                gone = _row(db, "person_portrait", pid)
                db.execute("DELETE FROM person_portrait WHERE person_id = ?", (pid,))
                self._log(db, batch, "person_portrait", pid, gone, user)
        return batch

    def _new_family(self, db, batch: str, user: str, kind: str = "") -> int:
        fid = db.execute("INSERT INTO family (kind, created_by, created_at) VALUES (?, ?, ?)",
                         (kind, user, time.time())).lastrowid
        self._log(db, batch, "family", fid, None, user)
        return fid

    def _join(self, db, batch: str, family_id: int, person_id: int, role: str, user: str,
              child_kind: str = "") -> None:
        # Joining a family links the person to everyone in it: a new parent becomes
        # every child's parent, a new child every parent's child. No one may end up
        # their own ancestor.
        for m in self._members(db, family_id):
            other = m["person_id"]
            if m["role"] == role:
                continue
            child, parent = (other, person_id) if role == "parent" else (person_id, other)
            if child == parent or self._is_descendant(db, child, parent):
                raise ValueError("that would make someone their own ancestor")
        mid = db.execute("""INSERT INTO family_member (family_id, person_id, role, child_kind,
                            created_by, created_at) VALUES (?, ?, ?, ?, ?, ?)""",
                         (family_id, person_id, role, child_kind, user, time.time())).lastrowid
        self._log(db, batch, "family_member", mid, None, user)

    def _members(self, db, family_id: int) -> list[dict]:
        rows = db.execute("""SELECT * FROM family_member WHERE family_id = ?
                             AND removed_at IS NULL ORDER BY id""", (family_id,)).fetchall()
        return [{**dict(r), "person_id": self._survivor(db, r["person_id"])} for r in rows]

    def _families(self, db, person_id: int, role: str) -> list[int]:
        """Live families this (survivor) person is in, in that role, oldest first."""
        out = []
        for row in db.execute("""SELECT m.family_id, m.person_id FROM family_member m
                                 JOIN family f ON f.id = m.family_id
                                 WHERE m.role = ? AND m.removed_at IS NULL
                                 AND f.removed_at IS NULL ORDER BY m.family_id""", (role,)):
            if self._survivor(db, row["person_id"]) == person_id and row["family_id"] not in out:
                out.append(row["family_id"])
        return out

    def _child_kind(self, db, family_id: int, child: int) -> str:
        return next((m["child_kind"] for m in self._members(db, family_id)
                     if m["role"] == "child" and m["person_id"] == child), "")

    def _set_child_kind(self, db, batch: str, family_id: int, child: int, kind: str,
                        user: str) -> None:
        for m in self._members(db, family_id):
            if m["role"] == "child" and m["person_id"] == child and m["child_kind"] != kind:
                before = _row(db, "family_member", m["id"])
                db.execute("UPDATE family_member SET child_kind = ? WHERE id = ?", (kind, m["id"]))
                self._log(db, batch, "family_member", m["id"], before, user)

    def _check_tree(self, db) -> None:
        """Refuse a state an undo could bring back after later changes: a family
        with more than two parents, or someone their own ancestor."""
        kids: dict[int, set[int]] = {}
        _fams, parents, children = self._graph(db)
        if any(len(ps) > 2 for ps in parents.values()):
            raise RuntimeError("that family has two parents now; "
                               "undo or remove the newer parent first")
        for f, ps in parents.items():
            for p in ps:
                kids.setdefault(p, set()).update(c for c, _ in children[f])
        state: dict[int, int] = {}
        for start in kids:
            if state.get(start):
                continue
            stack = [(start, iter(kids.get(start, ())))]
            state[start] = 1
            while stack:
                node, it = stack[-1]
                nxt = next(it, None)
                if nxt is None:
                    state[node] = 2
                    stack.pop()
                elif nxt == node or state.get(nxt) == 1:
                    raise RuntimeError("that would make someone their own ancestor now; "
                                       "change the family links first")
                elif not state.get(nxt):
                    state[nxt] = 1
                    stack.append((nxt, iter(kids.get(nxt, ()))))

    def _clear_couple(self, db, batch: str, family_id: int, user: str) -> None:
        """A new parent joining a family is a new couple: whatever kind and dates
        an earlier (since removed) couple had don't carry over to them."""
        before = _row(db, "family", family_id)
        if before and (before["kind"] or before["since"] or before["until"]):
            db.execute("UPDATE family SET kind = '', since = '', until = '' WHERE id = ?",
                       (family_id,))
            self._log(db, batch, "family", family_id, before, user)

    def _people(self, db, family_id: int, role: str) -> list[int]:
        # Two rows can name one person once they were merged: count them once.
        return list(dict.fromkeys(m["person_id"] for m in self._members(db, family_id)
                                  if m["role"] == role))

    def link(self, action: str, person_id: int, other_id: int, user: str, *,
             child_kind: str = "", with_id: int | None = None, about: dict | None = None) -> str:
        """Add one family link, as genealogy software would:

        - ``parent``: ``other`` is a parent of ``person`` (joins the person's
          family that has room for a parent, else starts one);
        - ``child``: ``other`` is a child of ``person`` (and of ``with_id``, the
          other parent, when given);
        - ``sibling``: ``other`` is a brother or sister (joins the person's
          family as a child; a family with no known parents if there is none);
        - ``partner``: the two are a couple (a family with both as parents).

        ``about``: what was said of ``other`` in the same breath ("their wife, born
        1950"): ``sex``, ``born`` and ``born_approx`` go on their details where
        nothing is known yet, ``kind`` (married...) on the new couple. One batch.
        Returns the batch, for undo.
        """
        if child_kind not in CHILD_KINDS:
            raise ValueError("child kind is birth, adopted, step, foster or blank")
        about = about or {}
        sex, union = str(about.get("sex") or ""), str(about.get("kind") or "")
        born = clean_date(about.get("born"))
        if sex not in SEXES:
            raise ValueError("sex is F, M or blank")
        if union not in UNION_KINDS:
            raise ValueError("a couple is married, partners, divorced, separated or blank")
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            self._link(db, batch, action, person_id, other_id, user, child_kind, with_id)
            a, b = self._survivor(db, person_id), self._survivor(db, other_id)
            known = self._info(db, b)
            new = {"sex": sex} if sex and not known["sex"] else {}
            if born and not known["born"]:
                new |= {"born": born, "born_approx": int(bool(about.get("born_approx")))}
            if new:
                before = _row(db, "person_info", b)
                if before is None:
                    db.execute("INSERT INTO person_info (person_id) VALUES (?)", (b,))
                db.execute(f"UPDATE person_info SET {', '.join(f'{k} = ?' for k in new)}, "
                           "updated_by = ?, updated_at = ? WHERE person_id = ?",
                           (*new.values(), user, time.time(), b))
                self._log(db, batch, "person_info", b, before, user)
                if "born" in new:
                    self._relabel(db)
            if union and action == "partner":
                for fid in set(self._families(db, a, "parent")) & set(self._families(db, b, "parent")):
                    before = _row(db, "family", fid)
                    db.execute("UPDATE family SET kind = ? WHERE id = ?", (union, fid))
                    self._log(db, batch, "family", fid, before, user)
        return batch

    def _link(self, db, batch: str, action: str, person_id: int, other_id: int, user: str,
              child_kind: str = "", with_id: int | None = None) -> None:
        """``link``, inside a change that is being made."""
        ids = [person_id, other_id] + ([with_id] if with_id is not None else [])
        for pid in ids:
            if db.execute("SELECT 1 FROM person WHERE id = ?", (pid,)).fetchone() is None:
                raise KeyError(f"no person {pid}")
        person_id, other_id = self._survivor(db, person_id), self._survivor(db, other_id)
        with_id = self._survivor(db, with_id) if with_id is not None else None
        if person_id == other_id or with_id in (person_id, other_id):
            raise ValueError("a person can't be their own relative")
        if action == "parent":
            child, parent = person_id, other_id
            if self._is_descendant(db, child, parent):
                raise ValueError("that would make someone their own ancestor")
            fams = self._families(db, child, "child")
            if any(parent in self._people(db, f, "parent") for f in fams):
                raise ValueError("already their parent")
            room = [f for f in fams if len(self._people(db, f, "parent")) < 2]
            if child_kind:
                # How a child belongs (adopted, step...) is per family: a family
                # whose known parent has another kind can't take this parent.
                room = [f for f in room if not self._people(db, f, "parent")
                        or self._child_kind(db, f, child) in ("", child_kind)]
            if room:
                self._clear_couple(db, batch, room[0], user)
                self._join(db, batch, room[0], parent, "parent", user)
                if child_kind:
                    self._set_child_kind(db, batch, room[0], child, child_kind, user)
            else:
                fid = self._new_family(db, batch, user)
                self._join(db, batch, fid, parent, "parent", user)
                self._join(db, batch, fid, child, "child", user, child_kind)
        elif action == "child":
            parent, child = person_id, other_id
            if self._is_descendant(db, child, parent) or (
                    with_id is not None and self._is_descendant(db, child, with_id)):
                raise ValueError("that would make someone their own ancestor")
            fid = self._couple(db, batch, parent, with_id, user)
            if child in self._people(db, fid, "child"):
                raise ValueError("already their child")
            self._join(db, batch, fid, child, "child", user, child_kind)
        elif action == "sibling":
            mine = self._families(db, person_id, "child")
            theirs = self._families(db, other_id, "child")
            if set(mine) & set(theirs):
                raise ValueError("already brother or sister")
            if self._is_descendant(db, person_id, other_id) or self._is_descendant(
                    db, other_id, person_id):
                raise ValueError("one is the other's ancestor")
            if mine:
                self._join(db, batch, mine[0], other_id, "child", user, child_kind)
            elif theirs:
                self._join(db, batch, theirs[0], person_id, "child", user, child_kind)
            else:
                fid = self._new_family(db, batch, user)
                self._join(db, batch, fid, person_id, "child", user)
                self._join(db, batch, fid, other_id, "child", user, child_kind)
        elif action == "partner":
            both = set(self._families(db, person_id, "parent")) & set(
                self._families(db, other_id, "parent"))
            if both:
                raise ValueError("already a couple")
            if self._is_descendant(db, person_id, other_id) or self._is_descendant(
                    db, other_id, person_id):
                raise ValueError("one is the other's ancestor")
            # A new union: children either has already keep the parents they
            # were given (add the partner as their parent to change that).
            fid = self._new_family(db, batch, user)
            self._join(db, batch, fid, person_id, "parent", user)
            self._join(db, batch, fid, other_id, "parent", user)
        else:
            raise ValueError(f"unknown link {action!r}")

    def _couple(self, db, batch: str, parent: int, other: int | None, user: str) -> int:
        """The family where ``parent`` (with ``other``, or alone) are the parents."""
        fams = self._families(db, parent, "parent")
        if other is not None:
            for f in fams:
                if other in self._people(db, f, "parent"):
                    return f
            fid = self._new_family(db, batch, user)
            self._join(db, batch, fid, parent, "parent", user)
            self._join(db, batch, fid, other, "parent", user)
            return fid
        for f in fams:  # the other parent unknown: a family with just this parent
            if self._people(db, f, "parent") == [parent]:
                return f
        fid = self._new_family(db, batch, user)
        self._join(db, batch, fid, parent, "parent", user)
        return fid

    def _is_descendant(self, db, person: int, maybe: int) -> bool:
        """Is ``maybe`` a child, grandchild, ... of ``person``? (Then ``maybe``
        can't become ``person``'s parent, brother or partner.)"""
        seen, todo = set(), [person]
        while todo:
            p = todo.pop()
            for f in self._families(db, p, "parent"):
                for c in self._people(db, f, "child"):
                    if c == maybe:
                        return True
                    if c not in seen:
                        seen.add(c)
                        todo.append(c)
        return False

    def unlink(self, person_id: int, other_id: int, user: str) -> str:
        """Take away the direct link between two people (parent and child,
        brother or sister, or a couple). A child taken off one parent stays the
        other parent's child. Returns the batch."""
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            self._unlink(db, batch, person_id, other_id, user)
        return batch

    def _leave(self, db, batch: str, member_id: int, user: str) -> None:
        """Take one ``family_member`` row off (it is kept, as removed)."""
        before = _row(db, "family_member", member_id)
        db.execute("UPDATE family_member SET removed_at = ? WHERE id = ?",
                   (time.time(), member_id))
        self._log(db, batch, "family_member", member_id, before, user)

    def _unlink(self, db, batch: str, person_id: int, other_id: int, user: str) -> None:
        a, b = self._survivor(db, person_id), self._survivor(db, other_id)
        done = False
        stays: list[tuple[int, int, str]] = []  # (the other parent, child, child kind)
        for fid in sorted({*self._families(db, a, "child"), *self._families(db, a, "parent")}):
            members = self._members(db, fid)
            role = {m["person_id"]: m["role"] for m in members}
            if b not in role:
                continue
            if role[a] == "parent" and role[b] == "parent":
                gone = b  # a couple: b leaves this family (their children stay)
            elif role[a] != role[b]:
                gone = b if role[b] == "child" else a  # the child leaves
                stays += [(m["person_id"], gone, self._child_kind(db, fid, gone))
                          for m in members
                          if m["role"] == "parent" and m["person_id"] not in (a, b)]
            else:
                gone = b  # siblings: b leaves the shared family
            for m in members:
                if m["person_id"] == gone:
                    self._leave(db, batch, m["id"], user)
                    done = True
        if not done:
            raise ValueError("they are not directly linked")
        # Only the parent named was wrong: the child is still the other one's.
        for parent, child, kind in stays:
            fid = self._couple(db, batch, parent, None, user)
            if child not in self._people(db, fid, "child"):
                self._join(db, batch, fid, child, "child", user, kind)

    def change_link(self, action: str, person_id: int, other_id: int, user: str, *,
                    child_kind: str = "", with_id: int | None = None) -> str:
        """Say again how two linked people are related: ``other`` is the ``action``
        (parent, child, sibling or partner, as for ``link``) of ``person``, not
        what the tree says now. The same relation with another ``child_kind``
        changes only how the child belongs (to both parents of that family). One
        batch: when the new link can't be made, the old one stays."""
        if child_kind not in CHILD_KINDS:
            raise ValueError("child kind is birth, adopted, step, foster or blank")
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            a, b = self._survivor(db, person_id), self._survivor(db, other_id)
            if action in ("parent", "child"):
                child, parent = (a, b) if action == "parent" else (b, a)
                same = [f for f in self._families(db, child, "child")
                        if parent in self._people(db, f, "parent")]
                if same:
                    if all(self._child_kind(db, f, child) == child_kind for f in same):
                        raise ValueError("that is what the tree says already")
                    for f in same:
                        self._set_child_kind(db, batch, f, child, child_kind, user)
                    return batch
            elif action == "partner" and set(self._families(db, a, "parent")) & set(
                    self._families(db, b, "parent")):
                raise ValueError("that is what the tree says already")
            elif action == "sibling" and set(self._families(db, a, "child")) & set(
                    self._families(db, b, "child")):
                raise ValueError("that is what the tree says already")
            self._unlink(db, batch, a, b, user)
            self._link(db, batch, action, a, b, user, child_kind, with_id)
            # The two parents of a child are drawn as a couple. When the new link
            # makes one of such a couple the other's child, the couple goes, unless
            # someone said something about it or they have (other) children.
            fams, parents, children = self._graph(db)
            for fid, ps in parents.items():
                if len(ps) != 2 or not {a, b} & set(ps):
                    continue
                if not (self._is_descendant(db, *ps) or self._is_descendant(db, *reversed(ps))):
                    continue
                row = fams[fid]
                if children[fid] or row["kind"] or row["since"] or row["until"]:
                    raise ValueError("they are also a couple with one of those relatives; "
                                     "take that link off first")
                for m in self._members(db, fid):
                    self._leave(db, batch, m["id"], user)
        return batch

    def detach(self, person_id: int, user: str, *, forget: bool = False) -> str:
        """Take someone out of the family tree: every link they have (as a
        parent or a child, so couples and brothers and sisters too) goes, in one
        batch. The person, their details and their faces stay.

        ``forget``: nothing outside this database uses them (the caller has
        looked), so someone who was only ever in the tree (``_only_in_tree``)
        goes altogether: their name and details too, in the same batch, so
        ``undo`` brings all of it back. Anyone else stays. Returns the batch."""
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            pid = self._survivor(db, person_id)
            # rows of people merged into them count as theirs
            ids = [r["id"] for r in db.execute(
                "SELECT id, person_id FROM family_member WHERE removed_at IS NULL")
                   if self._survivor(db, r["person_id"]) == pid]
            if not ids:
                raise ValueError("they are not in the family tree")
            for mid in ids:
                self._leave(db, batch, mid, user)
            if forget and self._only_in_tree(db, pid):
                self._forget(db, batch, pid, user)
        return batch

    def _only_in_tree(self, db, pid: int) -> bool:
        """Whether nothing in this database but the tree and their own details
        knows this person: no face is or ever was theirs (an Undo could give it
        back), nobody was merged into them, and they came from no import."""
        person = db.execute("SELECT * FROM person WHERE id = ?", (pid,)).fetchone()
        if person is None or not person["name"] or person["merged_into"] is not None \
                or person["immich_ids"] or person["cover_face_id"] is not None:
            return False
        return not any(db.execute(sql, (pid,) * sql.count("?")).fetchone() for sql in (
            "SELECT 1 FROM face WHERE person_id = ? LIMIT 1",
            "SELECT 1 FROM face_history WHERE old_person_id = ? OR new_person_id = ? LIMIT 1",
            "SELECT 1 FROM rejection WHERE person_id = ? LIMIT 1",
            "SELECT 1 FROM rejection_history WHERE person_id = ? LIMIT 1",
            "SELECT 1 FROM person_portrait WHERE person_id = ? LIMIT 1",
            "SELECT 1 FROM person WHERE merged_into = ? LIMIT 1"))

    def _forget(self, db, batch: str, pid: int, user: str) -> None:
        """Take a person's details and name away (their row stays, nameless, so
        their number is never someone else's)."""
        info = _row(db, "person_info", pid)
        if info is not None:
            db.execute("DELETE FROM person_info WHERE person_id = ?", (pid,))
            self._log(db, batch, "person_info", pid, info, user)
        was = db.execute("SELECT name, plain_name, hidden FROM person WHERE id = ?",
                         (pid,)).fetchone()
        self._call(db, pid, "")
        db.execute("""INSERT INTO person_history (batch, person_id, old_name, new_name,
                      old_plain, old_hidden, new_hidden, old_merged_into, new_merged_into,
                      username, created_at) VALUES (?, ?, ?, '', ?, ?, ?, NULL, NULL, ?, ?)""",
                   (batch, pid, was["name"], was["plain_name"] or None, was["hidden"],
                    was["hidden"], user, time.time()))
        self._relabel(db)  # one fewer of that name, perhaps

    def set_family(self, family_id: int, user: str, **fields) -> str | None:
        """A couple's kind (married / partners / divorced / separated) and dates (since, until)."""
        clean = {}
        for key, value in fields.items():
            if key == "kind":
                if value not in UNION_KINDS:
                    raise ValueError("a couple is married, partners, divorced, separated or blank")
                clean[key] = value
            elif key in ("since", "until"):
                clean[key] = clean_date(value)
            else:
                raise ValueError(f"unknown family detail {key!r}")
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            before = _row(db, "family", family_id)
            if before is None or before["removed_at"] is not None:
                raise KeyError(f"no family {family_id}")
            if all(before[k] == v for k, v in clean.items()):
                return None
            sets = ", ".join(f"{k} = ?" for k in clean)
            db.execute(f"UPDATE family SET {sets} WHERE id = ?", (*clean.values(), family_id))
            self._log(db, batch, "family", family_id, before, user)
        return batch

    # ------------------------------------------------------------ undo (called by FaceStore.undo)

    def _check_edits(self, db, batch: str) -> list:
        rows = db.execute("""SELECT * FROM edit_history WHERE batch = ? AND undone_at IS NULL
                             ORDER BY id DESC""", (batch,)).fetchall()
        for row in rows:
            later = db.execute("""SELECT 1 FROM edit_history WHERE tbl = ? AND row_id = ?
                                  AND id > ? AND undone_at IS NULL AND batch <> ?""",
                               (row["tbl"], row["row_id"], row["id"], batch)).fetchone()
            if later:
                raise RuntimeError("that was changed again after this; undo that first")
            if row["tbl"] == "family" and row["before"] is None:
                # People added to this family later depend on it: undo those first.
                for dep in db.execute("""SELECT after FROM edit_history
                                         WHERE tbl = 'family_member' AND id > ?
                                         AND undone_at IS NULL AND batch <> ?""",
                                      (row["id"], batch)):
                    if dep["after"] and json.loads(dep["after"]).get("family_id") == row["row_id"]:
                        raise RuntimeError("someone was added to that family since; "
                                           "undo that first")
        return rows

    def _undo_edits(self, db, rows) -> int:
        for row in rows:
            tbl, key = row["tbl"], KEYS[row["tbl"]]
            if tbl == "family" and row["before"] is None:
                # Keep the row (as removed) so its number is never given to another family.
                db.execute("UPDATE family SET removed_at = ? WHERE id = ?",
                           (time.time(), row["row_id"]))
                db.execute("UPDATE edit_history SET undone_at = ? WHERE id = ?",
                           (time.time(), row["id"]))
                continue
            db.execute(f"DELETE FROM {tbl} WHERE {key} = ?", (row["row_id"],))
            if row["before"]:
                before = json.loads(row["before"])
                cols = ", ".join(before)
                marks = ", ".join("?" for _ in before)
                db.execute(f"INSERT INTO {tbl} ({cols}) VALUES ({marks})", tuple(before.values()))
            db.execute("UPDATE edit_history SET undone_at = ? WHERE id = ?",
                       (time.time(), row["id"]))
        if any(r["tbl"] in TREE_TABLES for r in rows):
            self._check_tree(db)  # raising rolls the whole undo back
        return len(rows)

    # ------------------------------------------------------------ reads

    def person_info(self, person_id: int) -> dict:
        """A person's details (defaults when none were given). Details on people
        merged into this one fill in what this one leaves blank."""
        with self.connect() as db:
            return self._info(db, self._survivor(db, person_id))

    @staticmethod
    def _info_defaults() -> dict:
        return {"kind": "person", "sex": "", "full_name": "", "given_name": "",
                "middle_name": "", "surname": "", "birth_name": "",
                "other_names": "", "nickname": "", "born": "",
                "born_approx": 0, "died": "", "died_approx": 0, "notes": "",
                "updated_by": None, "updated_at": None}

    def _info(self, db, pid: int) -> dict:
        out = self._info_defaults()
        rows = [r for r in db.execute("SELECT * FROM person_info").fetchall()
                if self._survivor(db, r["person_id"]) == pid]
        rows.sort(key=lambda r: r["person_id"] != pid)  # the survivor's own first
        for r in reversed(rows):
            have = r.keys()  # an older database opened read-only lacks newer columns
            for k in out:
                if k in ("born_approx", "died_approx") or k not in have:
                    continue
                if r[k] not in (None, "") and not (k == "kind" and r[k] == "person"):
                    out[k] = r[k]
                    if k in ("born", "died"):
                        out[f"{k}_approx"] = r[f"{k}_approx"]
        if rows and rows[0]["person_id"] == pid:
            out["kind"] = rows[0]["kind"]  # the survivor's own row says what they are
        return out

    def portraits(self) -> dict[int, int]:
        """{person id: face id}: the face chosen as each person's picture, by the
        id they go by after merges (their own choice first, else one made for
        someone merged into them). Only faces still theirs and not removed."""
        try:
            with self.connect() as db:
                rows = db.execute("""SELECT r.person_id, r.face_id, f.person_id AS now
                                     FROM person_portrait r JOIN face f ON f.id = r.face_id
                                     WHERE f.deleted_at IS NULL AND f.person_id IS NOT NULL
                                     ORDER BY r.set_at""").fetchall()
                out: dict[int, int] = {}
                own: set[int] = set()
                for r in rows:
                    pid = self._survivor(db, r["person_id"])
                    if self._survivor(db, r["now"]) != pid:
                        continue  # the face was moved to someone else since
                    if r["person_id"] == pid:
                        out[pid] = r["face_id"]
                        own.add(pid)
                    elif pid not in own:
                        out[pid] = r["face_id"]
                return out
        except sqlite3.OperationalError:  # an older database opened read-only: none yet
            return {}

    def pets(self) -> set[int]:
        """The ids of the pets among named people, by the id they go by after merges."""
        with self.connect() as db:
            pids = {self._survivor(db, r[0]) for r in db.execute(
                "SELECT person_id FROM person_info WHERE kind = 'pet'")}
            return {pid for pid in pids if self._info(db, pid)["kind"] == "pet"}

    def birth_years(self) -> dict[int, dict]:
        """{person id: {"born": "1967", "approx": bool}} for named people (not
        pets) whose birth date is known, by the id they go by after merges."""
        with self.connect() as db:
            pids = {self._survivor(db, r[0]) for r in db.execute(
                "SELECT person_id FROM person_info WHERE born <> ''")}
            out = {}
            for pid in pids:
                info = self._info(db, pid)
                named = db.execute("SELECT name FROM person WHERE id = ?", (pid,)).fetchone()
                # (Everyone but pets: a friend set aside from the tree is still a
                # person the face engine must age like one.)
                if info["born"] and info["kind"] != "pet" and named and named[0]:
                    out[pid] = {"born": info["born"], "approx": bool(info["born_approx"])}
        return out

    def aliases(self) -> dict[str, list[str]]:
        """{person name: [other names they go by]} for named people: full name,
        birth (maiden) name, other names and nickname, each once, never the name
        itself. For finding people by any of their names."""
        from .store import name_key
        with self.connect() as db:
            cols = self._name_columns(db, ("full_name", "birth_name", "other_names", "nickname"))
            pids = {self._survivor(db, r[0]) for r in db.execute(
                "SELECT person_id FROM person_info WHERE "
                + " OR ".join(f"{c} <> ''" for c in cols))}
            names = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM person")}
            out = {}
            for pid in sorted(pids):
                name = names.get(pid)
                if not name:
                    continue
                info = self._info(db, pid)
                seen, keep = {name_key(name)}, []
                for alias in [info["full_name"], info["birth_name"],
                              *split_names(info["other_names"]), info["nickname"]]:
                    if alias and name_key(alias) not in seen:
                        seen.add(name_key(alias))
                        keep.append(alias)
                if keep:
                    out[name] = keep
        return out

    def survivors(self, person_ids) -> dict[int, int]:
        """{id: who that person is now}: someone merged into another person is
        that person."""
        with self.connect() as db:
            return {int(i): self._survivor(db, int(i)) for i in person_ids}

    def merged_ids(self, person_id: int) -> set[int]:
        """The people merged into this one (directly or through another merge)."""
        with self.connect() as db:
            rows = db.execute("SELECT id FROM person WHERE merged_into IS NOT NULL").fetchall()
            return {r["id"] for r in rows if self._survivor(db, r["id"]) == person_id}

    def people_of_faces(self, face_ids) -> set[int]:
        """The people (as they are now) these faces are on."""
        ids = [int(i) for i in face_ids]
        out: set[int] = set()
        with self.connect() as db:
            for i in range(0, len(ids), 500):
                part = ids[i:i + 500]
                for r in db.execute(f"""SELECT DISTINCT person_id FROM face WHERE person_id IS NOT NULL
                                        AND id IN ({",".join("?" * len(part))})""", part):
                    out.add(self._survivor(db, r["person_id"]))
        return out

    def people_of_batch(self, batch: str) -> set[int]:
        """Everyone (as they are now) a batch of changes touched: whose faces it
        moved, whom it renamed, merged or set aside, whose details or family
        links it changed."""
        with self.connect() as db:
            ids = set()
            for r in db.execute("""SELECT old_person_id, new_person_id, face_id FROM face_history
                                   WHERE batch = ?""", (batch,)):
                ids.update(i for i in (r["old_person_id"], r["new_person_id"]) if i is not None)
                now = db.execute("SELECT person_id FROM face WHERE id = ?", (r["face_id"],)).fetchone()
                if now is not None and now["person_id"] is not None:
                    ids.add(now["person_id"])
            for r in db.execute("""SELECT person_id, old_merged_into, new_merged_into
                                   FROM person_history WHERE batch = ?""", (batch,)):
                ids.update(i for i in r if i is not None)
            ids.update(r["person_id"] for r in db.execute(
                "SELECT person_id FROM rejection_history WHERE batch = ?", (batch,)))
            for r in db.execute("SELECT tbl, row_id, before, after FROM edit_history WHERE batch = ?",
                                (batch,)):
                rows = [json.loads(x) for x in (r["before"], r["after"]) if x]
                if r["tbl"] in ("person_info", "person_portrait"):
                    ids.add(r["row_id"])
                    continue
                if r["tbl"] == "family_member":
                    ids.update(x["person_id"] for x in rows if x.get("person_id") is not None)
                    families = {x["family_id"] for x in rows if x.get("family_id") is not None}
                else:
                    families = {r["row_id"]}
                for fid in families:  # ... and the rest of that family
                    ids.update(m["person_id"] for m in db.execute(
                        "SELECT person_id FROM family_member WHERE family_id = ?", (fid,)))
            return {self._survivor(db, i) for i in ids}

    def names_of(self, person_ids, renames=()) -> set[str]:
        """Every name these people go by or ever went by here: their own, the
        names of people merged into them, the full, birth (maiden) and other names
        on their details, and the names and details they had before a change (what
        was written with an earlier name still says it). Nicknames are left out:
        "Grandma" is too many people. A name that is also another person's own
        name is left to that person.

        ``renames``: (old, new) pairs kept outside this database, for names that
        were only written somewhere when they were renamed (no person row, so no
        history here). The two names of such a rename are one person's: whoever
        has one of them has the other, through any number of renames."""
        from .store import name_key
        want = {int(i) for i in person_ids}
        if not want:
            return set()
        with self.connect() as db:
            # (Someone merged into another person since is that person now.)
            want = {self._survivor(db, i) for i in want}
            rows = db.execute("SELECT id, name, merged_into FROM person").fetchall()
            mine = {r["id"] for r in rows if self._survivor(db, r["id"]) in want} | want
            own = {r["name"] for r in rows if r["id"] in mine and r["name"]}
            taken = {name_key(r["name"]) for r in rows
                     if r["id"] not in mine and r["name"] and r["merged_into"] is None}
            out = set(own)
            # A name they share with someone, and the labels they went by before
            # (labels.py; an older database opened read-only has neither).
            try:
                ids = ", ".join(str(int(i)) for i in mine)
                for r in [*db.execute(f"SELECT plain_name FROM person WHERE id IN ({ids}) "
                                      "AND plain_name <> ''"),
                          *db.execute(f"SELECT label FROM person_label WHERE person_id IN ({ids})")]:
                    if name_key(r[0]) not in taken:
                        out.add(r[0])
            except sqlite3.OperationalError:
                pass
            # The details of each of them, not the merged person's one set of
            # details: where both had a birth name, both are still names of theirs.
            cols = self._name_columns(db, ("full_name", "birth_name", "other_names"))
            for r in (db.execute(f"SELECT person_id, {', '.join(cols)} FROM person_info")
                      if cols else ()):
                if r["person_id"] not in mine:
                    continue
                for c in cols:
                    for alias in (split_names(r[c]) if c == "other_names" else [r[c]]):
                        if alias and name_key(alias) not in taken:
                            out.add(alias)
            # What they were called before: earlier names, and earlier details.
            ids = ", ".join(str(int(i)) for i in mine)
            for r in db.execute(f"""SELECT old_name, new_name FROM person_history
                                    WHERE person_id IN ({ids})"""):
                for alias in r:
                    if alias and name_key(alias) not in taken:
                        out.add(alias)
            for r in db.execute(f"""SELECT before, after FROM edit_history
                                    WHERE tbl = 'person_info' AND row_id IN ({ids})"""):
                for blob in r:
                    was = json.loads(blob) if blob else {}
                    for c in ("full_name", "birth_name", "other_names"):
                        v = was.get(c) or ""
                        for alias in (split_names(v) if c == "other_names" else [v]):
                            if alias and name_key(alias) not in taken:
                                out.add(alias)
        pairs = [(a, b, name_key(a), name_key(b)) for a, b in renames if a and b]
        keys = {name_key(n) for n in out}
        grew = bool(pairs)
        while grew:
            grew = False
            for a, b, ka, kb in pairs:
                for have, name, key in ((ka, b, kb), (kb, a, ka)):
                    if have in keys and key not in keys and key not in taken:
                        out.add(name)
                        keys.add(key)
                        grew = True
        return out

    @staticmethod
    def _name_columns(db, wanted: tuple) -> list[str]:
        """Those of these person_info columns the database has (an older one
        opened read-only may lack the newer ones)."""
        have = {r[1] for r in db.execute("PRAGMA table_info(person_info)")}
        return [c for c in wanted if c in have]

    def alias_of(self, text: str) -> str | None:
        """The person a typed name means when it is not anyone's name but is one
        person's full, birth or other name ("Josephine Ellsworth" -> "Josephine Calloway").
        None when it is nobody's, or more than one person's. Nicknames don't
        count: "Grandma" is too many people."""
        from .store import name_key
        key = name_key(text)
        if not key:
            return None
        with self.connect() as db:
            if db.execute("SELECT 1 FROM person WHERE name_key = ?", (key,)).fetchone():
                return None
            found = set()
            cols = self._name_columns(db, ("full_name", "birth_name", "other_names"))
            for row in db.execute(f"SELECT person_id, {', '.join(cols)} FROM person_info WHERE "
                                  + " OR ".join(f"{c} <> ''" for c in cols)):
                names = [row[c] for c in cols if c != "other_names"]
                names += split_names(row["other_names"]) if "other_names" in cols else []
                if any(n and name_key(n) == key for n in names):
                    found.add(self._survivor(db, row["person_id"]))
            if len(found) != 1:
                return None
            named = db.execute("SELECT name FROM person WHERE id = ?", (found.pop(),)).fetchone()
            return named[0] if named and named[0] else None

    def _graph(self, db) -> tuple[dict, dict, dict]:
        """(families {id: row}, parents {fid: [pid]}, children {fid: [(pid, kind)]})."""
        fams = {r["id"]: dict(r) for r in db.execute(
            "SELECT * FROM family WHERE removed_at IS NULL")}
        parents: dict[int, list[int]] = {f: [] for f in fams}
        children: dict[int, list[tuple[int, str]]] = {f: [] for f in fams}
        for m in db.execute("SELECT * FROM family_member WHERE removed_at IS NULL ORDER BY id"):
            if m["family_id"] not in fams:
                continue
            pid = self._survivor(db, m["person_id"])
            if m["role"] == "parent":
                if pid not in parents[m["family_id"]]:
                    parents[m["family_id"]].append(pid)
            elif pid not in [c for c, _ in children[m["family_id"]]]:
                children[m["family_id"]].append((pid, m["child_kind"]))
        return fams, parents, children

    def family_of(self, person_id: int) -> dict:
        """Everyone related to a person, worked out from the stored links:
        {"parents", "partners", "children", "siblings", "grandparents",
        "grandchildren", "aunts_uncles", "nieces_nephews", "cousins"}, each a
        list of {"id", "name", "sex", ...}. Direct links say which family they
        are in (for undoing or changing them)."""
        with self.connect() as db:
            me = self._survivor(db, person_id)
            fams, parents, children = self._graph(db)
            people = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM person")}
            sexes: dict[int, str] = {}

            def who(pid, **extra):
                if pid not in sexes:  # as person_info says: the survivor's own first
                    sexes[pid] = self._info(db, pid)["sex"]
                return {"id": pid, "name": people.get(pid) or "", "sex": sexes[pid], **extra}

            def parents_of(pid):
                return [(p, f) for f, kids in children.items() if pid in [c for c, _ in kids]
                        for p in parents[f]]

            def children_of(pid):
                return [(c, f, k) for f, ps in parents.items() if pid in ps
                        for c, k in children[f]]

            def siblings_of(pid):
                """{sibling: (shared family or None, half)}. Half only when they share
                exactly one parent and each has another known parent of their own."""
                mine = {f for f, kids in children.items() if pid in [c for c, _ in kids]}
                my_parents = {p for p, _ in parents_of(pid)}
                out = {}
                for f, kids in children.items():
                    for c, _ in kids:
                        if c == pid or c in out:
                            continue
                        theirs = {p for p, _ in parents_of(c)}
                        shared = my_parents & theirs
                        if f not in mine and not shared:
                            continue
                        half = (len(shared) == 1 and bool(my_parents - shared)
                                and bool(theirs - shared))
                        out[c] = (f if f in mine else None, half)
                return out

            out = {"parents": [], "partners": [], "children": [], "siblings": [],
                   "grandparents": [], "grandchildren": [], "aunts_uncles": [],
                   "nieces_nephews": [], "cousins": []}
            for p, f in parents_of(me):
                kind = next(k for c, k in children[f] if c == me)
                out["parents"].append(who(p, family=f, child_kind=kind))
            for f, ps in parents.items():
                if me in ps:
                    for p in ps:
                        if p != me:
                            out["partners"].append(who(p, family=f, kind=fams[f]["kind"],
                                                       since=fams[f]["since"],
                                                       until=fams[f]["until"]))
            for c, f, k in children_of(me):
                other = [p for p in parents[f] if p != me]
                out["children"].append(who(c, family=f, child_kind=k,
                                           other_parent=other[0] if other else None))
            sibs = siblings_of(me)
            for s, (f, half) in sibs.items():
                out["siblings"].append(who(s, family=f, half=half))
            seen = {me}
            for key, ids in (
                    ("grandparents", [g for p, _ in parents_of(me) for g, _ in parents_of(p)]),
                    ("grandchildren", [g for c, _, _ in children_of(me)
                                       for g, _, _ in children_of(c)]),
                    ("aunts_uncles", [a for p, _ in parents_of(me) for a in siblings_of(p)]),
                    ("nieces_nephews", [n for s in sibs for n, _, _ in children_of(s)]),
                    ("cousins", [c for p, _ in parents_of(me) for a in siblings_of(p)
                                 for c, _, _ in children_of(a)])):
                for pid in ids:
                    if pid not in seen and pid not in [e["id"] for e in out[key]]:
                        out[key].append(who(pid))
            for key in ("parents", "partners", "children", "siblings"):
                seen |= {e["id"] for e in out[key]}
            return out

    def related_ids(self) -> set[int]:
        """Every person (after merges) with details or in a family."""
        with self.connect() as db:
            ids = {r[0] for r in db.execute("SELECT person_id FROM person_info")}
            ids |= {r[0] for r in db.execute("""SELECT m.person_id FROM family_member m
                                                JOIN family f ON f.id = m.family_id
                                                WHERE m.removed_at IS NULL
                                                AND f.removed_at IS NULL""")}
            return {self._survivor(db, i) for i in ids}

    def tree(self) -> dict:
        """The whole family tree, for drawing: {"people": [{"id", "name", "sex",
        "kind", "born", "born_approx", "died", "died_approx", "birth_name"}], "families": [{"id",
        "kind", "since", "until", "parents": [id], "children": [[id, child_kind]]}]}.
        Everyone in a live family of two or more (after merges), named or not."""
        with self.connect() as db:
            fams, parents, children = self._graph(db)
            families = [{"id": f, "kind": row["kind"], "since": row["since"],
                         "until": row["until"], "parents": parents[f],
                         "children": [list(c) for c in children[f]]}
                        # a family left with one person (the rest taken off) links nobody
                        for f, row in fams.items() if len(parents[f]) + len(children[f]) >= 2]
            ids = {p for fam in families for p in fam["parents"]}
            ids |= {c for fam in families for c, _ in fam["children"]}
            names = {r["id"]: r["name"] for r in db.execute("SELECT id, name FROM person")}
            people = []
            for pid in sorted(ids):
                info = self._info(db, pid)
                people.append({"id": pid, "name": names.get(pid) or "",
                               **{k: info[k] for k in ("sex", "kind", "born", "born_approx",
                                                       "died", "died_approx", "birth_name")}})
            return {"people": people, "families": families}

    def own_person(self, called: list[str], tree: dict) -> int | None:
        """Who in ``tree`` (as `tree` gives it) goes by one of the names in ``called``
        (what a login is called): their whole name, else their first name or
        nickname. Several relatives can share a first name, so it is the one with the
        most faces here (a namesake who only stands in the tree has none), then the
        one with the most relatives. Never a pet or someone who has died."""
        from .store import name_key
        said = {name_key(n) for n in called} - {""}
        first = {n.split()[0] for n in said}
        whole = {n for n in said if " " in n}  # (one word is only a first name)
        with self.connect() as db:
            faces: dict[int, int] = {}
            for r in db.execute("SELECT person_id, COUNT(*) FROM face WHERE deleted_at IS NULL"
                                " AND person_id IS NOT NULL GROUP BY person_id"):
                pid = self._survivor(db, r[0])
                faces[pid] = faces.get(pid, 0) + r[1]
            links: dict[int, int] = {}
            for fam in tree["families"]:
                ids = [*fam["parents"], *(c[0] for c in fam["children"])]
                for pid in ids:
                    links[pid] = links.get(pid, 0) + len(ids) - 1
            best = None
            for person in tree["people"]:
                if person["died"] or person["kind"] == "pet":
                    continue
                pid, info = person["id"], self._info(db, person["id"])
                names = {name_key(n) for n in (person["name"], info["full_name"],
                                               info["given_name"], info["nickname"])} - {""}
                if not first & {n.split()[0] for n in names}:
                    continue
                full = {name_key(person["name"]), name_key(info["full_name"])}
                rank = (bool(whole & full), faces.get(pid, 0), links.get(pid, 0), -pid)
                if best is None or rank > best[0]:
                    best = (rank, pid)
        return best and best[1]

    # ------------------------------------------------------------ GEDCOM

    def gedcom(self) -> str:
        """The family tree as GEDCOM 5.5.1 (for Ancestry-style software): named
        people with details or family links (not pets), and their families."""
        months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT",
                  "NOV", "DEC"]

        def date(text, approx):
            if not text:
                return None
            parts = text.split("-")
            words = [parts[0]]
            if len(parts) > 1:
                words.insert(0, months[int(parts[1]) - 1])
            if len(parts) > 2:
                words.insert(0, str(int(parts[2])))
            return ("ABT " if approx else "") + " ".join(words)

        def gname(full):
            given, _, surname = full.rpartition(" ")
            return f"1 NAME {given or surname} /{surname if given else ''}/"

        with self.connect() as db:
            fams, parents, children = self._graph(db)
            from .labels import plain_sql
            names = {r["id"]: r["name"] for r in db.execute(
                f"SELECT id, {plain_sql(db)} AS name FROM person")}
        people = sorted(p for p in self.related_ids() if names.get(p))
        infos = {p: self.person_info(p) for p in people}
        people = [p for p in people if infos[p]["kind"] != "pet"]
        keep = set(people)
        live = {f for f in fams if len([p for p in parents[f] if p in keep])
                + len([c for c, _ in children[f] if c in keep]) >= 2}
        lines = ["0 HEAD", "1 SOUR homevideo", "1 GEDC", "2 VERS 5.5.1",
                 "2 FORM LINEAGE-LINKED", "1 CHAR UTF-8"]
        pedi = {"birth": "birth", "adopted": "adopted", "foster": "foster"}
        for p in people:
            info = infos[p]
            full = info["full_name"] or names[p]
            first = " ".join(x for x in (info["given_name"], info["middle_name"]) if x)
            if first or info["surname"]:
                lines += [f"0 @I{p}@ INDI", f"1 NAME {first} /{info['surname']}/".replace("  ", " ")]
                lines += [f"2 GIVN {first}"] if first else []
                lines += [f"2 SURN {info['surname']}"] if info["surname"] else []
            else:
                lines += [f"0 @I{p}@ INDI", gname(full)]
            if info["nickname"]:
                lines.append(f"2 NICK {info['nickname']}")
            # Birth (maiden) and other names as more NAME lines, the way Ancestry
            # and other genealogy software keep them.
            for other, kind in [(info["birth_name"], "birth"),
                                *((n, "aka") for n in split_names(info["other_names"]))]:
                if other and other != full:
                    lines += [gname(other), f"2 TYPE {kind}"]
            if info["sex"]:
                lines.append(f"1 SEX {info['sex']}")
            for tag, key in (("BIRT", "born"), ("DEAT", "died")):
                d = date(info[key], info[f"{key}_approx"])
                if d:
                    lines += [f"1 {tag}", f"2 DATE {d}"]
            for i, text in enumerate(info["notes"].splitlines()):
                lines.append(f"{'1 NOTE' if i == 0 else '2 CONT'} {text}".rstrip())
            for f in sorted(live):
                if p in parents[f]:
                    lines.append(f"1 FAMS @F{f}@")
            for f in sorted(live):
                for c, kind in children[f]:
                    if c == p:
                        lines.append(f"1 FAMC @F{f}@")
                        if kind in pedi:
                            lines.append(f"2 PEDI {pedi[kind]}")
        for f in sorted(live):
            lines.append(f"0 @F{f}@ FAM")
            ps = [p for p in parents[f] if p in keep]
            tags = {}
            for p in ps:  # by sex where known, else whichever tag is free
                want = {"F": "WIFE", "M": "HUSB"}.get(infos[p]["sex"])
                if want and want not in tags:
                    tags[want] = p
            for p in ps:
                if p not in tags.values() and len(tags) < 2:
                    tags[next(t for t in ("HUSB", "WIFE") if t not in tags)] = p
            for tag in ("HUSB", "WIFE"):
                if tag in tags:
                    lines.append(f"1 {tag} @I{tags[tag]}@")
            if fams[f]["kind"] in ("married", "divorced"):
                lines.append("1 MARR")
                if fams[f]["since"]:
                    lines.append(f"2 DATE {date(fams[f]['since'], False)}")
                if fams[f]["kind"] == "divorced":
                    lines.append("1 DIV")
                    if fams[f]["until"]:
                        lines.append(f"2 DATE {date(fams[f]['until'], False)}")
            elif fams[f]["kind"] == "separated":
                span = " ".join(x for x in (fams[f]["since"] and f"since {fams[f]['since']}",
                                            fams[f]["until"] and f"until {fams[f]['until']}") if x)
                lines.append("1 NOTE Separated" + (f" (together {span})" if span else ""))
            elif fams[f]["since"] or fams[f]["until"]:  # a couple, not a marriage
                span = " ".join(x for x in (fams[f]["since"] and f"since {fams[f]['since']}",
                                            fams[f]["until"] and f"until {fams[f]['until']}") if x)
                lines.append(f"1 NOTE Together {span}")
            for c, _ in children[f]:
                if c in keep:
                    lines.append(f"1 CHIL @I{c}@")
        lines.append("0 TRLR")
        return "\n".join(lines) + "\n"
