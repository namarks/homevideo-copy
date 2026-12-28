"""What an iPhone sends by itself, while the app is closed.

iOS does this sending for an app (PhotoKit's background upload): one request per photo or
video, its whole file as the body, with the headers the app wrote down beforehand. So
there are no pieces and no cookies here, unlike ``/api/add``.

For now only a trial (``/api/phone/check``): it shows whether files arrive whole while the
app is closed, and keeps nothing.

One part of the request handler (homevideo.site.web).
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator

from ..added import FILE_MAX, Refused

READ = 1024 ** 2


class PhoneSends:
    """Requests an iPhone makes for the app."""

    def body_parts(self, most: int = FILE_MAX) -> Iterator[bytes]:
        """The request's body as it comes in, never all of it in memory: by its length, or
        chunked, as a proxy passes on what came without one."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            sizes = self._chunks()
        else:
            length = self.headers.get("Content-Length") or ""
            if not (length.isascii() and length.isdigit() and len(length) < 16):
                raise Refused("say how long the file is")
            sizes = iter([int(length)])
        total = 0
        for size in sizes:
            total += size
            if total > most:
                raise Refused("that file is too large", 413)
            while size:
                data = self.rfile.read(min(size, READ))
                if not data:
                    raise ConnectionResetError("the sender stopped")
                size -= len(data)
                yield data
        self._body_read = True

    def _chunks(self) -> Iterator[int]:
        while True:
            line = self.rfile.readline(1024)
            if not line:
                raise ConnectionResetError("the sender stopped")
            size = line.split(b";")[0].strip()
            if not size or len(size) > 12 or size.strip(b"0123456789abcdefABCDEF"):
                raise Refused("the file came in pieces that can't be read")
            if not int(size, 16):
                break
            yield int(size, 16)
            if self.rfile.read(2) != b"\r\n":
                raise Refused("the file came in pieces that can't be read")
        for _ in range(64):  # (whatever headers follow)
            if self.rfile.readline(8192) in (b"\r\n", b"\n", b""):
                return
        raise Refused("the file came in pieces that can't be read")

    def phone_check(self, user: dict):
        """POST /api/phone/check."""
        if not self.app.can_add(user):
            return self.error(404, "not found")
        got, digest = 0, hashlib.sha256()
        try:
            for data in self.body_parts():
                got += len(data)
                digest.update(data)
        except Refused as exc:
            self.close_connection = True  # (the rest of it would be read as the next request)
            return self.error(exc.status, str(exc))
        except ConnectionResetError:
            self.close_connection = True
            print(f"phone check: {user['username']}: cut off after {got} bytes", flush=True)
            return None
        print(f"phone check: {user['username']}: {got} bytes", flush=True)
        return self.send_json({"bytes": got, "sha256": digest.hexdigest()},
                              headers={"X-Received-Bytes": str(got), "X-Received-SHA256": digest.hexdigest()})
