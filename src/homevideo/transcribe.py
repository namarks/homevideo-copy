"""Write down what was said in the videos, so the family site's search finds it.

A speech-to-text run (whisper.cpp's ``whisper-cli``) over every tape scene the
site shows and every phone video in faces.db. It writes a words file the site
keeps with ``python -m homevideo.site import-words`` (see homevideo.site.words):

    {"item": "scene:<tape>:<scene>", "kind": "said",
     "segments": [{"at": 12.5, "end": 14.0, "text": "blow out the candles"}, ...]}
    {"item": "photo:<faces.db media id>", "kind": "said", "segments": [...]}

Two steps, so the NAS is only read while it may be:

* audio: the sound of each video, read once from where it lies (the NAS) into
  ``WORK/audio/<key>.wav`` (16 kHz mono). Only inside ``--window`` (the hours
  the NAS may be busy); outside it, it waits.
* text: ``whisper-cli`` over each waiting wav, into ``WORK/text/<key>.json``
  (its own full JSON output), stamped with the video's size and time. This
  reads only the Mac's disk, at any hour. The
  wav is kept (about 115 MB an hour of sound) for a later step that tells
  voices apart without reading the NAS again; ``--drop-audio`` removes it once
  its text is kept.

``run`` does both at once (one thread reads sound, the other listens), skips
what is done, and can be stopped and started again. Videos written down before
are looked at again (inside the window): one whose file changed since (a clip
moved to the next scene and the scene joined again) is written down afresh,
so the next ``words`` and ``import-words`` replace what it said. ``words`` turns the text
files into the words file, leaving out what speech-to-text makes up over
music, noise and silence (see ``clean_segments``).

    python -m homevideo.transcribe list  --out OUT [--faces faces.db] [--exclude-tape '#1']
    python -m homevideo.transcribe run   --out OUT [--faces faces.db] -w WORK \\
        --model ggml-large-v3-turbo.bin [--vad-model ggml-silero-v5.1.2.bin] \\
        [--window 09:00-19:00] [--only scene|photo] [--limit N]
    python -m homevideo.transcribe words -w WORK -o said.jsonl [--out OUT --faces faces.db]

Videos are found anew on every start (paths may move); what is done is known
by the item, not the path.
"""

from __future__ import annotations

import argparse
import difflib
import hashlib
import json
import os
import queue
import re
import sqlite3
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

RATE = 16000
LANGUAGE = "en"
MIN_SECONDS = 1.0  # shorter videos have nothing worth listening to


@dataclass
class Video:
    item: str  # "scene:<tape>:<scene>" or "photo:<media id>"
    path: Path
    seconds: float | None = None
    title: str = ""

    @property
    def key(self) -> str:
        return key_of(self.item)


def key_of(item: str) -> str:
    """A file name for an item: readable, and unique even when tape names hold
    spaces or '#' ("scene:VHS 1:3" -> "scene_VHS_1_3-1a2b3c4d")."""
    plain = re.sub(r"[^A-Za-z0-9]+", "_", item).strip("_")
    return f"{plain}-{hashlib.sha1(item.encode()).hexdigest()[:8]}"


# ---------------------------------------------------------------- the videos

def scene_videos(out_root: Path, exclude: list[str] | None = None,
                 media_root: Path | None = None) -> list[Video]:
    """The tape scenes the site shows (not "Blank or noise"), with their files."""
    from .site.library import Library
    lib = Library(out_root, media_root=media_root, exclude=exclude or [])
    lib.refresh()
    out = []
    for sid, s in lib.scenes.items():
        if s.get("blank") or not s.get("_video"):
            continue
        out.append(Video(f"scene:{sid}", Path(s["_video"]), s.get("duration"), s.get("title") or ""))
    return out


def tape_dirs(out_root: Path, media_root: Path | None = None) -> set[str]:
    """The scenes folder of every tape under OUT, tapes left out and blank ones
    too (as the site finds them: ``Library._video_path``), so no tape scene is
    ever taken for a phone video."""
    out = set()
    for manifest in Path(out_root).glob("*/clips.json"):
        try:
            data = json.loads(manifest.read_text())
        except (OSError, ValueError):
            continue
        scenes_dir = data.get("scenes_dir")
        if media_root:
            out.add(str(Path(media_root) / (Path(scenes_dir).name if scenes_dir
                                            else manifest.parent.name)))
        if scenes_dir:
            out.add(str(Path(scenes_dir)))
    return out


def phone_videos(faces_db: Path, skip_paths: set[str] = frozenset()) -> list[Video]:
    """The videos in faces.db the site shows as videos (not the motion half of a
    Live Photo, which is hidden), oldest first. ``skip_paths`` leaves out files
    that are tape scenes."""
    db = sqlite3.connect(f"file:{faces_db}?mode=ro", uri=True)
    try:
        rows = db.execute("SELECT id, path FROM media WHERE kind = 'video' AND hidden = 0 "
                          "ORDER BY taken_at, id").fetchall()
    finally:
        db.close()
    return [Video(f"photo:{mid}", Path(path)) for mid, path in rows if path not in skip_paths]


def all_videos(out_root: Path | None, faces_db: Path | None, exclude: list[str] | None = None,
               media_root: Path | None = None, only: str | None = None) -> list[Video]:
    scenes = scene_videos(out_root, exclude, media_root) if out_root else []
    phones = []
    if faces_db:
        phones = phone_videos(faces_db, {str(v.path) for v in scenes})
        if out_root:  # tape scenes in faces.db sit under a tape's scenes folder
            dirs = tape_dirs(out_root, media_root) | {str(v.path.parent) for v in scenes}
            phones = [v for v in phones if str(v.path.parent) not in dirs]
    if only == "scene":
        return scenes
    if only == "photo":
        return phones
    return scenes + phones


# ---------------------------------------------------------------- the window

def parse_window(text: str | None) -> tuple[int, int] | None:
    """"09:00-19:00" -> (540, 1140) minutes; None for no window."""
    if not text:
        return None
    m = re.fullmatch(r"(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})", text.strip())
    if not m:
        raise ValueError(f"window must look like 09:00-19:00, not {text!r}")
    a, b = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
    if not (0 <= a < 1440 and 0 < b <= 1440 and a != b):
        raise ValueError(f"bad window {text!r}")
    return a, b


def in_window(window: tuple[int, int] | None, now: datetime | None = None) -> bool:
    if window is None:
        return True
    now = now or datetime.now()
    m = now.hour * 60 + now.minute
    a, b = window
    return a <= m < b if a < b else (m >= a or m < b)


# ---------------------------------------------------------------- the steps

def audio_tracks(path: Path) -> int:
    """How many sound tracks the file has (ffprobe). A file ffprobe cannot read
    (say, a passing SMB error) raises, so it is tried again later rather than
    written down as silent."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a",
                        "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise subprocess.CalledProcessError(r.returncode, "ffprobe", r.stdout, r.stderr)
    return len(r.stdout.split())


def file_mark(path: Path) -> list[int]:
    """[size, mtime in ns] of a video: what tells a rebuilt scene (move-clips,
    scenes joined again under the same name) from the one written down."""
    st = path.stat()
    return [st.st_size, st.st_mtime_ns]


def extract_audio(src: Path, dest: Path, tracks: int = 1) -> float:
    """The sound of ``src`` as 16 kHz mono 16-bit wav at ``dest`` (written whole:
    a half-made file never has the final name). Every sound track is mixed in:
    the tapes keep left and right as two mono tracks, and ffmpeg alone would
    take only the first. When the mix fails (a recent iPhone's second track is
    4-channel spatial sound ffmpeg cannot decode), the first track alone is
    used. Returns its length in seconds."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + ".part.wav")
    base = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src)]
    out = ["-vn", "-ac", "1", "-ar", str(RATE), "-c:a", "pcm_s16le", str(part)]
    first = base + ["-map", "0:a:0"] + out
    try:
        if tracks > 1:
            ins = "".join(f"[0:a:{i}]" for i in range(tracks))
            mix = base + ["-filter_complex", f"{ins}amix=inputs={tracks}:duration=longest[a]",
                          "-map", "[a]"] + out
            try:
                subprocess.run(mix, check=True, capture_output=True)
            except subprocess.CalledProcessError:
                subprocess.run(first, check=True, capture_output=True)
        else:
            subprocess.run(first, check=True, capture_output=True)
    except subprocess.CalledProcessError:
        part.unlink(missing_ok=True)
        raise
    os.replace(part, dest)
    return wav_seconds(dest)


def wav_seconds(path: Path) -> float:
    """Length of a 16 kHz mono 16-bit wav from its size (the header is 44 bytes
    for ffmpeg's output; close enough to decide 'too short')."""
    return max(0.0, (path.stat().st_size - 44) / (RATE * 2))


def whisper_command(cli: str, model: Path, wav: Path, out_base: Path, *, language: str,
                    vad_model: Path | None, threads: int | None, prompt: str | None) -> list[str]:
    """whisper-cli's arguments. ``-mc 0``: no text carried from one 30 s window to
    the next, which is what lets it loop on a line over noisy tape sound. No VAD
    by default: on the tapes Silero's voice detection drops real talk (tested
    on a few videos: without it every line was caught, and the loops
    it then makes are left out by ``clean_segments``)."""
    cmd = [cli, "-m", str(model), "-f", str(wav), "-l", language, "-ojf", "-of", str(out_base),
           "-np", "-mc", "0"]
    if vad_model:
        cmd += ["--vad", "-vm", str(vad_model)]
    if threads:
        cmd += ["-t", str(threads)]
    if prompt:
        cmd += ["--prompt", prompt]
    return cmd


def transcribe(cli: str, model: Path, wav: Path, dest: Path, *, stamp: dict | None = None,
               **opts) -> dict:
    """Run whisper-cli over ``wav``; keep its JSON at ``dest`` (whole), with
    ``stamp`` added as "homevideo" (which item it is). Returns it."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    base = dest.with_name(dest.stem + ".part")
    r = subprocess.run(whisper_command(cli, model, wav, base, **opts),
                       capture_output=True, text=True)
    made = Path(f"{base}.json")  # whisper-cli adds .json to -of
    if r.returncode != 0 or not made.is_file():
        made.unlink(missing_ok=True)
        raise RuntimeError(f"whisper-cli failed ({r.returncode}): {r.stderr.strip()[-500:]}")
    data = json.loads(made.read_text(errors="replace"))
    if stamp:
        data["homevideo"] = stamp
    tmp = dest.with_name(dest.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False))
    os.replace(tmp, dest)
    made.unlink(missing_ok=True)
    return data


# ---------------------------------------------------------------- cleaning

# What speech-to-text writes over music, noise or silence (it learned them from
# subtitled videos), and sound tags like "[Music]" or "*laughter*" that are not
# words said.
MADE_UP = re.compile(
    r"^(thank(s| you)( so much)? for watching|please subscribe|subscribe to|"
    r"like and subscribe|subtitles? (by|made by)|transcription by|translated by|"
    r"captions? by|copyright|www\.|amara\.org|"
    r"thank(s| you)( (so|very) much)?$)", re.I)  # a lone "Thank you." over silence
TAG = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]+")
FILLER = {"music", "oh", "ah", "uh", "um", "hmm", "mm", "mhm", "huh", "you", "bye",
          "applause", "laughter", "laughing", "laughs", "silence", "noise", "the", "a",
          "yeah", "yep", "yes", "no", "okay", "ok", "alright", "right", "so", "well", "and"}
# Words that should not land on a family site from a mishearing: kept only when
# speech-to-text was sure of the whole line.
STRONG = re.compile(r"\b(fuck\w*|shit\w*|bitch\w*|cunt|asshole|dick|cock|pussy)\b", re.I)
STRONG_P = 0.80
LOW_P = 0.40  # a stretch whose words average under this is likely a guess
LOOP = 4  # a line said this often in one video (or nearly) is a loop, not speech
ALIKE = 0.75  # how alike two lines must be to count as the same line said again


def segment_rows(data: dict) -> list[dict]:
    """[{"at", "end", "text", "p"}] from whisper-cli's full JSON (offsets in ms;
    ``p`` the mean token probability, None when not given)."""
    rows = []
    for seg in data.get("transcription") or []:
        off = seg.get("offsets") or {}
        text = " ".join(str(seg.get("text") or "").split())
        probs = [t.get("p") for t in seg.get("tokens") or []
                 if isinstance(t.get("p"), (int, float)) and not str(t.get("text", "")).startswith("[_")]
        rows.append({"at": round((off.get("from") or 0) / 1000, 2),
                     "end": round((off.get("to") or 0) / 1000, 2),
                     "text": text,
                     "p": round(sum(probs) / len(probs), 3) if probs else None})
    return rows


def plain(text: str) -> str:
    """A line without sound tags ("No, but *laughter*" -> "No, but")."""
    return " ".join(TAG.sub(" ", text).split()).strip(" ,;:-")


def _norm(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9' ]+", " ", text.lower()).split())


def _alike(a: str, b: str) -> bool:
    m = difflib.SequenceMatcher(None, a, b)
    return m.real_quick_ratio() >= ALIKE and m.quick_ratio() >= ALIKE and m.ratio() >= ALIKE


def clean_segments(rows: list[dict], low_p: float = LOW_P) -> list[dict]:
    """Leave out what was likely not said: sound tags (also inside a line),
    lines of only a filler word ("Oh.", "Music."), the stock lines
    speech-to-text invents over music or silence, stretches it was unsure of,
    strong words it was not sure of, and loops: a line of three words or more
    that comes back, the same or nearly, ``LOOP`` times in one video, or the
    same line a third time in a row."""
    keep = []
    for r in rows:
        text = plain(r["text"])
        low = _norm(text)
        if not low or set(low.split()) <= FILLER or MADE_UP.match(low):
            continue
        p = r.get("p")
        if p is not None and (p < low_p or (STRONG.search(text) and p < STRONG_P)):
            continue
        keep.append((r, text, low))
    # Group lines that are the same or nearly (a loop drifts a word or two).
    groups: list[list[int]] = []
    heads: list[str] = []
    group_of = []
    for i, (_, _, low) in enumerate(keep):
        for g, head in enumerate(heads):
            if low == head or (len(low.split()) >= 3 and _alike(low, head)):
                groups[g].append(i)
                group_of.append(g)
                break
        else:
            heads.append(low)
            groups.append([i])
            group_of.append(len(groups) - 1)
    out, run = [], 0
    for i, (r, text, low) in enumerate(keep):
        g = group_of[i]
        if len(groups[g]) >= LOOP and len(low.split()) >= 3:
            continue
        run = run + 1 if i and group_of[i - 1] == g else 0
        if run >= 2:
            continue
        out.append({"at": r["at"], "end": r["end"], "text": text})
    return out


def words_record(item: str, data: dict, low_p: float = LOW_P) -> dict:
    return {"item": item, "kind": "said",
            "segments": clean_segments(segment_rows(data), low_p)}


# ---------------------------------------------------------------- the run

class Run:
    def __init__(self, work: Path, *, cli: str, model: Path, vad_model: Path | None,
                 language: str = LANGUAGE, threads: int | None = None, prompt: str | None = None,
                 window: tuple[int, int] | None = None, keep_audio: bool = False,
                 log=print, sleep=time.sleep, clock=datetime.now):
        self.work = Path(work)
        self.audio_dir, self.text_dir = self.work / "audio", self.work / "text"
        self.cli, self.model, self.vad_model = cli, Path(model), vad_model
        self.language, self.threads, self.prompt = language, threads, prompt
        self.window, self.keep_audio = window, keep_audio
        self.log, self.sleep, self.clock = log, sleep, clock
        self.status_path = self.work / "status.json"
        self.status = {"started": clock().isoformat(timespec="seconds"), "audio": 0, "text": 0,
                       "no_sound": 0, "failed": {}, "audio_seconds": 0.0, "listen_seconds": 0.0}
        self.stop = threading.Event()
        self._status_lock = threading.Lock()  # the reader and the listener both report

    def text_path(self, v: Video) -> Path:
        return self.text_dir / f"{v.key}.json"

    def wav_path(self, v: Video) -> Path:
        return self.audio_dir / f"{v.key}.wav"

    def none_path(self, v: Video) -> Path:
        return self.text_dir / f"{v.key}.none"

    def mark_path(self, v: Video) -> Path:
        return self.audio_dir / f"{v.key}.wav.json"

    def kept(self, v: Video) -> dict | None:
        """What was kept for this video last time ({"file": mark, ...} from its
        text or no-sound file), or None when it has not been written down."""
        for path in (self.text_path(v), self.none_path(v)):
            if path.is_file():
                try:
                    data = json.loads(path.read_text(errors="replace"))
                except ValueError:
                    return {}
                return (data.get("homevideo") or data) if isinstance(data, dict) else {}
        return None

    def _save_status(self, **extra) -> None:
        with self._status_lock:
            self.status.update(extra, updated=self.clock().isoformat(timespec="seconds"))
            tmp = self.status_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.status, indent=1))
            os.replace(tmp, self.status_path)

    def _count(self, key: str, n: float = 1) -> None:
        with self._status_lock:
            self.status[key] += n

    def _fail(self, v: Video, msg: str) -> None:
        with self._status_lock:
            self.status["failed"][v.item] = msg
        self.log(f"failed {v.item}: {msg}")

    def _no_sound(self, v: Video, why: str, mark: list | None) -> None:
        self.none_path(v).parent.mkdir(parents=True, exist_ok=True)
        self.text_path(v).unlink(missing_ok=True)
        self.none_path(v).write_text(json.dumps({"item": v.item, "why": why, "file": mark}) + "\n")
        self._count("no_sound")

    def _wav_mark(self, v: Video) -> list | None:
        try:
            return json.loads(self.mark_path(v).read_text()).get("file")
        except (OSError, ValueError, AttributeError):
            return None

    def _wav_stale(self, v: Video) -> bool:
        if not in_window(self.window, self.clock()):
            return False
        try:
            stale = self._wav_mark(v) != file_mark(v.path)
        except OSError:
            return False
        if stale:
            self.log(f"{v.item}: the video changed since its sound was read")
            self.wav_path(v).unlink(missing_ok=True)
            self.mark_path(v).unlink(missing_ok=True)
        return stale

    def read_sound(self, todo: list[Video], ready: "queue.Queue[Video | None]") -> None:
        """Producer: read each video's sound (inside the window only). A video
        written down before is looked at again (inside the window too) and read
        afresh only when its file changed since."""
        try:
            for v in todo:
                if self.stop.is_set():
                    break
                before = self.kept(v)
                if before is None and self.wav_path(v).is_file():  # read, not yet written down
                    # Inside the window, make sure the video is still the one it
                    # was read from; outside it, use it (the text carries the
                    # mark it came from, so the next look inside the window
                    # catches a change).
                    if not self._wav_stale(v):
                        ready.put(v)
                        continue
                while not in_window(self.window, self.clock()) and not self.stop.is_set():
                    self._save_status(waiting="outside the NAS window")
                    self.sleep(60)
                if self.stop.is_set():
                    break
                try:
                    if not v.path.is_file():
                        raise FileNotFoundError(v.path)
                    mark = file_mark(v.path)
                    if before is not None and before.get("file") == mark:
                        self._count("unchanged")
                        continue
                    if before is not None:
                        self.log(f"{v.item}: the video changed since it was written down")
                        self._count("changed")
                    tracks = audio_tracks(v.path)
                    if not tracks:
                        self._no_sound(v, "no sound track", mark)
                        continue
                    secs = extract_audio(v.path, self.wav_path(v), tracks)
                    self.mark_path(v).write_text(json.dumps({"item": v.item, "file": mark}))
                except (OSError, subprocess.CalledProcessError) as exc:
                    self._fail(v, f"audio: {exc}")
                    continue
                self._count("audio")
                self._count("audio_seconds", secs)
                ready.put(v)
        finally:
            ready.put(None)

    def listen(self, v: Video) -> None:
        wav = self.wav_path(v)
        secs = wav_seconds(wav)
        mark = self._wav_mark(v)
        if secs < MIN_SECONDS:
            self._no_sound(v, "too short", mark)
        else:
            t0 = time.monotonic()
            try:
                data = transcribe(self.cli, self.model, wav, self.text_path(v),
                                  stamp={"item": v.item, "source": str(v.path), "file": mark,
                                         "seconds": round(secs, 1), "model": self.model.name,
                                         "vad": bool(self.vad_model), "language": self.language},
                                  language=self.language, vad_model=self.vad_model,
                                  threads=self.threads, prompt=self.prompt)
            except (RuntimeError, ValueError, OSError) as exc:
                self._fail(v, f"text: {exc}")
                return
            self.none_path(v).unlink(missing_ok=True)
            took = time.monotonic() - t0
            self._count("text")
            self._count("listen_seconds", took)
            n = len(data.get("transcription") or [])
            self.log(f"{v.item}: {secs:.0f} s of sound in {took:.0f} s, {n} stretches")
        if not self.keep_audio:
            wav.unlink(missing_ok=True)
            self.mark_path(v).unlink(missing_ok=True)

    def run(self, videos: list[Video], limit: int | None = None) -> dict:
        """Videos never written down first, then a look at the ones that were."""
        self.work.mkdir(parents=True, exist_ok=True)
        new = [v for v in videos if self.kept(v) is None]
        if limit:
            new = new[:limit]
        # Sound already on the Mac first: outside the window those can still
        # be written down while the reader waits for the NAS on the rest.
        new.sort(key=lambda v: not self.wav_path(v).is_file())
        old = [] if limit else [v for v in videos if self.kept(v) is not None]
        self.status.update(total=len(videos), new=len(new), unchanged=0, changed=0)
        self._save_status()
        self.log(f"{len(videos)} videos: {len(new)} to write down, "
                 f"{len(videos) - len(new)} written down before (looked at again for changes)"
                 if not limit else f"{len(new)} videos to write down (--limit)")
        ready: queue.Queue = queue.Queue(maxsize=50)
        reader = threading.Thread(target=self.read_sound, args=(new + old, ready), daemon=True)
        reader.start()
        try:
            while True:
                v = ready.get()
                if v is None:
                    break
                self.listen(v)
                self._save_status(waiting=None, last=v.item)
        finally:
            self.stop.set()
            reader.join(timeout=5)
            self._save_status(finished=self.clock().isoformat(timespec="seconds"))
        return self.status


def write_words(work: Path, output: Path, items: set[str] | None = None,
                low_p: float = LOW_P) -> dict:
    """The words file (JSON Lines) from every text file in WORK/text. ``items``
    keeps only those items (the ones still in the library). A video found to
    have no sound (``.none``) gets an empty record, so import-words drops words
    it once had. Returns counts."""
    report = {"items": 0, "with_words": 0, "segments": 0, "left_out": 0, "no_sound": 0,
              "unreadable": 0}
    lines = []
    for path in sorted((Path(work) / "text").glob("*.none")):
        try:
            item = json.loads(path.read_text(errors="replace")).get("item")
        except (ValueError, AttributeError):
            continue
        if item and (items is None or item in items):
            report["no_sound"] += 1
            lines.append(json.dumps({"item": item, "kind": "said", "segments": []}))
    for path in sorted((Path(work) / "text").glob("*.json")):
        if path.name.endswith(".part.json"):  # whisper-cli cut short
            continue
        try:
            data = json.loads(path.read_text(errors="replace"))
        except ValueError:
            report["unreadable"] += 1
            continue
        if not isinstance(data, dict):
            continue
        item = (data.get("homevideo") or {}).get("item")
        if not item or (items is not None and item not in items):
            continue
        rows = segment_rows(data)
        rec = {"item": item, "kind": "said", "segments": clean_segments(rows, low_p)}
        report["items"] += 1
        report["segments"] += len(rec["segments"])
        report["left_out"] += len(rows) - len(rec["segments"])
        report["with_words"] += bool(rec["segments"])
        lines.append(json.dumps(rec, ensure_ascii=False))
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp = output.with_name(output.name + ".tmp")
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""))
    os.replace(tmp, output)
    return report


# ---------------------------------------------------------------- command line

def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m homevideo.transcribe", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)

    def where(sp):
        sp.add_argument("--out", type=Path, help="pipeline output root (tape scenes)")
        sp.add_argument("--faces", type=Path, help="faces.db (phone videos)")
        sp.add_argument("--media-root", type=Path, help="as serve --media-root")
        sp.add_argument("--exclude-tape", action="append", default=[], metavar="TAPE")
        sp.add_argument("--only", choices=["scene", "photo"])

    ls = sub.add_parser("list", help="the videos that would be listened to")
    where(ls)
    ls.add_argument("-w", "--work", type=Path, help="also say which are done")

    rn = sub.add_parser("run", help="read the sound and write down what was said")
    where(rn)
    rn.add_argument("-w", "--work", type=Path, required=True)
    rn.add_argument("--model", type=Path, required=True, help="whisper.cpp ggml model")
    rn.add_argument("--vad-model", type=Path,
                    help="silero VAD model: skip what it hears as no speech (faster, misses talk on tapes)")
    rn.add_argument("--whisper-cli", default="whisper-cli")
    rn.add_argument("--language", default=LANGUAGE)
    rn.add_argument("--threads", type=int)
    rn.add_argument("--prompt", help="words to expect (names), passed to whisper")
    rn.add_argument("--window", help="hours the NAS may be read, e.g. 09:00-19:00")
    rn.add_argument("--drop-audio", action="store_true",
                    help="remove each wav once its text is kept")
    rn.add_argument("--limit", type=int)

    wd = sub.add_parser("words", help="the words file for import-words")
    wd.add_argument("-w", "--work", type=Path, required=True)
    wd.add_argument("-o", "--output", type=Path, required=True)
    wd.add_argument("--low-p", type=float, default=LOW_P)
    where(wd)

    args = p.parse_args(argv)
    if args.command in ("list", "run") and not (args.out or args.faces):
        p.error("give --out, --faces or both")

    def videos():
        return all_videos(args.out, args.faces, args.exclude_tape, args.media_root, args.only)

    if args.command == "list":
        vs = videos()
        total = 0.0
        for v in vs:
            done = ""
            if args.work:
                done = "done\t" if ((args.work / "text" / f"{v.key}.json").is_file()
                                    or (args.work / "text" / f"{v.key}.none").is_file()) else "\t"
            total += v.seconds or 0
            print(f"{done}{v.item}\t{v.seconds or ''}\t{v.path}")
        print(f"{len(vs)} videos ({sum(v.item.startswith('scene:') for v in vs)} tape scenes, "
              f"{total / 3600:.1f} h of tape scenes)", file=sys.stderr)
        return 0
    if args.command == "run":
        try:
            window = parse_window(args.window)
        except ValueError as exc:
            p.error(str(exc))
        lock = args.work / "run.lock"
        args.work.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            print(f"another run holds {lock} (remove it if none is running)", file=sys.stderr)
            return 2
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        try:
            def log(msg):
                print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)
            run = Run(args.work, cli=args.whisper_cli, model=args.model, vad_model=args.vad_model,
                      language=args.language, threads=args.threads, prompt=args.prompt,
                      window=window, keep_audio=not args.drop_audio, log=log)
            status = run.run(videos(), args.limit)
            log(f"finished: {status['text']} written down, {status['no_sound']} without sound, "
                f"{len(status['failed'])} failed")
            return 1 if status["failed"] else 0
        finally:
            lock.unlink(missing_ok=True)
    if args.command == "words":
        items = None
        if args.out or args.faces:
            items = {v.item for v in videos()}
        report = write_words(args.work, args.output, items, args.low_p)
        print(f"{report['items']} videos, {report['with_words']} with words, "
              f"{report['segments']} stretches kept, {report['left_out']} left out, "
              f"{report['no_sound']} without sound, {report['unreadable']} unreadable -> {args.output}")
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
