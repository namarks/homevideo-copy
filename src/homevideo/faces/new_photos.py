"""New photos without Immich: add files that arrived in a photo folder to the faces
database, find their faces with our own buffalo_l engine, and name the faces the
engine is sure of.

Until now every ``media`` row came from the Immich import, so a photo icloudpd
downloaded later never reached the site and its faces were only found by Immich.
``homevideo faces add-photos`` does that job:

1. Walk each photo folder (``--root DIR=LIBRARY``) and keep the picture and video
   files the database does not know yet (``media.path``). Synology's ``@eaDir``,
   dot files, sidecars (.xmp, .aae, .json) are skipped.
2. Live Photos: a video next to a picture with the same name (``IMG_1234.MOV`` or
   icloudpd's ``IMG_1234_HEVC.MOV`` beside ``IMG_1234.HEIC``) is its motion half and
   is added hidden, as the Immich import did.
3. Read the date taken with exiftool (one call per 200 files), else the file
   time; written like the imported rows ("2019-05-06 12:30:45+00", local time).
4. Find faces (detection threshold 0.7, as Immich) on each picture, and on one frame
   of each visible video (1 s in, as Immich looked at a video's cover frame).
5. Name a face the way Immich's recognition did, but only from faces we trust:
   among the nearest faces that already have a person, at least ``min_faces`` of the
   same person within cosine ``min_cos`` (Immich: max distance 0.5, 3 faces) and
   more than every other person. A named match becomes ``source = engine``
   (unlocked: it shows as a guess, a person can change it); a match to an unnamed
   group joins that group, so "name once" on the site covers it; anything else
   stays without a person (``source = detected``). Locked faces are never touched.

Everything runs in short write transactions, so the site keeps working, and one
history batch is written for the run; ``--undo RECORD`` takes the run back (faces
it added, then hides the media rows the run added if nothing else points at
them; ids are never reused).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from ..tools import find_tool

IMAGE_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".png", ".tif", ".tiff", ".dng", ".gif",
             ".webp", ".cr2", ".nef", ".arw"}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".avi", ".3gp"}
SKIP_DIRS = {"@eaDir", "#recycle", ".DS_Store", "@Recycle"}

USER = "engine"
FRAME_MS = 1000  # the frame of a video that is looked at
OWNER_KEY = "add_photos:"  # faces.db meta "add_photos:<batch>:<media id>" = path


# ---------------------------------------------------------------- finding files

def parse_roots(values: list[str]) -> list[tuple[Path, str]]:
    """``DIR=LIBRARY`` (library name as the database already calls it) or just DIR."""
    out = []
    for value in values:
        folder, _, library = value.partition("=")
        # Absolute (not symlink-resolved): stored paths must match the site's roots and
        # the paths already in the database, whatever folder the command runs from.
        root = Path(os.path.abspath(Path(folder).expanduser()))
        out.append((root, library or root.name))
    return out


def _media_name(name: str) -> bool:
    if name.startswith("."):
        return False
    ext = os.path.splitext(name)[1].lower()
    return ext in IMAGE_EXT or ext in VIDEO_EXT


def walk(root: Path, folders: dict | None = None, seen: dict | None = None):
    """Picture and video files under ``root`` (sorted, so runs are repeatable).

    ``folders`` (from an earlier run: folder -> {"mtime", "dirs"}) lets a folder
    whose own modification time is unchanged go unlisted: no file was added to or
    removed from it, so its files are already known, and its subfolders come from
    the stored list. Listing a big photo folder over SMB is what makes a daily run
    slow. ``seen`` collects the same facts for this run."""
    folders = folders or {}
    stack = [root]
    while stack:
        folder = stack.pop()
        try:
            mtime = os.stat(folder).st_mtime_ns
        except OSError:
            continue
        old = folders.get(str(folder))
        if old and old.get("mtime") == mtime:
            dirs = list(old.get("dirs", []))
            if seen is not None:
                seen[str(folder)] = {"mtime": mtime, "dirs": dirs, "skipped": True}
        else:
            dirs, files = [], []
            with os.scandir(folder) as it:
                for entry in it:
                    if entry.is_dir(follow_symlinks=False):
                        if entry.name not in SKIP_DIRS and not entry.name.startswith("."):
                            dirs.append(entry.name)
                    elif _media_name(entry.name):
                        files.append(entry.name)
            dirs.sort()
            if seen is not None:
                seen[str(folder)] = {"mtime": mtime, "dirs": dirs}
            for name in sorted(files):
                yield folder / name
        stack.extend(folder / d for d in reversed(dirs))


def live_motion_halves(paths: list[Path]) -> set[Path]:
    """Videos that are the motion half of a Live Photo: same folder and name as a
    picture (``IMG_1.MOV`` / ``IMG_1_HEVC.MOV`` next to ``IMG_1.HEIC``)."""
    pictures = defaultdict(set)
    for p in paths:
        if p.suffix.lower() in IMAGE_EXT:
            pictures[p.parent].add(p.stem.lower())
    halves = set()
    for p in paths:
        if p.suffix.lower() not in VIDEO_EXT:
            continue
        stem = p.stem.lower()
        base = stem[:-5] if stem.endswith("_hevc") else stem
        if base in pictures[p.parent] or stem in pictures[p.parent]:
            halves.add(p)
    return halves


def find_new(store, roots: list[tuple[Path, str]], folders: dict | None = None,
             seen: dict | None = None) -> list[dict]:
    """Files under the roots that have no media row yet:
    [{"path", "library", "kind", "hidden"}], oldest folder first. ``folders`` and
    ``seen``: see ``walk``."""
    with store.connect() as db:
        known = {r[0] for r in db.execute("SELECT path FROM media")}
    new = []
    for root, library in roots:
        if not root.is_dir():
            raise FileNotFoundError(f"photo folder not found (NAS not mounted?): {root}")
        files = list(walk(root, folders, seen))
        halves = live_motion_halves(files)
        for p in files:
            if str(p) in known:
                continue
            video = p.suffix.lower() in VIDEO_EXT
            new.append({"path": str(p), "library": library,
                        "kind": "video" if video else "image",
                        "hidden": int(p in halves)})
    return new


# ---------------------------------------------------------------- dates

def _iso(value: str | None) -> str | None:
    """exiftool date ("2019:05:06 12:30:45", maybe with sub-seconds or a zone) ->
    "2019-05-06 12:30:45+00": the photo's local wall-clock time written the way the
    Immich import stored ``localDateTime`` (local time labelled +00), so new and
    imported rows sort and read alike."""
    # (A video that wasn't told the time says 0: the first moment of 1904, in UTC.)
    if not value or not isinstance(value, str) or value.startswith(("0000", "1903:12:31", "1904:01:01")):
        return None
    text = value.strip()
    date, _, clock = text.partition(" ")
    parts = date.split(":")
    if len(parts) != 3 or not all(x.isdigit() for x in parts):
        return None
    clock = (clock or "00:00:00")[:8]
    if len(clock) < 8 or clock[2] != ":":
        clock = "00:00:00"
    return f"{parts[0]}-{parts[1]}-{parts[2]} {clock}+00"


# The first one a file has counts: first those that say what the clock read where it was taken
# (CreationDate: an iPhone's video; CreationDateValue: a Sony camera's). A video's CreateDate is
# in UTC and comes out in this computer's own time, which can be another day.
DATE_TAGS = ("DateTimeOriginal", "SubSecDateTimeOriginal", "CreationDate", "CreationDateValue",
             "CreateDate", "MediaCreateDate", "ModifyDate")


def _own_date(path: str) -> str | None:
    """The same from what the site reads of a file itself, for a computer without exiftool.
    OSError: it could not be read."""
    from ..site import exif, videotags

    said = videotags.says(path) if Path(path).suffix.lower() in VIDEO_EXT else exif.summary(exif.read(path, strict=True))
    return said["taken"][:19].replace("T", " ") + "+00" if "taken" in said else None


def dates_taken(paths: list[str], exiftool: str | None = None, guess: bool = True,
                read: set | None = None) -> dict[str, str]:
    """path -> ISO local date taken, from exiftool (batches of 200; without it, as far as
    the site can read the file itself), else file mtime
    (not ``guess``: only what the file itself says). ``read`` collects the files that could
    be read, so that one without a date can be told from one that gave no answer."""
    out: dict[str, str] = {}
    tool = exiftool or find_tool("exiftool")
    if tool:
        for i in range(0, len(paths), 200):
            chunk = paths[i:i + 200]
            run = subprocess.run([tool, "-json", "-q", "-q", "-api", "QuickTimeUTC",
                                  *(f"-{t}" for t in DATE_TAGS), *chunk],
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL)
            try:
                rows = json.loads(run.stdout or "[]")
            except ValueError:
                rows = []
            for row in rows:
                if read is not None:
                    read.add(row.get("SourceFile"))
                for tag in DATE_TAGS:
                    iso = _iso(row.get(tag))
                    if iso:
                        out[row.get("SourceFile")] = iso
                        break
    for p in () if tool else paths:
        try:
            iso = _own_date(p)
        except OSError:
            continue
        if read is not None:
            read.add(p)
        if iso:
            out[p] = iso
    for p in paths if guess else ():
        if p not in out:
            try:
                out[p] = dt.datetime.fromtimestamp(os.stat(p).st_mtime).strftime(
                    "%Y-%m-%d %H:%M:%S+00")
            except OSError:
                pass
    return out


# ---------------------------------------------------------------- naming

class Matcher:
    """Nearest faces that already have a person (named people and unnamed groups).

    ``added``: the faces on what somebody added on the site as well (``store.nobodys``
    says why they are left out otherwise); ``match`` is then told whose photo it is for."""

    def __init__(self, store, min_cos: float = 0.5, min_faces: int = 3, k: int = 20,
                 added: bool = False):
        import numpy as np

        from .store import nobodys

        self.np = np
        self.min_cos, self.min_faces, self.k = min_cos, min_faces, k
        with store.connect() as db:
            merged = {r[0]: r[1] for r in db.execute(
                "SELECT id, merged_into FROM person WHERE merged_into IS NOT NULL")}
            self.names = {r[0]: r[1] for r in db.execute("SELECT id, name FROM person")}
            # (A database that no site has used yet has nothing that was added.)
            looks = db.execute("SELECT 1 FROM sqlite_master WHERE name = 'face_look'").fetchone()
            own = ("LEFT JOIN face_look", "l.owner") if looks else ("LEFT JOIN (SELECT 0 AS media_id)", "NULL")
            which = f"""FROM face f JOIN person p ON p.id = f.person_id
                        {own[0]} l ON l.media_id = f.media_id
                        WHERE f.deleted_at IS NULL AND length(f.embedding) = 2048
                          AND p.hidden = 0 {"" if added else nobodys(db)}"""

            def survivor(pid):
                seen = set()
                while pid in merged and pid not in seen:
                    seen.add(pid)
                    pid = merged[pid]
                return pid

            # (Read into its place one by one: a big library is a few hundred MB, and
            # twice that is more than a small computer has to spare. One read: the count
            # and the rows are of the same moment.)
            db.execute("BEGIN")
            self.count = db.execute(f"SELECT COUNT(*) {which}").fetchone()[0]
            self._vectors = np.zeros((self.count, 512), dtype=np.float32)
            self._people = np.zeros(self.count, dtype=np.int64)
            self._media = np.zeros(self.count, dtype=np.int64)
            self._owners = np.zeros(self.count, dtype=np.int32)
            self._whose = {None: 0}  # a login -> its number in _owners; 0: nobody's
            for i, (pid, blob, media, owner) in enumerate(db.execute(
                    f"SELECT f.person_id, f.embedding, f.media_id, {own[1]} {which}")):
                self._vectors[i] = self._unit(np.frombuffer(blob, dtype=np.float32))
                self._people[i], self._media[i] = survivor(pid), media
                self._owners[i] = self._whose.setdefault(owner, len(self._whose))

    def _unit(self, vector):
        v = self.np.asarray(vector, dtype=self.np.float32)
        return v / max(float(self.np.linalg.norm(v)), 1e-12)

    @property
    def people(self):
        return self._people[:self.count]

    def helps(self, owner: str, leave=()):
        """Which faces may say who is on a photo of ``owner``'s, for ``match``: those on
        their own and on what is nobody's, without those on the photos ``leave``."""
        np = self.np
        whose = self._owners[:self.count]
        mine = (whose == 0) | (whose == self._whose.get(owner, -1))
        return mine & ~np.isin(self._media[:self.count], np.fromiter(leave, np.int64))

    def match(self, vector, among=None) -> tuple[int | None, float]:
        """(person id, best cosine) or (None, best cosine)."""
        np = self.np
        if not self.count:
            return None, 0.0
        sims = self._vectors[:self.count] @ self._unit(vector)
        if among is not None:
            sims[~among] = -1.0
        k = min(self.k, len(sims))
        top = np.argpartition(-sims, k - 1)[:k]
        votes = Counter()
        best = {}
        for i in top:
            if sims[i] >= self.min_cos:
                pid = int(self._people[i])
                votes[pid] += 1
                best[pid] = max(best.get(pid, -1.0), float(sims[i]))
        if not votes:
            return None, float(sims[top].max())
        (pid, n), *rest = votes.most_common(2) + [(None, 0)]
        runner_up = rest[0][1] if rest else 0
        if n >= self.min_faces and n > runner_up:
            return pid, best[pid]
        return None, best[pid]

    def add(self, person_id: int, vector) -> None:
        """A face just named joins the pool, so a burst of photos of a new face groups."""
        np = self.np
        if self.count == len(self._people):  # (room for many at once)
            for name in ("_vectors", "_people", "_media", "_owners"):
                old = getattr(self, name)
                setattr(self, name, np.concatenate([old, np.zeros((1000, *old.shape[1:]), old.dtype)]))
        self._vectors[self.count] = self._unit(vector)
        self._people[self.count] = person_id
        self.count += 1


def look_for_faces(engine, path: str, kind: str, threshold: float = 0.7) -> tuple[list, tuple[int, int]]:
    """The faces in a picture, or on a video's frame at ``FRAME_MS``: ([(box 0-1, score,
    fingerprint)], (width, height))."""
    from .engine import load_image, video_frame

    img = load_image(path) if kind == "image" else video_frame(path, FRAME_MS / 1000)
    h, w = img.shape[:2]
    found = []
    for face, vector in engine.analyze(img, threshold):
        x1, y1, x2, y2 = face.box
        box = (max(0.0, x1 / w), max(0.0, y1 / h), min(1.0, x2 / w), min(1.0, y2 / h))
        if box[2] > box[0] and box[3] > box[1]:
            found.append((box, float(face.score), vector))
    return found, (w, h)


def write_face(db, batch: str, media_id: int, kind: str, box, score: float, embedding: bytes,
               person: int | None, source: str, now: float) -> int:
    """A face that was found, with its line in the history."""
    fid = db.execute("""
        INSERT INTO face (media_id, frame_ms, x1, y1, x2, y2, score, embedding,
                          model, person_id, source, locked, assigned_by,
                          assigned_at, drawn)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'buffalo_l', ?, ?, 0, ?, ?, 0)""",
        (media_id, FRAME_MS if kind == "video" else None, *box, score,
         embedding, person, source, USER, now)).lastrowid
    db.execute("""INSERT INTO face_history (batch, face_id, old_person_id,
                      new_person_id, old_source, new_source, old_locked,
                      new_locked, username, reason, created_at)
                  VALUES (?, ?, NULL, ?, NULL, ?, NULL, 0, ?, 'new photo', ?)""",
               (batch, fid, person, source, USER, now))
    return fid


# ---------------------------------------------------------------- the run

def _in_window(window: str | None) -> bool:
    if not window:
        return True
    from .scan import in_window, parse_window

    return in_window(parse_window(window))


def run(db_path: Path, models: Path | None, roots: list[str], record: Path, *,
        threshold: float = 0.7, min_cos: float = 0.5, min_faces: int = 3,
        provider: str = "cpu", limit: int | None = None, window: str | None = None,
        dry_run: bool = False, no_faces: bool = False, folder_state: Path | None = None,
        log=print) -> int:
    from .store import FaceStore, pack

    started = time.strftime("%Y-%m-%d %H:%M:%S")

    if not dry_run and Path(record).exists():
        old = json.loads(Path(record).read_text() or "{}")
        if not old.get("dry_run"):
            raise SystemExit(f"{record} already holds a run (needed for its --undo): "
                             "give each run its own record, e.g. with the date and time")
    store = FaceStore(db_path)
    # The folder state only says which folders held nothing new for ONE database and
    # set of roots, at a point in its history: another database, other roots, or this
    # one restored from an older backup (fewer media rows) means listing everything.
    cache_key = {"db": str(Path(db_path).expanduser().resolve()), "roots": sorted(roots)}
    with store.connect() as db:
        max_media = db.execute("SELECT COALESCE(MAX(id), 0) FROM media").fetchone()[0]
    folders = {}
    if folder_state and Path(folder_state).exists():
        try:
            state = json.loads(Path(folder_state).read_text())
        except ValueError:
            state = {}  # unreadable: list everything this time
        if (state.get("key") == cache_key
            and isinstance(state.get("max_media_id"), int)
            and max_media >= state["max_media_id"]):
            folders = state.get("folders", {})
        elif state:
            log(json.dumps({"event": "folder state ignored",
                            "reason": "made for another database, other roots, or a "
                                      "database with more photos than this one"}))
    seen: dict = {}
    t0 = time.monotonic()
    # Every new file, also those a --limit leaves for later: their folders must stay
    # pending in the folder state, or the next run would skip them.
    all_found = find_new(store, parse_roots(roots), folders, seen)
    log(json.dumps({"event": "folders", "listed": sum(1 for v in seen.values()
                                                      if not v.get("skipped")),
                    "unchanged": sum(1 for v in seen.values() if v.get("skipped")),
                    "seconds": round(time.monotonic() - t0, 1)}))
    found = all_found[:limit] if limit else all_found
    by_kind = Counter((f["kind"], f["hidden"]) for f in found)
    log(json.dumps({"event": "new files", "count": len(found),
                    "images": by_kind[("image", 0)] + by_kind[("image", 1)],
                    "videos": by_kind[("video", 0)], "live_halves": by_kind[("video", 1)]}))
    report = {"started": started,
              "db": str(Path(db_path).expanduser().resolve()),
              "roots": roots, "batch": None, "media": [], "faces": 0, "named": Counter(),
              "grouped": 0, "unmatched": 0, "errors": [], "dry_run": dry_run}
    if not found:
        _write(record, report)
        if not dry_run:
            _save_folders(folder_state, seen, [], store, cache_key)
        return 0

    taken = dates_taken([f["path"] for f in found])
    engine = None
    if not no_faces:
        from .engine import FaceEngine

        if models is None:
            raise SystemExit("--models is needed to find faces (or pass --no-faces)")
        engine = FaceEngine(models, provider)
        matcher = Matcher(store, min_cos=min_cos, min_faces=min_faces)
    batch = uuid.uuid4().hex
    report["batch"] = batch
    if not dry_run:
        _write(record, report)  # the batch is on disk before anything is committed

    for n, item in enumerate(found, 1):
        if not _in_window(window):
            log(json.dumps({"event": "outside the time window: stopping", "done": n - 1}))
            report["stopped_early"] = True
            break
        path = item["path"]
        faces, size = [], None
        if engine is not None and not item["hidden"]:
            try:
                faces, size = look_for_faces(engine, path, item["kind"], threshold)
            except Exception as exc:  # one bad file must not stop the run
                # No media row: the next run tries this file again.
                report["errors"].append({"path": path, "error": str(exc)[:300]})
                continue
        if dry_run:
            report["media"].append({"path": path, "faces": len(faces)})
            report["faces"] += len(faces)
            continue
        now = time.time()
        with store.connect(write=True) as db:
            fields = {"library": item["library"], "taken_at": taken.get(path),
                      "hidden": item["hidden"]}
            if size:
                fields["width"], fields["height"] = size
            if db.execute("SELECT 1 FROM media WHERE path = ?", (path,)).fetchone():
                continue  # added meanwhile (another run)
            media = store.media_id(db, path, kind=item["kind"], **fields)
            report["media"].append({"id": media, "path": path})
            # Ownership in the same transaction as the row, so an interrupted run
            # (record not yet rewritten) can still be undone.
            db.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                       (f"{OWNER_KEY}{batch}:{media}", path))
            for box, score, vector in faces:
                person, cos = matcher.match(vector)
                if person is None:
                    source = "detected"
                    report["unmatched"] += 1
                elif matcher.names.get(person):
                    source = "engine"
                    report["named"][matcher.names[person]] += 1
                else:
                    source = "detected"  # joins an unnamed group
                    report["grouped"] += 1
                write_face(db, batch, media, item["kind"], box, score, pack(vector), person,
                           source, now)
                if person is not None:
                    matcher.add(person, vector)
                report["faces"] += 1
        if n % 100 == 0:
            log(json.dumps({"event": "progress", "done": n, "of": len(found),
                            "faces": report["faces"]}))
            _write(record, report)
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write(record, report)
    if not dry_run:
        # Folders with a file still without a media row (error, limit, time window)
        # are listed again next time.
        with store.connect() as db:
            pending = [f["path"] for f in all_found if not db.execute(
                "SELECT 1 FROM media WHERE path = ?", (f["path"],)).fetchone()]
        _save_folders(folder_state, seen, pending, store, cache_key)
    log(json.dumps({"event": "done", "media": len(report["media"]), "faces": report["faces"],
                    "named": sum(report["named"].values()), "grouped": report["grouped"],
                    "errors": len(report["errors"])}))
    return 0


def _save_folders(folder_state: Path | None, seen: dict, pending: list[str],
                  store, cache_key: dict) -> None:
    if not folder_state:
        return
    with store.connect() as db:
        max_media = db.execute("SELECT COALESCE(MAX(id), 0) FROM media").fetchone()[0]
    redo = {str(Path(p).parent) for p in pending}
    folders = {k: {"mtime": v["mtime"], "dirs": v["dirs"]}
               for k, v in seen.items() if k not in redo}
    _write(Path(folder_state), {"saved": time.strftime("%Y-%m-%d %H:%M:%S"),
                                "key": cache_key, "max_media_id": max_media,
                                "folders": folders})


def _write(record: Path, report: dict) -> None:
    record = Path(record)
    record.parent.mkdir(parents=True, exist_ok=True)
    tmp = record.with_suffix(record.suffix + ".tmp")
    tmp.write_text(json.dumps(report, indent=1, default=dict))
    tmp.replace(record)


def undo(db_path: Path, record: Path, log=print) -> int:
    """Take back one run: the faces it added that nobody changed since (a face someone
    named or took off on the site stays, with its photo), then hide the media rows it
    added that no face or track points at any more. Rows are hidden, not deleted, so
    their ids are never given to another photo (sharing rules are keyed by id); a
    later run does not add those files again."""
    from .store import FaceStore

    data = json.loads(Path(record).read_text())
    if data.get("dry_run") or not data.get("batch"):
        log("nothing to undo (dry run or empty run)")
        return 0
    if data.get("undone_at"):
        raise SystemExit(f"this run was already undone at {data['undone_at']}")
    if data.get("db") != str(Path(db_path).expanduser().resolve()):
        raise SystemExit(f"this record is for {data.get('db')}, not {db_path}")
    store = FaceStore(db_path)
    batch = data["batch"]
    removed_faces = kept_faces = removed = kept = 0
    with store.connect(write=True) as db:
        rows = db.execute("""SELECT id, face_id FROM face_history WHERE batch = ?
                             AND undone_at IS NULL""", (batch,)).fetchall()
        for row in rows:
            later = db.execute("""SELECT 1 FROM face_history WHERE face_id = ? AND id > ?
                                  AND batch <> ?""", (row["face_id"], row["id"], batch)).fetchone()
            rejected = db.execute("SELECT 1 FROM rejection WHERE face_id = ?",
                                  (row["face_id"],)).fetchone()
            if later or rejected:
                kept_faces += 1
                continue
            db.execute("DELETE FROM face WHERE id = ?", (row["face_id"],))
            db.execute("DELETE FROM face_history WHERE id = ?", (row["id"],))
            removed_faces += 1
        owned = {}
        for key, path in db.execute("SELECT key, value FROM meta WHERE key LIKE ?",
                                    (f"{OWNER_KEY}{batch}:%",)):
            owned[int(key.rsplit(":", 1)[1])] = path
        for entry in data.get("media", []):  # records written before ownership rows
            if isinstance(entry, dict) and isinstance(entry.get("id"), int):
                owned.setdefault(entry["id"], entry.get("path"))
        for media, path in sorted(owned.items()):
            row = db.execute("SELECT path FROM media WHERE id = ?", (media,)).fetchone()
            if row is None or row["path"] != path:
                continue  # gone, or the id now means another file
            used = db.execute("SELECT COUNT(*) FROM face WHERE media_id = ?",
                              (media,)).fetchone()[0]
            tracked = db.execute("SELECT COUNT(*) FROM track WHERE media_id = ?",
                                 (media,)).fetchone()[0]
            if used or tracked:
                kept += 1
                continue
            # Hidden, never deleted: a deleted id could be reused by a later photo and
            # inherit sharing rules (site.db visibility "photo:<id>") set on this one.
            db.execute("UPDATE media SET hidden = 1 WHERE id = ?", (media,))
            removed += 1
    data["undone_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _write(record, data)  # retired: never undone twice
    log(json.dumps({"faces_removed": removed_faces, "faces_kept": kept_faces,
                    "media_hidden": removed, "media_kept": kept}))
    return 0
