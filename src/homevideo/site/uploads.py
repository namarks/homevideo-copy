"""Movies and TV on their way into the library.

An upload is a folder in the uploads folder (``serve --uploads-root``), which the site
shares with the importer: another program, that checks what arrived, makes it playable
and puts it into the library. They only meet in this folder. Where an upload's
folder is says who has it, and each step hands it over with one rename, so the two can
never both have it::

    sending/<id>/     being sent (the site's)
    ready/<id>/       all here, waiting for the importer
    working/<id>/     the importer is on it
    stopped/<id>/     it needs a person: a question, or a file that is no good (the site's)
    added/<id>/       in the library; the files are gone, the two notes below stay
    cancelled/<id>/   on its way out

In it::

    upload.json       what it is (the site writes it; the importer, for one it found in
                      its own drop folder): {v, kind: movie | tv, match: {id, title, year},
                      by, source, created, files: [{file, name, size, modified, part: movie |
                      extra | episode, title, row, season, episodes}]}. ``match.id`` is TMDb's
                      number for a movie, TVDB's for a series; ``match`` null: not known
    status.json       how it goes (the importer writes it): {step: check | convert | add,
                      progress, message, choices: [match, ...], item}
    cancel            somebody cancelled it while the importer had it
    files/01.mkv      the files, by number (never by a name somebody sent)
    files/01.sums     "<bytes> <sha256>" for each piece as it arrived

Beside them ``importer.json``, the importer's sign of life: {until: when this stops being
one, in seconds since 1970, note: words for the page, or null}, e.g. why it is waiting.

A file arrives in pieces, each one added to its end, so one that was cut off carries on
where it stopped. The importer reads every file back and compares it with its sums before
it says that the sender's copy isn't needed any more.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from .downloads import MIN_FREE_BYTES
from .extras import ROWS

STAGES = ("sending", "ready", "working", "stopped", "added")
UPLOAD, STATUS, CANCEL, IMPORTER = "upload.json", "status.json", "cancel", "importer.json"
UPLOAD_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".mov", ".avi", ".ts", ".m2ts", ".webm"}
PARTS = {"movie": ("movie", "extra"), "tv": ("episode",)}
PIECE = 8 * 1024 ** 2  # what a sender is asked to send at a time
PIECE_MAX = 16 * 1024 ** 2
FILES_MAX = 200
SHOW_ADDED = 10  # how many finished ones are listed
# Where a search's results have their posters.
POSTER_HOSTS = {"image.tmdb.org", "artworks.thetvdb.com"}
POSTER_MAX = 5 * 1024 ** 2
# Where a show's episodes come from, as long as it isn't on the site's list.
SHOW_SOURCE = "https://skyhook.sonarr.tv/v1/tvdb/shows/en/"
SHOW_MAX = 30 * 1024 ** 2
# How long the importer's renames can take to show here: a network share is looked at through
# a cache (about 20 s on a Mac), where a folder can be in both of two places, or in neither.
LAG = 45
AWAY = "the server's storage can't be reached right now"
BUSY = "the server's storage is busy; one moment"


class Refused(ValueError):
    """Something a person can read about why not; ``status`` is the HTTP answer."""

    def __init__(self, message: str, status: int = 400, **more):
        super().__init__(message)
        self.status, self.more = status, more


def _bytes(sums: list[str]) -> int:
    return sum(int(line.split()[0]) for line in sums)


def _norm(title: str) -> str:
    return re.sub(r"[\W_]+", "", re.sub(r"^(the|a|an)\s", "", title.lower().replace("&", "and")))


def read_title(name: str) -> tuple[str, int | None]:
    """("The Long Picnic", 1950) from a file's or folder's name, as people and discs
    write them: "The.Long.Picnic.1950.mkv", "The Long Picnic (1950)"."""
    stem = Path(name).stem if Path(name).suffix.lower() in VIDEO_EXT else name
    stem = re.split(r"(?i)[ ._-]+(?:s\d{1,2}[ ._-]?e\d{1,3}|\d{1,2}x\d{2,3}|season[ ._-]?\d)", stem)[0]
    if " " not in stem.strip():
        stem = re.sub(r"[._]+", " ", stem)
    # (The last year that has something before it: "2001 A Space Odyssey 1968".)
    years = [m for m in re.finditer(r"(?<!\d)(19|20)\d\d(?!\d)", stem) if m.start() > 0]
    year = int(years[-1][0]) if years else None
    title = stem[:years[-1].start()] if years else stem
    return " ".join(title.strip(" ([-_.").split()), year


def _clean(value, most: int = 200) -> str:
    text = "".join(c for c in value if c.isprintable()) if isinstance(value, str) else ""
    return " ".join(text.split())[:most]


def _year(date) -> int | None:
    return int(date[:4]) if isinstance(date, str) and re.match(r"\d{4}", date) else None


def _shows(media, show_id: int | None = None) -> list[dict]:
    """The library's shows, or one's episodes."""
    try:
        return media.known_shows() if show_id is None else media.known_episodes(show_id)
    except Exception as exc:
        raise Refused(f"the TV library didn't answer ({exc})", 502) from None


def _show(number: int) -> dict:
    """A show as the source of shows has it."""
    try:
        req = urllib.request.Request(f"{SHOW_SOURCE}{number}", headers={"User-Agent": "homevideo"})
        with urllib.request.urlopen(req, timeout=15) as r:
            data = r.read(SHOW_MAX + 1)
        if len(data) > SHOW_MAX:
            raise ValueError("far too long")
        return json.loads(data)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise Refused("no show has this number", 404) from None
        raise Refused(f"the list of episodes can't be reached ({exc})", 502) from None
    except (OSError, ValueError) as exc:
        raise Refused(f"the list of episodes can't be reached ({exc})", 502) from None


def _whole(value, least: int, most: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and least <= value <= most


def _match(match) -> dict | None:
    if match is None:
        return None
    if not isinstance(match, dict) or not _whole(match.get("id"), 1, 10 ** 9) \
            or not _clean(match.get("title")):
        raise Refused("say which movie or show it is")
    year = match.get("year")
    return {"id": match["id"], "title": _clean(match["title"]),
            "year": year if _whole(year, 1870, 2200) else None}


def _files(kind: str, files) -> list[dict]:
    """What a sender says it will send, checked."""
    if not isinstance(files, list) or not 0 < len(files) <= FILES_MAX:
        raise Refused(f"choose between 1 and {FILES_MAX} files")
    out, taken = [], set()
    for n, f in enumerate(files, 1):
        name = _clean(f.get("name")) if isinstance(f, dict) else ""
        ext = Path(name).suffix.lower()
        if not name or ext not in VIDEO_EXT:
            raise Refused(f"{name or 'a file without a name'} is not a video")
        if not _whole(f.get("size"), 1, 10 ** 13):
            raise Refused(f"{name} is empty")
        part = f.get("part")
        if part not in PARTS[kind]:
            raise Refused(f"say what {name} is")
        modified = f.get("modified")
        row = {"file": f"{n:02d}{ext}", "name": name, "size": f["size"],
               "modified": modified if _whole(modified, 1, 10 ** 15) else None, "part": part}
        if part == "extra":
            row |= {"title": _clean(f.get("title")) or None,
                    "row": f.get("row") if f.get("row") in ROWS else "more"}
        if part == "episode":
            season, episodes = f.get("season"), f.get("episodes")
            if not _whole(season, 0, 99) or not isinstance(episodes, list) or not episodes \
                    or len(episodes) > 20 or not all(_whole(e, 0, 999) for e in episodes):
                raise Refused(f"say which season and episode {name} is")
            for e in episodes:
                if (season, e) in taken:
                    raise Refused(f"two files are season {season}, episode {e}")
                taken.add((season, e))
            row |= {"season": season, "episodes": sorted(set(episodes))}
        out.append(row)
    if sum(f["part"] == "movie" for f in out) > 1:
        raise Refused("only one file can be the movie itself")
    return out


def _same(files: list[dict]) -> list[tuple]:
    """What tells one choice of files from another: a changed file has another time."""
    return [(f["name"], f["size"], f.get("modified")) for f in files]


class Latest:
    """The last answer to a question that takes many small reads of a network share. While
    something big is copied to it each of them waits its turn, and all of them can take
    minutes. So they are read by a thread of their own, one round at a time, whenever
    somebody asks; whoever asks waits ``wait`` seconds for that and is then told the last
    answer, and how old it is. One older than ``keep`` counts for nothing: then it is
    ``first`` seconds, and ``Refused``."""

    def __init__(self, ask: Callable, wait: float = 1.0, first: float = 20.0, keep: float = 300.0):
        self.ask, self.wait, self.first, self.keep = ask, wait, first, keep
        self._cond = threading.Condition()
        self._going = False
        self._rounds = 0
        self._began, self._answer, self._failed = 0.0, None, None

    def __call__(self) -> tuple[object, float]:
        """(the answer, when reading it began on the clock of ``time.monotonic``). It is
        the same object for everyone: not to be changed."""
        with self._cond:
            if not self._going:
                self._going = True
                threading.Thread(target=self._read, daemon=True).start()
            rounds = self._rounds
            if not self._cond.wait_for(lambda: self._rounds != rounds, self.wait) and self._old() \
                    and not self._cond.wait_for(lambda: self._rounds != rounds, self.first - self.wait):
                raise Refused(BUSY, 503)
            if self._failed:
                raise self._failed
            return self._answer, self._began

    def _old(self) -> bool:
        return not self._rounds or time.monotonic() - self._began > self.keep

    def _read(self) -> None:
        began, answer, failed = time.monotonic(), None, None
        try:
            answer = self.ask()
        except Exception as exc:  # (for whoever asks)
            failed = exc
        with self._cond:
            self._began, self._answer, self._failed = began, answer, failed
            self._rounds += 1
            self._going = False
            self._cond.notify_all()


class Uploads:
    """The uploads folder, as the site uses it. One process has it at a time."""

    def __init__(self, root: Path, min_free: int = MIN_FREE_BYTES):
        self.root, self.min_free = Path(root), min_free
        self._locks: dict[str, threading.Lock] = {}
        self._have: dict[tuple[str, int], list[str]] = {}  # the lines of its sums, by upload and file
        self._guard = threading.RLock()  # (before an upload's own lock, never after)
        self._posters: dict[str, str] = {}
        self._last: dict[str, tuple[float, dict]] = {}  # when an upload was seen, and how it was
        self._added: dict[str, tuple[float, dict | None]] = {}  # when it was first seen there, and its notes
        self._told: dict[str, tuple[float, dict | None]] = {}  # when something was done with one here, and how
        # it is since (some of it, or None: gone): see ``brought_up``

    # ---- the folders ---------------------------------------------------------

    def there(self) -> bool:
        return self.root.is_dir()

    def _lock(self, upload_id: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(upload_id, threading.Lock())

    def _find(self, upload_id: str) -> tuple[str, Path]:
        if UPLOAD_ID.match(upload_id):
            for stage in STAGES:
                folder = self.root / stage / upload_id
                if folder.is_dir():
                    return stage, folder
        # (Not the same thing: a sender gives up on the one and waits for the other.)
        if not self.there():
            raise Refused(AWAY, 503)
        if self._moving(upload_id):
            raise Refused("the server is just moving this one on; try again in a moment", 503)
        raise Refused("that upload isn't here any more", 404)

    def _moving(self, upload_id: str) -> dict | None:
        """How an upload was that isn't to be seen, if it was there a moment ago."""
        if self._gone(upload_id):  # (while a list was being read that still had it)
            return None
        seen, one = self._last.get(upload_id, (0.0, None))
        return one if time.monotonic() - seen < LAG else None

    def _gone(self, upload_id: str) -> bool:
        """Cancelled here: it can't come back, whatever the share still shows."""
        return upload_id in self._told and self._told[upload_id][1] is None

    def _known(self, folder: Path) -> dict:
        """An upload's own note, for whoever is about to act on it. One that can't be
        read is no reason to think that there is nothing in it."""
        up = self._read(folder / UPLOAD)
        if up.get("kind") not in PARTS or not isinstance(up.get("files"), list) or not up["files"]:
            raise Refused(AWAY, 503)
        return up

    @staticmethod
    def _read(path: Path) -> dict:
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        part = path.with_name(f".{path.name}.part")
        part.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", "utf-8")
        os.replace(part, path)

    def _stage(self, stage: str) -> Path:
        """A stage's folder. The one it is in is never made: without the share, that would
        be on this machine's own disk."""
        folder = self.root / stage
        folder.mkdir(exist_ok=True)
        return folder

    def _hand(self, folder: Path, stage: str) -> Path:
        """Hand an upload on: one rename, which only one of two can win."""
        to = self.root / stage / folder.name
        self._stage(stage)
        try:
            os.rename(folder, to)
        except FileNotFoundError:
            raise Refused("the server has just picked this one up; look again", 409) from None
        return to

    # ---- what is there ---------------------------------------------------------

    def _arrived(self, folder: Path, n: int, file: dict) -> int:
        """How much of its n-th file is here: what its sums say, which are written
        after the piece itself."""
        have = self._have.get((folder.name, n))
        return _bytes(have if have is not None else self._sums(folder, file)[0])

    @staticmethod
    def _sums(folder: Path, file: dict) -> tuple[list[str], bool]:
        """The whole lines of a file's sums, and whether that is all of them (a line
        without its end was cut off while it was written, or still is being)."""
        try:
            lines = (folder / "files" / file["file"]).with_suffix(".sums").read_text("ascii").splitlines(True)
        except FileNotFoundError:
            return [], True
        whole = [line for line in lines if line.endswith("\n")]
        return whole, len(whole) == len(lines)

    def _settle(self, folder: Path, n: int, file: dict) -> list[str]:
        """What a file's sums say, for whoever holds the upload's lock: remembered from here
        on, and a line that was cut off is taken away."""
        key = (folder.name, n)
        if key not in self._have:
            whole, all_whole = self._sums(folder, file)
            if not all_whole:
                (folder / "files" / file["file"]).with_suffix(".sums").write_text("".join(whole), "ascii")
            self._have[key] = whole
        return self._have[key]

    def _keep_sums(self, folder: Path, n: int, file: dict) -> None:
        """A file's sums as they were when its pieces arrived, whatever the share made of them
        since: the importer goes by them."""
        lines = self._have.get((folder.name, n))
        if lines and self._sums(folder, file)[0] != lines:
            path = (folder / "files" / file["file"]).with_suffix(".sums")
            part = path.with_suffix(".sums.part")
            part.write_text("".join(lines), "ascii")
            os.replace(part, path)

    def _describe(self, stage: str, folder: Path) -> dict | None:
        up = self._read(folder / UPLOAD)
        files = up.get("files")
        if up.get("kind") not in PARTS or not isinstance(files, list):
            return None
        out = {"id": folder.name, "stage": stage,
               **{k: up.get(k) for k in ("kind", "match", "by", "source", "created")},
               "name": up.get("name") or "", "size": sum(f["size"] for f in files),
               "files": [{k: v for k, v in f.items() if k != "file"} for f in files]}
        if stage == "sending":
            for n, f in enumerate(files):
                out["files"][n]["have"] = self._arrived(folder, n, f)
            out["have"] = sum(f["have"] for f in out["files"])
        else:
            # (In ready/ it is what the importer said last time, before a person's answer.)
            status = self._read(folder / STATUS) if stage != "ready" else {}
            out["status"] = {k: status.get(k) for k in ("step", "progress", "message", "choices", "item")}
            out["cancelling"] = stage == "working" and (folder / CANCEL).exists()
        return out

    def listed(self) -> list[dict]:
        """Every upload, newest first in each stage."""
        at: dict[str, str] = {}
        for stage in STAGES:  # (in two places at once: it has just gone to the later one)
            try:
                at |= {e.name: stage for e in os.scandir(self.root / stage) if UPLOAD_ID.match(e.name)}
            except FileNotFoundError:
                continue
        at = {name: stage for name, stage in at.items() if not self._gone(name)}
        names = sorted(at, reverse=True)
        added = [n for n in names if at[n] == "added"][:SHOW_ADDED]
        out = {}
        for name in names:
            if at[name] != "added" or name in added:
                folder = self.root / at[name] / name
                one = self._describe(at[name], folder) if at[name] != "added" else self._finished(folder)
                if one:
                    self._last[name] = time.monotonic(), one
                one = one or self._moving(name)
                if one:
                    out[name] = one
        for name in [n for n in list(self._last) if n not in at]:
            one = self._moving(name) if self.there() else None
            if one:
                out[name] = one
            else:
                self._last.pop(name, None)
        for name in [n for n in list(self._added) if n not in added]:
            self._added.pop(name, None)
        return self._in_order(out.values())

    @staticmethod
    def _in_order(rows) -> list[dict]:
        return sorted(sorted(rows, key=lambda u: u["id"], reverse=True), key=lambda u: STAGES.index(u["stage"]))

    def _finished(self, folder: Path) -> dict | None:
        """One in added/. Nobody changes its notes any more, so they are read until the share
        can't be showing older ones, and then kept."""
        first, one = self._added.setdefault(folder.name, (time.monotonic(), None))
        if one is None:
            now = time.monotonic()
            one = self._describe("added", folder)
            if one and now - first > LAG:
                self._added[folder.name] = first, one
        return dict(one) if one else None

    def _tell(self, upload_id: str) -> dict:
        """Something was just done with an upload here: how it is now."""
        when = time.monotonic()  # (first: a list that is read from here on knows better)
        one = self.one(upload_id)
        self._told[upload_id] = when, one
        return one

    def brought_up(self, rows: list[dict], began: float) -> list[dict]:
        """A list (``listed``) that was read from ``began`` on, with what was done here since,
        and how much has arrived by now. The rows are new ones."""
        out = {u["id"]: dict(u) for u in rows}
        for upload_id, (when, one) in list(self._told.items()):
            if one is None:
                out.pop(upload_id, None)
            elif when >= began and "files" in one:
                out[upload_id] = dict(one)
            elif when >= began and upload_id in out:
                out[upload_id] |= one
        for u in out.values():
            if u["stage"] == "sending":
                here = [self._have.get((u["id"], n)) for n in range(len(u["files"]))]
                u["files"] = [f if lines is None else f | {"have": _bytes(lines)}
                              for f, lines in zip(u["files"], here)]
                u["have"] = sum(f["have"] for f in u["files"])
        return self._in_order(out.values())

    def importer(self) -> dict:
        """How the importer is: {there, note}. (A note it left before it went away
        says nothing any more.)"""
        told = self._read(self.root / IMPORTER)
        until, note = told.get("until"), told.get("note")
        there = isinstance(until, (int, float)) and time.time() < until
        return {"there": there, "note": note if there and isinstance(note, str) else None}

    def one(self, upload_id: str) -> dict:
        one = self._describe(*self._find(upload_id))
        if one is None:
            raise Refused(AWAY, 503)
        return one

    # ---- sending ---------------------------------------------------------------

    def start(self, data: dict, user: str) -> dict:
        """A new upload, or the one these same files were being sent as already."""
        kind = data.get("kind")
        if kind not in PARTS:
            raise Refused("say whether it is a movie or a TV show")
        match, files = _match(data.get("match")), _files(kind, data.get("files"))
        if match is None:
            raise Refused("say which movie or show it is")
        with self._guard:
            same = _same(files)
            listed = self.listed()
            for one in listed:
                if one["stage"] == "sending" and one["kind"] == kind and one["match"] == match \
                        and _same(one["files"]) == same:
                    # What they are can have been put right since.
                    with self._lock(one["id"]):
                        stage, folder = self._find(one["id"])
                        if stage == "sending":
                            self._write(folder / UPLOAD, self._known(folder) | {"files": files})
                            return self._tell(one["id"])
            self._room(sum(f["size"] for f in files), listed)
            upload_id = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
            folder = self._stage("sending") / upload_id
            folder.mkdir()
            (folder / "files").mkdir()
            self._write(folder / UPLOAD, {
                "v": 1, "kind": kind, "match": match, "name": _clean(data.get("name")),
                "by": user, "source": _clean(data.get("source"), 60) or None,
                "created": int(time.time()), "files": files})
        return self._tell(upload_id)

    def _room(self, size: int, listed: list[dict]) -> None:
        """Room for it, and for the playable copy that is made of it."""
        if not self.there():  # (never made here: it would be on this machine's own disk)
            raise Refused(AWAY, 503)
        # (What is all here still needs room for its copy, until it is added.)
        waiting = sum(one["size"] * 2 - one["have"] if one["stage"] == "sending" else one["size"]
                      for one in listed if one["stage"] != "added")
        # (One whose note can't be read isn't listed: what it has here counts, all that is known of it.)
        known = {one["id"] for one in listed}
        for f in self.root.glob("*/*/files/*"):
            stage, name = f.parts[-4:-2]
            if stage in STAGES and stage != "added" and name not in known:
                with contextlib.suppress(FileNotFoundError):  # (handed on this very moment)
                    waiting += f.stat().st_size
        free = shutil.disk_usage(self.root).free - self.min_free - waiting
        if size * 2 > free:
            raise Refused(f"the server has no room for this: it needs {size * 2 / 1e9:.0f} GB free "
                          f"and has {max(0, free) / 1e9:.0f} GB", 507)

    def add_piece(self, upload_id: str, n: int, at: int, data: bytes, sha256: str | None) -> int:
        """The next piece of its n-th file; answers how much of the file is here."""
        digest = hashlib.sha256(data).hexdigest()
        if sha256 and sha256.lower() != digest:
            raise Refused("that piece arrived damaged; send it again", 422)
        with self._lock(upload_id):
            stage, folder = self._find(upload_id)
            if stage != "sending":
                raise Refused("this upload isn't being sent any more", 410)
            files = self._known(folder)["files"]
            if not 0 <= n < len(files):
                raise Refused("no such file", 404)
            lines = self._settle(folder, n, files[n])
            have = _bytes(lines)
            if at != have:  # (sent twice, or an answer got lost: say where to go on)
                raise Refused("another piece is next", 409, have=have)
            if have + len(data) > files[n]["size"]:
                raise Refused("the file is longer than it was said to be")
            path = folder / "files" / files[n]["file"]
            # (If the storage fails halfway, what its sums say is looked up again.)
            del self._have[upload_id, n]
            with open(path, "r+b" if path.exists() else "w+b") as out:
                out.truncate(have)  # (a piece that was cut off while it was written)
                out.seek(have)
                out.write(data)
            lines = [*lines, f"{len(data)} {digest}\n"]
            path = path.with_suffix(".sums")
            # (All of them, over the ones that are there: on a network share "the end" can be an
            # old one, and a line that was added there went over the one before.)
            with open(path, "r+b" if path.exists() else "w+b") as sums:
                sums.write("".join(lines).encode("ascii"))
                sums.truncate()
            self._have[upload_id, n] = lines
            return have + len(data)

    def finish(self, upload_id: str) -> dict:
        """Everything is here: the importer's now."""
        with self._lock(upload_id):
            stage, folder = self._find(upload_id)
            if stage == "sending":
                files = self._known(folder)["files"]
                short = [f["name"] for n, f in enumerate(files)
                         if self._arrived(folder, n, f) != f["size"]
                         or (folder / "files" / f["file"]).stat().st_size != f["size"]]
                if short:
                    raise Refused(f"{short[0]} isn't all here yet", 409)
                for n, f in enumerate(files):
                    self._keep_sums(folder, n, f)
                self._hand(folder, "ready")
                self._forget(upload_id)
        return self._tell(upload_id)

    # ---- a person's answers ------------------------------------------------------

    def again(self, upload_id: str, match=None) -> dict:
        """Give a stopped one back to the importer, saying what it is if it asked."""
        with self._lock(upload_id):
            stage, folder = self._find(upload_id)
            if stage != "stopped":
                raise Refused("this one isn't waiting for an answer", 409)
            up = self._known(folder)
            if match is not None:
                self._write(folder / UPLOAD, up | {"match": _match(match)})
            self._hand(folder, "ready")
        return self._tell(upload_id)

    def cancel(self, upload_id: str) -> bool:
        """Drop an upload and what arrived of it. False: the importer has it, and
        drops it when it comes to its next step."""
        with self._lock(upload_id):
            stage, folder = self._find(upload_id)
            if stage == "working":
                try:
                    (folder / CANCEL).touch()
                    self._told[upload_id] = time.monotonic(), {"stage": stage, "cancelling": True}
                    return False
                except FileNotFoundError:  # (it was just finished with)
                    raise Refused("the server has just finished with this one; look again", 409) from None
            gone = self._hand(folder, "cancelled")
            self._told[upload_id] = time.monotonic(), None
            shutil.rmtree(gone, ignore_errors=True)
            self._forget(upload_id)
            self._last.pop(upload_id, None)
        return True

    def _forget(self, upload_id: str) -> None:
        for key in [k for k in self._have if k[0] == upload_id]:
            del self._have[key]

    # ---- which movie or show it is -------------------------------------------------

    def search(self, media, kind: str, name: str) -> dict:
        """What a file's or folder's name could be: {title, year, sure, matches}, best
        first. ``sure``: the first one has exactly this name (and year, when it says one)."""
        title, year = read_title(name)
        if not title:
            return {"title": title, "year": year, "sure": False, "matches": []}
        number = "tmdbId" if kind == "movie" else "tvdbId"
        try:
            found = media.search(kind, title, year)
        except Exception as exc:
            raise Refused(f"the search didn't answer ({exc})", 502) from None
        media.refresh()
        matches = []
        for hit in found if isinstance(found, list) else []:
            if not _whole(hit.get(number), 1, 10 ** 9) or not hit.get("title"):
                continue
            key = f"{kind}-{hit[number]}"
            poster = next((i.get("remoteUrl") for i in hit.get("images") or []
                           if i.get("coverType") == "poster" and i.get("remoteUrl")), None)
            if poster:
                self._posters[key] = poster
            item = f"{'m' if kind == 'movie' else 's'}{hit['id']}" if hit.get("id") else None
            matches.append({"id": hit[number], "title": hit["title"], "year": hit.get("year") or None,
                            "overview": (hit.get("overview") or "")[:300], "poster": bool(poster),
                            # (On a second disc the longest video can be an extra: its length tells.)
                            "minutes": hit.get("runtime") or None if kind == "movie" else None,
                            "item": item if item in media.movies or item in media.series else None})

        def fits(m: dict) -> bool:
            return _norm(m["title"]) == _norm(title) and \
                (year is None or (m["year"] is not None and abs(m["year"] - year) <= 1))
        exact = [m for m in matches if fits(m)]
        matches = (exact + [m for m in matches if not fits(m)])[:12]
        sure = bool(exact) and (year is not None and exact[0]["year"] == year or len(exact) == 1)
        return {"title": title, "year": year, "sure": sure, "matches": matches}

    def shows(self, media) -> list[dict]:
        """Every show on the list: [{id, title, year}], id being TVDB's number."""
        return [{"id": s["tvdbId"], "title": s.get("title") or "", "year": s.get("year") or None}
                for s in _shows(media) if s.get("tvdbId")]

    def episodes(self, media, number: int) -> dict:
        """A show's episodes by TVDB's numbers, which the importer goes by: {id, title, year,
        episodes: [{season, episode, title, minutes, aired, have}]}; season 0: specials.
        Of a show that isn't in the library too, which this doesn't change. ``minutes`` is
        often the length of its slot on TV, advertisements included: longer than on a disc."""
        show = next((s for s in _shows(media) if s.get("tvdbId") == number), None)
        rows = _shows(media, show["id"]) if show else []
        if not rows:  # (or it was added a moment ago)
            show = _show(number)
            rows = show.get("episodes") or []
        usual = show.get("runtime")
        found = [{"season": e["seasonNumber"], "episode": e["episodeNumber"], "title": e.get("title") or "",
                  "minutes": e.get("runtime") or (usual if e["seasonNumber"] else None) or None, "aired": e.get("airDate") or None,
                  "have": bool(e.get("hasFile"))} for e in rows]
        return {"id": number, "title": show.get("title") or "", "year": show.get("year") or _year(show.get("firstAired")),
                "episodes": sorted(found, key=lambda e: (e["season"], e["episode"]))}

    def poster(self, kind: str, number: str) -> bytes | None:
        """The poster of something a search found (the page may load nothing from
        elsewhere, so the site fetches it)."""
        url = self._posters.get(f"{kind}-{number}")
        where = urllib.parse.urlsplit(url or "")
        if where.scheme != "https" or where.hostname not in POSTER_HOSTS:
            return None
        small = url.replace("/t/p/original/", "/t/p/w342/")
        try:
            with urllib.request.urlopen(small, timeout=10) as r:
                data = r.read(POSTER_MAX + 1)
        except Exception:
            return None
        return data if data[:3] == b"\xff\xd8\xff" and len(data) <= POSTER_MAX else None
