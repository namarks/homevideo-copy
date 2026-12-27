"""HTTP server for the family video site (standard library only).

The site is in two packages: ``homevideo.site.app`` (``App``: what the site knows,
as each login may see it) and ``homevideo.site.web`` (the request handler: every
route is listed in ``web/routes.py``). This file starts the server.
"""

from __future__ import annotations

import threading
from http.server import ThreadingHTTPServer

from .app import App
from .web import make_handler
from .web.common import RUNNING_COMMIT, STATIC  # noqa: F401  (named from here too)

__all__ = ["App", "RUNNING_COMMIT", "STATIC", "SiteServer", "make_handler", "serve"]


def raise_file_limit(want: int = 4096) -> None:
    """launchd starts jobs with a soft limit of 256 open files; a burst of
    thumbnail and video requests needs more."""
    try:
        import resource
        soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft != resource.RLIM_INFINITY and soft < want:
            cap = want if hard == resource.RLIM_INFINITY else min(want, hard)
            resource.setrlimit(resource.RLIMIT_NOFILE, (cap, hard))
    except (ImportError, ValueError, OSError):
        pass


class SiteServer(ThreadingHTTPServer):
    """One thread per request, and room for a burst of connections to wait.

    The standard backlog is 5: a grid asking for hundreds of thumbnails at once
    overflowed it, the dropped connections were retried by TCP after 1, 3, 7...
    seconds, and every picture took 20-50 s. The system caps this (macOS at 128
    by default), which is plenty."""
    request_queue_size = 1024
    daemon_threads = True


def serve(app: App, host: str, port: int) -> None:
    raise_file_limit()
    server = SiteServer((host, port), make_handler(app))

    def warm() -> None:  # work out faces, People and photos now, not on the first visit
        try:
            app.people_payload()
        except Exception as e:  # the page will just do it, slowly, when asked
            print(f"warm-up skipped: {e}", flush=True)
        if app.photos is not None:
            try:
                app.photos.catalog()
            except Exception as e:
                print(f"photo warm-up skipped: {e}", flush=True)
        if app.meaning is not None:
            app.follow_meaning()
        if app.photos is not None:
            try:
                app.photos.colours.fill(app.photos)
            except Exception as e:
                print(f"photo colours skipped: {e}", flush=True)
    threading.Thread(target=warm, daemon=True).start()
    print(f"family video site on http://{host}:{port} ({len(app.library.scenes)} scenes)",
          flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
