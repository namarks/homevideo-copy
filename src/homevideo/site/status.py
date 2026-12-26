"""How the server itself is doing, for the admins' Manage page: the space left where the
library lives, the last backup, the regular jobs, and what is being worked on.

The space is measured where the site already keeps things (its photos, movies,
uploads...). Two things it can't know are said in ``server.json`` beside ``site.db``,
read again every time, so a change needs no restart. Every part of it is optional::

    {"storage": "NAS",
     "backup": "/path/of/the/backups",
     "jobs": [{"name": "New photos", "log": "/path/daily-photos.log",
               "hours": 26, "nothing": "no new photos"}]}

``storage`` is what to call the disks that are not this machine's own; ``backup`` the
folder ``backup`` copies to (its ``latest.json`` says when). A job's log has lines like
``2026-01-31 14:05:04 ---- backup start`` and ``2026-01-31 14:05:09 ---- backup done
(rc 0)``; ``nothing`` is what it says when it stops early because there was nothing to
do, and a job that hasn't started for ``hours`` is late.

Most of this is on a network share, which can take minutes to answer when it is in
trouble. Nobody waits for that: ``Asking`` gives every question a few seconds.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from pathlib import Path
from typing import Callable

from .backup import STAMP

NOTES = "server.json"
WAIT_SECS = 4.0
LATE_HOURS = 36
TAIL_BYTES = 256 * 1024
RUNNING_SECS = 3 * 3600  # a log nobody wrote to for this long: the job stopped partway
LINE = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) ---- (.*?)\b(start|done)\b(.*)$")
FAILED = re.compile(r"\brc[ =]?-?0*[1-9]")
NO_ANSWER = object()


class Asking:
    """Questions to disks, each with its own thread. One that got no answer yet is not
    asked again until it has (or a share in trouble would collect threads)."""

    def __init__(self, wait: float = WAIT_SECS):
        self.wait = wait
        self._lock = threading.Lock()
        self._going: dict[str, tuple[threading.Thread, list]] = {}

    def __call__(self, questions: dict[str, Callable]) -> dict:
        """{key: what its function answers, None when it failed, or NO_ANSWER}."""
        with self._lock:
            mine = {}
            for key, ask in questions.items():
                going = self._going.get(key)
                if going is None or not going[0].is_alive():
                    box: list = []
                    going = threading.Thread(target=self._ask, args=(ask, box), daemon=True), box
                    self._going[key] = going
                    going[0].start()
                mine[key] = going
        until = time.monotonic() + self.wait
        out = {}
        for key, (thread, box) in mine.items():
            thread.join(max(0.0, until - time.monotonic()))
            out[key] = box[0] if box else NO_ANSWER
        return out

    @staticmethod
    def _ask(ask: Callable, box: list) -> None:
        try:
            box.append(ask())
        except (OSError, ValueError, KeyError, TypeError):  # (a file that says something else)
            box.append(None)


def read_notes(path: Path) -> dict:
    try:
        notes = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return notes if isinstance(notes, dict) else {}


# ---- space ---------------------------------------------------------------------


def measure(folder: Path) -> dict:
    """How full the disk ``folder`` is on."""
    use = shutil.disk_usage(folder)
    return {"disk": os.stat(folder).st_dev, "total": use.total, "used": use.used, "free": use.free}


def disks(found: list[tuple[str, dict]], own: dict | None) -> list[dict]:
    """The disks behind (what is kept there, ``measure``) pairs, each once, this
    machine's own last. Shares of one volume are different disks to this machine, but
    say the same size and (but for what was just written) the same use."""
    out: list[dict] = []
    for name, m in found:
        if own and m["disk"] == own["disk"]:
            continue
        same = next((d for d in out if d["total"] == m["total"]
                     and abs(d["used"] - m["used"]) <= m["total"] / 1000), None)
        if same is None:
            out.append({"holds": [name], "own": False, **{k: m[k] for k in ("total", "used", "free")}})
        elif name not in same["holds"]:
            same["holds"].append(name)
    out.sort(key=lambda d: -d["total"])
    if own:
        out.append({"holds": [], "own": True, **{k: own[k] for k in ("total", "used", "free")}})
    return out


# ---- backup and jobs -----------------------------------------------------------


def last_backup(folder: Path) -> dict:
    """What the newest backup in ``folder`` says of itself (homevideo.site.backup)."""
    report = json.loads((folder / "latest.json").read_text("utf-8"))
    at = time.mktime(time.strptime(report["at"], STAMP))
    copies = report["copies"]
    return {"at": at, "copies": len(copies), "bytes": sum(c["bytes"] for c in copies),
            "late": time.time() - at > LATE_HOURS * 3600}


def job_state(job: dict, now: float | None = None) -> dict:
    """How a job's last run went, from its log: {name, state, started, ended}. State:
    "ok", "running", "failed", "stopped" (it began and never said it was done), "late"
    or "unknown" (nothing in the log says)."""
    now = time.time() if now is None else now
    log = Path(str(job.get("log") or ""))
    out = {"name": str(job.get("name") or log.stem), "state": "unknown", "started": None, "ended": None}
    with open(log, "rb") as f:
        size = f.seek(0, os.SEEK_END)
        written = os.fstat(f.fileno()).st_mtime
        f.seek(max(0, size - TAIL_BYTES))
        lines = f.read().decode("utf-8", "replace").splitlines()
    nothing, failed, last = str(job.get("nothing") or ""), False, None
    for line in lines:
        said = LINE.match(line)
        if said:
            last = time.mktime(time.strptime(said[1], "%Y-%m-%d %H:%M:%S"))
        if said and said[3] == "start":
            out["started"], out["ended"], failed = last, None, False
        elif out["started"] is None:
            continue
        elif said:
            out["ended"], failed = last, failed or bool(FAILED.search(said[4]))
        elif "ERROR:" in line:
            failed = True
        elif nothing and nothing in line:
            out["ended"] = written
    if out["started"] is None:
        return out
    hours = job.get("hours") if isinstance(job.get("hours"), (int, float)) else LATE_HOURS
    if failed:
        out["state"] = "failed"
    elif out["ended"] is None:
        out["state"] = "running" if now - written < RUNNING_SECS else "stopped"
    else:
        out["state"] = "late" if now - out["started"] > hours * 3600 else "ok"
    return out
