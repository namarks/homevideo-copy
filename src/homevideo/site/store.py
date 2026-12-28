"""SQLite store for the site: logins, welcome links, sessions, edits and comments.

Edits are kept as a history: one row per change of one field of one scene,
with who made it and when. The current value of a field is its latest row; a
row whose value is null puts the field back to what the pipeline says.
"""

from __future__ import annotations

import contextlib
import hashlib
import hmac
import json
import re
import secrets
import sqlite3
import threading
import time
from pathlib import Path


def name_key(name: str) -> str:
    """How two spellings of a person's name are compared: case and spacing aside."""
    return " ".join(name.split()).casefold()


def aligned_ids(ids, count: int) -> list[int | None] | None:
    """``people_ids`` for a People list of ``count`` names: one entry per name
    (a person's id or None), from a list or a {place: id} mapping; None when no
    name has an id, so "says nothing" is spelled one way."""
    if isinstance(ids, dict):
        ids = [ids.get(i) for i in range(count)]
    out = [(i if isinstance(i, int) and not isinstance(i, bool) else None)
           for i in list(ids or [])[:count]]
    out += [None] * (count - len(out))
    return out if any(i is not None for i in out) else None


SESSION_DAYS = 90


def watched(position: float, duration: float) -> bool:
    """Finished, give or take the credits: within 15 s or 5% of the end
    (whichever is smaller, so a 20-second home video needs nearly all of
    it), or past 97% (end credits of a film)."""
    return duration > 0 and (duration - position <= min(15, duration * 0.05)
                             or position >= duration * 0.97)
PBKDF2_ROUNDS = 240_000

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    username TEXT PRIMARY KEY,
    display_name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    can_edit INTEGER NOT NULL DEFAULT 1,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS edits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scene_id TEXT NOT NULL,
    field TEXT NOT NULL,
    value TEXT,              -- JSON; null = back to the pipeline's value
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS edits_scene ON edits(scene_id, field, id);
CREATE INDEX IF NOT EXISTS edits_moment ON edits(username, created_at);
-- Which edit row took which one back ("Recent changes" > Undo): the undo is an
-- ordinary edit row holding the value from before, so history stays one list.
CREATE TABLE IF NOT EXISTS edit_undos (
    edit_id INTEGER PRIMARY KEY,
    undo_id INTEGER NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- A People edit the site wrote by itself to keep a video's People in step with
-- its faces, and the change to faces or people (faces.db batch) it followed.
-- "Recent changes" lists that change, with its Undo, and not this row.
CREATE TABLE IF NOT EXISTS edit_follows (
    edit_id INTEGER PRIMARY KEY,
    batch TEXT NOT NULL
);
-- The face-given marks (`face_names`) a People edit took away, because its writer
-- took those names off People by hand: an Undo of the edit gives them back.
CREATE TABLE IF NOT EXISTS edit_unmarked (
    edit_id INTEGER NOT NULL,
    name TEXT NOT NULL,                   -- as `face_names` keeps it
    PRIMARY KEY (edit_id, name)
);
-- Who each name of a People edit is: the person (faces.db id) behind the name at
-- that place (``pos``, from 0) of the list the edit row holds. The list keeps the
-- names as they were written, so it reads the same without the faces database;
-- with it, the person's name as it is now is what is shown (a rename changes no
-- list). A name with no row here is only typed text.
CREATE TABLE IF NOT EXISTS edit_people (
    edit_id INTEGER NOT NULL,
    pos INTEGER NOT NULL,
    person_id INTEGER NOT NULL,
    PRIMARY KEY (edit_id, pos)
);
-- "Report a problem": what a family member wrote, and where on the site they were.
CREATE TABLE IF NOT EXISTS reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL,
    text TEXT NOT NULL,
    address TEXT NOT NULL DEFAULT '',     -- the part of the page address after #
    agent TEXT NOT NULL DEFAULT '',       -- the browser, to tell a phone from a computer
    created_at REAL NOT NULL,
    done_at REAL,
    done_by TEXT
);
CREATE TABLE IF NOT EXISTS comments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    scene_id TEXT NOT NULL,
    username TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at REAL NOT NULL,
    deleted_at REAL
);
CREATE INDEX IF NOT EXISTS comments_scene ON comments(scene_id, id);
CREATE TABLE IF NOT EXISTS invites (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(username) ON DELETE CASCADE,
    created_by TEXT,
    created_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    used_at REAL
);
-- Answers to the family questions (serve --questions): every answer is kept,
-- the latest per question is the current one.
CREATE TABLE IF NOT EXISTS answers (
    id INTEGER PRIMARY KEY,
    question_id TEXT NOT NULL,
    answer TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',
    dont_know INTEGER NOT NULL DEFAULT 0,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS answers_question ON answers(question_id);
-- Where each login stopped watching something: a movie (m<id>), an episode
-- (e<id>) or a home video (scene:<id>). One row per login and item.
CREATE TABLE IF NOT EXISTS progress (
    username TEXT NOT NULL,
    item TEXT NOT NULL,
    position REAL NOT NULL,
    duration REAL NOT NULL,
    updated_at REAL NOT NULL,
    PRIMARY KEY (username, item)
);
-- A clip someone says belongs to the neighbouring video (event): the first clip
-- of a video to the one before, or its last clip to the one after. Waits here
-- until the daily job moves it (homevideo move-clips); Undo before then.
CREATE TABLE IF NOT EXISTS clip_moves (
    id INTEGER PRIMARY KEY,
    tape TEXT NOT NULL,
    clip INTEGER NOT NULL,
    from_scene INTEGER NOT NULL,
    to_scene INTEGER NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    undone_at REAL,
    applied_at REAL
);
-- A video cut otherwise from its tape: kind "edge" = it (``scene``) ends and the next one
-- (``other``) starts at ``at`` seconds on the tape; "split" = its part after ``at`` (side
-- "before": before it) becomes a video with the new number ``other`` (blank: left out of
-- every video). Waits here for the daily job like a clip move (homevideo.recut).
CREATE TABLE IF NOT EXISTS recuts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tape TEXT NOT NULL,
    kind TEXT NOT NULL,
    scene INTEGER NOT NULL,
    other INTEGER NOT NULL,
    at REAL NOT NULL,
    side TEXT,
    title TEXT,
    blank INTEGER NOT NULL DEFAULT 0,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    undone_at REAL,
    applied_at REAL
);
-- Where each video of such a tape was on it when last looked at, {scene: [[start, seconds],
-- ...]}: once that is otherwise (cut, or put back), what is kept by the second goes along.
-- ``lengths``: how long the files of those a change was about run, {scene: seconds}.
CREATE TABLE IF NOT EXISTS cut_tapes (
    tape TEXT PRIMARY KEY,
    layout TEXT NOT NULL,
    lengths TEXT NOT NULL
);
-- Help label answers that change no video. kind "nobody": there is nobody to name on
-- this video (shared: it leaves everyone's "Who's in it" list; username = who said so).
-- kind "skip": this login skipped it for now (theirs alone, on every device).
CREATE TABLE IF NOT EXISTS label_marks (
    scene_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (scene_id, kind, username)
);
-- Names a face put on a video's People (so correcting or undoing that face can
-- take them off again, without touching names people typed themselves).
CREATE TABLE IF NOT EXISTS face_names (
    scene_id TEXT NOT NULL,
    name TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (scene_id, name)
);
-- Who may see an item, when an admin chose it. item = "scene:<scene id>" or
-- "photo:<faces.db media id>". level: private (only ``logins``, i.e. the admin
-- who set it), logins (the chosen logins and the admin who set it) or family
-- (every login). No row = the default: family for tape videos; for photos the
-- family-tree rule (homevideo.site.photos), else admins only.
CREATE TABLE IF NOT EXISTS visibility (
    item TEXT PRIMARY KEY,
    level TEXT NOT NULL,
    logins TEXT NOT NULL DEFAULT '[]',
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS visibility_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item TEXT NOT NULL,
    level TEXT,                 -- NULL = back to the default
    logins TEXT,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- Whose an item is: the login that added it ("photo:<id>", "doc:<id>" or
-- "recipe:<name>"). They alone choose who else sees it (homevideo.site.access).
-- No row = nobody's: the admins look after it.
CREATE TABLE IF NOT EXISTS owners (
    item TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- What logins added from the website (homevideo.site.added): which item a sent file
-- became, and what it was, so the same person adding it again gets the one there is.
CREATE TABLE IF NOT EXISTS added (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    item TEXT NOT NULL,
    name TEXT NOT NULL,
    size INTEGER NOT NULL,
    head TEXT,                               -- SHA-256 of its first MB, as the sender saw it
    sha256 TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS added_known ON added(username, size);
-- What its owner deleted: nobody sees it from then on (homevideo.site.access). Until
-- ``gone_at`` it can be put back; from then its file is gone too, and the row stays, so
-- that nothing else ever takes its place.
CREATE TABLE IF NOT EXISTS deleted (
    item TEXT PRIMARY KEY,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    gone_at REAL
);
-- The places of files that went for good (only a hash: their names are nobody's business
-- any more). None is used again: what is kept about a file is often found by its path.
CREATE TABLE IF NOT EXISTS deleted_place (place TEXT PRIMARY KEY);
-- People whose confirmed photos family logins may see (admins choose).
CREATE TABLE IF NOT EXISTS photo_people (
    name_key TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- The same list for the people the faces database knows: by who they are, so a
-- rename, a merge (and its undo) or another label never moves anyone on or off
-- it. ``photo_people`` keeps the names that are nobody's there.
CREATE TABLE IF NOT EXISTS photo_people_ids (
    person_id INTEGER PRIMARY KEY,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- Logins the photos of one person are shared with by themselves (a login: who they are
-- in the faces database), as the admin ``set_by`` asked. (homevideo.site.app.photos)
CREATE TABLE IF NOT EXISTS photo_follow (
    username TEXT PRIMARY KEY,
    person_id INTEGER NOT NULL,
    set_by TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- What came of that: the photos whose rule the site wrote itself, for which logins ('[]':
-- it took its rule back) and when. While that is the last word on a photo
-- (visibility_history) the site may change it; once a person has said something else,
-- it is theirs to say.
CREATE TABLE IF NOT EXISTS photo_followed (
    item TEXT PRIMARY KEY,
    logins TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
-- A rename on the People page of a name that was only typed into People lists (no
-- person in the faces database, so no history of the rename there). The two names
-- are one person's from then on: hiding a person hides both (FaceStore.names_of).
CREATE TABLE IF NOT EXISTS name_changes (
    id INTEGER PRIMARY KEY,
    old_name TEXT NOT NULL,
    new_name TEXT NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- An admin's choice to show a photo in Highlights (1) or keep it out (0), over
-- what the classifier said (serve --photo-classes). No row = the classifier's.
CREATE TABLE IF NOT EXISTS photo_highlight (
    media_id INTEGER PRIMARY KEY,
    highlight INTEGER NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS photo_highlight_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    media_id INTEGER NOT NULL,
    highlight INTEGER,          -- NULL = back to the classifier's
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- What a login marked as a favourite: theirs alone. ``item`` is the item's key
-- ("scene:<id>", "photo:<id>", "doc:<id>", "recipe:<name>").
CREATE TABLE IF NOT EXISTS favorites (
    username TEXT NOT NULL,
    item TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (username, item)
);
-- Albums: a named set of items of any kind, made and filled by editors, shown to
-- every login (each sees the items it may see). Deleting only marks it.
CREATE TABLE IF NOT EXISTS albums (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    created_by TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    deleted_at REAL,
    deleted_by TEXT
);
CREATE TABLE IF NOT EXISTS album_items (
    album_id INTEGER NOT NULL,
    item TEXT NOT NULL,
    added_by TEXT NOT NULL,
    added_at REAL NOT NULL,
    PRIMARY KEY (album_id, item)
);
-- Where a photo was taken, read once from its file by `photo-places`: the GPS
-- point (NULL: the file was read and holds none) and the nearest listed town.
CREATE TABLE IF NOT EXISTS photo_places (
    photo_id INTEGER PRIMARY KEY,       -- faces.db media id
    lat REAL, lon REAL,
    town TEXT,
    read_at REAL NOT NULL
);
-- What was said in a video ("said", with the second it was said at) and what a
-- photo shows ("seen"), from tools that listen and look (homevideo.site.words).
-- (AUTOINCREMENT: an id is never used twice, so the newest id tells a reader
-- that words were kept again.)
CREATE TABLE IF NOT EXISTS item_words (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item TEXT NOT NULL,                 -- scene:<scene id> | photo:<faces.db media id>
    kind TEXT NOT NULL,                 -- said | seen
    at REAL,
    text TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS item_words_item ON item_words (item, kind);
-- What the family wrote under a photo. A row per change; the newest row of a
-- photo is its caption ('' = none any more).
CREATE TABLE IF NOT EXISTS photo_captions (
    id INTEGER PRIMARY KEY,
    photo_id INTEGER NOT NULL,          -- faces.db media id
    caption TEXT NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS photo_captions_photo ON photo_captions (photo_id, id);
-- When the family says a photo is from (a scan of an old print carries no date, or the
-- day it was scanned). A row per change; the newest row of a photo counts ('' = what
-- the photo itself says).
CREATE TABLE IF NOT EXISTS photo_dates (
    id INTEGER PRIMARY KEY,
    photo_id INTEGER NOT NULL,          -- faces.db media id
    date TEXT NOT NULL,                 -- YYYY, YYYY-MM or YYYY-MM-DD
    approximate INTEGER NOT NULL DEFAULT 0,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS photo_dates_photo ON photo_dates (photo_id, id);
-- Names an admin gave a movie's disc extras, and the row each is shown in. The
-- latest row wins; an empty title or row leaves what the disc's listing says.
CREATE TABLE IF NOT EXISTS extra_names (
    id INTEGER PRIMARY KEY,
    item TEXT NOT NULL,                 -- x<movie's number>-<...> (homevideo.site.extras)
    title TEXT NOT NULL,
    shelf TEXT NOT NULL,
    username TEXT NOT NULL,
    created_at REAL NOT NULL
);
-- The discs on a shelf, or in a wallet, that go into the library one by one
-- (homevideo.site.discs). What the library can't say of a disc is in ``state``.
CREATE TABLE IF NOT EXISTS discs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pos INTEGER NOT NULL,               -- their order
    kind TEXT NOT NULL,                 -- movie | tv
    what TEXT NOT NULL,                 -- main (the movie, episodes) | extras
    title TEXT NOT NULL,
    year INTEGER,
    number INTEGER,                     -- TMDb's for a movie, TVDB's for a show, when known
    season INTEGER,
    disc TEXT NOT NULL DEFAULT '',      -- "Disc 2"
    format TEXT NOT NULL DEFAULT '',    -- "DVD"
    place TEXT NOT NULL DEFAULT '',     -- where it is kept
    about TEXT NOT NULL DEFAULT '',
    note TEXT NOT NULL DEFAULT '',      -- for the admins
    state TEXT,                         -- copied | library | copy; NULL: worked out
    picture BLOB,                       -- a JPEG of it
    username TEXT NOT NULL,
    updated_at REAL NOT NULL,
    deleted_at REAL
);
-- Titles somebody would like to have in the library, and everyone who asked.
CREATE TABLE IF NOT EXISTS title_requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,                 -- movie | tv
    title TEXT NOT NULL,
    year INTEGER,
    number INTEGER,                     -- as in ``discs``
    note TEXT NOT NULL DEFAULT '',      -- "season 3"
    poster BLOB,
    outcome TEXT,                       -- an admin's word: added | no; NULL: worked out
    answer TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    closed_by TEXT,
    closed_at REAL,
    deleted_at REAL
);
CREATE TABLE IF NOT EXISTS title_request_people (
    request_id INTEGER NOT NULL REFERENCES title_requests(id),
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (request_id, username)
);
-- Things the family keeps that no other source holds: documents now (scans,
-- records, letters), later audio and more (``kind``). One item can have several
-- files (pages, a scan and its transcript); originals stay on the NAS where an
-- importer put them, arranged by source. Visibility keys on "doc:<id>" for
-- documents ("item:<id>" for other kinds); no rule = admins only.
CREATE TABLE IF NOT EXISTS item (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,                 -- document | ...
    title TEXT NOT NULL,
    date TEXT,                          -- YYYY, YYYY-MM or YYYY-MM-DD
    approximate INTEGER NOT NULL DEFAULT 0,
    place TEXT,
    source TEXT,                        -- where it came from (folder, archive, who)
    notes TEXT,
    username TEXT NOT NULL,
    created_at REAL NOT NULL,
    updated_at REAL
);
CREATE TABLE IF NOT EXISTS item_file (
    id INTEGER PRIMARY KEY,
    item_id INTEGER NOT NULL REFERENCES item(id),
    n INTEGER NOT NULL,                 -- order within the item, from 0
    path TEXT NOT NULL,
    mime TEXT NOT NULL,
    bytes INTEGER,
    sha256 TEXT,
    UNIQUE (item_id, n)
);
CREATE INDEX IF NOT EXISTS item_file_sha ON item_file(sha256);
-- An item's People: the name as it was written and, where it is a known person's
-- (the ``person_id`` column, added in `Store.__init__`), who: that person's id in
-- the faces database. The site then reads the name the person goes by today.
CREATE TABLE IF NOT EXISTS item_person (
    item_id INTEGER NOT NULL REFERENCES item(id),
    name TEXT NOT NULL,
    name_key TEXT NOT NULL,
    PRIMARY KEY (item_id, name_key)
);
-- A document that is a newspaper or magazine article: what `articles.checked` lets
-- through, as JSON (its paper, page, writers as printed, subject, series). Its words are
-- a text file of the item; page scans can stand beside them as more files.
CREATE TABLE IF NOT EXISTS article (
    item_id INTEGER PRIMARY KEY REFERENCES item(id),
    data TEXT NOT NULL
);
-- A document that is another scan of the same paper: of which one (`Store.update_item`).
CREATE TABLE IF NOT EXISTS second_scan (
    item_id INTEGER PRIMARY KEY REFERENCES item(id),
    of_id INTEGER NOT NULL REFERENCES item(id)
);
"""

ITEM_KINDS = ("document",)
ITEM_FIELDS = ("title", "date", "approximate", "place", "source", "notes")


def item_key(kind: str, item_id: int) -> str:
    """The visibility key of a native item."""
    return f"doc:{item_id}" if kind == "document" else f"item:{item_id}"


def check_item_date(value) -> str | None:
    """YYYY, YYYY-MM or YYYY-MM-DD (or empty), else ValueError."""
    if value in (None, ""):
        return None
    value = str(value).strip()
    if not re.fullmatch(r"(1[5-9]|20)\d\d(-(0[1-9]|1[0-2])(-(0[1-9]|[12]\d|3[01]))?)?", value):
        raise ValueError("date must be YYYY, YYYY-MM or YYYY-MM-DD")
    return value

VISIBILITY_LEVELS = ("private", "logins", "family")
OWNED_KINDS = ("photo", "doc", "recipe")  # what can be somebody's own

# Columns added after the first release; added to an existing database on open.
USER_COLUMNS = {
    "is_admin": "INTEGER NOT NULL DEFAULT 0",
    "disabled": "INTEGER NOT NULL DEFAULT 0",
    "last_login": "REAL",
    # Movies and TV shows, in the apps and on the website; NULL until an admin says
    # (then serve --media-logins decides: Items.can_watch_media).
    "can_watch": "INTEGER",
    # Movies and TV shows, and nothing else that is here (homevideo.site.access).
    "movies_only": "INTEGER NOT NULL DEFAULT 0",
    # Who this login is on the family tree (faces.db person id), as they said it
    # themselves; 0: asked, and passed over; NULL: never asked.
    "person_id": "INTEGER",
}
INVITE_DAYS = 14
MOVIES_ONLY_ADMIN = "someone who manages the site can't be kept to movies and TV shows"


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2_sha256${PBKDF2_ROUNDS}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, rounds, salt, digest = stored.split("$")
    except ValueError:
        return False
    if scheme != "pbkdf2_sha256":
        return False
    check = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
    return hmac.compare_digest(check.hex(), digest)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self._local = threading.local()
        self._visibility_lock = threading.Lock()  # cache publish vs. invalidate
        self._visibility_gen = self._visibility_writing = 0
        with self._db() as db:
            db.executescript(SCHEMA)
            have = {r["name"] for r in db.execute("PRAGMA table_info(users)")}
            for name, decl in USER_COLUMNS.items():
                if name not in have:
                    db.execute(f"ALTER TABLE users ADD COLUMN {name} {decl}")
            # Whose name a face-given mark is (faces.db person id), where known:
            # the mark then follows the person through a rename.
            # ...and whose name an entry of a document's People is.
            for table in ("face_names", "edit_unmarked", "item_person"):
                if "person_id" not in {r["name"] for r in db.execute(f"PRAGMA table_info({table})")}:
                    db.execute(f"ALTER TABLE {table} ADD COLUMN person_id INTEGER")
            # Edits from before `edit_follows` existed do not say which of them
            # followed a face change: `follows_from` is the last of those.
            db.execute("INSERT OR IGNORE INTO settings (key, value) VALUES"
                       " ('edit_follows_from', (SELECT COALESCE(MAX(id), 0) FROM edits))")

    def _db(self) -> sqlite3.Connection:
        db = getattr(self._local, "db", None)
        if db is None:
            db = sqlite3.connect(self.path, timeout=10)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("PRAGMA journal_mode = WAL")
            self._local.db = db
        return db

    def release(self) -> None:
        """Close this thread's connection. The server starts a thread per
        connection, so without this each one leaves a database handle (and its
        WAL handle) open until garbage collection, and a page of thumbnails
        runs the process out of file descriptors."""
        db = getattr(self._local, "db", None)
        if db is not None:
            self._local.db = None
            db.close()

    # ---- users and sessions --------------------------------------------------

    def set_user(self, username: str, display_name: str, password: str,
                 can_edit: bool = True) -> None:
        username = username.strip().lower()
        if not username or not password:
            raise ValueError("username and password are required")
        with self._db() as db:
            db.execute(
                "INSERT INTO users (username, display_name, password_hash, can_edit, created_at)"
                " VALUES (?, ?, ?, ?, ?) ON CONFLICT(username) DO UPDATE SET"
                " display_name = excluded.display_name, password_hash = excluded.password_hash,"
                " can_edit = excluded.can_edit",
                (username, display_name, hash_password(password), int(can_edit), time.time()))
            # A new password signs the user out everywhere and cancels open links.
            db.execute("DELETE FROM sessions WHERE username = ?", (username,))
            db.execute("DELETE FROM invites WHERE username = ? AND used_at IS NULL", (username,))

    def add_user(self, username: str, display_name: str, can_edit: bool = True,
                 is_admin: bool = False, movies_only: bool = False) -> str:
        """A login with no password yet: its owner sets one from a welcome link."""
        username = username.strip().lower()
        display_name = display_name.strip()
        if not username or not display_name:
            raise ValueError("a name and a sign-in name are required")
        if not all(c.isalnum() or c in "._-" for c in username) or len(username) > 40:
            raise ValueError("the sign-in name may use letters, digits, '.', '_' and '-'")
        if movies_only and is_admin:
            raise ValueError(MOVIES_ONLY_ADMIN)
        with self._db() as db:
            if db.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
                raise ValueError(f"{username} already exists")
            db.execute("INSERT INTO users (username, display_name, password_hash, can_edit,"
                       " is_admin, movies_only, can_watch, created_at) VALUES (?, ?, '', ?, ?, ?, ?, ?)",
                       (username, display_name, int(can_edit), int(is_admin), int(movies_only),
                        1 if movies_only else None, time.time()))
        return username

    def say_person(self, username: str, person_id: int | None) -> None:
        """Who a login is on the family tree (None: they would rather not say)."""
        with self._db() as db:
            db.execute("UPDATE users SET person_id = ? WHERE username = ?",
                       (person_id or 0, username))

    def update_user(self, username: str, **fields) -> None:
        """Change display_name, can_edit, is_admin, can_watch, movies_only or disabled.
        Disabling signs out. Keeping someone to movies and TV shows lets them watch those."""
        allowed = {"display_name": str, "can_edit": bool, "is_admin": bool, "can_watch": bool,
                   "movies_only": bool, "disabled": bool}
        if fields.get("movies_only"):
            fields["can_watch"] = True
        sets, values = [], []
        for name, value in fields.items():
            if name not in allowed or value is None:
                continue
            if allowed[name] is str:
                value = str(value).strip()
                if not value:
                    raise ValueError("the name can't be empty")
            else:
                value = int(bool(value))
            sets.append(f"{name} = ?")
            values.append(value)
        if not sets:
            return
        with self._db() as db:
            cur = db.execute(f"UPDATE users SET {', '.join(sets)} WHERE username = ?",
                             (*values, username))
            if cur.rowcount != 1:
                raise KeyError(username)
            # (Said of the login as it now is, whichever of the two changed: raising takes it back.)
            now = db.execute("SELECT is_admin, can_watch, movies_only FROM users WHERE username = ?",
                             (username,)).fetchone()
            if now["movies_only"] and now["is_admin"]:
                raise ValueError(MOVIES_ONLY_ADMIN)
            if now["movies_only"] and not now["can_watch"]:
                raise ValueError("this login has movies and TV shows only: turn the login off instead")
            if fields.get("disabled"):
                db.execute("DELETE FROM sessions WHERE username = ?", (username,))
                db.execute("DELETE FROM invites WHERE username = ? AND used_at IS NULL",
                           (username,))

    def set_password(self, username: str, password: str) -> None:
        """Change a password, sign that login out everywhere and cancel its open links."""
        if len(password) < 8:
            raise ValueError("a password needs at least 8 characters")
        with self._db() as db:
            cur = db.execute("UPDATE users SET password_hash = ? WHERE username = ?",
                             (hash_password(password), username))
            if cur.rowcount != 1:
                raise KeyError(username)
            db.execute("DELETE FROM sessions WHERE username = ?", (username,))
            db.execute("DELETE FROM invites WHERE username = ? AND used_at IS NULL", (username,))

    def users(self) -> list[dict]:
        now = time.time()
        rows = self._db().execute(
            "SELECT u.username, u.display_name, u.can_edit, u.is_admin, u.disabled,"
            " u.can_watch, u.movies_only, u.last_login, u.created_at, u.password_hash != '' AS has_password,"
            " (SELECT MAX(i.expires_at) FROM invites i WHERE i.username = u.username"
            "  AND i.used_at IS NULL AND i.expires_at > ?) AS invite_expires"
            " FROM users u ORDER BY u.display_name", (now,))
        return [dict(r) for r in rows]

    def get_user(self, username: str) -> dict | None:
        return next((u for u in self.users() if u["username"] == username), None)

    def check_login(self, username: str, password: str) -> dict | None:
        row = self._db().execute("SELECT * FROM users WHERE username = ?",
                                 (username.strip().lower(),)).fetchone()
        if row is None or row["disabled"] or not row["password_hash"]:
            verify_password(password, hash_password("x"))  # same time either way
            return None
        if not verify_password(password, row["password_hash"]):
            return None
        with self._db() as db:
            db.execute("UPDATE users SET last_login = ? WHERE username = ?",
                       (time.time(), row["username"]))
        return dict(row)

    # ---- welcome links -------------------------------------------------------

    def new_invite(self, username: str, created_by: str | None = None,
                   days: float = INVITE_DAYS) -> str:
        """A one-time link token that lets ``username`` choose a password.
        Any earlier unused link for that login stops working."""
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._db() as db:
            row = db.execute("SELECT disabled FROM users WHERE username = ?",
                             (username,)).fetchone()
            if row is None:
                raise KeyError(username)
            if row["disabled"]:
                raise ValueError(f"{username} is turned off; turn it on first")
            db.execute("DELETE FROM invites WHERE username = ? AND used_at IS NULL", (username,))
            db.execute("INSERT INTO invites VALUES (?, ?, ?, ?, ?, NULL)",
                       (_token_hash(token), username, created_by, now, now + days * 86400))
        return token

    def invite_user(self, token: str | None) -> dict | None:
        """The login a still-valid welcome link belongs to, else None."""
        if not token:
            return None
        row = self._db().execute(
            "SELECT u.username, u.display_name, u.movies_only, u.password_hash != '' AS has_password"
            " FROM invites i JOIN users u ON u.username = i.username"
            " WHERE i.token_hash = ? AND i.used_at IS NULL AND i.expires_at > ?"
            " AND u.disabled = 0", (_token_hash(token), time.time())).fetchone()
        return dict(row) if row else None

    def redeem_invite(self, token: str, password: str) -> str | None:
        """Set the password from a welcome link and use the link up.
        Returns the username, or None when the link is not valid."""
        if len(password) < 8:
            raise ValueError("a password needs at least 8 characters")
        user = self.invite_user(token)
        if user is None:
            return None
        now = time.time()
        with self._db() as db:
            cur = db.execute("UPDATE invites SET used_at = ? WHERE token_hash = ?"
                             " AND used_at IS NULL", (now, _token_hash(token)))
            if cur.rowcount != 1:
                return None
            db.execute("UPDATE users SET password_hash = ?, last_login = ? WHERE username = ?",
                       (hash_password(password), now, user["username"]))
            db.execute("DELETE FROM sessions WHERE username = ?", (user["username"],))
        return user["username"]

    def new_session(self, username: str) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self._db() as db:
            db.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
            db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?)",
                       (_token_hash(token), username, now, now + SESSION_DAYS * 86400))
        return token

    def session_user(self, token: str | None) -> dict | None:
        if not token:
            return None
        now = time.time()
        row = self._db().execute(
            "SELECT u.username, u.display_name, u.can_edit, u.is_admin, u.can_watch, u.movies_only,"
            " u.person_id, s.expires_at"
            " FROM sessions s"
            " JOIN users u ON u.username = s.username"
            " WHERE s.token_hash = ? AND s.expires_at > ? AND u.disabled = 0",
            (_token_hash(token), now)).fetchone()
        if not row:
            return None
        # A session in use keeps going: each day it is used, its 90 days start
        # again. A TV in another room then never asks for a password
        # it can't easily type, yet a lost or unused device still expires.
        if row["expires_at"] < now + (SESSION_DAYS - 1) * 86400:
            with self._db() as db:
                db.execute("UPDATE sessions SET expires_at = ? WHERE token_hash = ?",
                           (now + SESSION_DAYS * 86400, _token_hash(token)))
        user = dict(row)
        del user["expires_at"]
        if user["movies_only"]:  # (nothing here is theirs to change or to manage)
            user["can_edit"] = user["is_admin"] = 0
        return user

    def end_session(self, token: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM sessions WHERE token_hash = ?", (_token_hash(token),))

    # ---- clip moves ------------------------------------------------------------

    def add_clip_move(self, tape: str, clip: int, from_scene: int, to_scene: int,
                      username: str) -> dict:
        with self._db() as db:
            if db.execute("SELECT 1 FROM clip_moves WHERE tape = ? AND clip = ? AND"
                          " undone_at IS NULL AND applied_at IS NULL",
                          (tape, clip)).fetchone():
                raise ValueError("that clip is already waiting to move")
            cur = db.execute("INSERT INTO clip_moves (tape, clip, from_scene, to_scene, username,"
                             " created_at) VALUES (?, ?, ?, ?, ?, ?)",
                             (tape, clip, from_scene, to_scene, username, time.time()))
            row = db.execute("SELECT * FROM clip_moves WHERE id = ?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def clip_moves(self, pending: bool = True) -> list[dict]:
        """Moves waiting for the daily job (or, pending=False, every move)."""
        sql = "SELECT * FROM clip_moves"
        if pending:
            sql += " WHERE undone_at IS NULL AND applied_at IS NULL"
        return [dict(r) for r in self._db().execute(sql + " ORDER BY id")]

    def undo_clip_move(self, move_id: int, username: str, is_admin: bool = False) -> dict:
        with self._db() as db:
            row = db.execute("SELECT * FROM clip_moves WHERE id = ?", (move_id,)).fetchone()
            if row is None or row["undone_at"] is not None:
                raise KeyError("no such move")
            if row["applied_at"] is not None:
                raise ValueError("that clip has already been moved")
            if row["username"] != username and not is_admin:
                raise PermissionError("only whoever asked for it (or an admin) can undo it")
            db.execute("UPDATE clip_moves SET undone_at = ? WHERE id = ?", (time.time(), move_id))
        return dict(row)

    def mark_clip_moves_applied(self, ids: list[int]) -> None:
        if not ids:
            return
        with self._db() as db:
            db.executemany("UPDATE clip_moves SET applied_at = ? WHERE id = ? AND applied_at IS NULL",
                           [(time.time(), i) for i in ids])

    # ---- videos cut otherwise --------------------------------------------------

    @staticmethod
    def _recut(row) -> dict:
        return {**dict(row), "blank": bool(row["blank"])}

    def add_recuts(self, tape: str, items: list[dict], layout: dict[int, list],
                   lengths: dict[int, float], username: str) -> list[int]:
        """Keep these changes to a tape for the daily job, all of them or none."""
        with self._visibility_changes(), self._db() as db:
            db.execute("INSERT OR REPLACE INTO cut_tapes (tape, layout, lengths) VALUES (?, ?, ?)",
                       (tape, json.dumps(layout), json.dumps(lengths)))
            return [db.execute(
                "INSERT INTO recuts (tape, kind, scene, other, at, side, title, blank, username,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (tape, i["kind"], i["scene"], i["other"], i["at"], i.get("side"), i.get("title"),
                 bool(i.get("blank")), username, time.time())).lastrowid
                    for i in items]

    def recuts(self, pending: bool = True) -> list[dict]:
        """Changes waiting for the daily job (or, pending=False, every one)."""
        sql = "SELECT * FROM recuts"
        if pending:
            sql += " WHERE undone_at IS NULL AND applied_at IS NULL"
        return [self._recut(r) for r in self._db().execute(sql + " ORDER BY id")]

    def undone_splits(self) -> list[dict]:
        """New videos that were taken back: the daily job may have been making one just then."""
        return [self._recut(r) for r in self._db().execute(
            "SELECT * FROM recuts WHERE kind = 'split' AND undone_at IS NOT NULL AND"
            " applied_at IS NULL ORDER BY id")]

    def undo_recut(self, recut_id: int, username: str, is_admin: bool = False) -> None:
        with self._visibility_changes(), self._db() as db:
            row = db.execute("SELECT * FROM recuts WHERE id = ?", (recut_id,)).fetchone()
            if row is None or row["undone_at"] is not None:
                raise KeyError("no such change")
            if row["applied_at"] is not None:
                raise ValueError("the video has already been cut")
            if row["username"] != username and not is_admin:
                raise PermissionError("only whoever asked for it (or an admin) can undo it")
            db.execute("UPDATE recuts SET undone_at = ? WHERE id = ?", (time.time(), recut_id))

    def recuts_applied(self, ids: list[int]) -> list[dict]:
        """These have happened. A video that came of one keeps, from now on by itself, the
        rule of the video it was part of. Answers the ones nobody had said so of."""
        out = []
        with self._visibility_changes(), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            for i in ids:
                row = db.execute("SELECT * FROM recuts WHERE id = ? AND applied_at IS NULL",
                                 (i,)).fetchone()
                if row is None:
                    continue
                db.execute("UPDATE recuts SET applied_at = ? WHERE id = ?", (time.time(), i))
                out.append(self._recut(row))
                rule = db.execute("SELECT * FROM visibility WHERE item = ?",
                                  (f"scene:{row['tape']}:{row['scene']}",)).fetchone()
                if row["kind"] == "split" and rule:
                    self._put_visibility(db, [(f"scene:{row['tape']}:{row['other']}",
                                               (rule["level"], rule["logins"], rule["username"]))],
                                         row["username"], time.time())
        return out

    def cut_tapes(self) -> dict[str, tuple[dict[int, list], dict[int, float]]]:
        """The tapes a change was ever asked for: where their videos were on them, and how
        long the files of some of those run."""
        numbered = lambda text: {int(n): value for n, value in json.loads(text).items()}
        return {r["tape"]: (numbered(r["layout"]), numbered(r["lengths"]))
                for r in self._db().execute("SELECT * FROM cut_tapes ORDER BY tape")}

    def set_cut_tape(self, tape: str, layout: dict[int, list], lengths: dict[int, float]) -> None:
        with self._db() as db:
            db.execute("UPDATE cut_tapes SET layout = ?, lengths = ? WHERE tape = ?",
                       (json.dumps(layout), json.dumps(lengths), tape))

    # ---- edits ---------------------------------------------------------------

    def current_edits(self) -> dict[str, dict]:
        """scene id -> {field: value} for every field whose latest edit is not null.
        A People list whose names are known people carries them beside it as
        ``people_ids``: one entry per name, the person's id in the faces database
        or None for a name that is only typed (see the ``edit_people`` table; the
        key is left out when no name of the list is a known person)."""
        db = self._db()
        rows = db.execute(
            "SELECT e.id, e.scene_id, e.field, e.value FROM edits e JOIN ("
            " SELECT scene_id, field, MAX(id) AS id FROM edits GROUP BY scene_id, field"
            ") last ON last.id = e.id").fetchall()
        out: dict[str, dict] = {}
        lists: dict[int, str] = {}
        for r in rows:
            if r["value"] is not None:
                out.setdefault(r["scene_id"], {})[r["field"]] = json.loads(r["value"])
                if r["field"] == "people":
                    lists[r["id"]] = r["scene_id"]
        for edit_id, ids in self.people_ids_of(lists).items():
            fields = out[lists[edit_id]]
            ids = aligned_ids(ids, len(fields["people"]))
            if ids is not None:
                fields["people_ids"] = ids
        return out

    def people_ids_of(self, edit_ids) -> dict[int, dict[int, int]]:
        """{edit id: {place in its People list: person id}} for the ones of these
        edit rows that say who any of their names is."""
        ids = sorted(edit_ids)
        out: dict[int, dict[int, int]] = {}
        db = self._db()
        for start in range(0, len(ids), 500):
            some = ids[start:start + 500]
            for edit_id, pos, person in db.execute(
                    "SELECT edit_id, pos, person_id FROM edit_people"
                    f" WHERE edit_id IN ({','.join('?' * len(some))})", some):
                out.setdefault(edit_id, {})[pos] = person
        return out

    def scene_edits(self, scene_id: str) -> dict:
        return self.current_edits_for([scene_id]).get(scene_id, {})

    def current_edits_for(self, ids: list[str]) -> dict[str, dict]:
        everything = self.current_edits()
        return {i: everything[i] for i in ids if i in everything}

    def add_answer(self, question_id: str, answer: str, note: str, dont_know: bool,
                   username: str) -> None:
        with self._db() as db:
            db.execute("""INSERT INTO answers (question_id, answer, note, dont_know, username,
                          created_at) VALUES (?, ?, ?, ?, ?, ?)""",
                       (question_id, answer, note, int(dont_know), username, time.time()))

    def answers(self, history: bool = False) -> dict[str, list[dict] | dict]:
        """Latest answer per question (or every answer, oldest first, with ``history``)."""
        with self._db() as db:
            rows = db.execute("""SELECT a.*, u.display_name FROM answers a
                                 LEFT JOIN users u ON u.username = a.username
                                 ORDER BY a.id""").fetchall()
        out: dict = {}
        for r in rows:
            item = {"answer": r["answer"], "note": r["note"], "dont_know": bool(r["dont_know"]),
                    "by": r["username"], "by_name": r["display_name"] or r["username"],
                    "at": r["created_at"]}
            if history:
                out.setdefault(r["question_id"], []).append(item)
            else:
                out[r["question_id"]] = item
        return out

    def face_names(self, scene_id: str, names: dict | None = None) -> set[str]:
        """Face-given People names of a scene, as ``name_key`` keys. ``names``:
        {person id: their name now}; a mark that says whose it is then counts
        under that name, whatever the person was called when it was made."""
        with self._db() as db:
            return {self._mark_key(r, names) for r in db.execute(
                "SELECT name, person_id FROM face_names WHERE scene_id = ?", (scene_id,))}

    @staticmethod
    def _mark_key(row, names: dict | None) -> str:
        now = names.get(row["person_id"]) if names and row["person_id"] is not None else None
        return name_key(now if now else row["name"])

    def set_face_name(self, scene_id: str, name: str, on: bool, person_id: int | None = None,
                      names: dict | None = None) -> None:
        """Mark (or no longer mark) ``name`` as face-given on a scene. ``person_id``:
        whose name it is, kept with a new mark. ``names``: as `face_names` takes it;
        a mark is taken away under the name it counts as now."""
        # Stored and matched as keys in Python: SQLite's NOCASE only folds ASCII.
        key = name_key(name)
        with self._db() as db:
            rows = db.execute("SELECT name, person_id FROM face_names WHERE scene_id = ?",
                              (scene_id,)).fetchall()
            # A mark kept under a name its person has left is kept under their name
            # now first, so the old name is free for whoever is called that today.
            for r in rows:
                if self._mark_key(r, names) != r["name"]:
                    db.execute("DELETE FROM face_names WHERE scene_id = ? AND name = ?",
                               (scene_id, r["name"]))
                    db.execute("INSERT OR IGNORE INTO face_names (scene_id, name, person_id)"
                               " VALUES (?, ?, ?)",
                               (scene_id, self._mark_key(r, names), r["person_id"]))
            if not on:
                db.execute("DELETE FROM face_names WHERE scene_id = ? AND name = ?", (scene_id, key))
            elif not any(self._mark_key(r, names) == key for r in rows):
                db.execute("INSERT OR REPLACE INTO face_names (scene_id, name, person_id)"
                           " VALUES (?, ?, ?)", (scene_id, key, person_id))

    def add_edits(self, scene_id: str, changes: dict, username: str,
                  follows: str | None = None, unmarked=()) -> int:
        """Record changed fields. Returns how many fields changed. ``follows``: the
        change to faces or people (its batch) that the site is keeping this video
        in step with, when nobody typed this edit themselves. ``unmarked``: the
        face-given marks its writer took away with the People it typed
        (`taken_marks`, for Undo): names, or {name: whose it is (person id)}.

        ``people_ids`` among the changes is no field of its own: it says who the
        names of ``people`` are (as `current_edits` gives it) and is kept with
        that row. The same names meaning other people is a change."""
        current = self.scene_edits(scene_id)
        now = time.time()
        n = 0
        people = changes.get("people")
        ids = aligned_ids(changes.get("people_ids"), len(people)) if people is not None else None
        with self._db() as db:
            for field, value in changes.items():
                if field == "people_ids":
                    continue
                if field in current and current[field] == value and (
                        field != "people" or current.get("people_ids") == ids):
                    continue
                if field not in current and value is None:
                    continue
                edit_id = db.execute(
                    "INSERT INTO edits (scene_id, field, value, username, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (scene_id, field, None if value is None else json.dumps(value),
                     username, now)).lastrowid
                if follows:
                    db.execute("INSERT INTO edit_follows (edit_id, batch) VALUES (?, ?)",
                               (edit_id, follows))
                if field == "people":
                    db.executemany(
                        "INSERT INTO edit_people (edit_id, pos, person_id) VALUES (?, ?, ?)",
                        [(edit_id, pos, pid) for pos, pid in enumerate(ids or [])
                         if pid is not None])
                    whose = unmarked if isinstance(unmarked, dict) else dict.fromkeys(unmarked)
                    db.executemany("INSERT OR IGNORE INTO edit_unmarked (edit_id, name, person_id)"
                                   " VALUES (?, ?, ?)",
                                   [(edit_id, name, pid) for name, pid in whose.items()])
                n += 1
        return n

    def taken_marks(self, ids, names: dict | None = None) -> dict[str, set[str]]:
        """The face-given marks these edits took away: video -> names (as
        `face_names` gives them; ``names`` as it takes it)."""
        ids = sorted({int(i) for i in ids})
        out: dict[str, set[str]] = {}
        db = self._db()
        for start in range(0, len(ids), 500):
            some = ids[start:start + 500]
            for r in db.execute(
                    "SELECT e.scene_id, m.name, m.person_id FROM edit_unmarked m"
                    " JOIN edits e ON e.id = m.edit_id"
                    f" WHERE m.edit_id IN ({','.join('?' * len(some))})", some):
                out.setdefault(r["scene_id"], set()).add(self._mark_key(r, names))
        return out

    # ---- who the names on People lists are ------------------------------------

    def link_people(self, ids: dict[str, int], apply: bool = False, record=None) -> dict:
        """Say who the names already on People lists are: every People edit of a
        video (the current lists and the ones before them, so an Undo goes back to
        people too), every face-given mark and every document's People get, for
        each name that is a known person's (``ids``: {name key: person id},
        `Names.people_index`), that person's id. Names that already say who they
        are are left alone, and nothing else is changed: every list reads as
        before. Returns what it did, or would do without ``apply``: ``lists``,
        ``marks``, ``items`` and ``share`` (the photo share list's names that are
        a known person's: the list keeps the person from then on) (the rows to
        hand `unlink_people` to take exactly this back), ``linked`` and ``typed``
        ({name: on how many videos' and
        documents' People today} for names that are, and are not, a known
        person's), ``already`` (names that said who they are).

        ``record(report)``: called with the whole report before anything is
        written, inside the transaction, so the caller can put on file what the
        run is about to do; if it fails nothing is linked. (A record of a run
        that then wrote nothing takes nothing back.)"""
        report = {"lists": [], "marks": [], "items": [], "share": [],
                  "linked": {}, "typed": {}, "already": 0}
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            have = {(r[0], r[1]) for r in db.execute("SELECT edit_id, pos FROM edit_people")}
            rows = db.execute("SELECT id, value FROM edits WHERE field = 'people'"
                              " AND value IS NOT NULL ORDER BY id").fetchall()
            today = {r[0] for r in db.execute(
                "SELECT MAX(id) FROM edits WHERE field = 'people' GROUP BY scene_id")}
            for r in rows:
                names = json.loads(r["value"])
                for pos, name in enumerate(names if isinstance(names, list) else []):
                    if not isinstance(name, str):
                        continue
                    if (r["id"], pos) in have:
                        report["already"] += 1
                        continue
                    person = ids.get(name_key(name))
                    kind = "linked" if person is not None else "typed"
                    if r["id"] in today:
                        report[kind][name] = report[kind].get(name, 0) + 1
                    if person is not None:
                        report["lists"].append([r["id"], pos, person])
            for table, key in (("face_names", "scene_id"), ("edit_unmarked", "edit_id")):
                for r in db.execute(f"SELECT {key}, name FROM {table} WHERE person_id IS NULL"
                                    ).fetchall():
                    person = ids.get(name_key(r["name"]))
                    if person is not None:
                        report["marks"].append([table, r[0], r["name"], person])
            for r in db.execute("SELECT item_id, name, name_key, person_id FROM item_person"
                                " ORDER BY rowid").fetchall():
                if r["person_id"] is not None:
                    report["already"] += 1
                    continue
                person = ids.get(name_key(r["name"]))
                kind = "linked" if person is not None else "typed"
                report[kind][r["name"]] = report[kind].get(r["name"], 0) + 1
                if person is not None:
                    report["items"].append([r["item_id"], r["name_key"], person])
            report["share"] = self._share_names(db, ids)
            if apply:
                if record is not None:
                    record(report)
                db.executemany("INSERT INTO edit_people (edit_id, pos, person_id) VALUES (?, ?, ?)",
                               report["lists"])
                for table, row, name, person in report["marks"]:
                    key = "scene_id" if table == "face_names" else "edit_id"
                    db.execute(f"UPDATE {table} SET person_id = ? WHERE {key} = ? AND name = ?"
                               " AND person_id IS NULL", (person, row, name))
                db.executemany("UPDATE item_person SET person_id = ?3 WHERE item_id = ?1"
                               " AND name_key = ?2 AND person_id IS NULL", report["items"])
                self._share_link(db, report["share"])
        return report

    def unlink_people(self, report: dict) -> dict:
        """Take back what a `link_people` run did (its report): the names it said
        are a person's are typed text again, where they still say that person.
        Returns how many ``lists`` entries, ``marks``, ``items`` and ``share``
        entries it took back."""
        done = {"lists": 0, "marks": 0, "items": 0, "share": 0}
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            for edit_id, pos, person in report.get("lists", []):
                done["lists"] += db.execute(
                    "DELETE FROM edit_people WHERE edit_id = ? AND pos = ? AND person_id = ?",
                    (edit_id, pos, person)).rowcount
            for table, row, name, person in report.get("marks", []):
                if table not in ("face_names", "edit_unmarked"):
                    raise ValueError(f"not a record of linked people: {table}")
                key = "scene_id" if table == "face_names" else "edit_id"
                done["marks"] += db.execute(
                    f"UPDATE {table} SET person_id = NULL WHERE {key} = ? AND name = ?"
                    " AND person_id = ?", (row, name, person)).rowcount
            for item_id, key, person in report.get("items", []):
                done["items"] += db.execute(
                    "UPDATE item_person SET person_id = NULL WHERE item_id = ? AND name_key = ?"
                    " AND person_id = ?", (item_id, key, person)).rowcount
            for key, name, username, at, person in report.get("share", []):
                if db.execute("DELETE FROM photo_people_ids WHERE person_id = ?",
                              (person,)).rowcount:
                    done["share"] += 1
                    db.execute("INSERT OR IGNORE INTO photo_people (name_key, name, username,"
                               " created_at) VALUES (?, ?, ?, ?)", (key, name, username, at))
        return done

    def follows_from(self) -> int:
        """The last edit made before edits said what they followed (0: none)."""
        return int(self.setting("edit_follows_from") or 0)

    # ---- recent changes ------------------------------------------------------

    EDIT_GROUP_SECONDS = 120

    def edit_changes(self, users: list[str] | None = None, limit: int = 60,
                     before: float | None = None, before_id: int | None = None) -> list[dict]:
        """The newest edits to videos as changes, newest first: the fields one login
        changed on one video, one after the other with no more than a couple of
        minutes between them, are one change (``ids`` newest first, ``head`` the
        newest of them, ``scene``, ``user``, ``at`` when the newest was made,
        ``fields``, ``undone``). Anyone else's edit to that video in between ends
        the change, and so does one the site made to follow the faces: Undo takes
        a change back as a whole, and must not take theirs with it. Rows that are
        themselves an Undo are left out (the change they took back says so), and
        so are the ones that follow a face change (``edit_follows``: that change
        is the one listed).

        Rows written at the very same moment on several videos are one answer given
        to all of them (``add_edits_many``): one change of their own, and ``scenes``
        says which videos. Such a row, too, ends a video's own change.

        A change is whole wherever a page ends: it is found by its newest row (of
        one answer for several videos, the last row written), and ``before`` (with
        ``before_id``, for changes made at that very moment: only those with a
        smaller ``head``) is asked of that row."""
        if users is not None and not users:
            return []
        where = ("follows = 0 AND ((many = 1 AND id = last_id) OR (many = 0 AND ("
                 "next_at IS NULL OR next_user <> username OR next_follows = 1 OR next_many = 1"
                 " OR next_at - created_at > ?)))")
        args: list = [self.EDIT_GROUP_SECONDS]
        if users is not None:
            where += f" AND username IN ({','.join('?' * len(users))})"
            args += users
        if before is not None and before_id is not None:
            where += " AND (created_at < ? OR (created_at = ? AND id < ?))"
            args += [before, before, before_id]
        elif before is not None:
            where += " AND created_at < ?"
            args.append(before)
        db = self._db()
        # Every edit of every login (an Undo's own row aside), each with the one
        # made next on the same video. ``many``: its login wrote to another video
        # at that very moment too (index ``edits_moment``).
        said = ("m.id NOT IN (SELECT undo_id FROM edit_undos)"
                " AND m.id NOT IN (SELECT edit_id FROM edit_follows)")
        moment = "FROM edits m WHERE m.username = e.username AND m.created_at = e.created_at"
        rows = ("SELECT e.id, e.scene_id, e.field, e.username, e.created_at,"
                " e.id IN (SELECT edit_id FROM edit_follows) AS follows,"
                " e.id IN (SELECT edit_id FROM edit_undos) AS undone,"
                f" EXISTS (SELECT 1 {moment} AND m.scene_id <> e.scene_id AND {said}) AS many"
                " FROM edits e WHERE e.id NOT IN (SELECT undo_id FROM edit_undos)")
        heads = db.execute(
            f"WITH rows AS ({rows}), steps AS (SELECT *,"
            " LEAD(created_at) OVER video AS next_at, LEAD(username) OVER video AS next_user,"
            " LEAD(follows) OVER video AS next_follows, LEAD(many) OVER video AS next_many,"
            " MAX(CASE WHEN follows = 0 THEN id END)"
            " OVER (PARTITION BY username, created_at) AS last_id FROM rows"
            " WINDOW video AS (PARTITION BY scene_id ORDER BY id))"
            f" SELECT id, scene_id, username, created_at, many FROM steps WHERE {where}"
            " ORDER BY created_at DESC, id DESC LIMIT ?",
            args + [max(1, min(int(limit), 500))]).fetchall()
        out: list[dict] = []
        for head in heads:
            group = {"ids": [], "head": head["id"], "scene": head["scene_id"],
                     "user": head["username"], "at": head["created_at"],
                     "fields": [], "undone": True}
            if head["many"]:
                group["scenes"] = []
                members = db.execute(
                    f"{rows} AND e.username = ? AND e.created_at = ? ORDER BY e.id DESC",
                    (head["username"], head["created_at"]))
            else:
                members = db.execute(f"{rows} AND e.scene_id = ? AND e.id <= ? ORDER BY e.id DESC",
                                     (head["scene_id"], head["id"]))
            last = head["created_at"]
            for r in members:
                if head["many"]:
                    if r["follows"]:
                        continue
                    if r["scene_id"] not in group["scenes"]:
                        group["scenes"].insert(0, r["scene_id"])
                elif (r["username"] != head["username"] or r["follows"] or r["many"]
                      or last - r["created_at"] > self.EDIT_GROUP_SECONDS):
                    break
                last = r["created_at"]
                group["ids"].append(r["id"])
                if r["field"] not in group["fields"]:
                    group["fields"].insert(0, r["field"])  # (rows come newest first)
                group["undone"] = group["undone"] and bool(r["undone"])
            out.append(group)
        return out

    LIVE_EDITS = ("id NOT IN (SELECT edit_id FROM edit_undos)"
                  " AND id NOT IN (SELECT undo_id FROM edit_undos)")

    def edit_steps(self, ids: list[int]) -> list[dict]:
        """These edit rows as steps: ``id``, ``scene``, ``field``, ``user``, the
        ``value`` the row set and the one ``before`` it (None: the catalog's own),
        and whether it was ``undone``. A People list comes with who its names are
        (``value_ids``, ``before_ids``, as `current_edits` gives ``people_ids``).
        Ids that are no edit are left out."""
        ids = sorted({int(i) for i in ids})
        out = []
        db = self._db()
        for start in range(0, len(ids), 500):
            some = ids[start:start + 500]
            marks = ",".join("?" * len(some))
            done = {r[0] for r in db.execute(
                f"SELECT edit_id FROM edit_undos WHERE edit_id IN ({marks})", some)}
            for r in db.execute(f"SELECT * FROM edits WHERE id IN ({marks}) ORDER BY id", some).fetchall():
                prior = db.execute(
                    f"SELECT id, value FROM edits WHERE scene_id = ? AND field = ? AND {self.LIVE_EDITS}"
                    " AND id < ? ORDER BY id DESC LIMIT 1",
                    (r["scene_id"], r["field"], r["id"])).fetchone()
                step = {"id": r["id"], "scene": r["scene_id"], "field": r["field"],
                        "user": r["username"], "undone": r["id"] in done,
                        "value": None if r["value"] is None else json.loads(r["value"]),
                        "before": (None if prior is None or prior["value"] is None
                                   else json.loads(prior["value"]))}
                if r["field"] == "people":  # who the names are, as `current_edits` says it
                    whose = self.people_ids_of([r["id"]] + ([prior["id"]] if prior else []))
                    for key, row in (("value", r["id"]), ("before", prior["id"] if prior else None)):
                        if isinstance(step[key], list):
                            step[key + "_ids"] = aligned_ids(whose.get(row), len(step[key]))
                out.append(step)
        return out

    def undo_edits(self, ids: list[int], username: str, is_admin: bool = False) -> list[str]:
        """Take back these edit rows: each field goes back to the value it had just
        before (the catalog's own when there was none). Returns the videos changed.
        Refused (ValueError) when a field was changed again since, or in between
        (by anyone, in a row that is not one of these: taking these back would take
        that one back too), and for a row the site wrote to follow a face change
        (that change's own Undo takes it back); and (PermissionError) for someone
        else's edits unless an admin asks."""
        ids = sorted({int(i) for i in ids})
        if not ids:
            raise ValueError("nothing to undo")
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")  # nobody edits between the checks and the write
            rows = db.execute(
                f"SELECT * FROM edits WHERE id IN ({','.join('?' * len(ids))}) ORDER BY id DESC",
                ids).fetchall()
            if len(rows) != len(ids) or db.execute(
                    f"SELECT 1 FROM edit_follows WHERE edit_id IN ({','.join('?' * len(ids))})",
                    ids).fetchone():
                raise ValueError("nothing to undo")
            if not is_admin and any(r["username"] != username for r in rows):
                raise PermissionError("you can only undo your own changes")
            done = {r[0] for r in db.execute(
                f"SELECT edit_id FROM edit_undos WHERE edit_id IN ({','.join('?' * len(ids))})",
                ids)}
            todo = [r for r in rows if r["id"] not in done]
            if not todo:
                raise ValueError("that was already undone")
            # Several rows of one field in the same change: only the oldest one's
            # "before" is what the field was before the change.
            first: dict[tuple, sqlite3.Row] = {}
            for r in todo:
                first[(r["scene_id"], r["field"])] = r  # (rows come newest first)
            scenes = []
            for (scene_id, field), row in first.items():
                mine = [r["id"] for r in todo if (r["scene_id"], r["field"]) == (scene_id, field)]
                # (A change already taken back, and the row that took it back,
                # cancel out: they are neither "later" nor "before".)
                live = ("scene_id = ? AND field = ? AND id NOT IN (SELECT edit_id FROM edit_undos)"
                        " AND id NOT IN (SELECT undo_id FROM edit_undos)")
                latest = db.execute(f"SELECT MAX(id) FROM edits WHERE {live}",
                                    (scene_id, field)).fetchone()[0]
                if latest != max(mine):
                    raise ValueError(f"the {field} was changed again after this; undo that first")
                # Every change to the field since the oldest of these is one of
                # these: what the field goes back to was nobody else's to keep.
                between = [r[0] for r in db.execute(
                    f"SELECT id FROM edits WHERE {live} AND id > ?", (scene_id, field, row["id"]))]
                if set(between) - set(mine):
                    raise ValueError(f"the {field} was changed in between; undo the newest change first")
                prior = db.execute(
                    f"SELECT id, value FROM edits WHERE {live} AND id < ? ORDER BY id DESC LIMIT 1",
                    (scene_id, field, row["id"])).fetchone()
                undo_id = db.execute(
                    "INSERT INTO edits (scene_id, field, value, username, created_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (scene_id, field, prior["value"] if prior else None, username, now)).lastrowid
                if prior:  # a People list goes back to the same people, not only names
                    db.execute("INSERT INTO edit_people (edit_id, pos, person_id)"
                               " SELECT ?, pos, person_id FROM edit_people WHERE edit_id = ?",
                               (undo_id, prior["id"]))
                db.executemany(
                    "INSERT INTO edit_undos (edit_id, undo_id, username, created_at)"
                    " VALUES (?, ?, ?, ?)", [(i, undo_id, username, now) for i in mine])
                if scene_id not in scenes:
                    scenes.append(scene_id)
        return scenes

    # ---- problems family members report --------------------------------------

    def add_report(self, username: str, text: str, address: str = "", agent: str = "") -> int:
        text = str(text or "").strip()
        if not text:
            raise ValueError("say what went wrong")
        with self._db() as db:
            return db.execute(
                "INSERT INTO reports (username, text, address, agent, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (username, text[:4000], str(address or "")[:500], str(agent or "")[:300],
                 time.time())).lastrowid

    def reports(self, limit: int = 200) -> list[dict]:
        """Reported problems: the open ones first, then newest first."""
        rows = self._db().execute(
            "SELECT r.*, u.display_name FROM reports r LEFT JOIN users u ON u.username = r.username"
            " ORDER BY r.done_at IS NOT NULL, r.id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def open_reports(self) -> int:
        return self._db().execute("SELECT COUNT(*) FROM reports WHERE done_at IS NULL").fetchone()[0]

    def set_report_done(self, report_id: int, done: bool, username: str) -> bool:
        with self._db() as db:
            cur = db.execute("UPDATE reports SET done_at = ?, done_by = ? WHERE id = ?",
                             (time.time() if done else None, username if done else None, report_id))
            return cur.rowcount > 0

    def add_edits_many(self, changes: dict[str, dict], username: str, keep=None) -> list[str]:
        """One answer for several videos (a whole tape's town): the same fields on
        each, written at one moment so "Recent changes" lists, and undoes, them
        as one change. Returns the videos changed.

        ``keep(scene_id, edits)``: asked for each video inside the transaction
        that writes, with the video's edits as they are then; a video it says no
        to is left alone. (What the caller saw when it chose the videos may be
        out of date by now: someone else may have answered for one of them.)"""
        now = time.time()
        done = []
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")  # nobody writes between the look and the write
            current = self.current_edits_for(list(changes))
            for scene_id, fields in changes.items():
                if keep is not None and not keep(scene_id, current.get(scene_id, {})):
                    continue
                changed = False
                for field, value in fields.items():
                    have = current.get(scene_id, {})
                    if (field in have and have[field] == value) or (field not in have and value is None):
                        continue
                    db.execute("INSERT INTO edits (scene_id, field, value, username, created_at)"
                               " VALUES (?, ?, ?, ?, ?)",
                               (scene_id, field, None if value is None else json.dumps(value),
                                username, now))
                    changed = True
                if changed:
                    done.append(scene_id)
        return done

    def history(self, scene_id: str) -> list[dict]:
        rows = self._db().execute(
            "SELECT e.id, e.field, e.value, e.username, u.display_name, e.created_at"
            " FROM edits e LEFT JOIN users u ON u.username = e.username"
            " WHERE e.scene_id = ? ORDER BY e.id DESC", (scene_id,))
        rows = [{**dict(r), "value": None if r["value"] is None else json.loads(r["value"])}
                for r in rows]
        whose = self.people_ids_of([r["id"] for r in rows if r["field"] == "people"])
        for r in rows:  # who a People list's names are, as `current_edits` says it
            if r["id"] in whose and isinstance(r["value"], list):
                r["people_ids"] = aligned_ids(whose[r["id"]], len(r["value"]))
        return rows

    # ---- comments ------------------------------------------------------------

    def comments(self) -> dict[str, list[dict]]:
        rows = self._db().execute(
            "SELECT c.id, c.scene_id, c.username, u.display_name, c.text, c.created_at"
            " FROM comments c LEFT JOIN users u ON u.username = c.username"
            " WHERE c.deleted_at IS NULL ORDER BY c.id")
        out: dict[str, list[dict]] = {}
        for r in rows:
            out.setdefault(r["scene_id"], []).append(dict(r))
        return out

    def add_comment(self, scene_id: str, username: str, text: str) -> int:
        text = text.strip()
        if not text or len(text) > 4000:
            raise ValueError("a comment must be 1-4000 characters")
        with self._db() as db:
            cur = db.execute("INSERT INTO comments (scene_id, username, text, created_at)"
                             " VALUES (?, ?, ?, ?)", (scene_id, username, text, time.time()))
        return cur.lastrowid

    def delete_comment(self, comment_id: int, username: str) -> bool:
        with self._db() as db:
            cur = db.execute("UPDATE comments SET deleted_at = ? WHERE id = ? AND username = ?"
                             " AND deleted_at IS NULL", (time.time(), comment_id, username))
        return cur.rowcount == 1

    # ---- who may see what -----------------------------------------------------

    def visibility(self) -> dict[str, dict]:
        """item -> {"level", "logins", "by", "at"} for every item an admin set.
        Asked on every request (and a grid of photos is a hundred requests), so it
        is kept in memory until the next change (only this process makes them,
        through set_visibility; other tools just read). A video still to be cut off
        another one (``recuts``) has that one's rule, so that it is never there without (also
        one that was taken back: the daily job may have been making it just then)."""
        cached = getattr(self, "_visibility", None)
        if cached is not None:
            return cached
        gen = self._visibility_gen
        rows = self._db().execute("SELECT * FROM visibility").fetchall()
        out = {r["item"]: {"level": r["level"], "logins": json.loads(r["logins"]),
                           "by": r["username"], "at": r["created_at"]} for r in rows}
        for r in self._db().execute("SELECT tape, scene, other FROM recuts WHERE kind = 'split' AND"
                                    " applied_at IS NULL ORDER BY id"):
            rule = out.get(f"scene:{r['tape']}:{r['scene']}")
            if rule:
                out.setdefault(f"scene:{r['tape']}:{r['other']}", rule)
        with self._visibility_lock:  # publish only if no change landed while reading
            if self._visibility_gen == gen and not self._visibility_writing:
                self._visibility = out
        return out

    def set_visibility(self, item: str, level: str | None, logins: list[str],
                       username: str) -> None:
        """Set who may see ``item`` (level None = back to the default). ``private``
        keeps only the login setting it; ``logins`` adds that login to the chosen."""
        self.set_visibility_of([item], level, logins, username)

    def set_visibility_of(self, items: list[str], level: str | None, logins: list[str],
                          username: str) -> float:
        """``set_visibility`` for many items at once: all of them or none. Answers when
        it was done, which is what ``undo_visibility`` knows this change by."""
        if level is not None and level not in VISIBILITY_LEVELS:
            raise ValueError(f"level must be one of {', '.join(VISIBILITY_LEVELS)}")
        known = {u["username"] for u in self.users()}
        if level == "private":
            logins = [username]
        elif level == "logins":
            bad = [u for u in logins if u not in known]
            if bad:
                raise ValueError(f"no such login: {', '.join(bad)}")
            logins = sorted(set(logins) | {username})
        else:
            logins = []
        now = time.time()
        rule = None if level is None else (level, json.dumps(logins), username)
        with self._visibility_changes(), self._db() as db:
            self._put_visibility(db, [(item, rule) for item in dict.fromkeys(items)], username, now)
        return now

    def undo_visibility(self, at: float, username: str, may=lambda item: True) -> list[str]:
        """Take back what ``username`` did with ``set_visibility_of`` at ``at``: every
        item gets the rule it had before, except one that was changed again since or
        that they ``may`` not choose for any more. Answers the items that were put back. (Rules on people are not undone here.)"""
        with self._visibility_changes(), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            before, now = {}, time.time()
            for r in db.execute(
                    "SELECT * FROM visibility_history WHERE item IN (SELECT item FROM visibility_history"
                    " WHERE created_at = ? AND username = ? AND item NOT LIKE 'person:%') ORDER BY id",
                    (at, username)):
                before[r["item"]] = [*before.get(r["item"], [])[-1:], r]
            back = []
            for item, rows in before.items():
                if (rows[-1]["created_at"], rows[-1]["username"]) != (at, username) or not may(item):
                    continue
                was = rows[0] if len(rows) == 2 and rows[0]["level"] is not None else None
                back.append((item, was and (was["level"], was["logins"], was["username"])))
                # A photo nobody had said anything about before, or only the site
                # (`share_followed`), is again one the site may share by itself.
                if len(rows) == 1 and item.startswith("photo:"):
                    db.execute("INSERT OR REPLACE INTO photo_followed (item, logins, created_at)"
                               " VALUES (?, '[]', ?)", (item, now))
                elif len(rows) == 2:
                    db.execute("UPDATE photo_followed SET created_at = ? WHERE item = ? AND created_at = ?",
                               (now, item, rows[0]["created_at"]))
            self._put_visibility(db, back, username, now)
        return [item for item, _ in back]

    def photo_follows(self) -> dict[str, dict]:
        """login -> {"person_id", "by"}: whose photos are shared with it by themselves."""
        return {r["username"]: {"person_id": r["person_id"], "by": r["set_by"]}
                for r in self._db().execute("SELECT * FROM photo_follow ORDER BY username")}

    def set_photo_follow(self, login: str, person_id: int | None, username: str) -> None:
        """Share this person's photos with ``login`` by themselves (None: no longer).
        `share_followed` does the sharing."""
        user = self.get_user(login)
        if person_id is not None and (user is None or user["is_admin"]):
            raise ValueError("choose a login that doesn't manage the site")
        with self._db() as db:
            db.execute("DELETE FROM photo_follow WHERE username = ?", (login,))
            if person_id is not None:
                db.execute("INSERT INTO photo_follow (username, person_id, set_by, created_at)"
                           " VALUES (?, ?, ?, ?)", (login, person_id, username, time.time()))

    @staticmethod
    def _followed_changes(db, work) -> dict[str, list[str]]:
        """{photo: the logins its rule should name now ([]: no rule)} where that is
        not what the site wrote last. See `share_followed`."""
        rules = {r["item"]: r for r in db.execute("SELECT * FROM visibility WHERE item LIKE 'photo:%'")}
        said = {r["item"]: r["created_at"] for r in db.execute(
            "SELECT item, created_at FROM visibility_history WHERE id IN (SELECT MAX(id) FROM"
            " visibility_history WHERE item LIKE 'photo:%' GROUP BY item)")}
        wrote = {r["item"]: r for r in db.execute("SELECT * FROM photo_followed")}
        said.update((item, r["created_at"]) for item, r in rules.items())
        decided: dict[str, dict | None] = {
            item: {"level": rules[item]["level"], "logins": json.loads(rules[item]["logins"])}
            if item in rules else None
            for item, at in said.items() if item not in wrote or wrote[item]["created_at"] != at}
        for table in ("owners", "deleted"):  # (theirs alone to share)
            decided.update((r["item"], None) for r in db.execute(f"SELECT item FROM {table}"))
        want = work(decided)
        admins = {r["username"] for r in
                  db.execute("SELECT username FROM users WHERE is_admin = 1 AND disabled = 0")}
        out = {}
        for item in {*want, *(i for i, r in wrote.items() if r["logins"] != "[]")} - decided.keys():
            logins = sorted({*want[item], *admins}) if want.get(item) else []
            if logins != (json.loads(wrote[item]["logins"]) if item in wrote else []):
                out[item] = logins
        return out

    def share_followed(self, work, username: str, dry: bool = False) -> dict[str, list[str]]:
        """Give photos the rule that follows from who is in them, where no person has
        said who may see them. ``work``: handed {photo: the rule a person chose for it, or
        None when they said nobody's or it is somebody's own}, it answers {photo: the
        logins to share it with}; it is asked again inside the transaction that writes,
        so what an admin just made private is never shared after all. A photo that no
        longer belongs in it loses the rule the site gave it. (The admins, who see a
        photo without a rule, are named in the rule, so none of them loses it.)
        Answers what changed (``dry``: what would)."""
        changes = self._followed_changes(self._db(), work)
        if dry or not changes:
            return changes
        with self._visibility_changes(), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            changes, now = self._followed_changes(db, work), time.time()
            self._put_visibility(db, [(item, ("logins", json.dumps(logins), username) if logins else None)
                                      for item, logins in changes.items()], username, now)
            db.executemany("INSERT OR REPLACE INTO photo_followed (item, logins, created_at) VALUES (?, ?, ?)",
                           [(item, json.dumps(logins), now) for item, logins in changes.items()])
        return changes

    @staticmethod
    def _put_visibility(db, rules: list[tuple[str, tuple | None]], username: str, now: float) -> None:
        """Write (item, (level, logins, whose rule it is) or None) rows, and that
        ``username`` did."""
        db.executemany("DELETE FROM visibility WHERE item = ?", [(item,) for item, _ in rules])
        db.executemany("INSERT INTO visibility (item, level, logins, username, created_at)"
                       " VALUES (?, ?, ?, ?, ?)", [(item, *rule, now) for item, rule in rules if rule])
        db.executemany("INSERT INTO visibility_history (item, level, logins, username, created_at)"
                       " VALUES (?, ?, ?, ?, ?)",
                       [(item, *(rule[:2] if rule else (None, None)), username, now)
                        for item, rule in rules])

    @contextlib.contextmanager
    def _visibility_changes(self):
        """Around writing rules or owners. Said before it is committed as well as after:
        from the moment anyone can read a new item, nobody is answered from memory
        that doesn't know whose it is (`Access.came_since`)."""
        def say(writing: int) -> None:
            with self._visibility_lock:
                self._visibility_gen += 1
                self._visibility_writing += writing
                self._visibility = self._owners = self._deleted = None
        say(1)
        try:
            yield
        finally:
            say(-1)

    def visibility_state(self) -> int | None:
        """A number that is another one after every change to rules or owners; None
        while one is being written."""
        with self._visibility_lock:
            return None if self._visibility_writing else self._visibility_gen

    def owners(self) -> dict[str, str]:
        """item -> the login it belongs to. Kept in memory like `visibility`."""
        cached = getattr(self, "_owners", None)
        if cached is not None:
            return cached
        gen = self._visibility_gen
        out = {r["item"]: r["username"] for r in self._db().execute("SELECT * FROM owners")}
        with self._visibility_lock:
            if self._visibility_gen == gen and not self._visibility_writing:
                self._owners = out
        return out

    def deleted(self) -> dict[str, dict]:
        """item -> {"by", "at", "gone"} for what was deleted. Kept in memory like `visibility`."""
        cached = getattr(self, "_deleted", None)
        if cached is not None:
            return cached
        gen = self._visibility_gen
        out = {r["item"]: {"by": r["username"], "at": r["created_at"], "gone": r["gone_at"] is not None}
               for r in self._db().execute("SELECT * FROM deleted")}
        with self._visibility_lock:
            if self._visibility_gen == gen and not self._visibility_writing:
                self._deleted = out
        return out

    def set_deleted(self, items: list[str], username: str, on: bool = True) -> None:
        """Delete these, or put them back (what is not gone for good)."""
        now = time.time()
        with self._visibility_changes(), self._db() as db:
            if on:
                db.executemany("INSERT OR IGNORE INTO deleted (item, username, created_at) VALUES (?, ?, ?)",
                               [(i, username, now) for i in items])
            else:
                db.executemany("DELETE FROM deleted WHERE item = ? AND username = ? AND gone_at IS NULL",
                               [(i, username) for i in items])

    @staticmethod
    def _place(place: str) -> str:
        return hashlib.sha256(place.casefold().encode()).hexdigest()

    def retire_places(self, places: list[str]) -> None:
        with self._db() as db:
            db.executemany("INSERT OR IGNORE INTO deleted_place VALUES (?)", [(self._place(p),) for p in places])

    def place_retired(self, place: str) -> bool:
        return self._db().execute("SELECT 1 FROM deleted_place WHERE place = ?",
                                  (self._place(place),)).fetchone() is not None

    def set_gone(self, item: str) -> None:
        """A deleted item for good: what was written about it goes, its number stays taken."""
        kind, _, n = item.partition(":")
        with self._visibility_changes(), self._db() as db:
            db.execute("UPDATE deleted SET gone_at = ? WHERE item = ?", (time.time(), item))
            for table in ("added", "visibility", "favorites", "album_items", "progress", "item_words"):
                db.execute(f"DELETE FROM {table} WHERE item = ?", (item,))
            if kind == "photo":
                for table, column in (("photo_captions", "photo_id"), ("photo_places", "photo_id"),
                                      ("photo_dates", "photo_id"),
                                      ("photo_highlight", "media_id")):
                    db.execute(f"DELETE FROM {table} WHERE {column} = ?", (int(n),))
            elif kind == "doc":
                for table in ("item_file", "item_person", "article"):
                    db.execute(f"DELETE FROM {table} WHERE item_id = ?", (int(n),))
                db.execute("DELETE FROM second_scan WHERE item_id = ? OR of_id = ?", (int(n), int(n)))
                db.execute("UPDATE item SET title = '', date = NULL, place = NULL, source = NULL, notes = NULL"
                           " WHERE id = ?", (int(n),))

    def set_owner(self, items: list[str], username: str) -> None:
        """These items are ``username``'s from now on, and private: whoever could see
        them before, the owner says who does now. The first time anything belongs to
        someone, who the keeper is gets written down (see `keeper`)."""
        bad = [i for i in items if i.split(":", 1)[0] not in OWNED_KINDS]
        if bad:
            raise ValueError(f"cannot belong to anyone: {bad[0]}")
        if username not in {u["username"] for u in self.users()}:
            raise ValueError(f"no such login: {username}")
        keeper = self.keeper()
        if keeper:
            self.set_setting("keeper", keeper)
        now = time.time()
        with self._visibility_changes(), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.executemany("INSERT OR REPLACE INTO owners (item, username, created_at)"
                           " VALUES (?, ?, ?)", [(i, username, now) for i in dict.fromkeys(items)])
            ruled = {r["item"] for r in db.execute("SELECT item FROM visibility")}
            self._put_visibility(db, [(i, None) for i in dict.fromkeys(items) if i in ruled],
                                 username, now)

    def set_added(self, sent: str, username: str, item: str | None, about: dict,
                  document: dict | None = None) -> str:
        """A file ``username`` sent is in its place: whose it is and who sees it (``about``:
        level, logins, name, size, head, sha256), in one go, and for a document (``item``
        None) the document itself too, so nothing is listed without its owner."""
        keeper = self.keeper()
        if keeper:
            self.set_setting("keeper", keeper)
        now, level = time.time(), about["level"]
        logins = sorted({*about["logins"], username}) if level == "logins" else []
        with self._visibility_changes(), self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if item is None:
                item = "doc:%d" % self._put_item(
                    db, "document", document["title"][:300], [document["file"]], username, now,
                    document["date"], document["approximate"])
            db.execute("INSERT OR REPLACE INTO owners (item, username, created_at) VALUES (?, ?, ?)",
                       (item, username, now))
            # (Private is what it is without a rule.)
            if level != "private":
                self._put_visibility(db, [(item, (level, json.dumps(logins), username))], username, now)
            db.execute("INSERT INTO added (id, username, item, name, size, head, sha256, created_at)"
                       " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                       (sent, username, item, about["name"], about["size"], about["head"],
                        about["sha256"], now))
        return item

    def added_as(self, username: str, sent: str) -> str | None:
        """The item a file this login sent became."""
        row = self._db().execute("SELECT item FROM added WHERE id = ? AND username = ?",
                                 (sent, username)).fetchone()
        return row and row["item"]

    def added_key(self, username: str, size: int, *, head: str | None = None,
                  sha256: str | None = None) -> str | None:
        """The item this login has the same file as already (one they deleted doesn't count)."""
        column, value = ("head", head) if head else ("sha256", sha256)
        row = self._db().execute(f"SELECT item FROM added WHERE username = ? AND size = ? AND {column} = ?"
                                 " AND item NOT IN (SELECT item FROM deleted)",
                                 (username, size, value)).fetchone()
        return row and row["item"]

    def added_names(self, username: str) -> dict[str, str]:
        """item -> the name its file came with, for what this login added."""
        return {r["item"]: r["name"] for r in self._db().execute(
            "SELECT item, name FROM added WHERE username = ?", (username,))}

    def keeper(self) -> str | None:
        """The login that sees what the others keep private, because they look after the
        server: the first admin there was, written down (setting ``keeper``) when the
        first thing gets an owner. Making someone else an admin later does not change
        it, so what a page promised its owner stays true."""
        kept = self.setting("keeper")
        if kept:
            return kept
        row = self._db().execute("SELECT username FROM users WHERE is_admin = 1"
                                 " ORDER BY created_at, username LIMIT 1").fetchone()
        return row["username"] if row else None

    def photo_people(self, now: dict | None = None) -> dict[str, str]:
        """name_key -> name of the people whose confirmed photos family may see.
        ``now``: {person id: the name they go by today} (`Names.people_index`):
        someone on the list as a person reads by it, so they are on the list
        under whatever they are called (someone merged away: as the person they
        became, and as themselves again once that is undone). Without it only the
        names that are on the list as text."""
        db = self._db()
        out = {r["name_key"]: r["name"]
               for r in db.execute("SELECT name_key, name FROM photo_people")}
        if now:
            for r in db.execute("SELECT person_id FROM photo_people_ids ORDER BY person_id"):
                name = now.get(r["person_id"])
                if name:
                    out[name_key(name)] = name
        return out

    def set_photo_person(self, name: str, on: bool, username: str,
                         person_id: int | None = None, now: dict | None = None) -> None:
        """Put ``name`` on the share list or take it off. ``person_id``: who the
        name is, when it is a known person's (the list then keeps the person, not
        the name); ``now`` as for `photo_people` (off: everyone on the list who
        reads as this name today is taken off it, a person merged into them too)."""
        key = name_key(name)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM photo_people WHERE name_key = ?", (key,))
            for (pid,) in db.execute("SELECT person_id FROM photo_people_ids").fetchall():
                if pid == person_id or (now and name_key(now.get(pid) or "") == key):
                    db.execute("DELETE FROM photo_people_ids WHERE person_id = ?", (pid,))
            if on and person_id is not None:
                db.execute("INSERT INTO photo_people_ids (person_id, username, created_at)"
                           " VALUES (?, ?, ?)", (person_id, username, time.time()))
            elif on:
                db.execute("INSERT INTO photo_people (name_key, name, username, created_at)"
                           " VALUES (?, ?, ?, ?)", (key, name, username, time.time()))

    @staticmethod
    def _share_names(db, ids: dict[str, int]) -> list[list]:
        """The share list's entries kept as text whose name is a known person's
        (``ids``: {name key: person id}): [name key, name, login, when, person]."""
        return [[r["name_key"], r["name"], r["username"], r["created_at"], ids[r["name_key"]]]
                for r in db.execute("SELECT name_key, name, username, created_at"
                                    " FROM photo_people ORDER BY name_key")
                if ids.get(r["name_key"]) is not None]

    @staticmethod
    def _share_link(db, rows) -> None:
        for key, _, username, at, person in rows:
            db.execute("DELETE FROM photo_people WHERE name_key = ?", (key,))
            db.execute("INSERT OR IGNORE INTO photo_people_ids (person_id, username, created_at)"
                       " VALUES (?, ?, ?)", (person, username, at))

    def share_by_person(self, ids: dict[str, int]) -> int:
        """The share list keeps, from now on, the person behind every name on it
        that is a known person's (``ids``: {name key: person id}, as the names
        were when the list was last right: before a rename or a merge, so the
        entry goes with the person). Returns how many entries that was."""
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            rows = self._share_names(db, ids)
            self._share_link(db, rows)
        return len(rows)

    # ---- favourites (one login's) and albums (everyone's) ------------------------

    def favorites(self, username: str) -> list[str]:
        """The item keys this login marked, newest first."""
        return [r["item"] for r in self._db().execute(
            "SELECT item FROM favorites WHERE username = ? ORDER BY created_at DESC, item",
            (username,))]

    def set_favorite(self, username: str, item: str, on: bool) -> None:
        with self._db() as db:
            if on:
                db.execute("INSERT OR IGNORE INTO favorites (username, item, created_at)"
                           " VALUES (?, ?, ?)", (username, item, time.time()))
            else:
                db.execute("DELETE FROM favorites WHERE username = ? AND item = ?",
                           (username, item))

    ALBUM_TITLE, ALBUM_TEXT = 80, 2000

    def albums(self, deleted: bool = False) -> list[dict]:
        """Every album, by title: {id, title, description, created_by, created_at,
        updated_at, items: [keys, in the order they were added]}."""
        db = self._db()
        out = {r["id"]: {**dict(r), "items": []} for r in db.execute(
            "SELECT id, title, description, created_by, created_at, updated_at, deleted_at"
            " FROM albums" + ("" if deleted else " WHERE deleted_at IS NULL"))}
        for r in db.execute("SELECT album_id, item FROM album_items ORDER BY added_at, rowid"):
            if r["album_id"] in out:
                out[r["album_id"]]["items"].append(r["item"])
        return sorted(out.values(), key=lambda a: (name_key(a["title"]), a["id"]))

    def _album_title(self, db, title, but: int | None = None) -> str:
        title = " ".join(str(title or "").split())
        if not title:
            raise ValueError("give the album a name")
        if len(title) > self.ALBUM_TITLE:
            raise ValueError(f"an album's name is at most {self.ALBUM_TITLE} letters")
        if name_key(title) == name_key("Favorites"):
            raise ValueError("Favorites is everyone's own list: choose another name")
        for r in db.execute("SELECT id, title FROM albums WHERE deleted_at IS NULL"):
            if r["id"] != but and name_key(r["title"]) == name_key(title):
                # (Not said back as it is spelled, nor whose: the asker may not see it.)
                raise ValueError("there is already an album with that name: choose another")
        return title

    def add_album(self, title: str, description: str, username: str) -> int:
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")  # the name is checked and taken in one go
            title = self._album_title(db, title)
            cur = db.execute(
                "INSERT INTO albums (title, description, created_by, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (title, str(description or "").strip()[:self.ALBUM_TEXT], username, now, now))
            return cur.lastrowid

    def update_album(self, album_id: int, username: str, *, title=None, description=None,
                     deleted: bool | None = None) -> None:
        """Rename, describe, delete (a mark: ``deleted`` False brings it back)."""
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")  # the name is checked and taken in one go
            if title is not None:
                db.execute("UPDATE albums SET title = ?, updated_at = ? WHERE id = ?",
                           (self._album_title(db, title, but=album_id), now, album_id))
            if description is not None:
                db.execute("UPDATE albums SET description = ?, updated_at = ? WHERE id = ?",
                           (str(description).strip()[:self.ALBUM_TEXT], now, album_id))
            if deleted is True:
                db.execute("UPDATE albums SET deleted_at = ?, deleted_by = ? WHERE id = ?"
                           " AND deleted_at IS NULL", (now, username, album_id))
            elif deleted is False:
                row = db.execute("SELECT title FROM albums WHERE id = ?", (album_id,)).fetchone()
                if row is not None:
                    self._album_title(db, row["title"], but=album_id)  # (the name may be taken now)
                db.execute("UPDATE albums SET deleted_at = NULL, deleted_by = NULL WHERE id = ?",
                           (album_id,))

    def change_album_items(self, album_id: int, add: list[str], remove: list[str],
                           username: str) -> None:
        now = time.time()
        with self._db() as db:
            for n, item in enumerate(add):
                db.execute("INSERT OR IGNORE INTO album_items (album_id, item, added_by, added_at)"
                           " VALUES (?, ?, ?, ?)", (album_id, item, username, now + n * 1e-4))
            for item in remove:
                db.execute("DELETE FROM album_items WHERE album_id = ? AND item = ?",
                           (album_id, item))
            if add or remove:
                db.execute("UPDATE albums SET updated_at = ? WHERE id = ?", (now, album_id))

    # ---- where photos were taken (python -m homevideo.site photo-places) -------

    def photo_places(self) -> dict[int, tuple[float, float] | None]:
        """media id -> (lat, lon), or None when its file holds no GPS point, for
        every photo whose file was read."""
        return {r["photo_id"]: None if r["lat"] is None else (r["lat"], r["lon"])
                for r in self._db().execute("SELECT photo_id, lat, lon FROM photo_places")}

    def set_photo_places(self, rows: list[tuple]) -> None:
        """Remember (media id, lat, lon, town) for photos whose file was read
        (lat/lon None: no GPS in it; town None: no listed town near)."""
        now = time.time()
        with self._db() as db:
            db.executemany("INSERT OR REPLACE INTO photo_places (photo_id, lat, lon, town, read_at)"
                           " VALUES (?, ?, ?, ?, ?)", [(*row, now) for row in rows])

    def photo_towns(self) -> dict[int, str]:
        """media id -> town, for the photos taken near a listed town. The job that
        fills the table is another process, so this is read again whenever the
        table's size or newest row changed."""
        db = self._db()
        mark = tuple(db.execute("SELECT COUNT(*), MAX(read_at) FROM photo_places").fetchone())
        cached = getattr(self, "_towns", None)
        if cached is not None and cached[0] == mark:
            return cached[1]
        out = {r["photo_id"]: r["town"] for r in db.execute(
            "SELECT photo_id, town FROM photo_places WHERE town IS NOT NULL")}
        self._towns = (mark, out)
        return out

    def photo_points(self) -> dict[int, tuple[float, float]]:
        """media id -> (lat, lon), for the photos whose file holds a GPS point (the
        map). Read again whenever the table's size or newest row changed."""
        db = self._db()
        mark = tuple(db.execute("SELECT COUNT(*), MAX(read_at) FROM photo_places").fetchone())
        cached = getattr(self, "_points", None)
        if cached is not None and cached[0] == mark:
            return cached[1]
        out = {r["photo_id"]: (r["lat"], r["lon"]) for r in db.execute(
            "SELECT photo_id, lat, lon FROM photo_places WHERE lat IS NOT NULL")}
        self._points = (mark, out)
        return out

    def set_item_words(self, item: str, kind: str, rows: list[tuple]) -> None:
        """Replace what is kept of one item's words of one kind: [(at, text)]."""
        with self._db() as db:
            db.execute("DELETE FROM item_words WHERE item = ? AND kind = ?", (item, kind))
            db.executemany("INSERT INTO item_words (item, kind, at, text) VALUES (?, ?, ?, ?)",
                           [(item, kind, at, text) for at, text in rows])

    def item_words(self) -> dict[str, list[tuple]]:
        """{item: [(kind, at, text, text in lower case)]} in the order said. An
        import is another process, so this is read again when the table changed
        (how many rows, and the newest id, which is never given out twice)."""
        db = self._db()
        mark = tuple(db.execute("SELECT COUNT(*), MAX(id) FROM item_words").fetchone())
        cached = getattr(self, "_words", None)
        if cached is not None and cached[0] == mark:
            return cached[1]
        out: dict[str, list[tuple]] = {}
        for r in db.execute("SELECT item, kind, at, text FROM item_words ORDER BY item, kind, at, id"):
            out.setdefault(r["item"], []).append((r["kind"], r["at"], r["text"], r["text"].lower()))
        self._words = (mark, out)
        return out

    CAPTION = 500

    def photo_captions(self) -> dict[int, str]:
        """media id -> what the family wrote under the photo (only photos that
        have a caption now). Kept until the next change."""
        db = self._db()
        mark = db.execute("SELECT MAX(id) FROM photo_captions").fetchone()[0]
        cached = getattr(self, "_captions", None)
        if cached is not None and cached[0] == mark:
            return cached[1]
        out = {r["photo_id"]: r["caption"] for r in db.execute(
            "SELECT photo_id, caption FROM photo_captions WHERE id IN"
            " (SELECT MAX(id) FROM photo_captions GROUP BY photo_id) AND caption <> ''")}
        self._captions = (mark, out)
        return out

    def set_photo_caption(self, photo_id: int, caption, username: str) -> str:
        """Write (or, with nothing, take away) a photo's caption; returns it as kept.
        The same words again are no change."""
        if caption is not None and not isinstance(caption, str):
            raise ValueError("a caption is a line of words")
        caption = " ".join((caption or "").split())
        if len(caption) > self.CAPTION:
            raise ValueError(f"keep a caption under {self.CAPTION} letters")
        if caption != self.photo_captions().get(photo_id, ""):
            with self._db() as db:
                db.execute("INSERT INTO photo_captions (photo_id, caption, username, created_at)"
                           " VALUES (?, ?, ?, ?)", (photo_id, caption, username, time.time()))
        return caption

    def photo_dates(self) -> dict[int, tuple[str, bool]]:
        """media id -> (when the family says the photo is from, whether that is only
        about right), of the photos somebody said it of. Kept until the next change."""
        db = self._db()
        mark = db.execute("SELECT MAX(id) FROM photo_dates").fetchone()[0]
        cached = getattr(self, "_photo_dates", None)
        if cached is not None and cached[0] == mark:
            return cached[1]
        out = {r["photo_id"]: (r["date"], bool(r["approximate"])) for r in db.execute(
            "SELECT photo_id, date, approximate FROM photo_dates WHERE id IN"
            " (SELECT MAX(id) FROM photo_dates GROUP BY photo_id) AND date <> ''")}
        self._photo_dates = (mark, out)
        return out

    def set_photo_date(self, photo_id: int, date, approximate: bool, username: str) -> None:
        """Say when a photo is from (nothing: what the photo itself says counts again)."""
        date = check_item_date(date) or ""
        approximate = bool(date and approximate)
        if (date, approximate) != self.photo_dates().get(photo_id, ("", False)):
            with self._db() as db:
                db.execute("INSERT INTO photo_dates (photo_id, date, approximate, username, created_at)"
                           " VALUES (?, ?, ?, ?, ?)", (photo_id, date, int(approximate), username, time.time()))

    def extra_names(self) -> dict[str, dict]:
        """extra id -> {title, row} as given on the site ("" for what wasn't)."""
        return {r["item"]: {"title": r["title"], "row": r["shelf"]} for r in self._db().execute(
            "SELECT item, title, shelf FROM extra_names WHERE id IN"
            " (SELECT MAX(id) FROM extra_names GROUP BY item)")}

    def set_extra_names(self, changes: list[tuple], username: str) -> None:
        """Keep (extra id, title, row) rows, all or none."""
        if any(len(title) > self.CAPTION for _, title, _ in changes):
            raise ValueError(f"keep a name under {self.CAPTION} letters")
        now = time.time()
        with self._db() as db:
            db.executemany("INSERT INTO extra_names (item, title, shelf, username, created_at)"
                           " VALUES (?, ?, ?, ?, ?)",
                           [(item, title, row or "", username, now) for item, title, row in changes])

    # ---- discs and requested titles (homevideo.site.discs) -------------------

    DISC_FIELDS = ("kind", "what", "title", "year", "number", "season", "disc", "format",
                   "place", "about", "note", "state")

    def discs(self) -> list[dict]:
        """Every disc in its order; ``picture``: whether it has one."""
        return [dict(r) for r in self._db().execute(
            f"SELECT id, {', '.join(self.DISC_FIELDS)}, picture IS NOT NULL AS picture"
            " FROM discs WHERE deleted_at IS NULL ORDER BY pos, id")]

    def add_discs(self, rows: list[dict], username: str, first: bool = False) -> None:
        """More discs, after the others, all or none. ``first``: only when there are none."""
        now = time.time()
        fields = (*self.DISC_FIELDS, "picture")
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if first and db.execute("SELECT 1 FROM discs WHERE deleted_at IS NULL").fetchone():
                raise ValueError("there are discs on the site already")
            pos = db.execute("SELECT COALESCE(MAX(pos), 0) FROM discs").fetchone()[0]
            db.executemany(
                f"INSERT INTO discs (pos, {', '.join(fields)}, username, updated_at)"
                f" VALUES ({', '.join('?' * (len(fields) + 3))})",
                [(pos + n, *(r.get(f) for f in fields), username, now) for n, r in enumerate(rows, 1)])

    def change_disc(self, disc_id: int, changes: dict | None, username: str) -> bool:
        """Change these fields of a disc (None: take it off the list). False: no such disc."""
        fields = changes if changes is not None else {"deleted_at": time.time()}
        if not set(fields) <= {*self.DISC_FIELDS, "deleted_at"}:
            raise ValueError("no such field")
        sets = {**fields, "username": username, "updated_at": time.time()}
        with self._db() as db:
            return db.execute(f"UPDATE discs SET {', '.join(f'{f} = ?' for f in sets)}"
                              " WHERE id = ? AND deleted_at IS NULL", (*sets.values(), disc_id)).rowcount > 0

    def disc_picture(self, disc_id: int) -> bytes | None:
        row = self._db().execute("SELECT picture FROM discs WHERE id = ? AND deleted_at IS NULL",
                                 (disc_id,)).fetchone()
        return row and row["picture"]

    def title_requests(self, db=None) -> list[dict]:
        """Every request, oldest first; ``people``: the logins that asked, the first one first."""
        db = db or self._db()
        people: dict[int, list[str]] = {}
        for r in db.execute("SELECT request_id, username FROM title_request_people ORDER BY created_at, rowid"):
            people.setdefault(r["request_id"], []).append(r["username"])
        return [dict(r) | {"people": people.get(r["id"], [])} for r in db.execute(
            "SELECT id, kind, title, year, number, note, poster IS NOT NULL AS poster, outcome, answer,"
            " created_at FROM title_requests WHERE deleted_at IS NULL ORDER BY id")]

    def ask_title(self, row: dict, username: str, find) -> int:
        """Keep that ``username`` would like this title. ``find(requests)`` answers the one
        that asks for it already, which they then join, or None for a new one."""
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")  # (two people asking at once: one request)
            there = find(self.title_requests(db))
            rid = there["id"] if there else db.execute(
                "INSERT INTO title_requests (kind, title, year, number, note, poster, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?, ?)",
                (*(row.get(f) for f in ("kind", "title", "year", "number")), row.get("note") or "",
                 row.get("poster"), now)).lastrowid
            db.execute("INSERT OR IGNORE INTO title_request_people VALUES (?, ?, ?)", (rid, username, now))
        return rid

    def join_request(self, request_id: int, username: str, on: bool) -> bool:
        """Ask for it too, or not any more (one nobody asks for goes). False: no such request."""
        now = time.time()
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            if not db.execute("SELECT 1 FROM title_requests WHERE id = ? AND deleted_at IS NULL",
                              (request_id,)).fetchone():
                return False
            if on:
                db.execute("INSERT OR IGNORE INTO title_request_people VALUES (?, ?, ?)",
                           (request_id, username, now))
            else:
                db.execute("DELETE FROM title_request_people WHERE request_id = ? AND username = ?",
                           (request_id, username))
                db.execute("UPDATE title_requests SET deleted_at = ? WHERE id = ? AND NOT EXISTS"
                           " (SELECT 1 FROM title_request_people WHERE request_id = ?)",
                           (now, request_id, request_id))
        return True

    def close_request(self, request_id: int, outcome: str | None, answer: str, username: str) -> bool:
        """An admin's word on a request (``outcome`` None: open again)."""
        with self._db() as db:
            return db.execute("UPDATE title_requests SET outcome = ?, answer = ?, closed_by = ?, closed_at = ?"
                              " WHERE id = ? AND deleted_at IS NULL",
                              (outcome, answer, outcome and username, outcome and time.time(), request_id)).rowcount > 0

    def drop_request(self, request_id: int) -> bool:
        with self._db() as db:
            return db.execute("UPDATE title_requests SET deleted_at = ? WHERE id = ? AND deleted_at IS NULL",
                              (time.time(), request_id)).rowcount > 0

    def request_poster(self, request_id: int) -> bytes | None:
        row = self._db().execute("SELECT poster FROM title_requests WHERE id = ? AND deleted_at IS NULL",
                                 (request_id,)).fetchone()
        return row and row["poster"]

    def new_requests(self, username: str) -> int:
        """How many open requests by others came in since this admin last looked."""
        return self._db().execute(
            "SELECT COUNT(*) FROM title_requests r WHERE deleted_at IS NULL AND outcome IS NULL AND created_at > ?"
            " AND EXISTS (SELECT 1 FROM title_request_people p WHERE p.request_id = r.id AND p.username != ?)",
            (float(self.setting(f"requests_seen:{username}") or 0), username)).fetchone()[0]

    def photo_highlights(self) -> dict[int, bool]:
        """media id -> True (show in Highlights) / False (keep out), for every photo
        an admin chose. Kept in memory until the next change, like visibility."""
        cached = getattr(self, "_highlights", None)
        if cached is not None:
            return cached
        gen = getattr(self, "_highlights_gen", 0)
        out = {r["media_id"]: bool(r["highlight"]) for r in
               self._db().execute("SELECT media_id, highlight FROM photo_highlight")}
        with self._visibility_lock:
            if getattr(self, "_highlights_gen", 0) == gen:
                self._highlights = out
        return out

    def set_photo_highlight(self, media_ids: list[int], highlight: bool | None,
                            username: str) -> None:
        """Show (True) or keep out (False) these photos from Highlights; None = back
        to the classifier's. Every change is kept in photo_highlight_history."""
        now = time.time()
        with self._db() as db:
            for mid in media_ids:
                if highlight is None:
                    db.execute("DELETE FROM photo_highlight WHERE media_id = ?", (mid,))
                else:
                    db.execute("INSERT INTO photo_highlight (media_id, highlight, username, created_at)"
                               " VALUES (?, ?, ?, ?) ON CONFLICT(media_id) DO UPDATE SET"
                               " highlight = excluded.highlight, username = excluded.username,"
                               " created_at = excluded.created_at",
                               (mid, int(highlight), username, now))
                db.execute("INSERT INTO photo_highlight_history (media_id, highlight, username, created_at)"
                           " VALUES (?, ?, ?, ?)",
                           (mid, None if highlight is None else int(highlight), username, now))
        with self._visibility_lock:
            self._highlights_gen = getattr(self, "_highlights_gen", 0) + 1
            self._highlights = None

    def setting(self, key: str, default: str | None = None) -> str | None:
        row = self._db().execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set_setting(self, key: str, value: str | None) -> None:
        with self._db() as db:
            if value is None:
                db.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                db.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key)"
                           " DO UPDATE SET value = excluded.value", (key, value))

    # ---- family items (documents and later other kinds) ---------------------

    def add_item(self, kind: str, title: str, files: list[dict], username: str, *,
                 date=None, approximate=False, place=None, source=None, notes=None,
                 people=()) -> int:
        """A new item with its files ({path, mime, bytes, sha256}); returns its id."""
        if kind not in ITEM_KINDS:
            raise ValueError(f"kind must be one of {', '.join(ITEM_KINDS)}")
        title = " ".join(str(title or "").split())[:300]
        if not title:
            raise ValueError("an item needs a title")
        if not files:
            raise ValueError("an item needs at least one file")
        date = check_item_date(date)
        now = time.time()
        with self._db() as db:
            return self._put_item(db, kind, title, files, username, now, date, approximate,
                                  place, source, notes, people)

    @staticmethod
    def _put_item(db, kind, title, files, username, now, date=None, approximate=False,
                  place=None, source=None, notes=None, people=()) -> int:
        item_id = db.execute(
            "INSERT INTO item (kind, title, date, approximate, place, source, notes,"
            " username, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (kind, title, date, int(bool(approximate)), place, source, notes, username,
             now)).lastrowid
        for n, f in enumerate(files):
            db.execute("INSERT INTO item_file (item_id, n, path, mime, bytes, sha256)"
                       " VALUES (?, ?, ?, ?, ?, ?)",
                       (item_id, n, str(f["path"]), f["mime"], f.get("bytes"),
                        f.get("sha256")))
        for name in dict.fromkeys(" ".join(p.split()) for p in people if p and p.strip()):
            db.execute("INSERT OR IGNORE INTO item_person (item_id, name, name_key)"
                       " VALUES (?, ?, ?)", (item_id, name, name_key(name)))
        return item_id

    def items(self, item_id: int | None = None) -> list[dict]:
        """Every item with its files and people, oldest date first (undated last);
        with ``item_id`` only that one (a page of documents asks for a hundred
        pictures at once, each of which needs its own item and no other).
        ``people`` are the names as written; ``people_ids`` beside them says who
        each is (as `current_edits` gives it; left out when no name is a known
        person's)."""
        db = self._db()

        def rows(table: str, order: str, column: str = "item_id"):
            only = "" if item_id is None else f" WHERE {column} = ?"
            return db.execute(f"SELECT * FROM {table}{only}{order}", () if item_id is None else (item_id,))
        files: dict[int, list] = {}
        for r in rows("item_file", " ORDER BY item_id, n"):
            files.setdefault(r["item_id"], []).append(
                {"n": r["n"], "path": r["path"], "mime": r["mime"], "bytes": r["bytes"],
                 "sha256": r["sha256"]})
        people: dict[int, list] = {}
        whose: dict[int, list] = {}
        for r in rows("item_person", " ORDER BY rowid"):
            people.setdefault(r["item_id"], []).append(r["name"])
            whose.setdefault(r["item_id"], []).append(r["person_id"])
        articles = {r["item_id"]: r["data"] for r in rows("article", "")}
        scans = {r["item_id"]: r["of_id"] for r in rows("second_scan", "")}
        out = []
        for r in rows("item", " ORDER BY date IS NULL, date, id", "id"):
            out.append({**{k: r[k] for k in ("id", "kind", "title", "date", "place", "source",
                                             "notes", "username", "created_at")},
                        "approximate": bool(r["approximate"]),
                        "key": item_key(r["kind"], r["id"]),
                        "files": files.get(r["id"], []), "people": people.get(r["id"], [])})
            ids = aligned_ids(whose.get(r["id"]), len(out[-1]["people"]))
            if ids is not None:
                out[-1]["people_ids"] = ids
            if r["id"] in articles:
                out[-1]["article"] = json.loads(articles[r["id"]])
            if r["id"] in scans:
                out[-1]["scan_of"] = scans[r["id"]]
        return out

    def item(self, item_id: int) -> dict | None:
        return next(iter(self.items(item_id)), None)

    def item_by_sha(self, sha256: str) -> int | None:
        row = self._db().execute("SELECT item_id FROM item_file WHERE sha256 = ?",
                                 (sha256,)).fetchone()
        return row["item_id"] if row else None

    def put_item_file(self, item_id: int, f: dict) -> None:
        """One more file of an item, after the ones it has (or, when it has the one at
        that path already, what is in it now)."""
        with self._db() as db:
            now = (f["mime"], f.get("bytes"), f.get("sha256"), item_id, str(f["path"]))
            if not db.execute("UPDATE item_file SET mime = ?, bytes = ?, sha256 = ?"
                              " WHERE item_id = ? AND path = ?", now).rowcount:
                db.execute("INSERT INTO item_file (mime, bytes, sha256, item_id, path, n) VALUES (?, ?, ?, ?, ?,"
                           " (SELECT COALESCE(MAX(n) + 1, 0) FROM item_file WHERE item_id = ?))",
                           (*now, item_id))

    def set_article(self, item_id: int, article: dict) -> None:
        """Say that a document is an article, and what is known about it (`articles.checked`)."""
        with self._db() as db:
            db.execute("INSERT INTO article (item_id, data) VALUES (?, ?) ON CONFLICT(item_id)"
                       " DO UPDATE SET data = excluded.data",
                       (item_id, json.dumps(article, ensure_ascii=False, sort_keys=True)))

    def add_name_change(self, old: str, new: str, username: str) -> None:
        """Remember that ``old`` was renamed ``new`` (see the ``name_changes`` table).
        Kept for good, also when the rename is taken back: what was written in
        between still says the other name."""
        with self._db() as db:
            db.execute("INSERT INTO name_changes (old_name, new_name, username, created_at)"
                       " VALUES (?, ?, ?, ?)", (old, new, username, time.time()))

    def name_changes(self) -> list[tuple[str, str]]:
        """Every (old, new) of the renames kept by ``add_name_change``."""
        return [(r[0], r[1]) for r in self._db().execute(
            "SELECT DISTINCT old_name, new_name FROM name_changes")]

    def set_item_people(self, item_id: int, people: list[str], ids=None) -> None:
        """An item's People: the names, and who each is (``ids``, as `items` gives
        ``people_ids``)."""
        with self._db() as db:
            self._put_item_people(db, item_id, people, ids)

    @staticmethod
    def _put_item_people(db, item_id: int, people: list[str], ids=None) -> None:
        ids = aligned_ids(ids, len(people)) or [None] * len(people)
        db.execute("DELETE FROM item_person WHERE item_id = ?", (item_id,))
        for name, person in zip(people, ids):
            name = " ".join(name.split())[:200]
            if name:
                db.execute("INSERT OR IGNORE INTO item_person (item_id, name, name_key, person_id)"
                           " VALUES (?, ?, ?, ?)", (item_id, name, name_key(name), person))

    def update_item(self, item_id: int, changes: dict, username: str) -> dict:
        """Change an item's details (ITEM_FIELDS), its people (a list of names;
        ``people_ids`` beside it: who each is, as `items` gives it) and/or which
        document it is another scan of (``scan_of``: an item id, None for none)."""
        if self.item(item_id) is None:
            raise KeyError(item_id)
        sets, args = [], []
        for k, v in changes.items():
            if k in ("people", "people_ids"):  # (who the names are goes with them)
                continue
            if k == "scan_of":
                self._check_scan_of(item_id, v)
                continue
            if k not in ITEM_FIELDS:
                raise ValueError(f"can't change {k}")
            if k == "title":
                v = " ".join(str(v or "").split())[:300]
                if not v:
                    raise ValueError("an item needs a title")
            elif k == "date":
                v = check_item_date(v)
            elif k == "approximate":
                v = int(bool(v))
            else:
                v = (str(v).strip()[:4000] or None) if v is not None else None
            sets.append(f"{k} = ?")
            args.append(v)
        with self._db() as db:
            if sets:
                db.execute(f"UPDATE item SET {', '.join(sets)}, updated_at = ? WHERE id = ?",
                           (*args, time.time(), item_id))
            if "people" in changes:
                people = changes["people"]
                if not isinstance(people, list) or not all(isinstance(p, str) for p in people):
                    raise ValueError("people must be a list of names")
                self._put_item_people(db, item_id, people, changes.get("people_ids"))
            if "scan_of" in changes:
                db.execute("DELETE FROM second_scan WHERE item_id = ?", (item_id,))
                if changes["scan_of"] is not None:
                    db.execute("INSERT INTO second_scan (item_id, of_id) VALUES (?, ?)",
                               (item_id, changes["scan_of"]))
        return self.item(item_id)

    def _check_scan_of(self, item_id: int, of_id) -> None:
        """A second scan is of a document that is there and is no second scan itself
        (and has none that would then hang under a scan)."""
        if of_id is None:
            return
        if type(of_id) is not int or of_id == item_id or self.item(of_id) is None:
            raise ValueError("scan_of must be the id of another document")
        if self._db().execute("SELECT 1 FROM second_scan WHERE item_id = ? OR of_id = ?",
                              (of_id, item_id)).fetchone():
            raise ValueError("a second scan can't have scans of its own")

    # ---- Help label marks ----------------------------------------------------

    LABEL_MARKS = ("nobody", "skip")

    def set_label_marks(self, scene_ids: list[str], kind: str, username: str, on: bool) -> None:
        """Mark (or unmark) videos. Taking "nobody" off takes it off for everyone: it is
        one shared answer, whoever gave it."""
        if kind not in self.LABEL_MARKS:
            raise ValueError("kind must be nobody or skip")
        with self._db() as db:
            for sid in scene_ids:
                if on:
                    db.execute("INSERT OR IGNORE INTO label_marks (scene_id, kind, username,"
                               " created_at) VALUES (?, ?, ?, ?)",
                               (sid, kind, username, time.time()))
                elif kind == "nobody":
                    db.execute("DELETE FROM label_marks WHERE scene_id = ? AND kind = 'nobody'",
                               (sid,))
                else:
                    db.execute("DELETE FROM label_marks WHERE scene_id = ? AND kind = ?"
                               " AND username = ?", (sid, kind, username))

    def clear_skips(self, username: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM label_marks WHERE kind = 'skip' AND username = ?",
                       (username,))

    def label_marks(self, username: str) -> dict[str, list[str]]:
        """{"nobody": videos anyone marked, "skipped": videos this login skipped}."""
        db = self._db()
        nobody = [r[0] for r in db.execute(
            "SELECT DISTINCT scene_id FROM label_marks WHERE kind = 'nobody' ORDER BY scene_id")]
        skipped = [r[0] for r in db.execute(
            "SELECT scene_id FROM label_marks WHERE kind = 'skip' AND username = ?"
            " ORDER BY scene_id", (username,))]
        return {"nobody": nobody, "skipped": skipped}

    # ---- watch progress ------------------------------------------------------

    def set_progress(self, username: str, item: str, position: float, duration: float,
                     at: float | None = None) -> bool:
        """Where a login stopped. ``at`` is when that was (seconds since 1970), for
        a position kept on a device while it was offline and sent later: it is
        kept only if nothing newer is stored, so it never undoes a position saved
        since on another device. Returns whether it was kept."""
        if not item or len(item) > 200:
            raise ValueError("item must be 1-200 characters")
        position, duration = float(position), float(duration)
        if not (0 <= position <= 10 * 86400 and 0 < duration <= 10 * 86400):
            raise ValueError("position and duration must be seconds")
        now = time.time()
        when = now if at is None else min(float(at), now)
        if not when > 0:
            raise ValueError("at must be seconds since 1970")
        with self._db() as db:
            cur = db.execute("INSERT INTO progress (username, item, position, duration, updated_at)"
                             " VALUES (?, ?, ?, ?, ?) ON CONFLICT(username, item) DO UPDATE SET"
                             " position = excluded.position, duration = excluded.duration,"
                             " updated_at = excluded.updated_at"
                             " WHERE excluded.updated_at >= progress.updated_at",
                             (username, item, min(position, duration), duration, when))
            return cur.rowcount > 0

    def progress(self, username: str) -> dict[str, dict]:
        """Every item this login has started: {item: {position, duration, updated_at, watched}}."""
        rows = self._db().execute("SELECT item, position, duration, updated_at FROM progress"
                                  " WHERE username = ?", (username,)).fetchall()
        return {r["item"]: {"position": r["position"], "duration": r["duration"],
                            "updated_at": r["updated_at"],
                            "watched": watched(r["position"], r["duration"])}
                for r in rows}

