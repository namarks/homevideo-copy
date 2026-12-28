"""The video library as a login sees it: search helpers, places, Help label
marks, clip moves, family questions.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

import json
import time
from functools import lru_cache

from ..library import check_edit, scene_id
from ..store import name_key
from .base import whole_truth


class Videos:
    """The videos: what the grid, search and Help label ask."""

    def face_people(self) -> dict[str, list[str]]:
        """{scene id: names on its faces}, so search and the People filter find
        everyone a face names (the face scan, labels and the Help label pages
        name faces without touching the video's People list). From the last
        faces build: the library never waits for one (none yet: {} and one is
        started)."""
        if self.faces is None:
            return {}
        cached = getattr(self, "_family", None)
        if cached is None:
            self._rebuild_family_later()
            return {}
        if (cached[0] is not self.library.scenes or cached[1] != self.faces_version()
            or cached[3] != self._face_changes):
            self._rebuild_family_later()  # newer faces (the scan, the site): next time
        data = cached[2]
        memo = getattr(self, "_face_people", None)
        if memo is not None and memo[0] is data:
            return memo[1]
        out: dict[str, dict[str, str]] = {}
        for f in data["faces"]:
            if f["name"]:
                for sid, _ in f["where"]:
                    out.setdefault(sid, {}).setdefault(name_key(f["name"]), f["name"])
        result = {sid: sorted(names.values()) for sid, names in out.items()}
        self._face_people = (data, result)
        return result

    def deep_search(self, asked: list[str]) -> dict:
        """GET /api/search?q=WORD&q=...: for each word (or phrase) of the search,
        the videos where it was said and the photos that show it
        (homevideo.site.words), with the moment: {"terms": {word as asked: {id:
        {"kind", "at", "text"}}}}, ids as the page knows them ("<tape>:<scene>",
        "photo:<id>"). Only what this login may see."""
        from ..words import search, terms_of
        found = search(self.store.item_words(), terms_of(asked))
        memo: dict[str, bool] = {}
        def ok(item):
            if item not in memo:
                memo[item] = self.key_visible(item)
            return memo[item]
        return {"terms": {term: {(item[6:] if item.startswith("scene:") else item): hit
                                 for item, hit in hits.items() if ok(item)}
                          for term, hits in found.items()}}

    def search_moments(self, asked: list[str], people: list[str], literal: bool = False, look: str = "") -> dict:
        """GET /api/moments?q=WORD&...&with=NAME&...: {"moments": {video id: the moment
        that fits best, by its words and by who is on screen then}}
        (homevideo.site.words.moments). With ``serve --meaning`` also the videos where
        something happens that means about the same, whose moment has "like": how well it fits
        (homevideo.site.words.alike), unless ``literal`` (&literal=1: something is in quotes).
        "written" (when there are any): {"doc:<id>": where its typed text holds the search}
        (homevideo.site.written). And for ``look`` (&look=TEXT: what a picture shows, as it
        was typed), "looks" (when there are any): the photos that look like it, the nearest first.
        Only what this login may see."""
        from ..words import LIKE, alike, moments, terms_of
        hidden = self.hidden_people()
        people = [p for p in dict.fromkeys(people) if not (hidden and hidden.has(p))][:8]
        sightings = {p: self.sightings(p) for p in people} if self.faces is not None else {}

        @lru_cache(1)
        def clips():
            return {p["id"]: p for p in self.visible_photos(wait=False) if p.get("clip")}

        def who(item):
            kind, _, sid = item.partition(":")
            if kind == "photo":
                # (A phone's video is one take, so one shot. Who is on it at a time nobody
                # knows is in that shot, but at no moment of it.)
                clip, some_time = clips().get(int(sid)), [(1e9, 1e9)]
                return clip and ([(0.0, float("inf"))], {
                    p: ([s for s in seen.get(clip["path"], ()) if s] or some_time) if self.photo_shows(clip, p) else []
                    for p, seen in sightings.items()})
            scene = self.visible_scene(sid) if kind == "scene" else None
            if scene is None:
                return None
            # (Shots and stills as they lie in the video, also where ``trim`` left a
            # fragment out: a still of the fragment shows nobody who is in it.)
            shots, at = [], 0.0
            for _, seconds in scene["_on_tape"]:
                shots.append((at, at + seconds))
                at += seconds
            video, stills = str(scene.get("_video") or ""), self.still_paths(scene) if sightings else []
            return shots, {p: [s for s in seen.get(video, ()) if s] + [
                (at, at) for at, still in zip(scene["_in_video"], stills)
                if at is not None and still in seen]
                for p, seen in sightings.items()}
        index, terms = self.store.item_words(), terms_of(asked)
        found = moments(index, terms, who)
        if self.meaning is not None and terms and not literal:
            self.follow_meaning()
            near = self.meaning.near(" ".join(asked), LIKE)
            found |= alike(index, near, self.meaning.key, terms, who) if near else {}
        papers = self.search_written(terms)
        looks = self.search_looks(look, people) if not literal else []
        return {"moments": {(item[6:] if item.startswith("scene:") else item): hit for item, hit in found.items()}} | (
            {"written": papers} if papers else {}) | ({"looks": looks} if looks else {})

    def search_looks(self, look: str, people: list[str]) -> list[str]:
        """The photos this login may see that look like these words, the nearest first
        (homevideo.site.looks): of those with all these people on them, when any are named."""
        from ..looks import MOST, NEAR, SPREAD
        if self.looks is None or not look.strip() or not self.photos_on():
            return []
        near = self.looks.near(look)
        if not near:
            return []
        # (Whom it may see comes first: what is hidden takes no place among the nearest.)
        seen = [{p["id"] for p in self.visible_photos(name, wait=False) if not p.get("clip")} for name in people or [None]]
        there = set.intersection(*seen)
        near = [(i, how) for i, how in near if how >= NEAR and i in there][:MOST]
        return [f"photo:{i}" for i, how in near if how >= near[0][1] - SPREAD]

    def search_written(self, terms: dict[str, str]) -> dict[str, dict]:
        """The documents this login may see whose typed text holds these words."""
        from ..written import facts, written
        if not terms:
            return {}
        docs = {i["key"]: i for i in self.visible_documents()}
        return written(self.texts.of(docs.values()), terms, lambda key: facts(self.item_row(docs[key])))

    def follow_meaning(self, wait: bool = False) -> None:
        """Have the meaning of what happens in the videos at hand, as it is now."""
        index, cached = self.store.item_words(), getattr(self, "_to_mean", None)
        if cached is None or cached[0] is not index:
            cached = self._to_mean = (index, frozenset(
                text for rows in index.values() for kind, at, text, _ in rows if kind == "seen" and at is not None))
        self.meaning.follow(cached[1], wait)

    def sightings(self, name: str) -> dict:
        """FaceStore.sightings of whoever has this name (none: it is only typed), kept
        until a face or a name changes."""
        person = self.person_ids([name])[0]
        if person is None:
            return {}
        version = self.faces_version()
        cached = getattr(self, "_sightings", None)
        if cached is None or cached[0] != version:
            cached = self._sightings = (version, {})
        if person not in cached[1]:
            if len(cached[1]) >= 50:
                cached[1].clear()
            cached[1][person] = self.faces.sightings(person)
        return cached[1][person]

    def aliases_out(self) -> dict[str, str]:
        """What the search knows people as ({"Dad": "Gilbert Calloway"}): the nicknames and
        other names on their pages, and the site's own list (``serve --aliases``), which
        has the last word. As this login is sent them: none that is, or stands for,
        someone it may not see."""
        listed = {name_key(alias) for alias in self.aliases}
        aliases = {**{alias: name for alias, name in self.called().items()
                      if name_key(alias) not in listed}, **self.aliases}
        hidden = self.hidden_people()
        if not hidden:
            return aliases
        return {alias: name for alias, name in aliases.items()
                if not hidden.has(name) and not hidden.has(alias)}

    def called(self) -> dict[str, str]:
        """{what someone is called: their name}, from the nickname, full, birth and other
        names on people's pages. A name two people go by ("Grandma") is nobody's here, and
        one that is also another person's own name is that person's."""
        if self.faces is None:
            return {}
        own = self.people_index()["ids"]  # (not of someone merged away: that is a name of the one they are now)
        # (Read each time: a change of someone's details is not part of faces_version.)
        who: dict[str, dict[str, str]] = {}
        for name, others in self.faces.aliases().items():
            for alias in others:
                who.setdefault(name_key(alias), {})[name] = alias
        return {alias: name for key, names in who.items() if len(names) == 1 and key not in own
                for name, alias in names.items()}

    def tape_area(self, tape: str, area: str, user: str) -> list[dict]:
        """One answer for a tape: give this town or area to every video of the
        tape that says nothing about where it was (no area, no spot, no map
        point; "Blank or noise" ones are left alone). Returns the videos it
        changed, as shown."""
        area = check_edit("area", area)
        if not area:
            raise ValueError("say which town or area")
        def placeless(scene: dict, edits: dict | None) -> bool:
            shown = self.shown(scene, edits)
            if shown["blank"]:  # nothing was filmed: Help label doesn't ask
                return False
            return (not shown.get("area") and not shown.get("gps")
                    and "location" not in shown["edited"])

        edits = self.store.current_edits()
        scenes = {sid: scene for sid, scene in self.visible_scenes() if scene["tape"] == tape}
        todo = {sid: {"area": area} for sid, scene in scenes.items()
                if placeless(scene, edits.get(sid))}
        # Asked again as it writes: a place someone gave meanwhile is not written over.
        done = self.store.add_edits_many(
            todo, user, keep=lambda sid, now: placeless(scenes[sid], now)) if todo else []
        comments = self.store.comments() if done else {}
        out = []
        for sid in done:
            shown = self.shown_out(self.library.get(sid))
            shown["comments"] = comments.get(sid, [])
            out.append(shown)
        return out

    def library_payload(self) -> dict:
        if self.movies_only():  # (`movies_flags` says the rest)
            return {"scenes": [], "aliases": {}, "names": [], "movies_only": True}
        self.library.refresh()
        if self.meaning is not None:
            self.meaning.wake()
        if self.looks is not None and self.photos_on():
            self.looks.wake()
        moves, recuts = self.clip_moves(), self.recuts()  # first: one just made can change People
        edits = self.store.current_edits()
        comments = self.store.comments()
        acc = self.access()
        on_faces = self.face_people()
        adds = acc is not None and self.can_add(acc.user)
        papers = self.visible_documents()
        scenes = []
        for sid, scene in self.visible_scenes():
            shown = self.shown_out(scene, edits.get(sid, {}))
            shown["comments"] = comments.get(sid, [])
            shown["on_faces"] = self.seen(on_faces.get(sid, []))
            if acc and acc.admin:
                shown["visibility"] = acc.rule(f"scene:{sid}")
            scenes.append(shown)
        return {"scenes": scenes, "aliases": self.aliases_out(), "generated_at": time.time(),
                "names": self.name_choices(), "label": self.label_marks(),
                "faces": self.faces is not None, "questions": len(self.questions()),
                "photos": self.photos_on(), "words": bool(self.store.item_words()),
                "meaning": self.meaning is not None,
                "looks": self.looks is not None and self.photos_on(),
                "texts": bool(self.texts.of(papers)),
                "items": bool(papers) or bool(self.visible_recipes()),
                "clip_moves": self.visible_clip_moves(moves),
                "recuts": self.visible_recuts(recuts)} | (
                    {"sharing": self.sharing()} if acc and acc.admin else {}) | (
                    {"circle": self.circle()} if acc and (acc.admin or adds or self.owns_any()) else {}) | (
                    {"adding": self.added.said()} if adds else {}) | (
                    {"icloud": self.icloud_said(acc.user)} if acc and self.icloud else {})

    def label_marks(self) -> dict[str, list[str]]:
        """Help label answers that change no video, for this login: the videos with
        nobody to name (anyone's answer) and the ones this login skipped. Only videos
        the login may see."""
        acc = self.access()
        marks = self.store.label_marks(acc.username if acc else "")
        return {kind: [sid for sid in ids if self.visible_scene(sid) is not None]
                for kind, ids in marks.items()}

    def mark_label(self, data: dict, username: str) -> dict[str, list[str]]:
        """``{kind: nobody | skip, scenes: [ids], on}`` or ``{kind: skip, clear: true}``."""
        kind = data.get("kind")
        if kind not in self.store.LABEL_MARKS:
            raise ValueError("kind must be nobody or skip")
        if data.get("clear"):
            if kind != "skip":
                raise ValueError("only skips can be cleared in one go")
            self.store.clear_skips(username)
            return self.label_marks()
        scenes = data.get("scenes")
        if (not isinstance(scenes, list) or not scenes or len(scenes) > 2000
            or not all(isinstance(sid, str) for sid in scenes)):
            raise ValueError("scenes must be a list of video ids")
        # Ids of videos that are gone, or that this login may not see, are left out
        # without a word (a skip list kept in a browser can be months old).
        seen = [sid for sid in dict.fromkeys(scenes) if self.visible_scene(sid) is not None]
        self.store.set_label_marks(seen, kind, username, bool(data.get("on", True)))
        return self.label_marks()



    # ---- clip moves -------------------------------------------------------

    def tape_scenes(self, tape: str) -> list[dict]:
        """A tape's videos in its order, of those this login may see (so a clip can't be
        moved into a video it may not see). By their clips: a video cut off another one
        later has a number out of that order."""
        return sorted((s for _, s in self.visible_scenes() if s["tape"] == tape),
                      key=lambda s: s["first_clip"])

    def tape_payload(self, tape: str) -> dict | None:
        """GET /api/tape/<tape>: the whole recording as its videos, for playing them one
        after the other: which stretch of the tape each one is, clip by clip ([start,
        seconds] on the tape). Only videos this login may see (nothing is said about
        the rest: a stretch without a video); None when that is none of them. ``cut``: it
        is a tape its videos were cut from, so they can be cut otherwise (`Recuts.recut`)."""
        videos = [{"id": s["id"], "clips": s["_on_tape"]} for s in self.tape_scenes(tape)]
        return {"tape": tape, "videos": videos,
                "cut": self.library.cut_from(tape)[1]} if videos else None

    def clip_moves(self) -> list[dict]:
        """Moves still waiting. A move is done (and left out) once the clip has
        left the video it was in: the daily job made it, or someone fixed the
        tape's events by hand some other way."""
        waiting, done = [], []
        moves = self.store.clip_moves()
        for m in moves:
            source = self.library.get(scene_id(m["tape"], m["from_scene"]))
            if not source or not source["first_clip"] <= m["clip"] <= source["last_clip"]:
                done.append(m["id"])
            else:
                waiting.append({k: m[k] for k in ("id", "tape", "clip", "from_scene",
                                                  "to_scene", "username", "created_at")})
        for m in (m for m in moves if m["id"] in done):
            self.moved_people(m)
        self.store.mark_clip_moves_applied(done)
        return waiting

    def visible_clip_moves(self, moves: list[dict] | None = None) -> list[dict]:
        """Waiting moves between two videos this login may both see."""
        return [m for m in (self.clip_moves() if moves is None else moves)
                if self.scene_visible(scene_id(m["tape"], m["from_scene"]))
                and self.scene_visible(scene_id(m["tape"], m["to_scene"]))]

    @whole_truth
    def moved_people(self, move: dict) -> None:
        """A clip has moved: its faces now belong to the other video, so a name its
        faces gave People follows them there (and leaves the old video when no
        face there carries it any more). Hand-typed names stay where they are."""
        self.names_follow([(scene_id(move["tape"], move["from_scene"]),
                            scene_id(move["tape"], move["to_scene"]))], move["username"])

    @whole_truth
    def names_follow(self, pairs: list[tuple[str, str]], user: str) -> None:
        """The same for any number of videos at once: ``pairs`` of (video, one that got
        footage of it). One may have given some to several, so what each had is read
        before any of them is brought up to date."""
        if self.faces is None:
            return
        carried = {src: self.given(src) for src, _ in pairs}
        was_fresh = getattr(self._local, "fresh", False)
        self._local.fresh = True  # the faces were just moved by another tool
        self._version_cache = None
        try:
            for dst_id in dict.fromkeys(dst for _, dst in pairs):
                dst = self.library.get(dst_id)
                came = set().union(*(carried[a] for a, b in pairs if b == dst_id))
                if dst and came:
                    faces = self.scene_faces(dst)
                    names = list(dict.fromkeys(
                        f["name"] for group in [*faces["stills"], faces["video"]] for f in group
                        if f["name"] and name_key(f["name"]) in came))
                    if names:
                        self.sync_people(dst_id, dst, user, names)
            for src_id in carried:
                src = self.library.get(src_id)
                if src:
                    self.sync_people(src_id, src, user, [])
        finally:
            self._local.fresh = was_fresh

    def move_clip(self, scene: dict, clip: int, to: str, user: str) -> dict:
        """Say the first clip of a video belongs to the one before (to="prev") or
        its last clip to the one after (to="next"). It moves at the daily job."""
        if to not in ("prev", "next"):
            raise ValueError("to is prev or next")
        if clip != (scene["first_clip"] if to == "prev" else scene["last_clip"]):
            raise ValueError("only a video's first clip can go to the one before, "
                             "and only its last clip to the one after")
        if scene["first_clip"] == scene["last_clip"]:
            raise ValueError("that is the video's only clip; ask for the two videos to be "
                             "joined instead")
        tape = self.tape_scenes(scene["tape"])
        i = next(n for n, s in enumerate(tape) if s["id"] == scene["id"])
        j = i - 1 if to == "prev" else i + 1
        if not 0 <= j < len(tape):
            raise ValueError("there is no video " + ("before" if to == "prev" else "after")
                             + " this one on the tape")
        other = tape[j]
        touching = clip - 1 if to == "prev" else clip + 1
        if touching != (other["last_clip"] if to == "prev" else other["first_clip"]):
            raise ValueError("the neighbouring video doesn't start or end right next to this clip")
        pair = {scene["scene"], other["scene"]}
        if any(r["tape"] == scene["tape"] for r in self.recuts()):
            raise ValueError("a new start or end is waiting on this tape: undo that first, or "
                             "wait for the daily update")
        leaving = 0
        for m in self.clip_moves():
            if m["tape"] != scene["tape"]:
                continue
            if {m["from_scene"], m["to_scene"]} == pair:
                raise ValueError("a clip between these two videos is already waiting to move; "
                                 "one at a time, the next after the daily update")
            leaving += m["from_scene"] == scene["scene"]
        if scene["last_clip"] - scene["first_clip"] + 1 - leaving < 2:
            raise ValueError("that would leave this video with no clips; ask for the two "
                             "videos to be joined instead")
        return self.store.add_clip_move(scene["tape"], clip, scene["scene"], other["scene"], user)

    def used_places(self) -> dict[str, int]:
        """Areas already on the videos (pipeline or family edits), with counts."""
        edits = self.store.current_edits()
        counts: dict[str, int] = {}
        for sid, scene in self.visible_scenes():
            area = edits.get(sid, {}).get("area", scene.get("area"))
            if area:
                counts[area] = counts.get(area, 0) + 1
        return counts

    # ---- family questions --------------------------------------------------

    def visible_answers(self, questions: list[dict] | None = None) -> dict:
        """The family's answers, only to the questions this login is shown
        (questions about videos it may not see are left out, answers too)."""
        ids = {q["id"] for q in (self.questions() if questions is None else questions)}
        return {k: v for k, v in self.store.answers().items() if k in ids}

    def questions(self) -> list[dict]:
        """Questions whose answers firm up whole tapes' dates (file from the tapes
        work; re-read every time, so a new file needs no restart)."""
        if not self.questions_file:
            return []
        try:
            data = json.loads(self.questions_file.read_text())
        except (OSError, ValueError):
            return []
        out = []
        for q in data.get("questions") or []:
            if not isinstance(q, dict) or not q.get("id") or not q.get("ask"):
                continue
            anchor = q.get("anchor")
            tied = [str(sid) for sid in [anchor, *(q.get("also") or [])]
                    if sid is not None and self.library.get(str(sid))]
            seen = [sid for sid in tied if self.scene_visible(sid)]
            if tied and not seen:
                continue  # only about videos this login may not see
            out.append({"id": str(q["id"]), "ask": str(q["ask"]),
                        "answer": str(q.get("answer") or "text"),
                        "anchor": anchor if self.visible_scene(str(anchor)) else None,
                        "also": [s for s in q.get("also") or [] if self.visible_scene(str(s))],
                        "guess": q.get("current_guess")})
        return out

    def place_suggestions(self, query: str) -> list[dict]:
        return self.places.search(query[:100], self.used_places())
