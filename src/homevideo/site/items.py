"""Family items that no other source holds: documents now (scans of records,
letters, certificates), later audio and more (``serve --items-root DIR``).

The items live in site.db (``item``, ``item_file``, ``item_person``); their files
stay where an importer put them on the NAS, arranged by source (for example
photo-library/Family documents/Gilbert Calloway/<source folder>/). The site serves a
file only when it sits under one of the item roots, and only to a login that may
see the item (``Access``: no rule = admins only). Pictures of an item (its first
file: an image, or a PDF's first page) and of each page of its PDFs are JPEGs made
once and cached.

``import_dir`` adds every file under a folder as one item each: title from the
file name, a year in the name as an approximate date, the folder as its source,
the people given; a file already imported (same sha256) is skipped, so running
it again only adds what is new.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import unicodedata
from pathlib import Path

from .photos import PDF_RENDER, SIZES, make_jpeg, pdf_jpeg, poppler, stamp, unless_deleted

MIME = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg", ".gif": "image/gif", ".tif": "image/tiff",
        ".tiff": "image/tiff", ".heic": "image/heic", ".webp": "image/webp"}
PICTURE_MIMES = {"application/pdf", "image/png", "image/jpeg", "image/gif", "image/tiff",
                 "image/heic", "image/webp"}


class Items:
    def __init__(self, store, roots: list[Path], cache_dir: Path):
        self.store = store
        self.roots = [Path(r).expanduser().resolve() for r in roots]
        self.cache_dir = Path(cache_dir)
        self._lock = threading.Lock()
        self._keys: dict[str, threading.Lock] = {}
        self._slots = threading.Semaphore(2)
        self._under: dict[tuple, bool] = {}  # (path, how many roots) -> under_roots(path)
        self._pages: dict[tuple, int] = {}  # (path, sha256, stamp) -> how many pages

    def under_roots(self, path) -> bool:
        # (Asked of every file each time the documents are listed: the answer is kept,
        # since comparing paths part by part was most of the work of a listing.)
        key = (str(path), len(self.roots))
        known = self._under.get(key)
        if known is None:
            p = Path(path)
            known = self._under[key] = any(p.is_relative_to(root) for root in self.roots)
        return known

    def listed(self, item_id: int | None = None) -> list[dict]:
        """The items whose files are all under the item roots (others aren't served);
        ``item_id``: of that one only."""
        return [i for i in self.store.items(item_id)
                if i["files"] and all(self.under_roots(f["path"]) for f in i["files"])]

    def served(self, path) -> Path | None:
        """The file itself when it really sits under a root: a symlink (or a folder
        link on the way) pointing elsewhere is never followed out of the roots."""
        try:
            real = Path(path).resolve(strict=True)
        except (OSError, RuntimeError):
            return None
        return real if self.under_roots(real) else None

    def file(self, item: dict, n: int) -> tuple[Path, str] | None:
        f = next((f for f in item["files"] if f["n"] == n), None)
        if f is None or not self.under_roots(f["path"]):
            return None
        path = self.served(f["path"])
        if path is None:
            return None
        return (path, f["mime"]) if path.is_file() else None

    def picture_cached(self, f: dict, size: str) -> Path:
        """Where the JPEG of file row ``f`` at ``size`` is kept (keyed on its path
        and contents; a PDF also on how it is drawn)."""
        src = Path(f["path"])
        how = f"|{PDF_RENDER}" if src.suffix.lower() == ".pdf" else ""  # drawn anew when that changes
        key = hashlib.sha256(f"{src}|{f.get('sha256')}|{size}{how}".encode()).hexdigest()
        return self.cache_dir / "items" / size / key[:2] / f"{key}.jpg"

    def text_cached(self, f: dict) -> Path:
        """Where the words read from file row ``f`` are kept."""
        key = hashlib.sha256(f"{f['path']}|{f.get('sha256')}|text".encode()).hexdigest()
        return self.cache_dir / "items" / "text" / key[:2] / f"{key}.txt"

    def pages_cached(self, f: dict) -> Path:
        """The folder where the pages of the PDF of file row ``f`` are kept, each as
        ``<page>.jpg``."""
        key = hashlib.sha256(f"{f['path']}|{f.get('sha256')}|pages|{PDF_RENDER}".encode()).hexdigest()
        return self.cache_dir / "items" / "pages" / key[:2] / key

    def forget(self, item: dict) -> None:
        """What was made of the files of an item that is gone for good."""
        for f in item["files"]:
            shutil.rmtree(self.pages_cached(f), ignore_errors=True)
            for path in (*(self.picture_cached(f, size) for size in SIZES), self.text_cached(f)):
                path.unlink(missing_ok=True)

    def picture(self, item: dict, size: str) -> Path | None:
        """A JPEG of the item's first file that is a picture or a PDF."""
        if size not in SIZES:
            return None
        f = next((f for f in item["files"] if f["mime"] in PICTURE_MIMES), None)
        if f is None or not self.under_roots(f["path"]):
            return None
        return self._made(f, self.picture_cached(f, size),
                          lambda src, tmp: make_jpeg(src, tmp, SIZES[size]))

    def pages(self, item: dict, n: int) -> int:
        """How many pages the item's n-th file has: 1 for a picture, 0 for what has no
        picture (or no such file); a PDF nothing here can count has the one that can be shown."""
        f = next((f for f in item["files"] if f["n"] == n), None)
        if f is None or f["mime"] not in PICTURE_MIMES or not self.under_roots(f["path"]):
            return 0
        src = self.served(f["path"])
        if src is None or not src.is_file():
            return 0
        if f["mime"] != "application/pdf":
            return 1
        key = (str(src), f.get("sha256"), stamp(src))
        if key not in self._pages:
            count = pdf_pages(src)
            if count is None:
                return 1
            self._pages[key] = count
        return self._pages[key]

    def page(self, item: dict, n: int, page: int) -> Path | None:
        """A JPEG of one page (from 1) of the item's n-th file, large enough to read."""
        if not 1 <= page <= self.pages(item, n):
            return None
        f = next(f for f in item["files"] if f["n"] == n)
        first = next(f for f in item["files"] if f["mime"] in PICTURE_MIMES)
        if page == 1 and f is first:
            return self.picture(item, "large")  # (made already, as a rule)
        edge = SIZES["large"]
        return self._made(f, self.pages_cached(f) / f"{page}.jpg", lambda src, tmp: (
            make_jpeg(src, tmp, edge) if page == 1 else pdf_jpeg(src, tmp, edge, page)))

    def _made(self, f: dict, out: Path, make) -> Path | None:
        """``out``, made of file row ``f`` by ``make(src, tmp)`` the first time."""
        src, key = Path(f["path"]), str(out)
        if out.exists():
            return out
        with self._lock:
            lock = self._keys.setdefault(key, threading.Lock())
        with lock, self._slots:
            if out.exists():
                return out
            src = self.served(src)  # made only from a file really under a root
            if src is None or not src.is_file():
                return None
            out.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(dir=out.parent, prefix=out.stem[:12], suffix=".part.jpg")
            os.close(fd)
            tmp = Path(name)
            before = stamp(src)
            if not make(src, tmp) or not tmp.exists() or tmp.stat().st_size == 0:
                tmp.unlink(missing_ok=True)
                return None
            tmp.replace(out)
            if not unless_deleted(src, before, out):
                return None
        return out

    def text(self, item: dict, n: int) -> str | None:
        """The words in the item's n-th file, when it is a PDF with a text layer (a
        typed transcription or translation; a scan of handwriting has none) or a
        text file: read once (``pdftotext``, else macOS PDFKit) and kept beside the
        pictures. "" when there is no text; None when there is no such file."""
        f = next((f for f in item["files"] if f["n"] == n), None)
        if f is None or f["mime"] not in TEXT_MIMES or not self.under_roots(f["path"]):
            return None
        out = self.text_cached(f)
        key = out.stem
        if out.exists():
            return out.read_text(encoding="utf-8")
        with self._lock:
            lock = self._keys.setdefault(key, threading.Lock())
        with lock, self._slots:
            if out.exists():
                return out.read_text(encoding="utf-8")
            src = self.served(f["path"])
            if src is None or not src.is_file():
                return None
            before = stamp(src)
            if f["mime"] == "application/pdf":
                words = pdf_text(src)
                if words is None:  # no way to read PDFs here: try again later
                    return ""
            else:
                words = src.read_bytes()[:MAX_TEXT].decode("utf-8", "replace")
            words = tidy_text(words)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_suffix(".part")
            tmp.write_text(words, encoding="utf-8")
            tmp.replace(out)
            if not unless_deleted(src, before, out):
                return None
        return words


TEXT_MIMES = {"application/pdf", "text/plain", "text/markdown"}
MAX_TEXT = 400_000  # characters kept of one file's text

# PDFKit through JavaScript for Automation: on every Mac, nothing to install.
_JXA = """ObjC.import('PDFKit');
function run(argv) {
  const doc = $.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));
  if (!doc || doc.isNil()) return "";
  const s = doc.string;
  return (!s || s.isNil()) ? "" : s.js;
}"""


def pdf_pages(src: Path) -> int | None:
    """How many pages a PDF has; None when nothing here can say (``pdfinfo`` comes
    with ``pdftoppm``, which draws every page after the first)."""
    exe = poppler("pdfinfo")
    if not exe:
        return None
    try:
        done = subprocess.run([exe, str(src)], capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=60, check=True)
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(rb"^Pages:\s+(\d+)", done.stdout, re.M)
    return int(m.group(1)) if m else None


def pdf_text(src: Path) -> str | None:
    """A PDF's text layer ("" for a scan without one); None when nothing here can
    read PDFs."""
    tools = []
    exe = poppler("pdftotext")
    if exe:
        tools.append([exe, "-enc", "UTF-8", "-nopgbrk", str(src), "-"])
    if Path("/usr/bin/osascript").exists():
        tools.append(["/usr/bin/osascript", "-l", "JavaScript", "-e", _JXA, str(src)])
    for cmd in tools:
        try:
            done = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=60, check=True)
        except (OSError, subprocess.SubprocessError):
            continue
        return done.stdout.decode("utf-8", "replace")
    return None


def tidy_text(text: str) -> str:
    """Readable on any screen: a PDF's lines are joined back into paragraphs (a line
    filling most of the page width ran on into the next), trailing spaces off, runs of
    blank lines cut to one, capped at MAX_TEXT."""
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    widths = sorted(len(ln) for ln in lines if ln.strip())
    full = widths[int(len(widths) * 0.9)] if len(widths) >= 5 else 0
    out, blank, joining = [], False, False
    for ln in lines:
        if not ln.strip():
            if not blank and out:
                out.append("")
            blank, joining = True, False
            continue
        if joining:
            out[-1] = f"{out[-1]} {ln.strip()}"
        else:
            out.append(ln)
        blank = False
        # Ran on: nearly a full line, and not the end of a sentence's paragraph.
        joining = bool(full) and len(ln) >= 0.8 * full and not ln.endswith((":", "!"))
    return "\n".join(out).strip()[:MAX_TEXT]


# ---- importing a folder ----------------------------------------------------------

YEAR = re.compile(r"(?<!\d)(1[89]\d\d|20[0-2]\d)(?!\d)")


def title_from(name: str) -> str:
    stem = Path(name).stem
    return " ".join(re.sub(r"[_]+", " ", stem).split()) or stem


def year_from(name: str) -> str | None:
    m = YEAR.search(Path(name).stem)
    return m.group(1) if m else None


MONTHS = {m: i for i, names in enumerate([
    ("jan", "january", "januar", "janvier"), ("feb", "february", "februar", "fevrier"),
    ("mar", "march", "märz", "maerz", "marz", "mars"), ("apr", "april", "avril"),
    ("may", "mai"), ("jun", "june", "juni", "juin"), ("jul", "july", "juli", "juillet"),
    ("aug", "august", "aout"), ("sep", "sept", "september", "septembre"),
    ("oct", "october", "oktober", "okt", "octobre"), ("nov", "november", "novembre"),
    ("dec", "december", "dezember", "dez", "decembre")], start=1) for m in names}
_Y = r"(1[89]\d\d|20[0-2]\d)"
_MON = r"([A-Za-z]{3,9})\.?"  # matched on accent-folded text
_S = r"[\s_]+"  # words may be split by spaces or underscores
DATE_PATTERNS = [  # (regex, order of the groups): first match wins
    (re.compile(rf"(?<!\d){_Y}[-_.](\d{{1,2}})[-_.](\d{{1,2}})(?!\d)"), "ymd"),
    (re.compile(rf"(?<!\d)(\d{{1,2}})[-_.](\d{{1,2}})[-_.]{_Y}(?!\d)"), "mdy"),
    (re.compile(rf"(?<![A-Za-z]){_MON}{_S}(\d{{1,2}}),?{_S}{_Y}(?!\d)"), "Mdy"),
    (re.compile(rf"(?<!\d)(\d{{1,2}})\.?{_S}{_MON}{_S}{_Y}(?!\d)"), "dMy"),
    (re.compile(rf"(?<!\d){_Y}[-_.](\d{{1,2}})(?![-_.]?\d)"), "ym"),
    (re.compile(rf"(?<![A-Za-z]){_MON},?{_S}{_Y}(?!\d)"), "My"),
]


def fold_accents(text: str) -> str:
    """février -> fevrier, März -> Marz, août -> aout; also evens out the
    decomposed accents macOS gives in file names."""
    return "".join(c for c in unicodedata.normalize("NFKD", text)
                   if not unicodedata.combining(c))


def date_from(name: str) -> tuple[str | None, bool]:
    """The date a file name gives, as (partial ISO date, approximate): a full or
    month date written in the name counts as known; a bare year is "about"."""
    stem = fold_accents(Path(name).stem)
    rejected: list[tuple[int, int]] = []  # impossible dates: no part of them counts
    for rx, order in DATE_PATTERNS:
        for m in rx.finditer(stem):
            if any(m.start() < b and a < m.end() for a, b in rejected):
                continue
            g = dict(zip(order.replace("M", "n"), m.groups()))
            if "n" in g:
                month = MONTHS.get(g["n"].lower().rstrip("."))
                if month is None:
                    continue
            else:
                month = int(g["m"])
            year = int(g["y"])
            if not 1 <= month <= 12:
                rejected.append(m.span())
                continue
            if "d" in g:
                day = int(g["d"])
                try:
                    datetime.date(year, month, day)
                except ValueError:
                    rejected.append(m.span())
                    continue
                return f"{year:04d}-{month:02d}-{day:02d}", False
            return f"{year:04d}-{month:02d}", False
    year = year_from(name)
    return (year, True) if year else (None, False)


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def import_dir(store, folder: Path, *, kind: str, people: list[str], username: str,
               source_prefix: str = "", dry_run: bool = False) -> dict:
    """Add each viewable file under ``folder`` as an item. Uses ``manifest.json``
    in ``folder`` (a list of {folder, name, sha256}) to avoid reading files again
    when it is there. Returns {"added": [...], "skipped": [...], "unsupported": [...]}."""
    folder = Path(folder).expanduser().resolve()  # stored paths must match --items-root
    known: dict[str, str] = {}
    manifest = folder / "manifest.json"
    if manifest.is_file():
        try:
            data = json.loads(manifest.read_text())
            for e in data.get("files", data) if isinstance(data, dict) else data:
                if isinstance(e, dict) and e.get("sha256") and e.get("name"):
                    known[str(Path(e.get("folder") or "") / e["name"])] = e["sha256"]
        except (ValueError, OSError):
            known = {}
    added, skipped, unsupported = [], [], []
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()):
        rel = path.relative_to(folder)
        if path.name == "manifest.json" or path.name.startswith("."):
            continue
        mime = MIME.get(path.suffix.lower())
        if mime is None:
            unsupported.append(str(rel))
            continue
        sha = known.get(str(rel)) or sha256_of(path)
        if store.item_by_sha(sha) is not None:
            skipped.append(str(rel))
            continue
        source = " / ".join(x for x in (source_prefix, *rel.parent.parts) if x) or None
        date, approximate = date_from(path.name)
        entry = {"file": str(rel), "title": title_from(path.name), "date": date,
                 "approximate": approximate, "source": source}
        if not dry_run:
            entry["id"] = store.add_item(
                kind, entry["title"],
                [{"path": str(path), "mime": mime, "bytes": path.stat().st_size, "sha256": sha}],
                username, date=date, approximate=approximate,
                source=source, people=people)
        added.append(entry)
    return {"added": added, "skipped": skipped, "unsupported": unsupported}
