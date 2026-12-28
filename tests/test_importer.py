"""The importer with real ffmpeg and the site's own list; only TMDB and TVDB are made up."""
import datetime as dt
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from homevideo.importer import __main__ as command
from homevideo.importer import appletv, checks, importer, soundtracks
from homevideo.site.medialist import MediaList
from homevideo.site.streams import Streams

MATCH = {"id": 77, "title": "The Long Picnic", "year": 1950}


@pytest.fixture(scope="session")
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp("clips")

    def make(name, secs, *codec):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s=320x240:r=10:d={secs}", "-f", "lavfi",
                        "-i", f"sine=d={secs}", "-map", "0", "-map", "1", "-map", "1", *codec, "-shortest", str(d / name)], check=True)
        return d / name
    out = {"movie": make("movie.mkv", 70, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "flac"),
           "dvd": make("dvd.mkv", 70, "-r", "25", "-c:v", "mpeg2video", "-c:a", "ac3"),
           "extra": make("extra.mkv", 5, "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac")}
    cut = d / "cut.mkv"
    cut.write_bytes(out["movie"].read_bytes()[: out["movie"].stat().st_size * 6 // 10])
    return out | {"cut": cut}


class Sources:
    """TMDB and TVDB, made up."""
    key = "k"

    def __init__(self):
        self.hits = [{"tmdbId": 77, "title": "The Long Picnic", "year": 1950}, {"tmdbId": 78, "title": "The Longer Picnic", "year": 1951}]
        self.last = 3  # episodes the show has

    def movies(self, title, year=None):
        return self.hits

    def movie(self, number):
        return next((h for h in self.hits if h["tmdbId"] == number), None)

    def show(self, number):
        return {"tvdbId": 9, "title": "Picnic Street", "year": 1990}, [
            {"tvdbId": 100 + n, "seasonNumber": 1, "episodeNumber": n, "title": f"Part {n}"} for n in range(1, self.last + 1)]


class Library:
    def __init__(self, root):
        self.root = root
        for top in ("Movies", "TV"):
            (root / top).mkdir(parents=True)
        self.sources = Sources()
        self.media = MediaList(root.parent / "list.db", root, self.sources)

    @property
    def movies(self):
        return self.media.movies()

    @property
    def folder(self):
        return self.root / "Movies" / "The Long Picnic (1950) [tmdbid-77]"


@pytest.fixture
def lib(tmp_path, monkeypatch):
    uploads = tmp_path / "incoming" / "uploads"
    uploads.mkdir(parents=True)
    lib = Library(tmp_path / "library")
    for name in ("UPLOADS", "DROP", "LIST", "VIRUSES", "QUIET", "LIGHT"):  # (put back afterwards)
        monkeypatch.setattr(importer, name, getattr(importer, name))
    monkeypatch.setattr(appletv, "IMAGE_SUBS_DIR", None)
    monkeypatch.setattr(importer, "SETTLED", 0)
    importer.set_up(uploads, lib.media)
    importer.make_folders()
    importer.SEEN.clear()
    importer.NOTE[0] = None
    return lib


ALWAYS = checks.Quiet.read("00:00-23:59:59.999999")


class Viruses:
    def scan(self, path):
        return "Eicar"


def send(files, kind="movie", match=MATCH, uid="20260101-120000-abcdef", sums=True):
    """As the site leaves it. ``files``: [(clip, details)]"""
    folder = importer.UPLOADS / "ready" / uid
    (folder / "files").mkdir(parents=True)
    rows = []
    for n, (clip, more) in enumerate(files, 1):
        data = clip.read_bytes()
        (folder / "files" / f"{n:02d}.mkv").write_bytes(data)
        if sums:
            with (folder / "files" / f"{n:02d}.sums").open("w") as s:
                for at in range(0, len(data), 100_000):
                    piece = data[at:at + 100_000]
                    s.write(f"{len(piece)} {hashlib.sha256(piece).hexdigest()}\n")
        rows.append({"file": f"{n:02d}.mkv", "name": f"File {n}.mkv", "size": len(data)} | more)
    (folder / "upload.json").write_text(json.dumps({"v": 1, "kind": kind, "match": match, "name": "x", "files": rows}))
    return uid


def file_index(path):
    """A movie file up to the end of its index, so nothing in the sound or picture can look like a name."""
    data = path.read_bytes()
    at = 0
    while data[at + 4:at + 8] != b"moov":
        at += int.from_bytes(data[at:at + 4], "big")
    return data[:at + int.from_bytes(data[at:at + 4], "big")]


def now(uid):
    for stage in ("ready", "working", "stopped", "added", "cancelled"):
        if (importer.UPLOADS / stage / uid).exists():
            return stage, importer.read(importer.UPLOADS / stage / uid / "status.json")
    return None, None


def test_a_disc(lib, clips):
    uid = send([(clips["movie"], {"part": "movie"}),
                (clips["extra"], {"part": "extra", "name": "Outtakes.mkv", "title": "Outtakes", "row": "bloopers"}),
                (clips["extra"], {"part": "extra", "name": "Extra 2.mkv", "title": None, "row": "more"})])
    assert importer.step() is True
    stage, status = now(uid)
    assert stage == "added", status
    assert status["item"] == "m1001" and status["message"] == importer.LOCAL_COPY
    folder = lib.folder
    movie = appletv.probe(folder / "The Long Picnic (1950).mp4")
    assert [s["codec_name"] for s in movie["streams"]] == ["h264", "aac"]  # (the second soundtrack was a copy)
    rows = json.loads((folder / "Extras" / "extras.json").read_text())["extras"]
    assert [(r["file"], r["title"], r["row"]) for r in rows] == [("Outtakes.mp4", "Outtakes", "bloopers")]  # (sent twice: once)
    assert not (importer.UPLOADS / "added" / uid / "files").exists()
    assert importer.step() is False
    # More extras later, one with a name that is there already: neither is lost.
    uid = send([(clips["extra"], {"part": "extra", "name": "Outtakes.mkv", "title": "More", "row": "nonsense"})], uid="20260101-120001-abcdef")
    importer.step()
    assert now(uid)[0] == "added"
    rows = json.loads((folder / "Extras" / "extras.json").read_text())["extras"]
    assert [(r["file"], r["row"]) for r in rows] == [("Outtakes.mp4", "bloopers"), ("Outtakes 2.mp4", "more")]
    # The movie again: a person is told, and the one there stays.
    before = (folder / "The Long Picnic (1950).mp4").read_bytes()
    uid = send([(clips["movie"], {"part": "movie"})], uid="20260101-120002-abcdef")
    importer.step()
    assert now(uid)[0] == "stopped" and "already" in now(uid)[1]["message"]
    assert (folder / "The Long Picnic (1950).mp4").read_bytes() == before


def test_sound_has_even_timing(tmp_path, clips):
    """Matroska's whole milliseconds don't end up in the MP4, but a gap in the sound does."""
    disc = tmp_path / "disc.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clips["movie"]), "-map", "0:v", "-map", "0:a:0", "-c:v", "copy", "-c:a", "dca",
                    "-strict", "-2", str(tmp_path / "all.mkv")], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(tmp_path / "all.mkv"), "-map", "0", "-c", "copy", "-bsf:a",
                    "noise=drop='between(pts*tb,40,43)'", str(disc)], check=True)
    assert appletv.packet_samples(disc, 1) == (512, 44100)
    out = tmp_path / "out.mp4"
    p = appletv.plan(appletv.probe(disc))
    p["audio"] = [(1, "keep", 1, None), *p["audio"]]
    subprocess.run(appletv.ffmpeg_args(disc, p, out), check=True)

    def packets(path, stream):
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", str(stream), "-show_entries",
                            "packet=pts_time,duration", "-of", "json", str(path)], capture_output=True, text=True, check=True)
        return [(float(x["pts_time"]), int(x["duration"])) for x in json.loads(r.stdout)["packets"]]
    before, after = packets(disc, 1), packets(out, 1)
    assert len(before) == len(after) and max(abs(a[0] - b[0]) for a, b in zip(before, after)) < 0.021
    lengths = {d for _, d in after}
    assert 512 in lengths and len(lengths) <= 3  # (the one before the gap, and perhaps the last)


def test_ac3_beside_another_soundtrack(tmp_path, clips):
    """Apple's Audio menu leaves AC-3 out: that matters only when there is something to choose."""
    disc, out = tmp_path / "disc.mkv", tmp_path / "out.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clips["movie"]), "-f", "lavfi", "-i", "sine=f=900:d=70", "-map", "0:v",
                    "-map", "0:a:0", "-map", "1", "-c:v", "copy", "-c:a", "ac3", "-ar", "48000", "-ac:a:0", "6", "-ac:a:1", "2",
                    "-metadata:s:a:0", "language=fre", "-metadata:s:a:1", "language=eng", str(disc)], check=True)
    info = appletv.probe(disc)
    p = appletv.plan(info)
    for args in (appletv.ffmpeg_args(disc, p, out), appletv.convert_args(disc, p, out)):
        r = subprocess.run(args, check=True, capture_output=True, text=True)
        assert r.stderr == ""
        appletv.verify(out, p)
        made = [s for s in appletv.probe(out)["streams"] if s["codec_type"] == "audio"]
        assert [(s["codec_name"], s["channels"], s["tags"]["language"]) for s in made] == [("eac3", 6, "fre"), ("aac", 2, "eng")]
    alone = appletv.plan(info | {"streams": info["streams"][:2]})
    assert [a[1] for a in alone["audio"]] == ["copy"] and alone["ac3"] == []


def test_a_second_disc(lib, clips):
    """Its longest video is sent as the movie, but is far too short for that."""
    lib.sources.hits[0]["runtime"] = 5
    early = send([(clips["movie"], {"part": "movie", "name": "The Long Picnic 2.mkv"})])
    importer.step()
    stage, status = now(early)
    assert stage == "stopped" and "looks like an extra" in status["message"] and not lib.movies[0]["hasFile"]
    lib.sources.hits[0]["runtime"] = 1  # (the movie itself: 70 seconds)
    lib.media.refresh()
    first = send([(clips["movie"], {"part": "movie"})], uid="20260101-120001-abcdef")
    importer.step()
    assert now(first)[0] == "added"
    lib.sources.hits[0]["runtime"] = 5
    lib.media.refresh()
    os.rename(importer.UPLOADS / "stopped" / early, importer.UPLOADS / "ready" / early)
    importer.step()
    assert now(early)[0] == "added", now(early)
    folder = lib.folder
    assert sorted(p.name for p in folder.glob("**/*.mp4")) == ["The Long Picnic (1950).mp4", "The Long Picnic 2.mp4"]
    assert (folder / "Extras" / "The Long Picnic 2.mp4").exists()


def test_a_dvd_is_converted(lib, clips):
    uid = send([(clips["dvd"], {"part": "movie"})])
    importer.step()
    assert now(uid)[0] == "added", now(uid)
    made = next((lib.root / "Movies").rglob("*.mp4"))
    assert appletv.probe(made)["streams"][0]["codec_name"] == "h264"


def test_which_soundtrack_is_which(tmp_path, lib, clips, monkeypatch):
    """A French film with a commentary and a dub, in a disc's order, which says nothing about it."""
    film, talk = "0.02+0.9*abs(sin(t*0.7)*sin(t*0.23))", "0.02+0.9*abs(sin(t*1.1+1)*cos(t*0.31))"
    disc = tmp_path / "disc.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clips["movie"]), "-f", "lavfi", "-i", "anoisesrc=d=70:r=48000",
                    "-filter_complex", f"[1]asplit=3[a][b][c];[a]volume='{film}':eval=frame,asplit[f1][f2];"
                    f"[b]volume='{talk}':eval=frame[t];[c]volume='0.6*({film})':eval=frame,lowpass=2000[d]",
                    "-map", "0:v", "-map", "[t]", "-map", "[f1]", "-map", "[d]", "-map", "[f2]", "-c:v", "copy", "-c:a", "ac3",
                    "-ac:a:0", "2", "-ac:a:1", "2", "-ac:a:2", "2", "-ac:a:3", "6",
                    *[x for n, l in enumerate(["eng", "fre", "eng", "fre"]) for x in (f"-metadata:s:a:{n}", f"language={l}")],
                    "-metadata:s:a:1", "title=Stereo", "-metadata", "title=DISC", str(disc)], check=True)
    lib.sources.hits[0]["originalLanguage"] = {"id": 2, "name": "French"}
    uid = send([(disc, {"part": "movie"})])
    importer.step()
    assert now(uid)[0] == "added", now(uid)
    made = next((lib.root / "Movies").rglob("*.mp4"))
    sound = [s for s in appletv.probe(made)["streams"] if s["codec_type"] == "audio"]
    assert [(s["tags"]["handler_name"], s["tags"]["language"], s["channels"], s["disposition"]["default"], s["disposition"]["comment"]) for s in sound] \
        == [("French 5.1", "fre", 6, 1, 0), ("French stereo", "fre", 2, 0, 0), ("English stereo", "eng", 2, 0, 0), ("Commentary", "eng", 2, 0, 1)]
    index = file_index(made)
    for name, times in [(b"public.original-content", 2), (b"public.main-program-content", 3), (b"public.auxiliary-content", 1), (b"tnam", 4), (b"...", 0)]:
        assert index.count(name) == times, name
    # Once more, as for a movie that is in the library: nothing gets lost or named twice.
    names = [s["tags"]["handler_name"] for s in sound]
    importer.sort_soundtracks("The Long Picnic (1950)", [])
    assert [p.name for p in made.parent.glob("*")] == [made.name]
    assert lib.movies[0]["movieFile"]["size"] == made.stat().st_size
    sound = [s for s in appletv.probe(made)["streams"] if s["codec_type"] == "audio"]
    assert [s["tags"]["handler_name"] for s in sound] == names and file_index(made).count(b"tagc") == 6
    # With a better name for the commentary; two names for one commentary change nothing.
    before = made.read_bytes()
    with pytest.raises(ValueError, match="2 names"):
        importer.sort_soundtracks("The Long Picnic (1950)", ["Commentary by Anna", "And Bob"])
    assert made.read_bytes() == before
    importer.sort_soundtracks("The Long Picnic (1950)", ["Commentary by Anna"])
    sound = [s for s in appletv.probe(made)["streams"] if s["codec_type"] == "audio"]
    assert [s["tags"]["handler_name"] for s in sound] == [*names[:3], "Commentary by Anna"]
    # It still plays from start to end, and is as long as before.
    r = subprocess.run(["ffmpeg", "-v", "error", "-i", str(made), "-map", "0", "-f", "null", "-"], capture_output=True, text=True, check=True)
    assert r.stderr == ""


def test_a_blu_rays_soundtracks(tmp_path, lib, clips, monkeypatch):
    """DTS goes in twice, made playable and as it was."""
    monkeypatch.setattr(appletv, "KEEP_ORIGINAL_AUDIO", True)
    film, talk = "0.02+0.9*abs(sin(t*0.7)*sin(t*0.23))", "0.02+0.9*abs(sin(t*1.1+1)*cos(t*0.31))"
    disc = tmp_path / "disc.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clips["movie"]), "-f", "lavfi", "-i", "anoisesrc=d=70:r=48000",
                    "-filter_complex", f"[1]asplit[a][b];[a]volume='{film}':eval=frame,asplit[f1][f2];[b]volume='{talk}':eval=frame[t]",
                    "-map", "0:v", "-map", "[f1]", "-map", "[f2]", "-map", "[t]", "-c:v", "copy", "-c:a", "dca", "-strict", "-2",
                    "-c:a:2", "ac3", "-ac:a:0", "6", "-ac:a:1", "6", "-ac:a:2", "2",
                    *[x for n, l in enumerate(["eng", "spa", "eng"]) for x in (f"-metadata:s:a:{n}", f"language={l}")], str(disc)], check=True)
    lib.sources.hits[0]["originalLanguage"] = {"id": 1, "name": "English"}
    uid = send([(disc, {"part": "movie"})])
    importer.step()
    assert now(uid)[0] == "added", now(uid)
    made = next((lib.root / "Movies").rglob("*.mp4"))
    said = [("English 5.1", "eac3", 1, 0), ("English 5.1 DTS", "dts", 0, 0), ("Spanish 5.1", "eac3", 0, 0), ("Spanish 5.1 DTS", "dts", 0, 0),
            ("Commentary", "aac", 0, 1)]
    # The same again for a movie that went in before its soundtracks were told apart.
    for again in (False, True):
        if again:
            importer.sort_soundtracks("The Long Picnic (1950)", [])
        sound = [s for s in appletv.probe(made)["streams"] if s["codec_type"] == "audio"]
        assert [(s["tags"]["handler_name"], s["codec_name"], s["disposition"]["default"], s["disposition"]["comment"]) for s in sound] == said


def test_a_soundtrack_goes_only_if_another_is_the_same(tmp_path, lib, clips):
    """A description of the pictures, over the film's sound, doesn't stand in for the film's own."""
    film, talk = "0.02+0.9*abs(sin(t*0.7)*sin(t*0.23))", "0.5*gt(sin(t*1.3),0.6)"
    for n, second in enumerate(("[f2]anull[s]", f"[b]volume='{talk}':eval=frame[t];[f2][t]amix=normalize=0[s]")):
        disc = tmp_path / f"disc{n}.mkv"
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(clips["movie"]), "-f", "lavfi", "-i", "anoisesrc=d=70:r=48000",
                        "-filter_complex", f"[1]asplit[a][b];[a]volume='{film}':eval=frame,asplit[f1][f2];" + second + ("" if n else ";[b]anullsink"),
                        "-map", "0:v", "-map", "[f1]", "-map", "[s]", "-c:v", "copy", "-c:a:0", "dca", "-strict", "-2", "-c:a:1", "ac3",
                        "-ac", "6", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=eng", str(disc)], check=True)
        info = appletv.probe(disc)
        same = soundtracks.copies(disc, info)
        assert [i for i, *_ in appletv.plan(info, same)["audio"]] == ([1, 2] if n else [2]), n
    uid = send([(disc, {"part": "movie"})])
    importer.step()
    assert now(uid)[0] == "added", now(uid)
    assert len(appletv.probe(next(lib.folder.glob("*.mp4")))["streams"]) == 3


def test_stereo_dts_and_its_copy(tmp_path, lib, clips, monkeypatch):
    """Changing a film again doesn't make a second copy of its DTS."""
    monkeypatch.setattr(appletv, "KEEP_ORIGINAL_AUDIO", True)
    disc = tmp_path / "disc.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clips["movie"]), "-map", "0:v", "-map", "0:a:0", "-c:v", "copy", "-c:a", "dca",
                    "-strict", "-2", "-ac", "2", "-metadata:s:a:0", "language=eng", str(disc)], check=True)
    uid = send([(disc, {"part": "movie"})])
    importer.step()
    assert now(uid)[0] == "added", now(uid)
    title = "The Long Picnic (1950)"
    made, folder = lib.folder / f"{title}.mp4", appletv.IMAGE_SUBS_DIR / title
    folder.mkdir(parents=True)
    (folder / "01.0.eng.mks").touch()
    importer.reading.save_srt(folder / "01.0.eng.srt", [(n, n + 0.5, f"line {n}") for n in range(20)])

    def streams():
        return [(s["codec_name"], s["tags"]["handler_name"]) for s in appletv.probe(made)["streams"][1:]]
    sound = [("aac", "English stereo"), ("dts", "English stereo DTS")]
    assert streams() == sound
    importer.add_subtitles(title, False, [])
    assert streams() == [*sound, ("mov_text", "English")]
    importer.sort_soundtracks(title, [])
    assert streams() == [*sound, ("mov_text", "English")]


def test_soundtracks_that_say_so_or_say_nothing(tmp_path, clips, monkeypatch):
    up, down = [float(n % 40) for n in range(400)], [float(-(n % 37)) for n in range(400)]
    info = {"streams": [{"index": 1, "tags": {"title": "Commentary with the Director"}}, {"index": 2}, {"index": 3}, {"index": 4}]}
    heard = {1: up, 2: up, 3: down, 4: [soundtracks.FLOOR] * 400}
    monkeypatch.setattr(soundtracks, "loudness", lambda *a: heard)
    p = {"audio": [(1, "aac", 2, "eng"), (2, "aac", 2, "eng"), (3, "aac", 2, "eng"), (4, "aac", 1, None)], "duration": 40}
    soundtracks.arrange(Path("x"), info, p, "Danish")
    assert [(a[0], n[0], n[1]) for a, n in zip(p["audio"], p["names"])] == [
        (2, "English stereo", False), (4, "mono", False), (1, "Commentary with the Director", True), (3, "Commentary", True)]
    # One soundtrack, or a few seconds of them: left alone.
    for audio, length in [(p["audio"][:1], 400), (p["audio"], 20)]:
        monkeypatch.setattr(soundtracks, "loudness", lambda *a, length=length: {k: v[:length] for k, v in heard.items()})
        alone = {"audio": audio, "duration": 40}
        soundtracks.arrange(Path("x"), info, alone, None)
        assert alone["audio"] == audio and "names" not in alone


def test_a_commentary_with_the_film_behind_it(monkeypatch):
    """A commentary with the film behind it follows the film as well as a dub does, but isn't the same sound again."""
    film = [float(n % 40) for n in range(400)]
    near = [x if n % 3 else 20.0 for n, x in enumerate(film)]
    assert soundtracks.FILM < soundtracks.statistics.correlation(film, near) < soundtracks.SAME
    monkeypatch.setattr(soundtracks, "loudness", lambda *a: {1: film, 2: near, 3: near, 4: film, 5: film, 6: near})
    p = {"audio": [(1, "eac3", 6, "eng"), (2, "aac", 2, "eng"), (3, "eac3", 6, "fre"), (4, "aac", 2, "eng"),
                   (5, "aac", 2, "spa"), (6, "aac", 2, "spa")], "duration": 40}
    said = []
    soundtracks.arrange(Path("x"), {"streams": [{"index": n} for n in range(1, 7)]}, p, "English", said.append)
    assert [(a[0], n[0], n[1]) for a, n in zip(p["audio"], p["names"])] == [
        (1, "English 5.1", False), (4, "English stereo", False), (3, "French 5.1", False), (5, "Spanish stereo", False),
        (6, "Spanish stereo 2", False), (2, "Commentary", True)]
    assert len(said) == 1 and "soundtrack 6 (spa) may be a commentary" in said[0]


@pytest.mark.parametrize("codec, high, said, wanted", [
    ("libx264", 480, None, "smpte170m,smpte170m,smpte170m"), ("libx264", 576, None, "bt470bg,smpte170m,bt470bg"),
    ("libx264", 480, "bt709", "bt709,unknown,unknown"), ("libx264", 720, None, "unknown,unknown,unknown"),
    ("mpeg4", 576, None, "bt470bg,smpte170m,bt470bg"), ("mpeg4", 480, None, "smpte170m,smpte170m,smpte170m")])
def test_old_colors_are_named(tmp_path, codec, high, said, wanted):
    """Copied or converted; the pictures of a copied one stay as they are."""
    src = tmp_path / "x.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"testsrc=s=720x{high}:r=10:d=3", "-f", "lavfi", "-i", "sine=d=3",
                    "-c:v", codec, "-pix_fmt", "yuv420p", *(["-colorspace", said] if said else []), "-c:a", "aac", str(src)], check=True)
    made, p = tmp_path / "x.mp4", appletv.plan(appletv.probe(src))
    p["colors"] = appletv.old_colors(p["video"])
    subprocess.run((appletv.ffmpeg_args if p["playable"] else appletv.convert_args)(src, p, made), check=True)
    v = appletv.probe(made)["streams"][0]
    assert ",".join(v.get(k, "unknown") for k in ("color_space", "color_transfer", "color_primaries")) == wanted
    assert (b"colr" in made.read_bytes()[:20_000]) == ("smpte170m" in wanted)
    if codec == "libx264":
        seen = [subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-map", "0:v", "-f", "md5", "-"], capture_output=True, text=True).stdout for f in (src, made)]
        assert seen[0] == seen[1]
        assert seen[0]


def test_picture_subtitles_are_saved(tmp_path, lib, clips, monkeypatch):
    monkeypatch.setattr(appletv, "IMAGE_SUBS_DIR", tmp_path / "image-subs")
    # (ffmpeg can't draw a DVD's subtitles, so these are text that is said to be pictures)
    disc = tmp_path / "disc.mkv"
    (tmp_path / "a.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nBonjour\n")
    subprocess.run(["ffmpeg", "-v", "error", "-i", str(clips["dvd"]), "-i", str(tmp_path / "a.srt"), "-map", "0:v", "-map", "0:a:0",
                    "-map", "1", "-c", "copy", "-metadata:s:s:0", "language=fre", str(disc)], check=True)
    real = appletv.probe

    def probe(path):
        info = real(path)
        for s in info["streams"]:
            if s["codec_name"] == "subrip":
                s["codec_name"] = "dvd_subtitle"
        return info
    monkeypatch.setattr(appletv, "probe", probe)
    uid = send([(disc, {"part": "movie"}), (disc, {"part": "extra", "name": "Extra 1.mkv"})])
    importer.step()
    assert now(uid)[0] == "added" and now(uid)[1]["message"].startswith(importer.LOCAL_COPY)
    saved = sorted((tmp_path / "image-subs").rglob("*.mks"))
    assert [p.parent.name for p in saved] == ["The Long Picnic (1950)", f"Extra 1 {uid}"]
    assert all([s["codec_type"] for s in real(p)["streams"]] == ["subtitle"] for p in saved)
    # When that fails, the copy on the Mac is the only one with them, and nobody may be told to delete it.
    shutil.rmtree(lib.folder)
    with lib.media._change() as con:
        con.execute("DELETE FROM file")
    shutil.rmtree(tmp_path / "image-subs")
    (tmp_path / "image-subs" / "The Long Picnic (1950)" / "01.0.fre.mks").mkdir(parents=True)
    uid = send([(disc, {"part": "movie"})], uid="20260101-120001-abcdef")
    importer.step()
    assert now(uid)[0] == "added" and now(uid)[1]["message"].startswith("Keep the copy")


def test_a_film_on_a_dvd_keeps_its_own_pictures(tmp_path, clips):
    """23.976 pictures a second, shown for two and three fields in turn, on a disc that says 29.97."""
    film, out = tmp_path / "film.mkv", tmp_path / "out.mp4"
    shown = "setts=ts='(floor(N/2)*2.5+mod(N,2))*1001/30000/TB'"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=720x480:r=30000/1001:d=56", "-f", "lavfi", "-i", "sine=d=70",
                    "-c:v", "mpeg2video", "-bf", "0", "-b:v", "4M", "-c:a", "ac3", "-bsf:v", shown, str(film)], check=True)
    info = appletv.probe(film)
    p = appletv.plan(info)
    assert p["video"]["r_frame_rate"] == "30000/1001" and appletv.film_on_a_dvd(film, p["video"], p["duration"])
    args = appletv.convert_args(film, p, out)
    subprocess.run(args, check=True)
    # (what saves memory changes nothing in the picture)
    big = [x for x in args if x not in ("-threads:v", "1", "-x264-params", "sync-lookahead=0")][:-1] + [str(tmp_path / "big.mp4")]
    assert len(big) == len(args) - 4
    subprocess.run(big, check=True)
    same = [subprocess.run(["ffmpeg", "-v", "error", "-i", str(f), "-map", "0:v", "-c", "copy", "-f", "md5", "-"],
                           capture_output=True, text=True, check=True).stdout for f in (out, tmp_path / "big.mp4")]
    assert same[0] == same[1]
    made = appletv.probe(out)["streams"][0]
    assert made["r_frame_rate"] == "24000/1001" and made["color_space"] == made["color_primaries"] == "smpte170m"
    pictures = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-count_packets", "-show_entries", "stream=nb_read_packets",
                               "-of", "csv=p=0", str(film)], capture_output=True, text=True, check=True).stdout
    assert abs(int(made["nb_frames"]) - int(pictures.strip(",\n"))) <= 1
    dvd = appletv.probe(clips["dvd"])["streams"][0]
    assert not appletv.film_on_a_dvd(clips["dvd"], dvd | {"r_frame_rate": "30000/1001"}, 70)


def test_an_extra_whose_sound_goes_on(tmp_path, lib, clips):
    """A minute of picture and five of sound isn't a file that was cut off; half of it is."""
    long, half = tmp_path / "long.mkv", tmp_path / "half.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:r=30:d=60", "-f", "lavfi", "-i", "sine=d=301",
                    "-c:v", "mpeg2video", "-c:a", "ac3", str(long)], check=True)
    half.write_bytes(long.read_bytes()[:long.stat().st_size * 9 // 10])
    assert not importer.reaches_its_end(long, 301) and importer.reaches_its_end(long, 301, sound_will_do=True)
    uid = send([(clips["movie"], {"part": "movie"}), (long, {"part": "extra", "title": "Long", "row": "more"})])
    importer.step()
    assert now(uid)[0] == "added", now(uid)
    extra = json.loads((lib.folder / "Extras" / "extras.json").read_text())["extras"][0]
    assert extra["title"] == "Long" and abs(extra["seconds"] - 301) < 1
    uid = send([(half, {"part": "extra", "title": "Half", "row": "more"})], uid="20260101-120003-abcdef")
    importer.step()
    assert now(uid)[0] == "stopped" and "stops partway" in now(uid)[1]["message"]


def test_a_bad_extra_doesnt_hold_up_the_rest(lib, clips, tmp_path):
    noise = tmp_path / "noise.mkv"
    noise.write_bytes(clips["extra"].read_bytes()[:300] + bytes(5000))
    good = (clips["extra"], {"part": "extra", "name": "Good.mkv", "row": "more"})
    cut = (clips["cut"], {"part": "extra", "name": "Cut.mkv", "row": "more"})
    uid = send([cut, (clips["movie"], {"part": "movie"}), good])
    importer.step()
    stage, status = now(uid)
    assert stage == "added", status
    assert status["message"] == ("Not added: Cut.mkv (stops partway). Keep the copy of that. The rest arrived whole, "
                                 "so you can delete the copy it was sent from.")
    assert [p.name for p in (lib.folder / "Extras").glob("*.mp4")] == ["Good.mp4"]
    # Several of them, and only extras.
    uid = send([cut, (noise, {"part": "extra", "name": "Noise.mkv", "row": "more"}), good], uid="20260101-120001-abcdef")
    importer.step()
    stage, status = now(uid)
    assert stage == "added" and "Cut.mkv (stops partway), Noise.mkv (" in status["message"] and "those" in status["message"]
    # With nothing else in it, a person has to look; and so for a movie, and for what came from the
    # drop folder: that one is moved here, so nobody has another copy.
    for n, (files, sums) in enumerate([([cut], True), ([(clips["cut"], {"part": "movie"}), good], True),
                                       ([(clips["movie"], {"part": "movie"}), cut], False)], 2):
        uid = send(files, uid=f"20260101-12000{n}-abcdef", sums=sums)
        importer.step()
        assert now(uid)[0] == "stopped" and "stops partway" in now(uid)[1]["message"]
        assert (importer.UPLOADS / "stopped" / uid / "files" / "01.mkv").exists()


def test_what_is_wrong_with_a_file(lib, clips, monkeypatch):
    def message(uid):
        importer.step()
        stage, status = now(uid)
        assert stage == "stopped"
        return status["message"]
    assert "stops partway" in message(send([(clips["cut"], {"part": "movie"})]))
    uid = send([(clips["movie"], {"part": "movie"})], uid="20260101-120001-abcdef")
    path = importer.UPLOADS / "ready" / uid / "files" / "01.mkv"
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 1
    path.write_bytes(data)
    assert "damaged" in message(uid)
    uid = send([(clips["movie"], {"part": "movie"})], uid="20260101-120004-abcdef")
    sums = importer.UPLOADS / "ready" / uid / "files" / "01.sums"
    sums.write_text("".join(line for n, line in enumerate(sums.read_text().splitlines(True)) if n != 1))
    assert "lost a part of its notes" in message(uid)
    assert "only 5 seconds" in message(send([(clips["extra"], {"part": "movie"})], uid="20260101-120002-abcdef"))
    monkeypatch.setattr(importer, "VIRUSES", Viruses())
    assert "virus" in message(send([(clips["movie"], {"part": "movie"})], uid="20260101-120003-abcdef"))
    assert not lib.movies  # nothing was put on the list for any of them


def test_the_share_goes_away_and_a_person_tries_again(lib, clips, monkeypatch):
    uid = send([(clips["movie"], {"part": "movie"})])
    os.rename(lib.root / "Movies", lib.root / "Elsewhere")
    importer.step()
    assert now(uid)[0] == "stopped" and "can't be reached" in now(uid)[1]["message"]
    assert "library's folder" in importer.away()
    os.rename(lib.root / "Elsewhere", lib.root / "Movies")
    assert importer.away() is None
    os.rename(importer.UPLOADS / "stopped" / uid, importer.UPLOADS / "ready" / uid)
    monkeypatch.setattr(appletv, "ffmpeg_args", None)  # (what was made is still there)
    importer.step()
    assert now(uid)[0] == "added", now(uid)


def test_a_restart_carries_on(lib, clips, monkeypatch):
    uid = send([(clips["movie"], {"part": "movie"})] + [
        (clips["extra"], {"part": "extra", "name": f"{n}.mkv", "title": n, "row": "more"}) for n in "ab"], sums=False)
    real, calls = importer.put, []

    def put(src, dest):
        calls.append(dest.name)
        if len(calls) == 2:
            raise KeyboardInterrupt  # the machine goes down
        real(src, dest)
    monkeypatch.setattr(importer, "put", put)
    with pytest.raises(KeyboardInterrupt):
        importer.step()
    assert now(uid)[0] == "working"
    importer.step()
    assert now(uid)[0] == "added" and calls == ["a.mp4", "b.mp4", "b.mp4"]
    assert now(uid)[1]["message"] == "It's in the library."  # (no sums: no promise about the sender's copy)


@pytest.mark.parametrize("kind", ["movie", "tv"])
def test_two_uploads_of_one_title(lib, clips, monkeypatch, kind):
    """What another upload added is never taken for one's own, but what one added oneself is."""
    files = [(clips["movie"], {"part": "movie"} if kind == "movie" else {"part": "episode", "season": 1, "episodes": [1]})]
    match = MATCH if kind == "movie" else {"id": 9, "title": "Picnic Street", "year": 1990}
    a, b = (send(files, kind, match, uid=f"20260101-12000{n}-abcdef") for n in (1, 2))
    os.rename(importer.UPLOADS / "ready" / b, importer.UPLOADS / b)
    top = lib.root / ("Movies" if kind == "movie" else "TV")
    os.rename(top, lib.root / "Elsewhere")
    importer.step()
    assert now(a)[0] == "stopped"  # (its copy was made, but couldn't be placed)
    os.rename(lib.root / "Elsewhere", top)
    os.rename(importer.UPLOADS / b, importer.UPLOADS / "ready" / b)
    real = importer.Upload.keep

    def keep(self, **more):
        if any(more.get("done", {}).values()):
            raise KeyboardInterrupt  # the machine goes down with the video in the library
        real(self, **more)
    monkeypatch.setattr(importer.Upload, "keep", keep)
    with pytest.raises(KeyboardInterrupt):
        importer.step()
    monkeypatch.setattr(importer.Upload, "keep", real)
    importer.step()
    assert now(b)[0] == "added", now(b)
    os.rename(importer.UPLOADS / "stopped" / a, importer.UPLOADS / "ready" / a)
    importer.step()
    assert now(a)[0] == "stopped" and "already" in now(a)[1]["message"]
    assert (importer.UPLOADS / "stopped" / a / "files" / "01.mkv").exists()


def test_night_and_cancel(lib, clips, monkeypatch):
    uid = send([(clips["movie"], {"part": "movie"})])
    monkeypatch.setattr(importer, "QUIET", ALWAYS)
    importer.step()
    assert now(uid)[0] == "working"
    monkeypatch.setattr(importer, "QUIET", None)
    (importer.UPLOADS / "working" / uid / "cancel").touch()
    importer.step()
    assert now(uid) == (None, None) and not lib.movies


def test_episodes(lib, clips):
    one = {"part": "episode", "season": 1, "episodes": [1]}
    show = {"id": 9, "title": "Picnic Street", "year": 1990}
    uid = send([(clips["movie"], one), (clips["dvd"], one | {"episodes": [2, 3]})], "tv", show)
    importer.step()
    assert now(uid)[0] == "added" and now(uid)[1]["item"] == "s1001", now(uid)
    assert sorted(p.name for p in (lib.root / "TV").rglob("*.mp4")) == ["Picnic Street - S01E01.mp4", "Picnic Street - S01E02E03.mp4"]
    lib.sources.last = 4  # (one that came out after the show was put on the list)
    uid = send([(clips["movie"], one | {"episodes": [4]})], "tv", show, uid="20260101-120009-abcdef")
    importer.step()
    assert now(uid)[0] == "added"
    for n, (more, say) in enumerate([(one, "already"), (one | {"season": 4}, "no season 4")]):
        uid = send([(clips["movie"], more)], "tv", show, uid=f"20260101-12000{n + 1}-abcdef")
        importer.step()
        assert now(uid)[0] == "stopped" and say in now(uid)[1]["message"]


def test_the_drop_folder(lib, clips):
    disc = importer.DROP / "The Long Picnic (1950)"
    (disc / "Extras").mkdir(parents=True)
    shutil.copy(clips["movie"], disc / "The Long Picnic (1950).mkv")
    shutil.copy(clips["extra"], disc / "Extras" / "Extra 1.mkv")
    (disc / ".slipcase.json").write_text("{}")
    # (Synology adds a folder of its own to every folder that a Mac writes in.)
    for folder in (importer.DROP, disc):
        (folder / "@eaDir").mkdir()
        (folder / "@eaDir" / "x.mkv@SynoEAStream").touch()
    shutil.copy(clips["extra"], disc / "@eaDir" / "thumb.mkv")
    importer.NOTE[0] = "an old note"
    assert importer.step() is False  # (seen once: it may still be growing)
    assert importer.step() is True
    assert not disc.exists() and [p.name for p in (importer.UPLOADS / "added").iterdir()]
    importer.step()
    assert importer.NOTE[0] is None
    rows = json.loads(next((lib.root).rglob("extras.json")).read_text())["extras"]
    assert rows[0]["title"] is None
    # Two movies could be meant: it asks.
    lib.sources.hits = [{"tmdbId": 1, "title": "Lantern", "year": 1967}, {"tmdbId": 2, "title": "The Lantern", "year": 2003}]
    shutil.copy(clips["movie"], importer.DROP / "Lantern.mkv")
    importer.step(), importer.step()
    (stopped,) = (importer.UPLOADS / "stopped").iterdir()
    status = importer.read(stopped / "status.json")
    assert "More than one" in status["message"] and [c["year"] for c in status["choices"]] == [1967, 2003]
    # Some files of a show don't say what they are: nothing is touched, the page says so.
    show = importer.DROP / "Picnic Street"
    show.mkdir()
    for name in ("Picnic Street S01E01.mkv", "t02.mkv"):
        shutil.copy(clips["movie"], show / name)
    importer.step(), importer.step()
    assert len(list(show.iterdir())) == 2 and "Picnic Street" in importer.read(importer.UPLOADS / "importer.json")["note"]


def test_the_drop_folder_cut_off(lib, clips, monkeypatch):
    """The machine goes down between two files: the same upload goes on, with all of them."""
    disc = importer.DROP / "The Long Picnic (1950)"
    disc.mkdir()
    shutil.copy(clips["movie"], disc / "a.mkv")
    shutil.copy(clips["extra"], disc / "b.mkv")
    real = os.rename

    def rename(a, b):
        if str(a).endswith("b.mkv"):
            raise KeyboardInterrupt
        real(a, b)
    monkeypatch.setattr(importer.os, "rename", rename)
    importer.step()
    with pytest.raises(KeyboardInterrupt):
        importer.step()
    assert [p.name for p in disc.iterdir()] == ["b.mkv"]
    monkeypatch.setattr(importer.os, "rename", real)
    importer.SEEN.clear()
    assert importer.step() is True
    (added,) = (importer.UPLOADS / "added").iterdir()
    assert not disc.exists() and not list((importer.UPLOADS / "sending").iterdir())
    assert len(importer.read(added / "state.json")["done"]) == 2


def test_a_movie_with_light_versions_stays_as_it_is(lib, clips, tmp_path, monkeypatch):
    uid = send([(clips["movie"], {"part": "movie"}), (clips["extra"], {"part": "extra", "name": "b.mkv"})])
    importer.step()
    title, light = "The Long Picnic (1950)", Streams(tmp_path / "downloads" / "streams")
    film, extra = lib.folder / f"{title}.mp4", lib.folder / "Extras" / "b.mp4"
    for folder in (importer.appletv.IMAGE_SUBS_DIR / title, importer.appletv.IMAGE_SUBS_DIR / f"{title} extras" / f"b {uid}"):
        folder.mkdir(parents=True)
        (folder / f"{1 + (folder.name != title):02d}.0.eng.mks").touch()
    done = []
    monkeypatch.setattr(importer.reading, "put_in", lambda file, saved, look, was: done.append((file, look)))
    monkeypatch.setattr(importer.soundtracks, "sort_again", lambda file, *rest: done.append(file))
    monkeypatch.setattr(importer, "LIGHT", light)
    with pytest.raises(ValueError, match="can't be reached"):
        importer.sort_soundtracks(title, [])
    light.root.mkdir(parents=True)
    importer.sort_soundtracks(title, [])
    importer.add_subtitles(title, False, [])
    assert done == [film, (film, False), (extra, False)]
    done.clear()
    made = light.folder({"id": importer.extra_id("m1001", "b.mp4"), "file": {"_path": str(extra)}})
    made.with_name(made.name + ".part").mkdir()
    with pytest.raises(ValueError, match="b.mp4 has light versions"):
        importer.add_subtitles(title, False, [])
    light.folder({"id": "m1001", "file": {"_path": str(film)}}).mkdir()
    with pytest.raises(ValueError, match="light versions"):
        importer.sort_soundtracks(title, [])
    assert done == []
    importer.add_subtitles(title, True, [])  # (only looking is fine)
    assert done == [(film, True), (extra, True)]


def test_subtitles_go_in_in_the_discs_order(lib, clips, monkeypatch):
    send([(clips["movie"], {"part": "movie"})])
    importer.step()
    folder = importer.appletv.IMAGE_SUBS_DIR / "The Long Picnic (1950)"
    folder.mkdir(parents=True, exist_ok=True)
    names = ["01.0.eng.sup", "01.2.spa.sup", "01.10.fre.forced.sup", "01.19.spa.sup"]
    for name in names:
        (folder / name).touch()
    given = []
    monkeypatch.setattr(importer.reading, "put_in", lambda file, saved, look, was: given.append([p.name for p in saved]))
    importer.add_subtitles("The Long Picnic (1950)", True, [])
    assert given == [names]


def test_signs_of_life(lib, monkeypatch):
    def once():
        def stop(secs):
            raise StopIteration(secs)
        monkeypatch.setattr(importer.time, "sleep", stop)
        with pytest.raises(StopIteration) as rest:
            importer.beat()
        return importer.read(importer.UPLOADS / "importer.json"), rest.value.args[0]
    told, rest = once()
    assert told["note"] is None and rest == importer.BEAT


def test_nights(lib, monkeypatch):
    class Clock(dt.datetime):
        at = ""

        @classmethod
        def now(cls, tz=None):
            return cls.fromisoformat(cls.at)
    monkeypatch.setattr(importer.dt, "datetime", Clock)
    monkeypatch.setattr(importer.time, "sleep", lambda secs: (_ for _ in ()).throw(StopIteration(secs)))

    def at(when):
        Clock.at = when
        with pytest.raises(StopIteration) as rest:
            importer.beat()
        told = importer.read(importer.UPLOADS / "importer.json")
        back = importer.quiet_until()
        assert (back is not None) == (told["note"] is not None) == (rest.value.args[0] != importer.BEAT)
        if back:
            assert "8:00 AM" in told["note"] and dt.datetime.fromtimestamp(told["until"]).strftime("%H:%M") == "08:15"
            assert 60 <= rest.value.args[0] <= 86400 + 5
        return back is not None
    nights = ["2026-02-20 22:29", "2026-02-20 22:30", "2026-02-21 07:59", "2026-03-09 23:59", "2026-03-10 00:00", "2026-03-10 08:00",
              "2026-03-10 22:30"]
    monkeypatch.setattr(importer, "QUIET", checks.Quiet.read("22:30-08:00"))
    assert [at(n) for n in nights] == [False, True, True, True, True, False, True]  # as always
    monkeypatch.setattr(importer, "QUIET", checks.Quiet.read("22:30-08:00", "2026-03-10"))
    assert [at(n) for n in nights] == [False, False, False, False, True, False, True]  # and then they come back
    assert checks.Quiet.read("01:00-06:00").over_at(dt.datetime(2027, 1, 1, 5)) == dt.datetime(2027, 1, 1, 6)
    assert checks.Quiet.read("01:00-06:00").over_at(dt.datetime(2027, 1, 1, 23)) is None


def test_from_the_command_line(lib, clips, tmp_path, monkeypatch, capsys):
    config = tmp_path / "site.json"
    config.write_text(json.dumps({"out_root": "x", "db": "y", "media-list": str(tmp_path / "list.db"), "movies-root": "/nowhere",
                                  "uploads-root": str(importer.UPLOADS), "photos-root": ["a", "b"]}))
    monkeypatch.setattr(command.shutil, "which", lambda name: name)
    monkeypatch.setattr(command, "Lookup", lambda key: lib.sources)
    monkeypatch.setattr(command, "ClamAV", lambda folder: None)
    uid = send([(clips["movie"], {"part": "movie"})])
    args = ["run", "--config", str(config), "--clamav", str(tmp_path / "av"), "--quiet", "00:00-23:59", "--once"]
    assert command.main(args) == 0 and now(uid)[0] == "ready"  # (the site's own folder can't be written in)
    assert command.main([*args, "--library", str(lib.root)]) == 0 and now(uid)[0] == "added"
    with open(tmp_path / "list.db.importer", "a") as lock:
        command.fcntl.flock(lock, command.fcntl.LOCK_EX)
        assert command.main(args) == 1
    assert command.main(["soundtracks", "--config", str(config), "Nothing (1999)"]) == 2
    assert "no movie called Nothing (1999)" in capsys.readouterr().err
    with pytest.raises(SystemExit):
        command.main(["run", "--config", str(config)])


def test_a_new_version_takes_over(lib, monkeypatch):
    """Whatever keeps it running starts the new one; nothing is cut off for it."""
    versions = iter([1, 1, 1, 2])
    monkeypatch.setattr(importer, "code", lambda: next(versions))
    monkeypatch.setattr(importer, "beat", lambda: None)
    monkeypatch.setattr(importer.time, "sleep", lambda secs: None)
    monkeypatch.setattr(importer, "step", lambda: False)
    importer.run()
    assert next(versions, None) is None


def test_viruses(tmp_path, monkeypatch):
    """What it asks ClamAV, with programs that stand in for it."""
    for name, does in {"freshclam": "echo fetched >> %s/log; [ ! -e %s/offline ]" % (tmp_path, tmp_path),
                       "clamscan": "cat > %s/seen; if grep -q basket %s/seen; then echo 'stdin: Basket.A FOUND'; exit 1; fi; "
                                   "if grep -q broken %s/seen; then echo 'no database'; exit 2; fi" % ((tmp_path,) * 3)}.items():
        (tmp_path / "bin").mkdir(exist_ok=True)
        (tmp_path / "bin" / name).write_text(f"#!/bin/sh\n{does}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path / "bin"), prepend=os.pathsep)
    monkeypatch.setattr(checks, "WHOLE", 100)
    monkeypatch.setattr(checks, "PART", 60)
    av, f, log = checks.ClamAV(tmp_path / "av"), tmp_path / "f", tmp_path / "log"
    f.write_bytes(b"x" * 100)
    assert av.scan(f) is None and (tmp_path / "seen").stat().st_size == 100
    f.write_bytes(b"x" * 101)
    assert av.scan(f) is None and (tmp_path / "seen").stat().st_size == 60
    assert log.read_text() == "fetched\n"
    f.write_bytes(b"a basket")
    assert av.scan(f) == "Basket.A"
    f.write_bytes(b"broken")
    with pytest.raises(RuntimeError, match="no database"):
        av.scan(f)
    # Without a connection yesterday's definitions will do, but not last month's.
    (tmp_path / "offline").touch()
    f.write_bytes(b"x")
    fetched = tmp_path / "av" / "fetched"
    os.utime(fetched, (time.time() - 2 * 86400,) * 2)
    assert av.scan(f) is None and log.read_text() == "fetched\n" * 2
    os.utime(fetched, (time.time() - 30 * 86400,) * 2)
    with pytest.raises(RuntimeError, match="no definitions"):
        av.scan(f)
