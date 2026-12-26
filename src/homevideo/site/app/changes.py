"""Recent changes (who changed what, with what to send to undo it) and reported
problems.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

import bisect
import heapq
import itertools
from urllib.parse import parse_qs, unquote

from ...faces.store import name_key as face_key
from ..store import name_key


class Changes:
    """Recent changes and reported problems."""

    # ---- recent changes ------------------------------------------------------

    EDIT_WORDS = {"title": "title", "description": "description", "location": "place",
                  "area": "area", "gps": "spot on the map", "date": "date",
                  "date_approximate": "date", "people": "people", "occasions": "occasions"}

    @staticmethod
    def changes_cursor(text: str) -> tuple:
        """Where a page of Recent changes starts, from ``before=``: the ``next`` of
        the page above it ("<time>:f:<batch>" after a faces change,
        "<time>:e:<edit id>" after a change to a video), or a time alone
        (everything older). ValueError for anything else."""
        at, _, rest = str(text).partition(":")
        when = float(at)
        if when != when:
            raise ValueError("not a time")
        if not rest:
            return (when, "", None)
        kind, _, tie = rest.partition(":")
        if kind == "f" and tie:
            return (when, "f", tie)
        if kind == "e":
            return (when, "e", int(tie))
        raise ValueError("not a place in the list")

    def changes(self, user: dict, login: str | None = None, limit: int = 60,
                before: tuple | float | None = None) -> dict:
        """What was changed lately, newest first: an editor's own changes, or (for
        admins) everyone's, or one login's. Each change says who, when, what in a
        sentence, where to look (``scene``, ``person``, ``tree``) and how to take it
        back (``undo``: {batch} for faces, people and the tree, {edits} for a
        video's details; None when it already was). ``more`` says older ones are
        left, and ``next`` is the ``before`` (`changes_cursor`) that lists them.

        What this login may not be shown is passed over, not counted: the history
        is read on, page after page, until the list is full or the history ends."""
        names = {u["username"]: u["display_name"] for u in self.store.users()}
        if not user.get("is_admin"):
            users = [user["username"]]
        elif login:
            users = [login] if login in names else []
        else:
            users = sorted(names)  # (imports and the face engine write history too)
        limit = max(1, min(int(limit), 200))
        if before is not None and not isinstance(before, tuple):
            before = (float(before), "", None)
        both = heapq.merge(self._changes_to_faces(users, before, limit + 1),
                           self._changes_to_videos(users, before, limit + 1),
                           key=lambda c: c["_order"])
        found = list(itertools.islice(both, limit + 1))
        more = len(found) > limit
        out = []
        for c in found[:limit]:
            (at, kind, tie) = c.pop("_order")
            c["by"] = names.get(c["user"]) or c["user"]
            out.append(c)
        answer = {"changes": out, "more": more}
        if more:
            answer["next"] = (f"{-at!r}:f:{tie}" if kind == 0 else f"{-at!r}:e:{-tie}")
        if user.get("is_admin"):
            answer["logins"] = [{"username": u, "name": n} for u, n in sorted(names.items(), key=lambda x: x[1].lower())]
        return answer

    def _changes_to_faces(self, users: list[str], cursor: tuple | None, size: int):
        """The changes to faces, people and the tree that this login may be shown,
        newest first from ``cursor`` on, read ``size`` at a time for as long as
        they are asked for. ``_order`` sorts them among the changes to videos."""
        if self.faces is None:
            return
        before, tie = (None, None) if cursor is None else (
            cursor[0], cursor[2] if cursor[1] == "f" else None)
        seen_photos = None  # (paths of the photos this login may see: made when asked)
        while True:
            rows = self.faces.changes(users, size, before, tie)
            for c in rows:
                where = {}
                by_path = self.scenes_for_paths(c["paths"])
                sids = [sid for v in by_path.values() for sid in v]
                if c["paths"] and not any(self.scene_visible(sid) for sid in sids):
                    # Not on a video this login may see. On a photo it may see, then?
                    if seen_photos is None:
                        seen_photos = {p["path"] for p in self.visible_photos(wait=False)}
                    if not any(p in seen_photos for p in c["paths"] if p not in by_path):
                        continue  # on pictures that are not this login's to see
                people = c["people"]
                if any(self.is_hidden(p) for p in people) or self.out_of_reach(batch=c["batch"]):
                    continue  # about someone this login may not see
                sid = next((sid for sid in sids if self.scene_visible(sid)), None)
                if sid:
                    where["scene"] = sid
                    where["title"] = self.scene_title(self.library.get(sid))
                if people:
                    where["person"] = people[0]
                if c["tree"]:
                    where["tree"] = people[0] if people else ""
                yield {"user": c["user"], "at": c["at"], "what": c["what"], **where,
                       "undo": None if c["undone"] else {"batch": c["batch"]},
                       "undone": c["undone"], "_order": (-c["at"], 0, c["batch"])}
            if len(rows) < size:
                return
            before, tie = rows[-1]["at"], rows[-1]["batch"]

    def _changes_to_videos(self, users: list[str], cursor: tuple | None, size: int):
        """The changes to videos' details that this login may be shown, newest
        first from ``cursor`` on, read ``size`` at a time like `_changes_to_faces`."""
        from ...faces.changes import _list
        before, before_id = None, None
        if cursor is not None:
            # (After a faces change come the videos changed at that same moment, all of them.)
            before, before_id = cursor[0], {"e": cursor[2], "f": 2 ** 63 - 1}.get(cursor[1])
        hiding = bool(self.hidden_ids())
        legacy = self.store.follows_from()
        while True:
            edits = self.store.edit_changes(users, size, before, before_id)
            if hiding:
                # A change to a People list about someone this login may not see is
                # not listed; the rest of what was changed with it is.
                steps = {s["id"]: s for s in self.store.edit_steps([i for c in edits for i in c["ids"]])}
                gone = self.edits_out_of_reach(list(steps))
                for c in edits:
                    if gone.intersection(c["ids"]):
                        c["ids"] = [i for i in c["ids"] if i not in gone]
                        left = {steps[i]["field"] for i in c["ids"]}
                        c["fields"] = [f for f in c["fields"] if f in left]
                        c["undone"] = all(steps[i]["undone"] for i in c["ids"])
            # Naming a face also puts the name on the video's People: one change, said
            # once (`Store.edit_changes` leaves out the edit that followed it). Edits
            # from before they said what they followed can only be told by the time:
            # a People edit made as its login named, moved or renamed faces.
            named = [c for c in edits if c["fields"] == ["people"] and c["head"] <= legacy]
            face_times = {}
            if named and self.faces is not None:
                face_times = self.faces.change_times(
                    sorted({c["user"] for c in named}),
                    min(c["at"] for c in named) - 5, max(c["at"] for c in named) + 5)
            for c in edits:
                if "scenes" in c:  # one answer given to several videos (a tape's town)
                    seen = [sid for sid in c["scenes"] if self.visible_scene(sid) is not None]
                    if len(seen) != len(c["scenes"]):
                        continue  # some of them aren't this login's to see
                    first = self.library.get(seen[0])
                    fields = _list([self.EDIT_WORDS.get(f, f) for f in c["fields"]])
                    tapes = {self.library.get(sid)["tape"] for sid in seen}
                    where = f" on tape {first['tape']}" if len(tapes) == 1 else ""
                    yield {"user": c["user"], "at": c["at"],
                           "what": f"Changed the {fields} of {len(seen)} videos{where}",
                           "scene": seen[0], "title": self.scene_title(first),
                           "undo": None if c["undone"] else {"edits": c["ids"]},
                           "undone": c["undone"], "_order": (-c["at"], 1, -c["head"])}
                    continue
                scene = self.visible_scene(c["scene"])
                if scene is None or not c["ids"]:
                    continue
                if c["fields"] == ["people"] and c["head"] <= legacy:
                    times = face_times.get(c["user"], [])
                    at = bisect.bisect_right(times, c["at"] - 5)
                    if at < len(times) and times[at] < c["at"] + 5:
                        continue
                fields = _list([self.EDIT_WORDS.get(f, f) for f in c["fields"]])
                title = self.scene_title(scene)
                yield {"user": c["user"], "at": c["at"],
                       "what": f"Changed the {fields} of \u201c{title}\u201d",
                       "scene": c["scene"], "title": title,
                       "undo": None if c["undone"] else {"edits": c["ids"]},
                       "undone": c["undone"], "_order": (-c["at"], 1, -c["head"])}
            if len(edits) < size:
                return
            before, before_id = edits[-1]["at"], edits[-1]["head"]

    def reports_out(self) -> list[dict]:
        """Reported problems as this admin is sent them. A report says where its
        writer was (the page's address), and that can be a person, a video or an
        item this admin may not see (a person by a name of theirs or by their id,
        ``pid``): then the address is left out. The words stay
        as written (free text is never searched for names)."""
        rows = self.store.reports()
        hidden = self.hidden_people()
        gone = self.hidden_with_merged()
        acc = self.access()
        for r in rows:
            address = r.get("address") or ""
            if not address:
                continue
            asked = parse_qs(address.lstrip("#?"), keep_blank_values=True)
            plain = unquote(address.replace("+", " "))
            keys = (name_key(plain), face_key(plain))
            if (any(k in key for k in hidden for key in keys)
                or any(v.isascii() and v.isdigit() and int(v) in gone
                       for v in asked.get("pid", []))
                or any(self.visible_scene(v) is None for v in asked.get("scene", []))
                or (acc is not None
                    and (any(not acc.can_see(v) for v in asked.get("item", []))
                         or any(not self.media_visible(v)
                                for v in asked.get("movie", []) + asked.get("show", [])
                                + asked.get("play", []))))):
                r["address"] = ""
        return rows
