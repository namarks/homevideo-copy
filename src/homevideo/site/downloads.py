"""Copies of movies and episodes to keep on a phone (offline viewing).

A phone gets the file itself when it is already small enough to carry
(``DIRECT_MAX_BYTES``, at most ``DIRECT_MAX_WIDTH`` px wide and playable as it
is). Anything bigger, a 4K film for one, gets a phone-sized copy: HEVC at most
1920 px wide, HDR kept as HDR (phones show it), AAC stereo, made on this
machine one at a time when someone asks for it and kept in the downloads folder
(``serve --downloads-root``), so the next phone that wants it gets it at once.
A phone may also ask for a smaller copy (720p) or, when it plays there, the
original: ``options`` lists each choice with its size (exact for a file that
exists, estimated from the running time for a copy not made yet).
The original is never touched.

A movie that has light versions to stream (``homevideo.site.streams``) has its copies
taken from those: the same picture with the main soundtrack, put into one file without
encoding anything again, which takes minutes instead of an hour.

The folder holds only names this module writes: ``<item id>-<key>.mp4`` (the
1080p copy) and ``<item id>-<key>-720.mp4``, where
the key changes with the original's size and modification time (not its path,
so a library mounted elsewhere keeps its copies), so a replaced file gets a new copy and the old one is removed once the new one is
made; ``.part`` files are copies being made.
"""

from __future__ import annotations

import hashlib
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
from pathlib import Path

from .photos import _tool, probe

DIRECT_MAX_BYTES = 6 * 1024 ** 3
DIRECT_MAX_WIDTH = 1920
COPY_WIDTH = 1920
VIDEO_KBPS = 4500  # HEVC 1080p: about 2 GB an hour with the sound
AUDIO_KBPS = 160
MIN_FREE_BYTES = 10 * 1024 ** 3
HDR_TRANSFERS = {"smpte2084", "arib-std-b67"}
NAME = re.compile(r"^[mes]\d+-[0-9a-f]{12}(-720)?\.mp4$")

# The copies a phone can ask for. "1080" is the one made when a file is too big
# to carry as it is; "720" is the smaller choice. ``crf`` is for the software
# encoders (no fixed bit rate there, so their sizes are less sure).
QUALITIES = {
    "1080": {"label": "High (1080p)", "width": COPY_WIDTH, "kbps": VIDEO_KBPS,
             "x265_crf": 24, "x264_crf": 21, "suffix": ""},
    "720": {"label": "Smaller (720p)", "width": 1280, "kbps": 2200,
            "x265_crf": 26, "x264_crf": 23, "suffix": "-720"},
}
ORIGINAL = "original"


def quality_of(name: str) -> str:
    """Which copy a file of the downloads folder is, by its name."""
    return "720" if name.endswith("-720.mp4") or name.endswith("-720.mp4.part") else "1080"


def estimate(item: dict, quality: str) -> int | None:
    """About how big the ``quality`` copy of ``item`` will be: its running time
    at that bit rate (plus a little for the container), never more than the
    original. None when the running time isn't known."""
    secs = item.get("runtime") or 0
    if not secs:
        return None
    size = int(secs * (QUALITIES[quality]["kbps"] + AUDIO_KBPS) * 1000 / 8 * 1.02)
    original = (item.get("file") or {}).get("size")
    return min(size, original) if original else size


def _width(resolution: str | None) -> int | None:
    try:
        return int(str(resolution).lower().split("x")[0])
    except (TypeError, ValueError):
        return None


def _encoders(ffmpeg: str) -> set[str]:
    try:
        listed = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True,
                                text=True, stdin=subprocess.DEVNULL, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    return {line.split()[1] for line in listed.splitlines()
            if len(line.split()) > 1 and line.startswith(" ")}


def copy_command(ffmpeg: str, src: Path, out: Path, info: dict, encoders: set[str],
                 quality: str = "1080") -> list[str]:
    """The ffmpeg command that makes the ``quality`` phone copy of ``src``
    (``info`` as ``photos.probe`` gives it): the best HEVC encoder here (the
    Mac's hardware one first), H.264 when there is none."""
    q = QUALITIES[quality]
    hdr = info.get("transfer") in HDR_TRANSFERS
    deep = hdr or "10" in str(info.get("pix_fmt") or "")
    scale = f"scale='min({q['width']},iw)':-2"
    video: list[str]
    if "hevc_videotoolbox" in encoders:
        video = ["-c:v", "hevc_videotoolbox", "-b:v", f"{q['kbps']}k", "-allow_sw", "1",
                 "-tag:v", "hvc1"]
        if deep:
            video += ["-profile:v", "main10", "-pix_fmt", "p010le"]
    elif "libx265" in encoders:
        video = ["-c:v", "libx265", "-preset", "fast", "-crf", str(q["x265_crf"]), "-tag:v", "hvc1",
                 "-pix_fmt", "yuv420p10le" if deep else "yuv420p"]
    else:
        # H.264 has no HDR on phones: such a source is shown in plain colours
        # only if this ffmpeg can bring it there (photos.hdr_steps).
        from .photos import hdr_steps
        steps = hdr_steps(ffmpeg, info.get("transfer"))
        if steps:
            scale = f"{steps[0]},{scale}"
        video = ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(q["x264_crf"]), "-pix_fmt", "yuv420p"]
        hdr = False
    colour = ["-color_primaries", "bt2020", "-color_trc", info["transfer"],
              "-colorspace", "bt2020nc"] if hdr else []
    return [ffmpeg, "-nostdin", "-v", "error", "-y", "-i", str(src),
            "-map", "0:v:0", "-map", "0:a:0?", "-vf", scale, *video, *colour,
            "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-ac", "2",
            "-sn", "-dn", "-map_metadata", "-1", "-movflags", "+faststart",
            "-progress", "pipe:1", "-f", "mp4", str(out)]


def join_command(ffmpeg: str, tracks: list[Path], language: str | None, out: Path) -> list[str]:
    """The ffmpeg command that puts a stream's picture and soundtrack (in ``language``)
    in one file, as they are. (Apple plays HEVC only with the tag ``hvc1``; the picture of
    a stream in H.264 is ``c720.mp4``.)"""
    inputs = [w for track in tracks for w in ("-i", str(track))]
    maps = [w for n in range(len(tracks)) for w in ("-map", str(n))]
    return [ffmpeg, "-nostdin", "-v", "error", "-y", *inputs, *maps, "-c", "copy",
            *([] if tracks[0].name.startswith("c") else ["-tag:v", "hvc1"]), "-map_metadata", "-1",
            *(["-metadata:s:a:0", f"language={language}"] if language else []),
            "-movflags", "+faststart", "-progress", "pipe:1", "-f", "mp4", str(out)]


class Downloads:
    """Phone copies of movies and episodes, made one at a time in the background."""

    def __init__(self, root: Path | None, min_free: int = MIN_FREE_BYTES, streams=None):
        self.root = Path(root) if root else None
        self.streams = streams  # (a streams.Streams, when there is one)
        self.min_free = min_free
        self._lock = threading.Lock()
        self._jobs: "queue.Queue[tuple[str, Path, Path]]" = queue.Queue()
        # Jobs are "<item id>/<quality>".
        self._waiting: list[str] = []  # jobs, in the order they will be made
        self._making: dict[str, float] = {}  # job -> fraction done
        self._failed: dict[str, str] = {}  # job -> why (until asked again)
        self._worker: threading.Thread | None = None
        if self.root is not None and self.root.is_dir():
            for part in self.root.glob("*.mp4.part"):  # cut short by a restart
                if NAME.match(part.name[:-5]):
                    part.unlink(missing_ok=True)

    # ---- what a phone should fetch --------------------------------------------

    @staticmethod
    def needs_copy(item: dict) -> bool:
        file = item.get("file") or {}
        width = _width(file.get("resolution"))
        size = file.get("size") or 0
        return not (file.get("playable") and size <= DIRECT_MAX_BYTES
                    and (width is None or width <= DIRECT_MAX_WIDTH))

    def copy_path(self, item: dict, quality: str = "1080") -> Path | None:
        src = (item.get("file") or {}).get("_path")
        if self.root is None or not src:
            return None
        try:
            st = Path(src).stat()
        except OSError:
            return None
        # Not keyed on the path: a library moved or mounted elsewhere keeps its
        # copies (so nothing joins move_paths); the item id says which film.
        key = hashlib.sha1(f"{st.st_size}\0{int(st.st_mtime)}".encode()).hexdigest()[:12]
        return self.root / f"{item['id']}-{key}{QUALITIES[quality]['suffix']}.mp4"

    def light_version(self, copy: Path) -> tuple[list[Path], str | None] | None:
        """The files of the movie's stream that this copy can be put together from, and
        the soundtrack's language."""
        item_id, key = copy.name.split(".")[0].split("-")[:2]
        return self.streams.one_version(item_id, key, quality_of(copy.name)) if self.streams else None

    def _size(self, item: dict, quality: str) -> int | None:
        """About how big a copy not made yet will be."""
        path = self.copy_path(item, quality)
        light = self.light_version(path) if path else None
        try:
            return sum(f.stat().st_size for f in light[0]) if light else estimate(item, quality)
        except OSError:
            return estimate(item, quality)

    @staticmethod
    def offered(item: dict) -> list[str]:
        """The choices a phone gets for ``item``, best first: the original when
        it plays on a phone, the 1080p copy when the original is too big to
        carry (or doesn't play), the 720p copy for anything wider than that
        that it would make clearly smaller."""
        file = item.get("file") or {}
        width = _width(file.get("resolution"))
        needs = Downloads.needs_copy(item)
        out = [ORIGINAL] if file.get("playable") else []
        if needs:
            out.append("1080")
        smaller = estimate(item, "720")
        if ((width or 0) > QUALITIES["720"]["width"] or (width is None and needs)) \
                and not (smaller and file.get("size") and smaller > 0.7 * file["size"]):
            out.append("720")  # (not when it would hardly be smaller than the original)
        return out

    def _copy_state(self, item: dict, quality: str, start: bool) -> dict:
        """One copy's state (the ``copy`` of ``state``); with ``start``, a
        missing one is put in line to be made."""
        path = self.copy_path(item, quality)
        if path is None:
            why = ("this server isn't set up to convert videos for downloading" if self.root is None
                   else "the original file can't be reached")
            return {"state": "unavailable", "why": why}
        job = f"{item['id']}/{quality}"
        with self._lock:
            if path.is_file():
                return {"state": "ready", "bytes": path.stat().st_size}
            if job in self._making:
                return {"state": "making", "progress": round(self._making[job], 3)}
            if job in self._waiting:
                return {"state": "queued", "ahead": self._waiting.index(job) + len(self._making)}
            if job in self._failed and not start:
                return {"state": "failed", "why": self._failed[job]}
            if start:
                self._failed.pop(job, None)
                self._waiting.append(job)
                self._jobs.put((job, Path(item["file"]["_path"]), path))
                self._ensure_worker()
                return {"state": "queued", "ahead": len(self._waiting) - 1 + len(self._making)}
            return {"state": "none"}

    def state(self, item: dict, start: bool = False, quality: str | None = None) -> dict:
        """What a phone should download for ``item`` (a movie or episode as
        MediaLibrary holds it): ``{"use": "original" | "copy", "original":
        {"bytes", "playable"}, "copy": {"state": none | queued | making | ready
        | failed | unavailable, "progress", "bytes", "why"}, "options": [...],
        "default"}``. ``copy`` is the 1080p one; ``options`` lists every choice
        (``quality``, ``label``, ``bytes``, ``exact`` and, for a copy, its
        ``state``). With ``start``, the copy asked for (``quality``; the 1080p
        one when none is named and it is needed) is put in line to be made.
        ValueError for a ``quality`` not offered for this item."""
        file = item.get("file") or {}
        offered = self.offered(item)
        if quality is not None and quality not in offered:
            raise ValueError(f"no {quality} download of this one")
        out = {"item": item["id"],
               "original": {"bytes": file.get("size"), "playable": bool(file.get("playable"))},
               "use": "original", "copy": None}
        wanted = quality if quality is not None else ("1080" if "1080" in offered else None)
        copies = {q: self._copy_state(item, q, start and wanted == q)
                  for q in offered if q != ORIGINAL}
        if "1080" in copies:  # (offered exactly when the original needs a copy)
            out["use"] = "copy"
            out["copy"] = copies["1080"]
        options = []
        for q in offered:
            if q == ORIGINAL:
                options.append({"quality": q, "label": "Original", "bytes": file.get("size"),
                                "exact": True, "state": "ready"})
                continue
            st = copies[q]
            ready = st["state"] == "ready"
            options.append({"quality": q, "label": QUALITIES[q]["label"],
                            "bytes": st["bytes"] if ready else self._size(item, q),
                            "exact": ready, **{k: v for k, v in st.items() if k != "bytes"}})
        out["options"] = options
        out["default"] = "1080" if "1080" in copies else (offered[0] if offered else None)
        return out

    def ready_copy(self, item: dict, quality: str = "1080") -> Path | None:
        if quality not in QUALITIES or quality not in self.offered(item):
            return None
        path = self.copy_path(item, quality)
        return path if path is not None and path.is_file() else None

    def busy(self) -> tuple[list[str], int]:
        """The items whose copies are being made, and how many copies wait."""
        with self._lock:
            return [job.split("/")[0] for job in self._making], len(self._waiting)

    # ---- making copies ---------------------------------------------------------

    def _ensure_worker(self) -> None:
        if self._worker is None or not self._worker.is_alive():
            self._worker = threading.Thread(target=self._run, name="downloads", daemon=True)
            self._worker.start()

    def _run(self) -> None:
        while True:
            try:
                job, src, out = self._jobs.get(timeout=5)
            except queue.Empty:
                with self._lock:
                    if self._jobs.empty():
                        self._worker = None
                        return
                continue
            with self._lock:
                if job in self._waiting:
                    self._waiting.remove(job)
                self._making[job] = 0.0
            try:
                why = self.make(job, src, out)
            except Exception as exc:  # one bad file never stops the line
                why = f"{type(exc).__name__}: {exc}"
            with self._lock:
                self._making.pop(job, None)
                if why:
                    self._failed[job] = why

    def make(self, job: str, src: Path, out: Path) -> str | None:
        """Make one copy (which one, by ``out``'s name); None when done, else
        why not. ``job`` is the item id, or "<item id>/<quality>"."""
        iid = job.split("/", 1)[0]
        quality = quality_of(out.name)
        ffmpeg = _tool("ffmpeg")
        if not ffmpeg:
            return "ffmpeg is not installed"
        out.parent.mkdir(parents=True, exist_ok=True)
        if shutil.disk_usage(out.parent).free < self.min_free:
            return "not enough free space for the copy"
        info = probe(src)
        if not info.get("vcodec"):
            return "the original can't be read"
        part = out.with_name(out.name + ".part")
        light = self.light_version(out)
        cmd = (join_command(ffmpeg, *light, part) if light
               else copy_command(ffmpeg, src, part, info, _encoders(ffmpeg), quality))
        secs = info.get("secs") or 0
        # stderr goes to a file, not a pipe: a damaged film can print enough
        # warnings to fill a pipe while we read progress, and both would wait.
        with tempfile.TemporaryFile("w+", errors="replace") as log:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log,
                                    stdin=subprocess.DEVNULL, text=True)
            for line in proc.stdout:
                if line.startswith("out_time_us=") and secs:
                    try:
                        done = int(line.split("=", 1)[1]) / 1e6 / secs
                    except ValueError:
                        continue
                    with self._lock:
                        self._making[job] = max(0.0, min(0.99, done))
            code = proc.wait()
            log.seek(0)
            err = log.read()
        if code != 0 or not part.is_file() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
            return "making the copy failed: " + (err.strip().splitlines() or ["ffmpeg failed"])[-1]
        os.replace(part, out)
        # Copies of an earlier file go (of any quality: their key is another);
        # the other quality of this same file stays.
        key = out.name[len(iid) + 1:len(iid) + 13]
        for old in out.parent.glob(f"{iid}-*.mp4"):
            if old != out and NAME.match(old.name) and old.name[len(iid) + 1:len(iid) + 13] != key:
                old.unlink(missing_ok=True)
        return None
