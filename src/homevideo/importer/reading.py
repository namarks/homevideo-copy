"""Turn subtitles that are pictures into text, so that they can go into the MP4.

The reading itself is done by the Mac's own text recognition (read_pictures.swift; nothing
leaves the machine), which was right far more often than tesseract (105 against 19 of 120
lines on which they differed). On another system the pictures are only kept.

appletv.save_image_subs keeps each track in image-subs/. `texts` puts an .srt beside each, and
never touches one that is there: a person may have corrected it. Lines that still look wrong
are listed in .odd.txt. `tracks` then says which of them belong in the movie, and what they
are called. `put_in` does the same for a video that is in the library already.
"""

from __future__ import annotations

import bisect
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from pathlib import Path

from . import appletv, lines, pictures, soundtracks
from .checks import log

SOURCE = Path(__file__).with_name("read_pictures.swift")
TOOL = Path.home() / "Library/Caches/homevideo/read_pictures"
# The languages it reads, by Apple's names for them.
READS = {"eng": "en-US", "fre": "fr-FR", "spa": "es-ES", "ita": "it-IT", "por": "pt-BR", "ger": "de-DE", "dut": "nl-NL"}
TRIES = 3  # times it may fail at the same pictures (a fresh start often helps)
LONGEST = 1800  # seconds for one track, which takes a minute or two
MOST = 6000  # pictures: a long film has 2,500; an overlay that moves has 88,000

Caption = tuple[float, float, str]


class Unreadable(Exception):
    """The recognition failed at these pictures, more than once."""


class NoMac(Exception):
    """There is no text recognition here."""


# ---------------------------------------------------------- the text recognition ---

def reader() -> Path:
    """The program that reads, made from its source when that is newer."""
    if sys.platform != "darwin":
        raise NoMac("only a Mac can read them")
    if not TOOL.exists() or TOOL.stat().st_mtime < SOURCE.stat().st_mtime:
        TOOL.parent.mkdir(parents=True, exist_ok=True)
        try:
            subprocess.run(["/usr/bin/swiftc", "-O", str(SOURCE), "-o", str(TOOL)], check=True, capture_output=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as e:
            raise NoMac(f"read_pictures.swift can't be built ({type(e).__name__})") from None
    return TOOL


def recognise(files: list[Path], lang: str, plain: bool, tell: Callable[[float], None]) -> dict[str, str]:
    """What each picture says, by file name. ``plain``: letter by letter, without the language's help."""
    tool, why = reader(), ""
    for _ in range(TRIES):
        with tempfile.TemporaryFile("w+") as names, tempfile.TemporaryFile("w+") as out, tempfile.TemporaryFile("w+") as err:
            names.write("".join(f"{f}\n" for f in files))
            names.seek(0)
            until = time.monotonic() + LONGEST
            run = subprocess.Popen([str(tool), READS[lang], *(["plain"] if plain else [])], stdin=names, stdout=out, stderr=err)
            try:
                while run.poll() is None and time.monotonic() < until:
                    tell(0)
                    time.sleep(0.5)
            finally:
                run.kill()
                run.wait()
            out.seek(0), err.seek(0)
            why = err.read().strip()[-200:] or f"it ended with {run.returncode}"
            if run.returncode == 0:
                said = {Path(row["file"]).name: str(row["text"]) for row in map(json.loads, out.read().splitlines()) if row}
                if set(said) == {f.name for f in files}:
                    return said
                why = f"{len(said)} answers to {len(files)} pictures"
    raise Unreadable(why)


def ask(pages: Sequence[lines.Page | lines.Again], lang: str, tell: Callable[[float], None]) -> list[tuple[str, str]]:
    """What is read in each page: (at its bigger size with the language's help, at the biggest without)."""
    # (In a folder of this machine: the recognition never opens a file of the library.)
    with tempfile.TemporaryDirectory(prefix="read-subtitles-") as d:
        first, second = [], []
        for n, page in enumerate(pages):
            for kind, picture, files in (("first", page.big, first), ("second", page.bigger, second)):
                files.append(Path(d, f"{n:05d}.{kind}.png"))
                picture.save(files[-1], "PNG", compress_level=1)
        one, two = recognise(first, lang, False, tell), recognise(second, lang, True, tell)
        return [(one[a.name], two[b.name]) for a, b in zip(first, second)]


def ask_all(pages: list[lines.Page], lang: str, tell: Callable[[float], None]) -> list[tuple[str, str]]:
    """The same, and what came back empty is asked for once more: now and then the recognition says
    nothing to a picture that it reads well the next time."""
    said = ask(pages, lang, tell)
    empty = [n for n, page in enumerate(pages) if any(x.count for x in page.lines) and not lines.letters("".join(said[n]))]
    if empty:
        for n, new in zip(empty, ask([lines.Again(pages[n]) for n in empty], lang, tell)):
            said[n] = new
    return said


# ------------------------------------------------------------ pictures to text ---

def stamp(t: float) -> str:
    ms = max(0, round(t * 1000))
    return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d},{ms % 1000:03d}"


def save_srt(path: Path, captions: list[Caption]) -> None:
    text = "\n".join(f"{n}\n{stamp(a)} --> {stamp(b)}\n{t}\n" for n, (a, b, t) in enumerate(captions, 1))
    part = path.with_name(f".{path.name}.part")
    part.write_text(text, "utf-8")
    os.replace(part, path)


def load_srt(path: Path) -> list[Caption]:
    when = re.compile(r"(\d+):(\d\d):(\d\d)[,.](\d{3}) --> (\d+):(\d\d):(\d\d)[,.](\d{3})")
    out = []
    for block in re.split(r"\n\s*\n", path.read_text("utf-8-sig").replace("\r\n", "\n")):
        at = when.search(block)
        if at and block[at.end():].partition("\n")[2].strip():
            n = [int(x) for x in at.groups()]
            out.append((n[0] * 3600 + n[1] * 60 + n[2] + n[3] / 1000, n[4] * 3600 + n[5] * 60 + n[6] + n[7] / 1000,
                        block[at.end():].partition("\n")[2].strip()))
    return out


def count(track: Path) -> int:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "s:0", "-count_packets", "-show_entries",
                        "stream=nb_read_packets", "-of", "csv=p=0", str(track)], capture_output=True, text=True, timeout=600)
    packets = int((re.findall(r"\d+", r.stdout) or [0])[0])
    return packets // 8 if track.suffix == ".sup" else packets  # (a Blu-ray's caption is 5 to show and 3 to hide)


class Pictures(Sequence):
    """The cues' pictures, each unpacked only when it is asked for."""

    def __init__(self, cues: list[pictures.Cue]):
        self.cues = cues

    def __len__(self) -> int:
        return len(self.cues)

    def __getitem__(self, n: int):
        return self.cues[n].picture


def read_track(track: Path, srt: Path, lang: str, length: float, tell: Callable[[float], None]) -> str:
    """Write a track's .srt. Returns a line for the log."""
    cues = pictures.cues(track)
    once: dict[tuple, int] = {}  # (the same picture again is read once)
    different, which = [], []
    for c in cues:
        key = (c.size, c.packed)
        if key not in once:
            once[key] = len(different)
            different.append(c)
        which.append(once[key])
    pages = lines.pages(Pictures(different))
    said = lines.texts(pages, *map(list, zip(*ask_all(pages, lang, tell))), lang) if pages else []
    captions, forced, odd = [], [], []
    for n, c in enumerate(cues):
        text, wrong = said[which[n]]
        if text and c.start < length:
            captions.append((c.start, min(c.end, length), text))
            if c.forced:
                forced.append(captions[-1])
        if wrong:
            odd.append(f"{stamp(c.start)}  {text!r}")
    if odd:
        srt.with_suffix(".odd.txt").write_text("\n".join(odd) + "\n", "utf-8")
    # Some lines of a full track can be there for everybody, such as signs: those once more by themselves.
    if forced and len(forced) < len(captions) and ".forced." not in srt.name:
        save_srt(srt.with_name(f"{srt.stem}.forced.srt"), forced)
    save_srt(srt, captions)
    return f"{srt.name}: {len(captions)} captions, {len(odd)} to look at"


def texts(tracks: list[Path], length: float, log: Callable[[str], None],
          tell: Callable[[float], None] = lambda part: None) -> list[Path]:
    """The .srt files of saved picture tracks; what has none yet is read. ``length``: of the video. Raises NoMac."""
    found = []
    for n, track in enumerate(tracks):
        srt = track.with_suffix(".srt")
        lang = appletv.lang_of(track)
        if not srt.exists():
            if lang not in READS:
                log(f"{track.name}: not read ({lang or 'no language'})")
                continue
            many = count(track)
            if many > MOST:
                log(f"{track.name}: not read, {many} pictures are no subtitles")
                continue
            try:
                log(read_track(track, srt, lang, length, lambda part, n=n: tell((n + part) / len(tracks))))
            except Unreadable as e:  # (better none than a bad one)
                log(f"{track.name}: not read, {e}")
                continue
        found.append(srt)
        extra = srt.with_name(f"{srt.stem}.forced.srt")
        if extra.exists():
            found.append(extra)
    return found


# ---------------------------------------------------- which tracks go in, and as what ---

@dataclass
class Track:
    file: Path
    lang: str
    name: str = ""
    forced: bool = False
    sdh: bool = False


SOUND = re.compile(r"^(?:<i>)?\W*(?:\[[^\]]+\]|\([^)]+\))\W*(?:</i>)?$", re.M)


def tells_sounds(captions: list[Caption]) -> bool:
    """Whether a track is for the hard of hearing: it says who speaks and what is heard."""
    return sum(bool(SOUND.search(t) or "♪" in t) for *_, t in captions) >= max(3, len(captions) * 0.02)


def words(text: str) -> set[str]:
    return set(re.findall(r"\w{2,}", re.sub(r"<[^>]+>", "", text).lower()))


def alike(a: list[Caption], b: list[Caption]) -> float:
    """How much of what ``a`` says ``b`` says at about the same time, 0 to 1."""
    said = seen = at = 0
    for start, end, text in a:
        while at < len(b) and b[at][1] < start - 3:
            at += 1
        near: set[str] = set()
        for s, _, t in b[at:]:
            if s > end + 3:
                break
            near |= words(t)
        said += len(words(text))
        seen += len(words(text) & near)
    return seen / said if said else 0.0


def together(a: list[Caption], b: list[Caption]) -> float:
    """How many captions of one start when one of the other does, 0 to 1, for the one that does it more often.
    Two tracks of the same film's words do, however different the words (0.96 and more on the discs so
    far), a commentary's now and then (0.60 at most)."""
    def share(a: list[Caption], b: list[Caption]) -> float:
        starts = sorted(c[0] for c in b)
        near = [starts[max(0, (n := bisect.bisect(starts, c[0])) - 1):n + 1] for c in a]
        return sum(any(abs(s - c[0]) <= 0.35 for s in x) for c, x in zip(a, near)) / len(a)
    return max(share(a, b), share(b, a))


def tracks(files: list[Path]) -> tuple[list[Track], list[str]]:
    """(the tracks for the movie, what was left out and why)."""
    out: list[Track] = []
    why: list[str] = []
    full: dict[str, list[tuple[Track, list[Caption]]]] = {}
    rows = [(Track(f, appletv.lang_of(f) or "und", forced=".forced." in f.name), load_srt(f)) for f in files]
    longest = max((len(c) for _, c in rows if not repeats(c)), default=0)
    for t, captions in rows:
        if not captions:
            why.append(f"{t.file.name}: nothing in it")
            continue
        if repeats(captions):
            why.append(f"{t.file.name}: the same few words over and over")
            continue
        spoken = soundtracks.LANGUAGES.get(t.lang, "Subtitles")
        # What a dub leaves in the film's language, such as signs and songs, is a short track of its own,
        # sometimes the only one in its language. (No full one so far has less than 0.4 of the longest.)
        t.forced = t.forced or longest >= 200 and len(captions) < longest / 4
        t.sdh = not t.forced and tells_sounds(captions)
        others = full.setdefault(t.lang, [])
        if t.forced:
            t.name = f"{spoken} (forced)"
        elif others and together(captions, others[0][1]) < 0.8 and alike(captions, others[0][1]) < 0.8:
            t.name = f"{spoken} commentary"
        else:
            t.name = f"{spoken} SDH" if t.sdh else spoken
            same = next((x for x, c in others if x.name == t.name and alike(captions, c) > 0.95), None)
            if same:
                why.append(f"{t.file.name}: the same as {same.file.name}")
                continue
        if not t.forced:
            others.append((t, captions))
        out.append(t)
    names: list[str] = []
    for t in out:
        t.name = next(n for n in [t.name, *(f"{t.name} {i}" for i in range(2, 100))] if n not in names)
        names.append(t.name)
    return out, why


def repeats(captions: list[Caption]) -> bool:
    return len(captions) >= 20 and len({t for *_, t in captions}) < len(captions) * 0.3


def fit(video: Path, p: dict, saved: list[Path], log: Callable[[str], None],
        tell: Callable[[float], None] = lambda part: None) -> None:
    """Add to a plan the text of its picture tracks, and name the text subtitles beside them. Raises NoMac."""
    p["read"], why = tracks(texts(saved, p["duration"], log, tell))
    for line in why:
        log(f"left out {line}")
    # A DVD's closed captions come out as text without a name, in the language of one of these.
    p["text_names"], taken = {}, {t.name for t in p["read"]}
    for s in p["text_subs"]:
        tags = s.get("tags") or {}
        lang = appletv.LANGS.get((tags.get("language") or "").lower())
        if tags.get("handler_name", "SubtitleHandler") != "SubtitleHandler":
            p["text_names"][s["index"]] = tags["handler_name"]  # (named here before: once more, for the player)
            continue
        if tags.get("title") or lang not in {t.lang for t in p["read"]}:
            continue
        with tempfile.TemporaryDirectory() as d:
            srt = Path(d) / "x.srt"
            r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(video), "-map", f"0:{s['index']}", str(srt)],
                               capture_output=True, text=True, timeout=appletv.LONGEST)
            if r.returncode:
                log(f"text subtitles {s['index']}: {r.stderr.strip()[-200:]}")
                continue
            name = soundtracks.LANGUAGES[lang] + (" SDH" if tells_sounds(load_srt(srt)) else " captions")
            p["text_names"][s["index"]] = name if name not in taken else f"{soundtracks.LANGUAGES[lang]} captions"


# ------------------------------------------------------- a movie that is in already ---

def put_in(file: Path, saved: list[Path], look: bool, was: Collection[str] = ()) -> bool:
    """Give a video in the library the text of its picture tracks. Its picture and sound are copied, and its
    soundtracks keep their names and marks. Once more replaces what this put in before, under the same
    name or one of ``was``."""
    info = appletv.probe(file)
    p = appletv.plan_again(info)
    p["audio"] = [(index, "copy", ch, lang) for index, _, ch, lang in p["audio"]]
    p["names"], p["ac3"] = soundtracks.marks_of(file, info), []
    fit(file, p, saved, log)
    ours = {(t.lang, t.name) for t in p["read"]}  # (put in before)
    called = lambda s: (s.get("tags") or {}).get("handler_name")  # noqa: E731
    p["text_subs"] = [s for s in p["text_subs"] if ((s.get("tags") or {}).get("language"), called(s)) not in ours and called(s) not in was]
    for t in p["read"]:
        log(f"{t.file.name} -> {t.name}")
    for s in p["text_subs"]:
        log(f"(text that was in it already) -> {p['text_names'].get(s['index'], 'as it was')}")
    if look or not p["read"]:
        return False
    soundtracks.redo(file, info, p)
    return True
