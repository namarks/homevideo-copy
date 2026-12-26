"""What the parts of ``App`` share: hidden names, the login throttle, ``whole_truth``."""

from __future__ import annotations

import functools
import threading
import time

from ...faces.store import name_key as face_key
from ..store import name_key


class HiddenNames(frozenset):
    """The names of the people a login may not see, as keys. The site and the
    face store each compare names their own way (the face store also folds
    spellings such as full-width letters: NFKC), and a name is taken as the
    person by either, so both keys of every name are held and ``has`` asks both.
    Always ask ``has(name)``, never ``key in``."""

    @classmethod
    def of(cls, names) -> "HiddenNames":
        return cls(k for n in names for k in (name_key(n), face_key(n)))

    def has(self, name) -> bool:
        if not self or not name:
            return False
        name = str(name)
        return name_key(name) in self or face_key(name) in self


NOBODY = HiddenNames()


class LoginThrottle:
    """At most a few failed logins per address per minute."""

    def __init__(self, limit: int = 8, window: float = 60.0):
        self.limit, self.window = limit, window
        self.failures: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def blocked(self, addr: str) -> bool:
        now = time.monotonic()
        with self.lock:
            recent = [t for t in self.failures.get(addr, []) if now - t < self.window]
            self.failures[addr] = recent
            return len(recent) >= self.limit

    def failed(self, addr: str) -> None:
        with self.lock:
            self.failures.setdefault(addr, []).append(time.monotonic())


def whole_truth(method):
    """For the site's own bookkeeping (which names a People list should hold, which
    faces carry a name): the method works on everything there is, whoever asked.
    Leaving someone out is for what a login is sent, never for what is stored: a
    People list worked out from the faces one login may see would drop the others'."""
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        was = getattr(self._req, "whole", 0)
        self._req.whole = was + 1
        try:
            return method(self, *args, **kwargs)
        finally:
            self._req.whole = was
    return run
