"""Faces in the photos and videos somebody added (homevideo.site.added): found a little
after they arrive, each with a name suggested where the faces known already say whose it is,
the way ``homevideo faces add-photos`` does it for the photo folders.

``serve --face-models DIR`` switches it on. While something waits, a small program
(homevideo.faces.look) runs beside the site, with ``--faces-python``: it needs numpy and
onnxruntime, the site does not. It takes one picture at a time, after everything else this
computer does, and ends a minute after the last one. Only the site writes: a photo's faces
and the note that it was looked at (faces.db ``face_look``) go in together, so after a
restart it goes on where it was, and nothing is looked at twice.

What it must keep to:

- A suggestion is a guess (``engine``, not locked). On a photo that is somebody's own, only
  its owner (an admin) and the keeper are shown it (``App.photo_seen``), whoever else it is
  shared with. Nobody is shared a photo because of one.
- A photo that was added is somebody's own. Its faces help to name faces on that person's
  own photos and nowhere else (``Matcher.helps``, ``store.nobodys``), and nor does anything
  that those who are shown the guess may not see themselves (``_not_to_help``).
- What the site copies from someone's iCloud by itself (homevideo.site.icloud) is left alone:
  a whole library is not what its owner chose to add here.
- Deleted for good, a photo takes its faces along (``FaceStore.forget_faces``).
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import queue
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from pathlib import Path

from ..faces.new_photos import FRAME_MS, write_face
from .access import Access
from .added import IMAGE_EXT, is_raw, leave_alone

PROGRAM = Path(__file__).parents[1] / "faces" / "look.py"
START = 180.0  # seconds the program has to load its models
ANSWER = 300.0  # and to look at one picture: a big RAW from a slow share
LINGER = 60.0  # it stays this long after the last one: a camera sends one after another
TRIES = 3  # a picture that can't be looked at is tried again, an hour later and then two
AGAIN = 3600.0
REST = 900.0  # without a program that works, or the storage: tried again after this
TELL = 5.0  # the pages hear of new faces at most this often
LOOK = 3600.0  # also without being woken
KEPT = 300.0  # what may not help is worked out again after this, also when no rule changed


class Trouble(OSError):
    """The program can't work at all: no photo's fault."""


def _shared(a, b) -> float:
    """How much of two boxes together is in both."""
    both = max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    return both / max(1e-9, sum((x[2] - x[0]) * (x[3] - x[1]) for x in (a, b)) - both)


def _same(a, b) -> bool:
    """Whether two boxes are of one face: most of the smaller one in the other, and not
    far apart in size (a person draws a box more loosely than the program)."""
    wide = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    both = wide * max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    small, big = sorted(max(1e-9, (x[2] - x[0]) * (x[3] - x[1])) for x in (a, b))
    return both >= 0.6 * small and small >= 0.15 * big


class NewFaces:
    def __init__(self, faces, store, photos, models: Path, python: str | None = None,
                 icloud=None, program: Path = PROGRAM):
        self.faces, self.store, self.photos = faces, store, photos
        self.icloud = icloud  # (homevideo.site.icloud.ICloud, for what it brought)
        # (A program of its own, not "-m homevideo...": those are jobs a new version waits for.)
        self.command = [python or sys.executable, "-I", str(program), "--db", str(faces.path),
                        "--models", str(Path(models).expanduser())]
        self.trouble: str | None = None  # why nothing is looked at, for the Manage page
        self._wake = threading.Event()
        self._run = self._said = None
        self._n = 0
        self._nap = time.sleep
        # The faces-database paths of a tape video and its stills: App.scene_files. Nobody is
        # named without it, where a video is kept from someone.
        self.scene_files = None
        self._kept: tuple = (None, 0.0, {})  # what `_not_to_help` answered
        self._held: set[str] = set()  # whose iCloud copies can't be told from what they added
        self._tell: set[int] = set()
        self._told = 0.0

    # ---- what waits -----------------------------------------------------------------

    def came(self) -> None:
        """Something was added."""
        self._wake.set()

    def _first(self) -> None:
        """When the site starts. What was cut off when it stopped is looked at again at once,
        as if it had not been tried, but so only once: it may have been what stopped it. And
        what was given up gets one more try: this may be a version that can read it."""
        with self.faces.connect(write=True) as db:
            db.execute("""UPDATE face_look SET tries = MAX(0, tries - 1), at = 0, error = 'cut off'
                          WHERE done = 0 AND error IS NULL""")
            db.execute("UPDATE face_look SET tries = ? WHERE done = 0 AND tries >= ?", (TRIES - 1, TRIES))

    def _leave_icloud(self) -> None:
        """Note what came from someone's iCloud before such photos were noted as they came."""
        held = set()
        for owner in set(self.store.owners().values()) if self.icloud is not None else ():
            try:
                came = self.icloud.photos_brought(owner)
            except OSError as exc:
                held.add(owner)  # (none of theirs is looked at then; everyone else's is)
                print(f"faces in new photos: {owner}: {exc}", flush=True)
                continue
            if came:
                with self.faces.connect(write=True) as db:
                    leave_alone(db, came, owner)
        self._held = held

    def _waiting(self) -> list[dict]:
        """What is still to be looked at, the newest first, and what failed after that."""
        deleted = self.store.deleted()
        owners = {int(k[6:]): who for k, who in self.store.owners().items()
                  if k.startswith("photo:") and k[6:].isdigit() and k not in deleted}
        with self.faces.connect() as db:
            looks = {r["media_id"]: r for r in db.execute("SELECT * FROM face_look")}
            open_ = [m for m in owners if m not in looks or not looks[m]["done"]]
            rows = []
            for start in range(0, len(open_), 500):
                part = open_[start:start + 500]
                rows += db.execute(f"""SELECT id, path, kind, taken_at FROM media WHERE hidden = 0
                                       AND id IN ({','.join('?' * len(part))})""", part).fetchall()
        out = [{**dict(r), "owner": owners[r["id"]], "tries": looks[r["id"]]["tries"] if r["id"] in looks else 0,
                "at": looks[r["id"]]["at"] if r["id"] in looks else 0.0} for r in rows]
        return sorted(out, key=lambda m: (m["tries"], -m["id"]))

    def waiting(self) -> dict[int, bool]:
        """{media id: whether it was given up} of what has not been looked at."""
        return {m["id"]: m["tries"] >= TRIES for m in self._waiting()}

    def _next(self) -> dict | None:
        now = time.time()
        for item in self._waiting():
            if item["tries"] < TRIES and now - item["at"] >= AGAIN * item["tries"] and item["owner"] not in self._held:
                if item["kind"] == "image" and is_raw(item["path"]) and self._has_twin(item):
                    with self.faces.connect(write=True) as db:
                        leave_alone(db, [item["id"]], item["owner"])
                    continue
                return item
        return None

    def _has_twin(self, raw: dict) -> bool:
        """Whether a RAW file's picture is here too, beside it: one of the two is enough."""
        stem = str(Path(raw["path"]).with_suffix(""))
        names = [stem + e for ext in sorted(IMAGE_EXT) for e in (ext, ext.upper())]
        deleted = self.store.deleted()
        with self.faces.connect() as db:
            return any(f"photo:{r['id']}" not in deleted for r in db.execute(
                f"""SELECT id FROM media WHERE hidden = 0 AND taken_at IS ?
                    AND path IN ({','.join('?' * len(names))})""", (raw["taken_at"], *names)))

    def _not_to_help(self, owner: str) -> list[int]:
        """Photos, videos and stills whose faces say nothing about ``owner``'s: deleted ones,
        and what is nobody's own but that not everyone who is shown the guess may see (the
        keeper, and the owner when that is an admin)."""
        state, now = self.store.visibility_state(), time.monotonic()
        if state is None or state != self._kept[0] or now - self._kept[1] > KEPT:
            self._kept = (state, now, {})
        if owner in self._kept[2]:
            return self._kept[2][owner]
        rules, owners, deleted = self.store.visibility(), self.store.owners(), self.store.deleted()
        keeper = self.store.keeper()
        told = [Access(rules, u, owners, keeper, deleted=deleted) for u in self.store.users()
                if u["username"] == keeper or u["username"] == owner and u["is_admin"]]
        out = {int(k[6:]) for k in deleted if k.startswith("photo:") and k[6:].isdigit()}
        paths = []
        for key in rules:
            if key in owners or all(acc.can_see(key) for acc in told):
                continue
            if key.startswith("photo:") and key[6:].isdigit():
                out.add(int(key[6:]))
            elif key.startswith("scene:"):
                paths += self.scene_files(key[6:])
        with self.faces.connect() as db:
            for start in range(0, len(paths), 500):
                part = paths[start:start + 500]
                out |= {r[0] for r in db.execute(
                    f"SELECT id FROM media WHERE path IN ({','.join('?' * len(part))})", part)}
        self._kept[2][owner] = sorted(out)
        return self._kept[2][owner]

    # ---- looking --------------------------------------------------------------------

    def keep_looking(self) -> None:
        """In the background for as long as the site runs."""
        first = True
        while True:
            wait = LOOK
            try:
                if first:
                    self._first()
                if first or self._held:
                    self._leave_icloud()
                first = False
                self.look_at_all()
                self.trouble = None
            except Trouble as exc:
                self.trouble, wait = str(exc), REST
                print(f"faces in new photos: {exc}; tried again later", flush=True)
            except Exception as exc:  # (never the end of it: the databases may be busy)
                self.trouble, wait = "something went wrong, as the site's log says", REST
                print(f"faces in new photos: {exc!r}", flush=True)
            finally:
                self._stop()
                self._say()
            if wait == REST:
                self._nap(wait)  # (being woken would change nothing)
            else:
                self._wake.wait(wait)

    def look_at_all(self, linger: float = LINGER) -> None:
        while True:
            self._wake.clear()
            while item := self._next():
                self._look(item)
                if time.monotonic() - self._told > TELL:
                    self._say()
            self._say()
            if self._run is None or not self._wake.wait(linger):
                return

    def _look(self, item: dict) -> None:
        path = Path(item["path"])
        if any(path.is_relative_to(root) and not Path(root).is_dir() for root in self.photos.roots):
            raise Trouble("the storage can't be reached")
        self._start()  # (this and the next before the try is counted)
        try:
            leave = self._not_to_help(item["owner"])
        except OSError as exc:
            raise Trouble(str(exc)) from exc
        with self.faces.connect(write=True) as db:
            # (Counted first, so a picture that ends the program is not tried for ever.)
            db.execute("""INSERT INTO face_look (media_id, owner, tries, at) VALUES (?, ?, 1, ?)
                          ON CONFLICT (media_id) DO UPDATE SET tries = tries + 1, at = excluded.at""",
                       (item["id"], item["owner"], time.time()))
        try:
            said = self._ask({"path": item["path"], "kind": item["kind"], "owner": item["owner"],
                              "leave": leave})
            error = said.get("error")
        except (OSError, ValueError) as exc:
            self._stop()
            said, error = {}, str(exc)
        if error or not isinstance(said.get("faces"), list):
            with self.faces.connect(write=True) as db:
                db.execute("UPDATE face_look SET error = ? WHERE media_id = ?",
                           (error or "no answer", item["id"]))
            print(f"faces in new photos: photo {item['id']}: {error or 'no answer'}", flush=True)
            return
        if self._keep(item, said["faces"]):
            self._tell.add(item["id"])

    def _keep(self, item: dict, found: list[dict]) -> bool:
        """Write down what was found, if the photo is still there; whether it changed any."""
        now, batch, changed = time.time(), uuid.uuid4().hex, False
        ms = FRAME_MS if item["kind"] == "video" else None
        with self.faces.connect(write=True) as db:
            row = db.execute("SELECT path FROM media WHERE id = ? AND hidden = 0", (item["id"],)).fetchone()
            if row is None or row["path"] != item["path"]:
                return False  # (deleted for good meanwhile)
            there = db.execute("SELECT * FROM face WHERE media_id = ?", (item["id"],)).fetchall()
            on = {self.faces._survivor(db, f["person_id"]) for f in there
                  if f["person_id"] is not None and f["deleted_at"] is None}
            theirs, sure = self._drawn(found, [g for g in there if g["frame_ms"] == ms])
            for n, f in enumerate(found):
                embedding = base64.b64decode(f["embedding"])
                same = theirs.get(n)
                if same is not None:
                    # Somebody drew it already (or took it away): theirs, and now it can
                    # help to know them on the next photo.
                    if n in sure and same["embedding"] is None and same["deleted_at"] is None:
                        db.execute("UPDATE face SET embedding = ?, model = 'buffalo_l' WHERE id = ?",
                                   (embedding, same["id"]))
                    continue
                person = f["person"]
                if person is not None:
                    person = self.faces._survivor(db, person)  # (merged meanwhile)
                    if person in on:  # (on this picture already, by somebody's own hand)
                        person = None
                who = person is not None and db.execute("SELECT name FROM person WHERE id = ?", (person,)).fetchone()
                write_face(db, batch, item["id"], item["kind"], f["box"], f["score"], embedding,
                           person, "engine" if who and who["name"] else "detected", now)
                if person is not None:
                    on.add(person)
                changed = True
            db.execute("UPDATE face_look SET done = 1, error = NULL, at = ? WHERE media_id = ?", (now, item["id"]))
        return changed

    @staticmethod
    def _drawn(found: list[dict], there: list) -> tuple[dict, set[int]]:
        """Which faces that were found are there already, {its place in ``found``: the row},
        each row for one face, and which of those it surely is: in a box drawn around two
        people, either could be the one it names."""
        def near(f, g):
            box = g["x1"], g["y1"], g["x2"], g["y2"]
            return _shared(f["box"], box) if _same(f["box"], box) else 0.0
        pairs = sorted(((near(f, g), n, k) for n, f in enumerate(found) for k, g in enumerate(there)),
                       key=lambda p: -p[0])
        fits = Counter(k for score, _, k in pairs if score)
        theirs, taken = {}, {}
        for score, n, k in pairs:
            if score and n not in theirs and k not in taken:
                theirs[n], taken[k] = there[k], n
        return theirs, {n for k, n in taken.items() if fits[k] == 1}

    def _say(self) -> None:
        """Show the new faces on the pages now, not at the catalog's next rebuild."""
        tell, self._tell, self._told = self._tell, set(), time.monotonic()
        if tell:
            self.photos.refresh_faces(tell)

    # ---- the program ----------------------------------------------------------------

    def _start(self) -> None:
        if self._run is not None and self._run.poll() is None:
            return
        # (Started at login, a Mac's service doesn't find Homebrew's ffmpeg.)
        env = {**os.environ, "PATH": os.pathsep.join(
            [os.environ.get("PATH") or os.defpath, "/opt/homebrew/bin", "/usr/local/bin"])}
        try:
            self._run = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                         text=True, env=env)
        except OSError as exc:
            raise Trouble(f"its program can't be started: {exc}") from exc
        self._said = queue.Queue()

        def listen(run, said):
            for line in run.stdout:
                said.put(line)
            said.put(None)
        threading.Thread(target=listen, args=(self._run, self._said), daemon=True).start()
        try:
            self._hear(START)
        except (OSError, ValueError) as exc:
            self._stop()
            raise Trouble(f"its program doesn't start: {exc}") from exc

    def _hear(self, wait: float) -> dict:
        try:
            line = self._said.get(timeout=wait)
        except queue.Empty:
            raise OSError("no answer in time") from None
        if line is None:
            raise OSError("its program ended")
        said = json.loads(line)
        if not isinstance(said, dict):
            raise ValueError("no answer")
        return said

    def _ask(self, asked: dict) -> dict:
        self._n += 1
        self._run.stdin.write(json.dumps({"n": self._n, **asked}) + "\n")
        self._run.stdin.flush()
        said = self._hear(ANSWER)
        if said.get("n") != self._n:
            raise ValueError("an answer to something else")
        return said

    def _stop(self) -> None:
        run, self._run, self._said = self._run, None, None
        if run is None:
            return
        try:
            run.stdin.close()
            run.wait(5)
        except (OSError, subprocess.TimeoutExpired):
            run.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                run.wait(5)  # (one that waits for a disk goes when that answers)
