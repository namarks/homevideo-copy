"""Photos on the family site (``serve --photos-root DIR``).

The photos are the pictures the faces database knows (``media`` rows of kind
``image`` that live under one of the photo roots: iCloud originals and the
Apple Photos backup, not the tape stills). Nothing here decides who sees a
photo; ``access.Access`` does (a photo with no rule is for admins only).

``candidates`` are the photos an admin is offered to share: a face of someone
on the share list (site.db ``photo_people_ids``, and ``photo_people`` for names that
are nobody's in the faces database) that a person confirmed (locked:
named in Apple Photos, by hand in Immich, or on the site). Machine guesses
never make a photo a candidate. Nothing is shared until an admin says so.

Pictures are served as JPEGs made once and kept in ``cache_dir`` (``sips`` on
a Mac, which reads HEIC; else ffmpeg), never the original file. With
``immich_thumbs`` (Immich's thumbs folder) a grid thumbnail is Immich's own,
already made, so a page of photos needs no converting at all.

Live Photos: the motion half is a hidden ``video`` row next to the picture (same
folder and name, maybe with ``_HEVC``: ``IMG_1.HEIC`` + ``IMG_1.MOV``). The photo
carries its path as ``live``; ``live_clip`` turns it into a small H.264 MP4 on
the first play (any browser plays that) and keeps it. Nobody sees the clip on
its own: it is served only through its photo, so the photo's visibility rule
covers it, and it never counts as a video.

Videos from a phone or camera (a visible ``video`` row under a photo root) are in
the catalog too, marked ``clip``. Their picture is the frame their faces sit on
(``cover_ms``: the time most of the video's faces carry, one second in when none
says; always the site's own picture, never Immich's, which kept no time), so a
box is drawn where the face is. A face found on another frame, or on none that
is known, is ``off``: it still names who is in the video, but it has no place on
the picture. ``clip`` gives a playback copy any browser plays
(phones record HEVC, often HDR, in a .MOV), made once in the background and kept.
Like a Live Photo's motion it is served only through its catalog entry, so the
same rule decides who sees it.

Speed matters here: a grid asks for a hundred pictures at once on a Mac that
may be busy scanning faces. So a picture already made is answered without
touching the NAS or the faces database, and the catalog is rebuilt in the
background (at most once a minute) while the old one keeps answering.
"""

from __future__ import annotations

import filecmp
import glob
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import threading
import time
from collections import Counter
from pathlib import Path

from . import exif
from .colours import Colours, colour_of
from .store import name_key

SIZES = {"thumb": 480, "large": 2048}  # documents and recipes: pages stay readable
# Photos: 1600 px is sharper than Immich's 1440 px preview and takes
# about two thirds of the space of 2048.
# ``screen`` fills a 4K television: made only when one asks (the apps), never ahead,
# and not while this disk is short of room (SCREEN_FREE).
PHOTO_SIZES = {"thumb": 480, "large": 1600, "screen": 2880}
SCREEN_FREE = 10 * 1024 ** 3


def parse_window(text: str) -> tuple[int, int]:
    """"08:30-21:30" -> (510, 1290), minutes after local midnight. A span that
    wraps midnight ("22:00-06:00") is allowed. Raises ValueError otherwise."""
    def minutes(hm: str) -> int:
        h, _, m = hm.strip().partition(":")
        h, m = int(h), int(m or 0)
        if not (0 <= h <= 24 and 0 <= m < 60) or h * 60 + m > 1440:
            raise ValueError(f"not a time: {hm!r}")
        return h * 60 + m
    a, b = text.split("-")
    return minutes(a), minutes(b)


def in_window(span: tuple[int, int] | None, t) -> bool:
    """Is local time ``t`` (a struct_time) inside ``span`` (parse_window; None =
    always)? A span may run over midnight."""
    if span is None:
        return True
    now = t.tm_hour * 60 + t.tm_min
    start, end = span
    return start <= now < end if start <= end else (now >= start or now < end)


class Photos:
    REBUILD_EVERY = 60.0  # seconds: a changed catalog is rebuilt at most this often
    COVER_MS = 1000  # a video's picture when no face of it says where it was found

    def __init__(self, faces, roots: list[Path], cache_dir: Path,
                 immich_thumbs: Path | None = None, versions_root: Path | None = None):
        self.faces = faces
        self.roots = [Path(r) for r in roots]
        self.cache_dir = Path(cache_dir)
        self.colours = Colours(self.cache_dir / "colours.txt")
        # Where the playback copies of videos are kept (``serve --versions-root``,
        # e.g. a folder on the NAS); None keeps them in the cache, as pictures are.
        self.versions_root = Path(versions_root) if versions_root else None
        self.immich_thumbs = Path(immich_thumbs) if immich_thumbs else None
        # How to ask the faces database whether anything changed; the site sets
        # this to its own reused-for-a-moment version (App.faces_version).
        self.version = faces.version
        self._lock = threading.Lock()
        self._build_lock = threading.Lock()
        self._checking = threading.Lock()  # one "has anything changed?" at a time
        self._cache = None  # (faces version, catalog, built at)
        self._rebuilding = False
        self._slots = threading.Semaphore(2)
        # The viewer's big picture never queues behind a grid's thumbnails.
        self._big_slots = threading.Semaphore(2)
        self._keys: dict[str, threading.Lock] = {}
        self._made: dict[tuple[int, str], Path] = {}  # pictures known to be ready
        self._details: dict[int, dict] = {}  # media id -> what its file says
        self._immich: dict[str, str | None] = {}  # asset id -> its Immich thumbnail
        # Playback copies of videos: one is made at a time, apart from the pictures.
        self._clip_slot = threading.Semaphore(1)
        self._clips: dict[int, tuple[str, float]] = {}  # media id -> ("making" | "failed", when)
        # What the classifier said (PhotoClasses, serve --photo-classes); None = no Highlights.
        self.classes = None
        # Called after something it goes by may have changed: the faces in the catalog, the
        # classifier's file, who may see a photo (App.follow_photos).
        self.changed = dict
        self._told_of = None  # which classifier's file `changed` last ran with
        self._behind = False  # it failed: again at the next look

    def tell(self) -> dict:
        """Call `changed`, and answer what it did."""
        # (Noted as it was before: a file that lands meanwhile is told of next time.)
        stamp = self.classes.stamp() if self.classes else None
        try:
            out = self.changed()
            self._told_of, self._behind = stamp, False
            return out
        except Exception as exc:  # (the photos themselves are fine)
            self._behind = True
            print(f"after the photo catalog changed: {exc!r}", flush=True)
            return {}

    def _key_lock(self, key: str) -> threading.Lock:
        with self._lock:
            if len(self._keys) > 1000:  # drop the ones nobody holds
                self._keys = {k: v for k, v in self._keys.items() if v.locked()}
            return self._keys.setdefault(key, threading.Lock())

    def under_roots(self, path: str) -> bool:
        p = Path(path)
        for root in self.roots:
            try:
                p.relative_to(root)
                return True
            except ValueError:
                continue
        return False

    def ready(self) -> bool:
        """Whether the catalog is built (a first build takes a while on a busy Mac)."""
        return self._cache is not None

    def catalog(self, wait: bool = True) -> dict[int, dict]:
        """media id -> {"id", "path", "taken_at", "w", "h", "immich", "faces": [{"id",
        "box", "person_id", "name", "locked"}]}, newest first. After a change in the
        faces database the old catalog keeps answering while a new one is built in
        the background (a face scan writes all the time; nobody should wait on it).
        ``wait=False`` answers {} while the very first build is still going."""
        cached = self._cache
        if cached is None:
            if not wait:  # don't hold up a page: build it in the background
                self._rebuild_soon(None)
                return {}
            with self._build_lock:  # the very first time everyone waits for one build
                built = self._cache is None
                if built:
                    version = self.version()
                    self._cache = (version, self._build(), time.monotonic())
            if built:
                self.tell()
            return self._cache[1]
        if (time.monotonic() - cached[2] >= self.REBUILD_EVERY and not self._rebuilding
            and self._checking.acquire(blocking=False)):
            # One request looks (the rest answer from the catalog they have), and
            # an unchanged answer counts as fresh for another REBUILD_EVERY: before,
            # every request after the first minute asked the faces database again.
            try:
                cached = self._cache
                if time.monotonic() - cached[2] >= self.REBUILD_EVERY:
                    version = self.version()
                    if version != cached[0]:
                        self._rebuild_soon(version)
                    else:
                        if self._cache is cached:
                            self._cache = (cached[0], cached[1], time.monotonic())
                        # New photos are sorted after their faces were found.
                        if self._behind or self.classes and self.classes.stamp() != self._told_of:
                            threading.Thread(target=self.tell, daemon=True).start()
            finally:
                self._checking.release()
        return self._cache[1]

    def _rebuild_soon(self, version) -> None:
        with self._lock:
            if self._rebuilding:
                return
            self._rebuilding = True

        def run():
            try:
                with self._build_lock:
                    if version is None:  # a first build someone may have just done
                        if self._cache is not None:
                            return
                        version_now = self.version()
                    else:
                        version_now = version
                    self._cache = (version_now, self._build(), time.monotonic())
                self.tell()
            except Exception as exc:  # keep the old one; try again later
                print(f"photo catalog rebuild failed: {exc}", flush=True)
                if self._cache:
                    self._cache = (self._cache[0], self._cache[1], time.monotonic())
            finally:
                self._rebuilding = False
        threading.Thread(target=run, daemon=True).start()

    def _build(self) -> dict[int, dict]:
        photos: dict[int, dict] = {}
        with self.faces.connect() as db:
            rows = db.execute("""SELECT id, path, taken_at, width, height, immich_asset_ids,
                                        library, kind
                                 FROM media WHERE kind IN ('image', 'video') AND hidden = 0
                                 ORDER BY taken_at DESC, id DESC""").fetchall()
            for r in rows:
                if self.under_roots(r["path"]):
                    try:
                        immich = [a for a in json.loads(r["immich_asset_ids"] or "[]")
                                  if isinstance(a, str)]
                    except ValueError:
                        immich = []
                    photos[r["id"]] = {"id": r["id"], "path": r["path"],
                                       "taken_at": r["taken_at"], "w": r["width"],
                                       "h": r["height"], "immich": immich, "faces": [],
                                       "library": r["library"]}
                    if r["kind"] == "video":
                        photos[r["id"]]["clip"] = True
            motion = live_halves(r["path"] for r in db.execute(
                "SELECT path FROM media WHERE kind = 'video' AND hidden = 1"))
            for photo in photos.values():
                clip = None if photo.get("clip") else motion.get(live_key(photo["path"]))
                if clip:
                    photo["live"] = clip
            merged = {r[0]: r[1] for r in db.execute(
                "SELECT id, merged_into FROM person WHERE merged_into IS NOT NULL")}
            names = {r[0]: r[1] for r in db.execute("SELECT id, name FROM person")}
            for f in db.execute("""SELECT id, media_id, person_id, locked, x1, y1, x2, y2, frame_ms
                                   FROM face WHERE deleted_at IS NULL"""):
                photo = photos.get(f["media_id"])
                if photo is None:
                    continue
                photo["faces"].append(self._face_row(f, merged, names))
        for photo in photos.values():
            self.place_cover(photo)
        return photos

    @classmethod
    def place_cover(cls, photo: dict) -> None:
        """A video's picture is the frame its faces sit on: the time most of them
        carry (the earliest of equals), ``COVER_MS`` when none says. The faces
        found elsewhere (or nobody knows where: imported, never located) are
        marked ``off``. A picture has neither."""
        if not photo.get("clip"):
            return
        times = Counter(f["ms"] for f in photo["faces"] if f["ms"] is not None)
        at = min(times, key=lambda t: (-times[t], t)) if times else cls.COVER_MS
        photo["cover_ms"] = at
        for f in photo["faces"]:
            f["off"] = f["ms"] != at

    def take_in(self, media_id: int) -> None:
        """A row that was just added, in the catalog in use at once (the full rebuild
        comes later, in the background), so whoever added it sees it."""
        with self._build_lock:  # (never while another list is being made without it)
            cached = self._cache
            if cached is None or media_id in cached[1]:
                return
            new = self._bare(media_id)
            order = lambda p: (p["taken_at"] or "", p["id"])  # noqa: E731
            rows = sorted([*cached[1].values(), new], key=order, reverse=True)
            self._cache = (cached[0], {p["id"]: p for p in rows}, cached[2])

    def _bare(self, media_id: int) -> dict:
        """A photo as the catalog has it, without its faces."""
        with self.faces.connect() as db:
            r = db.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
        new = {"id": r["id"], "path": r["path"], "taken_at": r["taken_at"], "w": r["width"],
               "h": r["height"], "immich": [], "faces": [], "library": r["library"]}
        if r["kind"] == "video":
            new["clip"] = True
        self.place_cover(new)
        return new

    def can_forget(self, media_id: int) -> bool:
        """Whether the copies made of it can be reached, to be removed."""
        root = self.versions_root
        return root is None or root.is_dir() or not any(
            Path(r["path"]).is_relative_to(root) for r in self.faces.versions(media_id).values())

    def forget(self, media_id: int) -> None:
        """A photo or video that is gone for good: out of the catalog in use, and the
        pictures and copies made of it."""
        with self._build_lock:
            cached = self._cache
            # (Also with no catalog yet: the site has just started.)
            photo = self._bare(media_id)
            if cached and media_id in cached[1]:
                self._cache = (cached[0], {k: p for k, p in cached[1].items() if k != media_id}, cached[2])
        noted = self._covers(photo)
        for ms in [*noted_covers(noted), None] if photo.get("clip") else [None]:
            for size in ("screen", "large", "thumb"):  # (a thumb may be being made of the large one)
                self.cached(photo if ms is None else {**photo, "cover_ms": ms}, size).unlink(missing_ok=True)
        noted.unlink(missing_ok=True)
        for kind in COPIES if photo.get("clip") else ():
            while path := self.play_copy(photo, kind):  # (one may be in either place)
                path.unlink()
        for key in [k for k in list(self._made) if k[0] == media_id]:
            self._made.pop(key, None)
        self.colours.forget(media_id)

    def refresh_faces(self, media_ids) -> None:
        """Read these photos' faces again into the catalog in use, right after a
        change made through the site (the full rebuild comes later, in the
        background), so the person who named a face sees it at once."""
        cached = self._cache
        if cached is None:
            return
        ids = [int(m) for m in media_ids if int(m) in cached[1]]
        if not ids:
            return
        with self.faces.connect() as db:
            merged = {r[0]: r[1] for r in db.execute(
                "SELECT id, merged_into FROM person WHERE merged_into IS NOT NULL")}
            names = {r[0]: r[1] for r in db.execute("SELECT id, name FROM person")}
            fresh: dict[int, list] = {m: [] for m in ids}
            marks = ",".join("?" * len(ids))
            for f in db.execute(f"""SELECT id, media_id, person_id, locked, x1, y1, x2, y2, frame_ms
                                    FROM face WHERE deleted_at IS NULL
                                    AND media_id IN ({marks}) ORDER BY id""", ids):
                fresh[f["media_id"]].append(self._face_row(f, merged, names))
        for m, faces in fresh.items():
            cached[1][m]["faces"] = faces
            self.place_cover(cached[1][m])
        self.tell()

    def refresh_people(self, person_ids) -> None:
        """refresh_faces for the photos with a face of these people (their own
        rows, merged away or not): after they were renamed, merged or told apart
        another way, so no photo goes on under a name that is nobody's now."""
        cached = self._cache
        ids = sorted({int(i) for i in person_ids})
        if cached is None or not ids:
            return
        with self.faces.connect() as db:
            media = [r[0] for r in db.execute(
                f"""SELECT DISTINCT media_id FROM face WHERE deleted_at IS NULL
                    AND person_id IN ({",".join("?" * len(ids))})""", ids)]
        self.refresh_faces(media)

    def refresh_paths(self, paths) -> None:
        """refresh_faces for the photos at these paths (e.g. after an undo)."""
        cached = self._cache
        if cached is None:
            return
        want = {str(p) for p in paths}
        self.refresh_faces([m for m, p in cached[1].items() if p["path"] in want])

    @staticmethod
    def _face_row(f, merged: dict, names: dict) -> dict:
        pid = f["person_id"]
        seen = set()
        while pid in merged and pid not in seen:
            seen.add(pid)
            pid = merged[pid]
        return {"id": f["id"], "box": [f["x1"], f["y1"], f["x2"], f["y2"]],
                "person_id": pid, "name": names.get(pid) or None,
                "locked": bool(f["locked"]), "ms": f["frame_ms"]}

    @staticmethod
    def people_in(photo: dict) -> list[str]:
        out, seen = [], set()
        for f in photo["faces"]:
            if f["name"] and name_key(f["name"]) not in seen:
                seen.add(name_key(f["name"]))
                out.append(f["name"])
        return out

    @staticmethod
    def is_candidate(photo: dict, share_keys) -> bool:
        return any(f["locked"] and f["name"] and name_key(f["name"]) in share_keys
                   for f in photo["faces"])

    # ---- details ------------------------------------------------------------

    def details(self, photo: dict) -> dict:
        """What the photo's own file says (homevideo.site.exif.summary) plus its file
        name and size: read from the original once, on the first ask, then kept."""
        known = self._details.get(photo["id"])
        if known is not None:
            return known
        path = Path(photo["path"])
        out: dict = {"file": path.name}
        if self.under_roots(photo["path"]):
            try:
                out["bytes"] = path.stat().st_size
            except OSError:
                return out  # not reachable now: ask again next time
            if not photo.get("clip"):  # (a video's file is not read for this)
                out.update(exif.summary(exif.read(path)))
        if len(self._details) > 5000:
            self._details.clear()
        self._details[photo["id"]] = out
        return out

    # ---- pictures ------------------------------------------------------------

    def immich_file(self, photo: dict, kind: str = "thumbnail") -> Path | None:
        """Immich's own picture of the photo: its small ``thumbnail`` (webp, about
        250 px) or its ``preview`` (JPEG, about 1440 px), if Immich made one."""
        if self.immich_thumbs is None:
            return None
        for asset in photo.get("immich") or []:
            if asset not in self._immich:
                hits = []
                if len(asset) >= 4 and all(c.isalnum() or c == "-" for c in asset):
                    # thumbs/<owner>/<aa>/<bb>/<asset>_thumbnail.webp and _preview.jpeg
                    # (older Immich wrote "-" for the "_")
                    hits = sorted(glob.glob(str(self.immich_thumbs / "*" / asset[:2]
                                                / asset[2:4] / f"{asset}*")))
                self._immich[asset] = hits
            found = next((h for h in self._immich[asset] if kind in Path(h).name), None)
            if found:
                return Path(found)
        return None

    def immich_thumbnail(self, photo: dict) -> Path | None:
        """Immich's small thumbnail, else its preview."""
        return self.immich_file(photo, "thumbnail") or self.immich_file(photo, "preview")

    def cached(self, photo: dict, size: str) -> Path:
        """Where the site's own JPEG of the photo at ``size`` is kept. Keyed on the
        file's path, not its size or time: reading those means a trip to the NAS for
        every picture, even ones already made."""
        # (A video's picture also by its time: another frame is another picture.)
        at = f"|{photo.get('cover_ms', self.COVER_MS)}|{COVER_MADE}" if photo.get("clip") else ""
        key = hashlib.sha256(f"{photo['path']}|{size}{at}".encode()).hexdigest()
        return self.cache_dir / size / key[:2] / f"{key}.jpg"

    def _covers(self, photo: dict) -> Path:
        """Where it is noted which frames of a video were its picture, a line each."""
        key = hashlib.sha256(photo["path"].encode()).hexdigest()
        return self.cache_dir / "covers" / key[:2] / f"{key}.txt"

    def picture(self, photo: dict, size: str, at: int | None = None) -> Path | None:
        """A picture of the photo at ``size`` (thumb | large | screen; a video's largest is
        ``large``, and so is a photo's while there is no room for more): Immich's thumbnail
        (thumb) or preview (large) while ``immich_thumbs`` is set and has one, else the
        site's own JPEG, made once and cached. A thumbnail is made from the cached
        large picture when there is one (no NAS trip). One that is ready is answered
        without touching the NAS. ``at`` asks for a video's picture of one frame
        (ms): the picture it has now when that is its frame, the one kept from
        when it was, else None; never a picture of another frame."""
        if size not in PHOTO_SIZES or not self.under_roots(photo["path"]):
            return None
        clip = bool(photo.get("clip"))
        if size == "screen" and (clip or not self.cached(photo, size).exists() and not self._room()):
            size = "large"
        if clip and at is not None and at != photo["cover_ms"]:
            # (Not made on request: only a frame that was the picture once is kept.)
            old = self.cached({**photo, "cover_ms": at}, size)
            return old if old.exists() else None
        made = (photo["id"], size, photo.get("cover_ms"))
        ready = self._made.get(made)
        if ready is not None:
            return ready
        # (Never Immich's picture of a video: nobody knows which frame it is, and
        # the boxes are drawn for the frame at ``cover_ms``.)
        immich = None if clip or size == "screen" else (self.immich_thumbnail(photo) if size == "thumb"
                                    else self.immich_file(photo, "preview"))
        if immich is not None and immich.exists():
            self._made[made] = immich
            return immich
        out = self.cached(photo, size)
        if out.exists():
            self._made[made] = out
            return out
        src = Path(photo["path"])
        if size == "thumb":
            big = self.cached(photo, "large")
            if big.exists():
                src = big
        slots = self._slots if size == "thumb" else self._big_slots
        with self._key_lock(out.stem), slots:  # one conversion per picture at a time
            if out.exists():
                return out
            if not src.exists():
                return None
            out.parent.mkdir(parents=True, exist_ok=True)
            # A file of its own per conversion, so nothing else can move it away.
            fd, name = tempfile.mkstemp(dir=out.parent, prefix=out.stem[:12], suffix=".part.jpg")
            os.close(fd)
            tmp = Path(name)
            before = stamp(src)
            if clip and photo["cover_ms"] not in noted_covers(noted := self._covers(photo)):
                noted.parent.mkdir(parents=True, exist_ok=True)
                with open(noted, "a", encoding="ascii") as f:
                    f.write(f"{photo['cover_ms']}\n")
            ok = (make_cover(src, tmp, PHOTO_SIZES[size], photo["cover_ms"] / 1000)
                  if clip and src == Path(photo["path"])
                  else make_jpeg(src, tmp, PHOTO_SIZES[size]))
            if not ok or not tmp.exists() or tmp.stat().st_size == 0:
                tmp.unlink(missing_ok=True)
                return None
            tmp.replace(out)
            if not unless_deleted(src, before, out):
                if clip:
                    self._covers(photo).unlink(missing_ok=True)
                return None
        self._made[made] = out
        if size == "thumb" and (colour := colour_of(out)):
            self.colours.note({photo["id"]: colour})
        return out

    def _room(self) -> bool:
        """Whether the pictures' disk has room for some that nobody needs."""
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            return shutil.disk_usage(self.cache_dir).free > SCREEN_FREE
        except OSError:
            return False

    def make_ready(self, media_id: int) -> None:
        """A video that just came gets its copy for playing now, in the background, so that
        it plays at once for whoever it is shared with (`prebuild_clips` would do it at night).
        Not while this computer's own disk is short of room, where a copy is made before it goes
        to its place: a phone can send many at once. It is made when somebody asks for it then."""
        if self._room():
            self.clip(self._bare(media_id))

    def live_clip(self, photo: dict) -> Path | None:
        """The photo's Live Photo motion as a small MP4 (H.264, at most 1440 px, with
        its sound), made on the first ask and kept; None when it has none or it
        can't be made."""
        src = photo.get("live")
        if not src or not self.under_roots(src):
            return None
        ready = self._made.get((photo["id"], "live"))
        if ready is not None:
            return ready
        out = self.live_cached(src)
        key = out.stem
        if not out.exists():
            with self._key_lock(key), self._big_slots:
                if not out.exists():
                    if not Path(src).exists():
                        return None
                    out.parent.mkdir(parents=True, exist_ok=True)
                    fd, name = tempfile.mkstemp(dir=out.parent, prefix=key[:12], suffix=".part.mp4")
                    os.close(fd)
                    tmp = Path(name)
                    if not make_mp4(Path(src), tmp) or tmp.stat().st_size == 0:
                        tmp.unlink(missing_ok=True)
                        return None
                    tmp.replace(out)
        self._made[(photo["id"], "live")] = out
        return out

    def live_cached(self, src: str) -> Path:
        """Where the motion half ``src`` of a Live Photo is kept as an MP4."""
        key = hashlib.sha256(f"{src}|live|{LIVE_MADE}".encode()).hexdigest()
        return self.cache_dir / "live" / key[:2] / f"{key}.mp4"

    # ---- videos from a phone or camera ---------------------------------------

    FAILED_FOR = 600.0  # seconds before a copy that could not be made is tried again

    def _cache_clip(self, photo: dict, kind: str = "play") -> Path:
        mark = "clip" if kind == "play" else kind
        key = hashlib.sha256(f"{photo['path']}|{mark}".encode()).hexdigest()
        return self.cache_dir / "clip" / key[:2] / f"{key}.mp4"

    def _root_name(self, root: Path) -> str:
        """A photo folder's name inside the versions folder: its own name, with
        a mark of its whole path added when another photo folder is called the
        same (two libraries both ending in ``Photos``), so no two share one."""
        if sum(1 for r in self.roots if r.name == root.name) < 2:
            return root.name
        return f"{root.name}-{hashlib.sha256(str(root).encode()).hexdigest()[:8]}"

    def _theirs(self, place: Path, photo: dict, kind: str) -> bool:
        """Whether the file at ``place`` is written down as a version of some
        OTHER video (or another kind of this one): then it is never taken for
        this video's copy, whatever its name says."""
        try:
            return bool(self.faces.version_claims(str(place)) - {(photo["id"], kind)})
        except sqlite3.Error:
            return False

    def clip_path(self, photo: dict, kind: str = "play") -> Path:
        """Where a new copy (``kind``: one of COPIES) of a video goes. With a
        versions folder: under the kind's name, at the original's own place below
        its photo folder with ``.mp4`` added (``2024/IMG_1.MOV`` ->
        ``play/2024/IMG_1.MOV.mp4``; with several photo folders each under its
        own name), so a person finds a video's copy by its name. A place that is
        already another video's (the photo folders changed since) is left to
        it: this one's name then carries its media id. Without a versions
        folder: in the cache, keyed on the path as pictures are. Where a copy
        IS, the versions table says (``play_copy``); this is only where the next
        one is put."""
        if self.versions_root is not None:
            src = Path(photo["path"])
            for root in self.roots:
                try:
                    rel = src.relative_to(root)
                except ValueError:
                    continue
                if len(self.roots) > 1:
                    rel = Path(self._root_name(root)) / rel
                place = self.versions_root / kind / rel.parent / f"{rel.name}.mp4"
                if self._theirs(place, photo, kind):
                    place = place.with_name(f"{rel.name}.{photo['id']}.mp4")
                return place
        return self._cache_clip(photo, kind)

    def _ours(self, path: Path) -> bool:
        """Whether a recorded copy is in a folder this site keeps copies in (a row
        in the database alone never makes the site send some other file)."""
        for home in (self.versions_root, self.cache_dir / "clip"):
            if home is None:
                continue
            try:
                Path(path).resolve().relative_to(home.resolve())
                return True
            except (ValueError, OSError):
                continue
        return False

    def play_copy(self, photo: dict, kind: str = "play") -> Path | None:
        """A copy of a video for playing, when there is one: the file its version
        of that ``kind`` names, else one where a new copy would go, else one in
        the cache (made before versions were kept, or before there was a versions
        folder). A file written down as another video's version is never it."""
        made = (photo["id"], "clip" if kind == "play" else kind)
        ready = self._made.get(made)
        if ready is not None:
            if ready.exists():
                return ready
            self._made.pop(made, None)  # moved or gone since
        places = []
        try:
            row = self.faces.versions(photo["id"]).get(kind)
        except sqlite3.Error:
            row = None
        if row and self._ours(Path(row["path"])):
            places.append(Path(row["path"]))
        # (Found by its place alone only when nobody else's version is that file.)
        places += [p for p in (self.clip_path(photo, kind), self._cache_clip(photo, kind))
                   if p not in places and not self._theirs(p, photo, kind)]
        for place in places:
            if place.exists():
                self._made[made] = place
                return place
        return None

    def clip(self, photo: dict, wait: bool = False, kind: str = "play") -> tuple[str, Path | None]:
        """A copy of a video in the catalog for playing (``kind``: one of COPIES;
        ``play`` is the one any browser plays): ("ready", its file), or ("making",
        None) while it is being made (asking starts that, in the background;
        ``wait`` makes it here and now), or ("failed", None) when it can't be
        made (asked again after a while) or this is no video."""
        if kind not in COPIES or not photo.get("clip") or not self.under_roots(photo["path"]):
            return ("failed", None)
        ready = self.play_copy(photo, kind)
        if ready is not None:
            return ("ready", ready)
        out, doing = self.clip_path(photo, kind), (photo["id"], kind)
        with self._lock:
            state = self._clips.get(doing)
            if state and (state[0] == "making" or time.time() - state[1] < self.FAILED_FOR):
                return (state[0], None)
            self._clips[doing] = ("making", time.time())
        if wait:
            self._make_clip(photo, out, kind)
            return self.clip(photo, kind=kind)
        threading.Thread(target=self._make_clip, args=(photo, out, kind), daemon=True,
                         name=f"clip-{photo['id']}").start()
        return ("making", None)

    def _make_clip(self, photo: dict, out: Path, kind: str = "play",
                   again: bool = False) -> bool:
        """Make the copy and put it at ``out``; ``again`` makes it anew over one
        that is there (which stays as it is, file and row, unless the new one is
        whole and in its place)."""
        ok = False
        try:
            with self._clip_slot:
                src = Path(photo["path"])
                before = stamp(src)
                if out.exists() and not again:
                    ok = True
                elif src.exists():
                    # Made on this machine's own disk, then put in its place whole
                    # (the versions folder may be a network share).
                    work = self.cache_dir / "clip-work"
                    work.mkdir(parents=True, exist_ok=True)
                    fd, name = tempfile.mkstemp(dir=work, prefix=out.stem[:12], suffix=".part.mp4")
                    os.close(fd)
                    tmp = Path(name)
                    try:
                        if make_clip(src, tmp, COPIES[kind]) and tmp.stat().st_size:
                            said, size = probe(tmp), tmp.stat().st_size
                            recipe = f"h264-{COPIES[kind]}-{CLIP_MADE}"
                            if again:
                                # Made again: the file first, then what is written
                                # down. Cut short in between, the row still tells
                                # of the copy from before, so the next run makes it
                                # again; the other way round, the old file would be
                                # written down as the new one for good.
                                put_file(tmp, out)
                                ok = self.record_versions(photo, out, said, kind, size=size,
                                                          recipe=recipe)
                            else:
                                # A new copy: written down first, so a copy that is
                                # there is always a linked one (a row with no file
                                # counts for nothing, and goes if the file can't be
                                # put).
                                noted = self.record_versions(photo, out, said, kind, size=size,
                                                             recipe=recipe)
                                try:
                                    put_file(tmp, out)
                                    ok = True
                                except OSError:
                                    if noted:
                                        self.faces.drop_version(photo["id"], kind)
                                    raise
                            if not unless_deleted(src, before, out):
                                ok = False
                                self._drop_versions(photo["id"], kind)
                    finally:
                        tmp.unlink(missing_ok=True)
        except OSError:
            ok = False
        finally:
            with self._lock:
                if ok:
                    self._clips.pop((photo["id"], kind), None)
                else:
                    self._clips[(photo["id"], kind)] = ("failed", time.time())
        return ok

    # ---- the versions of a video, linked in the database -----------------------

    def _drop_versions(self, media_id: int, kind: str) -> None:
        """What was written down for a copy of a video that was deleted meanwhile."""
        try:
            for k in (kind, "original"):
                self.faces.drop_version(media_id, k)
        except sqlite3.Error:
            pass

    def record_versions(self, photo: dict, copy: Path, said: dict | None = None,
                        kind: str = "play", size: int | None = None,
                        recipe: str | None = None) -> bool:
        """Write down versions of a video (faces.db ``media_version``): the copy
        of ``kind`` at ``copy`` and, where it is not written down yet, the
        ``original`` as ffprobe finds it (a read of the file's head, on the NAS).
        False when the database can't be written (opened read-only): the copy
        still plays, found by its place. ``recipe`` says how the copy was made,
        by whoever made it; left out, what was written down for it before stays
        (a copy only moved is the same copy), and nothing is claimed for a copy
        found lying there."""
        try:
            said = said if said is not None else probe(copy)
            rows = self.faces.versions(photo["id"])
            orig = rows.get("original")
            if recipe is None:
                recipe = (rows.get(kind) or {}).get("recipe")
            if not orig or orig["path"] != photo["path"]:
                self.faces.set_version(photo["id"], "original", photo["path"],
                                       bytes=_size(Path(photo["path"])),
                                       **_version_fields(probe(Path(photo["path"]))))
            self.faces.set_version(photo["id"], kind, str(copy),
                                   bytes=size if size is not None else _size(copy),
                                   recipe=recipe, **_version_fields(said))
            return True
        except (sqlite3.Error, PermissionError, OSError):
            return False

    def versions(self, photo: dict) -> list[dict]:
        """The versions kept of a video, the original first, without their paths:
        [{kind, codec, sound, w, h, secs, bytes, hdr}]."""
        try:
            rows = self.faces.versions(photo["id"])
        except sqlite3.Error:
            return []
        out = []
        for kind in sorted(rows, key=lambda k: (k != "original", k)):
            r = rows[kind]
            out.append({"kind": kind, "codec": r["vcodec"], "sound": r["acodec"],
                        "w": r["width"], "h": r["height"], "secs": r["secs"],
                        "bytes": r["bytes"], "hdr": r["transfer"] in HDR_TRANSFERS})
        return out

    def plays_original(self, photo: dict, plays) -> bool:
        """Whether a browser that says it plays ``plays`` (any of ``mov``: the
        QuickTime file a phone makes, ``hevc``) is sent the video's original file
        as it is: full quality, HDR kept, nothing to make. That is an HEVC
        original with plain sound, for a browser that plays HEVC (and QuickTime,
        when the file is one). An H.264 original gains nothing (its ``play`` copy
        is the same pictures, repacked). Only what the recorded ``original``
        version says counts: an original nobody has looked at yet is not sent."""
        plays = set(plays or ())
        try:
            row = self.faces.versions(photo["id"]).get("original")
        except sqlite3.Error:
            row = None
        kind = VIDEO_TYPES.get(Path(photo["path"]).suffix.lower())
        if not row or kind is None or row["path"] != photo["path"]:
            return False
        if kind == "video/quicktime" and "mov" not in plays:
            return False
        return row["vcodec"] == "hevc" and "hevc" in plays and row["acodec"] in (None, "aac")

    @staticmethod
    def wants_copy(kind: str, rows: dict) -> bool:
        """Whether a video should have the copy of ``kind``. ``play`` always: it
        is what any browser plays. A bigger one only where it would show more
        than ``play`` does: the original is larger than the ``play`` copy (which
        was made smaller, not just repacked) and ``play`` is smaller than this
        kind's size. Nobody knows before both are written down."""
        if kind == "play":
            return True
        orig, play = rows.get("original"), rows.get("play")
        if not orig or not play:
            return False
        full = max(orig["width"] or 0, orig["height"] or 0)
        small = max(play["width"] or 0, play["height"] or 0)
        return 0 < small < full and small < COPIES[kind]

    def _step(self, photo: dict, kind: str, rows: dict, look: bool = False) -> str | None:
        """What prebuild_clips has to do for one copy of one video, if anything.
        ``look`` also reads a copy nobody wrote down yet (ffprobe), to tell
        whether it should be made again rather than moved or written down."""
        if not self.wants_copy(kind, rows):
            return None
        have = self.play_copy(photo, kind)
        if have is None:
            return "make"
        row = rows.get(kind) if (rows.get(kind) or {}).get("path") == str(have) else None
        if self._pale(row["transfer"] if row else
                      probe(have).get("transfer") if look else None):
            return "remake"
        if self.versions_root is not None and have != self.clip_path(photo, kind):
            return "move"
        if "original" not in rows or row is None:
            return "record"
        return None

    @staticmethod
    def _pale(transfer: str | None) -> bool:
        """Whether a copy said to be ``transfer`` should be made again: it was
        made by an ffmpeg that could not bring HDR to ordinary colours (so it is
        plain H.264 that still says HDR, which many browsers show washed out),
        and the ffmpeg here can."""
        return hdr_steps(_ffmpeg(), transfer) is not None

    def _remake(self, photo: dict, kind: str) -> bool:
        """The copy made again, in its place; one kept elsewhere before goes."""
        old, new = self.play_copy(photo, kind), self.clip_path(photo, kind)
        with self._lock:
            self._clips[(photo["id"], kind)] = ("making", time.time())
        if not self._make_clip(photo, new, kind, again=True):
            return False
        self._made[(photo["id"], "clip" if kind == "play" else kind)] = new
        if old is not None and old != new and self._ours(old):
            old.unlink(missing_ok=True)
        return True

    def prebuild_clips(self, *, window: str | None = None, min_free: float = 15e9,
                       limit: int | None = None, log=print, clock=time.localtime) -> dict:
        """Every video gets its copies (COPIES), each in its place and written
        down, newest first, one at a time: a copy is made where there is none; one
        kept elsewhere (in the cache, from before there was a versions folder) is
        moved to the versions folder; one not yet in the versions table is
        recorded there with its original; one of an HDR video that an ffmpeg
        without the means left in HDR colours is made again, when the ffmpeg here
        can do better. Stops starting new ones outside
        ``window`` and when the disk the copies go to has less than ``min_free``
        bytes free; run it again to go on."""
        span = parse_window(window) if window else None
        home = self.versions_root or self.cache_dir
        home.mkdir(parents=True, exist_ok=True)
        try:
            known = self.faces.all_versions()
        except sqlite3.Error:
            known = {}
        todo = [p for p in self.catalog().values() if p.get("clip")
                and any(self._step(p, kind, known.get(p["id"], {})) for kind in COPIES)]
        if limit is not None:
            todo = todo[:limit]
        counts = {"todo": len(todo), "made": 0, "moved": 0, "recorded": 0, "remade": 0,
                  "failed": 0, "stopped": None}
        log(f"{len(todo)} videos with a copy to make, move or write down")
        done = 0
        for photo in todo:
            for kind in COPIES:
                try:
                    rows = self.faces.versions(photo["id"])
                except sqlite3.Error:
                    rows = {}
                # (A copy nobody wrote down yet is looked at before it travels.)
                what = self._step(photo, kind, rows, look=True)
                if what is None:
                    continue
                if not in_window(span, clock()):
                    counts["stopped"] = f"outside {window}"
                    break
                if what != "record" and shutil.disk_usage(home).free < min_free:
                    counts["stopped"] = "disk nearly full"
                    break
                if what == "make":
                    ok = self.clip(photo, wait=True, kind=kind)[0] == "ready"
                elif what == "remake":
                    ok = self._remake(photo, kind)
                elif what == "move":
                    ok = self._move_copy(photo, kind)
                else:
                    ok = self.record_versions(photo, self.play_copy(photo, kind), kind=kind)
                counts[{"make": "made", "move": "moved", "record": "recorded",
                        "remake": "remade"}[what] if ok else "failed"] += 1
                if not ok:
                    log(f"failed ({what} {kind}): {photo['path']}")
                    break  # (a bigger copy waits for the plain one)
            if counts["stopped"]:
                break
            done += 1
            if done % 25 == 0:
                log(f"{done}/{len(todo)} videos done ({counts['failed']} failed)")
        log(f"made {counts['made']}, made again {counts['remade']}, moved {counts['moved']},"
            f" wrote down {counts['recorded']}, failed {counts['failed']}"
            + (f"; stopped: {counts['stopped']}" if counts["stopped"] else ""))
        return counts

    def _move_copy(self, photo: dict, kind: str = "play") -> bool:
        """A copy kept outside the versions folder goes into it: copied whole,
        checked, written down, and only then removed from where it was."""
        old, new = self.play_copy(photo, kind), self.clip_path(photo, kind)
        if old is None:
            return False
        try:
            size, before = old.stat().st_size, stamp(old)
            # (One already there counts only when it is this very copy, byte for
            # byte: a move that was cut short after the copying.)
            if not (new.exists() and filecmp.cmp(old, new, shallow=False)):
                put_file(old, new, keep=True)
            if new.stat().st_size != size or not self.record_versions(photo, new, probe(old), kind):
                return False
            if not unless_deleted(old, before, new):
                self._drop_versions(photo["id"], kind)
                return False
            self._made[(photo["id"], "clip" if kind == "play" else kind)] = new
            if self._ours(old) and old != new:
                old.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def prebuild(self, *, jobs: int = 2, window: str | None = None,
                 min_free: float = 15e9, limit: int | None = None, log=print,
                 clock=time.localtime, sizes: tuple[str, ...] = ("large", "thumb")) -> dict:
        """Make the site's own large picture and thumbnail of every photo that lacks
        them, newest first, so nothing has to wait on a conversion (or on Immich).
        Stops starting new photos outside ``window`` (local "HH:MM-HH:MM") and when
        the cache's disk has less than ``min_free`` bytes free. Run it again to go on:
        photos already made are skipped without touching the NAS."""
        if self.immich_thumbs is not None:
            raise ValueError("prebuild makes the site's own pictures: leave immich_thumbs out")
        sizes = tuple(z for z in ("large", "thumb") if z in sizes)  # large first
        if not sizes:
            raise ValueError("sizes must name thumb and/or large")
        span = parse_window(window) if window else None
        self.cache_dir.mkdir(parents=True, exist_ok=True)  # the disk check needs it
        todo = [p for p in self.catalog().values()
                if not all(self.cached(p, z).exists() for z in sizes)]
        if limit is not None:
            todo = todo[:limit]
        counts = {"todo": len(todo), "made": 0, "failed": 0, "stopped": None}
        log(f"{len(todo)} photos to make pictures for")
        stop = threading.Event()

        def one(photo: dict) -> None:
            if stop.is_set():
                return
            if not in_window(span, clock()):
                counts["stopped"] = counts["stopped"] or f"outside {window}"
                stop.set()
                return
            if shutil.disk_usage(self.cache_dir).free < min_free:
                counts["stopped"] = counts["stopped"] or "disk nearly full"
                stop.set()
                return
            ok = all(self.picture(photo, z) is not None for z in sizes)
            with self._lock:
                counts["made" if ok else "failed"] += 1
                done = counts["made"] + counts["failed"]
            if not ok:
                log(f"failed: {photo['path']}")
            if done % 250 == 0:
                log(f"{done}/{len(todo)} done ({counts['failed']} failed)")

        from concurrent.futures import ThreadPoolExecutor
        self._slots = threading.Semaphore(max(1, jobs))
        self._big_slots = threading.Semaphore(max(1, jobs))
        with ThreadPoolExecutor(max(1, jobs)) as pool:
            list(pool.map(one, todo))
        log(f"made {counts['made']}, failed {counts['failed']}"
            + (f"; stopped: {counts['stopped']}" if counts["stopped"] else ""))
        return counts


def read_places(photos: Photos, store, places, *, window: str | None = None,
                limit: int | None = None, again: bool = False, log=print,
                clock=time.localtime) -> dict:
    """Where the photos were taken, for the grid's Area filter: read the GPS point
    from each photo's own file (once; newest photos first) and keep it in site.db
    with the nearest town on the ``places`` list. Stops outside ``window`` (the
    originals are on the NAS). A file that can't be reached is not recorded, so
    the next run tries it again. ``again``: no files are read; the towns of the
    points already kept are worked out afresh (after the town list changed)."""
    span = parse_window(window) if window else None
    near: dict[tuple[float, float], str | None] = {}

    def town(lat: float, lon: float) -> str | None:
        key = (round(lat, 3), round(lon, 3))  # about 100 m: one lookup per spot
        if key not in near:
            hit = places.nearest(lat, lon)
            near[key] = hit["name"] if hit else None
        return near[key]

    known = store.photo_places()
    counts = {"todo": 0, "read": 0, "gps": 0, "town": 0, "unreachable": 0, "stopped": None}
    if again:
        rows = [(mid, at[0], at[1], town(*at)) for mid, at in known.items() if at is not None]
        store.set_photo_places(rows)
        counts.update(todo=len(rows), gps=len(rows), town=sum(1 for r in rows if r[3]))
        log(f"{counts['town']} of {len(rows)} photos with a GPS point are near a listed town")
        return counts
    todo = [p for p in photos.catalog().values() if p["id"] not in known]
    if limit is not None:
        todo = todo[:limit]
    counts["todo"] = len(todo)
    log(f"{len(todo)} photos to read")
    rows: list[tuple] = []
    for photo in todo:
        if not in_window(span, clock()):
            counts["stopped"] = f"outside {window}"
            break
        try:
            if not photos.under_roots(photo["path"]):
                raise OSError("outside the photo folders")
            # (strict: a share that goes away, even halfway through the file, is
            # "not read", never "read, and no GPS point in it".)
            if photo.get("clip"):  # a phone's video: its place is in the movie's tags
                gps = video_gps(photo["path"])
            else:
                gps = exif.summary(exif.read(photo["path"], strict=True)).get("gps")
        except OSError:
            counts["unreachable"] += 1
            continue
        name = town(gps["lat"], gps["lon"]) if gps else None
        rows.append((photo["id"], gps["lat"] if gps else None, gps["lon"] if gps else None, name))
        counts["read"] += 1
        counts["gps"] += bool(gps)
        counts["town"] += bool(name)
        if len(rows) >= 200:
            store.set_photo_places(rows)
            rows = []
            log(f"{counts['read']}/{len(todo)} read ({counts['town']} near a town)")
    if rows:
        store.set_photo_places(rows)
    log(f"read {counts['read']}: {counts['gps']} with a GPS point, {counts['town']} near a listed"
        f" town; {counts['unreachable']} could not be reached"
        + (f"; stopped: {counts['stopped']}" if counts["stopped"] else ""))
    return counts


# ISO 6709, as phones write where a video was taken: "+37.7749-122.4194+050.000/".
_ISO6709 = re.compile(r"([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)")


def parse_iso6709(text: str) -> dict | None:
    """{"lat", "lon"} from an ISO 6709 point in decimal degrees, or None."""
    m = _ISO6709.match((text or "").strip())
    if not m:
        return None
    lat, lon = float(m.group(1)), float(m.group(2))
    if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
        return None
    return {"lat": round(lat, 6), "lon": round(lon, 6)}


def video_gps(path: str) -> dict | None:
    """Where a phone or camera video was taken ({"lat", "lon"}), from its own tags
    (iPhone: com.apple.quicktime.location.ISO6709; Android and others: location),
    read by ffprobe from the file's head. None: the file holds no place. OSError:
    the file (or ffprobe) could not be read, so it is tried again next time."""
    tool = _tool("ffprobe")
    if not tool:
        raise OSError("ffprobe is needed to read where a video was taken")
    with open(path, "rb") as fh:  # (unreachable share: OSError, not "no place")
        fh.read(1)
    try:
        done = subprocess.run([tool, "-v", "error", "-print_format", "json",
                               "-show_entries", "format_tags", str(path)],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=60, check=True)
        tags = (json.loads(done.stdout or "{}").get("format") or {}).get("tags") or {}
    except (subprocess.SubprocessError, ValueError) as exc:
        raise OSError(f"ffprobe could not read {path}") from exc
    tags = {k.lower(): v for k, v in tags.items()}
    for key in ("com.apple.quicktime.location.iso6709", "location", "location-eng"):
        point = parse_iso6709(str(tags.get(key) or ""))
        if point:
            return point
    return None


def live_key(path: str) -> tuple[str, str]:
    """(folder, name without extension or ``_HEVC``), lower case: what a Live
    Photo's picture and its motion half share."""
    p = Path(path)
    return (str(p.parent), p.stem.lower().removesuffix("_hevc"))


def live_halves(paths) -> dict[tuple[str, str], str]:
    """live_key -> the motion half's path (the plain ``.MOV`` before ``_HEVC``)."""
    out: dict[tuple[str, str], str] = {}
    for path in sorted(paths, key=lambda x: (len(x), x)):
        out.setdefault(live_key(path), path)
    return out


def _tool(name: str) -> str | None:
    return shutil.which(name) or next(
        (p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}") if Path(p).exists()),
        None)


def _ffmpeg() -> str | None:
    return _tool("ffmpeg")


def make_cover(src: Path, out: Path, edge: int, at: float = 1.0) -> bool:
    """A video's picture: the frame ``at`` seconds in (where its faces sit),
    upright, at most ``edge`` px; the first frame of a video shorter than that.
    An HDR video's frame is brought to ordinary colours first (a JPEG can't say
    it is HDR, so left alone it looks washed out), when this ffmpeg can."""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return False
    scale = (f"scale='min({edge},iw)':'min({edge},ih)':force_original_aspect_ratio=decrease")
    mapped = hdr_steps(ffmpeg, probe(src).get("transfer"))
    # (As it is, if the colour steps can't take this file: a pale picture beats none.)
    for steps in ([f"{mapped[0]},{scale}", scale] if mapped else [scale]):
        for seek in (["-ss", f"{at:.3f}"], []):
            if _run([ffmpeg, "-nostdin", "-v", "error", "-y", *seek, "-i", str(src),
                     "-frames:v", "1", "-vf", steps, "-q:v", "4", "-f", "image2", str(out)]) \
                    and out.exists() and out.stat().st_size:
                return True
    return False


# The file types a browser can be handed as they are, by the original's ending.
VIDEO_TYPES = {".mov": "video/quicktime", ".mp4": "video/mp4", ".m4v": "video/mp4"}
# The copies kept of a video, by kind -> longer side at most (px). ``play`` is the
# one any browser plays; a bigger one is only made where it shows more (wants_copy).
COPIES = {"play": 1280, "play-1080": 1920}


def _size(path: Path) -> int | None:
    try:
        return path.stat().st_size
    except OSError:
        return None


def _version_fields(said: dict) -> dict:
    """What ``probe`` said, as media_version columns."""
    return {"vcodec": said.get("vcodec"), "acodec": said.get("acodec"), "width": said.get("w"),
            "height": said.get("h"), "secs": said.get("secs"), "transfer": said.get("transfer")}


def noted_covers(path: Path) -> list[int]:
    try:
        return [int(line) for line in path.read_text(encoding="ascii").split() if line.isdigit()]
    except OSError:
        return []


def stamp(path: Path) -> tuple[int, int] | None:
    """What tells a file from another one put under its name; None when it is gone."""
    try:
        s = Path(path).stat()
    except OSError:
        return None
    return s.st_size, s.st_mtime_ns


def unless_deleted(src: Path, before: tuple[int, int] | None, made: Path) -> bool:
    """Called once ``made`` is in its place: whether what it was made of is still there.
    If not, it was deleted for good meanwhile and ``made`` goes too. (Deleting takes the
    source away first and what was made of it after, so one of the two always sees it.)"""
    if before is not None and stamp(src) == before:
        return True
    made.unlink(missing_ok=True)
    return False


def put_file(src: Path, dest: Path, keep: bool = False) -> None:
    """``src`` at ``dest``, whole or not at all: moved when both are on one disk
    (and ``keep`` is off), else copied beside ``dest`` under another name and
    renamed once it is all there. OSError when it can't be done."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not keep:
        try:
            src.replace(dest)
            return
        except OSError:
            pass  # another disk: copy it over
    fd, name = tempfile.mkstemp(dir=dest.parent, prefix=dest.stem[:12], suffix=".part")
    os.close(fd)
    part = Path(name)
    try:
        shutil.copyfile(src, part)
        if part.stat().st_size != src.stat().st_size:
            raise OSError(f"copy of {src} is not whole")
        part.replace(dest)
    finally:
        part.unlink(missing_ok=True)
    if not keep:
        src.unlink(missing_ok=True)


HDR_TRANSFERS = ("arib-std-b67", "smpte2084")  # HLG (phones) and PQ
# HDR to ordinary colours, so a copy or a picture doesn't look washed out. Two ways,
# the better one first. With ffmpeg's zscale (not in every build: Homebrew's has
# none), the light is worked out and mapped down:
TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
           "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")
# Without it, for HLG only: HLG is made so that a plain screen can show its light
# as it is, so only the colours are brought from BT.2020 to BT.709 (every ffmpeg
# can), then set by eye and by numbers to sit close to what the first way gives.
HLG_PLAIN = ("colorspace=all=bt709:iall=bt2020:itrc=bt2020-10:format=yuv420p,"
             "eq=gamma=0.95:saturation=1.05")
CLIP_EDGE = 1280  # the playback copy's longer side, at most
# Bumped when copies, a video's picture or a Live Photo's motion are made
# differently: a copy says how it was made in its ``recipe``, and a picture or a
# motion made the old way is not used again.
CLIP_MADE = "v2"
COVER_MADE = "c2"
LIVE_MADE = "l2"  # (a Live Photo's motion: made on the first ask, so only the key)
_filters: dict[str, set] = {}


def _filter_names(ffmpeg: str) -> set:
    if ffmpeg not in _filters:
        try:
            listed = subprocess.run([ffmpeg, "-hide_banner", "-filters"], capture_output=True,
                                    text=True, stdin=subprocess.DEVNULL, timeout=30).stdout
        except (OSError, subprocess.SubprocessError):
            listed = ""
        _filters[ffmpeg] = {line.split()[1] for line in listed.splitlines()
                            if len(line.split()) > 2}
    return _filters[ffmpeg]


def can_tonemap(ffmpeg: str) -> bool:
    return {"zscale", "tonemap"} <= _filter_names(ffmpeg)


def hdr_steps(ffmpeg: str | None, transfer: str | None) -> tuple[str, str] | None:
    """The filter steps that bring a video said to be ``transfer`` to ordinary
    colours with this ffmpeg, and their name (zscale | colorspace); None for a
    video that is not HDR, or when this ffmpeg has no way."""
    if not ffmpeg or transfer not in HDR_TRANSFERS:
        return None
    if can_tonemap(ffmpeg):
        return (TONEMAP, "zscale")
    if transfer == "arib-std-b67" and {"colorspace", "eq"} <= _filter_names(ffmpeg):
        return (HLG_PLAIN, "colorspace")
    return None


def probe(src: Path) -> dict:
    """What ffprobe says about a video: vcodec, acodec, w, h, pix_fmt, transfer,
    secs (any of them missing when it can't tell; {} without ffprobe)."""
    tool = _tool("ffprobe")
    if not tool:
        return {}
    try:
        done = subprocess.run([tool, "-v", "error", "-print_format", "json", "-show_streams",
                               "-show_format", str(src)], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60, check=True)
        data = json.loads(done.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    out: dict = {}
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "video" and "vcodec" not in out:
            out.update(vcodec=stream.get("codec_name"), w=stream.get("width"),
                       h=stream.get("height"), pix_fmt=stream.get("pix_fmt"),
                       transfer=stream.get("color_transfer"))
        elif stream.get("codec_type") == "audio" and "acodec" not in out:
            out["acodec"] = stream.get("codec_name")
    try:
        out["secs"] = float((data.get("format") or {}).get("duration"))
    except (TypeError, ValueError):
        pass
    return out


def make_clip(src: Path, out: Path, edge: int = CLIP_EDGE) -> bool:
    """A video as an MP4 any browser plays from its first bytes. One that already
    is H.264 with AAC sound (older phones, most .mp4 files) and no bigger than
    1920 px is only repacked, which takes a moment; anything else (HEVC, HDR, 4K)
    is made again as H.264 at most ``edge`` px, upright, HDR brought to ordinary
    colours when this ffmpeg can (``hdr_steps``)."""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return False
    info = probe(src)
    hdr = info.get("transfer") in HDR_TRANSFERS
    long_side = max(info.get("w") or 0, info.get("h") or 0)
    head = [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(src), "-map", "0:v:0",
            "-map", "0:a:0?"]
    tail = ["-movflags", "+faststart", "-f", "mp4", str(out)]
    # (Three hours covers the longest recording; a clip of a minute takes seconds.)
    if (info.get("vcodec") == "h264" and info.get("pix_fmt") in ("yuv420p", "yuvj420p")
        and info.get("acodec") in (None, "aac") and 0 < long_side <= 1920 and not hdr
        and _run([*head, "-c", "copy", *tail], timeout=3 * 3600)):
        return True
    scale = (f"scale=w='if(gte(iw,ih),min({edge},iw),-2)':h='if(gte(iw,ih),-2,min({edge},ih))'")
    mapped = hdr_steps(ffmpeg, info.get("transfer"))
    steps = ([mapped[0]] if mapped else []) + [scale]
    # (Said in the file too: an older ffmpeg does not pass the filter's colours on.)
    colours = (["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
               if mapped else [])
    return _run([*head, "-vf", ",".join(steps), "-c:v", "libx264", "-preset", "veryfast",
                 "-crf", "23", "-pix_fmt", "yuv420p", *colours, "-c:a", "aac", "-b:a", "128k",
                 *tail], timeout=3 * 3600)


def make_mp4(src: Path, out: Path, edge: int = 1440) -> bool:
    """A Live Photo's motion (HEVC .MOV, a few seconds) as an H.264 MP4 any browser
    plays: upright, at most ``edge`` px, sound kept when there is any, HDR brought
    to ordinary colours when this ffmpeg can."""
    ffmpeg = _ffmpeg()
    if not ffmpeg:
        return False
    scale = (f"scale=w='if(gte(iw,ih),min({edge},iw),-2)':h='if(gte(iw,ih),-2,min({edge},ih))'")
    mapped = hdr_steps(ffmpeg, probe(src).get("transfer"))
    steps = f"{mapped[0]},{scale}" if mapped else scale
    colours = (["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
               if mapped else [])
    return _run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(src),
                 "-map", "0:v:0", "-map", "0:a:0?", "-vf", steps,
                 "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                 "-pix_fmt", "yuv420p", *colours, "-c:a", "aac", "-b:a", "96k",
                 "-movflags", "+faststart", "-f", "mp4", str(out)])


def poppler(name: str) -> str | None:
    """Where one of poppler's programs is, also for a service with a short PATH."""
    return shutil.which(name) or next(
        (p for p in (f"/opt/homebrew/bin/{name}", f"/usr/local/bin/{name}") if Path(p).exists()), None)


# Bumped when PDF pages are drawn differently, so cached pictures are made again.
PDF_RENDER = "pdftoppm-cropbox-1"


def pdf_jpeg(src: Path, out: Path, edge: int, page: int = 1) -> bool:
    """A page of a PDF as a JPEG at most ``edge`` px on its long side, as a PDF
    reader shows it: turned by the page's /Rotate and cut to its CropBox
    (poppler's pdftoppm; ``sips`` ignores /Rotate and takes a CropBox from the
    wrong corner, so scans came out sideways or cut off)."""
    tool = poppler("pdftoppm")
    if not tool:
        return False
    prefix = out.with_name(out.name + ".pdf")  # pdftoppm adds ".jpg"
    made = prefix.with_name(prefix.name + ".jpg")
    ok = _run([tool, "-cropbox", "-jpeg", "-jpegopt", "quality=80", "-scale-to", str(edge),
               "-f", str(page), "-l", str(page), "-singlefile", str(src), str(prefix)])
    if ok and made.exists() and made.stat().st_size:
        made.replace(out)
        return True
    made.unlink(missing_ok=True)
    return False


def make_jpeg(src: Path, out: Path, edge: int) -> bool:
    """Write a JPEG of ``src`` at most ``edge`` px on its long side to ``out``:
    a PDF's first page through pdftoppm when there is one (else sips); pictures
    through ``sips`` on a Mac (reads HEIC and TIFF), else HEIC through Pillow with
    pillow-heif, else ffmpeg."""
    if src.suffix.lower() == ".pdf" and pdf_jpeg(src, out, edge):
        return True
    sips = shutil.which("sips") or ("/usr/bin/sips" if Path("/usr/bin/sips").exists() else None)
    if sips and _run([sips, "-s", "format", "jpeg", "-s", "formatOptions", "80",
                      "-Z", str(edge), str(src), "--out", str(out)]):
        return True
    if src.suffix.lower() == ".pdf":
        return False
    if src.suffix.lower() in HEIF_SUFFIXES and _pillow_jpeg(src, out, edge):
        return True  # HEIC off a Mac: Pillow with pillow-heif
    ffmpeg = _ffmpeg()
    return bool(ffmpeg) and _run([ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(src),
                                  "-frames:v", "1", "-vf",
                                  f"scale='min({edge},iw)':'min({edge},ih)'"
                                  ":force_original_aspect_ratio=decrease",
                                  "-q:v", "4", str(out)])


HEIF_SUFFIXES = {".heic", ".heif", ".hif"}


def _pillow_jpeg(src: Path, out: Path, edge: int) -> bool:
    """A JPEG through Pillow, which reads HEIC once ``pillow-heif`` is installed
    (``homevideo[heic]``); False when either is missing or the file won't open."""
    try:
        from PIL import Image, ImageOps

        from ..pictures import register_heif
    except ImportError:
        return False
    if not register_heif():
        return False
    try:
        with Image.open(src) as im:
            im = ImageOps.exif_transpose(im).convert("RGB")
            im.thumbnail((edge, edge), Image.BICUBIC)
            im.save(out, "JPEG", quality=80)
        return True
    except Exception:
        Path(out).unlink(missing_ok=True)
        return False


def _run(cmd: list[str], timeout: float = 60) -> bool:
    try:
        subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=timeout,
                       check=True)
        return True
    except (OSError, subprocess.SubprocessError):
        return False


# ---- Highlights: which photos are worth showing first ---------------------------

CATEGORIES = ("Essential", "Duplicates", "Screenshots", "Documents & receipts", "Other")


class PhotoClasses:
    """What a classifier said about each photo (``serve --photo-classes FILE``):
    a JSON object keyed by faces.db media id -> {"cat": one of CATEGORIES, "why":
    short reason, "group": media id of the photo kept from its group of similar
    shots (or null), "best": whether this one is that photo}. A key starting with
    "_" is not a photo. The file is read again when it changes (checked at most
    every few seconds), so a new run lands without a restart.

    Highlights are the Essential ones. An admin's choice for one photo (site.db
    ``photo_highlight``) beats the file; a photo the file doesn't know yet (new
    from iCloud) counts as Essential until the next run."""

    CHECK_EVERY = 5.0

    def __init__(self, path: Path):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._stamp = None
        self._checked = 0.0
        self._by_id: dict[int, dict] = {}
        self._groups: dict[int, list[int]] = {}
        self._load()

    def _load(self) -> None:
        try:
            st = self.path.stat()
        except OSError:
            return  # keep what we had (none on a first miss)
        stamp = (st.st_mtime_ns, st.st_size)
        if stamp == self._stamp:
            return
        try:
            raw = json.loads(self.path.read_text())
        except (OSError, ValueError) as exc:  # half-written: try again on the next check
            print(f"photo classes not read: {exc}", flush=True)
            return
        by_id: dict[int, dict] = {}
        groups: dict[int, list[int]] = {}
        for key, val in (raw.items() if isinstance(raw, dict) else ()):
            if key.startswith("_") or not key.isdigit() or not isinstance(val, dict):
                continue
            cat = val.get("cat")
            if cat not in CATEGORIES:
                continue
            group = val.get("group")
            group = int(group) if isinstance(group, int) or (isinstance(group, str) and group.isdigit()) else None
            mid = int(key)
            by_id[mid] = {"cat": cat, "why": str(val.get("why") or "")[:200], "group": group,
                          "best": bool(val.get("best", True))}
            if group is not None:
                groups.setdefault(group, []).append(mid)
        for members in groups.values():
            members.sort(key=lambda m: (not by_id[m]["best"], m))
        self._by_id, self._groups, self._stamp = by_id, groups, stamp

    def _fresh(self) -> None:
        now = time.monotonic()
        if now - self._checked < self.CHECK_EVERY:
            return
        if not self._lock.acquire(blocking=False):  # someone else is looking
            return
        try:
            self._checked = now
            self._load()
        finally:
            self._lock.release()

    def stamp(self) -> tuple[int, int] | None:
        """Which state of the file the answers are from (None: never read)."""
        self._fresh()
        return self._stamp

    def get(self, media_id: int) -> dict | None:
        self._fresh()
        return self._by_id.get(media_id)

    def similar(self, media_id: int) -> list[int]:
        """The photo's group of similar shots, the kept one first (itself included);
        [] when it has none."""
        self._fresh()
        entry = self._by_id.get(media_id)
        if not entry or entry["group"] is None:
            return []
        members = self._groups.get(entry["group"], [])
        return members if len(members) > 1 else []

    @staticmethod
    def effective(entry: dict | None, override: bool | None) -> str:
        """The category the site files a photo under: the admin's choice first
        (shown: Essential; hidden: the file's category, or Other when the file had
        it as Essential), else the file's, else Essential."""
        auto = entry["cat"] if entry else "Essential"
        if override is True:
            return "Essential"
        if override is False:
            return auto if auto != "Essential" else "Other"
        return auto
