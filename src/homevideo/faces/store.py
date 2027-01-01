"""The faces database: media, faces, people and the history of every name change.

One SQLite file (``faces.db``), standard library only, so the family site can
use it directly. Each call opens and closes its own connection (WAL mode), so a
threaded web server never shares or leaks one.

- ``media``: one picture or video file. ``path`` is where this machine reads
  it; ``immich_path`` is the path Immich knew it by, when it came from Immich.
- ``face``: a box on a media file (fractions 0-1 of the upright picture; for a
  video, the frame at ``frame_ms``), its detection score, its fingerprint
  (512 float32, 2 KB, or NULL), the person, and where that name came from:
  ``apple`` (named in Apple Photos), ``human`` (a person on the site or a hand
  merge), ``immich`` (Immich's recognition), ``engine`` (our suggestion
  accepted automatically). ``locked`` faces are never changed by the engine;
  only a person can change them.
- ``person``: one row per person; named people have unique names
  (Unicode case-insensitive, see name_key): ``name`` is the label a person is told
  apart by, which is their name unless someone else is called the same (``labels.py``;
  ``plain_name`` then holds the name itself). Unnamed people are face groups waiting
  for a name.
- ``face_history``: every assignment change (who, when, which batch), so a
  merge, rename or tap can be undone.
- ``rejection``: "not this person" answers, so the engine never suggests that
  person for that face again.
- ``face_look``: the photos and videos that are somebody's own (added on the site),
  and whether faces were looked for in them yet (``homevideo.site.newfaces``).
- ``person_info``, ``family``, ``family_member``, ``edit_history``: details on
  a person and the family tree (see ``family.py``).
"""

from __future__ import annotations

import json
import unicodedata
import sqlite3
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

from .changes import ChangesMixin
from .family import FAMILY_SCHEMA, INFO_COLUMNS, FamilyMixin
from .labels import LABEL_SCHEMA, AmbiguousName, LabelsMixin

SCHEMA_VERSION = 1
# Names a machine put on a face and nobody has checked (while the face is unlocked).
GUESS_SOURCES = ("immich", "engine")

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS media (
    id INTEGER PRIMARY KEY,
    path TEXT NOT NULL UNIQUE,
    immich_path TEXT,
    kind TEXT NOT NULL DEFAULT 'image',      -- image | video
    library TEXT,
    width INTEGER, height INTEGER,           -- upright size, when known
    taken_at TEXT,
    checksum TEXT,
    hidden INTEGER NOT NULL DEFAULT 0,       -- e.g. the motion half of a Live Photo
    immich_asset_ids TEXT                    -- JSON list
);
CREATE INDEX IF NOT EXISTS media_immich_path ON media(immich_path);
CREATE TABLE IF NOT EXISTS person (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    name_key TEXT NOT NULL DEFAULT '',       -- name_key(name): NFKC + Unicode case folding
    hidden INTEGER NOT NULL DEFAULT 0,
    birth_date TEXT,
    cover_face_id INTEGER,
    merged_into INTEGER,                     -- set when merged away: the name now means this person
    created_at REAL NOT NULL,
    created_by TEXT,
    immich_ids TEXT                          -- JSON list of "owner:personGroupId"
);
CREATE TABLE IF NOT EXISTS face (
    id INTEGER PRIMARY KEY,
    media_id INTEGER NOT NULL REFERENCES media(id),
    frame_ms INTEGER,                        -- video frame, NULL for pictures
    x1 REAL NOT NULL, y1 REAL NOT NULL, x2 REAL NOT NULL, y2 REAL NOT NULL,
    score REAL,
    embedding BLOB,
    model TEXT,
    person_id INTEGER REFERENCES person(id),
    source TEXT NOT NULL,                    -- apple | human | immich | engine | detected
    locked INTEGER NOT NULL DEFAULT 0,
    assigned_by TEXT,
    assigned_at REAL,
    drawn INTEGER NOT NULL DEFAULT 0,        -- box drawn by a person, not found by a detector
    immich_face_id TEXT UNIQUE,
    deleted_at REAL
);
CREATE INDEX IF NOT EXISTS face_media ON face(media_id);
CREATE INDEX IF NOT EXISTS face_person ON face(person_id);
CREATE TABLE IF NOT EXISTS face_history (
    id INTEGER PRIMARY KEY,
    batch TEXT NOT NULL,
    face_id INTEGER NOT NULL,
    old_person_id INTEGER, new_person_id INTEGER,
    old_source TEXT, new_source TEXT,
    old_locked INTEGER, new_locked INTEGER,
    username TEXT NOT NULL,
    reason TEXT,
    created_at REAL NOT NULL,
    undone_at REAL
);
CREATE INDEX IF NOT EXISTS face_history_batch ON face_history(batch);
CREATE INDEX IF NOT EXISTS face_history_face ON face_history(face_id);
CREATE TABLE IF NOT EXISTS person_history (
    id INTEGER PRIMARY KEY,
    batch TEXT NOT NULL,
    person_id INTEGER NOT NULL,
    old_name TEXT, new_name TEXT,
    old_hidden INTEGER, new_hidden INTEGER,
    old_merged_into INTEGER, new_merged_into INTEGER,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    undone_at REAL
);
CREATE TABLE IF NOT EXISTS rejection (
    face_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (face_id, person_id)
);
CREATE TABLE IF NOT EXISTS rejection_history (   -- so undo also puts "not this person" back
    id INTEGER PRIMARY KEY,
    batch TEXT NOT NULL,
    face_id INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    action TEXT NOT NULL,                    -- add | remove
    old_username TEXT,                       -- the rejection that was there before, if any
    old_created_at REAL,
    undone_at REAL
);
CREATE INDEX IF NOT EXISTS rejection_history_batch ON rejection_history(batch);
CREATE TABLE IF NOT EXISTS track (           -- one person's continuous appearance in one shot
    id INTEGER PRIMARY KEY,
    media_id INTEGER NOT NULL REFERENCES media(id),
    scan_key TEXT NOT NULL,                  -- the video's key in the scan
    video_person INTEGER NOT NULL,           -- tracks of one person in this video share it
    shot INTEGER,
    start_ms INTEGER NOT NULL, end_ms INTEGER NOT NULL,
    face_frames INTEGER NOT NULL DEFAULT 0,  -- frames with the face seen
    body_frames INTEGER NOT NULL DEFAULT 0,  -- frames with only the body seen
    quality REAL,
    suggest TEXT, suggest_score REAL,        -- a name the engine was not sure enough of
    run TEXT NOT NULL,                       -- import batch
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS track_media ON track(media_id);
CREATE TABLE IF NOT EXISTS track_point (
    track_id INTEGER NOT NULL REFERENCES track(id),
    t_ms INTEGER NOT NULL,
    fx1 REAL, fy1 REAL, fx2 REAL, fy2 REAL,  -- face box (0-1), when the face was seen
    bx1 REAL, by1 REAL, bx2 REAL, by2 REAL,  -- body box (0-1), when the body was seen
    q REAL                                   -- face quality 0-1
);
CREATE INDEX IF NOT EXISTS track_point_track ON track_point(track_id);
-- The versions of one media file, linked by its id: the original as it is on
-- disk (what ffprobe says of it) and each copy made from it for playing.
CREATE TABLE IF NOT EXISTS media_version (
    media_id INTEGER NOT NULL REFERENCES media(id),
    kind TEXT NOT NULL,                      -- original | play (H.264 any browser plays) | ...
    path TEXT NOT NULL,                      -- the file (the original's own path for original)
    vcodec TEXT, acodec TEXT,
    width INTEGER, height INTEGER,           -- as stored (not turned upright)
    secs REAL, bytes INTEGER,
    transfer TEXT,                           -- colour transfer; arib-std-b67 / smpte2084 = HDR
    recipe TEXT,                             -- how a copy was made; NULL for the original
    made_at REAL NOT NULL,                   -- when this row was written
    PRIMARY KEY (media_id, kind)
);
CREATE INDEX IF NOT EXISTS media_version_path ON media_version(path);
-- Photos and videos somebody added on the site (homevideo.site.newfaces): whose each is,
-- and whether faces were looked for in it. Faces on these help to name faces on the same
-- person's photos only: see ``nobodys``.
CREATE TABLE IF NOT EXISTS face_look (
    media_id INTEGER PRIMARY KEY REFERENCES media(id),
    owner TEXT NOT NULL,                     -- a login
    tries INTEGER NOT NULL DEFAULT 0,
    at REAL NOT NULL,                        -- the last try
    done INTEGER NOT NULL DEFAULT 0,         -- 1: looked at, or to be left alone
    error TEXT
);
"""

# A counter in meta that SQLite itself bumps on every change that matters to a
# cache of faces/photos (whoever writes: the site, an import, the engine), so
# version() is one row read instead of scans of the whole face table. Embeddings,
# scores and family details (edit_history, person_info) are left out on purpose.
CHANGE_WATCH = {
    "face": "person_id, locked, frame_ms, track_id, deleted_at, x1, y1, x2, y2, kind, media_id",
    "person": "name, hidden, merged_into",
    "face_history": "undone_at",
    "person_history": "undone_at",
    "rejection": None,
    "track": None,
    "media": "path, kind, library, width, height, taken_at, hidden, immich_asset_ids",
}
_BUMP = "UPDATE meta SET value = CAST(value AS INTEGER) + 1 WHERE key = 'changes';"


def change_triggers() -> list[str]:
    out = []
    for table, cols in CHANGE_WATCH.items():
        for what, event in (("i", "INSERT"), ("d", "DELETE"),
                            ("u", f"UPDATE OF {cols}" if cols else "UPDATE")):
            out.append(f"CREATE TRIGGER IF NOT EXISTS chg_{table}_{what} AFTER {event} "
                       f"ON {table} BEGIN {_BUMP} END")
    return out


FACE_COLUMNS = ("id", "media_id", "frame_ms", "x1", "y1", "x2", "y2", "score", "person_id",
                "source", "locked", "assigned_by", "assigned_at", "drawn")


def pack(vector) -> bytes | None:
    """512 floats -> 2 KB blob (float32, little-endian)."""
    if vector is None:
        return None
    import array

    values = array.array("f", (float(v) for v in vector))
    if values.itemsize != 4:
        raise ValueError("float32 expected")
    return values.tobytes()


def unpack(blob: bytes | None) -> list[float] | None:
    if blob is None:
        return None
    import array

    values = array.array("f")
    values.frombytes(blob)
    return values.tolist()


def nobodys(db, media: str = "f.media_id") -> str:
    """SQL, to go after a WHERE: only what is on a photo or video that is nobody's own.
    What somebody added on the site is theirs, private unless they share it, so its faces
    never say who is on anyone else's pictures."""
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'face_look'").fetchone() is None:
        return ""  # (a database opened read only that no site has used yet)
    return f" AND {media} NOT IN (SELECT media_id FROM face_look)"


def name_key(name: str | None) -> str:
    """How names are compared: spaces collapsed, NFKC, Unicode case folding (José = JOSÉ)."""
    return unicodedata.normalize("NFKC", " ".join((name or "").split())).casefold()


def clamp_box(box) -> tuple[float, float, float, float]:
    x1, y1, x2, y2 = (min(1.0, max(0.0, float(v))) for v in box)
    if x2 <= x1 or y2 <= y1:
        raise ValueError("a box needs x2 > x1 and y2 > y1 (fractions of the picture)")
    return x1, y1, x2, y2


class FaceStore(FamilyMixin, LabelsMixin, ChangesMixin):
    def __init__(self, path: Path | str, read_only: bool = False):
        """``read_only``: open without creating or upgrading anything (the file must
        exist); every connection is then SQLite read-only. Tools that only look,
        like ``faces cluster``, use it so they never change the live database."""
        self.path = str(Path(path).expanduser())
        self.read_only = read_only
        if read_only:
            if not Path(self.path).exists():
                raise FileNotFoundError(self.path)
            return
        with self.connect() as db:
            db.executescript(SCHEMA)
            db.executescript(FAMILY_SCHEMA)
            db.executescript(LABEL_SCHEMA)
            for table, column, decl in (
                    ("person", "merged_into", "INTEGER"),
                    ("person", "plain_name", "TEXT NOT NULL DEFAULT ''"),  # see labels.py
                    ("person_history", "old_plain", "TEXT"),  # NULL: the name itself
                    ("person_history", "new_plain", "TEXT"),
                    ("person_history", "old_merged_into", "INTEGER"),
                    ("person_history", "new_merged_into", "INTEGER"),
                    ("face", "track_id", "INTEGER"),  # the track it belongs to
                    ("face", "kind", "TEXT NOT NULL DEFAULT 'face'"),  # face | body
                    *(("person_info", c, d) for c, d in INFO_COLUMNS)):
                have = {r[1] for r in db.execute(f"PRAGMA table_info({table})")}
                if column not in have:  # databases made before the column existed
                    db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            db.execute("CREATE INDEX IF NOT EXISTS face_track ON face(track_id)")
            have = {r[1] for r in db.execute("PRAGMA table_info(person)")}
            if "name_key" not in have:  # made before Unicode name keys: fill them in
                db.execute("ALTER TABLE person ADD COLUMN name_key TEXT NOT NULL DEFAULT ''")
                for row in db.execute("SELECT id, name FROM person").fetchall():
                    db.execute("UPDATE person SET name_key = ? WHERE id = ?",
                               (name_key(row["name"]), row["id"]))
            db.execute("DROP INDEX IF EXISTS person_name")
            db.execute("CREATE UNIQUE INDEX IF NOT EXISTS person_name_key ON person(name_key) "
                       "WHERE name_key <> ''")
            db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('schema', ?)",
                       (str(SCHEMA_VERSION),))
            db.execute("INSERT OR IGNORE INTO meta(key, value) VALUES ('changes', '0')")
            for sql in change_triggers():
                db.execute(sql)

    @contextmanager
    def connect(self, write: bool = False):
        """One connection for one call. ``write=True`` takes the write lock first
        (BEGIN IMMEDIATE), so an edit reads the state it records in history and
        changes it without another writer slipping in between."""
        if self.read_only:
            if write:
                raise PermissionError("this FaceStore was opened read-only")
            db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=30)
            try:
                db.row_factory = sqlite3.Row
                yield db
            finally:
                db.close()
            return
        db = sqlite3.connect(self.path, timeout=30)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                if write:
                    db.execute("BEGIN IMMEDIATE")
                yield db
        finally:
            db.close()

    # ------------------------------------------------------------ media

    def media_id(self, db, path: str, *, kind: str | None = None, create: bool = True,
                 **fields) -> int | None:
        row = db.execute("SELECT id FROM media WHERE path = ?", (str(path),)).fetchone()
        if row:
            return row["id"]
        if not create:
            return None
        cols = {"path": str(path), "kind": kind or "image", **fields}
        names = ", ".join(cols)
        marks = ", ".join("?" for _ in cols)
        return db.execute(f"INSERT INTO media ({names}) VALUES ({marks})",
                          tuple(cols.values())).lastrowid

    # ------------------------------------------------------------ versions

    VERSION_FIELDS = ("path", "vcodec", "acodec", "width", "height", "secs", "bytes",
                      "transfer", "recipe")

    def versions(self, media_id: int) -> dict[str, dict]:
        """kind -> what is recorded of that version of the media file ({} when
        none is, or the database was made before versions were kept)."""
        with self.connect() as db:
            try:
                rows = db.execute("SELECT * FROM media_version WHERE media_id = ?",
                                  (int(media_id),)).fetchall()
            except sqlite3.OperationalError:  # an old file opened read-only
                return {}
        return {r["kind"]: {k: r[k] for k in (*self.VERSION_FIELDS, "made_at")} for r in rows}

    def all_versions(self) -> dict[int, dict[str, dict]]:
        """media id -> versions(media id), for everything recorded."""
        with self.connect() as db:
            try:
                rows = db.execute("SELECT * FROM media_version").fetchall()
            except sqlite3.OperationalError:
                return {}
        out: dict[int, dict[str, dict]] = {}
        for r in rows:
            out.setdefault(r["media_id"], {})[r["kind"]] = {
                k: r[k] for k in (*self.VERSION_FIELDS, "made_at")}
        return out

    def version_claims(self, path: str) -> set[tuple[int, str]]:
        """The (media id, kind) pairs whose version is the file at ``path``: who a
        copy found on disk belongs to."""
        with self.connect() as db:
            try:
                return {(r["media_id"], r["kind"]) for r in db.execute(
                    "SELECT media_id, kind FROM media_version WHERE path = ?", (str(path),))}
            except sqlite3.OperationalError:
                return set()

    def set_version(self, media_id: int, kind: str, path: str, **fields) -> None:
        """Record (or replace) one version of a media file. ``fields``: any of
        VERSION_FIELDS; the ones left out are stored as unknown."""
        extra = set(fields) - set(self.VERSION_FIELDS)
        if extra or not kind:
            raise ValueError(f"not a version field: {sorted(extra)}" if extra else "a kind is needed")
        cols = {"path": str(path), **{k: fields.get(k) for k in self.VERSION_FIELDS if k != "path"}}
        with self.connect(write=True) as db:
            db.execute(f"""INSERT OR REPLACE INTO media_version (media_id, kind, {", ".join(cols)}, made_at)
                           VALUES (?, ?, {", ".join("?" for _ in cols)}, ?)""",
                       (int(media_id), kind, *cols.values(), time.time()))

    def drop_version(self, media_id: int, kind: str) -> None:
        with self.connect(write=True) as db:
            db.execute("DELETE FROM media_version WHERE media_id = ? AND kind = ?",
                       (int(media_id), kind))

    # ------------------------------------------------------------ people

    def person_id(self, db, name: str, user: str, *, create: bool = True) -> int | None:
        """The person a name means: whoever has it as their label (someone merged
        away: whom they were merged into). A name nobody has is a new person when
        ``create``; a bare name several people share is nobody in particular
        (None, or ``AmbiguousName`` where a person would be made)."""
        name = " ".join((name or "").split())
        if not name:
            raise ValueError("a person needs a name")
        row = db.execute("""SELECT id, merged_into FROM person
                            WHERE name_key = ? AND name_key <> ''""", (name_key(name),)).fetchone()
        seen = set()
        while row is not None and row["merged_into"] is not None and row["id"] not in seen:
            seen.add(row["id"])  # a merged-away name means the person it was merged into
            row = db.execute("SELECT id, merged_into FROM person WHERE id = ?",
                             (row["merged_into"],)).fetchone()
        if row:
            return row["id"]
        called = self._holders(db, name)
        if len(called) == 1:
            return called[0]["id"]
        if called and create:
            raise AmbiguousName(name, [{"id": r["id"], "name": r["name"]} for r in called])
        if called or not create:
            return None
        return db.execute("""INSERT INTO person (name, name_key, created_at, created_by)
                             VALUES (?, ?, ?, ?)""",
                          (name, name_key(name), time.time(), user)).lastrowid

    def named_person(self, person_id: int) -> dict | None:
        """{"id", "name"} of a named person as they are now (after merges), else None."""
        with self.connect() as db:
            row = db.execute("SELECT id, name FROM person WHERE id = ?",
                             (self._survivor(db, person_id),)).fetchone()
        return {"id": row["id"], "name": row["name"]} if row and row["name"] else None

    def people(self, include_unnamed: bool = False) -> list[dict]:
        where = "" if include_unnamed else "WHERE p.name <> ''"
        with self.connect() as db:
            rows = db.execute(f"""
                SELECT p.id, p.name, p.hidden, p.cover_face_id,
                       COUNT(f.id) AS faces,
                       SUM(f.locked) AS locked_faces,
                       COUNT(DISTINCT f.media_id) AS media
                FROM person p LEFT JOIN face f ON f.person_id = p.id AND f.deleted_at IS NULL
                {where}
                GROUP BY p.id ORDER BY faces DESC, p.name""").fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ faces

    def _face_dict(self, row) -> dict:
        out = {k: row[k] for k in FACE_COLUMNS}
        out["name"] = row["name"] or None
        out["box"] = [row["x1"], row["y1"], row["x2"], row["y2"]]
        out["path"] = row["path"]
        out["has_embedding"] = row["has_embedding"]
        if "kind" in row.keys() and row["kind"] == "body":
            out["body"] = True  # a body the face scan followed: no face to show
        # In an unnamed group someone hid (not family, or not a face at all).
        if "person_hidden" in row.keys() and row["person_hidden"] and not out["name"]:
            out["set_aside"] = True
        return out

    def faces_for_media(self, paths: list[str]) -> dict[str, list[dict]]:
        """Faces on these files (by ``media.path``), with names. Missing files map to []."""
        out: dict[str, list[dict]] = {str(p): [] for p in paths}
        if not paths:
            return out
        with self.connect() as db:
            for start in range(0, len(paths), 500):
                chunk = [str(p) for p in paths[start:start + 500]]
                marks = ", ".join("?" for _ in chunk)
                rows = db.execute(f"""
                    SELECT f.*, m.path, p.name, f.embedding IS NOT NULL AS has_embedding,
                           p.hidden AS person_hidden
                    FROM face f JOIN media m ON m.id = f.media_id
                    LEFT JOIN person p ON p.id = f.person_id
                    WHERE m.path IN ({marks}) AND f.deleted_at IS NULL
                    ORDER BY m.path, f.frame_ms, f.x1""", chunk).fetchall()
                for row in rows:
                    out[row["path"]].append(self._face_dict(row))
        return out

    def track_spans(self, path: str) -> list[dict]:
        """When each named person is on screen in this video, from the tracks
        (``faces import-tracks``): [{"name", "start_ms", "end_ms"}], by start.
        A track's name is the name on its faces; [] before tracks are imported."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT DISTINCT t.id, t.start_ms, t.end_ms, p.name
                FROM track t JOIN media m ON m.id = t.media_id
                JOIN face f ON f.track_id = t.id AND f.deleted_at IS NULL
                JOIN person p ON p.id = f.person_id
                WHERE m.path = ? AND p.name <> ''
                ORDER BY t.start_ms, t.id""", (str(path),)).fetchall()
        return [{"name": r["name"], "start_ms": r["start_ms"], "end_ms": r["end_ms"]}
                for r in rows]

    def sightings(self, person_id: int) -> dict[str, list[tuple[float, float] | None]]:
        """Where a person's faces are: {path: [(start, end) in seconds on a video: the
        face's track, or the one frame it was seen in; None on a picture]}."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT DISTINCT m.path, m.kind, f.frame_ms, t.start_ms, t.end_ms
                FROM face f JOIN media m ON m.id = f.media_id LEFT JOIN track t ON t.id = f.track_id
                WHERE f.person_id = ? AND f.deleted_at IS NULL""", (person_id,)).fetchall()
        out: dict[str, list] = {}
        for r in rows:
            start = r["start_ms"] if r["start_ms"] is not None else r["frame_ms"]
            end = r["end_ms"] if r["start_ms"] is not None else r["frame_ms"]
            out.setdefault(r["path"], []).append(
                None if start is None or r["kind"] == "image" else (start / 1000, end / 1000))
        return out

    def face_spans(self, path: str) -> dict[int, tuple[int, int]]:
        """When the track of each face on this video is on screen, named or not:
        {face id: (start_ms, end_ms)}. Faces that belong to no track are left out."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT f.id, t.start_ms, t.end_ms
                FROM face f JOIN track t ON t.id = f.track_id
                JOIN media m ON m.id = f.media_id
                WHERE m.path = ? AND f.deleted_at IS NULL""", (str(path),)).fetchall()
        return {r["id"]: (r["start_ms"], r["end_ms"]) for r in rows}

    def face(self, face_id: int) -> dict | None:
        with self.connect() as db:
            row = db.execute("""
                SELECT f.*, m.path, p.name, f.embedding IS NOT NULL AS has_embedding
                FROM face f JOIN media m ON m.id = f.media_id
                LEFT JOIN person p ON p.id = f.person_id WHERE f.id = ?""",
                             (face_id,)).fetchone()
        return self._face_dict(row) if row else None

    def _record(self, db, batch: str, face_row, new_person: int | None, new_source: str,
                new_locked: int, user: str, reason: str) -> None:
        db.execute("""INSERT INTO face_history (batch, face_id, old_person_id, new_person_id,
                      old_source, new_source, old_locked, new_locked, username, reason, created_at)
                      VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                   (batch, face_row["id"], face_row["person_id"], new_person, face_row["source"],
                    new_source, face_row["locked"], new_locked, user, reason, time.time()))
        db.execute("""UPDATE face SET person_id = ?, source = ?, locked = ?, assigned_by = ?,
                      assigned_at = ? WHERE id = ?""",
                   (new_person, new_source, new_locked, user, time.time(), face_row["id"]))

    def assign(self, face_ids, name: str | None, user: str, *, reason: str = "tap",
               lock: bool = True) -> str:
        """Put these faces on the person called ``name`` (created if new), or on nobody.

        A person doing this locks the faces, so the engine never changes them.
        Returns the batch id, for ``undo``.
        """
        if isinstance(face_ids, int):
            face_ids = [face_ids]
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            person = self.person_id(db, name, user) if name else None
            for face_id in face_ids:
                row = db.execute("SELECT * FROM face WHERE id = ? AND deleted_at IS NULL",
                                 (face_id,)).fetchone()
                if row is None:
                    raise KeyError(f"no face {face_id}")
                self._record(db, batch, row, person, "human", int(lock), user, reason)
                if person is not None:
                    self._unreject(db, batch, face_id, person)
        return batch

    def _unreject(self, db, batch: str, face_id: int, person: int) -> None:
        old = db.execute("SELECT * FROM rejection WHERE face_id = ? AND person_id = ?",
                         (face_id, person)).fetchone()
        if old is None:
            return
        db.execute("""INSERT INTO rejection_history (batch, face_id, person_id, action,
                      old_username, old_created_at) VALUES (?, ?, ?, 'remove', ?, ?)""",
                   (batch, face_id, person, old["username"], old["created_at"]))
        db.execute("DELETE FROM rejection WHERE face_id = ? AND person_id = ?", (face_id, person))

    def reject(self, face_ids, user: str) -> str:
        """\"Not this person\": take the faces off their person and never suggest
        that person for them again. One batch for all of them, for ``undo``."""
        if isinstance(face_ids, int):
            face_ids = [face_ids]
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            for face_id in face_ids:
                row = db.execute("SELECT * FROM face WHERE id = ?", (face_id,)).fetchone()
                if row is None:
                    raise KeyError(f"no face {face_id}")
                if row["person_id"] is not None:
                    old = db.execute("SELECT * FROM rejection WHERE face_id = ? AND person_id = ?",
                                     (face_id, row["person_id"])).fetchone()
                    db.execute("""INSERT INTO rejection_history (batch, face_id, person_id, action,
                                  old_username, old_created_at) VALUES (?, ?, ?, 'add', ?, ?)""",
                               (batch, face_id, row["person_id"], old["username"] if old else None,
                                old["created_at"] if old else None))
                    db.execute("INSERT OR REPLACE INTO rejection VALUES (?, ?, ?, ?)",
                               (face_id, row["person_id"], user, time.time()))
                self._record(db, batch, row, None, "human", 1, user, "not this person")
        return batch

    def remove_face(self, face_id: int, user: str) -> str:
        """A wrong box (not a face, or far too big): take it away. Its name, if
        any, stays in the history; ``undo`` brings the box back as it was."""
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM face WHERE id = ? AND deleted_at IS NULL",
                             (face_id,)).fetchone()
            if row is None:
                raise KeyError(f"no face {face_id}")
            db.execute("""INSERT INTO face_history (batch, face_id, old_person_id, new_person_id,
                          old_source, new_source, old_locked, new_locked, username, reason,
                          created_at) VALUES (?, ?, ?, ?, ?, 'removed', ?, ?, ?, 'wrong box', ?)""",
                       (batch, face_id, row["person_id"], row["person_id"], row["source"],
                        row["locked"], row["locked"], user, time.time()))
            db.execute("UPDATE face SET deleted_at = ? WHERE id = ?", (time.time(), face_id))
        return batch

    def version(self) -> tuple:
        """Changes whenever faces, names or face history change (for caches), also
        when a tool writes names straight into the table (an import). Details
        and family links (edit_history) are left out on purpose: they don't change
        any face, and counting them made every family edit redo all faces. New media
        rows and hidden media count too, so a photo added (or hidden) with no face
        reaches the site.

        Where the change triggers are in place (any database a FaceStore has
        opened for writing) this is one row; otherwise (an old file opened
        read-only) the same is worked out from whole-table sums."""
        with self.connect() as db:
            have = db.execute("SELECT COUNT(*) FROM sqlite_master WHERE type = 'trigger' "
                              "AND name LIKE 'chg\\_%' ESCAPE '\\'").fetchone()[0]
            row = db.execute("SELECT value FROM meta WHERE key = 'changes'").fetchone()
            if row is not None and have == 3 * len(CHANGE_WATCH):
                return ("changes", int(row[0]))
            return tuple(db.execute("""SELECT
                (SELECT COUNT(*) FROM face), (SELECT COALESCE(SUM(frame_ms), 0) FROM face),
                (SELECT TOTAL(COALESCE(person_id, 0) * 2 + locked) FROM face),
                (SELECT COALESCE(MAX(id), 0) FROM face_history),
                (SELECT COUNT(undone_at) FROM face_history),
                (SELECT COALESCE(MAX(id), 0) FROM person_history),
                (SELECT COUNT(undone_at) FROM person_history),
                (SELECT COUNT(*) FROM rejection),
                (SELECT COALESCE(MAX(id), 0) FROM track), (SELECT COUNT(*) FROM track),
                (SELECT COUNT(track_id) FROM face),
                (SELECT COALESCE(MAX(id), 0) FROM media),
                (SELECT TOTAL(hidden) FROM media)""").fetchone())

    def add_face(self, media_path: str, box, user: str, *, name: str | None = None,
                 frame_ms: int | None = None, embedding=None, score: float | None = None,
                 model: str | None = None, drawn: bool = True, media_kind: str | None = None,
                 source: str = "human", lock: bool = True) -> tuple[int, str]:
        """Add a face, e.g. a box someone drew around a face the detector missed.

        ``box`` is (x1, y1, x2, y2) in fractions of the upright picture (or of
        the video frame at ``frame_ms``). Returns (face id, history batch).
        """
        x1, y1, x2, y2 = clamp_box(box)
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            media = self.media_id(db, media_path, kind=media_kind or
                                  ("video" if frame_ms is not None else "image"))
            person = self.person_id(db, name, user) if name else None
            face_id = db.execute("""
                INSERT INTO face (media_id, frame_ms, x1, y1, x2, y2, score, embedding, model,
                                  person_id, source, locked, assigned_by, assigned_at, drawn)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (media, frame_ms, x1, y1, x2, y2, score, pack(embedding), model, person,
                 source, int(lock), user, time.time(), int(drawn))).lastrowid
            db.execute("""INSERT INTO face_history (batch, face_id, old_person_id, new_person_id,
                          old_source, new_source, old_locked, new_locked, username, reason,
                          created_at) VALUES (?, ?, NULL, ?, NULL, ?, NULL, ?, ?, ?, ?)""",
                       (batch, face_id, person, source, int(lock), user,
                        "drawn box" if drawn else "added", time.time()))
        return face_id, batch

    @staticmethod
    def forget_faces(db, media_id: int) -> None:
        """The faces on a photo or video that is deleted for good, and what was noted about
        them. Each leaves an empty row, so that its number never means another face (a page
        still open, a picture chosen for someone), and so do the changes made to it: who may be
        told of a change goes by the pictures it was on (``changes``)."""
        mine = "(SELECT id FROM face WHERE media_id = ?)"
        db.execute(f"""UPDATE face_history SET old_person_id = NULL, new_person_id = NULL, reason = 'gone',
                       undone_at = COALESCE(undone_at, ?) WHERE face_id IN {mine}""", (time.time(), media_id))
        for table in ("rejection", "rejection_history", "person_portrait"):
            db.execute(f"DELETE FROM {table} WHERE face_id IN {mine}", (media_id,))
        db.execute(f"UPDATE person SET cover_face_id = NULL WHERE cover_face_id IN {mine}", (media_id,))
        db.execute("""UPDATE face SET deleted_at = ?, embedding = NULL, person_id = NULL, score = NULL,
                      x1 = 0, y1 = 0, x2 = 0, y2 = 0, frame_ms = NULL, source = 'removed', locked = 0,
                      assigned_by = NULL, assigned_at = NULL, track_id = NULL WHERE media_id = ?""",
                   (time.time(), media_id))
        db.execute("DELETE FROM track_point WHERE track_id IN (SELECT id FROM track WHERE media_id = ?)",
                   (media_id,))
        db.execute("DELETE FROM track WHERE media_id = ?", (media_id,))
        db.execute("DELETE FROM face_look WHERE media_id = ?", (media_id,))

    def set_embedding(self, face_id: int, vector, model: str) -> None:
        with self.connect() as db:
            db.execute("UPDATE face SET embedding = ?, model = ? WHERE id = ?",
                       (pack(vector), model, face_id))

    # ------------------------------------------------------------ people edits

    def rename_person(self, person_id: int, new_name: str, user: str, *,
                      apart: bool = False) -> str:
        """Rename a person; if another person already has that name, merge into
        them. ``apart``: they are not the same person, so this one becomes one
        more person of that name (``labels.py``) and nobody is merged. Without
        it, a name several people share and none has as their label is refused
        (``AmbiguousName``): which of them is meant?"""
        new_name = " ".join((new_name or "").split())
        if not new_name:
            raise ValueError("a person needs a name")
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            row = db.execute("SELECT * FROM person WHERE id = ?", (person_id,)).fetchone()
            if row is None:
                raise KeyError(f"no person {person_id}")
            if name_key(new_name) == name_key(row["plain_name"] or row["name"]):
                apart = True  # their own name spelled another way: nobody else is meant
            if not apart:
                other = self.person_id(db, new_name, user, create=False)
                if other is not None and other != person_id:
                    return self._merge(db, batch, person_id, other, user)
                called = [r for r in self._holders(db, new_name) if r["id"] != person_id]
                if other is None and called:
                    raise AmbiguousName(new_name, [{"id": r["id"], "name": r["name"]}
                                                   for r in called])
            alias = db.execute("""SELECT id FROM person WHERE name_key = ? AND id <> ?
                                  AND merged_into IS NOT NULL""",
                               (name_key(new_name), person_id)).fetchone()
            if alias is not None:  # a name merged into someone: it still means them
                whom = ("this person" if self._survivor(db, alias["id"]) == person_id
                        else "someone else")
                raise ValueError(f"{new_name} was merged into {whom}; "
                                 "undo that merge to use the name again")
            self._call(db, person_id, new_name)
            self._relabel(db)
            now = db.execute("SELECT name, plain_name FROM person WHERE id = ?",
                             (person_id,)).fetchone()
            db.execute("""INSERT INTO person_history (batch, person_id, old_name, new_name,
                          old_plain, new_plain, old_hidden, new_hidden, old_merged_into,
                          new_merged_into, username, created_at)
                          VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                       (batch, person_id, row["name"], now["name"], row["plain_name"] or None,
                        now["plain_name"] or None, row["hidden"], row["hidden"],
                        row["merged_into"], row["merged_into"], user, time.time()))
        return batch

    def set_hidden(self, person_ids, hidden: bool, user: str) -> str:
        """Hide unnamed groups of look-alike faces ("not family": classmates, passers-by),
        or bring them back. Their faces stay as they are; ``undo`` takes it back.
        A named or merged-away person is refused: hiding a group is not for them."""
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            for pid in dict.fromkeys(int(i) for i in person_ids):
                row = db.execute("SELECT * FROM person WHERE id = ?", (pid,)).fetchone()
                if row is None:
                    raise KeyError(f"no person {pid}")
                if row["name"] or row["merged_into"] is not None:
                    raise ValueError("only groups nobody has named can be set aside")
                if bool(row["hidden"]) == bool(hidden):
                    continue
                db.execute("""INSERT INTO person_history (batch, person_id, old_name, new_name,
                              old_hidden, new_hidden, old_merged_into, new_merged_into, username,
                              created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                           (batch, pid, row["name"], row["name"], row["hidden"], int(hidden),
                            None, None, user, time.time()))
                db.execute("UPDATE person SET hidden = ? WHERE id = ?", (int(hidden), pid))
        return batch

    def set_aside(self) -> dict[int, dict]:
        """Unnamed groups a person set aside as not family (hidden through the site,
        still hidden, not undone): {person id: {"username", "created_at"}}. Groups
        hidden some other way (Immich's own hidden ones) are not in it."""
        with self.connect() as db:
            rows = db.execute("""
                SELECT h.person_id, h.username, h.created_at FROM person_history h
                JOIN person p ON p.id = h.person_id
                WHERE h.undone_at IS NULL AND h.new_hidden = 1 AND COALESCE(h.old_hidden, 0) = 0
                  AND h.new_merged_into IS NULL AND p.hidden = 1 AND p.name = ''
                  AND p.merged_into IS NULL
                ORDER BY h.id""").fetchall()
        return {r["person_id"]: {"username": r["username"], "created_at": r["created_at"]}
                for r in rows}

    @staticmethod
    def _survivor(db, person_id: int) -> int:
        seen = set()
        while person_id not in seen:
            seen.add(person_id)
            row = db.execute("SELECT merged_into FROM person WHERE id = ?", (person_id,)).fetchone()
            if row is None or row["merged_into"] is None:
                break
            person_id = row["merged_into"]
        return person_id

    def merge_people(self, source_id: int, target_id: int, user: str) -> str:
        """Move every face of ``source_id`` to ``target_id``. Faces a person named are
        locked on the target; unchecked machine guesses move as guesses."""
        batch = uuid.uuid4().hex
        with self.connect(write=True) as db:
            return self._merge(db, batch, source_id, target_id, user)

    def _merge(self, db, batch: str, source_id: int, target_id: int, user: str) -> str:
        if db.execute("SELECT 1 FROM person WHERE id = ?", (target_id,)).fetchone() is None:
            raise KeyError(f"no person {target_id}")
        target_id = self._survivor(db, target_id)  # a merged-away target means its survivor
        if self._survivor(db, source_id) == target_id:
            raise ValueError("cannot merge a person into themselves")
        rows = db.execute("SELECT * FROM face WHERE person_id = ? AND deleted_at IS NULL",
                          (source_id,)).fetchall()
        for row in rows:
            # Two records of one person: a face a person named stays theirs (locked).
            # A machine's guess nobody checked stays a guess, so it still gets its "?"
            # and never counts as a confirmed face of the merged person.
            guess = not row["locked"] and row["source"] in GUESS_SOURCES
            self._record(db, batch, row, target_id, row["source"] if guess else "human",
                         0 if guess else 1, user, "merge")
        src = db.execute("SELECT * FROM person WHERE id = ?", (source_id,)).fetchone()
        if src is not None:
            db.execute("""INSERT INTO person_history (batch, person_id, old_name, new_name,
                          old_plain, new_plain, old_hidden, new_hidden, old_merged_into,
                          new_merged_into, username, created_at)
                          VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)""",
                       (batch, source_id, src["name"], src["name"], src["plain_name"] or None,
                        src["plain_name"] or None, src["hidden"],
                        src["merged_into"], target_id, user, time.time()))
            db.execute("UPDATE person SET hidden = 1, merged_into = ? WHERE id = ?",
                       (target_id, source_id))
            self._relabel(db)  # one fewer of that name, perhaps
        try:  # one person now: they can't become their own parent or grandparent
            self._check_tree(db)
        except RuntimeError:
            raise ValueError("they are each other's relatives in the family tree; "
                             "merging would make someone their own ancestor") from None
        return batch

    def undo(self, batch: str, user: str) -> int:
        """Put back what one batch changed, if nothing changed those faces since."""
        undone = 0
        with self.connect(write=True) as db:
            rows = db.execute("""SELECT * FROM face_history WHERE batch = ? AND undone_at IS NULL
                                 ORDER BY id DESC""", (batch,)).fetchall()
            for row in rows:
                later = db.execute("""SELECT 1 FROM face_history WHERE face_id = ? AND id > ?
                                      AND undone_at IS NULL AND batch <> ?""",
                                   (row["face_id"], row["id"], batch)).fetchone()
                if later:
                    raise RuntimeError(f"face {row['face_id']} was changed again after this; "
                                       "undo that first")
            people_rows = db.execute("""SELECT * FROM person_history WHERE batch = ?
                                        AND undone_at IS NULL ORDER BY id DESC""",
                                     (batch,)).fetchall()
            for row in people_rows:
                later = db.execute("""SELECT 1 FROM person_history WHERE person_id = ? AND id > ?
                                      AND undone_at IS NULL AND batch <> ?""",
                                   (row["person_id"], row["id"], batch)).fetchone()
                if later:
                    raise RuntimeError(f"person {row['person_id']} was changed again after this; "
                                       "undo that first")
                # (A name they shared with someone then is shared again; a name that
                # was theirs alone has to be free.)
                # (Free: nobody else's label, and not what several others share.)
                key = "" if row["old_plain"] else name_key(row["old_name"])
                if key and (db.execute("SELECT 1 FROM person WHERE name_key = ? AND id <> ?",
                                       (key, row["person_id"])).fetchone()
                            or any(h["id"] != row["person_id"]
                                   for h in self._holders(db, row["old_name"]))):
                    raise RuntimeError(f"someone else is called {row['old_name']} now; "
                                       "rename or merge them first")
            edits = self._check_edits(db, batch)
            undone += self._undo_edits(db, edits)
            # People first, so a face restored to a person un-merged here keeps them.
            for row in people_rows:
                db.execute("UPDATE person SET hidden = ?, merged_into = ? WHERE id = ?",
                           (row["old_hidden"], row["old_merged_into"], row["person_id"]))
                if row["old_name"] != row["new_name"] or row["old_plain"] != row["new_plain"]:
                    self._call(db, row["person_id"], row["old_plain"] or row["old_name"] or "")
                db.execute("UPDATE person_history SET undone_at = ? WHERE id = ?",
                           (time.time(), row["id"]))
                undone += 1
            for row in rows:
                if row["old_source"] is None:  # the face was added in this batch
                    db.execute("UPDATE face SET deleted_at = ? WHERE id = ?",
                               (time.time(), row["face_id"]))
                elif row["new_source"] == "removed":  # a wrong box taken away: put it back
                    # on whoever its person is now (merges skip removed faces).
                    face = db.execute("SELECT person_id FROM face WHERE id = ?",
                                      (row["face_id"],)).fetchone()
                    person = (self._survivor(db, face["person_id"])
                              if face["person_id"] is not None else None)
                    db.execute("UPDATE face SET deleted_at = NULL, person_id = ? WHERE id = ?",
                               (person, row["face_id"]))
                else:
                    db.execute("""UPDATE face SET person_id = ?, source = ?, locked = ?,
                                  assigned_by = ?, assigned_at = ? WHERE id = ?""",
                               (self._survivor(db, row["old_person_id"])  # merged since?
                                if row["old_person_id"] is not None else None,
                                row["old_source"], row["old_locked"],
                                f"undo by {user}", time.time(), row["face_id"]))
                db.execute("UPDATE face_history SET undone_at = ? WHERE id = ?",
                           (time.time(), row["id"]))
                undone += 1
            for row in db.execute("""SELECT * FROM rejection_history WHERE batch = ?
                                     AND undone_at IS NULL ORDER BY id DESC""",
                                  (batch,)).fetchall():
                key = (row["face_id"], row["person_id"])
                db.execute("DELETE FROM rejection WHERE face_id = ? AND person_id = ?", key)
                if row["old_username"] is not None:  # put back what was there before
                    db.execute("INSERT INTO rejection VALUES (?, ?, ?, ?)",
                               (*key, row["old_username"], row["old_created_at"]))
                db.execute("UPDATE rejection_history SET undone_at = ? WHERE id = ?",
                           (time.time(), row["id"]))
                undone += 1
            try:  # who shares a name, and what tells them apart, as it is now
                self._relabel(db)
            except ValueError as exc:
                raise RuntimeError(str(exc)) from None
            if people_rows:
                # Un-merging splits one person back into two, which can give a family
                # a third parent (or worse) if links were added since: refuse that.
                self._check_tree(db)  # raising rolls the whole undo back
        return undone

    # ------------------------------------------------------------ look-alikes

    def last_assignments(self, face_ids) -> dict[int, dict]:
        """Per face, the latest change on the site that still stands (not undone):
        {"username", "created_at", "new_person_id"}. Faces never changed are left out."""
        ids = [int(i) for i in face_ids]
        out: dict[int, dict] = {}
        with self.connect() as db:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in db.execute(
                        f"""SELECT face_id, username, created_at, new_person_id FROM face_history
                            WHERE face_id IN ({marks}) AND undone_at IS NULL
                            AND NOT (reason = 'merge' AND new_locked = 0)
                            ORDER BY id""", chunk):
                    out[row["face_id"]] = {"username": row["username"],
                                           "created_at": row["created_at"],
                                           "new_person_id": row["new_person_id"]}
        return out

    def embeddings(self, face_ids) -> dict[int, list[float]]:
        """Face fingerprints (512 floats) by face id; faces without one are left out."""
        ids = [int(i) for i in face_ids]
        out: dict[int, list[float]] = {}
        with self.connect() as db:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in db.execute(f"SELECT id, embedding FROM face WHERE id IN ({marks}) "
                                      "AND embedding IS NOT NULL", chunk):
                    out[row["id"]] = unpack(row["embedding"])
        return out

    def rejections(self, face_ids) -> dict[int, set[str]]:
        """For each face, the name keys of the people someone said it is not."""
        ids = [int(i) for i in face_ids]
        out: dict[int, set[str]] = {}
        with self.connect() as db:
            for start in range(0, len(ids), 500):
                chunk = ids[start:start + 500]
                marks = ", ".join("?" for _ in chunk)
                for row in db.execute(f"""SELECT r.face_id, p.name_key FROM rejection r
                                          JOIN person p ON p.id = r.person_id
                                          WHERE r.face_id IN ({marks})""", chunk):
                    out.setdefault(row["face_id"], set()).add(row["name_key"])
        return out

    def unnamed_group(self, person_id: int) -> list[dict]:
        """Faces still on an unnamed person (a group of look-alike faces nobody has
        named), not locked: [{"id", "path", "frame_ms"}]. Empty for a named person."""
        with self.connect() as db:
            person = db.execute("SELECT name, merged_into FROM person WHERE id = ?",
                                (person_id,)).fetchone()
            if person is None or person["name"] or person["merged_into"] is not None:
                return []
            return [dict(r) for r in db.execute("""
                SELECT f.id, m.path, f.frame_ms FROM face f JOIN media m ON m.id = f.media_id
                WHERE f.person_id = ? AND f.locked = 0 AND f.deleted_at IS NULL
                ORDER BY m.path, f.frame_ms""", (person_id,))]

    # ------------------------------------------------------------ reads for the pipeline

    def people_on_media(self, path_like: str = "%") -> dict[str, list[dict]]:
        """Per media file (``immich_path`` if known, else ``path``): the people on it.

        Each entry is {"id", "name"}, one per person, like Immich's asset
        ``people`` list, so ``homevideo people`` can read either source.
        """
        out: dict[str, list[dict]] = {}
        with self.connect() as db:
            rows = db.execute("""
                SELECT COALESCE(m.immich_path, m.path) AS key, p.id AS pid, p.name, p.hidden
                FROM media m
                LEFT JOIN face f ON f.media_id = m.id AND f.deleted_at IS NULL
                LEFT JOIN person p ON p.id = f.person_id
                WHERE COALESCE(m.immich_path, m.path) LIKE ?
                ORDER BY key""", (path_like,)).fetchall()
        for row in rows:
            people = out.setdefault(row["key"], [])
            if row["pid"] is None or row["hidden"]:
                continue
            if all(p["id"] != f"p{row['pid']}" for p in people):
                people.append({"id": f"p{row['pid']}", "name": row["name"] or ""})
        return out

    def stats(self) -> dict:
        with self.connect() as db:
            one = lambda sql: db.execute(sql).fetchone()[0]  # noqa: E731
            sources = {r[0]: r[1] for r in db.execute(
                "SELECT source, COUNT(*) FROM face WHERE deleted_at IS NULL GROUP BY source")}
            meta = {r[0]: r[1] for r in db.execute("SELECT key, value FROM meta")}
            return {
                "media": one("SELECT COUNT(*) FROM media"),
                "faces": one("SELECT COUNT(*) FROM face WHERE deleted_at IS NULL"),
                "faces_named": one("""SELECT COUNT(*) FROM face f JOIN person p
                                      ON p.id = f.person_id WHERE p.name <> ''
                                      AND f.deleted_at IS NULL"""),
                "faces_locked": one("SELECT COUNT(*) FROM face WHERE locked = 1 "
                                    "AND deleted_at IS NULL"),
                "faces_with_fingerprint": one("SELECT COUNT(*) FROM face WHERE embedding "
                                              "IS NOT NULL AND deleted_at IS NULL"),
                "people_named": one("SELECT COUNT(*) FROM person WHERE name <> ''"),
                "people_unnamed": one("SELECT COUNT(*) FROM person WHERE name = ''"),
                "by_source": sources,
                "meta": meta,
            }

    def set_meta(self, **values) -> None:
        with self.connect() as db:
            for key, value in values.items():
                db.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                           (key, value if isinstance(value, str) else json.dumps(value)))
