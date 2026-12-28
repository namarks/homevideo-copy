"""The importer's reading.py and pictures.py, with a Mac that isn't one."""
import struct
import subprocess
import time

import pytest
from PIL import Image, ImageDraw

from homevideo.importer import appletv, lines, pictures, reading, soundtracks


def picture(n):
    im = Image.new("L", (200 + n, 60), 255)
    ImageDraw.Draw(im).rectangle((30, 24, 60 + n, 40), fill=10)
    return im


def seg(kind, t, body):
    return b"PG" + struct.pack(">IIBH", round(t * 90000), 0, kind, len(body)) + body


def shown(t, n, forced=False, state=0x80):
    w, h = 40 + n, 30
    data = b"".join(b"\1" * w + b"\0\0" for _ in range(h))
    return seg(0x16, t, struct.pack(">HHBHBBBB", 1920, 1080, 16, 0, state, 0, 0, 1) + struct.pack(">HBBHH", 0, 0, 64 if forced else 0, 300, 900)) \
        + seg(0x14, t, bytes([0, 0, 1, 235, 128, 128, 255])) \
        + seg(0x15, t, struct.pack(">HBB", 0, 0, 0xC0) + (len(data) + 4).to_bytes(3, "big") + struct.pack(">HH", w, h) + data) + seg(0x80, t, b"")


def cleared(t):
    return seg(0x16, t, struct.pack(">HHBHBBBB", 1920, 1080, 16, 0, 0, 0, 0, 0)) + seg(0x80, t, b"")


def a_mac(monkeypatch, say):
    """Stands in for the Mac's text recognition: ``say(language, file name)``."""
    def recognise(files, lang, plain, tell):
        assert all(f.exists() and (".second." in f.name) == plain for f in files)
        return {f.name: say(lang, f.name) for f in files}
    monkeypatch.setattr(reading, "recognise", recognise)


def test_there_and_back(monkeypatch):
    pages = lines.pages([picture(n) for n in range(3)])
    a_mac(monkeypatch, lambda lang, name: f"{lang} {name}")
    assert reading.ask(pages, "fre", lambda part: None) == [(f"fre {n:05d}.first.png", f"fre {n:05d}.second.png") for n in range(3)]


def test_a_picture_that_came_back_empty(monkeypatch):
    """Asked for once more, alone and at other sizes; one with nothing in it isn't."""
    pages = lines.pages([picture(0), picture(1), picture(2), Image.new("L", (200, 60), 255)])
    times = []

    def say(lang, name):
        times.append(name)
        return "" if times.count(name) == 1 and name[:5] in ("00001", "00002", "00003") else f"No {len(times)}."
    a_mac(monkeypatch, say)
    said = reading.ask_all(pages, "eng", lambda part: None)
    assert len(times) == 8 + 4 and times[8:] == ["00000.first.png", "00001.first.png", "00000.second.png", "00001.second.png"]
    assert [bool(a or b) for a, b in said] == [True, True, True, False]
    again = lines.Again(pages[1])
    assert again.big.size == pages[1].size and again.bigger.size == (pages[1].big.width + 120, pages[1].big.height + 120)
    assert lines.ink(again.bigger).getbbox()[0] > 60


PROGRAM = """#!/bin/sh
cd %s; cat > names; echo "$*" >> runs
[ -e wait ] && exec sleep 60
[ $(wc -l < runs) -le %d ] && { echo "the recognition failed 1 times" >&2; exit 3; }
sed 's/.*/{"file": "&", "text": "Hello."}/' names
"""


@pytest.fixture
def program(tmp_path, monkeypatch):
    """What read_pictures.swift would be; how often it fails first."""
    def make(fails=0):
        (tmp_path / "program").write_text(PROGRAM % (tmp_path, fails))
        (tmp_path / "program").chmod(0o755)
        monkeypatch.setattr(reading, "reader", lambda: tmp_path / "program")
        return tmp_path / "runs"
    return make


def test_the_program_that_reads(program):
    runs = program(fails=2)
    assert reading.ask(lines.pages([picture(0)]), "fre", lambda part: None) == [("Hello.", "Hello.")]
    assert runs.read_text().splitlines() == ["fr-FR"] * 3 + ["fr-FR plain"]


def test_what_cannot_be_read_stays_out(tmp_path, program):
    for n in range(2):
        (tmp_path / f"01.{n}.eng.sup").write_bytes(shown(5, n) + cleared(8))
    log = []
    program(fails=reading.TRIES)
    assert [p.name for p in reading.texts(sorted(tmp_path.glob("*.sup")), 60, log.append)] == ["01.1.eng.srt"]
    assert log[0] == "01.0.eng.sup: not read, the recognition failed 1 times" and not (tmp_path / "01.0.eng.srt").exists()


def test_cancelled_while_it_reads(tmp_path, program):
    class Cancelled(Exception):
        pass

    def tell(part):
        if (tmp_path / "runs").exists():
            raise Cancelled
    program()
    (tmp_path / "wait").touch()
    start = time.monotonic()
    with pytest.raises(Cancelled):
        reading.ask(lines.pages([picture(0)]), "eng", tell)
    assert time.monotonic() - start < 20


def test_not_on_a_mac(monkeypatch):
    monkeypatch.setattr(reading.sys, "platform", "linux")
    with pytest.raises(reading.NoMac):
        reading.ask(lines.pages([picture(0)]), "eng", lambda part: None)
    assert reading.SOURCE.exists()


def test_a_blu_ray_track(tmp_path, monkeypatch):
    track = tmp_path / "01.0.eng.sup"
    # The second is sent twice, the third is the first again and for everybody, the fourth comes after the end.
    track.write_bytes(shown(5, 0) + cleared(8) + shown(10, 9) + shown(11, 9) + cleared(12) + shown(20, 0, True) + cleared(22) + shown(99, 5) + cleared(100))
    cues = pictures.cues(track)
    assert [(c.start, c.end, c.forced) for c in cues] == [(5, 8, False), (10, 12, False), (20, 22, True), (99, 100, False)]
    assert cues[0].packed == cues[2].packed and cues[0].picture.size == (40 + 2 * pictures.PAD, 30 + 2 * pictures.PAD)
    a_mac(monkeypatch, lambda lang, name: {"00000": "Hello.", "00001": "Go on.", "00002": "Bye."}[name[:5]])
    log = []
    got = reading.texts([track], 60, log.append)
    assert [p.name for p in got] == ["01.0.eng.srt", "01.0.eng.forced.srt"]
    assert reading.load_srt(got[0]) == [(5, 8, "Hello."), (10, 12, "Go on."), (20, 22, "Hello.")]
    assert reading.load_srt(got[1]) == [(20, 22, "Hello.")]
    # What is there isn't read again: a person may have corrected it.
    assert reading.texts([track], 60, log.append) == got and len(log) == 1


def test_a_long_blu_ray_track_is_no_overlay(tmp_path):
    track = tmp_path / "01.0.eng.sup"
    track.write_bytes(b"".join(shown(4 * n, n % 7) + cleared(4 * n + 3) for n in range(1200)))
    assert 700 <= reading.count(track) <= 1200


def test_a_track_nobody_can_read(tmp_path):
    (tmp_path / "02.3.chi.mks").write_bytes(b"")
    log = []
    assert reading.texts([tmp_path / "02.3.chi.mks"], 60, log.append) == [] and "not read (chi)" in log[0]


def write(folder, name, texts, every=4.0, late=0.0):
    reading.save_srt(folder / name, [(n * every + late, n * every + 2 + late, t) for n, t in enumerate(texts)])
    return folder / name


def test_which_tracks_and_their_names(tmp_path):
    film = [f"line number{n} of the film" for n in range(400)]
    heard = [f"[Door {n}]\n{t}" if n % 9 == 0 else t for n, t in enumerate(film)]
    talk = [f"we shot scene{n} twice" for n in range(400)]
    out, why = reading.tracks([
        write(tmp_path, "10.0.eng.srt", heard), write(tmp_path, "10.1.eng.srt", film), write(tmp_path, "10.2.eng.srt", talk, late=1),
        write(tmp_path, "10.3.fre.srt", [t + " fr" for t in film]), write(tmp_path, "10.4.fre.srt", ["LONDRES"] * 3 + ["NOEL"], 200),
        write(tmp_path, "10.5.eng.srt", film), write(tmp_path, "10.6.eng.srt", ["Scene"] * 300), write(tmp_path, "10.7.spa.srt", [])])
    assert [(t.name, t.forced, t.sdh) for t in out] == [
        ("English SDH", False, True), ("English", False, False), ("English commentary", False, False),
        ("French", False, False), ("French (forced)", True, False)]
    assert [w.split(":")[0] for w in why] == ["10.5.eng.srt", "10.6.eng.srt", "10.7.spa.srt"]


def test_second_tracks(tmp_path):
    """A commentary that says some of the film's lines, another translation, and a dub's signs without the dub."""
    film = [f"line number{n} of the film" for n in range(400)]
    talk = [(n * 4 + (1 if n % 2 else 0), n * 4 + 3, f"we shot scene{n} twice" if n % 2 else t) for n, t in enumerate(film)]
    reading.save_srt(tmp_path / "10.1.por.srt", talk)
    out, why = reading.tracks([
        write(tmp_path, "10.0.por.srt", film), tmp_path / "10.1.por.srt", write(tmp_path, "10.2.spa.srt", film),
        write(tmp_path, "10.3.spa.srt", [f"otra{n} cosa" for n in range(400)]), write(tmp_path, "10.4.fre.srt", ["LONDRES", "PARIS"] * 10 + film[:60])])
    assert [t.name for t in out] == ["Portuguese", "Portuguese commentary", "Spanish", "Spanish 2", "French (forced)"] and not why


def test_a_translation_that_was_timed_on_its_own(tmp_path):
    mine = [(n * 4 + (1 if n % 4 == 0 else 0), n * 4 + 3, f"otra{n} cosa") for n in range(400)]
    reading.save_srt(tmp_path / "10.1.spa.srt", mine)
    out, why = reading.tracks([write(tmp_path, "10.0.spa.srt", [f"linea{n} aqui" for n in range(400)]), tmp_path / "10.1.spa.srt"])
    assert [t.name for t in out] == ["Spanish", "Spanish 2"] and not why


def names_in(mp4):
    """What Apple's player is told: [(name, [marks])] for each track with a name."""
    with mp4.open("rb") as f:
        _, moov = soundtracks._index(f)
    out = []
    for kind, trak, _ in soundtracks._boxes(moov[8:]):
        for k, data, _ in soundtracks._boxes(trak) if kind == b"trak" else []:
            own = list(soundtracks._boxes(data)) if k == b"udta" else []
            for name in [d[6:].rstrip(b"\0").decode() for x, d, _ in own if x == b"tnam"]:
                out.append((name, [d.decode().rsplit(".", 1)[-1] for x, d, _ in own if x == b"tagc"]))
    return out


def test_into_a_movie_that_is_there(tmp_path, monkeypatch):
    film = [f"line number{n} of the film" for n in range(20)]
    closed = write(tmp_path, "cc.srt", [f"[Door {n}]\n{t}" for n, t in enumerate(film)], 2)
    mp4 = tmp_path / "movie.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:r=10:d=60", "-f", "lavfi", "-i", "sine=d=60", "-i", str(closed),
                    "-map", "0", "-map", "1", "-map", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-c:s", "mov_text",
                    "-metadata:s:s:0", "language=eng", *appletv.LAYOUT, str(mp4)], check=True)
    (tmp_path / "01.0.eng.mks").touch()
    (tmp_path / "01.1.fre.forced.mks").touch()
    write(tmp_path, "01.0.eng.srt", film, 2)
    write(tmp_path, "01.1.fre.forced.srt", ["LONDRES"], 2)
    saved = [tmp_path / "01.0.eng.mks", tmp_path / "01.1.fre.forced.mks"]
    sdh = ["transcribes-spoken-dialog", "describes-music-and-sound"]
    for _ in range(2):  # (once more changes nothing)
        assert reading.put_in(mp4, saved, False)
        subs = [s for s in appletv.probe(mp4)["streams"] if s["codec_type"] == "subtitle"]
        assert [s["tags"]["handler_name"] for s in subs] == ["English", "French (forced)", "English SDH"]
        assert names_in(mp4) == [("English", []), ("French", []), ("English", sdh)]
    assert not reading.put_in(mp4, saved, True)
    (tmp_path / "01.1.fre.forced.srt").rename(tmp_path / "01.1.ger.forced.srt")  # (it gets another name)
    (tmp_path / "01.1.ger.forced.mks").touch()
    assert reading.put_in(mp4, [saved[0], tmp_path / "01.1.ger.forced.mks"], False, {"French (forced)"})
    assert names_in(mp4) == [("English", []), ("German", []), ("English", sdh)]


def shown_to_all(mp4):
    """For each subtitle track, whether the player shows it to everybody."""
    with mp4.open("rb") as f:
        _, moov = soundtracks._index(f)
    traks = [whole for kind, _, whole in soundtracks._boxes(moov[8:]) if kind == b"trak" and b"tx3g" in whole]
    return [t[(at := t.index(b"tx3g") + 12):at + 4] == b"\xc0\0\0\0" for t in traks]


def test_subtitles_stay_as_they_are_when_the_soundtracks_get_other_names(tmp_path):
    film, talk = "0.02+0.9*abs(sin(t*0.7)*sin(t*0.23))", "0.02+0.9*abs(sin(t*1.1+1)*cos(t*0.31))"
    mp4 = tmp_path / "movie.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:r=10:d=60", "-f", "lavfi", "-i", "anoisesrc=d=60:r=48000",
                    "-filter_complex", f"[1]asplit[a][b];[a]volume='{film}':eval=frame[f];[b]volume='{talk}':eval=frame[t]",
                    "-map", "0", "-map", "[f]", "-map", "[t]", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
                    "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=eng", *appletv.LAYOUT, str(mp4)], check=True)
    said = [f"[Door {n}]\nline number{n} of the film" for n in range(20)]
    saved = []
    for name, texts in [("01.0.eng", said), ("01.1.fre", [f"ligne {n}" for n in range(20)]), ("01.2.fre.forced", ["LONDRES"])]:
        write(tmp_path, f"{name}.srt", texts, 2)
        saved.append(tmp_path / f"{name}.mks")
        saved[-1].touch()
    assert soundtracks.sort_again(mp4, "English", [])  # (first without subtitles)
    assert reading.put_in(mp4, saved, False)

    def subtitles():
        info = appletv.probe(mp4)
        subs = [s for s in info["streams"] if s["codec_type"] == "subtitle"]
        words = [subprocess.run(["ffmpeg", "-v", "error", "-i", str(mp4), "-map", f"0:{s['index']}", "-f", "srt", "-"],
                                check=True, capture_output=True, text=True).stdout for s in subs]
        return [s["tags"]["handler_name"] for s in subs], [s["tags"]["language"] for s in subs], names_in(mp4)[2:], shown_to_all(mp4), words

    before = subtitles()
    assert before[0] == ["English SDH", "French", "French (forced)"] and before[3] == [False, False, True]
    assert before[2][0][1] and [name for name, _ in before[2]] == ["English", "French", "French"]
    for _ in range(2):
        assert soundtracks.sort_again(mp4, "English", ["English audio description"])
        assert subtitles() == before
        assert names_in(mp4)[:2] == [("English mono", ["main-program-content", "original-content"]),
                                     ("English audio description", ["auxiliary-content"])]
