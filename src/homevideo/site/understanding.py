"""One record of what has been read out of the library: ``understanding.db`` beside site.db.

Many tools look at the same videos, photos and documents: one listens, one looks, one
sorts, one reads a date off the tape. Each keeps its answers in its own way. ``gather``
brings them into one place, in one form, so that whatever comes next (search, titles,
finding what was never looked at) asks one record.

    python -m homevideo.site gather --config site.json [--speech DIR] [--looking DIR]
        [--only READER ...]

It copies what is on this computer already: nothing is sent anywhere, no video or photo is
opened, and neither site.db nor faces.db changes. (A PDF whose words the site has not read
yet is read once, as opening its page would.) Run it as often as you like: only what
changed is written again, and what is gone from the library goes. Deleting the file takes
all of it back; the next run makes it anew from what the tools kept.

Three tables:

* ``reading``: one tool's (``reader``) latest answer about one item. ``state``: done, nothing
  (it was read, and there is nothing in it), part (not finished) or failed; ``model`` and
  ``version``: what gave it; ``ran``: home or cloud, where the item was looked at; ``mark``:
  what it was made from, to see whether that changed; ``raw``: the whole answer, or
  ``source``: the file it is in.
* ``finding``: one thing a reading says: a ``kind`` and a ``value``, and where it holds.
  For a video from and to a second; for one off a tape also the second on the tape, which
  stays true when the tape is cut another way. For a document its file and page. ``sure``: how
  sure the tool was, in its own words or as a number.
* ``description``: a line and a few sentences about an item, one from each ``writer``.

Items are named as everywhere on the site (``scene:<tape>:<scene>``, ``photo:<id>``,
``doc:<id>``). Who may see an item is not in here: whoever reads the record asks the site.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

NAME = "understanding.db"
SCHEMA_VERSION = 1

# The Manage page's list: what each can be used on. "described" is no reader of its own: it
# counts the items that have a description, whoever wrote it ("sheets", for the tapes).
TAPE, CLIP, PHOTO, PAPER = "tape", "clip", "photo", "document"
READERS = {"described": (TAPE, CLIP, PHOTO, PAPER), "speech": (TAPE, CLIP), "looking": (TAPE, CLIP, PHOTO),
           "dates": (TAPE,), "sorting": (PHOTO,), "faces": (CLIP, PHOTO), "text": (PAPER,)}
# Raised when what is taken from a reader's answers changes: they are all taken in again.
VERSIONS = {"speech": 1, "looking": 1, "sheets": 1, "dates": 1, "sorting": 1, "faces": 1, "text": 1}

# Dates somebody or something read off this very footage. (Not "manual", which a person said,
# nor "on-screen-inherited", carried over from the footage before it.)
READ_DATES = ("dv-timestamp", "on-screen", "on-screen-event", "on-screen-described")

SCHEMA = """
CREATE TABLE IF NOT EXISTS reading (
    id INTEGER PRIMARY KEY,
    item TEXT NOT NULL,
    reader TEXT NOT NULL,
    version INTEGER NOT NULL,
    model TEXT,
    ran TEXT NOT NULL,                       -- home | cloud
    state TEXT NOT NULL,                     -- done | nothing | part | failed
    mark TEXT NOT NULL,
    made_at REAL,                            -- when the tool answered, where that is known
    source TEXT,
    raw TEXT,                                -- JSON
    UNIQUE (item, reader)
);
CREATE TABLE IF NOT EXISTS finding (
    reading INTEGER NOT NULL REFERENCES reading(id) ON DELETE CASCADE,
    n INTEGER NOT NULL,
    kind TEXT NOT NULL,
    value TEXT NOT NULL,
    from_s REAL, to_s REAL,
    tape_from REAL, tape_to REAL,
    file INTEGER, page INTEGER,
    sure TEXT
);
CREATE INDEX IF NOT EXISTS finding_reading ON finding(reading, n);
CREATE TABLE IF NOT EXISTS description (
    item TEXT NOT NULL,
    writer TEXT NOT NULL,
    line TEXT NOT NULL,
    text TEXT NOT NULL,
    PRIMARY KEY (item, writer)
);
CREATE TABLE IF NOT EXISTS gathered (at REAL NOT NULL);
-- Deleted for good (an item's name is never used again): nothing is written about these.
CREATE TABLE IF NOT EXISTS forgotten (item TEXT PRIMARY KEY);
"""


def beside(site_db) -> Path:
    """Where the record of a site is kept."""
    return Path(site_db).parent / NAME


@contextmanager
def connect(path: Path, write: bool = False):
    """A connection of its own, closed at the end. Reading never makes the file."""
    if write:
        db = sqlite3.connect(path, timeout=30, isolation_level=None)
    else:
        db = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True, timeout=30)
    try:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        if write:
            db.execute("PRAGMA synchronous = NORMAL")  # (thousands of small changes in a run)
            made = db.execute("PRAGMA user_version").fetchone()[0]
            if made > SCHEMA_VERSION:
                raise ValueError(f"{path} was made by a newer version of this program")
            if made < SCHEMA_VERSION:
                db.execute("PRAGMA journal_mode = WAL")
                db.executescript(SCHEMA)
                db.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
        yield db
    finally:
        db.close()


@contextmanager
def _whole(db):
    """All of it or nothing. (Kept short: the site may be waiting to forget something.)"""
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def forget(path: Path, items) -> None:
    """Everything read out of these items goes with them, for good: a ``gather`` that began
    before, and still has them on its list, writes nothing about them either."""
    if not Path(path).is_file():
        return
    with connect(path, write=True) as db, _whole(db):
        for item in items:
            _drop(db, item)
            db.execute("INSERT OR IGNORE INTO forgotten VALUES (?)", (item,))


def _drop(db, item: str) -> None:
    for table in ("reading", "description"):
        db.execute(f"DELETE FROM {table} WHERE item = ?", (item,))


def coverage(path: Path) -> dict:
    """{"at": when last gathered, "readers": {reader: {item: state}}}."""
    readers: dict[str, dict[str, str]] = {r: {} for r in READERS}
    with connect(path) as db:
        for r in db.execute("SELECT reader, item, state FROM reading"):
            readers.setdefault(r["reader"], {})[r["item"]] = r["state"]
        for r in db.execute("SELECT DISTINCT item FROM description"):
            readers["described"][r["item"]] = "done"
        at = db.execute("SELECT MAX(at) FROM gathered").fetchone()[0]
    return {"at": at, "readers": readers}


# ---- bringing in what the tools kept -------------------------------------------------

def _mark(*what) -> str:
    return hashlib.sha256(json.dumps(what, sort_keys=True, default=str).encode()).hexdigest()[:24]


def text_mark(files: list[dict]) -> str:
    """The mark of what was read from these files of a document."""
    return _mark(VERSIONS["text"], [[f["n"], f["sha256"] or f["path"]] for f in files])


def _stat(path: Path):
    try:
        return path.stat()
    except OSError:
        return None


def _read_json(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):  # (half written: next time)
        return None
    return data if isinstance(data, dict) else None


def _line(value) -> str:
    return " ".join(str(value or "").split())


class Gather:
    """One run. ``scenes``: the site's tape videos (``Library.scenes``); ``photos``: the
    faces.db ids there are; ``docs``: the documents in site.db. None: not known this time,
    and nothing of that kind is added or taken away."""

    def __init__(self, path: Path, *, scenes: dict[str, dict] | None = None, photos: set[int] | None = None,
                 docs: list[dict] | None = None):
        self.path = Path(path)
        self.scenes = {f"scene:{sid}": s for sid, s in (scenes or {}).items() if not s.get("blank")}
        self.tapes = {s["tape"] for s in (scenes or {}).values()}
        self.photos = photos
        self.docs = None if docs is None else {d["key"]: d for d in docs if d["files"]}
        self.written = {"new or changed": 0, "unchanged": 0, "gone": 0}

    def there(self, item: str) -> bool | None:
        """Whether the library has this item; None when that can't be told now (its tape's
        folder is not there, say)."""
        kind, _, rest = item.partition(":")
        if kind == "scene":
            return True if item in self.scenes else False if rest.rpartition(":")[0] in self.tapes else None
        if kind == "photo":
            return None if self.photos is None else rest.isdigit() and int(rest) in self.photos
        if kind == "doc":
            return None if self.docs is None else item in self.docs
        return None

    def _put(self, db, item: str, reader: str, mark: str, *, state: str, ran: str = "home", model=None,
             made_at=None, source=None, raw=None, findings=(), described=None) -> None:
        """One answer in place of the last one, with the (line, text) it describes the item
        by when it is one that does."""
        with _whole(db):
            if db.execute("SELECT 1 FROM forgotten WHERE item = ?", (item,)).fetchone():
                return  # (deleted for good since this run began)
            db.execute("DELETE FROM reading WHERE item = ? AND reader = ?", (item, reader))
            new = db.execute(
                "INSERT INTO reading (item, reader, version, model, ran, state, mark, made_at, source, raw)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (item, reader, VERSIONS[reader], model, ran, state, mark, made_at,
                 None if source is None else str(source),
                 None if raw is None else json.dumps(raw, ensure_ascii=False))).lastrowid
            db.executemany(
                "INSERT INTO finding (reading, n, kind, value, from_s, to_s, tape_from, tape_to, file, page, sure)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(new, n, f["kind"], f["value"], *(f.get(k) for k in (
                    "from_s", "to_s", "tape_from", "tape_to", "file", "page", "sure")))
                 for n, f in enumerate(findings)])
            db.execute("DELETE FROM description WHERE item = ? AND writer = ?", (item, reader))
            if described and any(described):
                db.execute("INSERT INTO description (item, writer, line, text) VALUES (?, ?, ?, ?)",
                           (item, reader, *described))
        self.written["new or changed"] += 1

    def _had(self, db, reader: str, key: str = "item") -> dict[str, tuple[str, str]]:
        return {r[key]: (r["item"], r["mark"]) for r in db.execute(
            "SELECT item, mark, source FROM reading WHERE reader = ?", (reader,))}

    def _same(self, had: tuple[str, str] | None, mark: str) -> bool:
        if had is None or had[1] != mark:
            return False
        self.written["unchanged"] += 1
        return True

    # ---- what each tool kept ------------------------------------------------------

    def _files(self, db, reader: str, paths, take, beside_it=None) -> None:
        """Answers kept as one file for each item: opened only when they changed (or the
        file ``beside_it(path)`` did). ``take(data, item, path)`` gives what ``_put`` needs."""
        had = self._had(db, reader, "source")
        for path in paths:
            st = _stat(path)
            if st is None:
                continue
            other = beside_it and _stat(beside_it(path))
            stamp = [[s.st_size, s.st_mtime_ns] for s in (st, other) if s]
            made = lambda item: _mark(VERSIONS[reader], stamp, self._pieces(item))  # noqa: E731
            before = had.get(str(path))
            if before and self.there(before[0]) and self._same(before, made(before[0])):
                continue
            data = _read_json(path)
            item = data and (data.get("item") or (data.get("homevideo") or {}).get("item"))
            if not isinstance(item, str) or not self.there(item):
                continue
            self._put(db, item, reader, made(item), source=path, **{"made_at": st.st_mtime, **take(data, item, path)})

    def _pieces(self, item: str) -> list:
        """Where the clips of a tape video are on its tape: [[start, seconds], ...]."""
        return (self.scenes.get(item) or {}).get("_on_tape") or []

    def _timed(self, item: str, length: float | None, findings: list[dict]) -> list[dict]:
        """The findings with their place on the tape, unless the video was another length
        when it was read: then nobody can say where on the tape they are."""
        from .app.recuts import padding, to_tape
        pieces = self._pieces(item)
        off = abs((length or 0) - sum(n for _, n in pieces))
        if not pieces or not length or off >= max(1.0, 0.5 * len(pieces)):
            return findings
        pad = padding(pieces, length)
        place = lambda t: None if t is None else round(to_tape(pieces, t, pad), 2)  # noqa: E731
        return [{**f, "tape_from": place(f.get("from_s")), "tape_to": place(f.get("to_s"))} for f in findings]

    def speech(self, db, work: Path) -> None:
        """What ``homevideo.transcribe`` wrote down (WORK, or its ``text`` folder)."""
        from ..transcribe import clean_segments, segment_rows
        folder = work / "text" if (work / "text").is_dir() else work

        def take(data, item, _):
            stamp = data.get("homevideo")
            if not stamp:  # (<key>.none: a video without sound)
                return {"state": "nothing", "raw": {"why": data.get("why")}}
            rows = [{"kind": "said", "value": r["text"], "from_s": r["at"], "to_s": r["end"]}
                    for r in clean_segments(segment_rows(data))]
            return {"state": "done" if rows else "nothing", "model": stamp.get("model"),
                    "findings": self._timed(item, stamp.get("seconds"), rows)}
        paths = [p for p in sorted(folder.glob("*.json")) if not p.name.endswith(".part.json")]
        self._files(db, "speech", paths + sorted(folder.glob("*.none")), take)

    def looking(self, db, work: Path) -> None:
        """What a model said about each moment of a video (``homevideo.describe``'s WORK).
        Answers about pictures that were made again since, because the video changed, say
        nothing about the video there is now: kept, but nothing is taken from them."""
        from ..describe import same_video
        sheet_of = lambda path: work / "sheets" / path.stem / "moments.json"  # noqa: E731

        def take(data, item, path):
            sheet = _read_json(sheet_of(path))
            if sheet and not same_video(data, sheet):
                return {"state": "part", "ran": "cloud", "raw": data}
            moments = [m for _, m in sorted((data.get("moments") or {}).items(), key=lambda kv: int(kv[0]))]
            good = [m for m in moments if not m.get("failed")]
            found = [{"kind": kind, "value": value, "from_s": m["at"], "to_s": m["end"], "sure": m.get("sure") or None}
                     for m in good for kind, value in self._seen(m)]
            wanted = len(data.get("cuts") or moments)
            state = ("part" if good and len(good) < wanted else "failed" if not good
                     else "done" if found else "nothing")
            last = good[-1] if good else {}
            return {"state": state, "ran": "cloud", "model": last.get("model"), "raw": data,
                    "findings": self._timed(item, moments[-1]["end"] if moments else None, found)}
        self._files(db, "looking", sorted((work / "seen").glob("*.json")), take, sheet_of)

    @staticmethod
    def _seen(m: dict) -> list[tuple[str, str]]:
        """(kind, value) of one moment, in the order they are read. Who someone is to
        someone else is a guess: words that say so are left out, as in the words file."""
        from ..describe import RELATED
        one = [("moment", m.get("text")), ("place", m.get("place")), ("setting", m.get("where")),
               ("occasion", m.get("occasion")), ("writing", m.get("writing"))]
        many = [(kind, v) for kind, key in (("action", "actions"), ("look", "people"), ("thing", "things"),
                                            ("word", "words")) for v in m.get(key) or []
                if not RELATED.search(str(v))]
        return [(kind, _line(v)) for kind, v in one + many if _line(v)]

    def tapes_told(self, db) -> None:
        """What the tapes' own files say of each video: what it shows (told from sheets of
        stills, ``scripts/describe_tapes.py``) and the date read off the tape. (A date that is
        an estimate or a guess was worked out, not read: it is left out.)"""
        sheets, dates = self._had(db, "sheets"), self._had(db, "dates")
        for item, s in self.scenes.items():
            told = {k: s.get(k) for k in ("title", "description", "setting", "location", "occasions", "activities")}
            if told["title"] == f"Tape {s['tape']} scene {s['scene']}":  # (nobody told it)
                told["title"] = ""
            mark = _mark(VERSIONS["sheets"], told)
            if not self._same(sheets.get(item), mark):
                found = [{"kind": kind, "value": v} for kind, v in (
                    ("title", told["title"]), ("setting", told["setting"]), ("place", told["location"]),
                    *(("occasion", o) for o in told["occasions"] or ()),
                    *(("action", a) for a in told["activities"] or ())) if v]
                self._put(db, item, "sheets", mark, state="done" if found or told["description"] else "nothing",
                          ran="cloud", raw=told, findings=found, described=(told["title"] or "", told["description"] or ""))
            read = {k: s.get(k) for k in ("date", "date_precision", "date_source")}
            read = read if read["date_source"] in READ_DATES else {}
            mark = _mark(VERSIONS["dates"], read)
            if not self._same(dates.get(item), mark):
                self._put(db, item, "dates", mark, state="done" if read else "nothing", raw=read or None,
                          findings=[{"kind": "date", "value": read["date"], "sure": read["date_source"]}]
                          if read else ())

    def sorting(self, db, classes: Path) -> None:
        """How ``homevideo faces sort-photos`` sorted the photos."""
        data = _read_json(classes)
        if not data or self.photos is None:
            return
        had = self._had(db, "sorting")
        sorted_now = set()
        for key, said in data.items():
            item = f"photo:{key}"
            if not key.isdigit() or not isinstance(said, dict) or not said.get("cat") or not self.there(item):
                continue
            sorted_now.add(item)
            mark = _mark(VERSIONS["sorting"], said)
            if self._same(had.get(item), mark):
                continue
            found = [{"kind": "sort", "value": said["cat"], "sure": said.get("why") or None}]
            if said.get("group") and not said.get("best", True):
                found.append({"kind": "same as", "value": f"photo:{said['group']}"})
            self._put(db, item, "sorting", mark, state="done", raw=said, findings=found)
        with _whole(db):
            db.executemany("DELETE FROM reading WHERE item = ? AND reader = 'sorting'",
                           [(i,) for i in had if i not in sorted_now])

    def faces(self, db, rows) -> None:
        """Whether faces were looked for in the photos and phone videos, and how many there
        are (never whose: faces.db says that, and only to those it may). ``rows``:
        `faces_found`."""
        had, known = self._had(db, "faces"), set()
        for mid, state, count, at in rows:
            item = f"photo:{mid}"
            if not self.there(item):
                continue
            known.add(item)
            mark = _mark(VERSIONS["faces"], state, count)
            if not self._same(had.get(item), mark):
                self._put(db, item, "faces", mark, state=state, made_at=at,
                          findings=[{"kind": "faces", "value": str(count)}] if count else ())
        with _whole(db):  # (one put back to be looked at again)
            db.executemany("DELETE FROM reading WHERE item = ? AND reader = 'faces'",
                           [(i,) for i in had if i not in known and self.there(i)])

    def text(self, db, items) -> None:
        """The typed words of the documents, page by page (``site.items.Items``). A scan
        without any is "nothing": its words are still to be read off the picture."""
        from .items import TEXT_MIMES
        had = self._had(db, "text")
        for item, doc in (self.docs or {}).items():
            mark = text_mark(doc["files"])
            if self._same(had.get(item), mark):
                continue
            found, away = [], False
            for f in doc["files"]:
                if f["mime"] not in TEXT_MIMES:
                    continue
                words = items.text(doc, f["n"])
                if words is None or not items.text_cached(f).is_file():
                    away = True  # its disk is away, or nothing here reads PDFs
                    break
                found += [{"kind": "text", "value": page, "file": f["n"], "page": n}
                          for n, page in pages(words)]
            if not away:
                self._put(db, item, "text", mark, state="done" if found else "nothing", findings=found)

    def finish(self, db) -> None:
        """What the library no longer has goes from the record too, and when this was is noted."""
        items = {r[0] for t in ("reading", "description") for r in db.execute(f"SELECT DISTINCT item FROM {t}")}
        gone = [i for i in items if self.there(i) is False]
        with _whole(db):
            for item in gone:
                _drop(db, item)
            db.execute("DELETE FROM gathered")
            db.execute("INSERT INTO gathered VALUES (?)", (time.time(),))
        self.written["gone"] = len(gone)


PAGE = re.compile(r"\[(?:page|p\.|página|pagina|seite)\s*(\d{1,4})\]", re.I)


def pages(words: str) -> list[tuple[int | None, str]]:
    """The text of a document by its "[page 2]" marks: [(page, text)], None for what
    stands before the first one (all of it, in a text without marks)."""
    parts = PAGE.split(words)
    found = [(None, parts[0]), *((int(n), text) for n, text in zip(parts[1::2], parts[2::2]))]
    return [(n, text.strip()) for n, text in found if text.strip()]


def faces_found(db) -> list[tuple[int, str, int, float | None]]:
    """(photo, state, how many faces, when) from faces.db, for each photo and video that faces
    were looked for in. What is nobody's own is only in there once they were; for what somebody
    added `homevideo.site.newfaces` notes it."""
    looked = {}
    if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'face_look'").fetchone():
        looked = {r["media_id"]: r for r in db.execute("SELECT * FROM face_look")}
    out = []
    for r in db.execute("""SELECT m.id, m.library LIKE 'Added by %' AS added,
                                  (SELECT COUNT(*) FROM face f WHERE f.media_id = m.id AND f.deleted_at IS NULL) AS n
                           FROM media m WHERE m.hidden = 0"""):
        look = looked.get(r["id"])
        if look is not None and not look["done"] and look["error"]:
            out.append((r["id"], "failed", 0, look["at"]))
        elif look["done"] and look["tries"] if look is not None else not r["added"]:
            out.append((r["id"], "done" if r["n"] else "nothing", r["n"], look and look["at"]))
    return out


def gather(serve_args, *, speech: Path | None = None, looking: Path | None = None, only=()) -> dict:
    """Bring everything in, for the site these ``serve`` options describe; returns how many
    answers were written, were the same, and are gone."""
    from ..faces.store import FaceStore
    from .items import Items
    from .library import Library
    from .store import Store

    record = beside(serve_args.db)
    with connect(record, write=True):  # (There before the library is read: from here on
        pass  # what is deleted for good is noted in it.)
    library = Library(serve_args.out_root, serve_args.media_root, serve_args.exclude_tape)
    library.refresh()
    photos, faces = None, []
    if serve_args.faces:
        with FaceStore(serve_args.faces, read_only=True).connect() as db:
            photos = {r[0] for r in db.execute("SELECT id FROM media WHERE hidden = 0")}
            faces = faces_found(db)
    items = None
    roots = [*serve_args.items_root, *([serve_args.family_root] if serve_args.family_root else [])]
    if roots:
        store = Store(serve_args.db)
        items = Items(store, roots, serve_args.photo_cache or serve_args.db.parent / "photo-cache")
    run = Gather(record, scenes=library.scenes, photos=photos,
                 docs=store.items() if items else None)
    want = lambda reader: not only or reader in only  # noqa: E731
    with connect(run.path, write=True) as db:
        if speech and want("speech"):
            run.speech(db, speech.expanduser().absolute())
        if looking and want("looking"):
            run.looking(db, looking.expanduser().absolute())
        if want("sheets") or want("dates"):
            run.tapes_told(db)
        if serve_args.photo_classes and want("sorting"):
            run.sorting(db, serve_args.photo_classes)
        if serve_args.faces and want("faces"):
            run.faces(db, faces)
        if items and want("text"):
            run.text(db, items)
        run.finish(db)
    return run.written
