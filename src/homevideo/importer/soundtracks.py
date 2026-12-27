"""Which soundtrack of a movie is which: the film's own sound first, each with a name, and commentaries marked.

Apple's player starts with a soundtrack in the device's language, over the file's own choice, so on an
iPhone set to English a French film begins with its English commentary. It leaves out only what is marked in
Apple's own way (a ``tagc`` box); ffmpeg writes just the general "comment" mark. Discs seldom say which
soundtrack is a commentary, but its loudness does: a dub goes up and down with the film (0.87 and more,
French included), a commentary with someone talking (0.20). Where the film plays on
behind the talk that isn't enough: one was seen to follow it as well as the French dub does
(0.72). But in the film's own language every other soundtrack is the same sound again (0.99 and more).
"""
from __future__ import annotations

import os
import re
import statistics
import struct
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from . import appletv
from .checks import log

FILM = 0.5  # at least this alike: the same film's sound
SAME = 0.85  # at least this alike: the same sound in the same language
COPY = 0.97  # at least this alike: one can go (a description of the pictures talks over the film)
FLOOR = -70.0  # quieter than this is silence
STRETCHES, LONG = 5, 150  # listened to, spread over the film, in seconds
LANGUAGES = {code: word.title() for word, code in appletv.LANGS.items() if len(word) > 3}
COMMENTARY = re.compile(r"\bcommentary\b", re.I)


def loudness(src: Path, tracks: list[int], length: float) -> dict[int, list[float]]:
    """Ten values a second for each soundtrack, in dB, all from the same places."""
    if length <= STRETCHES * LONG:
        places = [["-i", str(src)]]
    else:
        places = [["-ss", f"{length * (n + 0.5) / STRETCHES - LONG / 2:.1f}", "-t", str(LONG), "-i", str(src)] for n in range(STRETCHES)]
    found: dict[int, list[float]] = {t: [] for t in tracks}
    with tempfile.TemporaryDirectory() as d:
        for place in places:
            args = ["ffmpeg", "-nostdin", "-v", "error", "-y", *place]
            for t in tracks:
                args += ["-map", f"0:{t}", "-af", "aresample=8000,aformat=channel_layouts=mono,asetnsamples=800,"
                         "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=RMS_level,"
                         f"ametadata=print:key=lavfi.astats.Overall.RMS_level:file={d}/{t}", "-f", "null", "-"]
            subprocess.run(args, check=True, capture_output=True, text=True, timeout=appletv.LONGEST)
            here = {t: [max(FLOOR, float(x)) if x not in ("-inf", "nan") else FLOOR
                        for x in re.findall(r"RMS_level=(\S+)", Path(d, str(t)).read_text())] for t in tracks}
            shortest = min(map(len, here.values()))
            for t in tracks:
                found[t] += here[t][:shortest]
    return found


def copies(src: Path, info: dict) -> set[tuple[int, int]]:
    """Which of `appletv.perhaps_twice` are the same sound. If it can't be told, none: a
    soundtrack too many does no harm, but one that is left out is gone."""
    pairs = appletv.perhaps_twice(info)
    if not pairs:
        return set()
    levels = loudness(src, sorted({t for pair in pairs for t in pair}), float(info["format"].get("duration") or 0))
    if min(map(len, levels.values())) < 100:
        return set()
    same = set()
    for a, b in pairs:
        if min(len(set(levels[a])), len(set(levels[b]))) > 1:  # (silence is like nothing)
            like = statistics.correlation(levels[a], levels[b])
            log(f"soundtrack {a} is {like:.3f} like {b}: {'the same' if like >= COPY else 'both stay'}")
            if like >= COPY:
                same.add((a, b))
    return same


def arrange(src: Path, info: dict, p: dict, original: str | None, log: Callable[[str], None] = log) -> None:
    """Put a plan's soundtracks in order and name them. ``original``: the language the film was made in,
    as an English word."""
    audio = p["audio"]
    if len(audio) < 2:
        return
    said = {s["index"]: (s.get("tags") or {}).get("title") or (s.get("tags") or {}).get("handler_name") or "" for s in info["streams"]}
    # (a DTS soundtrack is in the plan twice: made playable, and as it was)
    codec = {s["index"]: s.get("codec_name") or "" for s in info["streams"]}
    levels = loudness(src, list(dict.fromkeys(a[0] for a in audio)), p["duration"])
    if min(map(len, levels.values())) < 100:  # (ten seconds say nothing)
        return
    # The film is what most of them play. If each is on its own, it's the first.
    named = [bool(COMMENTARY.search(said[a[0]])) for a in audio]
    silent = [len(set(levels[a[0]])) == 1 for a in audio]  # (no commentary, and like nothing)
    voices = [n for n in range(len(audio)) if not named[n] and not silent[n]]
    groups = [[n for n in voices if n == m or statistics.correlation(levels[audio[m][0]], levels[audio[n][0]]) >= FILM]
              for m in voices]
    most = max(groups, key=len, default=voices)
    film = [n in most or silent[n] and not named[n] for n in range(len(audio))]
    if not any(film):
        return

    language = [appletv.LANGS.get((a[3] or "").lower(), a[3]) for a in audio]
    own = appletv.LANGS.get((original or "").lower())
    if own not in [x for x, f in zip(language, film) if f]:
        own = None
    first = own or language[film.index(True)]
    for n in range(len(audio)):
        others = [m for m in range(len(audio)) if film[m] and not silent[m] and language[m] == language[n] and m != n]
        if not film[n] or silent[n] or audio[n][2] > 2 or not others:
            continue
        best = max(others, key=lambda m: (audio[m][2], -m))
        if (audio[best][2], -best) < (audio[n][2], -n):  # (it is the best itself)
            continue
        like = statistics.correlation(levels[audio[best][0]], levels[audio[n][0]])
        if like < SAME and language[n] == first:
            film[n] = False
        elif like < SAME:  # (a second dub is as different)
            log(f"soundtrack {audio[n][0]} ({language[n]}) may be a commentary: {like:.2f} like {audio[best][0]}")
    order = sorted(range(len(audio)), key=lambda n: (not film[n], film[n] and language[n] != first,
                                                     language.index(language[n]) if film[n] else 0,
                                                     -audio[n][2] if film[n] else 0, n))
    names: list[tuple[str, bool, list[str]]] = []
    for n in order:
        ch = audio[n][2]
        if film[n]:
            name = f"{LANGUAGES.get(language[n], '')} {'5.1' if ch >= 6 else {1: 'mono', 2: 'stereo'}.get(ch, 'surround')}".strip()
            marks = ["public.main-program-content"] + (["public.original-content"] if own and language[n] == own else [])
        else:
            name = " ".join(said[audio[n][0]].split())[:100] if named[n] else "Commentary"
            marks = ["public.auxiliary-content"]
        if audio[n][1] == "keep":  # (Apple's player leaves it out)
            name += f" {codec[audio[n][0]].upper()}"
        taken = [x[0] for x in names]
        name = next(x for x in [name, *(f"{name} {i}" for i in range(2, 100))] if x not in taken)
        names.append((name, not film[n], marks))
    p["audio"] = [audio[n] for n in order]
    p["names"] = names


# ------------------------------------------------------------ Apple's marks ---

def _boxes(b: bytes, at: int = 0):
    while at + 8 <= len(b):
        size, kind = struct.unpack(">I4s", b[at:at + 8])
        head = 8
        if size == 1:
            size, head = struct.unpack(">Q", b[at + 8:at + 16])[0], 16
        if size < head or at + size > len(b):
            raise RuntimeError("an MP4 box that doesn't fit")
        yield kind, b[at + head:at + size], b[at:at + size]
        at += size


def _box(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I4s", len(data) + 8, kind) + data


def _index(f) -> tuple[int, bytes]:
    """(where the index is, all of it)"""
    at = 0
    while True:
        f.seek(at)
        size, kind = struct.unpack(">I4s", f.read(8))
        if kind == b"moov":
            f.seek(at)
            return at, f.read(size)
        if kind == b"mdat" or size < 8:
            raise RuntimeError("the index isn't at the front")
        at += size


def marks_of(mp4: Path, info: dict) -> list[tuple[str, bool, list[str]]] | None:
    """The soundtracks' names and marks in a file that `mark` has been over, as `arrange` gives them."""
    with mp4.open("rb") as f:
        _, moov = _index(f)
    traks = [data for kind, data, _ in _boxes(moov[8:]) if kind == b"trak"]
    names = []
    for s in info["streams"]:
        if s["codec_type"] != "audio":
            continue
        own = [(k, d) for kind, data, _ in _boxes(traks[s["index"]]) if kind == b"udta" for k, d, _ in _boxes(data)]
        name = next((d[6:].rstrip(b"\0").decode() for k, d in own if k == b"tnam"), None)
        if name is None:
            return None
        marks = [d.decode() for k, d in own if k == b"tagc"]
        names.append((name, "public.auxiliary-content" in marks, marks))
    return names or None


# What Apple's player is told about subtitles for the hard of hearing.
SDH = ["public.accessibility.transcribes-spoken-dialog", "public.accessibility.describes-music-and-sound"]


def mark(mp4: Path, p: dict) -> None:
    """Write the names and marks where Apple's player reads them. The index keeps its size, so nothing after
    it moves: what `appletv.ffmpeg_args` put in the comment makes the room."""
    # (which track: its language, name and marks; the video is the first)
    named: dict[int, tuple[str | None, str, list[str]]] = {}
    for n, (name, _, marks) in enumerate(p.get("names") or []):
        named[2 + n] = (p["audio"][n][3], name, marks)
    words, forced = 2 + len(p["audio"]), set()
    read = p.get("read") or []
    plain = lambda name: name.replace(" SDH", "").replace(" (forced)", "")  # noqa: E731 (the player itself writes these behind it)
    for n, t in enumerate(read):
        named[words + n] = (t.lang, plain(t.name), SDH if t.sdh else [])
        if t.forced:
            forced.add(words + n)
    for n, s in enumerate(p.get("text_subs") or []):
        name = p.get("text_names", {}).get(s["index"], "")
        if name:
            named[words + len(read) + n] = ((s.get("tags") or {}).get("language"), plain(name), SDH if " SDH" in name else [])
        if appletv.shown_to_all(s, name):
            forced.add(words + len(read) + n)
    if not named:
        return
    with mp4.open("r+b") as f:
        at, moov = _index(f)
        size = len(moov)
        out, track = b"", 0
        for kind, data, whole in _boxes(moov[8:]):
            if kind == b"udta":  # (the room; chapters stay)
                whole = _box(b"udta", b"".join(w for k, _, w in _boxes(data) if k != b"meta"))
            elif kind == b"trak":
                track += 1
                if track in named:
                    spoken, name, marks = named[track]
                    language = appletv.LANGS.get((spoken or "").lower(), "und")
                    code = sum((ord(c) - 0x60) << s for c, s in zip(language, (10, 5, 0)))
                    add = _box(b"tnam", struct.pack(">IH", 0, code) + name.encode() + b"\0") \
                        + b"".join(_box(b"tagc", m.encode()) for m in marks)
                    parts = list(_boxes(data))
                    old = b"".join(d for k, d, _ in parts if k == b"udta")
                    whole = _box(b"trak", b"".join(w for k, _, w in parts if k != b"udta") + _box(b"udta", old + add))
                if track in forced:  # (shown to everybody who hears the film in this language)
                    flags = whole.index(b"tx3g") + 12
                    whole = whole[:flags] + b"\xc0\0\0\0" + whole[flags + 4:]
            out += whole
        free = size - 8 - len(out)
        if free < 8:
            raise RuntimeError("no room in the index for the tracks' names")
        f.seek(at)
        f.write(_box(b"moov", out) + _box(b"free", bytes(free - 8)))


# --------------------------------------------------- a movie that is in already ---

def redo(file: Path, info: dict, p: dict) -> None:
    """Make a video of the library again after a plan that copies its picture and sound."""
    before = file.stat()
    part = file.with_name(f".{file.stem}.part.mp4")
    try:
        subprocess.run(appletv.ffmpeg_args(file, p, part), check=True, timeout=appletv.LONGEST)
        mark(part, p)
        appletv.verify(part, p)
        if appletv.probe(part)["streams"][0]["nb_frames"] != info["streams"][0]["nb_frames"]:
            raise RuntimeError("the picture lost frames")
        now = file.stat()
        if (now.st_size, now.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
            raise RuntimeError("the video was changed meanwhile")
        os.replace(part, file)
    finally:
        part.unlink(missing_ok=True)


def sort_again(file: Path, original: str | None, names: list[str]) -> bool:
    """The same for a movie in the library; ``names`` are for its commentaries, in their order.
    Whether it was made again. Not for a movie that has light versions on the site already:
    those belong to the exact file."""
    info = appletv.probe(file)
    p = appletv.plan_again(info)
    p["text_names"] = appletv.text_names(p)
    arrange(file, info, p, original)
    if not p.get("names"):
        log("nothing to sort")
        return False
    if names:
        if len(names) != sum(c for _, c, _ in p["names"]):
            raise ValueError(f"{len(names)} names, but these soundtracks: {[n for n, _, _ in p['names']]}")
        left = list(names)
        p["names"] = [(left.pop(0) if c else n, c, marks) for n, c, marks in p["names"]]
    redo(file, info, p)
    for (_, how, ch, lang), (name, commentary, _) in zip(p["audio"], p["names"]):
        log(f"{name} ({lang}, {ch} channels, {how}){', a commentary' if commentary else ''}")
    return True
