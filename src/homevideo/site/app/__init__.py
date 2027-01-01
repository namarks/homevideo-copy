"""The site itself: ``App`` answers every question the pages ask, as the signed-in
login may see it. One object per server; the request handler (homevideo.site.web)
calls it.

``App`` is one class written in several files, a part per subject:

    __init__.py  what it is made from, and pictures of a video's frames
    viewer.py    who is asking and what they may see (people, videos)
    videos.py    the video library: search, places, Help label, clip moves
    recuts.py    where a tape's videos start and end
    changes.py   Recent changes and reported problems
    photos.py    photos and their info panel
    items.py     documents, recipes, movies and series, albums
    uploads.py   movies and TV being sent to the library
    discs.py     the discs still to go in, and the titles people ask for
    map.py       the library's map: where each video and photo was taken
    faces.py     the faces on one video: names, look-alikes, suggestions
    people.py    everyone's faces: People, one person's page
    tree.py      the family tree
    status.py    how the server is doing: space, backup, jobs, what is being made
    names.py     renames, and keeping People lists in step with faces

A method goes in the file of its subject; any of them may call any other
through ``self``. ``base.py`` holds what they share and imports none of them.
"""

from __future__ import annotations

import shutil
import subprocess
import threading
from collections import OrderedDict
from pathlib import Path

from ..library import Library, apply_edits
from ..places import Places
from ..status import Asking
from ..store import Store
from ..written import Texts
from .base import LoginThrottle
from .changes import Changes
from .discs import Discs
from .faces import Faces
from .items import Items
from .map import Map
from .names import Names
from .people import People
from .photos import Photos
from .recuts import Recuts
from .status import ServerStatus
from .tree import Tree
from .uploads import Uploading
from .videos import Videos
from .viewer import Viewer


class App(Viewer, Videos, Recuts, Changes, Photos, Items, Uploading, Discs, ServerStatus, Map, Faces, People, Tree, Names):
    """Everything the site knows, for one server."""

    def __init__(self, library: Library, store: Store, secure_cookies: bool = False,
                 trusted_proxies: tuple[str, ...] = ("127.0.0.1", "::1"),
                 aliases: dict[str, str] | None = None, public_url: str | None = None,
                 places: Places | None = None, faces=None, faces_root: Path | None = None,
                 questions: Path | None = None, media=None,
                 media_logins: set[str] | None = None, photos=None, items=None,
                 recipes=None, titles=None, tiles=None, uploads=None, added=None,
                 meaning=None, looks=None, icloud=None):
        self.library = library
        # Map pictures for the library's map (homevideo.site.maptiles), with
        # serve --map-tiles; None: no map pictures (the map still shows its points).
        self.tiles = tiles
        # Search by meaning (homevideo.site.meaning), with serve --meaning.
        self.meaning = meaning
        self.texts = Texts(store.path)
        # Photos by what is in them (homevideo.site.looks), with serve --looks.
        self.looks = looks
        # Suggested titles for videos and photos (homevideo.site.titles), with
        # serve --titles.
        self.titles = titles
        # Photos (homevideo.site.photos), when serve got --photos-root.
        self.photos = photos
        # Documents and other family items (homevideo.site.items), with serve --items-root.
        self.items = items
        # Family recipes (homevideo.site.recipes), with serve --recipes-root.
        self.recipes = recipes
        if photos is not None:
            photos.version = self.faces_version  # reused for a moment, like People's
            photos.changed = self.follow_photos
        self._following = threading.Lock()  # one `follow_photos` at a time
        self._followed: dict[str, int] = {}  # photo -> which of them last changed its rule
        self._follow_no = 0
        # Who is asking, for the request this thread is handling (set by the
        # handler from the session). Everything that lists or counts items
        # filters through self.access(); None (no request: warm-up, tests,
        # command line) sees everything.
        self._req = threading.local()
        self._view_cache: dict = {}
        # Movies and TV (homevideo.site.media), for the logins in media_logins
        # (None = every login).
        self.media = media
        self.media_logins = media_logins
        # What admins send to the library (homevideo.site.uploads), with serve --uploads-root.
        self.uploads = uploads
        self._uploads_latest = None  # (homevideo.site.uploads.Latest)
        self._lighter: dict[str, tuple[float, bool]] = {}  # when a movie was looked up, and whether it has them
        # What anyone in the family adds, theirs alone (homevideo.site.added), with serve
        # --family-root.
        self.added = added
        if added is not None and added.new_faces is not None:
            added.new_faces.scene_files = self.scene_files
        # Daily copies of someone's iCloud photos (homevideo.site.icloud), with serve --icloud-root.
        self.icloud = icloud
        self._asking = Asking()  # (homevideo.site.status)
        self.questions_file = Path(questions) if questions else None
        # Faces live in their own database (homevideo.faces); stills are stored
        # there by their path under the pipeline output on the face machine.
        self.faces = faces
        self.faces_root = Path(faces_root) if faces_root else None
        self._still_paths: dict[str, tuple] = {}  # {scene id: (its _frames, their paths)}
        self.places = places or Places()
        self.public_url = (public_url or "").rstrip("/") or None
        self.aliases = aliases or {}
        self.store = store
        self.secure_cookies = secure_cookies
        self.trusted_proxies = trusted_proxies
        self.throttle = LoginThrottle()
        self.swept: set[str] = set()  # see web/moviesonly.py
        # People-list changes made by a rename on the People page, by batch, so
        # Undo can put them back (kept in memory: Undo is meant for right away).
        self.people_undo: dict[str, dict] = {}
        # Pictures cut from scene videos (faces found on the video itself).
        self._vframes: OrderedDict = OrderedDict()
        self._vframe_lock = threading.Lock()
        self._vframe_slots = threading.Semaphore(4)
        # Working out every face takes a while on a busy Mac: one at a time, and
        # whoever asks meanwhile waits for that result instead of starting again.
        self._family_lock = threading.Lock()
        self._face_changes = 0  # face changes made through the site (family_faces)
        self._family_built = 0.0  # when the last faces build started
        self._family_bg = False
        self._version_cache = None
        self._people_index = None  # see Names.people_index
        self._version_lock = threading.Lock()  # one faces.version() query at a time
        self._local = threading.local()

    VFRAME_CACHE = 1500

    @staticmethod
    def ffmpeg() -> str | None:
        return (shutil.which("ffmpeg")
                or next((p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")
                         if Path(p).exists()), None))

    def video_tag(self, sid: str) -> str | None:
        """Which file the scene video is right now (changes when it is joined
        again, e.g. after a clip moved), or None when there is no video."""
        scene = self.library.get(sid)
        if scene is None or not scene.get("_video"):
            return None
        try:
            st = Path(scene["_video"]).stat()
        except OSError:
            return None
        return f"{st.st_mtime_ns:x}-{st.st_size:x}"

    def video_frame(self, sid: str, ms: int, tag: str | None = None) -> bytes | None:
        """A JPEG of the scene video at ``ms`` (aspect applied), or None.
        Cached per video file (``tag``), so a rebuilt video never shows an old
        frame at the same time."""
        scene = self.library.get(sid)
        if scene is None or not scene.get("_video") or ms < 0:
            return None
        tag = tag or self.video_tag(sid)
        key = (sid, ms, tag)
        with self._vframe_lock:
            if key in self._vframes:
                self._vframes.move_to_end(key)
                return self._vframes[key]
        ffmpeg = self.ffmpeg()
        if not ffmpeg:
            return None
        with self._vframe_slots:  # a couple at a time: a page asks for dozens
            try:
                data = subprocess.run(
                    [ffmpeg, "-nostdin", "-v", "error", "-ss", f"{ms / 1000:.3f}",
                     "-i", str(scene["_video"]), "-frames:v", "1",
                     "-vf", "scale=trunc(iw*sar/2)*2:ih,setsar=1", "-q:v", "4",
                     "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                    capture_output=True, stdin=subprocess.DEVNULL, timeout=20,
                    check=True).stdout
            except (OSError, subprocess.SubprocessError):
                return None
        if not data:
            return None
        with self._vframe_lock:
            self._vframes[key] = data
            while len(self._vframes) > self.VFRAME_CACHE:
                self._vframes.popitem(last=False)
        return data

    def shown(self, scene: dict, edits: dict | None = None) -> dict:
        """The scene as it is: the pipeline's values with the family's edits
        (as `Store.current_edits` gives a video's) on top, and in People every
        known person under the name they go by now (`Names.named`)."""
        if edits is None:
            edits = self.store.scene_edits(scene["id"])
        shown = apply_edits(scene, edits)
        if edits.get("people_ids") and "people" in edits:
            shown["people"] = self.named(edits["people"], edits["people_ids"])
        return shown
