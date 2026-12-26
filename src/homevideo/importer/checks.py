"""What the importer looks at before it opens a file as a video, and the hours it keeps quiet.

A file must be of the kind its name says, and ClamAV must find nothing in it. Both programs
are given the file's bytes and open nothing themselves: on a Mac, a program that opens a file
of a network share for the first time can be held up by a question on a screen nobody looks at.
"""

from __future__ import annotations

import datetime as dt
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

VIDEO_EXT = {".mkv", ".mp4", ".m4v", ".mov", ".avi", ".ts", ".m2ts", ".webm"}
PARTIAL_MARKERS = (".part", ".!qb", ".aria2", ".crdownload", ".tmp", ".download")
# What `file` may call each kind.
MIME_OK = {
    ".mkv": {"video/x-matroska"},
    ".webm": {"video/webm", "video/x-matroska"},
    ".mp4": {"video/mp4", "video/quicktime", "video/x-m4v"},
    ".m4v": {"video/mp4", "video/x-m4v", "video/quicktime"},
    ".mov": {"video/quicktime", "video/mp4"},
    ".avi": {"video/x-msvideo"},
    ".ts": {"video/mp2t", "application/octet-stream"},
    ".m2ts": {"video/mp2t", "application/octet-stream"},
}
CHUNK = 1 << 20
WHOLE = 1024 * CHUNK  # a file up to this size is searched whole for viruses,
PART = 256 * CHUNK  # of a bigger one this much
LONGEST = 1800  # seconds for one search
FRESH, STALE = 20 * 3600, 14 * 86400  # seconds: when ClamAV's definitions are fetched again,
                                        # and when old ones won't do any more


def log(line: str) -> None:
    print(time.strftime("%Y-%m-%d %H:%M:%S"), line, flush=True)


# ---------------------------------------------------------------- quiet hours ---

@dataclass
class Quiet:
    """The hours of the night in which the disks are left alone."""
    start: dt.time
    end: dt.time
    since: dt.date = dt.date.min  # (the nights before this day are worked through)

    @classmethod
    def read(cls, hours: str, since: str | None = None) -> Quiet:
        """From "22:30-08:00" and "2026-03-10"."""
        start, _, end = hours.partition("-")
        return cls(dt.time.fromisoformat(start), dt.time.fromisoformat(end),
                   dt.date.fromisoformat(since) if since else dt.date.min)

    def over_at(self, now: dt.datetime) -> dt.datetime | None:
        """When it goes on, if ``now`` is one of these hours."""
        if now.date() < self.since:
            return None
        t = now.time()
        inside = self.start <= t < self.end if self.start <= self.end else t >= self.start or t < self.end
        if not inside:
            return None
        back = dt.datetime.combine(now.date(), self.end)
        return back + dt.timedelta(days=back <= now)


# --------------------------------------------------------------------- files ---

def files_of(item: Path) -> list[Path]:
    if item.is_file():
        return [item]
    return sorted(p for p in item.rglob("*") if p.is_file() or p.is_symlink())


def signature(item: Path) -> list:
    """What changes while something is still being copied there."""
    found = []
    for p in files_of(item):
        try:
            st = p.stat()
        except OSError:
            continue
        found.append((str(p), st.st_size, int(st.st_mtime)))
    return found


def mime(path: Path) -> str:
    with path.open("rb") as f:
        out = subprocess.run(["file", "--brief", "--mime-type", "-"], input=f.read(CHUNK), capture_output=True, timeout=60)
    return out.stdout.decode("utf-8", "replace").strip().lower()


class ClamAV:
    """The virus check. It holds nothing in memory between two files: its definitions, a good
    gigabyte, are read again for each, which takes some seconds."""

    def __init__(self, folder: Path):
        self.folder = folder  # its definitions

    def fetch(self) -> None:
        """Today's definitions. Without an answer yesterday's will do, for a while."""
        fetched = self.folder / "fetched"
        age = time.time() - fetched.stat().st_mtime if fetched.exists() else float("inf")
        if age < FRESH:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        settings = self.folder / "freshclam.conf"
        settings.write_text("DatabaseMirror database.clamav.net\n")
        try:
            r = subprocess.run(["freshclam", f"--config-file={settings}", f"--datadir={self.folder}", "--stdout"],
                               stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1800)
            wrong = r.stdout.strip()[-300:] if r.returncode else None
        except (OSError, subprocess.TimeoutExpired) as e:
            wrong = str(e)
        if wrong is None:
            fetched.touch()
        elif age > STALE:
            raise RuntimeError(f"the virus check has no definitions: {wrong}")
        else:
            log(f"virus definitions not fetched: {wrong}")

    def scan(self, path: Path) -> str | None:
        """The name of what it finds in a file, or None."""
        self.fetch()
        left = WHOLE if path.stat().st_size <= WHOLE else PART
        run = subprocess.Popen(
            ["clamscan", f"--database={self.folder}", "--no-summary", "--stdout", "--max-filesize=2000M", "--max-scansize=2000M",
             "--max-scantime=0", "--alert-exceeds-max=yes", "--alert-encrypted=yes", "--alert-broken=yes", "-"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        watch = threading.Timer(LONGEST, run.kill)
        watch.start()
        try:
            try:
                with path.open("rb") as f, run.stdin:
                    while left and (data := f.read(min(CHUNK, left))):
                        run.stdin.write(data)
                        left -= len(data)
            except BrokenPipeError:
                pass  # (it says why below)
            said = run.stdout.read().decode("utf-8", "replace").strip()
            code = run.wait(timeout=60)
        finally:
            watch.cancel()
            if run.poll() is None:
                run.kill()
                run.wait()
            run.stdout.close()
        if code == 0:
            return None
        found = [line.split(": ", 1)[-1].removesuffix(" FOUND") for line in said.splitlines() if line.endswith(" FOUND")]
        if code == 1 and found:
            return found[0]
        raise RuntimeError(f"the virus check failed: {said[-300:]}")
