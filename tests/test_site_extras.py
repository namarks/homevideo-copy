"""A movie's disc extras and chapters on the site: listed, named, pictured, played."""

import json
import shutil
import subprocess
import threading

import pytest
from http.server import ThreadingHTTPServer

from homevideo.site import extras
from homevideo.site.library import Library
from homevideo.site.media import MediaLibrary
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store

from test_site_media import FakeArr, _movie, _signed_in

needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="needs ffmpeg")
LISTED = [{"file": "Extra 01.mp4", "title": "Outtakes", "row": "bloopers", "seconds": 298.2,
           "video": "h264", "audio": "aac", "resolution": "1920x1080"},
          {"file": "Extra 02.mp4", "title": None, "row": "documentaries", "seconds": 2240,
           "video": "h264", "audio": "aac"},
          {"file": "Extra 03.mp4", "title": None, "row": "nonsense", "seconds": 60, "video": "h264"},
          {"file": "Gone.mp4", "title": "Not on disk"}]


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "library" / "Movies" / "Sintel" / "Extras"
    folder.mkdir(parents=True)
    (folder.parent / "Sintel.mp4").write_bytes(b"movie" * 100)
    for n in (1, 2, 3):
        (folder / f"Extra 0{n}.mp4").write_bytes(bytes([n]) * 100)
    (folder / "A trailer.mkv").write_bytes(b"t" * 50)
    (folder / ".hidden.mp4").write_bytes(b"h")
    (folder / "notes.txt").write_text("not a video")
    (folder / "extras.json").write_text(json.dumps({"v": 1, "extras": LISTED}))
    return folder


@pytest.fixture
def media(tmp_path, folder):
    radarr = FakeArr({"movie": [_movie(1, "Sintel", "Sintel.mp4"), _movie(2, "Big Buck", "b.mp4")]})
    return MediaLibrary(radarr, None, {"/media": tmp_path / "library"}, tmp_path / "art")


@pytest.fixture
def app(tmp_path, media):
    (tmp_path / "out").mkdir()
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_user("ruth", "Ruth", "testpassword")
    store.set_user("guest", "Guest", "testpassword")
    return App(Library(tmp_path / "out"), store, media=media, media_logins={"ben", "ruth"})


@pytest.fixture
def server(app):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _get(call, url):
    status, _, body = call(url)
    return status, json.loads(body)


def _movie_page(call, server):
    status, data = _get(call, f"{server}/api/media/movie/m1")
    assert status == 200
    return data


def test_a_movie_lists_its_extras_in_rows(server):
    call = _signed_in(server, "ruth")
    data = _movie_page(call, server)
    assert data["movie"]["id"] == "m1" and data["chapters"] == []
    assert [(x["title"], x["row"], x["named"]) for x in data["extras"]] == [
        ("Outtakes", "bloopers", True), ("Extra 1", "documentaries", False),
        ("Extra 2", "more", False), ("A trailer", "more", True)]
    assert data["extras"][0]["runtime"] == 298.2 and data["extras"][0]["file"]["playable"]
    assert not data["extras"][3]["file"]["playable"]  # an MKV says why
    assert "MKV" in data["extras"][3]["file"]["why_not"]
    assert not any(k.startswith("_") for x in data["extras"] for k in [*x, *x["file"]])
    assert _get(call, f"{server}/api/media/movie/m2")[1]["extras"] == []
    assert _get(call, f"{server}/api/media/movie/m9")[0] == 404
    assert _get(call, f"{server}/api/media/movie/{data['extras'][0]['id']}")[0] == 404
    # (the catalog old apps read is as it was)
    assert {m["id"] for m in _get(call, f"{server}/api/media")[1]["movies"]} == {"m1", "m2"}


def test_an_extra_plays_and_keeps_its_place(server):
    call = _signed_in(server, "ruth")
    first = _movie_page(call, server)["extras"][0]["id"]
    status, _, body = call(f"{server}/media/file/{first}", headers={"Range": "bytes=0-9"})
    assert status == 206 and body == b"\x01" * 10
    assert call(f"{server}/media/art/{first}/poster")[0] == 200
    assert call(f"{server}/api/progress", "POST",
                {"item": first, "position": 100, "duration": 298})[0] == 200
    assert _movie_page(call, server)["extras"][0]["progress"]["position"] == 100
    assert _get(call, f"{server}/api/media")[1]["continue"] == []
    assert call(f"{server}/api/media/{first}/download")[0] == 404
    assert call(f"{server}/media/file/x1-00000000")[0] == 404
    assert call(f"{server}/media/file/x9-00000000")[0] == 404


def test_admins_name_extras(server, media):
    admin, ruth = _signed_in(server), _signed_in(server, "ruth")
    url = f"{server}/api/media/extras"
    data = _get(admin, url)[1]
    assert data["to_name"] == 2 and [m["id"] for m in data["movies"]] == ["m1"]
    ids = [x["id"] for x in data["movies"][0]["extras"]]
    assert ruth(url)[0] == 403
    assert ruth(url, "POST", {"extras": [{"id": ids[1], "title": "Mine"}]})[0] == 403
    status, _, body = admin(url, "POST", {"extras": [
        {"id": ids[1], "title": "  The  making of ", "row": "documentaries"},
        {"id": ids[2], "title": "", "row": "deleted"}]})
    assert status == 200 and json.loads(body)["to_name"] == 1
    assert [(x["title"], x["row"]) for x in _movie_page(ruth, server)["extras"]] == [
        ("Outtakes", "bloopers"), ("Extra 2", "deleted"),
        ("The making of", "documentaries"), ("A trailer", "more")]
    # An emptied name goes back to what the disc's listing says.
    admin(url, "POST", {"extras": [{"id": ids[1], "title": ""}]})
    assert "Extra 1" in [x["title"] for x in _movie_page(ruth, server)["extras"]]


@pytest.mark.parametrize("rows", [
    None, [], ["x"], [{"id": "m1", "title": "Not an extra"}], [{"id": "x1-00000000", "title": "?"}],
    [{"title": 5}], [{"row": "nonsense"}], [{"title": "n" * 501}]])
def test_a_wrong_name_changes_nothing(server, app, rows):
    admin = _signed_in(server)
    first, second = [x["id"] for x in _movie_page(admin, server)["extras"][:2]]
    if rows and isinstance(rows[0], dict):
        rows = [{"id": first, "title": "Fine"}, {"id": second, **rows[0]}]
    assert admin(f"{server}/api/media/extras", "POST", {"extras": rows})[0] == 400
    assert app.store.extra_names() == {}


def test_extras_follow_their_movie(server, app):
    ruth = _signed_in(server, "ruth")
    first = _movie_page(ruth, server)["extras"][0]["id"]
    guest = _signed_in(server, "guest")  # (no movies at all)
    for path in ("api/media/movie/m1", f"media/file/{first}", f"media/still/{first}/0"):
        assert guest(f"{server}/{path}")[0] == 404
    call = _signed_in(server)
    assert call(f"{server}/api/visibility", "POST",
                {"items": ["media:m1"], "level": "private"})[0] == 200
    for path in ("api/media/movie/m1", f"media/file/{first}", f"media/still/{first}/0",
                 f"media/art/{first}/poster"):
        assert ruth(f"{server}/{path}")[0] == 404, path


def test_one_extra_can_be_hidden(server):
    ruth, call = _signed_in(server, "ruth"), _signed_in(server)
    first = _movie_page(ruth, server)["extras"][0]["id"]
    assert call(f"{server}/api/visibility", "POST",
                {"items": [f"media:{first}"], "level": "private"})[0] == 200
    assert [x["title"] for x in _movie_page(ruth, server)["extras"]] == ["Extra 1", "Extra 2", "A trailer"]
    assert len(_movie_page(call, server)["extras"]) == 4
    assert ruth(f"{server}/media/file/{first}")[0] == 404


def test_a_folder_is_read_once_a_minute(media, folder, monkeypatch):
    media.refresh()
    assert len(media.extras_of("m1")) == 4
    (folder / "New one.mp4").write_bytes(b"n")
    assert len(media.extras_of("m1")) == 4
    monkeypatch.setattr(extras, "MAX_AGE", -1.0)
    assert len(media.extras_of("m1")) == 5


@pytest.mark.parametrize("listing", ["", "[]", '{"extras": 3}', '{"extras": [1, {"file": 2}]}'])
def test_a_broken_listing_leaves_the_file_names(media, folder, listing):
    (folder / "extras.json").write_text(listing)
    assert [x["title"] for x in media.extras_of("m1")] == \
        ["A trailer", "Extra 01", "Extra 02", "Extra 03"]


def test_chapter_names_that_only_count_are_dropped():
    for name in ("Chapter 04", "chapter 1", "12", "", "Kapitel 3", "Scene 2"):
        assert extras.COUNTED.match(name), name
    for name in ("The Letter", "Chapter 3: Home", "2 Fast"):
        assert not extras.COUNTED.match(name), name


@needs_ffmpeg
def test_chapters_and_pictures(tmp_path, folder, server, media):
    marks = tmp_path / "marks.txt"
    marks.write_text(";FFMETADATA1\n" + "".join(
        f"[CHAPTER]\nTIMEBASE=1/1000\nSTART={s}\nEND={e}\ntitle={t}\n"
        for s, e, t in ((0, 2000, "Chapter 01"), (2000, 4000, "The Letter"))))
    movie = folder.parent / "Sintel.mp4"
    source = ["-f", "lavfi", "-i", "testsrc=size=320x180:rate=10:duration=4"]
    subprocess.run(["ffmpeg", "-v", "error", "-y", *source, "-i", str(marks), "-map_metadata", "1",
                    "-pix_fmt", "yuv420p", str(movie)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", *source, "-pix_fmt", "yuv420p",
                    str(folder / "Extra 01.mp4")], check=True)
    call = _signed_in(server, "ruth")
    data = _movie_page(call, server)
    assert [(c["n"], c["title"], c["start"]) for c in data["chapters"]] == \
        [(0, None, 0.0), (1, "The Letter", 2.0)]
    first, second = (x["id"] for x in data["extras"][:2])
    for path in ("m1/0", "m1/1", f"{first}/0"):
        status, headers, body = call(f"{server}/media/still/{path}")
        assert status == 200 and body[:2] == b"\xff\xd8", path
        assert headers["Content-Type"] == "image/jpeg"
    for path in ("m1/2", "m1/-1", "m1/x", f"{first}/1", "m2/0", "nope/0"):
        assert call(f"{server}/media/still/{path}")[0] == 404, path
    # One that can't be made isn't tried again at once, and leaves nothing behind.
    assert call(f"{server}/media/still/{second}/0")[0] == 404
    assert media.disc._failed and not media.disc._making
    assert len(list((tmp_path / "art" / "stills").iterdir())) == 3
