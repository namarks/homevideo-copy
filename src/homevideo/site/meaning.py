"""Finding a moment by what a search means, not by its letters: "silly antics" is near
"children chase each other", which holds neither word.

A small embedding model turns a text into a few hundred numbers, near each other for texts
that mean about the same. It runs in Ollama (https://ollama.com) on this computer:

    ollama pull embeddinggemma:300m-qat-q8_0
    python -m homevideo.site serve ... --meaning http://127.0.0.1:11434

What happens in the videos (``item_words``, kind "seen", see homevideo.site.words) is turned
into numbers once, in the background, and kept in ``meaning.db`` beside site.db, each text
under a hash of itself and the model's name: moving a video or cutting it another way needs
nothing new, and a text that is gone from the site goes from here. The file can be deleted
at any time; it is made again. A search costs one question to the model. When that does not
answer, the site searches by words alone, as it does without ``--meaning``.

The words of every search, and the descriptions, go to the address given: keep it at home.
"""

from __future__ import annotations

import hashlib
import json
import math
import operator
import sqlite3
import threading
import time
import urllib.request
from array import array
from collections import OrderedDict
from contextlib import closing
from pathlib import Path

NAME = "meaning.db"
MODEL = "embeddinggemma:300m-qat-q8_0"
# How this model wants to be told a search from what is searched (its model card).
SEARCH, TEXT = "task: search result | query: {}", "title: none | text: {}"
BATCH = 32  # texts a question while the library is taken in
WAIT = 4.0  # seconds a search waits for the model (the first after a rest loads it)
REST = 60.0  # seconds without asking again once it did not answer
KEPT = 300  # searches remembered
AWAKE = 30  # minutes the model stays in memory after a question

# (math.sumprod is new in Python 3.12, and several times as fast.)
dot = getattr(math, "sumprod", None) or (lambda a, b: sum(map(operator.mul, a, b)))


def unit(numbers) -> array:
    size = math.sqrt(sum(x * x for x in numbers)) or 1.0
    return array("f", (x / size for x in numbers))


class Meaning:
    def __init__(self, path: Path, url: str, model: str = MODEL):
        self.path, self.url, self.model = Path(path), url.rstrip("/"), model
        self._lock = threading.Lock()  # the memory below
        self._taking = threading.Lock()  # one ``take_in`` at a time
        self._asked: OrderedDict[str, array] = OrderedDict()
        self._silent = 0.0  # it did not answer: nothing is asked before this
        self._texts = None  # the texts taken in last, as they were handed over
        self._woken = -math.inf  # when it was last asked anything
        with closing(self._db()) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS vector (key TEXT PRIMARY KEY, numbers BLOB NOT NULL)")
            self._vectors = {key: array("f", numbers) for key, numbers in db.execute("SELECT key, numbers FROM vector")}

    def _db(self):
        return sqlite3.connect(self.path, timeout=30)

    def key(self, text: str) -> str:
        return hashlib.sha256(f"{self.model}\0{text}".encode()).hexdigest()

    def ask(self, texts: list[str], wait: float) -> list[array]:
        """The numbers of these texts, from the model. OSError or ValueError when it has none."""
        self._woken = time.monotonic()
        req = urllib.request.Request(f"{self.url}/api/embed", headers={"Content-Type": "application/json"},
                                     data=json.dumps({"model": self.model, "input": texts, "keep_alive": f"{AWAKE}m"}).encode())
        with urllib.request.urlopen(req, timeout=wait) as r:
            answer = json.load(r)
        found = answer.get("embeddings") if isinstance(answer, dict) else None
        if not isinstance(found, list) or len(found) != len(texts) or not all(found):
            raise ValueError("no numbers in the model's answer")
        return [unit(v) for v in found]

    def wake(self) -> None:
        """Someone opens the library: have the model in memory, in the background, before the
        first search, which would not wait long enough for it on a busy computer."""
        with self._lock:
            now = time.monotonic()
            if now - self._woken < AWAKE * 60 / 2 or now < self._silent:
                return
            self._woken = now

        def run():
            try:
                self.ask([SEARCH.format("hello")], 120)
            except (OSError, ValueError):
                return
            with self._lock:
                self._silent = 0.0  # (a search meanwhile may have given up on it)
        threading.Thread(target=run, daemon=True).start()

    # ---- what can be found

    def follow(self, texts, wait: bool = False) -> None:
        """Have the numbers of just these texts (a collection that is replaced, never
        changed, when the library's words change), made in the background."""
        with self._lock:
            if texts is self._texts or (not wait and time.monotonic() < self._silent):
                return
            before, self._texts = self._texts, texts

        def run():
            try:
                self.take_in(texts)
            except (OSError, ValueError, sqlite3.Error) as exc:
                print(f"search by meaning: {exc}; tried again later", flush=True)
                with self._lock:
                    self._silent = time.monotonic() + REST
                    if self._texts is texts:
                        self._texts = before
        if wait:
            run()
        else:
            threading.Thread(target=run, daemon=True).start()

    def take_in(self, texts) -> None:
        with self._taking:
            want = {self.key(t): t for t in texts}
            gone = [k for k in self._vectors if k not in want]
            if gone:
                with closing(self._db()) as db, db:
                    db.executemany("DELETE FROM vector WHERE key = ?", [(k,) for k in gone])
                with self._lock:
                    self._vectors = {k: v for k, v in self._vectors.items() if k in want}
            new = [k for k in want if k not in self._vectors]
            for i in range(0, len(new), BATCH):
                keys = new[i:i + BATCH]
                rows = list(zip(keys, self.ask([TEXT.format(want[k]) for k in keys], 120)))
                with closing(self._db()) as db, db:
                    db.executemany("INSERT OR REPLACE INTO vector (key, numbers) VALUES (?, ?)",
                                   [(k, v.tobytes()) for k, v in rows])
                with self._lock:
                    self._vectors = {**self._vectors, **dict(rows)}

    # ---- a search

    def near(self, phrase: str, least: float) -> dict[str, float]:
        """{key of a text: how near it is in meaning, up to 1} for the texts at least this
        near; {} when the model does not answer."""
        phrase = " ".join(phrase.lower().split())
        with self._lock:
            vectors, asked = self._vectors, self._asked.get(phrase)
            if asked is not None:
                self._asked.move_to_end(phrase)
            elif time.monotonic() < self._silent:
                return {}
        if not phrase or not vectors:
            return {}
        if asked is None:
            try:
                asked = self.ask([SEARCH.format(phrase)], WAIT)[0]
            except (OSError, ValueError):
                with self._lock:
                    self._silent = time.monotonic() + REST
                return {}
            with self._lock:
                self._asked[phrase] = asked
                while len(self._asked) > KEPT:
                    self._asked.popitem(last=False)
        return {k: like for k, v in vectors.items() if len(v) == len(asked) and (like := dot(asked, v)) >= least}
