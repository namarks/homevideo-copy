"""Which code is running, for deploys and for telling a page it is out of date.

``code_commit`` reads the commit a checkout (or a ``git worktree``) is on straight
from its ``.git`` files, without running git. ``static_version`` is a short hash of
the page's own files: it changes exactly when a browser needs new ones.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

# (The page itself counts: a deploy that only changes index.html must reach open tabs too.)
# (Leaflet, the map's code, is loaded only when a map is opened, by the same version.)
PAGE_FILES = ("index.html", "app.css", "leaflet.js", "leaflet.css", "hls.js", "welcome.svg")
SCRIPTS = "js"  # the page's scripts: every .js file in this folder of ``static``
_static_cache: dict[tuple, str] = {}


def _git_dir(start: Path) -> Path | None:
    for folder in [start, *start.parents]:
        dot = folder / ".git"
        if dot.is_dir():
            return dot
        if dot.is_file():  # a worktree: ".git" names the real folder
            found = re.match(r"gitdir:\s*(.+)", dot.read_text(errors="replace").strip())
            if found:
                target = Path(found.group(1))
                return target if target.is_absolute() else (folder / target).resolve()
    return None


def code_commit(start: Path | None = None) -> str | None:
    """The commit checked out at ``start`` (default: this package), or None when
    it isn't a git checkout (an installed copy) or can't be read."""
    try:
        git = _git_dir(Path(start or __file__).resolve())
        if git is None:
            return None
        head = (git / "HEAD").read_text().strip()
        if not head.startswith("ref:"):
            return head if re.fullmatch(r"[0-9a-f]{40,64}", head) else None
        ref = head[4:].strip()
        # A worktree keeps branches in the main checkout's folder ("commondir").
        common = git / "commondir"
        roots = [git]
        if common.is_file():
            roots.append((git / common.read_text().strip()).resolve())
        for root in roots:
            if (root / ref).is_file():
                return (root / ref).read_text().strip() or None
            packed = root / "packed-refs"
            if packed.is_file():
                for line in packed.read_text().splitlines():
                    sha, _, name = line.partition(" ")
                    if name == ref:
                        return sha
    except OSError:
        pass
    return None


def page_scripts(folder: Path) -> list[Path]:
    """The page's script files (browser modules), in name order."""
    return sorted((folder / SCRIPTS).glob("*.js"))


def static_version(folder: Path) -> str:
    """Ten hex digits that change whenever one of the page's files does."""
    files = [folder / name for name in PAGE_FILES] + page_scripts(folder)
    stats = tuple((str(f), s.st_mtime_ns, s.st_size) for f in files for s in [f.stat()])
    if stats not in _static_cache:
        digest = hashlib.sha1()
        for f in files:
            digest.update(f.read_bytes())
        _static_cache.clear()
        _static_cache[stats] = digest.hexdigest()[:10]
    return _static_cache[stats]
