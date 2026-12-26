"""Family recipes on the site (``serve --recipes-root DIR``).

The recipes stay plain folders on the NAS (``homevideo.recipes``: recipe.json in
schema.org form, recipe.md, pictures); the site only reads them, so the files are
the master copy and any other app can use them too. Each recipe is an item
"recipe:<folder name>" in the one library, with the same visibility rules as
everything else (no rule = admins only). ``GET /api/recipes`` gives the recipes a
login may see as schema.org JSON-LD for apps.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

from ..recipes import _image_urls, _names, load_all
from .photos import PDF_RENDER, SIZES, make_jpeg

SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
DATE = re.compile(r"^\d{4}(-\d{2}(-\d{2})?)?")
MIMES = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".gif": "image/gif", ".webp": "image/webp", ".heic": "image/heic",
         ".tif": "image/tiff", ".tiff": "image/tiff", ".pdf": "application/pdf"}


class Recipes:
    RESCAN = 30.0  # seconds a read of the folders is reused

    def __init__(self, roots: list[Path], cache_dir: Path):
        self.roots = [Path(r).expanduser().resolve() for r in roots]
        self.cache_dir = Path(cache_dir)
        self._lock = threading.Lock()
        self._keys: dict[str, threading.Lock] = {}
        self._slots = threading.Semaphore(2)
        self._at = 0.0
        self._cat: dict[str, tuple[Path, dict]] = {}

    def catalog(self) -> dict[str, tuple[Path, dict]]:
        """{folder name: (folder, recipe)}, read again at most every RESCAN s.
        A name in two roots: the first root's."""
        with self._lock:
            if time.monotonic() - self._at > self.RESCAN:
                cat: dict[str, tuple[Path, dict]] = {}
                for root in self.roots:
                    for folder, recipe in load_all(root):
                        if SLUG.match(folder.name) and folder.name not in cat:
                            cat[folder.name] = (folder, recipe)
                self._cat = dict(sorted(cat.items(), key=lambda kv: kv[1][1]["name"].lower()))
                self._at = time.monotonic()
            return self._cat

    def forget(self) -> None:
        with self._lock:
            self._at = 0.0

    def get(self, slug: str) -> tuple[Path, dict] | None:
        return self.catalog().get(slug) if SLUG.match(slug or "") else None

    @staticmethod
    def local_pictures(folder: Path, recipe: dict) -> list[str]:
        """Picture files named in ``image`` that really are in the folder."""
        out = []
        for name in _image_urls(recipe.get("image")):
            if "://" in name or "/" in name or "\\" in name or name.startswith("."):
                continue
            if Path(name).suffix.lower() in MIMES and (folder / name).is_file() \
                    and _under((folder / name).resolve(), folder.resolve()):
                out.append(name)
        return out

    @staticmethod
    def people(recipe: dict) -> list[str]:
        """Who the recipe came from: its Person authors."""
        a = recipe.get("author")
        items = a if isinstance(a, list) else [a] if a else []
        return [n for n in _names([x for x in items
                                   if not (isinstance(x, dict) and x.get("@type") == "Organization")])
                if n]

    def row(self, slug: str, folder: Path, recipe: dict) -> dict:
        """A light row for the one grid (search reads description + ingredients)."""
        date = next((recipe[k] for k in ("datePublished",)
                     if isinstance(recipe.get(k), str) and DATE.match(recipe[k])), None)
        words = [recipe.get("description") or ""] + list(recipe.get("recipeIngredient") or [])
        for k in ("recipeCategory", "recipeCuisine", "keywords"):
            v = recipe.get(k)
            words += v if isinstance(v, list) else [v] if v else []
        pics = self.local_pictures(folder, recipe)
        return {"key": f"recipe:{slug}", "kind": "recipe", "id": slug,
                "title": recipe["name"], "date": DATE.match(date).group(0) if date else None,
                "approximate": False, "people": self.people(recipe),
                "description": " · ".join(str(w) for w in words if w),
                "pictures": len(pics)}

    def full(self, slug: str, base: str = "") -> dict | None:
        """The recipe as saved, with its pictures as addresses on this site."""
        found = self.get(slug)
        if found is None:
            return None
        folder, recipe = found
        out = dict(recipe)
        local = self.local_pictures(folder, recipe)
        web = [u for u in _image_urls(recipe.get("image")) if "://" in u]
        pics = [f"{base}/media/recipe/{quote(slug)}/file/{quote(n)}" for n in local]
        if pics or web:
            out["image"] = pics + web
        else:
            out.pop("image", None)
        out["identifier"] = f"recipe:{slug}"
        return out

    def file(self, slug: str, name: str) -> tuple[Path, str] | None:
        found = self.get(slug)
        if found is None:
            return None
        folder, recipe = found
        if name not in self.local_pictures(folder, recipe):
            return None
        # Only a file really inside this recipe's own folder: a link to another
        # recipe's picture would show it under this recipe's sharing.
        path = (folder / name).resolve()
        if not _under(path, folder.resolve()) or not any(_under(path, r) for r in self.roots):
            return None
        return path, MIMES[path.suffix.lower()]

    def picture(self, slug: str, size: str, index: int = 0) -> Path | None:
        """A JPEG of the recipe's ``index``-th picture (a photo of the dish or a
        scan of the card; PDF and TIFF scans too, which browsers can't show)."""
        if size not in SIZES:
            return None
        found = self.get(slug)
        if found is None:
            return None
        folder, recipe = found
        pics = self.local_pictures(folder, recipe)
        if not 0 <= index < len(pics):
            return None
        hit = self.file(slug, pics[index])
        if hit is None:
            return None
        src = hit[0]
        st = src.stat()
        how = f"|{PDF_RENDER}" if src.suffix.lower() == ".pdf" else ""  # drawn anew when that changes
        key = hashlib.sha256(f"{src}|{st.st_size}|{st.st_mtime_ns}|{size}{how}".encode()).hexdigest()
        out = self.cache_dir / "recipes" / size / key[:2] / f"{key}.jpg"
        if out.exists():
            return out
        with self._lock:
            lock = self._keys.setdefault(key, threading.Lock())
        with lock, self._slots:
            if out.exists():
                return out
            out.parent.mkdir(parents=True, exist_ok=True)
            fd, name = tempfile.mkstemp(dir=out.parent, prefix=key[:12], suffix=".part.jpg")
            os.close(fd)
            tmp = Path(name)
            if not make_jpeg(src, tmp, SIZES[size]) or not tmp.exists() \
                    or tmp.stat().st_size == 0:
                tmp.unlink(missing_ok=True)
                return None
            tmp.replace(out)
        return out


def _under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False
