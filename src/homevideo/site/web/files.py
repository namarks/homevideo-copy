"""Sending files: the page's own files, keyframes, videos (with byte ranges).

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations

import html
import mimetypes
import os
import re
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from ..version import SCRIPTS, page_scripts, static_version
from .common import CHUNK, STATIC, site_words


class Files:
    """Files out."""

    def static(self, name: str, script: str | None = None):
        """A page file. ``script``: one of the page's scripts (static/js), asked
        for under the version the page named."""
        folder = STATIC if script is None else STATIC / SCRIPTS
        if (not re.fullmatch(r"[\w.-]+", name) or not (folder / name).is_file()
            or (script is not None and not name.endswith(".js"))
            or name.lower() == "icloud.html"):  # (only at its own address, with its own rules: web/icloud.py)
            return self.error(404, "not found")
        before = static_version(STATIC)
        body = (folder / name).read_bytes()
        version = static_version(STATIC)
        if name == "index.html":
            for mark, text in site_words(self.app.store.setting).items():
                body = body.replace(f"__SITE_{mark}__".encode(), html.escape(text).encode())
            # The page names its files by version, so a browser can keep them for
            # good and still never run old code against a new page.
            # Its scripts import each other, some five deep: named here, they are all
            # asked for at once instead of one layer after the other.
            body = body.replace(b"<!-- scripts -->", "\n".join(
                f'<link rel="modulepreload" href="/static/v/{version}/{f.name}">'
                for f in page_scripts(STATIC)).encode())
            body = body.replace(b"__SITE_VERSION__", version.encode())
        asked = script if script is not None else \
            parse_qs(urlsplit(self.path).query).get("v", [""])[0]
        # (Kept for good only when the files did not change while this one was
        # read: a deploy in between must not pin old code under the new version.)
        forever = name != "index.html" and asked == version == before
        # (A module script is only run when it is served as JavaScript.)
        ctype = "text/javascript" if script is not None else \
            mimetypes.guess_type(name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8"
                         if ctype.startswith("text/") or ctype.endswith("javascript")
                         else ctype)
        self.send_header("Cache-Control", "public, max-age=31536000, immutable"
                         if forever else "no-cache")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if name == "index.html":
            # (blob: is how hls.js feeds the player and how Add shows the photos someone
            # just chose from their own phone; data: is the player's empty subtitle tracks.)
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; img-src 'self' data: blob:; media-src 'self' data: blob:;"
                             " style-src 'self'; script-src 'self'; frame-ancestors 'none'")
            self.send_header("Referrer-Policy", "same-origin")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def thumb(self, sid: str, index: str, kind: str = "_thumbs"):
        scene = self.app.visible_scene(sid)
        if scene is None or not index.isdigit() or int(index) >= len(scene[kind]):
            return self.error(404, "not found")
        path = scene[kind][int(index)]
        if not path:
            return self.error(404, "no keyframe")
        path = Path(path)
        try:
            path.resolve().relative_to(self.app.library.out_root.resolve())
            body = path.read_bytes()
        except (ValueError, OSError):
            return self.error(404, "not found")
        self.send_response(200)
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Cache-Control", "private, max-age=86400")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def video(self, sid: str):
        scene = self.app.visible_scene(sid)
        path = scene and scene["_video"]
        if not path:
            return self.error(404, "not found")
        return self.send_file(path)

    def map_tile(self, zxy: list[str]):
        """A map picture (homevideo.site.maptiles): ``<z>/<x>/<y>.png``."""
        tiles = self.app.tiles
        y = zxy[2][:-4] if zxy[2].endswith(".png") else ""
        if tiles is None or not all(re.fullmatch(r"\d{1,7}", v) for v in (zxy[0], zxy[1], y)):
            return self.error(404, "not found")
        body = tiles.get(int(zxy[0]), int(zxy[1]), int(y))
        if not body:
            return self.error(404, "no map picture here")
        ctype = ("image/jpeg" if body[:3] == b"\xff\xd8\xff" else
                 "image/webp" if body[8:12] == b"WEBP" else "image/png")
        return self.send_bytes(body, ctype, "private, max-age=604800")

    def send_bytes(self, body: bytes, ctype: str, cache: str, etag: str | None = None):
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", cache)
        if etag:
            self.send_header("ETag", etag)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_file(self, path, ctype: str | None = None, name: str | None = None):
        """A video file (or an item's file: ``ctype``, ``name``), with byte ranges
        so players can seek. Its ETag lets a download that was cut off carry on
        from there: without one, Apple's downloader starts again from nothing."""
        try:
            handle = open(path, "rb")
        except OSError:
            return self.error(503, "file not reachable (is the NAS mounted?)")
        with handle:
            stat = os.fstat(handle.fileno())
            size = stat.st_size
            etag = f'"{size:x}-{stat.st_mtime_ns:x}"'
            start, end = 0, size - 1
            status = 200
            wanted = self.headers.get("Range")
            if self.headers.get("If-Range", etag) != etag:
                wanted = None  # the file changed since that part was fetched: all of it, from the start
            if wanted:
                m = re.fullmatch(r"bytes=(\d*)-(\d*)", wanted.strip())
                if not m or (not m.group(1) and not m.group(2)):
                    return self.error(416, "bad range")
                if m.group(1):
                    start = int(m.group(1))
                    end = min(int(m.group(2)), size - 1) if m.group(2) else size - 1
                else:  # last N bytes
                    start = max(0, size - int(m.group(2)))
                if start > end or start >= size:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                status = 206
            ctype = ctype or ("video/quicktime" if str(path).lower().endswith(".mov")
                              else "video/mp4")
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            if name:
                self.send_header("Content-Disposition",
                                 f"inline; filename*=UTF-8''{quote(name)}")
                self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "private, max-age=3600")
            self.send_header("Content-Length", str(end - start + 1))
            if status == 206:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            if self.command == "HEAD":
                return
            handle.seek(start)
            left = end - start + 1
            while left > 0:
                chunk = handle.read(min(CHUNK, left))
                if not chunk:
                    break
                self.wfile.write(chunk)
                left -= len(chunk)
