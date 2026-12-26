"""Move the site's folders without losing its databases' rows or its cache.

faces.db (``media.path``, ``media_version.path``, the ``meta`` rows
``add_photos:<batch>:<media id>``), site.db (``item_file.path``) and understanding.db beside
it (``reading.source``) store full paths, and the site's cache names each picture or copy after a hash of
the full path it was made from. So when a folder moves (a NAS share mounted at a
new place, the tape output folder moved), every stored path under it has to change
and every cached file has to be renamed to the name the new path gives it, or the
site would make all of them again.

``move_paths`` does both for a list of ``OLD=NEW`` prefixes, matched on whole path
parts (``/a/b`` covers ``/a/b`` and ``/a/b/...``, not ``/a/bc``):

1. it renames the cache files: pictures (thumb, large) and playback copies of
   every photo and video, the motion of Live Photos, and the pictures and words of
   documents; a file already at its new name is left alone;
2. it rewrites the stored paths, each database in one transaction, after checking
   that no new path is already taken; a version row naming a playback copy kept in
   the cache follows that file's new name (give the cache folder its own ``OLD=NEW``
   when it moved too);
3. it rewrites the same prefixes inside JSON files given with ``json_files``
   (any string value that is such a path), e.g. each tape's ``clips.json``.

Nothing moves on disk but the cache files: the folders themselves are moved (or the
shares mounted at their new places) by whoever runs this, with the site stopped.
Running it again with each pair turned round puts everything back. With
``dry_run`` it only counts.

Not covered: old pictures of a video that no note names (`Photos._covers`; made again
when asked), recipe pictures (keyed on the file's time too; made again), and
anything outside these databases and the JSON files named (pass add-photos
records with ``json_files``; a ``--folder-state`` file is tied to the database's path
and roots, so the next add-photos run lists every folder once and writes it anew).
Copies under a versions folder are found through their rows, which move; only with
several photo roots does a root's folder name appear in a NEW copy's place
(``Photos._root_name``).
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from pathlib import Path

from .photos import COPIES, PHOTO_SIZES, Photos, noted_covers
from .items import SIZES, Items
from .understanding import beside

# (table, column[, rows]) holding full paths; rows narrows to some rows of the table
FACES_COLUMNS = (("media", "path"), ("media_version", "path"),
                 # which file each add-photos run added (its undo compares id and path)
                 ("meta", "value", "key LIKE 'add\\_photos:%' ESCAPE '\\'"))
SITE_COLUMNS = (("item_file", "path"),)
RECORD_COLUMNS = (("reading", "source"),)  # understanding.db, beside site.db


def parse_moves(pairs: list[str]) -> list[tuple[str, str]]:
    """``OLD=NEW`` strings -> (old, new), both absolute, no trailing ``/``."""
    moves = []
    for pair in pairs:
        old, sep, new = pair.partition("=")
        if not sep:
            raise ValueError(f"{pair!r}: write OLD=NEW")
        old, new = old.rstrip("/"), new.rstrip("/")
        if not (old.startswith("/") and new.startswith("/")):
            raise ValueError(f"{pair!r}: both paths must be absolute")
        if old == new:
            raise ValueError(f"{pair!r}: nothing to move")
        moves.append((old, new))
    # Neither the old nor the new places may sit inside (or be) one another, so the
    # same pairs turned round always undo the move.
    for side, places in (("old", [o for o, _ in moves]), ("new", [n for _, n in moves])):
        for i, a in enumerate(places):
            for b in places[i + 1:]:
                if a == b:
                    raise ValueError(f"{a} is given twice as a {side} place")
                inner, outer = (b, a) if (b + "/").startswith(a + "/") else (a, b)
                if (inner + "/").startswith(outer + "/"):
                    raise ValueError(f"{side} place {inner} is inside {outer}: "
                                     "give one or the other")
    # Nor may a new place overlap an old one (be it, hold it or sit inside it): a path
    # moved onto a place that itself moves would be moved twice, or not at all.
    for old, _ in moves:
        for _, new in moves:
            if (old + "/").startswith(new + "/") or (new + "/").startswith(old + "/"):
                raise ValueError(f"new place {new} overlaps old place {old}: "
                                 "move in two steps")
    return moves


def moved(path: str | None, moves: list[tuple[str, str]]) -> str | None:
    """``path`` with its moved prefix replaced, or None when no move covers it."""
    if not path:
        return None
    for old, new in moves:
        if path == old:
            return new
        if path.startswith(old + "/"):
            return new + path[len(old):]
    return None


def _rename(old: Path, new: Path, counts: dict, dry_run: bool) -> None:
    if old == new or not old.exists():
        return
    if new.exists():
        counts["cache_kept"] += 1
        return
    counts["cache_renamed"] += 1
    counts["_renamed"][str(old)] = str(new)  # a version row may name the file
    if not dry_run:
        new.parent.mkdir(parents=True, exist_ok=True)
        os.replace(old, new)


class _ReadOnlyFaces:
    """What Photos needs from a FaceStore, read-only (no schema changes)."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def connect(self):
        db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        db.row_factory = sqlite3.Row
        return db

    def version(self):
        return None


def _rename_photo_cache(faces_db: Path, cache_dir: Path, moves, counts, dry_run) -> None:
    photos = Photos(_ReadOnlyFaces(faces_db), [Path(o) for o, _ in moves], cache_dir)
    for photo in photos._build().values():
        after = dict(photo, path=moved(photo["path"], moves))
        if photo.get("live"):
            after["live"] = moved(photo["live"], moves) or photo["live"]
        for size in PHOTO_SIZES:
            _rename(photos.cached(photo, size), photos.cached(after, size), counts, dry_run)
        if photo.get("clip"):
            # (Every frame that was its picture, and the note of which those were.)
            old, new = photos._covers(photo), photos._covers(after)
            for ms in set(noted_covers(old)) - {photo["cover_ms"]}:
                for size in PHOTO_SIZES:
                    _rename(photos.cached({**photo, "cover_ms": ms}, size),
                            photos.cached({**after, "cover_ms": ms}, size), counts, dry_run)
            _rename(old, new, counts, dry_run)
            for kind in COPIES:
                _rename(photos._cache_clip(photo, kind), photos._cache_clip(after, kind),
                        counts, dry_run)
        if photo.get("live") and after["live"] != photo["live"]:
            _rename(photos.live_cached(photo["live"]), photos.live_cached(after["live"]),
                    counts, dry_run)


def _rename_item_cache(site_db: Path, cache_dir: Path, moves, counts, dry_run) -> None:
    items = Items(None, [], cache_dir)
    db = sqlite3.connect(f"file:{site_db}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    try:
        rows = db.execute("SELECT path, sha256 FROM item_file").fetchall()
    except sqlite3.OperationalError:  # no documents table yet
        rows = []
    finally:
        db.close()
    for r in rows:
        new = moved(r["path"], moves)
        if new is None:
            continue
        f, g = {"path": r["path"], "sha256": r["sha256"]}, {"path": new, "sha256": r["sha256"]}
        for size in SIZES:
            _rename(items.picture_cached(f, size), items.picture_cached(g, size), counts, dry_run)
        _rename(items.text_cached(f), items.text_cached(g), counts, dry_run)
        _rename(items.pages_cached(f), items.pages_cached(g), counts, dry_run)  # (a folder)


def _rewrite_db(path: Path, columns, moves, counts: dict, name: str, dry_run: bool,
                renamed: dict | None = None) -> None:
    """Rewrite the paths under the moved prefixes; then a path naming a cached file
    that was renamed (a playback copy kept in the cache) takes the file's new name."""
    renamed = renamed or {}

    def after(p):
        new = moved(p, moves) or p
        new = renamed.get(new, new)
        return new if new != p else None

    back = [(new, old) for old, new in moves]
    db = sqlite3.connect(f"file:{path}?mode=rw", uri=True, timeout=30)
    try:
        db.execute("BEGIN IMMEDIATE")
        have = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, col, *where in columns:
            if table not in have:
                continue
            only = f" WHERE {where[0]}" if where else ""
            rows = db.execute(f"SELECT rowid, {col} FROM {table}{only}").fetchall()
            changes = [(after(p), rowid) for rowid, p in rows if after(p)]
            # A row already under a new place (and not moving) would be swept back with
            # the others by the reverse move, and a media path is UNIQUE: refuse both.
            there = [p for _, p in rows
                     if p and moved(p, moves) is None and moved(p, back) is not None]
            if there:
                raise ValueError(f"{name}: {len(there)} rows of {table} are already under a "
                                 f"new place, so the move could not be undone (first: "
                                 f"{there[0]})")
            counts[f"{name}.{table}.{col}"] = len(changes)
            db.executemany(f"UPDATE {table} SET {col} = ? WHERE rowid = ?", changes)
        if dry_run:
            db.rollback()
        else:
            db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        db.close()


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, list):
        for x in v:
            yield from _strings(x)
    elif isinstance(v, dict):
        for x in v.values():
            yield from _strings(x)


def _rewrite_json(path: Path, moves, counts: dict, dry_run: bool) -> None:
    data = json.loads(path.read_text())
    n = 0

    def walk(v):
        nonlocal n
        if isinstance(v, str):
            new = moved(v, moves)
            if new is not None:
                n += 1
                return new
            return v
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x) for k, x in v.items()}
        return v

    data = walk(data)
    counts["json_paths"] += n
    if n:
        counts["json_files"] += 1
        if not dry_run:
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".part")
            with os.fdopen(fd, "w") as fh:
                json.dump(data, fh, indent=2, ensure_ascii=False)
                fh.write("\n")
            os.replace(tmp, path)


def move_paths(moves: list[tuple[str, str]], *, faces_db: Path | None = None,
               site_db: Path | None = None, cache_dir: Path | None = None,
               json_files: list[Path] = (), dry_run: bool = False) -> dict:
    """Rename the cache files, then rewrite the stored paths (see the module text).
    Returns counts; with ``dry_run`` nothing changes."""
    for db, what in ((faces_db, "faces database"), (site_db, "site database")):
        if db is not None and not Path(db).is_file():
            raise ValueError(f"no {what} at {db}")
    counts = {"cache_renamed": 0, "cache_kept": 0, "json_files": 0, "json_paths": 0,
              "_renamed": {}}
    if cache_dir is not None:
        cache_dir = Path(cache_dir).expanduser().absolute()  # version rows hold full paths
    record = beside(site_db) if site_db is not None and beside(site_db).is_file() else None
    # A clash is found before anything changes (the rewrite itself checks again).
    if faces_db is not None:
        _rewrite_db(faces_db, FACES_COLUMNS, moves, {}, "faces", True)
    if site_db is not None:
        _rewrite_db(site_db, SITE_COLUMNS, moves, {}, "site", True)
    if record is not None:
        _rewrite_db(record, RECORD_COLUMNS, moves, {}, "understanding", True)
    back = [(new, old) for old, new in moves]
    for path in json_files:  # unreadable JSON: stop here
        there = [v for v in _strings(json.loads(Path(path).read_text()))
                 if moved(v, moves) is None and moved(v, back) is not None]
        if there:
            raise ValueError(f"{path}: {len(there)} paths are already under a new place, so "
                             f"the move could not be undone (first: {there[0]})")
    if cache_dir is not None:
        if faces_db is not None:
            _rename_photo_cache(faces_db, cache_dir, moves, counts, dry_run)
        if site_db is not None:
            _rename_item_cache(site_db, cache_dir, moves, counts, dry_run)
    if faces_db is not None:
        _rewrite_db(faces_db, FACES_COLUMNS, moves, counts, "faces", dry_run,
                    counts["_renamed"])
    if site_db is not None:
        _rewrite_db(site_db, SITE_COLUMNS, moves, counts, "site", dry_run)
    if record is not None:
        _rewrite_db(record, RECORD_COLUMNS, moves, counts, "understanding", dry_run)
    for path in json_files:
        _rewrite_json(Path(path), moves, counts, dry_run)
    counts.pop("_renamed")
    return counts
