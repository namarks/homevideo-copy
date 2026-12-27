"""Finding photos by what is in the picture: "a dog in the snow", which nobody wrote anywhere.

``serve --looks DIR --photo-vectors FILE`` starts a small program beside the site
(homevideo.faces.clip_words, which says what DIR holds) the first time someone opens the
library, with ``--looks-python``: it needs numpy and onnxruntime, the site does not. It
turns the words of a search into a vector and says which photos are near it. Both stay on
this computer. When it does not answer, the search goes on without it.
"""

from __future__ import annotations

import json
import queue
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path

PROGRAM = Path(__file__).parents[1] / "faces" / "clip_words.py"
NEAR = 3.0  # how far above the average photo one has to be (standard deviations)
SPREAD = 2.5  # and how far behind the nearest one: some searches have a few very near ones
MOST = 120  # photos shown for a search
WAIT = 4.0  # seconds a search waits for an answer
START = 120.0  # seconds the program has to load its model
REST = 60.0  # seconds without trying again once it did not answer
KEPT = 100  # searches remembered


class Looks:
    def __init__(self, model: Path, vectors: Path, python: str | None = None, program: Path = PROGRAM):
        self.vectors = Path(vectors)
        # (A program of its own, not "-m homevideo...": those are jobs a new version waits for.)
        self.command = [python or sys.executable, "-I", str(program), "--state", str(vectors), "--model", str(model)]
        self._lock = threading.Lock()  # the memory below
        self._asking = threading.Lock()  # one question at a time
        self._found: OrderedDict[tuple, list] = OrderedDict()
        self._silent = 0.0  # nothing is asked before this
        self._run = self._said = None  # the program, and what it answers
        self._ready = threading.Event()
        self._n = 0

    def _start(self) -> None:
        """Have the program running (called while ``_asking``)."""
        if self._run is not None and self._run.poll() is None:
            return
        self._ready, self._said = threading.Event(), queue.Queue()
        self._run = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)

        def listen(run, ready, said):
            for line in run.stdout:
                if ready.is_set():
                    said.put(json.loads(line))
                ready.set()  # (its first line: the model is loaded)
            said.put(None)
            ready.set()
            run.wait()
        threading.Thread(target=listen, args=(self._run, self._ready, self._said), daemon=True).start()

    def wake(self) -> None:
        """Someone opens the library: load the model before the first search."""
        if time.monotonic() < self._silent:
            return

        def run():
            with self._asking:
                try:
                    self._start()
                except OSError as exc:
                    self._rest(exc)
        threading.Thread(target=run, daemon=True).start()

    def _rest(self, why) -> None:
        print(f"photos by what is in them: {why}; tried again later", flush=True)
        self._silent = time.monotonic() + REST

    def near(self, text: str) -> list[tuple[int, float]]:
        """[(photo id, how near)], the nearest first; [] when nothing is, or nobody answers."""
        try:
            key = (" ".join(text.lower().split()), self.vectors.stat().st_mtime_ns)
        except OSError:
            return []
        with self._lock:
            if key in self._found:
                self._found.move_to_end(key)
                return self._found[key]
        end = time.monotonic() + WAIT
        if time.monotonic() < self._silent or not self._asking.acquire(timeout=WAIT):
            return []
        try:
            found = self._ask(key[0], end)
        except (OSError, ValueError) as exc:
            self._rest(exc)
            return []
        finally:
            self._asking.release()
        if found is not None:
            with self._lock:
                self._found[key] = found
                while len(self._found) > KEPT:
                    self._found.popitem(last=False)
        return found or []

    def _ask(self, text: str, end: float) -> list | None:
        self._start()
        if not self._ready.wait(max(0.0, end - time.monotonic())):
            return None  # (still loading: the next search has it)
        self._n += 1
        self._run.stdin.write(json.dumps({"n": self._n, "text": text}) + "\n")
        self._run.stdin.flush()
        while True:
            try:
                answer = self._said.get(timeout=max(0.0, end - time.monotonic()))
            except queue.Empty:
                raise OSError("no answer in time") from None
            if answer is None:
                self._run = None  # (it may take a moment to be gone: the next is another)
                raise OSError("its program ended")
            if answer.get("n") == self._n:  # (not a late one to an earlier question)
                break
        if "found" not in answer:
            raise ValueError(answer.get("error") or "no answer")
        return [(int(i), float(near)) for i, near in answer["found"]]
