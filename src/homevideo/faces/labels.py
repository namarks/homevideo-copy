"""Two people with one name.

A person is their row's id; a name is what they are called, and two relatives
may be called the same ("Oscar Calloway" and his grandson "Oscar Calloway"). Everything
else here, and the family site, still tells people apart by a name it can show
and take back, so ``person.name`` stays unique: it is the person's *label*.

- For nearly everyone the label is simply their name.
- When several people (named, not merged away) share a name, each keeps that
  name in ``person.plain_name`` and gets a label that says who they are: the
  name with the birth year, "Oscar Calloway (b. 1920)", where the year is known and
  no other of them has it, else the name with their place among them by id,
  "Oscar Calloway (2)". None of them goes by the bare name: from the moment it is
  shared it means nobody in particular, so nothing written with it is taken for
  one of them by chance (the site ties what was written before to the person
  who had the name until then, `Names.labels_moved`).

Labels are worked out, never typed: ``_relabel`` sets them again, inside the
same transaction, after anything that can change them (a second person of the
name, a rename, a merge, a birth date, an Undo), and ``plain_name`` is '' again
as soon as a label is the bare name. A label a person no longer has is kept in
``person_label`` (it may still be written somewhere), for ``names_of``.

A label is a name like any other wherever a name is taken, so it is never
longer than a name may be (``NAME_MAX``): a birth year that would make it so is
left out (the place tells them apart), and a name too long for even that cannot
be shared (``_relabel`` refuses, so whatever would have shared it does).

A typed name means the person with that label; a bare name nobody has as a
label but several people share means nobody in particular (``AmbiguousName``
where a person would otherwise be made up).
"""

from __future__ import annotations

import time
import uuid

NAME_MAX = 80  # letters of a person's name, and so of a label

LABEL_SCHEMA = """
CREATE TABLE IF NOT EXISTS person_label (     -- labels a person had before (see labels.py)
    person_id INTEGER NOT NULL,
    label TEXT NOT NULL,
    PRIMARY KEY (person_id, label)
);
"""
TEMP = "\x00"  # starts a label that is about to be worked out (never kept)


class AmbiguousName(ValueError):
    """A bare name several people share, where one person was meant.
    ``people``: [{"id", "name"}] of them, by their labels (not in the message:
    who may be told of each of them is for whoever shows it to decide)."""

    def __init__(self, name: str, people: list[dict]):
        self.name, self.people = name, people
        super().__init__(f"more than one person is called {name}")


def plain_of(row) -> str:
    """A person's name as the family says it (their label without what tells
    them apart from someone of the same name)."""
    return row["plain_name"] or row["name"]


def plain_sql(db, alias: str = "") -> str:
    """SQL for a person's name without what tells them apart (``plain_of``), for
    a query over ``person`` (``alias``: its name in the query); just the name in a
    database from before shared names, opened read-only."""
    dot = f"{alias}." if alias else ""
    have = {r[1] for r in db.execute("PRAGMA table_info(person)")}
    if "plain_name" not in have:
        return f"{dot}name"
    return f"COALESCE(NULLIF({dot}plain_name, ''), {dot}name)"


def holders_of(db, name: str) -> list:
    """The people called ``name`` now (named, not merged away), by id: rows with
    ``id``, ``name`` (the label), ``name_key`` and ``plain_name``."""
    from .store import name_key
    key = name_key(name)
    if not key:
        return []
    if plain_sql(db) == "name":  # a database from before shared names
        return db.execute("""SELECT id, name, name_key, '' AS plain_name FROM person
                             WHERE name_key = ? AND merged_into IS NULL""", (key,)).fetchall()
    rows = db.execute("""SELECT id, name, name_key, plain_name FROM person
                         WHERE name <> '' AND merged_into IS NULL
                         AND (plain_name <> '' OR name_key = ?)""", (key,)).fetchall()
    return sorted((r for r in rows if name_key(plain_of(r)) == key), key=lambda r: r["id"])


class LabelsMixin:
    """The shared-names part of FaceStore: ``self`` is the store."""

    def _holders(self, db, name: str) -> list:
        return holders_of(db, name)

    def holders(self, name: str) -> list[dict]:
        """Everyone called ``name`` now: [{"id", "name" (their label), "born"}], by id."""
        with self.connect() as db:
            return [{"id": r["id"], "name": r["name"],
                     "born": self._info(db, r["id"])["born"]} for r in self._holders(db, name)]

    def several(self, name: str) -> list[dict]:
        """The people a bare name could mean when it means nobody in particular:
        [{"id", "name"}] of everyone called ``name``, when they are more than one
        and none of them (nor anyone merged away) has it as their label. Else []."""
        from .store import name_key
        with self.connect() as db:
            if db.execute("SELECT 1 FROM person WHERE name_key = ? AND name_key <> ''",
                          (name_key(name),)).fetchone():
                return []
            called = self._holders(db, name)
        return [{"id": r["id"], "name": r["name"]} for r in called] if len(called) > 1 else []

    def plain_names(self) -> dict[int, str]:
        """{person id: their name without what tells them apart}, only for the
        people whose label is more than their name."""
        with self.connect() as db:
            if plain_sql(db) == "name":  # an older database opened read-only
                return {}
            return {r["id"]: r["plain_name"] for r in db.execute(
                "SELECT id, plain_name FROM person WHERE plain_name <> '' AND name <> ''")}

    def _relabel(self, db) -> dict[int, tuple[str, str]]:
        """Work out again the label of everyone who shares a name (see the module
        docstring). Returns {person id: (label before, label now)} for the labels
        that changed; a label that was only a placeholder reads '' before."""
        from .store import name_key
        rows = db.execute("""SELECT id, name, name_key, plain_name FROM person
                             WHERE plain_name <> '' AND name <> ''
                             AND merged_into IS NULL""").fetchall()
        if not rows:
            return {}
        groups: dict[str, dict[int, dict]] = {}
        for r in rows:
            groups.setdefault(name_key(r["plain_name"]), {})[r["id"]] = dict(r)
        for key, group in groups.items():
            bare = db.execute("""SELECT id, name, name_key, plain_name FROM person
                                 WHERE name_key = ? AND plain_name = '' AND name <> ''
                                 AND merged_into IS NULL""", (key,)).fetchone()
            if bare is not None:
                group[bare["id"]] = dict(bare)
        mine = {pid for group in groups.values() for pid in group}
        taken = {r["name_key"] for r in db.execute("SELECT id, name_key FROM person "
                                                   "WHERE name_key <> ''")
                 if r["id"] not in mine}
        wanted: dict[int, str] = {}
        for key, group in groups.items():
            ids = sorted(group)
            years = {pid: (self._info(db, pid)["born"] or "")[:4] for pid in ids}
            # (A name merged into someone else still means them: the one person
            # called that now is then not the only one it could mean.)
            alone = len(ids) == 1 and key not in taken
            for place, pid in enumerate(ids, 1):
                plain = plain_of(group[pid])
                year = years[pid]
                label = by_place = f"{plain} ({place})"
                if alone:
                    label = plain
                elif year and sum(y == year for y in years.values()) == 1:
                    label = f"{plain} (b. {year})"
                    if len(label) > NAME_MAX:  # no room for the year
                        label = by_place
                n = 1
                base = label
                while name_key(label) in taken:  # someone else's name already
                    n += 1
                    label = f"{base} ({n})"
                if label != plain and len(label) > NAME_MAX:
                    raise ValueError(
                        "that name is too long for more than one person to have "
                        f"({NAME_MAX - len(label) + len(plain)} letters at most)")
                taken.add(name_key(label))
                wanted[pid] = label
        changed = {}
        people = {pid: row for group in groups.values() for pid, row in group.items()}
        moving = [pid for pid in wanted if wanted[pid] != people[pid]["name"]]
        for pid in moving:  # out of each other's way first (names are unique)
            db.execute("UPDATE person SET name_key = ? WHERE id = ?", (f"{TEMP}{pid}", pid))
        for pid, label in wanted.items():
            row = people[pid]
            plain = plain_of(row)
            keep = "" if label == plain else plain
            if pid in moving:
                old = "" if row["name"].startswith(TEMP) else row["name"]
                # (The bare name too: once they are renamed nothing else says
                # that what was written with it was theirs.)
                if old:
                    db.execute("INSERT OR IGNORE INTO person_label (person_id, label) "
                               "VALUES (?, ?)", (pid, old))
                db.execute("UPDATE person SET name = ?, name_key = ?, plain_name = ? WHERE id = ?",
                           (label, name_key(label), keep, pid))
                changed[pid] = (old, label)
            elif keep != row["plain_name"]:
                db.execute("UPDATE person SET plain_name = ? WHERE id = ?", (keep, pid))
        return changed

    def new_person(self, name: str, user: str, born: str = "",
                   born_approx: bool = False) -> tuple[int, str]:
        """A new person called ``name``, whoever else is: "someone else called
        Oscar Calloway". ``born`` (a year, month or day), when given, is their birth
        date, which is what tells two people of one name apart; ``born_approx``
        says it is a guess ("about 1920"). Returns (id, batch); ``undo(batch)``
        takes the person away again."""
        from .family import clean_date
        from .store import name_key
        name = " ".join((name or "").split())
        if not name:
            raise ValueError("a person needs a name")
        born = clean_date(born)
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            alias = db.execute("""SELECT merged_into FROM person WHERE name_key = ?
                                  AND merged_into IS NOT NULL""", (name_key(name),)).fetchone()
            if alias is not None:  # the name still means whom it was merged into
                raise ValueError(f"{name} was merged into someone else; "
                                 "undo that merge to use the name again")
            now = time.time()
            pid = db.execute("""INSERT INTO person (name, name_key, hidden, created_at, created_by)
                                VALUES ('', '', 1, ?, ?)""", (now, user)).lastrowid
            self._call(db, pid, name)
            db.execute("UPDATE person SET hidden = 0 WHERE id = ?", (pid,))
            # Details of their own from the start, the birth date or none yet: a
            # person with no face is found by having details (`related_ids`).
            db.execute("INSERT INTO person_info (person_id, born, born_approx, updated_by, "
                       "updated_at) VALUES (?, ?, ?, ?, ?)",
                       (pid, born, int(bool(born and born_approx)), user, now))
            self._log(db, batch, "person_info", pid, None, user)
            self._relabel(db)
            row = db.execute("SELECT name, plain_name FROM person WHERE id = ?", (pid,)).fetchone()
            # (Before: unnamed and hidden, so Undo leaves no trace of them.)
            db.execute("""INSERT INTO person_history (batch, person_id, old_name, new_name,
                          new_plain, old_hidden, new_hidden, old_merged_into, new_merged_into,
                          username, created_at) VALUES (?, ?, '', ?, ?, 1, 0, NULL, NULL, ?, ?)""",
                       (batch, pid, row["name"], row["plain_name"] or None, user, now))
        return pid, batch

    def _call(self, db, person_id: int, name: str) -> None:
        """Call this person ``name`` (the caller runs ``_relabel`` afterwards):
        their own label where nobody else has the name, else one more of that name."""
        from .store import name_key
        key = name_key(name)
        if not name:
            db.execute("UPDATE person SET name = '', name_key = '', plain_name = '' WHERE id = ?",
                       (person_id,))
            return
        others = [r for r in self._holders(db, name) if r["id"] != person_id]
        free = db.execute("SELECT 1 FROM person WHERE name_key = ? AND id <> ?",
                          (key, person_id)).fetchone() is None
        if not others and free:
            db.execute("UPDATE person SET name = ?, name_key = ?, plain_name = '' WHERE id = ?",
                       (name, key, person_id))
            return
        for r in others:  # each of them is one of several now
            if not r["plain_name"]:
                db.execute("UPDATE person SET plain_name = ? WHERE id = ?", (r["name"], r["id"]))
        temp = f"{TEMP}{person_id}"
        db.execute("UPDATE person SET name = ?, name_key = ?, plain_name = ? WHERE id = ?",
                   (temp, temp, name, person_id))
