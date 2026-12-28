"""The request handler: every address the site answers, by calling ``App``
(homevideo.site.app).

The handler is one class written in several files, a part per subject:

    plumbing.py  reading a request, sending an answer, who is signed in
    routes.py    which method answers which address (and the list of every route)
    accounts.py  signing in, welcome links, passwords, logins, the site's name
    edits.py     changes to videos and other items, sharing rules, albums, comments
    faces.py     changes to faces on a video
    people.py    changes from the People page and the family tree
    uploads.py   movies and TV sent to the library, piece by piece
    phone.py     what an iPhone sends by itself, while the app is closed
    icloud.py    signing in to iCloud, for a daily copy of someone's photos
    discs.py     the discs still to go in, and requested titles
    files.py     the page's files, keyframes and videos
    moviesonly.py  the few addresses of a login that has movies and TV shows only

``common.py`` holds what they share and imports none of them.
"""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler

from ..app import App
from .accounts import Accounts
from .discs import DiscEdits
from .edits import Edits
from .faces import FaceEdits
from .files import Files
from .icloud import ICloudSignIn
from .moviesonly import MoviesOnly
from .people import PeopleEdits
from .phone import PhoneSends
from .plumbing import Plumbing
from .routes import Routes
from .uploads import UploadEdits


class Handler(Plumbing, Routes, Accounts, Edits, FaceEdits, PeopleEdits, UploadEdits, PhoneSends,
              ICloudSignIn, DiscEdits, Files, MoviesOnly, BaseHTTPRequestHandler):
    """One request. ``app`` is set by ``make_handler``."""

    app: App


def make_handler(app: App):
    """The handler class for this app (what ``SiteServer`` is given)."""
    return type("Handler", (Handler,), {"app": app})
