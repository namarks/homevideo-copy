"""Light versions of movies, sent as an adaptive stream."""

import json
import os
import re
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from types import SimpleNamespace

import pytest

from homevideo.site.downloads import Downloads
from homevideo.site.library import Library
from homevideo.site.media import MediaLibrary
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store
from homevideo.site.streams import (LISTING, VERSIONS, StreamError, Streams, _named, _track_lines,
                                    make_all, stream_command, tracks, versions)

from test_site_media import FakeArr, _movie, _signed_in, _show

needs_x265 = pytest.mark.skipif(
    not shutil.which("ffmpeg") or "libx265" not in subprocess.run(
        ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True).stdout,
    reason="needs ffmpeg with libx265")


def _sound(index, language=None, codec="eac3", title=None, default=0):
    tags = {k: v for k, v in (("language", language), ("title", title)) if v}
    return {"index": index, "codec_type": "audio", "codec_name": codec, "channels": 6,
            "tags": tags, "disposition": {"default": default}}


def _info(*others, width=1920, transfer=None, start="0.000000"):
    return {"streams": [{"index": 0, "codec_type": "video", "codec_name": "h264", "width": width,
                         "height": 1080, "color_transfer": transfer, "start_time": start}, *others],
            "format": {"duration": "600.0", "size": "2000000000", "start_time": "0.000000"}}


def test_soundtracks_have_names_no_two_alike():
    got = tracks(_info(_sound(1, "eng"), _sound(2, "eng", default=1), _sound(3, "fre"),
                       _sound(4), _sound(5, "eng", title='The "director"\n speaks')))["audio"]
    assert [a["name"] for a in got] == ["English", "English (2)", "French", "Soundtrack 4",
                                        "The director speaks"]
    assert [a["language"] for a in got] == ["en", "en", "fr", None, "en"]
    assert [a["default"] for a in got] == [False, True, False, False, False]
    assert tracks(_info(_sound(1, "eng"), _sound(2, "fre")))["audio"][0]["default"]


def test_a_film_never_starts_with_a_commentary():
    def main(*sound):
        return [a["index"] for a in tracks(_info(*sound))["audio"] if a["default"]]
    said = _sound(1, "eng", title="Commentary by the star", default=1)
    assert main(said, _sound(2, "fre")) == [2]
    marked = _sound(1, "eng", default=1)
    marked["disposition"]["comment"] = 1
    assert main(marked, _sound(2, "eng"), _sound(3, "fre", default=1)) == [3]
    assert main(said) == [1]  # there is nothing else


def test_a_kept_disc_soundtrack_is_left_out_beside_its_copy():
    pair = tracks(_info(_sound(1, "eng"), _sound(2, "eng", "dts"), _sound(3, "ita", "dts")))["audio"]
    assert [a["index"] for a in pair] == [1, 3]  # the Italian one has no copy: kept


def test_picture_subtitles_are_left_out_and_none_shows_by_itself():
    words = tracks(_info(
        {"index": 1, "codec_type": "subtitle", "codec_name": "mov_text",
         "tags": {"language": "eng", "handler_name": "SubtitleHandler"}, "disposition": {"default": 1}},
        {"index": 2, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle"}))["subtitles"]
    assert words == [{"index": 1, "name": "English", "language": "en", "default": False,
                      "forced": False}]


def test_subtitles_named_as_forced_are():
    names = ["English", "English (forced)", "French (signs)", "French (Signs and songs)",
             "Spanish (non-forced)", "Signs of life"]
    words = tracks(_info(*({"index": n, "codec_type": "subtitle", "codec_name": "mov_text",
                            "tags": {"handler_name": name}} for n, name in enumerate(names, 1))))["subtitles"]
    assert [w["forced"] for w in words] == [False, True, True, True, False, False]
    assert ["FORCED=YES" in line for line in _track_lines([], words)] == [w["forced"] for w in words]


def test_versions_follow_the_original(monkeypatch):
    assert list(versions(tracks(_info(width=3840)))) == ["v1080", "v720", "c720"]
    assert list(versions(tracks(_info(width=1280)))) == ["v720", "c720"]
    assert list(versions(tracks(_info(width=1024)))) == ["c720"]  # a DVD's size
    assert list(versions(tracks(_info(width=720)))) == ["c720"]
    assert list(versions(tracks(_info(width=720, transfer="smpte2084")), None)) == ["v720"]
    hdr = tracks(_info(width=3840, transfer="smpte2084"))
    monkeypatch.setattr("homevideo.site.streams.hdr_steps", lambda *a: None)
    assert list(versions(hdr, "ffmpeg")) == ["v1080", "v720"]  # no way to plain colours
    monkeypatch.setattr("homevideo.site.streams.hdr_steps", lambda *a: ("tonemapped", "zscale"))
    assert list(versions(hdr, "ffmpeg")) == ["v1080", "v720", "c720"]


def test_hdr_stays_hdr_only_in_hevc(monkeypatch, tmp_path):
    monkeypatch.setattr("homevideo.site.streams.hdr_steps", lambda *a: ("tonemapped", "zscale"))
    cmd = stream_command("ffmpeg", tmp_path / "a.mp4", tmp_path,
                         tracks(_info(width=3840, transfer="smpte2084")))
    graph = cmd[cmd.index("-filter_complex") + 1].split(";")
    assert [g.startswith(("[ic720]tonemapped", "[iframes]tonemapped")) for g in graph] == \
        [False, False, False, True, True]
    assert cmd.count("smpte2084") == 2
    assert cmd.count("-color_trc") == 4 and cmd.count("bt709") == 6  # c720 and frames


@pytest.mark.parametrize("shape, width, square", [
    (None, 720, True), ("0:1", 720, True), ("1:1", 720, True), ("1035:1036", 720, True),
    ("8:9", 640, False), ("32:27", 853, False)])
def test_pixels_that_are_not_square(shape, width, square):
    info = _info(width=720)
    if shape:
        info["streams"][0]["sample_aspect_ratio"] = shape
    video = tracks(info)["video"]
    assert (video["width"], video["square"]) == (width, square)


def test_unreadable_film_says_so():
    for info in ({}, {"streams": [_sound(0)], "format": {"duration": "5"}}):
        with pytest.raises(StreamError, match="can't be read"):
            tracks(info)


# ---- a real, small one ---------------------------------------------------------

@pytest.fixture(scope="module")
def film(tmp_path_factory):
    """Ten seconds of 1440x1080 with two soundtracks and subtitles."""
    root = tmp_path_factory.mktemp("film")
    (root / "w.srt").write_text("1\n00:00:01,000 --> 00:00:03,000\nGood evening\n")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1440x1080:r=24000/1001:d=10",
         "-f", "lavfi", "-i", "sine=440:d=10", "-f", "lavfi", "-i", "sine=660:d=10",
         "-i", str(root / "w.srt"), "-map", "0", "-map", "1", "-map", "2", "-map", "3",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "ac3",
         "-c:s", "mov_text", "-metadata:s:a:0", "language=eng", "-metadata:s:a:1", "language=fre",
         "-metadata:s:s:0", "language=eng", str(root / "film.mp4")], check=True)
    return root / "film.mp4"


@pytest.fixture
def quick(monkeypatch):
    """The same tracks from a fast encoder."""
    real = subprocess.Popen
    monkeypatch.setattr("homevideo.site.streams.subprocess.Popen", lambda cmd, **kw: real(
        ["superfast" if w == "slow" else w for w in cmd], **kw))


@pytest.fixture
def cinema(tmp_path, film):
    root = tmp_path / "library" / "Movies"
    for name in ("Harbour", "Lantern"):
        (root / name).mkdir(parents=True)
        shutil.copy(film, root / name / "a.mp4")
    radarr = FakeArr({"movie": [_movie(1, "Harbour", "a.mp4"), _movie(2, "Lantern", "a.mp4")]})
    media = MediaLibrary(radarr, None, {"/media": tmp_path / "library"})
    media.streams = Streams(tmp_path / "streams", min_free=0)
    return media


@pytest.fixture
def server(tmp_path, cinema):
    (tmp_path / "out").mkdir()
    store = Store(tmp_path / "site.db")
    for name in ("ben", "guest"):
        store.set_user(name, name.title(), "testpassword")
    app = App(Library(tmp_path / "out"), store, media=cinema, media_logins={"ben"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@needs_x265
def test_a_movie_is_streamed(cinema, server, quick):
    call, guest = _signed_in(server), _signed_in(server, "guest")
    none = json.loads(call(f"{server}/api/media/m1/stream")[2])
    assert none["state"] == "none" and none["original"]["src"] == "/media/file/m1"

    said = []
    assert make_all(cinema, cinema.streams, ["m1"], say=said.append)["made"] == 1, said
    data = json.loads(call(f"{server}/api/media/m1/stream")[2])
    assert data["state"] == "ready" and not data["hdr"]
    assert [q["quality"] for q in data["qualities"]] == ["1080", "720"]
    assert [a["name"] for a in data["audio"]] == ["English", "French"]
    assert json.loads(call(f"{server}/api/media/movie/m1")[2])["stream"] == data

    status, headers, body = call(f"{server}{data['src']}")
    master = body.decode()
    assert status == 200 and headers["Content-Type"] == "application/vnd.apple.mpegurl"
    assert re.findall(r"RESOLUTION=(\d+x\d+)", master) == ["1440x1080", "1280x960", "320x240"]
    # Only the film's own sound may start by itself, whatever the viewer's language.
    assert re.findall(r'NAME="(\w+)",.*?(DEFAULT=\w+,AUTOSELECT=\w+)', master) == [
        ("English", "DEFAULT=YES,AUTOSELECT=YES"), ("French", "DEFAULT=NO,AUTOSELECT=NO"),
        ("English", "DEFAULT=NO,AUTOSELECT=YES")]
    assert master.count('CODECS="hvc1.2.4.L') == 2 and "avc1" in master.split("I-FRAME-STREAM")[1]
    alone = call(f"{server}{data['qualities'][1]['src']}")[2].decode()
    assert "v720.m3u8" in alone and "v1080.m3u8" not in alone
    assert "c720.m3u8" in call(f"{server}{data['compatible_src']}")[2].decode()

    at = data["src"].rsplit("/", 1)[0]
    cuts = {}
    for name in re.findall(r'^(v\d+\.m3u8)$|URI="(\S+?\.m3u8)"', master, re.M):
        name = "".join(name)
        text = call(f"{server}{at}/{name}")[2].decode()
        assert text.rstrip().endswith("#EXT-X-ENDLIST")
        if name[0] == "v":
            cuts[name] = re.findall(r"#EXTINF:([\d.]+)", text)
            length, start = re.search(r"BYTERANGE:(\d+)@(\d+)", text).groups()
            piece = call(f"{server}{at}/{name[:-4]}mp4",
                         headers={"Range": f"bytes={start}-{int(start) + int(length) - 1}"})
            assert piece[0] == 206 and b"moof" in piece[2][:200]
    assert cuts["v1080.m3u8"] == cuts["v720.m3u8"] and len(cuts["v720.m3u8"]) == 2
    assert "#EXT-X-I-FRAMES-ONLY" in call(f"{server}{at}/frames.m3u8")[2].decode()
    words = call(f"{server}{at}/s0.vtt")
    assert words[1]["Content-Type"].startswith("text/vtt")
    assert b"LOCAL:00:00:00.000" in words[2] and b"Good evening" in words[2]

    # Nothing else in the folder, and nothing for a login without movies.
    for name in (LISTING, "..%2Fx", "v480.mp4", "nothing.m3u8"):
        assert call(f"{server}{at}/{name}")[0] == 404
    assert guest(f"{server}/api/media/m1/stream")[0] == 404
    assert guest(f"{server}{data['src']}")[0] == 404


@needs_x265
def test_every_track_starts_with_the_picture(cinema, quick):
    """No edit list, first picture and first sound at 0: a player that follows edit
    lists and one that doesn't show the same."""
    with cinema.streams.alone():
        cinema.refresh()
        cinema.streams.make(cinema.item("m1"))
    folder = cinema.streams.folder(cinema.item("m1"))
    for track in folder.glob("*.mp4"):
        head = track.read_bytes()
        assert b"edts" not in head[:head.find(b"moof")]
        at = head.find(b"tfdt") + 8
        assert int.from_bytes(head[at:at + 8], "big") == 0
        if track.name[0] in "vc":  # (the first picture's own offset is none)
            trun = head.find(b"trun")
            flags = int.from_bytes(head[trun + 5:trun + 8], "big")
            assert head[trun + 4] == 1 and flags & 0x800
            offset = trun + 12 + 4 * sum(bool(flags & bit) for bit in (1, 4, 0x100, 0x200, 0x400))
            assert head[offset:offset + 4] == bytes(4)


@needs_x265
def test_a_download_is_put_together_from_the_stream(cinema, quick, tmp_path):
    cinema.refresh()
    item = cinema.item("m1")
    copies = Downloads(tmp_path, min_free=0, streams=cinema.streams)
    copy = copies.copy_path(item, "720")
    assert copies.light_version(copy) is None  # no stream yet: made from the original
    folder = cinema.streams.folder(item)
    left = folder.with_name(folder.name + ".part")  # by a job that was stopped
    left.mkdir(parents=True)
    (left / "v1080.mp4").write_bytes(b"half")
    with cinema.streams.alone():
        cinema.streams.make(item)
    assert copies.light_version(copy) == ([folder / "v720.mp4", folder / "a0.mp4"], "eng")
    parts = sum(f.stat().st_size for f in copies.light_version(copy)[0])
    assert copies._size(item, "720") == parts

    assert copies.make("m1/720", item["file"]["_path"], copy) is None
    assert abs(copy.stat().st_size - parts) < 0.1 * parts
    shown = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(copy)],
        capture_output=True, text=True).stdout)["streams"]
    assert [(s["codec_name"], s["codec_tag_string"]) for s in shown] == [("hevc", "hvc1"), ("aac", "mp4a")]
    assert shown[0]["width"] == 1280 and shown[1]["tags"]["language"] == "eng"
    assert all(abs(float(s["start_time"])) < 0.001 and abs(float(s["duration"]) - 10) < 0.1 for s in shown)


@needs_x265
def test_soundtracks_can_be_named(cinema, quick):
    cinema.refresh()
    item, streams = cinema.item("m1"), cinema.streams
    with pytest.raises(StreamError, match="no stream"):
        streams.name_soundtracks(item, ["English"])
    with streams.alone():
        streams.make(item)
    for names, why in ((["One"], "2 soundtracks, not 1"), (["Same", "Same"], "of its own"),
                       (["One", ' "" '], "of its own")):
        with pytest.raises(StreamError, match=why):
            streams.name_soundtracks(item, names)
    assert streams.name_soundtracks(item, ["English", 'Commentary, by a "critic"']) == ["English", "French"]
    assert [a["name"] for a in streams.describe(item)[1]["audio"]] == ["English", "Commentary, by a critic"]
    for name in ("master", "compatible", "only-1080", "only-720"):
        text = (streams.folder(item) / f"{name}.m3u8").read_text()
        assert re.findall(r'TYPE=AUDIO.*NAME="([^"]*)".*URI="(\w+)', text) == \
            [("English", "a0"), ("Commentary, by a critic", "a1")]
        assert re.findall(r'TYPE=SUBTITLES.*NAME="([^"]*)"', text) == ["English"]

    # A stream made before some change to these lines gets them as they are now.
    master = streams.folder(item) / "master.m3u8"
    new = master.read_text()
    master.write_text(new.replace("AUTOSELECT=NO", "AUTOSELECT=YES"))
    streams.name_soundtracks(item, ["English", "Commentary, by a critic"])
    assert master.read_text() == new


def test_two_tracks_in_one_language_say_which_part_of_the_world():
    def track(language, name):
        return {"language": language, "name": name, "default": False, "forced": False}
    rows = [track("es", "Spanish (Spain)"), track("es", "Spanish (Latin America)"), track("es", "Spanish"),
            track("pt", "Brazilian Portuguese"), track("fr", "Canadian French"),
            track("en", "Commentary on Spain"), track(None, "Soundtrack 7")]
    lines = _track_lines(rows, rows[:2])
    assert [re.findall(r'LANGUAGE="(.*?)"', line) for line in lines] == [
        ["es-ES"], ["es-419"], ["es"], ["pt-BR"], ["fr-CA"], ["en"], [], ["es-ES"], ["es-419"]]


def test_soundtracks_are_not_named_after_the_original_speakers():
    names = ["English 5.1", "Français DTS-HD 5.1", "Español (7.1)", "Commentary by A 2.0", "Take 5.1 again", "5.1"]
    rows = _named([{"index": n, "tags": {"language": "eng", "handler_name": name}, "disposition": {}}
                   for n, name in enumerate(names)], "Soundtrack")
    assert [r["name"] for r in rows] == ["English", "Français", "Español", "Commentary by A", "Take 5.1 again",
                                         "English (2)"]


def test_subtitles_of_one_language_can_be_told_apart():
    def words(name, language="spa", **marks):
        return {"index": 0, "tags": {"language": language, "handler_name": name}, "disposition": marks}
    rows = _named([words("SubtitleHandler", "eng", hearing_impaired=1), words("English", "eng"),
                   words("Español"), words("Español (forced)", forced=1),
                   words("Español (director's commentary)"), words("Español (otro)"),
                   words("Français SDH", "fra")], "Subtitles")
    lines = _track_lines([], rows)
    assert rows[0]["name"] == "English SDH"
    # One per language by itself; the others by name, or as the ones for the hard of hearing.
    assert ["AUTOSELECT=YES" in line for line in lines] == [False, True, True, True, False, False, True]
    assert [re.findall(r'LANGUAGE="(.*?)"', line) for line in lines] == [
        ["en"], ["en"], ["es"], ["es"], [], [], ["fr"]]
    assert ["FORCED=YES" in line for line in lines] == [False, False, False, True, False, False, False]
    assert ["describes-music-and-sound" in line for line in lines] == [True] + [False] * 5 + [True]


@needs_x265
def test_only_missing_streams_are_made_and_gone_ones_go(cinema, quick):
    say = lambda line: None
    night = lambda: __import__("time").struct_time((2026, 12, 22, 23, 0, 0, 1, 356, 0))
    assert make_all(cinema, cinema.streams, window="09:00-19:00", say=say, clock=night)["left"] == 2
    (cinema.streams.root / "m1-0123456789ab.part").mkdir()  # cut short last time
    (cinema.streams.root / "m9-0123456789ab").mkdir()  # no longer in the library
    (cinema.streams.root / "x9-0123abcd-0123456789ab").mkdir()  # an extra of it
    (cinema.streams.root / "x1-0123abcd-0123456789ab").mkdir()  # an extra of one that is
    (cinema.streams.root / "notes").mkdir()  # not ours
    assert make_all(cinema, cinema.streams, say=say)["made"] == 2
    names = sorted(p.name.split("-")[0] for p in cinema.streams.root.iterdir() if p.is_dir())
    assert names == ["m1", "m2", "notes", "x1"]
    assert make_all(cinema, cinema.streams, say=say) == {"made": 0, "ready": 2, "failed": 0, "left": 0}

    # A replaced file gets a new stream; the old one goes once that is made.
    item = cinema.item("m1")
    before = cinema.streams.folder(item)
    os.utime(item["file"]["_path"], (1, 1))
    assert cinema.streams.describe(item) is None and before.is_dir()
    assert make_all(cinema, cinema.streams, say=say)["made"] == 1
    assert not before.exists() and cinema.streams.describe(item)

    # The same for the second episode of one file, whose stream is the first's.
    old = cinema.streams.root / "e2-0123456789ab"
    old.mkdir()
    with cinema.streams.alone():
        cinema.streams.make({**item, "id": "e3", "kind": "episode", "shares": "e2"})
    assert not old.exists() and [p.name[:3] for p in cinema.streams.root.glob("e*")] == ["e2-"]


@needs_x265
def test_extras_get_streams_after_the_movies(cinema, server, quick, film):
    folder = cinema.local_path("/media/Movies/Harbour/Extras")
    folder.mkdir()
    for name in ("Outtakes.mp4", "Trailer.mp4"):
        shutil.copy(film, folder / name)
    said = []
    assert make_all(cinema, cinema.streams, say=said.append)["made"] == 4, said
    assert [line.split("making ")[1] for line in said if "making" in line][2:] == ["Outtakes", "Trailer"]
    page = json.loads(_signed_in(server)(f"{server}/api/media/movie/m1")[2])
    for extra in page["extras"]:
        assert extra["stream"]["state"] == "ready"
        assert extra["stream"]["src"].startswith(f"/media/stream/{extra['id']}/")
        assert extra["stream"]["src"] != page["stream"]["src"]

    # One that is gone goes, but not when none can be seen.
    def kept():
        return sum(p.name.startswith("x") for p in cinema.streams.root.iterdir() if p.is_dir())
    (folder / "Trailer.mp4").unlink()
    cinema.disc._lists.clear()
    make_all(cinema, cinema.streams, say=said.append)
    assert kept() == 1
    folder.rename(folder.with_name("Away"))
    cinema.disc._lists.clear()
    make_all(cinema, cinema.streams, say=said.append)
    assert kept() == 1


@needs_x265
def test_an_old_extra_comes_out_in_whole_frames_of_square_pixels(cinema, quick):
    path = cinema.local_path("/media/Movies/Harbour/a.mp4")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=60000/1001:d=8",
         "-f", "lavfi", "-i", "sine=440:d=8", "-vf", "interlace,setsar=8/9", "-flags", "+ildct+ilme",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "ac3", str(path)], check=True)
    cinema.refresh()
    with cinema.streams.alone():
        listing = cinema.streams.make(cinema.item("m1"))
    assert [(q["quality"], q["width"], q["height"]) for q in listing["qualities"]] == [("720", 640, 480)]
    assert listing["compatible"] == listing["qualities"]
    made = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-count_packets",
         str(cinema.streams.folder(cinema.item("m1")) / "c720.mp4")], capture_output=True, text=True).stdout)
    picture = made["streams"][0]
    assert picture.get("sample_aspect_ratio", "1:1") == "1:1" and picture["field_order"] == "progressive"
    assert abs(int(picture["nb_read_packets"]) - 8 * 30) <= 2


@needs_x265
def test_a_dvd_has_one_picture_in_h264_that_every_player_gets(cinema, quick, server, tmp_path):
    path = cinema.local_path("/media/Movies/Harbour/a.mp4")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=24000/1001:d=8",
         "-f", "lavfi", "-i", "sine=440:d=8", "-vf", "setsar=32/27", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "ac3", "-metadata:s:a:0", "language=eng", str(path)], check=True)
    cinema.refresh(force=True)
    item = cinema.item("m1")
    with cinema.streams.alone():
        cinema.streams.make(item)
    folder = cinema.streams.folder(item)
    assert {f.name for f in folder.glob("*.mp4")} == {"c720.mp4", "a0.mp4", "frames.mp4"}

    call = _signed_in(server)
    data = json.loads(call(f"{server}/api/media/m1/stream")[2])
    assert [q["label"] for q in data["qualities"]] == ["Smaller (480p)"]
    assert data["qualities"][0]["codecs"].startswith("avc1.")
    for src in (data["src"], data["compatible_src"], data["qualities"][0]["src"]):
        status, _, text = call(server + src)
        assert status == 200 and re.findall(r"^\w+\.m3u8$", text.decode(), re.M) == ["c720.m3u8"]

    # A phone's copy is put together from it too.
    copies = Downloads(tmp_path / "copies", min_free=0, streams=cinema.streams)
    copy = copies.copy_path(item, "720")
    assert copies.light_version(copy) == ([folder / "c720.mp4", folder / "a0.mp4"], "eng")
    assert copies.make("m1/720", item["file"]["_path"], copy) is None
    shown = json.loads(subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(copy)],
        capture_output=True, text=True).stdout)["streams"]
    assert [(s["codec_name"], s["codec_tag_string"]) for s in shown] == [("h264", "avc1"), ("aac", "mp4a")]


def test_a_new_movie_goes_before_the_extras_still_waiting(cinema, monkeypatch):
    folder = cinema.local_path("/media/Movies/Harbour/Extras")
    folder.mkdir()
    for n in (1, 2):
        (folder / f"{n}.mp4").write_bytes(b"x" * n)
    movies = cinema.radarr.responses["movie"]
    late = movies.pop()
    made = []

    def make(self, item, progress=None):
        made.append(item["title"])
        if item["title"] == "1":
            movies.append(late)
            raise StreamError("a bad one is not tried again")
        out = self.folder(item)
        out.mkdir()
        (out / LISTING).write_text('{"secs": 1, "bytes": 1}')
        return {"secs": 1, "bytes": 1}
    monkeypatch.setattr(Streams, "make", make)
    counts = make_all(cinema, cinema.streams, say=lambda line: None)
    assert made == ["Harbour", "1", "Lantern", "2"]
    assert counts == {"made": 3, "ready": 0, "failed": 1, "left": 0}


def test_what_takes_minutes_goes_before_what_takes_hours(cinema, monkeypatch):
    cinema.sonarr = FakeArr({"series": [{"id": 7, "title": "Old", "images": []}], **_show(7, "Old", [(1, 1, 1, 10)])})
    cinema.sonarr.responses["episodefile?seriesId=7"][0]["mediaInfo"]["resolution"] = "720x480"
    folder = cinema.local_path("/media/TV/Old")
    folder.mkdir(parents=True)
    (folder / "10.mp4").write_bytes(b"x")
    movies = cinema.radarr.responses["movie"]
    movies[0]["movieFile"]["dateAdded"] = "2026-12-20T10:00:00Z"  # a DVD, and a newer Blu-ray
    movies[0]["movieFile"]["mediaInfo"]["resolution"] = "720x480"
    made = []

    def make(self, item, progress=None):
        made.append(item["title"])
        raise StreamError("not today")
    monkeypatch.setattr(Streams, "make", make)
    movies[1]["movieFile"]["dateAdded"] = "2026-12-25T10:00:00Z"
    make_all(cinema, cinema.streams, say=lambda line: None)
    assert made == ["Harbour", "Old 1x1", "Lantern"]
    made.clear()
    make_all(cinema, cinema.streams, only=["m2", "m1"], say=lambda line: None)
    assert made == ["Lantern", "Harbour"]


@needs_x265
def test_a_replaced_original_stops_its_conversion(cinema, quick, monkeypatch):
    cinema.refresh()
    item, streams = cinema.item("m1"), cinema.streams
    monkeypatch.setattr("homevideo.site.streams.REPLACED_EVERY", 0)
    seen = []

    def progress(done):
        seen.append(done)
        with open(item["file"]["_path"], "ab") as f:
            f.write(b"more")
    with streams.alone(), pytest.raises(StreamError, match="replaced"):
        streams.make(item, progress)
    assert len(seen) == 1 and not list(streams.root.glob("m1-*"))  # not at its end


def test_episodes_get_streams_between_the_movies_and_the_extras(cinema, server, monkeypatch):
    shows = [{"id": 7, "title": "Old", "images": []}, {"id": 8, "title": "New", "images": []}]
    cinema.sonarr = FakeArr({"series": shows, **_show(7, "Old", [(1, 1, 1, 10)]),
                             **_show(8, "New", [(4, 2, 1, 40), (3, 1, 2, 20), (2, 1, 1, 20)])})
    for title, names in {"Old": [10], "New": [20, 40]}.items():
        folder = cinema.local_path(f"/media/TV/{title}")
        folder.mkdir(parents=True)
        for n in names:
            (folder / f"{n}.mp4").write_bytes(b"x" * n)
    folder = cinema.local_path("/media/Movies/Harbour/Extras")
    folder.mkdir()
    (folder / "Outtakes.mp4").write_bytes(b"x")
    made = []

    def make(self, item, progress=None):
        made.append(item["id"][0] + item["title"])
        out = self.folder(item)
        out.mkdir()
        (out / LISTING).write_text(json.dumps({"secs": 1, "bytes": 1, "qualities": [], "compatible": [],
                                               "hdr": False, "audio": [], "subtitles": []}))
        return {"secs": 1, "bytes": 1}
    monkeypatch.setattr(Streams, "make", make)
    said = []
    assert make_all(cinema, cinema.streams, say=said.append)["made"] == 6, said
    assert made[2:] == ["eNew 1x1", "eNew 2x1", "eOld 1x1", "xOuttakes"]

    # Both episodes of one file play its one stream, and each is asked for by itself.
    call = _signed_in(server)
    first, second = (json.loads(call(f"{server}/api/media/{e}/stream")[2]) for e in ("e2", "e3"))
    assert first["state"] == second["state"] == "ready"
    key = cinema.streams.folder(cinema.item("e2")).name
    (cinema.streams.root / key / "master.m3u8").write_text("#EXTM3U")
    assert all(call(server + s["src"])[0] == 200 for s in (first, second))
    assert second["original"]["src"] == "/media/file/e3"

    # A Sonarr or a Radarr that answers with nothing takes no streams with it.
    def kept():
        return sorted(p.name[0] for p in cinema.streams.root.iterdir())
    everything = kept()
    cinema.sonarr.responses["series"] = []
    make_all(cinema, cinema.streams, say=said.append)
    cinema.sonarr.responses["series"], movies = shows, cinema.radarr.responses["movie"]
    cinema.radarr.responses["movie"] = []
    make_all(cinema, cinema.streams, say=said.append)
    assert kept() == everything == ["e", "e", "e", "m", "m", "x"]
    # One show that is gone does.
    cinema.radarr.responses["movie"] = movies
    cinema.sonarr.responses["series"] = shows[1:]
    make_all(cinema, cinema.streams, say=said.append)
    assert kept() == ["e", "e", "m", "m", "x"]


def test_one_bad_look_neither_skips_the_rest_nor_makes_one_again(cinema, monkeypatch):
    made, real = [], Streams.describe

    def make(self, item, progress=None):
        made.append(item["title"])
        out = self.folder(item)
        out.mkdir()
        (out / LISTING).write_text('{"secs": 1, "bytes": 1}')
        cinema.radarr.responses["movie"] = []  # Radarr answers, with nothing
        return {"secs": 1, "bytes": 1}
    monkeypatch.setattr(Streams, "make", make)
    assert make_all(cinema, cinema.streams, say=lambda line: None)["made"] == 2
    assert sorted(made) == ["Harbour", "Lantern"]

    # Ready ones the NAS doesn't show at the first look are looked at once more.
    cinema.radarr.responses["movie"] = [_movie(1, "Harbour", "a.mp4"), _movie(2, "Lantern", "a.mp4")]
    looks = []

    def describe(self, item):
        looks.append(item["id"])
        return None if len(looks) <= 2 else real(self, item)
    monkeypatch.setattr(Streams, "describe", describe)
    counts = make_all(cinema, cinema.streams, say=lambda line: None)
    assert counts == {"made": 0, "ready": 2, "failed": 0, "left": 0} and len(made) == 2


@needs_x265
def test_a_picture_that_ends_before_the_sound(cinema, quick):
    path = cinema.local_path("/media/Movies/Harbour/a.mp4")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=320x240:r=24:d=4",
         "-f", "lavfi", "-i", "sine=440:d=11", "-c:v", "libx264", "-preset", "ultrafast",
         "-pix_fmt", "yuv420p", "-c:a", "ac3", str(path)], check=True)
    cinema.refresh()
    with cinema.streams.alone():
        assert cinema.streams.make(cinema.item("m1"))["secs"] > 10


def test_an_empty_library_removes_nothing(cinema):
    (cinema.streams.root / "m1-0123456789ab").mkdir(parents=True)
    empty = SimpleNamespace(refresh=lambda force: None, movies={}, series={}, error=None)
    make_all(empty, cinema.streams, say=lambda line: None)
    assert (cinema.streams.root / "m1-0123456789ab").is_dir()


def test_radarr_down_removes_nothing(cinema):
    (cinema.streams.root / "m9-0123456789ab").mkdir(parents=True)
    cinema.refresh()
    cinema.radarr.responses = {}
    make_all(cinema, cinema.streams, window="00:00-00:00", say=lambda line: None)
    assert cinema.error and (cinema.streams.root / "m9-0123456789ab").is_dir()


def test_one_maker_at_a_time(tmp_path):
    with Streams(tmp_path).alone():
        with pytest.raises(StreamError, match="already"):
            with Streams(tmp_path).alone():
                pass


def test_a_bad_film_leaves_nothing_and_the_next_is_tried(cinema):
    for m in ("Harbour", "Lantern"):
        path = cinema.local_path(f"/media/Movies/{m}/a.mp4")
        path.write_bytes(b"not a film")
    said = []
    assert make_all(cinema, cinema.streams, say=said.append)["failed"] == 2
    assert not [p for p in cinema.streams.root.iterdir() if p.is_dir()]
    assert any("can't be read" in line for line in said)


def test_versions_never_ask_more_than_their_level():
    assert all(v["most"] <= 20000 for v in VERSIONS.values())
