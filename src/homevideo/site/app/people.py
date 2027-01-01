"""Everyone's faces across the family videos: the People page and one person's
page, worked out once and kept until a face changes.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

import threading
import time

from ...faces.store import nobodys
from ..store import name_key


class People:
    """People and their faces."""

    # ---- the People page: everyone, named or not, across the family videos ----

    def family_faces(self) -> dict:
        """Every face on the family videos, with where it sits; cached until the
        library or the faces database changes. {"faces": [...], "persons":
        {id: person}, "order": {scene id: n}}; each face has ``where``, a list of
        (scene id, still index or None for a tagged video frame).

        The face scan writes faces.db all day, so its version keeps moving. A
        page never waits for that: while nobody changed faces through the site
        since the last build, it gets the last build and a new one is made in the
        background (at most every REBUILD_EVERY seconds). A face change made on
        the site (``self._face_changes``) is built at once, so people see their
        own change."""
        self.library.refresh()
        scenes = self.library.scenes
        if self.faces is None:
            return {"faces": [], "persons": {}, "order": {sid: n for n, sid in enumerate(scenes)}}
        version = self.faces_version()
        cached = getattr(self, "_family", None)
        if cached and cached[0] is scenes and cached[1] == version:
            return cached[2]
        if self._stale_ok(cached, scenes):
            self._rebuild_family_later()
            return cached[2]
        with self._family_lock:
            cached = getattr(self, "_family", None)  # someone else may have just done it
            if cached and cached[0] is scenes and (cached[1] == version
                                                   or self._stale_ok(cached, scenes)):
                return cached[2]
            return self._build_family(scenes, version)

    STALE_OK = True  # tests turn it off: they change faces.db directly
    REBUILD_EVERY = 30.0

    def _stale_ok(self, cached, scenes) -> bool:
        """Whether an older build may answer: same videos, and no face changed
        through the site since it was made (only other tools moved the version)."""
        return bool(self.STALE_OK and cached and cached[0] is scenes
                    and cached[3] == self._face_changes
                    and not getattr(self._local, "exact", False))

    def _rebuild_family_later(self) -> None:
        """Build faces again in the background, one at a time, not too often."""
        if self._family_bg or time.monotonic() - self._family_built < self.REBUILD_EVERY:
            return
        self._family_bg = True

        def run():
            try:
                with self._family_lock:
                    self.library.refresh()
                    self._build_family(self.library.scenes, self.faces.version())
            except Exception as exc:
                print(f"faces rebuild skipped: {exc}", flush=True)
            finally:
                self._family_bg = False
        threading.Thread(target=run, daemon=True).start()

    def face_changed(self) -> None:
        """A face was changed through the site: the next look builds afresh."""
        self._face_changes += 1

    def names_changed(self) -> None:
        """Inside a request that is not a face change by its address (a details
        edit): people go by other names now, so the faces are worked out again,
        for the rest of this request and for everyone after it."""
        self._local.exact = True
        self.face_changed()
        self.warm_soon()

    VERSION_TTL = 2.0

    def faces_version(self):
        """faces.version(), reused for a couple of seconds by page loads: the query
        is the slowest part of a warm People or tree request on a busy Mac. A
        change made through the site asks afresh (``self._local.fresh``) and
        clears it, so nobody sees their own change late; only changes written by
        other tools (an import) can show up to VERSION_TTL late."""
        now = time.monotonic()
        cached = self._version_cache
        fresh = getattr(self._local, "fresh", False)
        if cached and not fresh:
            if now - cached[0] < self.VERSION_TTL:
                return cached[1]
            # A grid asks ~100 thumbnails at once: one of them asks the database
            # while the rest go on with the answer from a moment ago, instead of
            # all running the same full-table query together (it took every
            # thumbnail ~40 s on a big library). With VERSION_TTL 0 (the tests,
            # which write to the database directly) nobody goes on with an older
            # answer: every ask waits its turn and reads.
            if not self._version_lock.acquire(blocking=not self.VERSION_TTL):
                return cached[1]
        else:
            self._version_lock.acquire()
        try:
            cached = self._version_cache
            if (cached and not fresh
                and time.monotonic() - cached[0] < self.VERSION_TTL):
                return cached[1]  # someone else just asked
            version = self.faces.version()
            self._version_cache = (time.monotonic(), version)
            return version
        finally:
            self._version_lock.release()

    def family_ready(self) -> bool:
        """Whether family_faces() would answer right away (nothing to work out)."""
        if self.faces is None:
            return True
        self.library.refresh()
        cached = getattr(self, "_family", None)
        return bool(cached and cached[0] is self.library.scenes
                    and (cached[1] == self.faces_version()
                         or self._stale_ok(cached, self.library.scenes)))

    def _build_family(self, scenes: dict, version) -> dict:
        changes = self._face_changes  # what this build already includes
        self._family_built = time.monotonic()
        where: dict[str, list] = {}
        order = {}
        for n, (sid, scene) in enumerate(scenes.items()):
            order[sid] = n
            for i, path in enumerate(self.still_paths(scene)):
                where.setdefault(path, []).append((sid, i))
            if scene.get("_video"):
                where.setdefault(str(scene["_video"]), []).append((sid, None))
        found = self.faces.faces_for_media(list(where))
        faces = []
        for path, fs in found.items():
            for f in fs:
                f["where"] = where[path]
                faces.append(f)
        persons = {p["id"]: p for p in self.faces.people(include_unnamed=True)}
        data = {"faces": faces, "persons": persons, "order": order}
        self._family = (scenes, version, data, changes)
        return data

    def family_view(self) -> dict:
        """family_faces() as this login may see it: faces only where they sit on
        videos it may see (a face on no such video is left out)."""
        data = self.family_faces()
        acc = self.access()
        hidden = acc.hidden_scenes() if acc else frozenset()
        people = self.hidden_people()
        if not hidden and not people:
            return data
        key = (id(data), hidden, people)
        cached = self._view_cache.get(key)
        if cached is not None and cached[0] is data:
            return cached[1]
        faces = []
        for f in self.seen_faces(data["faces"]):
            where = [w for w in f["where"] if w[0] not in hidden]
            if where:
                faces.append({**f, "where": where} if len(where) != len(f["where"]) else f)
        view = {"faces": faces,
                "persons": {pid: p for pid, p in data["persons"].items()
                            if not people.has(p["name"])}
                           if people else data["persons"],
                "order": {sid: n for sid, n in data["order"].items() if sid not in hidden}}
        if len(self._view_cache) > 16:
            self._view_cache.clear()
        self._view_cache[key] = (data, view)
        return view

    # Unnamed groups the face scan left that are hardly worth a look: only on
    # its tracks, and none clear (track quality) or on screen long.
    SMALL_QUALITY = 0.30
    SMALL_SECONDS = 10.0

    def small_groups(self) -> set[int]:
        """Unnamed groups listed behind "Show small and blurry ones": every face
        on a face-scan track, and the best track blurry or side-on (quality <
        SMALL_QUALITY), or under SMALL_SECONDS on screen in all, or no face with
        a fingerprint (only bodies seen). Worked out once per faces build."""
        if self.faces is None:
            return set()
        cached = getattr(self, "_family", None)
        memo = getattr(self, "_small", None)
        if memo is not None and cached is not None and memo[0] is cached[2]:
            return memo[1]
        out: set[int] = set()
        try:
            with self.faces.connect() as db:
                # (Not by a face on what somebody added: that is not everyone's to know of.)
                free = {r[0]: (r[1], r[2]) for r in db.execute(
                    "SELECT f.person_id, SUM(f.track_id IS NULL), MAX(f.embedding IS NOT NULL)"
                    " FROM face f JOIN person p ON p.id = f.person_id"
                    f" WHERE f.deleted_at IS NULL AND p.name = '' {nobodys(db)}"
                    " GROUP BY f.person_id")}
                tracks = {r[0]: (r[1], r[2]) for r in db.execute(
                    "SELECT person_id, MAX(quality), SUM(dur) FROM ("
                    " SELECT DISTINCT f.person_id, t.id, t.quality,"
                    "        t.end_ms - t.start_ms + 1000 AS dur"
                    " FROM face f JOIN track t ON t.id = f.track_id"
                    " JOIN person p ON p.id = f.person_id"
                    " WHERE f.deleted_at IS NULL AND p.name = '')"
                    " GROUP BY person_id")}
        except Exception:  # an older faces.db (no tracks): nothing is small
            return set()
        for pid, (untracked, fingerprint) in free.items():
            if untracked:
                continue  # faces from elsewhere (stills, Immich): keep listed
            quality, ms = tracks.get(pid, (None, 0))
            if (not fingerprint or quality is None or quality < self.SMALL_QUALITY
                or (ms or 0) < self.SMALL_SECONDS * 1000):
                out.add(pid)
        if cached is not None:
            self._small = (cached[2], out)
        return out

    @staticmethod
    def _cover(faces: list[dict]) -> dict | None:
        """The clearest face to show for someone: their largest face on a still
        (a picture made ahead), else their largest face on the video itself
        (the face scan's faces sit on video frames, cut when asked for)."""
        best, best_area = None, 0.0
        frame, frame_area = None, 0.0
        for f in faces:
            if f.get("body"):  # a body, not a face: never someone's picture
                continue
            b = f["box"]
            a = (b[2] - b[0]) * (b[3] - b[1])
            for sid, still in f["where"]:
                if still is not None:
                    if a > best_area:
                        best, best_area = {"scene": sid, "still": still,
                                           "box": [round(v, 4) for v in b]}, a
                elif f.get("frame_ms") is not None and a > frame_area:
                    frame, frame_area = {"scene": sid, "ms": int(f["frame_ms"]),
                                         "box": [round(v, 4) for v in b]}, a
        return best or frame

    @staticmethod
    def shots(faces: list[dict]) -> dict[str, dict]:
        """Where someone shows best in each video they have a face in, for its picture
        on their page: {video: {"still": n} or {"ms": n}, with the face's "area"}}.
        Their largest face there; a still (made ahead) wins over a frame that has to
        be cut from the video, unless the face is less than half as large on it."""
        best: dict[str, dict] = {}
        for f in faces:
            if f.get("body"):
                continue
            b = f["box"]
            area = (b[2] - b[0]) * (b[3] - b[1])
            for sid, still in f["where"]:
                if still is None and f.get("frame_ms") is None:
                    continue
                shot = {"still": still} if still is not None else {"ms": int(f["frame_ms"])}
                rank = area * (2 if still is not None else 1)
                if sid not in best or rank > best[sid]["rank"]:
                    best[sid] = {**shot, "area": round(area, 4), "rank": rank}
        return {sid: {k: v for k, v in s.items() if k != "rank"} for sid, s in best.items()}

    # A person's picture (People list, Home, tree, their page). One chosen on
    # the site (person_portrait) wins wherever this login may see its face.
    # Otherwise a confirmed face on a photo at least PHOTO_FACE_PX across (in
    # the original) beats any still from a tape, whose faces are a few dozen
    # pixels of VHS; the clearest photo face is the biggest up to PHOTO_FACE_CAP
    # (bigger is no sharper on a small circle), the newest of those.
    PHOTO_FACE_PX = 160
    PHOTO_FACE_CAP = 400
    TAPE_SIZE = (640, 480)  # the family videos' frames and stills
    THUMB_EDGE = 480  # the photos' small pictures (photos.PHOTO_SIZES)
    THUMB_FACE_PX = 110  # a face smaller than this on it: cut from the large one

    @staticmethod
    def _px(box, w, h) -> float:
        """How many pixels across a face is (its shorter side), in a picture w x h."""
        if not w or not h:
            return 0.0
        return min((box[2] - box[0]) * w, (box[3] - box[1]) * h)

    def _photo_face_cover(self, photo: dict, f: dict) -> dict:
        b = f["box"]
        out = {"photo": photo["id"], "box": [round(v, 4) for v in b]}
        w, h = photo.get("w"), photo.get("h")
        if w and h:
            scale = self.THUMB_EDGE / max(w, h)
            if self._px(b, w * scale, h * scale) < self.THUMB_FACE_PX:
                out["size"] = "large"  # too few pixels on the small picture
        if photo.get("clip"):  # a video's picture: the frame the box is on
            out["at"] = photo["cover_ms"]
        return out

    def _video_face_cover(self, f: dict) -> dict | None:
        b = [round(v, 4) for v in f["box"]]
        for sid, still in f["where"]:
            if still is not None:
                return {"scene": sid, "still": still, "box": b}
        if f.get("frame_ms") is not None:
            return {"scene": f["where"][0][0], "ms": int(f["frame_ms"]), "box": b}
        return None

    def pick_cover(self, faces: list[dict], photo_faces: list[tuple[dict, dict]],
                   chosen: int | None = None) -> dict | None:
        """The picture to show for one person: ``faces`` theirs on the family
        videos and ``photo_faces`` (photo, face) theirs on photos, all as this
        login may see them; ``chosen`` the face picked for them on the site."""
        if chosen is not None:
            for f in faces:
                if f["id"] == chosen and not f.get("body"):
                    cover = self._video_face_cover(f)
                    if cover:
                        return cover
            for photo, f in photo_faces:
                if f["id"] == chosen and not f.get("off"):
                    return self._photo_face_cover(photo, f)
        best, best_key = None, None
        for photo, f in photo_faces:  # (newest first: the first of equals stays)
            if f.get("off"):  # on another frame of a video than its picture
                continue
            px = self._px(f["box"], photo.get("w"), photo.get("h"))
            key = (bool(f["locked"]), min(px, self.PHOTO_FACE_CAP))
            if best_key is None or key > best_key:
                best, best_key = (photo, f, px), key
        video = self._cover(faces) if faces else None
        if best is not None and video is not None:
            photo, f, px = best
            tape = max((self._px(g["box"], *self.TAPE_SIZE) for g in faces
                        if not g.get("body")), default=0.0)
            if f["locked"] and px >= self.PHOTO_FACE_PX and px > tape:
                return self._photo_face_cover(photo, f)
            return video
        if video is not None:
            return video
        return self._photo_face_cover(best[0], best[1]) if best else None

    PICTURES = 48

    def person_pictures(self, name: str, limit: int | None = PICTURES) -> dict | None:
        """Faces that could be a person's picture, clearest first, as this login
        may see them: {"name", "chosen" (face id or None), "pictures": [{"face",
        "cover", "on": "photo" | "video", "when"}]}. Confirmed faces before guesses,
        bigger before smaller (up to PHOTO_FACE_CAP pixels), newer before older;
        one face per photo or video, at most ``limit`` (None: every face of theirs
        this login may see, for checking a pick)."""
        detail = self.person_detail(name=name, limit=1)
        if detail is None or self.faces is None:
            return None
        name, key = detail["name"], name_key(detail["name"])
        acc = self.access()
        admin = acc is None or acc.admin
        rows = []
        for photo in self.visible_photos(name, wait=False):
            for f in photo["faces"]:
                if (f["name"] and name_key(f["name"]) == key and (admin or f["locked"])
                    and not f.get("off")):
                    px = self._px(f["box"], photo.get("w"), photo.get("h"))
                    rows.append(((bool(f["locked"]), min(px, self.PHOTO_FACE_CAP),
                                  str(self.photo_when(photo)["date"] or "")),
                                 {"face": f["id"], "cover": self._photo_face_cover(photo, f),
                                  "on": "photo", "when": str(self.photo_when(photo)["date"] or "")[:10]},
                                 f"photo:{photo['id']}"))
        order = self.family_view()["order"]
        for f in self.family_view()["faces"]:
            if f["name"] and name_key(f["name"]) == key and not f.get("body"):
                cover = self._video_face_cover(f)
                if cover:
                    scene = self.library.scenes.get(cover["scene"]) or {}
                    px = self._px(f["box"], *self.TAPE_SIZE)
                    rows.append(((bool(f["locked"]), min(px, self.PHOTO_FACE_CAP),
                                  str(scene.get("date") or "")),
                                 {"face": f["id"], "cover": cover, "on": "video",
                                  "when": str(scene.get("date") or "")[:10]},
                                 f"video:{cover['scene']}:{order.get(cover['scene'], 0)}"))
        rows.sort(key=lambda r: r[0], reverse=True)
        out, seen = [], set()
        for _, row, where in rows:
            if limit is not None:
                if where in seen:
                    continue
                seen.add(where)
            out.append(row)
            if limit is not None and len(out) >= limit:
                break
        chosen = self.faces.portraits().get(detail["id"]) if "id" in detail else None
        if chosen is not None and not any(r["face"] == chosen for r in out):
            # Not among these (or on something this login may not see): shown first
            # when it is theirs to see at all.
            mine = next((r for r in (out if limit is None else
                                     self.person_pictures(name, None)["pictures"])
                         if r["face"] == chosen), None)
            if mine is None:
                chosen = None
            else:
                out = [mine] + out[:-1] if limit is not None and len(out) >= limit else [mine] + out
        return {"name": name, "chosen": chosen, "pictures": out}

    def warm_soon(self) -> None:
        """Work out faces and People again in the background (after a face
        change), so the next page that needs them doesn't wait. One at a time."""
        if self.faces is None or getattr(self, "_warming", False):
            return
        self._warming = True

        def run():
            try:
                self.people_payload()
            except Exception as exc:  # the next request just does it itself
                print(f"warm-up skipped: {exc}", flush=True)
            finally:
                self._warming = False
        threading.Thread(target=run, daemon=True).start()

    def photo_group_faces(self) -> dict[int, list[tuple[dict, dict]]]:
        """Faces in unnamed look-alike groups on the photos this login may see:
        {group: [(photo, face), ...]}, newest photo first. A face nobody confirmed
        is only ever sent to admins (photo_public), so only admins get any."""
        acc = self.access()
        if self.photos is None or not (acc is None or acc.admin):
            return {}
        out: dict[int, list[tuple[dict, dict]]] = {}
        for photo in self.visible_photos(wait=False):
            for f in photo["faces"]:
                if f["person_id"] is not None and not f["name"]:
                    out.setdefault(f["person_id"], []).append((photo, f))
        return out

    def photo_group_face(self, photo: dict, f: dict) -> dict:
        """A face of an unnamed group on a photo, as a group's page lists it: no
        scene; ``photo`` (its id), ``taken_at`` and ``crop`` (its picture, none for
        a face on another frame of a phone video than the video's picture)."""
        return {"id": f["id"], "box": [round(v, 4) for v in f["box"]], "name": None,
                "source": None, "locked": bool(f["locked"]), "drawn": False,
                "frame_ms": None, "scene": None, "still": None, "photo": photo["id"],
                "taken_at": self.photo_when(photo)["date"], "clip": bool(photo.get("clip")),
                "crop": None if f.get("off") else self._photo_face_cover(photo, f)}

    def people_payload(self) -> dict:
        """Named people (from faces on the videos and on the photos this login may
        see, People lists typed by hand, documents, recipes and the family tree) and
        unnamed groups of look-alike faces, with counts, for the People page."""
        data = self.family_view()
        small = self.small_groups()
        by_person: dict[int, list[dict]] = {}
        loose = 0
        for f in data["faces"]:
            if f["person_id"] is None:
                loose += 0 if f["locked"] else 1
            else:
                by_person.setdefault(f["person_id"], []).append(f)
        named: dict[str, dict] = {}
        unknown = []
        aside = []
        rows: dict[int, dict] = {}  # unnamed group -> its row in unknown or aside
        set_aside = self.faces.set_aside() if self.faces is not None else {}
        for pid, fs in by_person.items():
            person = data["persons"].get(pid) or {"name": fs[0]["name"] or "", "hidden": 0}
            videos = {sid for f in fs for sid, _ in f["where"]}
            if person["name"]:
                named[name_key(person["name"])] = {
                    "name": person["name"], "faces": len(fs), "videos": videos,
                    "cover": None, "_faces": fs}
            elif not person["hidden"] or pid in set_aside:
                # (Hidden any other way, i.e. in Immich: usually not a face at all.)
                row = {"group": pid, "faces": len(fs), "videos": len(videos),
                       # Someone seen on several tapes is likely family; a stranger
                       # in a crowd is on one.
                       "tapes": len({self.library.scenes[sid]["tape"] for sid in videos
                                     if sid in self.library.scenes}),
                       "cover": self._cover(fs)}
                if pid in small:
                    row["small"] = True
                rows[pid] = row
                (aside if person["hidden"] else unknown).append(row)
        # Groups on photos (admins: nobody else is sent a face nobody confirmed),
        # with or without faces on the videos.
        for pid, pfs in self.photo_group_faces().items():
            person = data["persons"].get(pid)
            if person is None or person["name"] or (person["hidden"] and pid not in set_aside):
                continue
            row = rows.get(pid)
            if row is None:
                row = rows[pid] = {"group": pid, "faces": 0, "videos": 0, "tapes": 0,
                                   "cover": self.pick_cover([], pfs)}
                (aside if person["hidden"] else unknown).append(row)
            row["faces"] += len(pfs)
            row["photos"] = len({photo["id"] for photo, _ in pfs})
            row.pop("small", None)  # clear on a photo: worth a look after all
        # People typed into a video's People list count too, faces or not.
        edits = self.store.current_edits()
        for sid, scene in self.visible_scenes():
            for name in self.shown(scene, edits.get(sid, {}))["people"]:
                entry = named.setdefault(name_key(name), {"name": name, "faces": 0,
                                                          "videos": set(), "cover": None})
                entry["videos"].add(sid)
        # Named on photos this login may see (confirmed names only, except for
        # admins, as on the photos themselves). Never waits for the first build.
        acc = self.access()
        admin = acc is None or acc.admin
        for photo in self.visible_photos(wait=False):
            for f in photo["faces"]:
                if not f["name"] or not (admin or f["locked"]):
                    continue
                k = name_key(f["name"])
                entry = named.setdefault(k, {"name": f["name"], "faces": 0,
                                             "videos": set(), "cover": None})
                entry.setdefault("photos", set()).add(photo["id"])
                entry.setdefault("_photo_faces", []).append((photo, f))
        # Each one's picture: the face chosen for them, else the clearest one.
        chosen = self.faces.portraits() if self.faces is not None else {}
        ids_now = self.person_ids(e["name"] for e in named.values())
        for entry, pid in zip(named.values(), ids_now):
            entry["cover"] = self.pick_cover(entry.pop("_faces", []),
                                             entry.pop("_photo_faces", []),
                                             chosen.get(pid) if pid is not None else None)
        # In documents or recipes this login may see.
        for row in self.visible_items() + self.visible_recipes():
            for name in row.get("people") or ():
                named.setdefault(name_key(name), {"name": name, "faces": 0,
                                                  "videos": set(), "cover": None})
        if self.faces is not None:  # in the family tree but never filmed
            with self.faces.connect() as db:
                names = {r[0]: r[1] for r in db.execute("SELECT id, name FROM person")}
            for pid in self.faces.related_ids():
                if names.get(pid):
                    named.setdefault(name_key(names[pid]), {"name": names[pid], "faces": 0,
                                                            "videos": set(), "cover": None})
        hidden = self.hidden_people()
        if hidden:  # (typed into a People list, in the tree...: wherever they came from)
            named = {k: e for k, e in named.items() if not hidden.has(e["name"])}
        # Admins see who is kept from other logins.
        for k, rule in self.person_rules().items():
            if k in named and rule["level"] != "family":
                named[k]["visibility"] = {"level": rule["level"], "logins": rule["logins"]}
        # Who each one is in the faces database, when they are someone there (a name
        # only typed into People lists has no id).
        born, plain = self.birth_dates(), (self.faces.plain_names() if self.faces else {})
        pets = self.faces.pets() if self.faces else set()
        for entry, pid in zip(named.values(), self.person_ids(e["name"] for e in named.values())):
            if pid is not None:
                entry["id"] = pid
                # What tells two people of one name apart, and helps find anyone:
                # the birth year; and the name itself where the label says more.
                if born.get(pid):
                    when, guess = born[pid]
                    entry["born"] = when[:4]
                    if not guess:
                        entry["birthday"] = when  # (how old they are in a video)
                if pid in plain:
                    entry["plain"] = plain[pid]
                if pid in pets:  # (never offered as who a face on a video is)
                    entry["pet"] = True
        # "photos" only for people on photos, so the rows stay as they were otherwise.
        people = sorted(({**{k: v for k, v in e.items() if k != "photos"},
                          "videos": len(e["videos"]),
                          **({"photos": len(e["photos"])} if e.get("photos") else {})}
                         for e in named.values()),
                        key=lambda e: (-e["videos"], -e.get("photos", 0), -e["faces"],
                                       e["name"].lower()))
        # Likely family first: on the most tapes, then in the most videos, then the
        # most faces (which used to lead, and put a crowd of strangers on top).
        # (A group seen on many photos counts like one in many videos.)
        unknown.sort(key=lambda e: (-e["tapes"], -(e["videos"] + e.get("photos", 0)),
                                    -e["faces"], e["group"]))
        aside.sort(key=lambda e: -set_aside[e["group"]]["created_at"])
        return {"named": people, "unknown": unknown, "loose": loose, "aside": aside}

    def _centroids(self, data: dict) -> dict[str, list[float]]:
        """Average fingerprint of each named person's faces on the family videos."""
        cached = getattr(self, "_centroid_cache", None)
        if cached and cached[0] is data:
            return cached[1]
        ids: dict[str, list[int]] = {}
        for f in data["faces"]:
            if f["name"] and f["has_embedding"]:
                ids.setdefault(f["name"], []).append(f["id"])
        vectors = self.faces.embeddings([i for v in ids.values() for i in v])
        out = {}
        for name, fids in ids.items():
            vs = [vectors[i] for i in fids if i in vectors]
            if vs:
                out[name] = [sum(col) / len(vs) for col in zip(*vs)]
        self._centroid_cache = (data, out)
        return out

    def person_detail(self, name: str | None = None, group: int | None = None,
                      loose: bool = False, offset: int = 0, limit: int = 300) -> dict | None:
        """One person's (or group's) faces on the family videos, and their videos
        (and, for a named person, the photos of them this login may see)."""
        if name is not None and self.is_hidden(name):
            return None
        data = self.family_view()
        if name is not None:
            key = name_key(name)
            faces = [f for f in data["faces"] if f["name"] and name_key(f["name"]) == key]
        elif group is not None:
            person = data["persons"].get(group)
            if person is None or person["name"]:
                return None
            faces = [f for f in data["faces"] if f["person_id"] == group]
            # And on photos (admins): after the videos, newest photo first.
            on_photos = [self.photo_group_face(photo, f)
                         for photo, f in self.photo_group_faces().get(group, [])]
        elif loose:
            faces = [f for f in data["faces"] if f["person_id"] is None and not f["locked"]]
        else:
            return None
        order = data["order"]
        if loose:  # the clearest first: there may be thousands
            faces.sort(key=lambda f: -(f["box"][2] - f["box"][0]) * (f["box"][3] - f["box"][1]))
        else:
            faces.sort(key=lambda f: (order.get(f["where"][0][0], 0), f["where"][0][1] or 0,
                                      f["frame_ms"] or 0))
        videos = {sid for f in faces for sid, _ in f["where"]}
        if group is not None:
            faces = faces + on_photos
        if name is not None:  # and every video whose People list has them
            key = name_key(name)
            edits = self.store.current_edits()
            typed = None
            for sid, scene in self.visible_scenes():
                for p in self.shown(scene, edits.get(sid, {}))["people"]:
                    if name_key(p) == key:
                        videos.add(sid)
                        typed = typed or p
            stored = next((f["name"] for f in faces), typed)
            if stored is None and not videos:
                stored = self.tree_name(name)  # in the family tree, never filmed
                if stored is None:  # or only in documents this login may see
                    stored = next((p for i in self.visible_items(name) for p in i["people"]
                                   if name_key(p) == key), None)
                if stored is None:  # or only in recipes this login may see
                    stored = next((p for r in self.visible_recipes(name) for p in r["people"]
                                   if name_key(p) == key), None)
                if stored is None:  # or only in photos this login may see
                    stored = next((f["name"] for p in self.visible_photos(name, wait=False)
                                   for f in p["faces"] if f["name"] and name_key(f["name"]) == key
                                   and (f["locked"] or (self.access() is None
                                                        or self.access().admin))), None)
                if stored is None:
                    return None
            name = stored or name
        to_check = None
        if name is not None:
            # A named person's faces the computer put on them and nobody confirmed
            # come first, so the page's "To check" list is whole on its first page.
            guess = [self.is_guess(f) for f in faces]
            to_check = sum(guess)
            order_ = sorted(range(len(faces)), key=lambda i: not guess[i])
            page = [faces[i] for i in order_][offset:offset + limit]
        else:
            page = faces[offset:offset + limit]
        fit = self._fit(faces, page) if self.faces is not None and page and not loose else {}
        changed = self.faces.last_assignments([f["id"] for f in page]) if page else {}
        out = {
            "name": name, "group": group, "loose": loose, "total": len(faces),
            "offset": offset,
            "faces": [{**(f if f.get("photo") is not None else
                          {**self.public_face(f), "scene": f["where"][0][0],
                           "still": f["where"][0][1]}),
                       "fit": fit.get(f["id"]), "named_by": self.named_by(f, changed.get(f["id"]))}
                      for f in page],
            "videos": sorted(videos, key=lambda sid: order.get(sid, 0)),
        }
        if to_check is not None:
            out["to_check"] = to_check
            out["shots"] = self.shots(faces)
        if name is not None and self.faces is not None:
            pid = self.person_ids([name])[0]
            if pid is not None:
                out["id"] = pid
            out.update(self.person_tree(name))
            acc = self.access()
            if acc is not None and acc.admin:
                # Who may see this person (admins set it on their page).
                with self.faces.connect() as db:
                    pid = self.faces.person_id(db, name, "", create=False)
                out["visibility"] = self.person_rule(pid)
            seen = []
            if self.photos is not None:
                # A person page never waits for the photo catalog's first build.
                photos = seen = self.visible_photos(name, wait=False)
                classes = self.photos.classes
                acc = self.access()
                if classes is not None and (acc is None or acc.admin) and photos:
                    # Near-identical shots (serve --photo-classes): only the kept one
                    # of each group of similar shots, when it is of them too.
                    ids = {p["id"] for p in photos}
                    keep = []
                    for p in photos:
                        sim = self.visible_similar(classes, p["id"])
                        if sim and sim[0] != p["id"] and sim[0] in ids:
                            continue
                        keep.append(p)
                    out["similar_hidden"] = len(photos) - len(keep)
                    photos = keep
                out["photos"] = [self.photo_public(p) for p in photos]
                if not self.photos.ready():  # still gathering: the page asks again
                    out["photos_warming"] = True
            # Their picture, as on the People list.
            admin = acc is None or acc.admin
            key = name_key(name)
            mine = [(p, f) for p in seen for f in p["faces"]
                    if f["name"] and name_key(f["name"]) == key and (admin or f["locked"])]
            chosen = self.faces.portraits().get(out["id"]) if "id" in out else None
            out["cover"] = self.pick_cover(faces, mine, chosen)
            if chosen is not None:
                out["cover_chosen"] = True
        if name is not None and self.items is not None:
            out["items"] = self.visible_items(name)  # documents about them
        if name is not None and self.recipes is not None:
            out["recipes"] = self.visible_recipes(name)  # recipes that came from them
        if group is not None and on_photos:
            out["on_photos"] = len({f["photo"] for f in on_photos})
        if group is not None and person["hidden"]:
            out["aside"] = True  # set aside as not family: the page offers it back
        if group is not None and faces:
            # Who this group looks most like, among the people already named.
            vectors = self.faces.embeddings([f["id"] for f in faces[:200]])
            if vectors:
                mean = [sum(col) / len(vectors) for col in zip(*vectors.values())]
                best, best_name = self.LOOK_ALIKE, None
                for who, c in self._centroids(data).items():
                    score = self.cosine(mean, c)
                    if score >= best:
                        best, best_name = score, who
                if best_name:
                    out["suggest"] = best_name
        return out

    @staticmethod
    def is_guess(face: dict) -> bool:
        """A name the computer gave that no person confirmed (the faces store's
        GUESS_SOURCES, not locked): what a person's page asks about."""
        return face.get("source") in ("immich", "engine") and not face.get("locked")

    @staticmethod
    def named_by(face: dict, last: dict | None = None) -> dict:
        """Where a face's name came from: {"how": apple | immich-hand | immich | engine |
        site | none, "who", "when"} (who/when only for a change made on the site).

        ``last`` is the face's latest site change that still stands (from the
        history, so an Undo shows whose name came back, not who pressed Undo)."""
        source = face.get("source")
        if not face.get("name"):
            return {"how": "none"}
        # A machine's guess nobody locked is still a guess, whatever the history
        # holds: the face scan writes its own guesses there too (as "engine"),
        # and those are not a name somebody gave on the site.
        if source in ("immich", "engine") and not face.get("locked"):  # (the faces store's GUESS_SOURCES)
            return {"how": source}
        if last and last["new_person_id"] == face.get("person_id"):
            return {"how": "site", "who": last["username"],
                    "when": round(last["created_at"]) if last.get("created_at") else None}
        how = {"apple": "apple", "immich": "immich", "engine": "engine"}.get(source, "immich-hand")
        return {"how": how}

    def _fit(self, faces: list[dict], page: list[dict]) -> dict[int, float]:
        """How much each face on the page looks like the person's average face
        (cosine), so the odd ones out can be shown first. Needs 4+ fingerprints.
        The average comes from faces a person named (locked) when there are 4+
        of them, so the computer's own guesses don't pull it their way."""
        vectors: dict = {}
        for base in ([f for f in faces if f.get("locked")], faces):
            sample = base if len(base) <= 400 else base[::max(1, len(base) // 400)]
            vectors = self.faces.embeddings([f["id"] for f in sample])
            if len(vectors) >= 4:
                break
        if len(vectors) < 4:
            return {}
        unit = [[x / n for x in v] for v in vectors.values()
                for n in [sum(x * x for x in v) ** 0.5 or 1.0]]
        mean = [sum(col) for col in zip(*unit)]
        mine = self.faces.embeddings([f["id"] for f in page if f["id"] not in vectors])
        mine.update({k: v for k, v in vectors.items()})
        return {f["id"]: round(self.cosine(mine[f["id"]], mean), 3)
                for f in page if f["id"] in mine}

    def family_face_paths(self, ids: list[int]) -> dict[int, str] | None:
        """Paths of these faces if every one is on a family video this login may
        see, or in an unnamed group on a photo it is sent the faces of (admins:
        what a group's page lists), else None."""
        data = self.family_view()
        known = {f["id"]: f["path"] for f in data["faces"]}
        if not all(i in known for i in ids):
            for pfs in self.photo_group_faces().values():
                for photo, f in pfs:
                    known.setdefault(f["id"], photo["path"])
        if not all(i in known for i in ids) or self.out_of_reach(ids):
            return None
        return {i: known[i] for i in ids}

    def photo_groups_seen(self) -> set[int]:
        """Unnamed groups with a face on a photo this login is sent (admins)."""
        return set(self.photo_group_faces())
