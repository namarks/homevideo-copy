"""What people changed lately, one entry per change, for the site's "Recent changes".

Every change a person makes to faces, people or the family tree is already kept
as history rows sharing a ``batch`` (``face_history``, ``person_history``,
``edit_history``), which is what Undo takes back. This reads those rows the other
way round: newest batches first, each with who made it, when, whether it was
undone, and what it did in words the site can show. Nothing here writes.
"""
from __future__ import annotations

import json

from .family import TREE_TABLES

DETAIL_WORDS = {
    "kind": "kind", "sex": "sex", "full_name": "full name", "given_name": "first name",
    "middle_name": "middle name", "surname": "last name", "nickname": "nickname",
    "birth_name": "birth name", "other_names": "other names", "born": "birth date",
    "born_approx": "birth date", "died": "date of death", "died_approx": "date of death",
    "notes": "notes",
}


def _list(words: list[str], limit: int = 3) -> str:
    """"a", "a and b", "a, b and c", "a, b, c and 2 more"."""
    words = list(dict.fromkeys(w for w in words if w))
    if len(words) > limit:
        words = words[:limit] + [f"{len(words) - limit} more"]
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def _faces(n: int) -> str:
    return "1 face" if n == 1 else f"{n} faces"


class ChangesMixin:
    """``FaceStore.changes``: the history tables as a list of changes."""

    def changes(self, users: list[str] | None = None, limit: int = 60,
                before: float | None = None, tie: str | None = None) -> list[dict]:
        """The newest change batches (made by ``users`` when given, before
        ``before``), newest first, and by ``batch`` among those of one moment. Each:
        ``batch``, ``user``, ``at``, ``undone``, ``what`` (a sentence), ``people``
        (names it is about), ``paths`` (the pictures or videos its faces sit on,
        all of them: who may be told of the change is decided by them)
        and ``tree`` (it changed the tree). With ``tie``, the batches made at
        ``before`` itself that come after that batch are listed too: so the next
        page can start right after the last change of this one."""
        if users is not None and not users:
            return []
        who = "" if users is None else f" AND username IN ({','.join('?' * len(users))})"
        args: list = list(users or [])
        when, having, last = "", "", []
        if before is not None and tie is not None:
            when = " AND created_at <= ?"
            having = " HAVING MIN(at) < ? OR (MIN(at) = ? AND batch > ?)"
            last = [before, before, tie]
        elif before is not None:
            when = " AND created_at < ?"
        if before is not None:
            args.append(before)
        tables = ("face_history", "person_history", "edit_history")
        with self.connect() as db:
            have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            parts = [f"""SELECT batch, username, MIN(created_at) AS at,
                                MIN(undone_at IS NOT NULL) AS undone
                         FROM {t} WHERE 1 = 1{who}{when} GROUP BY batch"""
                     for t in tables if t in have]
            if not parts:
                return []
            rows = db.execute(
                f"""SELECT batch, MIN(username) AS username, MIN(at) AS at, MIN(undone) AS undone
                    FROM ({' UNION ALL '.join(parts)}) GROUP BY batch{having}
                    ORDER BY at DESC, batch LIMIT ?""",
                args * len(parts) + last + [max(1, min(int(limit), 500))]).fetchall()
            out = []
            for row in rows:
                entry = {"batch": row["batch"], "user": row["username"], "at": row["at"],
                         "undone": bool(row["undone"]), "people": [], "paths": [], "tree": False}
                gone: list[str] = []  # people this took off the site, named last
                said = []
                if "face_history" in have:
                    said += self._face_words(db, entry)
                if "person_history" in have:
                    said += self._person_words(db, entry, gone)
                if "edit_history" in have:
                    said += self._edit_words(db, entry, gone)
                entry["what"] = "; ".join(said) or "A change"
                entry["people"] = list(dict.fromkeys(p for p in [*entry["people"], *gone] if p))
                out.append(entry)
        return out

    def change_times(self, users: list[str], since: float, until: float) -> dict[str, list[float]]:
        """When each of these logins named, moved or removed faces, or renamed or
        merged people, between two moments (neither included): login -> times,
        oldest first. (Not a person's details or the tree: those change no
        video's People.)"""
        out: dict[str, set[float]] = {}
        if not users:
            return {}
        marks = ",".join("?" * len(users))
        with self.connect() as db:
            have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            for t in ("face_history", "person_history"):
                if t not in have:
                    continue
                for user, at in db.execute(
                        f"SELECT DISTINCT username, created_at FROM {t}"
                        f" WHERE username IN ({marks}) AND created_at > ? AND created_at < ?",
                        [*users, since, until]):
                    out.setdefault(user, set()).add(at)
        return {user: sorted(times) for user, times in out.items()}

    def _name(self, db, person_id) -> str:
        """The name a person goes by now (after merges); "" for nobody or unnamed."""
        if person_id is None:
            return ""
        row = db.execute("SELECT name FROM person WHERE id = ?",
                         (self._survivor(db, person_id),)).fetchone()
        return (row and row["name"]) or ""

    def _once_named(self, db, person_id) -> str:
        """What someone was called who has no name any more, because they were
        taken off the site with their family links (``FamilyMixin.detach``)."""
        row = db.execute("""SELECT old_name FROM person_history WHERE person_id = ?
                            AND new_name = '' AND old_name <> '' AND undone_at IS NULL
                            ORDER BY id DESC LIMIT 1""", (person_id,)).fetchone()
        return row["old_name"] if row else ""

    def _face_words(self, db, entry: dict) -> list[str]:
        # (Also those deleted for good since, which nobody can see.)
        entry["paths"] = [r[0] for r in db.execute(
            """SELECT DISTINCT m.path FROM face_history h JOIN face f ON f.id = h.face_id
               JOIN media m ON m.id = f.media_id WHERE h.batch = ? ORDER BY m.path""",
            (entry["batch"],))]
        rows = db.execute(
            """SELECT old_person_id, new_person_id, old_source, new_source, COUNT(*) AS n
               FROM face_history WHERE batch = ? AND reason IS NOT 'gone'
               GROUP BY old_person_id, new_person_id, old_source IS NULL, new_source = 'removed'
               ORDER BY n DESC""", (entry["batch"],)).fetchall()
        said = []
        for r in rows:
            old, new = self._name(db, r["old_person_id"]), self._name(db, r["new_person_id"])
            n = _faces(r["n"])
            entry["people"] += [new, old]
            if r["new_source"] == "removed":
                said.append(f"Removed {n}" + (f" of {old}" if old else ""))
            elif r["old_source"] is None:
                said.append(f"Drew {n}" + (f" and named {'it' if r['n'] == 1 else 'them'} {new}" if new else ""))
            elif new and old and new != old:
                said.append(f"Moved {n} from {old} to {new}")
            elif new and not old:
                said.append(f"Named {n} {new}")
            elif old and not new:
                said.append(f"Said {n} {'is' if r['n'] == 1 else 'are'} not {old}")
            elif new:
                said.append(f"Confirmed {n} of {new}")
            else:
                said.append(f"Changed {n}")
        return said

    def _person_words(self, db, entry: dict, gone: list[str]) -> list[str]:
        said = []
        for r in db.execute("SELECT * FROM person_history WHERE batch = ? ORDER BY id",
                            (entry["batch"],)):
            old, new = r["old_name"] or "", r["new_name"] or ""
            if r["new_merged_into"] is not None and r["old_merged_into"] is None:
                into = self._name(db, r["new_merged_into"])
                entry["people"] += [into]
                said.append(f"Merged {old or 'an unnamed group'} into {into or 'someone'}")
            elif old and not new:
                gone.append(old)
                said.append(f"Took {old} off the site (nothing else used the name)")
            elif old != new:
                entry["people"] += [new]
                if old:
                    said.append(f"Renamed {old} to {new}")
                else:
                    said.append(f"Added {new}")
            elif (r["old_hidden"] or 0) != (r["new_hidden"] or 0):
                group = new or "an unnamed group"
                said.append(f"Said {group} is not family" if r["new_hidden"]
                            else f"Brought {group} back")
                entry["people"] += [new]
        # (A new person made while naming a face is said by the face line already.)
        if len(said) > 3:
            said = said[:3] + [f"{len(said) - 3} more people changed"]
        return said

    def _edit_words(self, db, entry: dict, gone: list[str]) -> list[str]:
        rows = db.execute("SELECT * FROM edit_history WHERE batch = ? ORDER BY id",
                          (entry["batch"],)).fetchall()
        said, tree_people = [], []
        left: set = set()  # who left a family (None: something else changed)
        pictures: dict[str, bool] = {}  # whose picture changed: chosen (or cleared)
        for r in rows:
            before = json.loads(r["before"]) if r["before"] else None
            after = json.loads(r["after"]) if r["after"] else None
            if r["tbl"] == "person_info":
                if after is None and before and self._name(db, r["row_id"]) == "":
                    continue  # their details went with them (said by the name)
                name = self._name(db, r["row_id"])
                # (No row yet, an empty value and the default all mean "nothing said".)
                was = {k: (before or {}).get(k) or "" for k in DETAIL_WORDS}
                now = {k: (after or {}).get(k) or "" for k in DETAIL_WORDS}
                was["kind"], now["kind"] = was["kind"] or "person", now["kind"] or "person"
                fields = [DETAIL_WORDS[k] for k in DETAIL_WORDS if k != "kind" and was[k] != now[k]]
                who = name or "someone"
                entry["people"] += [name]
                if was["kind"] != now["kind"]:
                    said.append(f"Said {who} is not family" if now["kind"] == "friend"
                                else f"Said {who} is a pet" if now["kind"] == "pet"
                                else f"Offered {who} for the tree again" if was["kind"] == "friend"
                                else f"Said {who} is a person, not a pet")
                if fields:
                    said.append(f"Changed the {_list(fields)} of {who}")
            elif r["tbl"] == "person_portrait":
                name = self._name(db, r["row_id"]) or "someone"
                entry["people"] += [name]
                faces = [x["face_id"] for x in (before, after) if x]
                # Who may be told of it goes by the pictures those faces are on.
                entry["paths"] = sorted(set(entry["paths"]) | {m[0] for m in db.execute(
                    f"""SELECT m.path FROM face f JOIN media m ON m.id = f.media_id
                        WHERE f.id IN ({','.join('?' * len(faces))})""", faces)})
                # (One change may also clear choices made for people merged into them.)
                pictures[name] = pictures.get(name, False) or bool(after)
            elif r["tbl"] in TREE_TABLES:
                row = after or before or {}
                family = row.get("family_id") if r["tbl"] == "family_member" else r["row_id"]
                first = [row.get("person_id")] if r["tbl"] == "family_member" else []
                for pid in first + [m[0] for m in db.execute(
                        """SELECT person_id FROM family_member WHERE family_id = ?
                           AND COALESCE(created_at, 0) <= ? AND (removed_at IS NULL OR removed_at >= ?)""",
                        (family, r["created_at"], entry["at"] - 1))]:
                    name = self._name(db, pid)
                    if not name and (name := self._once_named(db, pid)):
                        gone.append(name)
                    tree_people.append(name)
                if first:
                    left.add(self._survivor(db, first[0])
                             if before and after and not before["removed_at"] and after["removed_at"]
                             else None)
                else:
                    left.add(None)
        said += [f"Chose a new picture for {name}" if chosen
                 else f"Let the site pick {name}'s picture again" for name, chosen in pictures.items()]
        if left:
            entry["tree"] = True
            entry["people"] += [p for p in tree_people if p not in gone]
            tree_people = list(dict.fromkeys(p for p in tree_people if p))
            if len(left) == 1 and None not in left and len(tree_people) > 1:
                # Links taken off one person: say whose, and whom they were linked to.
                said.insert(0, f"Took {tree_people[0]} off {_list(tree_people[1:])} "
                               "in the family tree")
            else:
                names = _list(tree_people)
                said.append("Changed the family tree" + (f": {names}" if names else ""))
        return said
