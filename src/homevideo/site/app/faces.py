"""The faces on one video: its stills, the names on them, look-alikes and
suggestions.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

from pathlib import Path

from ..store import name_key


class Faces:
    """Faces on a video."""

    # ---- faces ------------------------------------------------------------

    def still_paths(self, scene: dict) -> list[str]:
        """The faces-database path of each still of a scene (same order as ``frames``).
        Worked out once for a scene as it was read: a search asks for hundreds at a time,
        and each path takes several looks at the disk."""
        cached = self._still_paths.get(scene["id"])
        if cached is not None and cached[0] is scene["_frames"]:
            return list(cached[1])
        out_root = self.library.out_root.resolve()
        root = self.faces_root or out_root
        paths = []
        for path in scene["_frames"]:
            try:
                paths.append(str(root / Path(path).resolve().relative_to(out_root)))
            except ValueError:
                paths.append(str(path))
        self._still_paths[scene["id"]] = (scene["_frames"], paths)
        return list(paths)

    def scene_files(self, sid: str) -> list[str]:
        """The faces-database paths of a video and its stills."""
        scene = self.library.get(sid)
        if scene is None:
            if not self.library.scenes:  # (not one that is gone: none can be read now)
                raise OSError("the videos can't be read")
            return []
        return self.still_paths(scene) + ([str(scene["_video"])] if scene.get("_video") else [])

    def still_media(self, path: str) -> None:
        """Make sure a still has its media row, in the same library (and Immich-style
        path) as the other stills, so ``homevideo people --faces-db`` reads its names."""
        root = Path(path).parents[2]  # OUT of OUT/<tape>/keyframes/<file>
        rel = str(Path(path).relative_to(root))
        with self.faces.connect() as db:
            if self.faces.media_id(db, path, create=False) is not None:
                return
            sibling = db.execute(
                "SELECT path, immich_path, library FROM media WHERE path LIKE ? "
                "AND library IS NOT NULL AND kind = 'image' LIMIT 1",
                (f"{root}/%/keyframes/%",)).fetchone()
            fields = {}
            if sibling:
                fields["library"] = sibling["library"]
                their = str(Path(sibling["path"]).relative_to(root))
                if sibling["immich_path"] and sibling["immich_path"].endswith(their):
                    fields["immich_path"] = sibling["immich_path"][:-len(their)] + rel
            self.faces.media_id(db, path, kind="image", **fields)

    @staticmethod
    def public_face(face: dict) -> dict:
        return {"id": face["id"], "box": [round(v, 4) for v in face["box"]],
                "name": face["name"], "source": face["source"],
                "locked": bool(face["locked"]), "drawn": bool(face["drawn"]),
                "frame_ms": face["frame_ms"],
                # In a group set aside as not family: no "Who?" is asked about it.
                **({"aside": True} if face.get("set_aside") else {})}

    def _scene_found(self, scene: dict):
        stills = self.still_paths(scene)
        video = str(scene["_video"]) if scene.get("_video") else None
        found = self.faces.faces_for_media(stills + ([video] if video else []))
        return stills, video, found

    def scene_names(self, scene: dict) -> list[str]:
        """Names on this video's faces, read now (for replies to a face change;
        the library uses face_people())."""
        if self.faces is None:
            return []
        stills, video, found = self._scene_found(scene)
        names: dict[str, str] = {}
        for path in stills + ([video] if video else []):
            for f in found.get(path, []):
                if f["name"]:
                    names.setdefault(name_key(f["name"]), f["name"])
        return sorted(self.seen(names.values()))

    def scene_faces(self, scene: dict) -> dict:
        stills, video, found = self._scene_found(scene)
        if self.hidden_people():
            found = {path: self.seen_faces(fs) for path, fs in found.items()}
        everyone = [f for p in stills for f in found[p]] + (found.get(video, []) if video else [])
        hints = self.suggest_names(everyone)
        # When each face on the video is on screen, from its track (if imported):
        # the page shows the faces nobody has named while they are on screen.
        spans = self.faces.face_spans(video) if video else {}
        def public(f):
            out = self.public_face(f)
            if f["id"] in hints:
                out["suggest"] = hints[f["id"]]
            if f["id"] in spans:
                out["on"] = list(spans[f["id"]])
            # Faces of one unnamed look-alike group are one person: asked about once.
            if not f["name"] and f.get("person_id"):
                out["group"] = f["person_id"]
            return out
        return {
            "stills": [[public(f) for f in found[p]] for p in stills],
            "video": [public(f) for f in found.get(video, [])] if video else [],
            # When each named person is on screen, from face tracks (if imported).
            "tracks": [t for t in self.faces.track_spans(video)
                       if not self.is_hidden(t.get("name"))] if video else [],
            "people": self.known_names(),
        }

    def known_names(self) -> list[str]:
        """Names to suggest when naming a face: everyone in the faces database for
        admins (and off-request); for anyone else only the people they can already
        see (on the videos they may see, or in the family tree), so a name known
        only from private photos never shows."""
        acc = self.access()
        if acc is None or acc.admin:
            return self.seen(p["name"] for p in self.faces.people() if not p["hidden"])
        return [p["name"] for p in self.people_payload()["named"]]

    def name_choices(self) -> list[str]:
        """Everyone to offer when tagging someone or adding them to a People list,
        filmed or not: the whole family tree for every login (the tree shows them
        all anyway), and for admins every named person in the faces database too.
        The page adds the names already on the videos, photos and documents."""
        if self.faces is None:
            return []
        acc = self.access()
        with self.faces.connect() as db:
            rows = db.execute("""SELECT id, name, hidden, merged_into FROM person
                                 WHERE name <> ''""").fetchall()
        tree = self.faces.related_ids()
        names = {name_key(r[1]): r[1] for r in rows
                 if r[3] is None and (r[0] in tree or ((acc is None or acc.admin) and not r[2]))}
        return sorted(self.seen(names.values()), key=str.lower)

    def spelling(self, name: str, scene: dict | None = None) -> str:
        """The name to store for a typed name: the spelling everyone already uses
        ("gilbert" -> "Gilbert"), else the person whose full, birth (maiden) or other
        name it is ("Josephine Ellsworth" -> "Josephine Calloway"), else the name as typed."""
        key = name_key(name)
        for known in [*(self.shown(scene)["people"] if scene else ()),
                      *(p["name"] for p in self.faces.people())]:
            if name_key(known) == key:
                return known
        other = self.faces.alias_of(name)
        if other and other in self.known_names():
            return other
        return name

    def people_with_aliases(self) -> dict:
        """The People list, each named person with the other names they go by."""
        data = self.people_payload()
        if self.faces is None:
            return data
        aka = {name_key(n): names for n, names in self.faces.aliases().items()}
        return {**data, "named": [{**p, "aka": aka[name_key(p["name"])]}
                                  if name_key(p["name"]) in aka else p for p in data["named"]]}

    # Fingerprints closer than this are probably the same person. Immich's own
    # default for grouping faces is a cosine distance of 0.5, i.e. this value.
    LOOK_ALIKE = 0.5

    @staticmethod
    def cosine(a: list[float], b: list[float]) -> float:
        dot = sum(x * y for x, y in zip(a, b))
        na = sum(x * x for x in a) ** 0.5
        nb = sum(y * y for y in b) ** 0.5
        return dot / (na * nb) if na and nb else 0.0

    def suggest_names(self, faces: list[dict]) -> dict[int, str]:
        """For unnamed faces in one video: the name of the most alike named face in
        the same video, when close enough and nobody said it is not them."""
        named = [f for f in faces if f["name"]]
        unnamed = [f for f in faces if not f["name"] and not f["locked"]]
        if not named or not unnamed:
            return {}
        vectors = self.faces.embeddings([f["id"] for f in named + unnamed])
        rejected = self.faces.rejections([f["id"] for f in unnamed])
        out = {}
        for f in unnamed:
            if f["id"] not in vectors:
                continue
            best, best_name = self.LOOK_ALIKE, None
            for g in named:
                if g["id"] in vectors and name_key(g["name"]) not in rejected.get(f["id"], ()):
                    score = self.cosine(vectors[f["id"]], vectors[g["id"]])
                    if score >= best:
                        best, best_name = score, g["name"]
            if best_name:
                out[f["id"]] = best_name
        return out

    def look_alikes(self, scene: dict, face: dict, group: int | None) -> list[dict]:
        """Unnamed faces in this video that are probably the same person as ``face``
        (just named): in the same unnamed group it was in (``group``), or with a
        fingerprint close to its own. Best first; locked faces and faces someone
        said are not this person are left out."""
        stills, video, found = self._scene_found(scene)
        where = {}
        for i, p in enumerate(stills):
            for f in found[p]:
                where[f["id"]] = (f, i)
        for f in (found.get(video, []) if video else []):
            where[f["id"]] = (f, None)
        others = [f for f, _ in where.values()
                  if f["id"] != face["id"] and not f["name"] and not f["locked"]]
        if not others:
            return []
        vectors = self.faces.embeddings([face["id"]] + [f["id"] for f in others])
        rejected = self.faces.rejections([f["id"] for f in others])
        mine, key = vectors.get(face["id"]), name_key(face["name"])
        out = []
        for f in others:
            if key in rejected.get(f["id"], ()):
                continue
            score = self.cosine(mine, vectors[f["id"]]) if mine and f["id"] in vectors else None
            same_group = group is not None and f["person_id"] == group
            if same_group or (score is not None and score >= self.LOOK_ALIKE):
                item = self.public_face(f)
                item["still"] = where[f["id"]][1]
                item["score"] = round(score if score is not None else 1.0, 3)
                out.append(item)
        return sorted(out, key=lambda f: -f["score"])

    def scenes_for_paths(self, paths) -> dict[str, list[str]]:
        """Which scenes each faces-database path (a still or a scene video) belongs to."""
        self.library.refresh()
        scenes = self.library.scenes
        cached = getattr(self, "_path_map", None)
        if cached is None or cached[0] is not scenes:  # rebuilt when the library reloads
            index: dict[str, list[str]] = {}
            for scene in list(scenes.values()):
                mine = set(self.still_paths(scene))
                if scene.get("_video"):
                    mine.add(str(scene["_video"]))
                for p in mine:
                    index.setdefault(p, []).append(scene["id"])
            self._path_map = cached = (scenes, index)
        out = {p: cached[1][p] for p in {str(p) for p in paths} if p in cached[1]}
        acc = self.access()
        if acc is not None:  # a login only reaches (names, counts) faces on videos it may see
            hidden = acc.hidden_scenes()
            if hidden:
                out = {p: [s for s in sids if s not in hidden] for p, sids in out.items()}
                out = {p: sids for p, sids in out.items() if sids}
        return out

    def group_elsewhere(self, scene: dict, group: int | None) -> dict | None:
        """The rest of an unnamed group of look-alike faces on other family videos."""
        if group is None:
            return None
        faces = self.faces.unnamed_group(group)
        if not faces:
            return None
        homes = self.scenes_for_paths(f["path"] for f in faces)
        ids, videos = [], set()
        for f in faces:
            sids = [sid for sid in homes.get(f["path"], []) if sid != scene["id"]]
            if sids:
                ids.append(f["id"])
                videos.update(sids)
        return {"group": group, "faces": len(ids), "videos": len(videos)} if ids else None

    def sync_paths(self, paths, user: str, named: list[str], skip: str | None = None,
                   follows: str | None = None) -> list[dict]:
        """sync_people for every video these faces sit on; returns those videos as
        shown, so the browser can refresh them."""
        sids = {sid for v in self.scenes_for_paths(paths).values() for sid in v} - {skip}
        out = []
        comments = None
        for sid in sorted(sids):
            scene = self.library.get(sid)
            if scene is not None:
                self.sync_people(sid, scene, user, named, follows)
                if not self.scene_visible(sid):
                    continue  # kept in step, but not this login's to see
                if comments is None:
                    comments = self.store.comments()
                shown = self.shown_out(scene)
                shown["comments"] = comments.get(sid, [])
                out.append(shown)
        return out
