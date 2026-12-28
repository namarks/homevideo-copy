"""Sending movies and TV to the library: the site's half (homevideo.site.uploads)."""

import hashlib
import io
import json
import os
from http.server import ThreadingHTTPServer
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from homevideo.site.library import Library
from homevideo.site.media import MediaLibrary
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store
from homevideo.site.uploads import Refused, Uploads, read_title

from test_site import _client
from test_site_media import FakeArr, _movie

PICNIC = {"id": 77, "title": "The Long Picnic", "year": 1950}
MOVIE = {"name": "The Long Picnic (1950).mkv", "size": 10, "part": "movie"}
EXTRA = {"name": "Extra 1.mkv", "size": 4, "part": "extra", "title": " Outtakes ", "row": "bloopers"}


def body(**more):
    return {"kind": "movie", "match": PICNIC, "name": "The Long Picnic (1950)",
            "source": "a browser", "files": [MOVIE, EXTRA], **more}


@pytest.fixture
def uploads(tmp_path):
    (tmp_path / "up").mkdir()
    return Uploads(tmp_path / "up", min_free=0)


def test_reading_a_title_from_a_name():
    assert read_title("The Long Picnic (1950)") == ("The Long Picnic", 1950)
    assert read_title("The.Long.Picnic.1950.mkv") == ("The Long Picnic", 1950)
    assert read_title("2001 A Space Picnic 1968.mkv") == ("2001 A Space Picnic", 1968)
    assert read_title("1917.mkv") == ("1917", None)
    assert read_title("Mr. Picnic.mkv") == ("Mr. Picnic", None)
    assert read_title("Picnic.Street.S01E02.The.Basket.mkv") == ("Picnic Street", None)
    assert read_title("Picnic Street - 1x02.mkv") == ("Picnic Street", None)


def test_a_file_arrives_in_pieces_and_is_handed_over(uploads):
    up = uploads.start(body(), "ben")
    assert up["stage"] == "sending" and up["have"] == 0 and up["size"] == 14
    assert "file" not in up["files"][0] and up["files"][1]["title"] == "Outtakes"
    assert uploads.add_piece(up["id"], 0, 0, b"01234", None) == 5
    with pytest.raises(Refused) as no:
        uploads.finish(up["id"])
    assert no.value.status == 409

    # The site starts again halfway through writing a piece: that piece doesn't count.
    folder = uploads.root / "sending" / up["id"]
    with open(folder / "files" / "01.mkv", "ab") as f:
        f.write(b"5x")
    with open(folder / "files" / "01.sums", "a") as f:
        f.write("5 abc")
    later = Uploads(uploads.root, min_free=0)
    assert later.start(body(), "ben")["id"] == up["id"]  # the same files: the same upload
    assert later.one(up["id"])["files"][0]["have"] == 5
    with pytest.raises(Refused) as no:
        later.add_piece(up["id"], 0, 0, b"01234", None)
    assert (no.value.status, no.value.more) == (409, {"have": 5})
    with pytest.raises(Refused) as no:
        later.add_piece(up["id"], 0, 5, b"56789", "0" * 64)
    assert no.value.status == 422
    with pytest.raises(Refused):
        later.add_piece(up["id"], 0, 5, b"567890", None)  # longer than it said
    later.add_piece(up["id"], 0, 5, b"56789", hashlib.sha256(b"56789").hexdigest())
    later.add_piece(up["id"], 1, 0, b"abcd", None)

    assert later.finish(up["id"])["stage"] == "ready"
    folder = uploads.root / "ready" / up["id"]
    assert (folder / "files" / "01.mkv").read_bytes() == b"0123456789"
    sums = [line.split() for line in (folder / "files" / "01.sums").read_text().splitlines()]
    assert sums == [["5", hashlib.sha256(b"01234").hexdigest()], ["5", hashlib.sha256(b"56789").hexdigest()]]
    told = json.loads((folder / "upload.json").read_text())
    assert told["match"] == PICNIC and told["by"] == "ben"
    assert [f["file"] for f in told["files"]] == ["01.mkv", "02.mkv"]
    assert later.finish(up["id"])["stage"] == "ready"  # (asked twice: the first answer got lost)
    with pytest.raises(Refused) as no:
        later.add_piece(up["id"], 0, 10, b"x", None)
    assert no.value.status == 410


def test_the_storage_fails_partway(uploads, monkeypatch):
    up = uploads.start(body(files=[MOVIE]), "ben")
    uploads.add_piece(up["id"], 0, 0, b"01234", None)
    folder = uploads.root / "sending" / up["id"]
    # The sums of a piece were half written when the share went away.
    real = open

    def fails(path, mode="r", **kw):
        if str(path).endswith(".sums"):
            with real(path, mode, **kw) as f:
                f.seek(0, 2)
                f.write(b"5 abc")
            raise OSError("gone")
        return real(path, mode, **kw)
    monkeypatch.setattr("builtins.open", fails)
    with pytest.raises(OSError):
        uploads.add_piece(up["id"], 0, 5, b"56789", None)
    monkeypatch.undo()
    # While it is away, a sender hears to wait, not that its upload is gone or empty.
    away = uploads.root.with_name("away")
    uploads.root.rename(away)
    for ask in (lambda: uploads.add_piece(up["id"], 0, 5, b"56789", None), lambda: uploads.finish(up["id"])):
        with pytest.raises(Refused) as no:
            ask()
        assert no.value.status == 503
    away.rename(uploads.root)
    note = (folder / "upload.json").read_text()
    (folder / "upload.json").write_text("")
    with pytest.raises(Refused) as no:
        uploads.finish(up["id"])
    assert no.value.status == 503
    (folder / "upload.json").write_text(note)

    assert uploads.add_piece(up["id"], 0, 5, b"56789", None) == 10
    assert uploads.finish(up["id"])["stage"] == "ready"
    sums = (uploads.root / "ready" / up["id"] / "files" / "01.sums").read_text().splitlines()
    assert [line.split()[0] for line in sums] == ["5", "5"]


def test_a_share_that_loses_a_line_of_the_sums(uploads):
    up = uploads.start(body(files=[MOVIE]), "ben")
    sums = uploads.root / "sending" / up["id"] / "files" / "01.sums"
    pieces = [b"01", b"23", b"45", b"67", b"89"]
    lines = [f"2 {hashlib.sha256(p).hexdigest()}\n" for p in pieces]
    for n, piece in enumerate(pieces):
        if n == 3:  # (an old copy of the file comes back: the next line keeps its own place)
            sums.write_text("".join(lines[:2]))
        uploads.add_piece(up["id"], 0, 2 * n, piece, None)
        if n == 3:
            assert sums.read_bytes()[-len(lines[3]):] == lines[3].encode() and sums.stat().st_size == 4 * len(lines[3])
    sums.write_text("".join(lines[:3] + lines[4:]))  # (and once more after the last)
    assert uploads.finish(up["id"])["stage"] == "ready"
    folder = uploads.root / "ready" / up["id"] / "files"
    assert (folder / "01.sums").read_text() == "".join(lines)
    assert sorted(p.name for p in folder.iterdir()) == ["01.mkv", "01.sums"]


def test_starting_again(uploads):
    up = uploads.start(body(files=[{**MOVIE, "modified": 5}, EXTRA]), "ben")
    uploads.add_piece(up["id"], 0, 0, b"01234", None)
    # The same files, called something else by now: carries on, with what was put right.
    again = uploads.start(body(files=[{**MOVIE, "modified": 5}, {**EXTRA, "title": "Gag reel"}]), "ben")
    assert again["id"] == up["id"] and again["files"][0]["have"] == 5
    assert again["files"][1]["title"] == "Gag reel"
    # Another file with that name and size is another upload.
    assert uploads.start(body(files=[{**MOVIE, "modified": 6}, EXTRA]), "ben")["id"] != up["id"]


def test_a_missing_share_is_never_made_up(uploads, monkeypatch):
    up = uploads.start(body(files=[MOVIE]), "ben")
    uploads.add_piece(up["id"], 0, 0, b"0123456789", None)
    monkeypatch.setattr(uploads, "_room", lambda size: shutil.rmtree(uploads.root))
    with pytest.raises(OSError):
        uploads.start(body(files=[EXTRA | {"size": 5}]), "ben")
    with pytest.raises(OSError):
        uploads._hand(uploads.root / "sending" / up["id"], "ready")
    assert not uploads.root.exists()


def test_a_share_shows_the_importers_renames_late(uploads, monkeypatch):
    up = uploads.start(body(files=[MOVIE]), "ben")
    uploads.add_piece(up["id"], 0, 0, b"0123456789", None)
    uploads.finish(up["id"])
    assert [u["stage"] for u in uploads.listed()] == ["ready"]
    ready, working = (uploads.root / stage / up["id"] for stage in ("ready", "working"))
    # In neither place: still shown as it was, and nobody is told that it is gone.
    ready.rename(uploads.root / "elsewhere")
    assert [u["stage"] for u in uploads.listed()] == ["ready"]
    with pytest.raises(Refused) as no:
        uploads.cancel(up["id"])
    assert no.value.status == 503
    # In both: the later one counts.
    shutil.copytree(uploads.root / "elsewhere", working)
    (uploads.root / "elsewhere").rename(ready)
    assert [u["stage"] for u in uploads.listed()] == ["working"]
    # Really gone.
    shutil.rmtree(ready), shutil.rmtree(working)
    now = time.monotonic()
    monkeypatch.setattr(time, "monotonic", lambda: now + 60)
    assert uploads.listed() == []
    with pytest.raises(Refused) as no:
        uploads.one(up["id"])
    assert no.value.status == 404


def test_the_importer_asks_and_a_person_answers(uploads, monkeypatch):
    up = uploads.start(body(files=[MOVIE]), "ben")
    uploads.add_piece(up["id"], 0, 0, b"0123456789", None)
    uploads.finish(up["id"])
    # The importer takes it, and gives it back with a question.
    for stage in ("working", "stopped"):
        (uploads.root / stage).mkdir()
    os.rename(uploads.root / "ready" / up["id"], uploads.root / "working" / up["id"])
    assert uploads.cancel(up["id"]) is False and uploads.one(up["id"])["cancelling"]
    (uploads.root / "working" / up["id"] / "cancel").unlink()
    (uploads.root / "working" / up["id"] / "status.json").write_text(json.dumps(
        {"step": "check", "message": "Which one is it?", "choices": [PICNIC], "secret": 1}))
    with pytest.raises(Refused):
        uploads.again(up["id"])
    os.rename(uploads.root / "working" / up["id"], uploads.root / "stopped" / up["id"])
    one = uploads.listed()[0]
    assert one["stage"] == "stopped" and one["status"]["choices"] == [PICNIC] and "secret" not in one["status"]
    other = {"id": 78, "title": "The Longer Picnic", "year": 1951}
    assert uploads.again(up["id"], other)["stage"] == "ready"
    assert uploads.one(up["id"])["match"] == other and not uploads.one(up["id"])["status"]["message"]
    # If it can't be handed over, its question is still there.
    os.rename(uploads.root / "ready" / up["id"], uploads.root / "stopped" / up["id"])
    with monkeypatch.context() as m:
        m.setattr(uploads, "_hand", lambda *a: (_ for _ in ()).throw(OSError("away")))
        with pytest.raises(OSError):
            uploads.again(up["id"], other)
    assert uploads.one(up["id"])["status"]["choices"] == [PICNIC]
    assert uploads.cancel(up["id"]) is True
    assert uploads.listed() == [] and not list((uploads.root / "cancelled").iterdir())


@pytest.mark.parametrize("wrong", [
    {"kind": "music"}, {"match": None}, {"match": {"id": "77", "title": "x"}}, {"files": []},
    {"files": [MOVIE, MOVIE]}, {"files": [{**MOVIE, "name": "notes.txt"}]}, {"files": ["x"]},
    {"files": [{**MOVIE, "size": 0}]}, {"files": [{**MOVIE, "size": True}]},
    {"files": [{**MOVIE, "part": "episode"}]},
    {"kind": "tv", "files": [{**MOVIE, "part": "episode", "season": 1}]},
    {"kind": "tv", "files": [{**MOVIE, "part": "episode", "season": 1, "episodes": [2]}] * 2}])
def test_what_cannot_be_sent(uploads, wrong):
    with pytest.raises(Refused):
        uploads.start(body(**wrong), "ben")
    assert uploads.listed() == []


def test_a_name_never_becomes_a_path(uploads):
    up = uploads.start(body(files=[{**MOVIE, "name": "../../../x.mkv"}]), "ben")
    uploads.add_piece(up["id"], 0, 0, b"01", None)
    assert [p.name for p in uploads.root.rglob("*.mkv")] == ["01.mkv"]
    for bad in ("..", "../sending", "x", ""):
        with pytest.raises(Refused):
            uploads.cancel(bad)


def test_no_room_and_no_storage(tmp_path, uploads):
    # One that is all here still needs room for the copy that is made of it.
    up = uploads.start(body(files=[MOVIE]), "ben")
    uploads.add_piece(up["id"], 0, 0, b"0123456789", None)
    uploads.finish(up["id"])
    disk = shutil.disk_usage(tmp_path)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(shutil, "disk_usage", lambda path: disk._replace(free=17))
        with pytest.raises(Refused) as no:
            uploads.start(body(files=[{**EXTRA, "size": 4}]), "ben")
        assert no.value.status == 507
        # And one whose note can't be read still takes its place (its sums as well, a few bytes).
        note = uploads.root / "ready" / up["id"] / "upload.json"
        kept = note.read_text()
        note.write_text("{")
        uploads._last.clear()
        assert uploads.listed() == []
        with pytest.raises(Refused) as no:
            uploads.start(body(files=[{**EXTRA, "size": 4}]), "ben")
        assert no.value.status == 507
        note.write_text(kept)
        assert uploads.start(body(files=[{**EXTRA, "size": 3}]), "ben")
    uploads.min_free = shutil.disk_usage(tmp_path).total
    with pytest.raises(Refused) as no:
        uploads.start(body(), "ben")
    assert no.value.status == 507
    gone = Uploads(tmp_path / "not-mounted", min_free=0)
    assert gone.listed() == [] and not gone.there()
    with pytest.raises(Refused) as no:
        gone.start(body(), "ben")
    assert no.value.status == 503 and not (tmp_path / "not-mounted").exists()


# ---- over HTTP --------------------------------------------------------------------

@pytest.fixture
def server(tmp_path, uploads):
    root = tmp_path / "library" / "Movies" / "Picnic"
    root.mkdir(parents=True)
    (root / "Picnic.mp4").write_bytes(b"x")
    hit = {"tmdbId": 77, "title": "The Long Picnic", "year": 1950, "overview": "A basket.", "runtime": 102,
           "images": [{"coverType": "poster", "remoteUrl": "http://127.0.0.1/secret"}]}
    radarr = FakeArr({"movie": [_movie(1, "Picnic", "Picnic.mp4")],
                      "movie/lookup?term=The%20Long%20Picnic%201950": [
                          {"tmdbId": 5, "title": "A Picnic", "year": 1950, "id": 1}, hit, {"title": "no number"}]})
    sonarr = FakeArr({"series": [], "series/lookup?term=Picnic%20Street": [
        {"tvdbId": 9, "title": "Picnic Street", "year": 1990}, {"tvdbId": 8, "title": "Picnic Street", "year": 2004}]})
    media = MediaLibrary(radarr, sonarr, {"/media": tmp_path / "library"}, tmp_path / "art")
    (tmp_path / "out").mkdir()
    store = Store(tmp_path / "site.db")
    for name in ("ben", "guest"):
        store.set_user(name, name.title(), "testpassword")
    store.update_user("ben", is_admin=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(
        App(Library(tmp_path / "out"), store, media=media, uploads=uploads)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _in(server, name):
    """(ask, cookie) for a signed-in login; ``ask`` answers (status, JSON)."""
    call = _client()
    _, headers, _ = call(f"{server}/api/login", "POST", {"username": name, "password": "testpassword"})
    cookie = headers["Set-Cookie"].split(";")[0]

    def ask(path, method="GET", data=None):
        status, _, answer = call(server + path, method, data)
        return status, json.loads(answer or b"{}")
    return ask, cookie


def _piece(server, cookie, path, data, headers=None):
    req = urllib.request.Request(server + path, data=data, method="POST", headers={
        "Cookie": cookie, "X-Requested-With": "fetch", "Content-Type": "application/octet-stream", **(headers or {})})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_only_admins_have_uploads(server, uploads):
    guest, cookie = _in(server, "guest")
    assert "uploads" not in guest("/api/library")[1]
    for path, method, data in [("/api/uploads", "GET", None), ("/api/uploads/search?name=x", "GET", None),
                               ("/api/uploads", "POST", body()), ("/api/uploads/x", "DELETE", None)]:
        assert guest(path, method, data)[0] == 404
    assert _piece(server, cookie, "/api/uploads/x/files/0?at=0", b"01")[0] == 404
    ben, _ = _in(server, "ben")
    assert ben("/api/library")[1]["uploads"] is True
    assert ben("/api/uploads") == (200, {"uploads": [], "there": True, "importer": {"there": False, "note": None}})
    (uploads.root / "importer.json").write_text(json.dumps({"until": time.time() + 60, "note": "Back at 8."}))
    assert ben("/api/uploads")[1]["importer"] == {"there": True, "note": "Back at 8."}
    (uploads.root / "importer.json").write_text(json.dumps({"until": time.time() - 1, "note": "Back at 8."}))
    assert ben("/api/uploads")[1]["importer"] == {"there": False, "note": None}


def test_sending_over_http(server, uploads):
    ben, cookie = _in(server, "ben")
    status, answer = ben("/api/uploads", "POST", body())
    assert status == 200 and answer["piece"] >= 2 ** 20
    where = f"/api/uploads/{answer['upload']['id']}"
    assert _piece(server, cookie, f"{where}/files/0?at=0", b"01234") == (200, {"have": 5})
    status, answer = _piece(server, cookie, f"{where}/files/0?at=0", b"01234")
    assert status == 409 and answer["have"] == 5
    assert _piece(server, cookie, f"{where}/files/0?at=5", b"56789", {"X-Piece-SHA256": "0" * 64})[0] == 422
    assert _piece(server, cookie, f"{where}/files/9?at=0", b"0")[0] == 404
    assert _piece(server, cookie, f"{where}/files/0?at=-1", b"0")[0] == 400
    assert _piece(server, cookie, f"{where}/files/0?at=5", b"56789") == (200, {"have": 10})
    assert _piece(server, cookie, f"{where}/files/1?at=0", b"abcd") == (200, {"have": 4})
    assert ben(f"{where}/finish", "POST", {})[1]["upload"]["stage"] == "ready"
    assert ben(where, "DELETE") == (200, {"gone": True})
    assert ben(where, "DELETE")[0] == 404
    assert ben("/api/uploads", "POST", body(files=[]))[0] == 400


def test_the_log_says_where_the_storage_failed(server, uploads, monkeypatch, capsys):
    ben, cookie = _in(server, "ben")
    where = f"/api/uploads/{ben('/api/uploads', 'POST', body())[1]['upload']['id']}"

    def no_sums(path, *args, real=open, **kw):
        if str(path).endswith(".sums"):
            raise OSError(9, "Bad file descriptor")
        return real(path, *args, **kw)
    monkeypatch.setattr("builtins.open", no_sums)
    status, answer = _piece(server, cookie, f"{where}/files/0?at=0", b"01234")
    monkeypatch.undo()
    assert status == 503 and "storage" in answer["error"]
    said = capsys.readouterr().out
    assert "upload: Traceback" in said and "in add_piece" in said and "Bad file descriptor" in said
    assert _piece(server, cookie, f"{where}/files/0?at=0", b"01234") == (200, {"have": 5})


def test_an_added_movie_says_what_is_left_to_do(server, uploads):
    ben, _ = _in(server, "ben")
    folder = uploads.root / "added" / "20260101-120000-abcdef"
    folder.mkdir(parents=True)
    (folder / "upload.json").write_text(json.dumps(
        {"kind": "movie", "match": PICNIC, "files": [{**MOVIE, "file": "01.mkv"}]}))
    (folder / "status.json").write_text(json.dumps({"item": "m1"}))
    one = ben("/api/uploads")[1]["uploads"][0]
    assert one["lighter"] is False and one["to_name"] == 0 and one["status"]["item"] == "m1"


def test_searching_for_the_movie(server):
    ben, _ = _in(server, "ben")
    found = ben("/api/uploads/search?kind=movie&name=The.Long.Picnic.1950.mkv")[1]
    assert found["sure"] and [m["id"] for m in found["matches"]] == [77, 5]
    assert found["matches"][0]["poster"] and found["matches"][0]["item"] is None
    assert found["matches"][0]["minutes"] == 102 and found["matches"][1]["minutes"] is None
    assert found["matches"][1]["item"] == "m1"  # in the library already
    # (A poster is only ever fetched from where the search services keep them.)
    assert ben("/api/uploads/poster/movie/77")[0] == 404
    # Two shows of one name: not sure which.
    found = ben("/api/uploads/search?kind=tv&name=Picnic.Street.S01E02.mkv")[1]
    assert not found["sure"] and len(found["matches"]) == 2


def test_a_shows_episodes(server, uploads, monkeypatch):
    ben, _ = _in(server, "ben")
    guest, _ = _in(server, "guest")
    asked = []

    def source(req, timeout):
        number = req.full_url.rsplit("/", 1)[1]
        asked.append(req.full_url)
        if number == "404":
            raise urllib.error.HTTPError(req.full_url, 404, "Not Found", {}, None)
        if number == "500":
            raise urllib.error.URLError("no route")
        return io.BytesIO(json.dumps({"title": "Picnic Street", "firstAired": "2004-05-01", "runtime": 50, "episodes": [
            {"seasonNumber": 1, "episodeNumber": 2, "title": "The Basket", "airDate": "2004-05-10", "runtime": 48},
            {"seasonNumber": 1, "episodeNumber": 1, "title": "The Blanket", "airDate": "2004-05-01"},
            {"seasonNumber": 0, "episodeNumber": 1}]}).encode())
    real = urllib.request.urlopen  # (the test's own requests go through as ever)
    monkeypatch.setattr("homevideo.site.uploads.urllib.request.urlopen", lambda req, timeout=None: source(req, timeout)
                        if "skyhook" in getattr(req, "full_url", "") else real(req, timeout=timeout))
    # A show that isn't in the library: from Sonarr's own source.
    status, show = ben("/api/uploads/episodes?id=8")
    assert status == 200 and (show["id"], show["title"], show["year"]) == (8, "Picnic Street", 2004)
    assert show["episodes"] == [
        {"season": 0, "episode": 1, "title": "", "minutes": None, "aired": None, "have": False},
        {"season": 1, "episode": 1, "title": "The Blanket", "minutes": 50, "aired": "2004-05-01", "have": False},
        {"season": 1, "episode": 2, "title": "The Basket", "minutes": 48, "aired": "2004-05-10", "have": False}]
    assert asked == ["https://skyhook.sonarr.tv/v1/tvdb/shows/en/8"]
    assert ben("/api/uploads/shows") == (200, {"shows": []})
    # One that is in it: as Sonarr has it, which is what the importer goes by.
    arr = FakeArr({"series": [{"id": 3, "tvdbId": 8, "title": "Picnic Street", "year": 2004, "runtime": 50}, {"id": 4, "title": "?"}],
                   "episode?seriesId=3": [{"seasonNumber": 1, "episodeNumber": 1, "title": "The Blanket", "hasFile": True}]})
    media = MediaLibrary(None, arr, {})
    assert uploads.shows(media) == [{"id": 8, "title": "Picnic Street", "year": 2004}]
    assert uploads.episodes(media, 8)["episodes"] == [
        {"season": 1, "episode": 1, "title": "The Blanket", "minutes": 50, "aired": None, "have": True}]
    assert len(asked) == 1
    # Added a moment ago: Sonarr has no episodes of it yet.
    arr.responses["episode?seriesId=3"] = []
    assert len(uploads.episodes(media, 8)["episodes"]) == 3
    assert ben("/api/uploads/episodes?id=404")[0] == 404 and ben("/api/uploads/episodes?id=500")[0] == 502
    for wrong in ("", "0", "8/../9", "x"):
        assert ben(f"/api/uploads/episodes?id={wrong}")[0] == 400
    assert guest("/api/uploads/episodes?id=8")[0] == 404 and guest("/api/uploads/shows")[0] == 404
    with pytest.raises(Refused) as no:
        uploads.shows(MediaLibrary(None, None, {}))
    assert no.value.status == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_what_the_page_makes_of_chosen_files():
    js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const { uploadPlan } = await import(process.argv[1]);
const f = (path, size) => ({ path, size });
console.log(JSON.stringify([
  uploadPlan([f("The Long Picnic (1950)/The Long Picnic (1950).mkv", 900), f("The Long Picnic (1950)/Extras/Deleted Scenes.mkv", 50),
    f("The Long Picnic (1950)/Extras/Extra 2.mkv", 40), f("The Long Picnic (1950)/Extras/Trailer.mkv", 1), f("The Long Picnic (1950)/.slipcase.json", 9)]),
  uploadPlan([f("Picnic.Street.S01E02.mkv", 5), f("Picnic.Street.S01E03E04.mkv", 5)]),
  uploadPlan([f("notes.txt", 5)]),
  uploadPlan([f("Picnic Street/Season 2/Picnic Street 2x05.mkv", 5)]),
]));
"""
    out = subprocess.run(["node", "--input-type=module", "-e", script, str(js)], capture_output=True, text=True, check=True)
    disc, episodes, none, show = json.loads(out.stdout)
    assert disc["kind"] == "movie" and disc["name"] == "The Long Picnic (1950)"
    assert [(f["part"], f.get("title"), f.get("row")) for f in disc["files"]] == [
        ("movie", None, None), ("extra", "Deleted Scenes", "deleted"), ("extra", "", "more"), ("extra", "Trailer", "trailers")]
    assert episodes["kind"] == "tv" and [(f["season"], f["episodes"]) for f in episodes["files"]] == [(1, [2]), (1, [3, 4])]
    assert none["files"] == []
    assert show["kind"] == "tv" and show["name"] == "Picnic Street" and show["files"][0]["episodes"] == [5]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_what_the_page_says_about_an_uploads_episodes():
    js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const { episodeLines } = await import(process.argv[1]);
const f = (season, ...episodes) => ({ part: "episode", season, episodes });
const names = [{ season: 1, episode: 2, title: "Rain" }, { season: 1, episode: 3, title: "Sun" }, { season: 0, episode: 1, title: "Pilot" }];
console.log(JSON.stringify([
  episodeLines([f(1, 2), f(1, 2, 3), f(0, 1), f(2, 9)], names), episodeLines([f(1, 2)]),
  episodeLines([1, 2, 3, 4, 5, 6].map(n => f(1, n)), names), episodeLines([{ part: "movie" }])]));
"""
    out = subprocess.run(["node", "--input-type=module", "-e", script, str(js)], capture_output=True, text=True, check=True)
    some, bare, many, none = json.loads(out.stdout)
    assert some == ["S1 E2 · Rain", "S1 E2 & E3 · Rain / Sun", "Special 1 · Pilot", "S2 E9"]
    assert bare == ["S1 E2"] and none == []
    assert many == ["S1 E1", "S1 E2 · Rain", "S1 E3 · Sun", "S1 E4", "and 2 more"]
