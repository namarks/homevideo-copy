"""Where a tape's videos start and end: asking for another cut (made by the daily job,
homevideo.recut), and what the site keeps by video once it has happened.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

import math
import threading

from ...recut import plan
from ..library import check_edit, scene_id
from ..photos import probe
from ..store import name_key
from .base import whole_truth

SAME = 0.2  # seconds: a moment this near to where a video is cut already is that cut
SHORTEST = 0.99  # a second, as the page has it, less what rounding takes
LEAST, SLIVER = 0.75, 0.1  # ...and once the cuts are where the job puts them (homevideo.recut)
COPIED = ("description", "location", "area", "gps", "date", "date_approximate", "occasions")


def ends(scene: dict) -> tuple[float, float]:
    """Where on the tape a video starts and ends."""
    first, last = scene["_on_tape"][0], scene["_on_tape"][-1]
    return first[0], last[0] + last[1]


def padding(pieces: list, length: float | None) -> float:
    """How much longer than its picture each clip of a joined file runs, by the length of
    the whole file (as tapetime.js and recut.face_rules have it)."""
    each = (length - sum(n for _, n in pieces)) / len(pieces) if length and pieces else 0.0
    return each if abs(each) < 0.5 else 0.0


def to_tape(pieces: list, t: float, pad: float = 0.0) -> float:
    """A moment of a video as one of the tape (its ``_on_tape`` pieces: tapetime.js)."""
    for start, length in pieces:
        if t < length + pad:
            return start + min(max(t, 0.0), length - 0.001)  # (after its picture: still this clip)
        t -= length + pad
    return pieces[-1][0] + pieces[-1][1]


def to_video(pieces: list, at: float, pad: float = 0.0) -> float | None:
    """A moment of the tape in a video, None when it isn't in it."""
    before = 0.0
    for start, length in pieces:
        if start <= at < start + length:
            return before + at - start
        before += length + pad
    return None


def same_rule(tape: str, a: int, b: int, rules: dict) -> bool:
    """Whether the same logins may see both videos: footage never goes from one to the
    other otherwise (``rules``: `Store.visibility`)."""
    one, two = (rules.get(f"scene:{scene_id(tape, n)}") for n in (a, b))
    says = lambda r: (r["level"], sorted(r["logins"] or [])) if r else ("family", [])
    return says(one) == says(two)


def to_make(store) -> list[dict]:
    """For the daily job (`export-clip-moves`): the waiting changes, but none that would
    take footage to a video other people see (the rules may have changed since)."""
    rules = store.visibility()
    return [{k: r[k] for k in ("id", "kind", "tape", "scene", "other", "at", "side", "title",
                               "blank", "username")} for r in store.recuts()
            if r["kind"] == "split" or same_rule(r["tape"], r["scene"], r["other"], rules)]


class Recuts:
    """Changes to where videos start and end."""

    _recut_lock = threading.RLock()

    def layout(self, tape: str) -> dict[int, list]:
        """{scene number: its pieces of the tape}, for every video of a tape."""
        return {s["scene"]: s["_on_tape"] for s in self.library.scenes.values() if s["tape"] == tape}

    def lengths(self, tape: str, numbers) -> dict[int, float]:
        """How long the files of these videos of a tape run, of those that can be read."""
        files = {n: self.library.scenes[scene_id(tape, n)]["_video"] for n in numbers}
        return {n: s for n, s in ((n, probe(f).get("secs")) for n, f in files.items()) if s}

    def recuts(self) -> list[dict]:
        """Changes still waiting. One is done once the tape's videos are cut that way (or
        a video of it is gone): what the site keeps then follows its footage, and does so
        again when a cut is put back (``move-clips --undo``)."""
        with self._recut_lock:
            waiting: list[dict] = []
            pending, tapes = self.store.recuts(), self.store.cut_tapes()
            if tapes:
                self.library.refresh()
            # (Taken back while the job was making it: it is there, so it has happened.)
            pending += [r for r in self.store.undone_splits()
                        if scene_id(r["tape"], r["other"]) in self.library.scenes]
            for tape, (was, lengths) in tapes.items():
                mine = [r for r in pending if r["tape"] == tape]
                now = self.layout(tape)
                if not now:  # (the tape isn't there at all just now: nothing is known)
                    waiting += mine
                    continue
                done = [r["id"] for r in mine if self._happened(r, now)]
                happened = self.store.recuts_applied(done) if done else []
                for r in happened:
                    self._tell_part(r)
                if was != now:
                    new = {n: v for n, v in lengths.items() if was.get(n) == now.get(n)} | self.lengths(
                        tape, [n for n in now if was.get(n) != now[n]])
                    self._carry_words(tape, was, now, lengths, new)
                    self._carry_names(tape, was, now)
                    self.store.set_cut_tape(tape, now, new)
                waiting += [r for r in mine if r["id"] not in done]
        rules = self.store.visibility() if waiting else {}
        return [{**{k: r[k] for k in ("id", "tape", "kind", "scene", "other", "at", "side", "title",
                                      "blank", "username", "created_at")},
                 "held": r["kind"] == "edge" and not same_rule(r["tape"], r["scene"], r["other"], rules)}
                for r in sorted(waiting, key=lambda r: r["id"])]

    @staticmethod
    def _happened(r: dict, now: dict[int, list]) -> bool:
        if r["scene"] not in now:
            return True
        if r["kind"] == "split":
            return r["other"] in now
        if r["other"] not in now:
            return True
        end, start = sum(now[r["scene"]][-1]), now[r["other"]][0][0]
        return end - SAME < r["at"] < start + SAME

    def visible_recuts(self, recuts: list[dict] | None = None) -> list[dict]:
        """Waiting changes to videos this login may see (both of them)."""
        return [r for r in (self.recuts() if recuts is None else recuts)
                if self.scene_visible(scene_id(r["tape"], r["scene"]))
                and self.scene_visible(scene_id(r["tape"], r["other"]))]

    # ---- asking ------------------------------------------------------------------

    def recut(self, scene: dict, data: dict, user: str) -> list[dict]:
        """``start`` and/or ``end``: where the video should start and end, in seconds on
        the tape. What it gives up goes to the video beside it, or with ``leave_start`` /
        ``leave_end`` into no video; what it gains is taken from the one beside it.
        ``split`` (with ``title``): the part from that moment on becomes a video of its own.
        Happens at the daily job. Answers the changes as kept, ValueError with why not."""
        def moment(key):
            if data.get(key) is None:
                return None
            if isinstance(data[key], bool) or not isinstance(data[key], (int, float)) \
                    or not math.isfinite(data[key]):
                raise ValueError(f"{key} is a number of seconds")
            return round(float(data[key]), 3)
        start, end, split = moment("start"), moment("end"), moment("split")
        with self._recut_lock:
            pending = self.recuts()
            tape, number = scene["tape"], scene["scene"]
            if any(m["tape"] == tape for m in self.clip_moves()):
                raise ValueError("a clip of this tape is waiting to move to the video beside it: "
                                 "undo that first, or wait for the daily update")
            used, whole = self.library.cut_from(tape)
            if not whole:
                raise ValueError("this video was not cut from a tape, so its start and end can't be changed")
            begins, stops = ends(scene)
            new = max([used, *(r["other"] for r in self.store.recuts(False) if r["tape"] == tape),
                       *self._numbers_kept(tape)]) + 1
            items = []
            if split is not None:
                if start is not None or end is not None:
                    raise ValueError("one thing at a time: move the start or end, or split")
                title = check_edit("title", data.get("title")) or f"{self.shown(scene)['title']}, part 2"
                if not begins + SHORTEST <= split <= stops - SHORTEST:
                    raise ValueError("each part has to be at least a second long")
                items.append({"kind": "split", "scene": number, "other": new, "at": split,
                              "side": "after", "title": title})
            for side, at, now in (("before", start, begins), ("after", end, stops)):
                if at is None or abs(at - now) <= SAME:
                    continue
                gives = at > now if side == "before" else at < now
                if gives and data.get("leave_start" if side == "before" else "leave_end"):
                    items.append({"kind": "split", "scene": number, "other": new, "at": at,
                                  "side": side, "blank": True})
                    new += 1
                    continue
                beside = self.beside(scene, side)
                if beside is None:
                    raise ValueError(f"there is no video right {side} this one on the tape that could "
                                     + ("take that part" if gives else "give it more"))
                if not same_rule(tape, number, beside["scene"], self.store.visibility()):
                    raise ValueError(f"the video {side} this one is not shared with the same people, "
                                     "so nothing can go from one to the other")
                pair = (beside, scene) if side == "before" else (scene, beside)
                items.append({"kind": "edge", "scene": pair[0]["scene"], "other": pair[1]["scene"],
                              "at": at})
            if not items:
                raise ValueError("that is where it starts and ends already")
            layout = self.layout(tape)
            if any(all(to_video(p, i["at"]) is None for p in layout.values()) for i in items):
                raise ValueError("that moment of the tape is in none of its videos (a stray piece that "
                                 "was left out)")
            taken = {s for r in pending if r["tape"] == tape for s in self._sides(r)}
            if any(s in taken for i in items for s in self._sides(i)):
                raise ValueError("a change there is waiting for the daily update already: undo that first")
            # Each by itself, on the videos as they are, and all together: a video has two ends,
            # so any of them can then be made whichever of the others are taken back.
            for i in items:
                self._check_plan(tape, [i], items)
            self._check_plan(tape, [r for r in pending if r["tape"] == tape] + items, items)
            lengths = self.store.cut_tapes().get(tape, ({}, {}))[1] | self.lengths(
                tape, {n for i in items for n in (i["scene"], i["other"]) if n in layout})
            made = self.store.add_recuts(tape, items, layout, lengths, user)
            return [r for r in self.recuts() if r["id"] in made]

    @staticmethod
    def _sides(r: dict) -> list[tuple[int, str]]:
        """Which ends of which videos a change is about: one change each at a time."""
        if r["kind"] == "edge":
            return [(r["scene"], "after"), (r["other"], "before")]
        return [(r["scene"], r.get("side") or "after")]

    def beside(self, scene: dict, side: str) -> dict | None:
        """The video right before (after) this one on the tape, if this login may see it."""
        for _, s in self.visible_scenes():
            if s["tape"] == scene["tape"] and (
                    s["last_clip"] + 1 == scene["first_clip"] if side == "before"
                    else s["first_clip"] - 1 == scene["last_clip"]):
                return s
        return None

    def _check_plan(self, tape: str, changes: list[dict], new: list[dict]) -> None:
        """Whether the daily job could make these changes one after the other, asked of what
        it goes by itself (homevideo.recut's ``plan``, which writes nothing). Only a ``new``
        one that can't be made is an error."""
        manifest = self.library.manifest(tape)
        doc = {"events": [{**e, "scene": e["event"]} for e in manifest.get("events") or []]}
        for r in changes:
            said, planned = plan(doc, manifest, r, shortest=LEAST, sliver=SLIVER)
            if planned:
                doc, manifest = planned["doc"], planned["manifest"]
            elif r in new:
                raise ValueError("that is how it is cut already" if said == "done" else said)

    def _numbers_kept(self, tape: str) -> list[int]:
        """Scene numbers of a tape that something here is kept by, gone ones too."""
        store = self.store
        ids = [*store.current_edits(), *store.comments(),
               *(item[6:] for item in [*store.visibility(), *store.item_words()]
                 if item.startswith("scene:"))]
        return [int(n) for t, _, n in (str(sid).rpartition(":") for sid in ids)
                if t == tape and n.isdigit()]

    # ---- afterwards ---------------------------------------------------------------

    def _carry_words(self, tape: str, was: dict[int, list], now: dict[int, list],
                     lengths: dict[int, float], new_lengths: dict[int, float]) -> None:
        """What was said and is found by the second goes where its footage went."""
        pad = {n: padding(p, lengths.get(n)) for n, p in was.items()}
        new_pad = {n: padding(p, new_lengths.get(n)) for n, p in now.items()}
        words = self.store.item_words()
        key = lambda n: f"scene:{scene_id(tape, n)}"
        changed = [n for n in {**was, **now} if was.get(n) != now.get(n)]
        old = {n: [r[:3] for r in words.get(key(n), [])] for n in changed}
        new: dict[int, list] = {n: [] for n in changed}
        for n, rows in old.items():
            for kind, at, text in rows:
                to, t = n, at
                if at is not None and was.get(n):
                    on_tape = to_tape(was[n], at, pad[n])
                    for m in [n, *(m for m in changed if m != n)]:
                        there = to_video(now.get(m) or [], on_tape, new_pad.get(m, 0.0))
                        if there is not None:
                            to, t = m, round(there, 2)
                            break
                new[to].append((kind, t, text))
        for n in changed:
            for kind in {r[0] for r in [*old[n], *new[n]]}:
                rows = sorted(((t, text) for k, t, text in new[n] if k == kind),
                              key=lambda r: r[0] if r[0] is not None else -1.0)
                if rows != [(t, text) for k, t, text in old[n] if k == kind]:
                    self.store.set_item_words(key(n), kind, rows)

    @whole_truth
    def _tell_part(self, r: dict) -> None:
        """A cut has happened: a part that is a video of its own now says what the family
        had said of the whole."""
        one, two = (self.library.scenes.get(scene_id(r["tape"], r[k])) for k in ("scene", "other"))
        if not one or not two:
            return
        if r["kind"] == "split" and not r["blank"]:
            edits = self.store.scene_edits(one["id"])
            told = {k: edits[k] for k in COPIED if k in edits}
            if told:
                self.add_edits(two, told, r["username"])
            if "people" in edits:  # (also when nobody is left: the tape's own names were wrong)
                # (As kept, not as shown: two people merged since read as one, but may be two again.)
                given, names = self.given(one["id"]), edits["people"]
                ids = edits.get("people_ids") or [None] * len(names)
                typed = [(p, i) for p, i in zip(names, ids)
                         if name_key((self.named([p], [i]) or [p])[0]) not in given]
                self.set_people(two["id"], two, [p for p, _ in typed], r["username"],
                                ids=[i for _, i in typed])

    def _carry_names(self, tape: str, was: dict[int, list], now: dict[int, list]) -> None:
        """Names given by faces go with the faces, to every video that got footage of another."""
        user = [r["username"] for r in self.store.recuts(False) if r["tape"] == tape][-1]
        self.names_follow([
            (scene_id(tape, a), scene_id(tape, b)) for a in was for b in now if a != b
            and any(min(x + n, y + m) - max(x, y) > SAME for x, n in was[a] for y, m in now[b])], user)
