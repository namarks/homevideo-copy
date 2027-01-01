"""A daily copy of someone's iCloud photos, made by this server (``serve --icloud-root DIR
--icloud-python PYTHON --icloud-logins LOGIN,...``). For who would rather sign in once than
have an app send them; nobody has it until their login is named there.

What a sign-in is, and so what is kept here: Apple has no permission for photos alone. A
sign-in to iCloud on the web opens all of that account that iCloud shows on the web: photos,
but also mail, files, notes and contacts, to read and to change. So:

- The password never comes here. Apple's sign-in needs two proofs made with it, not the
  password, and the person's own browser makes them (static/icloud.js). What this server
  passes on is worth nothing a minute later. The six-digit code does pass through, once.
- The sign-in that Apple gives in return is all that is kept, in::

      <root>/<a number for the login>/state.json   whose it is, and how the copying goes
                                      seen.db      which photos are here already
                                      session/     the sign-in itself

  readable by this computer's own user only, never on the storage the family's files are
  on, in no backup of the site's, in no log, and never sent to any page. Whoever can use
  that user on this computer could use it. It lasts about two months; then Apple asks again.
- One separate program (icloud_helper.py) touches it, and can only sign in, list, fetch and
  sign out. Nothing here can change or delete anything in anyone's iCloud.
- "Disconnect" signs it out at Apple and deletes it. So does turning a login off, or taking it
  out of ``--icloud-logins`` (which may be empty: do that before the rest is taken away).

What is copied is theirs and private from the first moment, like what they add themselves
(`Added.bring`): originals, with the moving half of a Live Photo, without what they keep in
Hidden or have deleted, and without a shared library. A photo that is here already (sent
from the app, or added by hand) is not kept twice. What came from iCloud and is deleted here
stays gone, and what they delete in iCloud stays here.

One photo is fetched at a time for the whole house, everyone in turn: a first copy takes days.
It goes straight to the family's storage; this computer's own disk only holds a small picture
for a moment, to see that it opens. Copying stops when either runs low: the storage below
`Added.min_free`, this computer below OWN_FREE (its databases, and the small pictures that the
site makes when the photos are looked at, need that).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import queue
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

from .added import AWAY, Refused

HELPER = Path(__file__).with_name("icloud_helper.py")
APPLE_ID = re.compile(r"^[^\s@]{1,64}@[^\s@]{1,190}\.[^\s@]{2,24}$")
NUMBER = re.compile(r"^[A-Za-z0-9+/]{80,348}={0,2}$")  # (what the browser sends, in base64)
PROOF = re.compile(r"^[A-Za-z0-9+/]{43}=$")

DAY = 20 * 3600        # a copy that ended this long ago is due again
TURN = 2 * 3600        # how long one person's copying goes on before the next one's turn
AGAIN = 3600           # after something went wrong
STALE = 3 * 86400      # nothing worked for this long: said, whatever the reason
MISSES = 5             # a photo that can't be fetched is let be after this many tries...
MISS_REST = 14 * 86400  # ...for this long
OWN_FREE = 5 * 1024 ** 3  # what this computer's own disk keeps free
LOOKS = 3              # one that arrives but can't be opened is put with "Other files" after this many
SIGN_IN_SECS = 600
STARTS_AN_HOUR = 6     # (Apple locks an account that is guessed at)

WORDS = {
    "wrong": "Apple says that the address or the password isn't right.",
    "locked": "Apple has locked this account for now. Unlock it on your iPhone or at iforgot.apple.com, then try again.",
    "key": "This account signs in with a security key, and that can't be used from here. "
           "The app on your iPhone can send your photos instead.",
    "plain": "Apple only lets this work for an account with two-factor authentication and an iPhone, iPad or Mac.",
    "protected": "Your account has Advanced Data Protection on. On your iPhone, turn on Access iCloud Data on the Web "
                 "(Settings, your name, iCloud), try again, and allow it when your iPhone asks.",
    "code": "That was too many codes. Start again in a little while.",
    "away": "Apple can't be reached right now. Try again in a little while.",
    "apple": "Apple didn't accept the sign-in. Try again in a little while.",
    "silent": "Apple can't be reached right now. Try again in a little while.",
    "late": "That took too long. Start again.",
}


class Ended(Exception):
    """The helper stopped, or said ``failed``: ``why`` is its word."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class Helper:
    """icloud_helper.py at work: one line to it, one line back."""

    def __init__(self, python: Path, ask: dict):
        # Its own Python, that finds none of our files and none of our settings, in its own
        # group: when the site is restarted it ends by itself, never halfway through
        # writing the sign-in.
        env = {k: os.environ[k] for k in ("HOME", "PATH", "LANG", "TMPDIR") if k in os.environ}
        self.run = subprocess.Popen([str(python), "-I", str(HELPER)], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env=env,
                                    cwd="/", text=True, encoding="utf-8", start_new_session=True)
        self.said: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.tell(ask)

    def _read(self) -> None:
        with contextlib.suppress(ValueError, OSError):
            for line in self.run.stdout:
                self.said.put(line)
        self.said.put(None)

    def tell(self, what: dict) -> None:
        try:
            self.run.stdin.write(json.dumps(what) + "\n")
            self.run.stdin.flush()
        except (OSError, ValueError):
            raise Ended("apple") from None

    def hear(self, secs: float) -> dict:
        try:
            line = self.said.get(timeout=secs)
        except queue.Empty:
            raise Ended("silent") from None
        try:
            said = json.loads(line) if line else {}
        except ValueError:
            said = {}
        if not isinstance(said, dict) or not said or "failed" in said:
            raise Ended(str(said.get("failed") or "apple") if isinstance(said, dict) else "apple")
        return said

    def close(self, now: bool = False) -> None:
        """``now``: whatever it was doing with the sign-in, that one is being thrown away."""
        if now:
            self.run.kill()
        with contextlib.suppress(OSError, ValueError):
            self.run.stdin.close()
        try:
            self.run.wait(10)
        except subprocess.TimeoutExpired:
            self.run.kill()
            self.run.wait()
        with contextlib.suppress(OSError):
            self.run.stdout.close()


class SignIn:
    """Somebody signing in right now."""

    def __init__(self, username: str, apple_id: str, folder: Path):
        self.id, self.username, self.apple_id = secrets.token_hex(16), username, apple_id
        self.folder, self.helper = folder, None
        self.over = False  # (called off, failed or too late: nothing more comes of it)
        self.done = False
        self.until = time.monotonic() + SIGN_IN_SECS
        self.lock = threading.Lock()  # (one step at a time)
        self.step = "proof"


class ICloud:
    def __init__(self, root: Path, python: Path, added, logins: set[str], hours: tuple[int, int] = (9, 21)):
        self.root, self.python = Path(root).expanduser().resolve(), Path(python).expanduser()
        self.added, self.store, self.logins, self.hours = added, added.store, logins, hours
        if self.root.is_relative_to(added.root):
            raise ValueError("--icloud-root can't be inside --family-root: sign-ins stay on this computer")
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.root.chmod(0o700)
        if sys.platform == "darwin":  # (and in no copy that Time Machine makes)
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(["/usr/bin/tmutil", "addexclusion", str(self.root)], timeout=20,
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self._guard = threading.Lock()
        self._signing: dict[str, SignIn] = {}  # by login
        self._starts: dict[str, list[float]] = {}
        self._working = threading.Lock()  # one copy at a time
        self._now: dict | None = None  # {"by", "done", "total"} of the one that is going on
        self._at_work: Helper | None = None  # what it is made with
        # Whoever uses, replaces or deletes someone's sign-in holds that person's lock. A copy
        # gives it up at once for who asks through `_letting_go`, and never waits for others'.
        self._persons: dict[str, threading.Lock] = {}
        self._wanted: dict[str, int] = {}

    # ---- what is known ---------------------------------------------------------------

    def can(self, user: dict | None) -> bool:
        return bool(user) and user["username"] in self.logins and bool(user.get("can_edit")) \
            and (self.added.logins is None or user["username"] in self.added.logins)

    def _folder(self, username: str) -> Path:
        # (A number, so that no login's name is ever a path.)
        return self.root / hashlib.sha256(username.encode()).hexdigest()[:24]

    def _state(self, username: str) -> dict:
        try:
            state = json.loads((self._folder(username) / "state.json").read_text("utf-8"))
            return state if isinstance(state, dict) and state.get("login") == username else {}
        except (OSError, ValueError):
            return {}

    def _note(self, username: str, **what) -> None:
        with self._guard:
            folder = self._folder(username)
            folder.mkdir(mode=0o700, exist_ok=True)
            state = {**self._state(username), "login": username, **what}
            part = folder / "state.part"
            with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
                json.dump(state, f)
            part.replace(folder / "state.json")

    def connected(self, username: str) -> bool:
        return bool(self._state(username).get("apple_id")) and (self._folder(username) / "session").is_dir()

    def said(self, username: str) -> dict:
        """What this person is told: never the sign-in, and the address only in part."""
        state = self._state(username)
        if not self.connected(username):
            return {"state": "off", "kept": state.get("kept", 0)}
        quiet = time.time() - max(state.get(k) or 0 for k in ("ended", "good", "since"))
        now = self._now
        going = now if now and now["by"] == username else None
        return {
            "state": "expired" if state.get("expired") else
                     "stuck" if state.get("full") or quiet > STALE and state.get("wrong") else
                     "copying" if going else "waiting" if not state.get("whole") else "on",
            "account": masked(state["apple_id"]), "since": state.get("since"), "last": state.get("ended"),
            "protected": state.get("expired") == "protected", "full": bool(state.get("full")),
            "whole": bool(state.get("whole")), "kept": state.get("kept", 0), "aside": state.get("aside", 0),
            # (Also those that Apple counts but doesn't list.)
            "missing": state.get("missed", 0) + state.get("unlisted", 0),
            "done": going["done"] if going else state.get("done", 0),
            "total": going["total"] if going else state.get("total", 0)}

    def attention(self, user: dict | None) -> list[dict]:
        """Whose copy has stopped: the person's own, and for the keeper everyone's."""
        if not user:
            return []
        keeper = user["username"] == self.store.keeper()
        out = []
        for u in self.store.users():
            if u["username"] in self.logins and not u["disabled"] and (keeper or u["username"] == user["username"]):
                said = self.said(u["username"])
                state = said["state"]
                if state in ("expired", "stuck"):
                    out.append({"name": u["display_name"], "you": u["username"] == user["username"],
                                "state": state, "full": said["full"]})
        return out

    def own_room(self) -> int:
        """The least that is free where this computer keeps what comes of a photo: the sign-ins,
        the databases, the small pictures, and what is only there for a moment."""
        places = (self.root, Path(self.store.path).resolve().parent, self.added.photos.cache_dir,
                  Path(tempfile.gettempdir()))
        return min(shutil.disk_usage(p).free for p in places if p.is_dir())

    # ---- signing in ------------------------------------------------------------------

    def start(self, username: str, data: dict) -> dict:
        """{apple_id, a}: Apple's question, for the person's browser to answer."""
        apple_id, a = data.get("apple_id"), data.get("a")
        if not isinstance(apple_id, str) or not APPLE_ID.match(apple_id := apple_id.strip()):
            raise Refused("Type the email address of your Apple Account.")
        if not isinstance(a, str) or not NUMBER.match(a):
            raise Refused("This page is out of date. Load it again.")
        old = None
        with self._guard:
            now = time.monotonic()
            recent = [t for t in self._starts.get(username, []) if now - t < 3600]
            if len(recent) >= STARTS_AN_HOUR:
                raise Refused("That was a lot of tries. So that Apple doesn't lock your account, wait an hour.", 429)
            if len(self._signing.keys() - {username}) >= 3:
                raise Refused("Someone else is signing in right now. Try again in a few minutes.", 503)
            self._starts[username] = [*recent, now]
            mine = self._folder(username)
            mine.mkdir(mode=0o700, exist_ok=True)
            folder = mine / f"new-{secrets.token_hex(4)}"
            folder.mkdir(mode=0o700)
            old, going = self._signing.get(username), SignIn(username, apple_id, folder)
            self._signing[username] = going
        if old:
            self._end(old)
        threading.Thread(target=self._late, args=(going,), daemon=True).start()
        with going.lock:
            return self._step(going, None, {"do": "signin", "folder": str(folder), "apple_id": apple_id, "a": a})

    def _late(self, going: SignIn) -> None:
        time.sleep(max(0.0, going.until - time.monotonic()))
        self._end(going)

    def answer(self, username: str, sent: str, data: dict) -> dict:
        """The person's next step: {a} | {m1, m2} | {code[, phone]} | {text: phone id} | {}
        (still waiting for their yes on their iPhone)."""
        going = self._signing.get(username)
        if going is None or not secrets.compare_digest(going.id.encode(), sent.encode("utf-8", "replace")):
            raise Refused(WORDS["late"], 410)
        what: dict | None = None
        if going.step == "again" and isinstance(data.get("a"), str) and NUMBER.match(data["a"]):
            what = {"a": data["a"]}
        elif going.step == "proof" and all(isinstance(data.get(k), str) and PROOF.match(data[k]) for k in ("m1", "m2")):
            what = {"m1": data["m1"], "m2": data["m2"]}
        elif going.step == "code" and isinstance(data.get("text"), int):
            what = {"text": data["text"]}
        elif going.step == "code" and re.fullmatch(r"[0-9]{6}", str(data.get("code") or "")):
            what = {"code": str(data["code"]), "phone": data["phone"] if isinstance(data.get("phone"), int) else None}
        elif going.step != "approve":
            raise Refused("Type the six numbers." if going.step == "code" else WORDS["late"])
        if not going.lock.acquire(timeout=1):
            raise Refused("One moment, Apple is still looking at the last one.", 409)
        try:
            return self._step(going, what)
        finally:
            going.lock.release()

    def _step(self, going: SignIn, what: dict | None, first: dict | None = None) -> dict:
        try:
            if first:
                helper = Helper(self.python, first)
                with self._guard:
                    going.helper, over = helper, going.over
                if over:  # (called off while it was being started)
                    self._end(going)
                    raise Ended("late")
            elif what:
                going.helper.tell(what)
            try:
                said = going.helper.hear(20 if going.step == "approve" else 90)
            except Ended as exc:
                if going.step == "approve" and exc.why == "silent" and going.helper.run.poll() is None \
                        and time.monotonic() < going.until:
                    return {"id": going.id, "need": "approve"}
                raise
        except (Ended, OSError) as exc:
            self._end(going)
            why = exc.why if isinstance(exc, Ended) else "apple"
            raise Refused(WORDS.get(why, WORDS["apple"]), 422) from None
        if said.get("again"):
            going.step = "again"
            return {"id": going.id, "need": "a"}
        if "challenge" in said:
            going.step = "proof"
            return {"id": going.id, "need": "proof", "challenge": said["challenge"]}
        if said.get("need") in ("code", "approve"):
            going.step = said["need"]
            return {"id": going.id, **said}
        if said.get("done"):
            return self._in(going, int(said.get("photos") or 0))
        self._end(going)
        raise Refused(WORDS["apple"], 422)

    def _in(self, going: SignIn, photos: int) -> dict:
        """Signed in: the new sign-in takes the place of the one before."""
        username = going.username
        with self._guard:
            if going.over or self._signing.get(username) is not going:  # (called off, or too late)
                raise Refused(WORDS["late"], 410)
            del self._signing[username]
            going.done = True  # (from here on nothing calls it off)
        going.helper.close()
        try:
            with self._letting_go(username):
                before, session = self._state(username), self._folder(username) / "session"
                self._note(username, apple_id=going.apple_id, since=time.time(), expired=None, wrong=0,
                           ended=None, good=None, tried=None, whole=False, total=photos, done=0, full=False,
                           protected=0)
                if session.is_dir() and before.get("apple_id") and not before.get("expired"):
                    old = going.folder.with_name(f"new-{secrets.token_hex(4)}")  # (`_clean` knows these)
                    session.rename(old)
                    threading.Thread(target=self._sign_out, args=(old, before["apple_id"]), daemon=True).start()
                shutil.rmtree(session, ignore_errors=True)
                going.folder.rename(session)
        except BaseException:
            shutil.rmtree(going.folder, ignore_errors=True)
            raise
        return {"done": True, "photos": photos}

    def _end(self, going: SignIn) -> None:
        """Called off, failed or too late: nothing of it is left, whatever it was doing."""
        with self._guard:
            if going.done:
                return
            if self._signing.get(going.username) is going:
                del self._signing[going.username]
            going.over, helper = True, going.helper
        if helper:
            helper.close(now=True)
        shutil.rmtree(going.folder, ignore_errors=True)

    def cancel(self, username: str) -> None:
        going = self._signing.get(username)
        if going:
            self._end(going)

    def disconnect(self, username: str) -> dict:
        """Signed out at Apple as far as that goes, and gone from here whatever Apple says.
        {told: whether Apple said yes}. What was copied stays, and so does the list of it."""
        self.cancel(username)
        told = False
        with self._letting_go(username):
            state = self._state(username)
            session = self._folder(username) / "session"
            if session.is_dir():
                told = self._sign_out(session, state.get("apple_id"))
            if session.exists():
                raise OSError("the sign-in could not be deleted")
            if state:
                self._note(username, apple_id=None, since=None, expired=None, ended=None, good=None,
                           tried=None, whole=False, total=0, done=0)
        return {"told": told}

    def _sign_out(self, session: Path, apple_id: str | None) -> bool:
        """Ended at Apple, if Apple can be reached, and deleted here in any case."""
        try:
            with contextlib.suppress(Ended, OSError):
                if apple_id:
                    helper = Helper(self.python, {"do": "out", "folder": str(session), "apple_id": apple_id})
                    try:
                        return helper.hear(45).get("done") is True
                    finally:
                        helper.close(now=True)
            return False
        finally:
            shutil.rmtree(session, ignore_errors=True)

    def _person(self, username: str) -> threading.Lock:
        with self._guard:
            return self._persons.setdefault(username, threading.Lock())

    @contextlib.contextmanager
    def _letting_go(self, username: str):
        """This person's sign-in is about to be replaced or deleted: their copy stops now, in
        the middle of a file if need be. Nobody else's is touched or waited for."""
        lock = self._person(username)
        with self._guard:
            self._wanted[username] = self._wanted.get(username, 0) + 1
            if self._now and self._now["by"] == username and self._at_work:
                self._at_work.run.kill()
        try:
            with lock:
                yield
        finally:
            with self._guard:
                self._wanted[username] -= 1

    # ---- the daily copy --------------------------------------------------------------

    def keep_copying(self) -> None:
        """In the background for as long as the site runs."""
        self._clean()
        threading.Thread(target=self._keep_out, daemon=True).start()
        while True:
            time.sleep(60)
            try:
                username = self.due()
                if username:
                    self.copy(username)
            except Exception as exc:  # (never the end of everyone's copies)
                print(f"icloud: {type(exc).__name__}", flush=True)
                time.sleep(600)

    def _clean(self) -> None:
        """What was cut off when the site stopped: sign-ins halfway (also one that was in its
        place already, but not noted: nobody could end it), and photos on their way."""
        for folder in self.root.glob("*/new-*"):
            shutil.rmtree(folder, ignore_errors=True)
        for session in self.root.glob("*/session"):
            try:
                noted = json.loads((session.parent / "state.json").read_text("utf-8")).get("apple_id")
            except (OSError, ValueError, AttributeError):
                noted = None
            if not noted:
                shutil.rmtree(session, ignore_errors=True)
        with contextlib.suppress(OSError):
            self.added.forget_brought()

    def _keep_out(self) -> None:
        """Apart from the copying, which it stops: a turn takes hours."""
        while True:
            try:
                self.leave_out()
            except Exception as exc:
                print(f"icloud: {type(exc).__name__}", flush=True)
            time.sleep(60)

    def leave_out(self) -> None:
        """Who may not have this any more, or can't sign in here, can't disconnect it either:
        it is done for them."""
        for user in self.store.users():
            if (user["disabled"] or not self.can(user)) and self.connected(user["username"]):
                with contextlib.suppress(OSError):
                    self.disconnect(user["username"])
                    print("icloud: a sign-in was removed with its login's right to it", flush=True)

    def open_now(self) -> bool:
        first, last = self.hours
        return first <= time.localtime().tm_hour < last

    def due(self) -> str | None:
        """Whose turn it is: who has waited longest since anything was tried for them."""
        if not self.open_now():
            return None
        now, waiting = time.time(), []
        for user in self.store.users():
            name = user["username"]
            if user["disabled"] or not self.can(user) or not self.connected(name):
                continue
            state = self._state(name)
            if state.get("expired"):
                continue
            tried, ended = state.get("tried") or 0, state.get("ended") or 0
            rest = AGAIN * min(6, state["wrong"]) if state.get("wrong") else 0
            if now - tried >= rest and (not state.get("whole") or now - ended >= DAY):
                waiting.append((tried, name))
        return min(waiting)[1] if waiting else None

    @contextlib.contextmanager
    def _seen(self, username: str):
        """What is here already, by iCloud's own number for it."""
        path = self._folder(username) / "seen.db"
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        db = sqlite3.connect(path)
        try:
            db.execute("CREATE TABLE IF NOT EXISTS seen (id TEXT PRIMARY KEY, item TEXT, at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS missed (id TEXT PRIMARY KEY, tries INTEGER NOT NULL, at REAL NOT NULL)")
            yield db
        finally:
            db.close()

    def photos_brought(self, username: str) -> list[int]:
        """The media ids of the photos and videos that came here this way for this person."""
        path = self._folder(username) / "seen.db"
        if not path.exists():
            return []
        try:
            with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)) as db:
                if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'seen'").fetchone():
                    return []  # (the site stopped as it made it)
                return [int(item[6:]) for item, in db.execute("SELECT item FROM seen WHERE item LIKE 'photo:%'")]
        except sqlite3.Error as exc:
            raise OSError(f"what came from an iCloud can't be read: {exc}") from exc

    def copy(self, username: str) -> None:
        """One turn of one person's copy. Everything it learns is noted as it goes."""
        with self._working, self._person(username):
            state = self._state(username)
            if not self.connected(username):
                return
            self._note(username, tried=time.time())
            with self._guard:
                self._now = {"by": username, "done": 0, "total": state.get("total", 0)}
            try:
                with self._seen(username) as seen:
                    self._turn(username, state, seen)
            except Ended as exc:
                if self._wanted.get(username):  # (stopped for who is about to replace or delete it)
                    return
                # (Apple turns people away for a moment too, in the same words: three times running.)
                protected = state.get("protected", 0) + 1 if exc.why == "protected" else 0
                self._note(username, wrong=state.get("wrong", 0) + 1, protected=protected)
                if exc.why == "expired" or protected >= 3:
                    self._note(username, expired=exc.why)
                print(f"icloud: a copy stopped: {exc.why if exc.why in WORDS or exc.why == 'expired' else 'apple'}", flush=True)
            except Exception as exc:  # (whatever it is, it waits before it is tried again)
                self._note(username, wrong=state.get("wrong", 0) + 1, full=getattr(exc, "status", 0) == 507)
                print(f"icloud: a copy stopped: {type(exc).__name__}", flush=True)
            finally:
                with self._guard:
                    self._now = self._at_work = None

    def _turn(self, username: str, state: dict, seen) -> None:
        if not self.added.there():
            raise Refused(AWAY, 503)
        self.added.catch_up()  # (what was cut off last time, before it is asked for again)
        started, new, lost, listed, ended = time.monotonic(), 0, 0, 0, None
        helper = Helper(self.python, {"do": "photos", "folder": str(self._folder(username) / "session"),
                                      "apple_id": state["apple_id"]})
        try:
            with self._guard:
                self._at_work = helper
            # (Asked for before it was noted: then nobody has stopped it.)
            if self._wanted.get(username):
                raise Ended("silent")
            self._now["total"] = total = int(helper.hear(300).get("photos") or 0)
            while not self._wanted.get(username):
                said = helper.hear(300)
                if said.get("end"):
                    ended = time.time()
                    break
                if time.monotonic() - started > TURN or not self.open_now():
                    break
                got = self._one(username, helper, said["photo"], seen)
                listed += 1
                new += got == "new"
                lost = lost + 1 if got == "lost" else 0 if got == "new" else lost
                if lost >= 20:  # (it isn't the photos: leave Apple alone for a while)
                    raise Ended("away")
                self._now["done"] += 1
                helper.tell({"next": True})
            self._note(username, wrong=0, protected=0, full=False, good=time.time(),
                       **({"ended": ended, "whole": True, "unlisted": max(0, total - listed)} if ended else {}))
        finally:
            helper.close()
            kept, aside = seen.execute("SELECT COUNT(*), SUM(item IS NULL) FROM seen").fetchone()
            self._note(username, kept=kept, aside=aside or 0, done=kept, total=self._now["total"],
                       missed=seen.execute("SELECT COUNT(*) FROM missed").fetchone()[0])
            if new:
                print(f"icloud: {new} new files", flush=True)

    def _one(self, username: str, helper: Helper, photo: dict, seen) -> str:
        """known | new | odd (it can't be had as it is) | lost (something in between failed)."""
        number = str(photo["id"])
        if seen.execute("SELECT 1 FROM seen WHERE id = ?", (number,)).fetchone():
            return "known"
        missed = seen.execute("SELECT tries, at FROM missed WHERE id = ?", (number,)).fetchone()
        if missed and missed[0] >= MISSES and time.time() - missed[1] < MISS_REST:
            return "known"
        if photo.get("odd"):
            return self._miss(seen, number)
        if self.own_room() < OWN_FREE:
            raise Refused("There is no room for this on the server.", 507)

        def fetch(path: Path, part: str) -> dict | None:
            helper.tell({"get": part, "to": str(path)})
            # (Up to a day for a very long video on a slow line; a line that hangs is
            # given up by the helper itself.)
            answer = helper.hear(86400)
            if answer.get("lost") == "disk":
                raise Refused(AWAY, 503)
            return answer.get("got")
        name = str(photo["name"])
        try:
            said = self.added.bring(username, name, int(photo["size"]), photo.get("taken"), fetch,
                                    f"{Path(name).stem}.MOV" if photo.get("motion") else None,
                                    int(photo.get("motion") or 0), sure=(missed[0] if missed else 0) >= LOOKS - 1)
        except Refused as exc:
            if exc.status in (503, 507):  # (nowhere to put it: no fault of the photo's)
                raise
            said = {"lost": "refused"}
        except (OSError, sqlite3.Error):  # (this one, or everything: twenty in a row end the turn)
            if not self.added.there():
                raise
            said = {"lost": "refused"}
        if "lost" in said:
            return self._miss(seen, number, said["lost"])
        with seen:
            seen.execute("INSERT OR REPLACE INTO seen VALUES (?, ?, ?)", (number, said.get("key"), time.time()))
            seen.execute("DELETE FROM missed WHERE id = ?", (number,))
        return "new"


    @staticmethod
    def _miss(seen, number: str, why: str = "odd") -> str:
        """Noted, to be tried again. "odd": nothing was wrong with the way here."""
        with seen:
            seen.execute("INSERT INTO missed VALUES (?, 1, ?) ON CONFLICT (id) DO UPDATE"
                         " SET tries = tries + 1, at = excluded.at", (number, time.time()))
        return "odd" if why in ("odd", "look") else "lost"


def masked(apple_id: str) -> str:
    """"walt@example.com" -> "w•••@example.com": enough to know which one it is."""
    name, _, domain = apple_id.rpartition("@")
    return f"{name[:1]}•••@{domain}"


def hours(text: str) -> tuple[int, int]:
    """"9-21" -> (9, 21)."""
    m = re.fullmatch(r"(\d{1,2})-(\d{1,2})", text.strip())
    if not m or not 0 <= int(m[1]) < int(m[2]) <= 24:
        raise ValueError("--icloud-hours is two hours of a day, like 9-21")
    return int(m[1]), int(m[2])
