"""Photos as a login sees them, their info panel, naming a face on a photo.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

from pathlib import Path

from .. import photos as photos_mod
from ..store import name_key

MAX_FRAME_MS = 24 * 3600 * 1000  # no video is longer: the latest time a drawn box may claim


class Photos:
    """Photos."""

    # ---- photos (homevideo.site.photos) -------------------------------------

    def photos_on(self) -> bool:
        """Whether this login has a Photos page: admins whenever photos are set
        up; anyone else only when there is a photo they may see: their own, one shared
        by its owner, or one an admin shared once photos are on for the family (else
        no hint photos exist)."""
        if self.photos is None:
            return False
        acc = self.access()
        if acc is None or acc.admin:
            return True
        if not self.photos.ready():  # don't make the library wait for the first build
            self.photos.catalog(wait=False)
            sees = self.photo_test()
            return any(item.startswith("photo:") and sees(item[6:]) for item in {**acc.rules, **acc.owners})
        return bool(self.visible_photos())

    def photo_test(self):
        """A test for photo ids: whether this login may see that one. Photos that are
        nobody's reach the other logins only once an admin turned photos on for them;
        what belongs to someone goes by its own rule alone."""
        acc = self.access()
        if acc is None:
            return lambda _: True
        on = acc.admin or self.store.setting("photos_family") == "1"
        return lambda mid: acc.photo(mid) and (on or f"photo:{mid}" in acc.owners)

    def visible_photos(self, name: str | None = None, wait: bool = True) -> list[dict]:
        """Photos this login may see, newest first (of ``name``, when given: a face
        of theirs; for logins other than admins only faces a person confirmed).
        ``wait=False``: none yet while the photo catalog is first being built."""
        if self.photos is None:
            return []
        sees = self.photo_test()
        if self.is_hidden(name):
            return []
        out = []
        for photo in self.photos.catalog(wait=wait).values():
            if not sees(photo["id"]):
                continue
            if name and not self.photo_shows(photo, name):
                continue
            out.append(self.photo_seen(photo))
        said = self.store.photo_dates()
        if said and any(p["id"] in said for p in out):  # (the catalog goes by what the photos say)
            out.sort(key=lambda p: (self.photo_when(p)["date"] or "", p["id"]), reverse=True)
        return out

    def photo_shows(self, photo: dict, name: str) -> bool:
        """Whether this login is told that this person is on the photo."""
        acc, key = self.access(), name_key(name)
        admin = acc is None or acc.admin
        return any(f["name"] and name_key(f["name"]) == key and (admin or f["locked"])
                   for f in self._told_faces(photo))

    def _told_faces(self, photo: dict) -> list[dict]:
        """The photo's faces without, of a photo that is somebody's own, those nobody has
        confirmed: they are for its owner and the keeper. The owner may have told who
        someone is on photos that they kept private, and then shared this one."""
        acc = self.access()
        owner = acc.owners.get(f"photo:{photo['id']}") if acc else None
        if owner is None or acc.username in (owner, acc.keeper):
            return photo["faces"]
        return [f for f in photo["faces"] if f["locked"]]

    def photo_seen(self, photo: dict) -> dict:
        """The photo without the faces this login isn't told of (`_told_faces`) and those of
        people it may not see."""
        if not photo["faces"]:
            return photo
        faces = self._told_faces(photo)
        if self.hidden_people():
            faces = self.seen_faces(faces)
        return photo if len(faces) == len(photo["faces"]) else {**photo, "faces": faces}

    def photo_when(self, photo: dict) -> dict:
        """When a photo is from: what the family said of it, else what it says itself."""
        said = self.store.photo_dates().get(photo["id"])
        if said is None:
            return {"date": photo.get("taken_at")}
        return {"date": said[0]} | ({"approximate": True} if said[1] else {})

    def photo_brief(self, photo: dict) -> dict:
        when = self.photo_when(photo)
        out = {"id": photo["id"], "taken_at": when["date"], "w": photo["w"],
               "h": photo["h"]}
        if when.get("approximate"):
            out["approximate"] = True
        if photo.get("live"):
            out["live"] = True
        if photo.get("clip"):  # a video from a phone or camera, not a picture
            out["clip"] = True
            # Which frame its picture is: the page asks for the picture by it, so a
            # picture and the boxes sent with it are always of the same frame.
            out["cover_ms"] = photo["cover_ms"]
        return out

    def share_people(self) -> dict[str, str]:
        """The photo-sharing list ({name key: name}: whose photos are suggested for
        sharing) as this login is sent it and shown suggestions from it: without
        the people it may not see (an admin can be left out of a person too)."""
        people = self.store.photo_people(self.people_index()["now"])
        hidden = self.hidden_people()
        return people if not hidden else {k: n for k, n in people.items() if not hidden.has(n)}

    def share_person(self, name: str, on: bool, user: str) -> None:
        """Put a name on the photo-sharing list or take it off. A known person's
        name: the list keeps the person (site.db ``photo_people_ids``), so they
        stay on it through a rename, a merge and its undo, and another label."""
        index = self.people_index()
        self.store.set_photo_person(name, on, user, index["ids"].get(name_key(name)),
                                    index["now"])

    def follow_photos(self, follows: dict[str, dict] | None = None, by: str | None = None,
                      dry: bool = False) -> dict[str, list[str]]:
        """Share the photos of a person with the login that is theirs
        (`Store.photo_follows`), after the faces in the catalog, the sorting of
        the photos or a photo's own rule changed and after an admin chose whose photos go
        to whom. A photo is of someone when a person
        confirmed their face in it: a guess shares nothing, and a face that is taken off
        them ends the sharing. Left out: screenshots, photographed papers, a picture not
        sorted yet (`sort-photos` says it is neither), all but one of a group of repeats, and
        every repeat of a photo an admin keeps from that login. Where an admin or an owner has said who
        sees a photo, that stands (`Store.share_followed`)."""
        if self.photos is None or self.faces is None or not self.photos.ready():
            return {}
        # One at a time, each going by what is so once it is its turn: whoever changes
        # something and then calls this has the last word over one that began before.
        with self._following:
            changes = self._follow_photos(follows, by, dry)
            if changes and not dry:
                self._followed = {**self._followed, **dict.fromkeys(changes, self._follow_no + 1)}
                self._follow_no += 1
        return changes

    def followed_rules(self) -> dict[str, dict | None]:
        """{item: its rule now} of the photos that `follow_photos` shared or took back since
        this request began, for an admin: the answer to whatever they changed says so
        (`send_json`). Whoever's look did it: one in the background may have been first to
        see what this request changed."""
        since, acc = getattr(self._req, "followed", self._follow_no), self.access()
        if since == self._follow_no or acc is None or not acc.admin:
            return {}
        items = [i for i, no in self._followed.items() if no > since]
        rules = self.store.visibility()
        return {i: {k: rules[i][k] for k in ("level", "logins")} if i in rules else None
                for i in sorted(items) if acc.can_see(i)}

    def _follow_photos(self, follows, by, dry) -> dict[str, list[str]]:
        if follows is None:
            follows = self.store.photo_follows()
        into = self.people_index()["into"]  # (somebody merged away is who they became)
        catalog, classes = self.photos.catalog(wait=False), self.photos.classes
        chosen = self.store.photo_highlights() if classes else {}

        def fits(photo: dict) -> bool:
            if classes is None or photo.get("clip"):  # (videos are never sorted)
                return True
            entry = classes.get(photo["id"])
            return entry is not None and classes.effective(entry, chosen.get(photo["id"])) not in (
                "Screenshots", "Documents & receipts")

        def work(decided: dict[str, dict | None]) -> dict[str, set[str]]:
            out: dict[str, set[str]] = {}
            for login, follow in follows.items():
                person = into.get(follow["person_id"], follow["person_id"])
                theirs = {mid for mid, p in catalog.items() if fits(p) and any(
                    f["locked"] and into.get(f["person_id"], f["person_id"]) == person for f in p["faces"])}
                for mid in theirs:
                    same = classes.similar(mid) if classes else []
                    if same and next(m for m in same if m in theirs) != mid:
                        continue
                    kept = (decided[f"photo:{m}"] for m in same if f"photo:{m}" in decided)
                    if any(not r or r["level"] != "family" and login not in r["logins"] for r in kept):
                        continue
                    out.setdefault(f"photo:{mid}", set()).add(login)
            return out
        by = by or next((f["by"] for f in follows.values()), None) or self.store.keeper()
        return self.store.share_followed(work, by, dry) if by else {}

    def photo_public(self, photo: dict, share_keys=None) -> dict:
        """A photo as this login is told about it: names only from faces a person
        confirmed, except for admins (who also see guesses, marked, and the rule
        on the photo and whether the share list suggests it)."""
        acc = self.access()
        admin = acc is None or acc.admin
        # (A face found on another frame of a video than its picture has no box here.)
        faces = [{**({} if f.get("off") else {"box": [round(v, 4) for v in f["box"]]}),
                  "name": f["name"], **({"guess": not f["locked"]} if admin else {})}
                 for f in photo["faces"] if f["name"] and (admin or f["locked"])]
        out = {**self.photo_brief(photo), "kind": "image", "faces": faces,
               "people": list(dict.fromkeys(f["name"] for f in faces))}
        out["people_ids"] = self.person_ids(out["people"])
        caption = self.store.photo_captions().get(photo["id"])
        if caption:
            out["caption"] = caption
        title = self.photo_title(photo["id"])
        if title:
            out["title"] = title
        out.update(self.who_sees(f"photo:{photo['id']}"))
        if admin and share_keys is not None:
            out["candidate"] = "owner" not in out and self.photos.is_candidate(photo, share_keys)
        return out

    def photos_payload(self, person: str | None, show: str, offset: int, limit: int) -> dict:
        """GET /api/photos. ``show`` (admins): all | review (suggested by the share
        list, nobody decided yet) | shared (family or chosen logins) | private."""
        if not self.photos_on():
            return {"on": False, "total": 0, "offset": 0, "people": [], "photos": []}
        acc = self.access()
        admin = acc is None or acc.admin
        photos = self.visible_photos()
        share_keys = set(self.share_people()) if admin else None
        rules = self.store.visibility() if admin else {}
        owned = acc.owners if acc else {}  # (nothing an admin decides about)
        if admin and show != "all":
            def keep(p):
                rule = rules.get(f"photo:{p['id']}")
                if show == "review":
                    return (rule is None and f"photo:{p['id']}" not in owned
                            and self.photos.is_candidate(p, share_keys))
                if show == "shared":
                    return rule is not None and rule["level"] in ("family", "logins")
                if show == "private":
                    # ("Only me": not what somebody else keeps private.)
                    whose = owned.get(f"photo:{p['id']}")
                    return whose in (None, acc.username if acc else None) and (
                        rule["level"] == "private" if rule else whose is not None)
                return True
            photos = [p for p in photos if keep(p)]
        counts: dict[str, list] = {}
        for p in photos:
            for f in p["faces"]:
                if f["name"] and (admin or f["locked"]):
                    entry = counts.setdefault(name_key(f["name"]), [f["name"], set()])
                    entry[1].add(p["id"])
        if person:
            key = name_key(person)
            photos = [p for p in photos if any(
                f["name"] and name_key(f["name"]) == key and (admin or f["locked"])
                for f in p["faces"])]
        people = sorted(({"name": n, "count": len(ids)} for n, ids in counts.values()),
                        key=lambda e: (-e["count"], e["name"].lower()))
        for entry, pid in zip(people, self.person_ids(e["name"] for e in people)):
            if pid is not None:  # who they are, as in the People list
                entry["id"] = pid
        out = {"on": True, "total": len(photos), "offset": offset, "people": people,
               "photos": [self.photo_public(p, share_keys) for p in photos[offset:offset + limit]]}
        if admin:
            out["share_people"] = sorted(self.share_people().values(), key=str.lower)
            out["family_on"] = self.store.setting("photos_family") == "1"
            out["review_count"] = sum(
                1 for p in self.visible_photos()
                if f"photo:{p['id']}" not in rules and f"photo:{p['id']}" not in owned
                and self.photos.is_candidate(p, share_keys))
        return out

    def photo_class(self, media_id: int) -> dict | None:
        """Admins: where the photo is filed (serve --photo-classes): cat (what the site
        uses: Highlights are "Essential"), auto (the classifier's, None if it doesn't
        know the photo yet), why, override (the admin's choice, None = none) and
        similar (its group of similar shots, kept one first, only photos here)."""
        classes = self.photos.classes if self.photos is not None else None
        if classes is None:
            return None
        from ..photos import PhotoClasses
        entry = classes.get(media_id)
        override = self.store.photo_highlights().get(media_id)
        return {"cat": PhotoClasses.effective(entry, override),
                "auto": entry["cat"] if entry else None,
                "why": entry["why"] if entry else "",
                "override": override,
                "similar": self.visible_similar(classes, media_id)}

    def visible_similar(self, classes, media_id: int) -> list[int]:
        """The photo's similar shots this login may see (an admin's private photo
        stays hidden from another admin, as everywhere); [] if fewer than two."""
        catalog = self.photos.catalog()
        acc = self.access()
        out = [m for m in classes.similar(media_id)
               if m in catalog and (acc is None or acc.photo(m))]
        return out if len(out) > 1 else []

    def photo_info(self, media_id: int) -> dict | None:
        """The info panel for one photo: what its file says (date and time, camera,
        lens, settings, caption, keywords, size), who is in it with their boxes (0-1
        of the upright picture) and, for admins only, where: GPS and the nearest
        town. Other logins see only confirmed names, as everywhere else."""
        photo = self.photo_for(media_id)
        if photo is None:
            return None
        acc = self.access()
        admin = acc is None or acc.admin
        out = dict(self.photos.details(photo))
        gps = out.pop("gps", None)
        if admin and gps:
            out["gps"] = gps
            near = self.places.nearest(gps["lat"], gps["lon"])
            if near:
                out["place"] = near
        out.setdefault("w", photo.get("w"))
        out.setdefault("h", photo.get("h"))
        # (``caption`` is what the file itself says; this is what the family wrote.)
        out["family_caption"] = self.store.photo_captions().get(media_id, "")
        said = self.store.photo_dates().get(media_id)
        if said is not None:  # (``taken`` is what the file says)
            out["when"] = {"date": said[0], "approximate": said[1]}
        out["title"] = self.photo_title(media_id) or ""
        out["library"] = photo.get("library") if admin else None
        out["live"] = bool(photo.get("live"))
        if photo.get("clip"):
            out["clip"] = True
            out["cover_ms"] = photo["cover_ms"]  # the frame the boxes below are on
            if admin:  # what is kept of it: the original and the copies made
                out["versions"] = self.photos.versions(photo)
        if admin:
            cls = self.photo_class(media_id)
            if cls is not None:
                out["cls"] = cls
        out["faces"] = [{"id": f["id"], "name": f["name"],
                         **({} if f.get("off") else {"box": f["box"]}),
                         **({"guess": not f["locked"]} if admin else {})}
                        for f in photo["faces"] if admin or (f["locked"] and f["name"])]
        return out

    def tag_photo(self, media_id: int, data: dict, who: str) -> dict:
        """POST /api/photo/<id>/faces: name a face on the photo ({face, name}; name
        null = "not this person") or put someone on it with a box drawn around
        them ({box, name}; on a video also ``at``, the time in ms of the picture
        the box was drawn on), e.g. far away where no face was found. Returns the
        undo batch and the photo's details as they are now. LookupError when the
        photo (or the face on it) isn't there for this login, ValueError when the
        request is wrong."""
        photo = self.photo_for(media_id)
        if photo is None or self.faces is None:
            raise LookupError("no such photo")
        name = data.get("name")
        if name is not None:
            name = " ".join(str(name).split())[:80]
            if not name:
                raise ValueError("a name is needed")
            name = self.spelling(name)
        if data.get("face") is not None:
            try:
                face_id = int(data["face"])
            except (TypeError, ValueError):
                raise ValueError("face must be a face id") from None
            if face_id not in {f["id"] for f in photo["faces"]} or self.out_of_reach([face_id]):
                raise LookupError("no such face on this photo")
            batch = (self.faces.assign(face_id, name, who) if name
                     else self.faces.reject(face_id, who))
        else:
            box = data.get("box")
            if not name:
                raise ValueError("a name is needed")
            if not (isinstance(box, list) and len(box) == 4
                    and all(isinstance(v, (int, float)) for v in box)):
                raise ValueError("box must be [x1, y1, x2, y2] (fractions)")
            # On a video the box was drawn on its picture, and it belongs to the
            # frame that picture was of. The page says which (``at``): the cover
            # can move between the look and the save (faces found elsewhere in
            # the meantime), and the box must not follow it onto another frame.
            # Without ``at`` it is the cover as it is now.
            clip = bool(photo.get("clip"))
            at = None
            if clip:
                at = data.get("at", photo["cover_ms"])
                if isinstance(at, bool) or not isinstance(at, int) or not 0 <= at <= MAX_FRAME_MS:
                    raise ValueError("at must be the picture's time in the video (ms)")
            face_id, batch = self.faces.add_face(photo["path"], box, who, name=name,
                                                 media_kind="video" if clip else "image",
                                                 frame_ms=at)
        self.photos.refresh_faces([media_id])
        return {"batch": batch, "face": face_id, "info": self.photo_info(media_id)}

    def photo_clip(self, media_id: int, plays=()) -> dict | None:
        """GET /api/photo/<id>/clip: which version of a video this browser gets
        and whether it is there. ``plays``: what the browser says of itself
        (``mov``, ``hevc``: it plays those; ``big``: a large screen). One that can
        take the original as it is gets it ({state: ready, version: original}):
        nothing is made. A large screen that can't gets the bigger copy where one
        is kept (version: play-1080). Anyone else gets the copy any browser plays
        ({state: ready | making | failed, version: play}; asking starts it being
        made). ``src`` is where to play it from, once ready. None when this login
        may not see it or it is a picture."""
        photo = self.photo_for(media_id)
        if photo is None or not photo.get("clip"):
            return None
        plays = set(plays or ())
        if self.photos.plays_original(photo, plays):
            return {"state": "ready", "version": "original",
                    "src": f"/media/photo/{media_id}/clip/original"}
        if "big" in plays and self.photos.play_copy(photo, "play-1080") is not None:
            return {"state": "ready", "version": "play-1080",
                    "src": f"/media/photo/{media_id}/clip/play-1080"}
        state = self.photos.clip(photo)[0]
        return {"state": state, "version": "play",
                **({"src": f"/media/photo/{media_id}/clip"} if state == "ready" else {})}

    def photo_clip_file(self, media_id: int, kind: str = "play") -> tuple[Path, str] | None:
        """GET /media/photo/<id>/clip[/<kind>]: the file of one version of a video
        and its type, None when this login may not see the video, it is a picture,
        or that version is not there (a copy still being made, or never made)."""
        photo = self.photo_for(media_id)
        if photo is None or not photo.get("clip"):
            return None
        if kind == "original":
            ctype = photos_mod.VIDEO_TYPES.get(Path(photo["path"]).suffix.lower())
            if ctype is None or not self.photos.under_roots(photo["path"]):
                return None
            return Path(photo["path"]), ctype
        if kind == "play":
            found = self.photos.clip(photo)
            return (found[1], "video/mp4") if found[0] == "ready" else None
        if kind in photos_mod.COPIES:  # (a bigger copy is never made on a request)
            path = self.photos.play_copy(photo, kind)
            return (path, "video/mp4") if path is not None else None
        return None

    def photo_for(self, media_id: int) -> dict | None:
        """The photo, or None when it isn't one or this login may not see it."""
        if self.photos is None:
            return None
        photo = self.photos.catalog().get(media_id)
        if photo is None:
            return None
        return self.photo_seen(photo) if self.photo_test()(media_id) else None
