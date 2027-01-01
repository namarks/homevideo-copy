"""What the family adds from the website (``serve --family-root DIR``): photos, videos
and documents, each somebody's own from the first moment.

The files are kept as they came, one folder per login, laid out so that they make sense
without the site too::

    <root>/<login>/Photos and videos/<year taken>/IMG_0001.HEIC
    <root>/<login>/Documents/Lease.pdf

A file arrives in pieces, each added to its end, so one that was cut off carries on where
it stopped, also when it is chosen again later. Until it is all here it waits in::

    <root>/.sending/<id>/about.json     whose it is, what they called it, who may see it
                         data           what has arrived
                         sums           "<bytes> <sha256>" for each piece as it arrived

``finish`` reads it back from the disk, compares it with its sums, makes sure that it is
what its name says (a picture opens, a video plays) and only then puts it in its place.
It has its owner, and the people they chose, before anything can list it: a photo's row
in the faces database is made hidden and shown last, a document and its owner are written
in one go. So nobody, an admin included, ever sees it for a moment more than its owner meant.

The same person adding the same file again gets the one that is there. Someone else's copy
is their own: nobody is told that another person has it.

What its owner deletes is seen by nobody from then on, but its file stays where it is for
DELETED_DAYS, to be put back.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import weakref
import unicodedata
from pathlib import Path

from ..faces.new_photos import dates_taken
from . import photos as pictures
from .downloads import MIN_FREE_BYTES
from .items import MIME, date_from, title_from
from .store import VISIBILITY_LEVELS
from .understanding import beside, forget

SENDING = ".sending"
PHOTOS, DOCUMENTS, OTHER = "Photos and videos", "Documents", "Other files"
# The moving half of a Live Photo is "IMG_1_HEVC.MOV" beside "IMG_1.HEIC" (as `photos.live_key`
# reads it), so that a video that is simply called IMG_1.MOV is never taken for it.
HALF = "_HEVC"
IMAGE_EXT = {".jpg", ".jpeg", ".heic", ".heif", ".hif", ".png", ".tif", ".tiff", ".gif", ".webp"}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".avi", ".3gp"}
# A camera's RAW files: only from a program that asks for it (camera/), not on the Add page. Shown
# like a photo where this computer can open them, else kept in "Other files".
RAW_EXT = {".arw", ".cr2", ".cr3", ".dng", ".nef", ".orf", ".raf", ".rw2"}
# Shown on the site when it can be (a PDF), else handed back as it came. No web pages
# or drawings with scripts in them: opened from here, those would act as this site.
_OFFICE = "application/vnd.openxmlformats-officedocument."
DOCUMENT_MIME = {
    ".pdf": MIME[".pdf"], ".txt": "text/plain", ".rtf": "application/rtf",
    ".doc": "application/msword", ".docx": _OFFICE + "wordprocessingml.document",
    ".xls": "application/vnd.ms-excel", ".xlsx": _OFFICE + "spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint", ".pptx": _OFFICE + "presentationml.presentation",
    ".pages": "application/vnd.apple.pages", ".numbers": "application/vnd.apple.numbers",
    ".key": "application/vnd.apple.keynote"}
STARTS = {".pdf": (b"%PDF",), ".rtf": (b"{\\rtf",),
          **dict.fromkeys((".doc", ".xls", ".ppt"), (b"\xd0\xcf\x11\xe0",)),
          **dict.fromkeys((".docx", ".xlsx", ".pptx", ".pages", ".numbers", ".key"), (b"PK",))}
ID = re.compile(r"^[0-9a-f]{24}$")
SHA = re.compile(r"^[0-9a-f]{64}$")
PIECE = 8 * 1024 ** 2  # what the page is asked to send at a time
PIECE_MAX = 16 * 1024 ** 2
HEAD = 1024 ** 2  # the part of a file that it is first looked for by
FILE_MAX = 100 * 1024 ** 3
DELETED_DAYS = 30  # something deleted can be put back this long
KEEP_DAYS = 14  # how long half a file waits to be carried on with
AWAY = "The server's storage can't be reached right now. Try again in a little while."


class Refused(ValueError):
    """Something the person can read about why not; ``status`` is the HTTP answer."""

    def __init__(self, message: str, status: int = 400, **more):
        super().__init__(message)
        self.status, self.more = status, more


def file_name(name) -> str:
    """What to call the file here: its own name, without what a folder can't have."""
    text = unicodedata.normalize("NFC", name) if isinstance(name, str) else ""
    text = re.sub(r"[/\\:]", "-", "".join(c for c in text if c.isprintable()))
    stem, ext = os.path.splitext(" ".join(text.split()).lstrip(". "))
    while len(stem.encode()) > 150:  # (a folder counts bytes, and " (2)" may follow)
        stem = stem[:-1]
    return f"{stem.rstrip('. ')}{ext}" if stem.rstrip(". ") and len(ext) <= 10 else ""


def kind_of(name: str) -> str | None:
    """image | video | document, by the file's name; None: nothing we can keep."""
    ext = Path(name).suffix.lower()
    return ("image" if ext in IMAGE_EXT else "video" if ext in VIDEO_EXT
            else "document" if ext in DOCUMENT_MIME else None)


def is_raw(name: str) -> bool:
    return Path(name).suffix.lower() in RAW_EXT


def _pair(name: str) -> str:
    """What a picture and its moving half have in common, by name (as `photos.live_key`)."""
    return os.path.splitext(name)[0].casefold().removesuffix(HALF.casefold())


def half_name(picture: Path, ext: str) -> Path:
    stem = picture.stem[:-len(HALF)] if picture.stem.casefold().endswith(HALF.casefold()) else picture.stem
    return picture.with_name(f"{stem}{HALF}{ext}")


def _whole(path: Path, pieces) -> bool:
    """Whether the file on the disk is the pieces [[bytes, sha256]] that came, and no more."""
    with open(path, "rb") as f:
        return all(hashlib.sha256(f.read(n)).hexdigest() == digest for n, digest in pieces) and not f.read(1)


def _sum_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        while data := f.read(PIECE):
            digest.update(data)
    return digest.hexdigest()


def leave_alone(db, media_ids, owner: str) -> None:
    """Note (in faces.db) that no faces are to be looked for in these of ``owner``'s."""
    # (Only those this database knows: it may be an older copy put back.)
    db.executemany("INSERT OR IGNORE INTO face_look (media_id, owner, at, done)"
                   " SELECT id, ?, ?, 1 FROM media WHERE id = ?",
                   [(owner, time.time(), mid) for mid in media_ids])


def jpeg_size(path: Path) -> tuple[int, int] | None:
    """(width, height) of a JPEG, from its header."""
    with open(path, "rb") as f:
        if f.read(2) != b"\xff\xd8":
            return None
        while len(head := f.read(4)) == 4 and head[0] == 0xFF:
            if 0xC0 <= head[1] <= 0xCF and head[1] not in (0xC4, 0xC8, 0xCC):
                size = f.read(5)
                return int.from_bytes(size[3:5], "big"), int.from_bytes(size[1:3], "big")
            f.seek(int.from_bytes(head[2:], "big") - 2, 1)
    return None


class Added:
    def __init__(self, root: Path, store, faces, photos, min_free: int = MIN_FREE_BYTES,
                 backed_up: bool = False, logins: set[str] | None = None, items=None):
        self.root = Path(root).expanduser().resolve()
        self.store, self.faces, self.photos, self.items = store, faces, photos, items
        self.new_faces = None  # (homevideo.site.newfaces, with serve --face-models)
        self.min_free = min_free
        # Whether the page may stop telling people to keep their own copies.
        self.backed_up = backed_up
        # Only these may add, while it is tried out; None: everyone who may edit.
        self.logins = logins
        self._guard = threading.Lock()
        self._locks = weakref.WeakValueDictionary()  # (each one for as long as someone has it)
        self._naming = threading.Lock()
        self._opening = threading.Semaphore(2)  # (converting pictures is heavy work)
        self._swept = 0.0

    def there(self) -> bool:
        """The folder itself is never made here: with the storage away, it would be
        made on this machine's own disk and fill that."""
        return self.root.is_dir()

    def said(self) -> dict:
        """What the page needs to know to offer it."""
        return {"backed_up": self.backed_up, "days": DELETED_DAYS, "faces": self.new_faces is not None, "kinds": {
            "image": sorted(IMAGE_EXT), "video": sorted(VIDEO_EXT), "document": sorted(DOCUMENT_MIME)}}

    def _lock(self, name: str) -> threading.Lock:
        with self._guard:
            lock = self._locks.get(name)
            if lock is None:
                lock = self._locks[name] = threading.Lock()
            return lock

    # ---- arriving ----------------------------------------------------------------

    def _about(self, folder: Path) -> dict:
        try:
            about = json.loads((folder / "about.json").read_text(encoding="utf-8"))
            return about if isinstance(about, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write(self, folder: Path, about: dict) -> None:
        part = folder / "about.part"
        part.write_text(json.dumps(about, ensure_ascii=False), encoding="utf-8")
        part.replace(folder / "about.json")

    def _find(self, username: str, sent: str) -> tuple[Path, dict]:
        """An unfinished file of this person's; anyone else's is not there."""
        folder = self.root / SENDING / sent
        about = self._about(folder) if ID.match(sent) else {}
        if about.get("by") != username:
            if not self.there():
                raise Refused(AWAY, 503)
            raise Refused("That file isn't being sent any more. Choose it again.", 410)
        self._back(folder)
        return folder, about

    @staticmethod
    def _back(folder: Path) -> None:
        """The file under its own name again, if the site stopped while `_look` had it."""
        if not (folder / "data").exists():
            for named in folder.glob("look.*"):
                named.rename(folder / "data")

    @staticmethod
    def _sums(folder: Path) -> list[tuple[int, str]]:
        """The pieces that are here whole."""
        with contextlib.suppress(OSError):
            lines = (folder / "sums").read_text(encoding="ascii").splitlines()
            return [(int(m[1]), m[2]) for m in (re.fullmatch(r"(\d+) ([0-9a-f]{64})", x) for x in lines) if m]
        return []

    def _have(self, folder: Path) -> int:
        have = sum(n for n, _ in self._sums(folder))
        try:
            return have if (folder / "data").stat().st_size >= have else 0
        except OSError:
            return 0

    def start(self, username: str, data: dict) -> dict:
        """A file that will be sent: {name, size, modified (seconds), head (SHA-256 of
        its first MB), level, logins, not: [ids]}. Answers {id, have, piece, sums:
        [[bytes, sha256]] of the pieces that are here}, or {key} when this person already
        has it here.

        A first MB can be the same in two versions of a file, so it only finds what to
        compare. {look: true}: something here begins like this one; asked again with
        ``sha256`` (of the whole file, or "" where that is too much to work out: then it
        is sent, and compared once it is here). And whoever goes on with a half file
        compares ``sums`` with their own first, and where they differ asks again with
        its id in ``not``: that half stays as it is, it may be on its way right now.

        ``aside`` true, for a RAW whose JPEG is sent too: it is only kept, in "Other files" of
        their folder, so that no photo is in the library twice."""
        name, size, head = file_name(data.get("name")), data.get("size"), data.get("head")
        if not name:
            raise Refused("That file has no name.")
        if kind_of(name) is None and not is_raw(name):
            raise Refused("This kind of file can't be kept here yet.", 415)
        if not isinstance(size, int) or isinstance(size, bool) or size < 1:
            raise Refused("This file is empty.")
        head = head if isinstance(head, str) and SHA.match(head) else None
        modified = data.get("modified")
        modified = modified if isinstance(modified, (int, float)) and 0 < modified < 4e9 else None
        level, logins = self._who(username, data)
        others_file = data.get("not") if isinstance(data.get("not"), list) else []
        if not self.there():
            raise Refused(AWAY, 503)
        if head:
            whole = head if size <= HEAD else data.get("sha256")
            if self.store.added_key(username, size, head=head):
                if whole is None:
                    return {"look": True}
                key = isinstance(whole, str) and SHA.match(whole) \
                    and self.store.added_key(username, size, sha256=whole)
                if key:
                    self.catch_up()
                    return {"key": key}
        with self._lock(f"start {username}"):
            self._sweep()
            sending = self.root / SENDING
            sending.mkdir(exist_ok=True)
            others = 0
            for folder in sending.iterdir():
                about = self._about(folder)
                if head and (about.get("by"), about.get("size"), about.get("head"),
                             about.get("name")) == (username, size, head, name) \
                        and folder.name not in others_file:
                    with self._lock(folder.name):
                        about = self._about(folder)
                        if about:
                            self._back(folder)
                            have = size if "place" in about else self._have(folder)
                            # (Who may see it stays as it was until `finish`: this may
                            # turn out to be another file.)
                            return {"id": folder.name, "have": have, "piece": PIECE,
                                    "sums": self._sums(folder) if have else []}
                others += max(0, (about.get("size") or 0) - self._have(folder))
            free = shutil.disk_usage(self.root).free - self.min_free - others
            if size > min(free, FILE_MAX):
                raise Refused("There is no room for this on the server.", 507)
            folder = sending / secrets.token_hex(12)
            folder.mkdir()
            self._write(folder, {"by": username, "name": name, "size": size, "head": head,
                                 "modified": modified, "level": level, "logins": logins,
                                 "aside": is_raw(name) and data.get("aside") is True,
                                 "created": int(time.time())})
        return {"id": folder.name, "have": 0, "piece": PIECE, "sums": []}

    def _who(self, username: str, data: dict) -> tuple[str, list[str]]:
        level, logins = data.get("level"), data.get("logins") or []
        if level not in VISIBILITY_LEVELS:
            raise Refused("Say who can see it.")
        known = {u["username"] for u in self.store.users() if not u["disabled"]}
        if not isinstance(logins, list) or not all(isinstance(u, str) and u in known for u in logins):
            raise Refused("One of the people you chose can't sign in any more.")
        return level, sorted(set(logins) - {username}) if level == "logins" else []

    def catch_up(self) -> None:
        """Files that are in their place but that the library was not told of, or not to
        the end: the site stopped just then. Done when it starts, and whenever someone
        adds what they have already."""
        for folder in (self.root / SENDING).glob("*"):
            about = self._about(folder)
            if ID.match(folder.name) and "place" in about:
                try:
                    self.finish(about["by"], folder.name)
                except (Refused, OSError, sqlite3.Error) as exc:
                    print(f"add: {about['place']} is not in the library yet: {exc}", flush=True)

    def _sweep(self) -> None:
        """Half files nobody came back for."""
        if time.monotonic() - self._swept < 3600 and self._swept:
            return
        self._swept = time.monotonic()
        old = time.time() - KEEP_DAYS * 86400
        for folder in (self.root / SENDING).glob("*"):
            about = self._about(folder)
            with contextlib.suppress(OSError):
                # (One that is in its place already but not yet on the site is no half file.)
                if ID.match(folder.name) and "place" not in about and folder.stat().st_mtime < old \
                        and not any(f.stat().st_mtime >= old for f in folder.iterdir()):
                    shutil.rmtree(folder, ignore_errors=True)

    def add_piece(self, username: str, sent: str, at: int, data: bytes, sha256: str | None) -> int:
        """The next piece; answers how much of the file is here."""
        digest = hashlib.sha256(data).hexdigest()
        if sha256 and sha256.lower() != digest:
            raise Refused("That piece arrived damaged.", 422)
        with self._lock(sent):
            folder, about = self._find(username, sent)
            have = self._have(folder)
            if at != have or "place" in about:  # (sent twice, or an answer got lost)
                raise Refused("Another piece is next.", 409,
                              have=about["size"] if "place" in about else have)
            if have + len(data) > about["size"]:
                raise Refused("The file has changed. Choose it again.")
            path = folder / "data"
            with open(path, "r+b" if path.exists() else "w+b") as out:
                out.truncate(have)  # (a piece that was cut off while it was written)
                out.seek(have)
                out.write(data)
            with open(folder / "sums", "a" if have else "w", encoding="ascii") as sums:
                sums.write(f"{len(data)} {digest}\n")
            return have + len(data)

    def cancel(self, username: str, sent: str) -> None:
        with self._lock(sent):
            folder, about = self._find(username, sent)
            if "place" not in about:
                shutil.rmtree(folder, ignore_errors=True)

    def bring(self, username: str, name: str, size: int, modified: float | None, fetch,
              motion: str | None = None, motion_size: int = 0, sure: bool = True) -> dict:
        """A file that this server gets for ``username`` itself (homevideo.site.icloud):
        theirs and private, and otherwise like one they sent. ``fetch(path, "photo")`` puts it
        there and answers {size, head, pieces}, or None when it can't. ``motion``: what the
        moving half of a Live Photo is called; it is fetched too, and kept beside its picture.

        {key, again} as `finish` says it; {aside: True} for a file that this site can't show
        (a camera's RAW, say): kept all the same, in "Other files" of their folder;
        {lost: "photo" | "motion" | "look"}: nothing is kept, so it is asked for again another
        time. ``sure`` False: one that can't be opened is only "look" for now (a converter can
        fail for a moment too)."""
        shown = file_name(name)
        known = kind_of(shown) in ("image", "video")
        if self.there() and size + motion_size > shutil.disk_usage(self.root).free - self.min_free:
            raise Refused("There is no room for this on the server.", 507)
        # (Under a name that `start` takes, so that everything about room and rights is asked there.)
        sent = self.start(username, {"name": shown if known else "file.pdf", "size": size,
                                     "modified": modified, "level": "private"})["id"]
        folder = self.root / SENDING / sent
        half = file_name(motion) if motion and kind_of(shown) == "image" else ""
        self._write(folder, {**self._about(folder), "brought": True})
        try:
            got = fetch(folder / "data", "photo")
            if not got or got["size"] != size:
                raise Refused("photo")
            (folder / "sums").write_text("".join(f"{n} {digest}\n" for n, digest in got["pieces"]),
                                         encoding="ascii")
            about = {**self._about(folder), "name": shown or "file", "head": got["head"]}
            if half and kind_of(half) == "video":
                part = fetch(folder / "motion", "motion")
                # (Read back here: `finish` does that for the picture.)
                if not part or part["size"] != motion_size or not _whole(folder / "motion", part["pieces"]):
                    raise Refused("motion")
                about["motion"] = Path(half).suffix
            self._write(folder, about)
        except Refused as exc:
            self.cancel(username, sent)
            return {"lost": str(exc)}
        except BaseException:
            self.cancel(username, sent)
            raise
        if known:
            try:
                return self.finish(username, sent)
            except (Refused, OSError, sqlite3.Error) as exc:
                if getattr(exc, "status", 0) != 415 or not sure:
                    with contextlib.suppress(Refused, OSError):
                        self.cancel(username, sent)  # (one that is in its place already stays: `catch_up`)
                    if getattr(exc, "status", 0) != 415:
                        raise
                    return {"lost": "look"}
        try:
            self._aside(username, folder)
        except BaseException:
            with contextlib.suppress(Refused, OSError):
                self.cancel(username, sent)
            raise
        return {"aside": True}

    def _aside(self, username: str, folder: Path) -> None:
        about = self._about(folder)
        sums = self._read_back(folder, about)
        place = self.root / re.sub(r"^\.", "_", username) / OTHER
        place.mkdir(parents=True, exist_ok=True)
        stem, ext = os.path.splitext(about["name"])
        with self._naming:
            for n in range(1, 100000):
                path = place / (f"{stem} ({n}){ext}" if n > 1 else about["name"])
                half = half_name(path, about["motion"]) if "motion" in about else None
                if not path.exists() and not (half and half.exists()):
                    if half and (folder / "motion").exists():
                        (folder / "motion").rename(half)
                    (folder / "data").rename(path)
                    break
                if not half and path.exists() and path.stat().st_size == about["size"] and _sum_of(path) == sums:
                    break
        shutil.rmtree(folder, ignore_errors=True)

    def forget_brought(self) -> None:
        """Files that were on their way when the site stopped: they are fetched again whole."""
        for folder in (self.root / SENDING).glob("*"):
            about = self._about(folder)
            if ID.match(folder.name) and about.get("brought") and "place" not in about:
                shutil.rmtree(folder, ignore_errors=True)

    # ---- deleting ----------------------------------------------------------------
    # A deleted file stays where it is, but nobody sees it on the site any more
    # (`Access`). After DELETED_DAYS, or when its owner says so, it goes for good.

    def _files(self, key: str) -> list[Path] | None:
        """The files of something that was added here; None for anything else, so that
        nothing outside this folder can ever be deleted (through a link in it neither)."""
        kind, _, n = key.partition(":")
        if not (n.isascii() and n.isdigit()):
            return None
        if kind == "photo":
            with self.faces.connect() as db:
                rows = db.execute("SELECT path FROM media WHERE id = ?", (int(n),)).fetchall()
            paths = [Path(r["path"]) for r in rows]
            if paths == [Path(f"deleted/{int(n)}")]:
                return []  # (deleting it for good was cut short)
        else:
            item = self._item(key) if kind == "doc" else None
            paths = [Path(f["path"]) for f in item["files"]] if item else []
        root = self.root.resolve()
        ours = paths and all(p.is_relative_to(self.root) and p.resolve().is_relative_to(root) for p in paths)
        return paths if ours else None

    def _item(self, key: str) -> dict | None:
        return next((i for i in self.store.items() if f"doc:{i['id']}" == key), None)

    def delete(self, username: str, keys) -> None:
        """Out of the site, for everyone. Only its owner can."""
        owners, deleted = self.store.owners(), self.store.deleted()
        if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
            raise Refused("Say what to delete.")
        for key in keys:
            if owners.get(key) != username or not (key in deleted or self._files(key)):
                raise Refused("You can only delete what you added here yourself.", 403)
        self.store.set_deleted(keys, username)

    def deleted_by(self, username: str) -> list[dict]:
        """What this person deleted and can put back, the last one first."""
        names = self.store.added_names(username)
        rows = [{"key": k, "name": names.get(k, ""), "kind": "image" if is_raw(names.get(k, "")) else kind_of(names.get(k, "")) or "document",
                 "at": d["at"], "until": d["at"] + DELETED_DAYS * 86400}
                for k, d in self.store.deleted().items() if d["by"] == username and not d["gone"]]
        return sorted(rows, key=lambda r: -r["at"])

    def _theirs(self, username: str, keys) -> list[str]:
        deleted = self.store.deleted()
        if not isinstance(keys, list) or not keys or not all(
                isinstance(k, str) and k in deleted and deleted[k]["by"] == username
                and not deleted[k]["gone"] for k in keys):
            raise Refused("That isn't in Recently deleted any more.", 410)
        return keys

    def put_back(self, username: str, keys) -> None:
        """Seen again by whoever saw it before."""
        with self._lock("deleting"):
            keys = self._theirs(username, keys)
            if not self.there():
                raise Refused(AWAY, 503)
            found = [self._files(key) for key in keys]
            if [] in found or not all(p.exists() for files in found for p in files or ()):
                # (Deleting it for good was cut short.)
                raise Refused("Its file is gone, so it can't be put back.", 410)
            self.store.set_deleted(keys, username, on=False)

    def deleted_picture(self, username: str, key: str) -> Path | None:
        """The small picture of a photo this person deleted, for them to know it by."""
        self._theirs(username, [key])
        photo = self.photos.catalog().get(int(key[6:])) if key.startswith("photo:") else None
        return photo and self.photos.picture(photo, "thumb")

    def erase(self, username: str, keys) -> None:
        """For good: the files, the pictures made of them, and what was written about them."""
        with self._lock("deleting"):
            for key in self._theirs(username, keys):
                if not self.there() or (
                        key.startswith("photo:") and not self.photos.can_forget(int(key[6:]))):
                    raise Refused(AWAY, 503)
                item = self._item(key)
                files = self._files(key)
                if files is None:
                    raise Refused("Its file isn't where it was added, so it is left alone.", 409)
                self.store.retire_places([self._place(p) for p in files])  # (before a name is free)
                for half in [h for p in files if kind_of(p.name) == "image" for h in self._half_of(p)]:
                    half.unlink(missing_ok=True)
                    self.photos.live_cached(str(half)).unlink(missing_ok=True)
                    with self.faces.connect(write=True) as db:
                        db.execute("UPDATE media SET path = 'deleted/' || id WHERE path = ?", (str(half),))
                for path in files:
                    path.unlink(missing_ok=True)
                if key.startswith("photo:"):
                    mid = int(key[6:])
                    self.photos.forget(mid)
                    with self.faces.connect(write=True) as db:
                        db.execute("DELETE FROM media_version WHERE media_id = ?", (mid,))
                        self.faces.forget_faces(db, mid)
                        # (The row stays, so its number is never another photo's.)
                        db.execute("UPDATE media SET hidden = 1, path = ? WHERE id = ?", (f"deleted/{mid}", mid))
                elif item and self.items:
                    self.items.forget(item)
                self.store.set_gone(key)
                forget(beside(self.store.path), [key])

    def expire(self) -> None:
        """What was deleted DELETED_DAYS ago goes for good."""
        old = time.time() - DELETED_DAYS * 86400
        for key, d in self.store.deleted().items():
            if not d["gone"] and d["at"] < old:
                try:
                    self.erase(d["by"], [key])
                except (Refused, OSError, sqlite3.Error) as exc:
                    print(f"add: {key} is not deleted for good yet: {exc}", flush=True)

    def right_days(self) -> int:
        """Photos and videos that came while the site didn't find exiftool went by their
        file's date, in the time of the computer the site runs on. Each that says itself when
        it was taken gets that, once; how many did. Only what still has that guess: nothing
        that says otherwise for another reason, and no date the family gave (site.db has
        those). What it was stays in faces.db (meta ``day_was:<media id>``)."""
        if self.store.setting("right_days"):
            return 0
        with self.faces.connect() as db:
            rows = db.execute("SELECT id, path, taken_at FROM media WHERE library LIKE 'Added by %'").fetchall()
        guessed, unseen = [], 0
        for r in rows:
            try:
                made = Path(r["path"]).stat().st_mtime
            except OSError:
                # (Deleted for good, or the share is away: then all of it is looked at again.)
                unseen += not self.there()
                continue
            if r["taken_at"] == time.strftime("%Y-%m-%d %H:%M:%S+00", time.localtime(made)):
                guessed.append(r)
        read: set[str] = set()
        says = dates_taken([r["path"] for r in guessed], guess=False, read=read)
        new = [(says[r["path"]], r) for r in guessed if says.get(r["path"], r["taken_at"]) != r["taken_at"]]
        if new:
            with self.faces.connect(write=True) as db:
                for day, r in new:
                    db.execute("INSERT OR IGNORE INTO meta (key, value) VALUES (?, ?)",
                               (f"day_was:{r['id']}", r["taken_at"]))
                    db.execute("UPDATE media SET taken_at = ? WHERE id = ? AND taken_at = ?",
                               (day, r["id"], r["taken_at"]))
            print(f"add: {len(new)} of {len(rows)} added photos and videos have the day they were taken now",
                  flush=True)
        if not unseen and all(r["path"] in read for r in guessed):  # (else the rest next time)
            self.store.set_setting("right_days", "1")
        return len(new)

    def keep_tidy(self) -> None:
        """In the background for as long as the site runs."""
        while True:
            for work in (self.catch_up, self.right_days, self.expire):
                try:
                    work()
                except (OSError, sqlite3.Error) as exc:
                    print(f"add: {exc}", flush=True)
            time.sleep(6 * 3600)

    # ---- into the library --------------------------------------------------------

    def finish(self, username: str, sent: str, data: dict | None = None) -> dict:
        """Everything is here: {key, again: whether they had it already, dated: whether it
        says itself when it is from (a photo that doesn't goes by its file's date, which
        for an old print is when it was scanned)}. Asked twice (an answer got lost), the
        second one hears the same. ``data``: {pieces, level, logins}: the SHA-256 of all
        the pieces' own (hex, one a line), so that what is here is what this sender has,
        and who may see it. A RAW that can't be opened is refused (415) like any picture, which may
        pass; with ``aside`` true here it is kept then, not shown. One that is kept that way
        (also as `start` said) answers {aside: True}, and is not remembered: sent once more
        because that answer got lost, it is still there once."""
        with self._lock(sent):
            known = self.store.added_as(username, sent)
            # (Its folder is the last thing to go: one that is still there means that
            # the site stopped before everyone was told, and that is done again.)
            if known and "place" not in self._about(self.root / SENDING / sent):
                return {"key": known, "again": False, "dated": self._dated(username, known)}
            folder, about = self._find(username, sent)
            if data and data.get("pieces") is not None:
                here = "\n".join(digest for _, digest in self._sums(folder))
                if hashlib.sha256(here.encode()).hexdigest() != data["pieces"]:
                    raise Refused("The file isn't all here yet.", 409, have=0)
            if data and data.get("level") is not None and not known:
                level, logins = self._who(username, data)
                about = {**about, "level": level, "logins": logins}
                self._write(folder, about)
            if "place" not in about:
                about = {**about, "sha256": self._read_back(folder, about)}
            if about.get("aside"):
                self._aside(username, folder)
                return {"aside": True}
            # (The same file under two names at once: the second waits, and hears that it is here.)
            with self._lock(f"{username} {about['sha256']}"):
                if (folder / "data").exists():  # (also when it was only noted where it would go)
                    key = self.store.added_key(username, about["size"], sha256=about["sha256"])
                    if key:
                        self._half(folder, about, key)
                        shutil.rmtree(folder, ignore_errors=True)
                        return {"key": key, "again": True}
                    if "place" not in about:
                        try:
                            about = {**about, **self._look(folder / "data", about)}
                        except Refused as exc:
                            if exc.status != 415 or not is_raw(about["name"]) or not (data and data.get("aside") is True):
                                raise
                            self._aside(username, folder)
                            return {"aside": True}
                    about = self._put(folder, about)
                self._half(folder, about)
                key = (self._as_document if about["kind"] == "document" else self._as_photo)(
                    username, sent, about, known)
                shutil.rmtree(folder, ignore_errors=True)
        return {"key": key, "again": False, "dated": self._dated(username, key, about)}

    def _dated(self, username: str, key: str, about: dict | None = None) -> bool:
        """Whether an added file says itself when it is from (``about``: what was seen as
        it came; without it, the file in its place is asked again)."""
        what, _, num = key.partition(":")
        if what == "doc":
            return date_from(self.store.added_names(username).get(key, ""))[0] is not None
        if about and "dated" in about:
            return about["dated"]
        with self.faces.connect() as db:
            row = db.execute("SELECT path FROM media WHERE id = ?", (int(num),)).fetchone()
        return bool(row and dates_taken([row["path"]], guess=False).get(row["path"]))

    def _read_back(self, folder: Path, about: dict) -> str:
        """The whole file's SHA-256, once every piece on the disk is the one that came."""
        whole, sums = hashlib.sha256(), self._sums(folder)
        if sum(n for n, _ in sums) != about["size"] or self._have(folder) != about["size"]:
            raise Refused("The file isn't all here yet.", 409, have=self._have(folder))
        with open(folder / "data", "rb") as f:
            for n, digest in sums:
                data = f.read(n)
                if hashlib.sha256(data).hexdigest() != digest:
                    (folder / "sums").unlink()  # (sent again from the start)
                    raise Refused("The file was damaged on the way.", 409, have=0)
                whole.update(data)
        return whole.hexdigest()

    def _look(self, data: Path, about: dict) -> dict:
        """What the file is, once it has proved to be that."""
        name = about["name"]
        kind, ext = "image" if is_raw(name) else kind_of(name), Path(name).suffix.lower()
        if about.get("modified"):
            with contextlib.suppress(OSError):
                os.utime(data, (about["modified"], about["modified"]))
        if kind == "document":
            with open(data, "rb") as f:
                start = f.read(4096)
            if not start.startswith(STARTS[ext]) if ext in STARTS else b"\0" in start:
                raise Refused("This file can't be opened: it isn't what its name says.", 415)
            return {"kind": kind}
        # (The converters go by a file's name.)
        named = data.with_name(f"look{ext}")
        with contextlib.suppress(FileNotFoundError):
            named.unlink()
        data.rename(named)
        try:
            with self._opening, tempfile.TemporaryDirectory() as tmp:
                out = Path(tmp) / "look.jpg"
                if kind == "image":
                    size = pictures.make_jpeg(named, out, 1600) and out.exists() and jpeg_size(out)
                else:
                    said = pictures.probe(named)
                    size = said.get("vcodec") and pictures.make_cover(named, out, 1600) and jpeg_size(out)
                if not size:
                    raise Refused(f"This {'picture' if kind == 'image' else 'video'} can't be opened.", 415)
            says = dates_taken([str(named)], guess=False).get(str(named))
            taken = says or dates_taken([str(named)]).get(str(named))
        finally:
            named.rename(data)
        return {"kind": kind, "taken": taken, "dated": bool(says), "w": size[0], "h": size[1]}

    def _place(self, path: Path) -> str:
        return path.relative_to(self.root).as_posix()

    def _put(self, folder: Path, about: dict) -> dict:
        """The file in its place. Where that will be is noted first: cut off in between,
        the file is still here, and `finish` puts it in its place (or in another, if
        that one was taken since)."""
        sub = Path(DOCUMENTS) if about["kind"] == "document" else \
            Path(PHOTOS) / ((about.get("taken") or "")[:4] or "No date")
        # (A login may begin with a dot: no hidden folder, and none above this one.)
        place = self.root / re.sub(r"^\.", "_", about["by"]) / sub
        with self._naming:
            place.mkdir(parents=True, exist_ok=True)
            waiting = folder / "motion"
            if about.get("half") and Path(about["half"]).exists() and not waiting.exists():
                Path(about["half"]).rename(waiting)  # (cut off between the two: chosen again together)
            stem, ext = os.path.splitext(about["name"])
            taken = {p.name.casefold() for p in place.iterdir()}
            # A picture and its moving half find each other by name, so no other picture may
            # share a name with a half that is there, nor a new half with a picture.
            halves = {_pair(t) for t in taken if kind_of(t) == "video"
                      and os.path.splitext(t)[0].endswith(HALF.casefold())}
            pairs = {_pair(t) for t in taken}
            picture = about["kind"] == "image"

            def free(name: str) -> bool:
                return not (name.casefold() in taken or (picture and _pair(name) in halves)
                            or ("motion" in about and _pair(name) in pairs)
                            or self.store.place_retired(self._place(place / name)))
            n, name = 1, about["name"]
            while not free(name):
                n += 1
                name = f"{stem} ({n}){ext}"
            about = {**about, "place": str(place / name)}
            if "motion" in about:
                about["half"] = str(half_name(place / name, about["motion"]))
            self._write(folder, about)
            # (The half first: from then on nothing else takes a name that goes with it.)
            if "motion" in about:
                waiting.rename(about["half"])
            (folder / "data").rename(place / name)
        return about

    def _half(self, folder: Path, about: dict, key: str | None = None) -> None:
        """The moving half of a Live Photo beside its picture (`_put` placed both; ``key``: a
        picture that was here already), listed as hidden: it is only ever seen through the
        picture, by whoever may see that. So one that was here and is shared doesn't get it:
        its owner shared a still."""
        if "motion" not in about:
            return
        if key is None:
            half = Path(about["half"])
        else:
            files = self._files(key) if key.startswith("photo:") else None
            if not files or not (folder / "motion").exists() or self._half_of(files[0]):
                return
            picture, half = files[0], half_name(files[0], about["motion"])
            alone = (self.store.visibility().get(key) or {}).get("level", "private") == "private"
            if alone:
                with self._naming:
                    alone = picture.exists() and not any(
                        _pair(p.name) == _pair(picture.name) and p.name != picture.name
                        for p in picture.parent.iterdir())
                    if alone:
                        (folder / "motion").rename(half)
            if not alone:  # (shared, moved, or another file has its name)
                return self._spare(about["by"], folder, about)
        with self.faces.connect(write=True) as db:
            self.faces.media_id(db, str(half), kind="video", library="Live Photos", hidden=1)

    def _spare(self, username: str, folder: Path, about: dict) -> None:
        """A moving half that can't be with its picture: kept with their other files."""
        place = self.root / re.sub(r"^\.", "_", username) / OTHER
        place.mkdir(parents=True, exist_ok=True)
        with self._naming:
            half, n = half_name(place / about["name"], about["motion"]), 1
            while half.exists():
                n += 1
                half = half_name(place / f"{Path(about['name']).stem} ({n}).x", about["motion"])
            (folder / "motion").rename(half)

    def _half_of(self, picture: Path) -> list[Path]:
        with self.faces.connect() as db:
            rows = db.execute("SELECT path FROM media WHERE kind = 'video' AND hidden = 1 AND path LIKE ? ESCAPE '!'",
                              (re.sub(r"([!%_])", r"!\1", str(half_name(picture, ""))) + "%",)).fetchall()
        return [Path(r["path"]) for r in rows
                if pictures.live_key(r["path"]) == pictures.live_key(str(picture))
                and Path(r["path"]).stem.casefold() == half_name(picture, "").name.casefold()]

    def _as_photo(self, username: str, sent: str, about: dict, known: str | None) -> str:
        if known:
            mid = int(known.split(":")[1])
        else:
            who = next((u["display_name"] for u in self.store.users() if u["username"] == username), username)
            with self.faces.connect(write=True) as db:
                mid = self.faces.media_id(db, about["place"], kind=about["kind"], library=f"Added by {who}",
                                          taken_at=about["taken"], width=about["w"], height=about["h"], hidden=1)
            self.store.set_added(sent, username, f"photo:{mid}", about)
        with self.faces.connect(write=True) as db:
            if about.get("brought"):  # (no faces are looked for in it: homevideo.site.newfaces)
                leave_alone(db, [mid], username)
            db.execute("UPDATE media SET hidden = 0 WHERE id = ?", (mid,))
        self.photos.take_in(mid)
        # (Not one of a whole library that this server fetches itself: the night's job makes those.)
        if about["kind"] == "video" and not about.get("brought"):
            self.photos.make_ready(mid)
        if self.new_faces is not None and not about.get("brought"):
            self.new_faces.came()
        return f"photo:{mid}"

    def _as_document(self, username: str, sent: str, about: dict, known: str | None) -> str:
        if known:
            return known
        date, approximate = date_from(about["name"])
        return self.store.set_added(sent, username, None, about, document={
            "title": title_from(about["name"]), "date": date, "approximate": approximate,
            "file": {"path": about["place"], "mime": DOCUMENT_MIME[Path(about["name"]).suffix.lower()],
                     "bytes": about["size"], "sha256": about["sha256"]}})
