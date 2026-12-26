"""Map pictures (tiles) for the library's map, fetched by the server and kept.

The page never talks to the map's server itself: it asks this site for
``/map/tile/<z>/<x>/<y>.png``, and the site fetches the tile once from the
address ``serve --map-tiles`` names (OpenStreetMap's by default), keeps it in
the picture cache and answers from there afterwards. So the page's strict
Content-Security-Policy stays as it is, the family's own addresses are never
shown to the map's server, and an area looked at before works without it.

OpenStreetMap's tiles are free for light use like one family's site, as long as
they are kept once fetched, the request says which program asks, and the map
says "© OpenStreetMap contributors" (https://operations.osmfoundation.org/policies/tiles/).
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_TILES = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"
DEFAULT_CREDIT = '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
MAX_ZOOM = 19
KEEP_DAYS = 60  # a kept tile is fetched again after this, when the server answers
AGENT = "homevideo-site/0.1 (family photo and video map; tiles kept once fetched)"


class Tiles:
    """Tiles from ``template`` ("https://.../{z}/{x}/{y}.png"), kept under ``cache``."""

    def __init__(self, template: str, cache: Path, credit: str = DEFAULT_CREDIT,
                 fetch=None):
        if not all(f"{{{k}}}" in template for k in "zxy"):
            raise ValueError("the map tile address needs {z}, {x} and {y}")
        self.template = template
        self._source = hashlib.sha256(template.encode()).hexdigest()[:12]
        self.cache = Path(cache)
        self.credit = credit
        self._fetch = fetch or self._download
        self._slots = threading.Semaphore(4)  # at most 4 fetches at once
        self._failed_at = 0.0  # the map's server was not reachable

    @staticmethod
    def valid(z: int, x: int, y: int) -> bool:
        return 0 <= z <= MAX_ZOOM and 0 <= x < 2 ** z and 0 <= y < 2 ** z

    def path(self, z: int, x: int, y: int) -> Path:
        # (Kept apart per tile server: another --map-tiles starts afresh rather
        # than mixing its pictures with the last one's under its own credit.)
        return self.cache / self._source / str(z) / str(x) / f"{y}.png"

    def get(self, z: int, x: int, y: int) -> bytes | None:
        """The tile's picture, or None when it can't be had (bad numbers, the map's
        server unreachable and the tile never kept)."""
        if not self.valid(z, x, y):
            return None
        path = self.path(z, x, y)
        kept = None
        try:
            kept = path.read_bytes()
            if time.time() - path.stat().st_mtime < KEEP_DAYS * 86400:
                return kept
        except OSError:
            pass
        # (Unreachable a moment ago: answer with what is kept, without waiting again.)
        if time.time() - self._failed_at < 30:
            return kept
        with self._slots:
            try:
                body = self._fetch(self.template.format(z=z, x=x, y=y))
            except (OSError, ValueError):
                self._failed_at = time.time()
                return kept
        if not body:
            return kept
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}")
            tmp.write_bytes(body)
            os.replace(tmp, path)
        except OSError:
            pass  # (a full disk still shows the map, just not kept)
        return body

    @staticmethod
    def _download(url: str) -> bytes:
        req = urllib.request.Request(url, headers={"User-Agent": AGENT})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                ctype = r.headers.get("Content-Type", "")
                body = r.read(2_000_000)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:  # (no tile there: the sea beyond the map's edge)
                return b""
            raise OSError(str(exc)) from exc
        if not ctype.startswith("image/"):
            raise ValueError(f"not a picture: {ctype}")
        return body
