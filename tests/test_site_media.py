"""Movies and TV on the site, from a made-up list."""

import json
from pathlib import Path
import shutil
import subprocess
import threading

import pytest
from http.server import ThreadingHTTPServer

from homevideo.site.library import Library
from homevideo.site.media import MediaLibrary, playability
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store

from test_site import _client


class FakeList:
    """The site's list as a test wants it, answering as ``MediaList`` does. The paths in it
    are below ``root``; ``parts``: a show's number -> (its episodes, the files they are in);
    ``films`` is None when the list can't be read."""

    def __init__(self, root, films=(), series=(), parts=None, lookup=None):
        self.root, self.films, self.series, self.lookup = Path(root), list(films), list(series), lookup
        self.parts, self.covers = dict(parts or {}), 0

    def _there(self, f):
        return f and {**f, "path": str(self.root / f["path"])}

    def movies(self):
        return [{**m, "movieFile": self._there(m["movieFile"])} for m in self.films]

    def shows(self):
        return self.series

    def episodes(self, show_id):
        episodes, files = self.parts.get(show_id, ([], []))
        return sorted(episodes, key=lambda e: (e["seasonNumber"], e["episodeNumber"])), [self._there(f) for f in files]

    def cover(self, kind, title_id, which):
        self.covers += 1
        return b"\xff\xd8jpeg-" + which.encode()


def _movie(mid, title, rel, codec="x265", audio="EAC3", has_file=True):
    return {"id": mid, "tmdbId": 9000 + mid, "title": title, "sortTitle": title.lower(), "year": 2010,
            "overview": f"About {title}.", "genres": ["Animation"], "runtime": 14,
            "certification": "PG", "ratings": {"tmdb": {"value": 7.3}}, "hasFile": has_file,
            "path": f"Movies/{title}",
            "images": [{"coverType": "poster"}, {"coverType": "fanart"}],
            "movieFile": {"id": mid, "path": f"Movies/{title}/{rel}",
                          "size": 1024, "dateAdded": "2026-12-12T10:00:00Z",
                          "mediaInfo": {"videoCodec": codec, "audioCodec": audio,
                                        "resolution": "1920x1080"}} if has_file else None}


@pytest.fixture
def media(tmp_path):
    root = tmp_path / "library"
    (root / "Movies" / "Sintel").mkdir(parents=True)
    (root / "Movies" / "Sintel" / "Sintel.mp4").write_bytes(bytes(range(256)) * 8)
    (root / "TV" / "Show" / "Season 01").mkdir(parents=True)
    (root / "TV" / "Show" / "Season 01" / "e1.mp4").write_bytes(b"x" * 500)
    films = [_movie(1, "Sintel", "Sintel.mp4"),
             _movie(2, "Big Buck", "Big Buck.mkv", codec="h264", audio="DTS"),
             _movie(3, "Not Yet", "", has_file=False)]
    show = {"id": 7, "title": "Show", "year": 2020, "runtime": 30, "images": [{"coverType": "poster"}]}
    parts = {7: ([{"id": 701, "seasonNumber": 1, "episodeNumber": 1, "title": "Pilot",
                   "hasFile": True, "episodeFileId": 70},
                  {"id": 702, "seasonNumber": 1, "episodeNumber": 2, "title": "Missing",
                   "hasFile": False, "episodeFileId": 0}],
                 [{"id": 70, "path": "TV/Show/Season 01/e1.mp4", "size": 500, "dateAdded": "2026-12-11T10:00:00Z",
                   "mediaInfo": {"videoCodec": "h264", "audioCodec": "AAC"}}])}
    return MediaLibrary(FakeList(root, films, [show], parts), tmp_path / "art")


@pytest.fixture
def server(tmp_path, media):
    (tmp_path / "out").mkdir()
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_user("guest", "Guest", "testpassword")
    app = App(Library(tmp_path / "out"), store, media=media, media_logins={"ben"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _signed_in(base, name="ben"):
    call = _client()
    status, _, _ = call(f"{base}/api/login", "POST", {"username": name, "password": "testpassword"})
    assert status == 200
    return call


def test_playability():
    assert playability("/m/a.mp4", {"videoCodec": "x265", "audioCodec": "EAC3"}) == (True, None)
    assert playability("/m/a.mov", {"videoCodec": "h264", "audioCodec": "AAC"})[0]
    ok, why = playability("/m/a.mkv", {"videoCodec": "h264", "audioCodec": "AAC"})
    assert not ok and "MKV" in why
    ok, why = playability("/m/a.mp4", {"videoCodec": "h264", "audioCodec": "DTS"})
    assert not ok and "DTS" in why
    for codec in ("VC1", "MPEG2", "XviD", "AV1"):  # imported unchanged and flagged
        assert not playability("/m/a.mp4", {"videoCodec": codec, "audioCodec": "AAC"})[0]
    ok, why = playability("/m/a.mp4", {"videoCodec": "h264", "videoBitDepth": 10, "audioCodec": "AAC"})
    assert not ok and "10-bit" in why
    assert playability("/m/a.mp4", {"videoCodec": "x265", "videoBitDepth": 10, "audioCodec": "AAC"})[0]


def test_catalog_lists_files_with_paths_hidden(media):
    media.refresh()
    assert set(media.movies) == {"m1", "m2"}  # "Not Yet" has no file
    assert media.movies["m1"]["file"]["playable"] and not media.movies["m2"]["file"]["playable"]
    assert media.movies["m1"]["runtime"] == 14 * 60
    assert list(media.series) == ["s7"] and list(media.episodes) == ["e701"]


def test_media_api_progress_and_streaming(server):
    call = _signed_in(server)
    status, _, body = call(f"{server}/api/media")
    data = json.loads(body)
    assert status == 200 and {m["id"] for m in data["movies"]} == {"m1", "m2"}
    assert all("_path" not in m["file"] and "_art" not in m for m in data["movies"])
    assert data["series"][0]["episode_count"] == 1 and data["continue"] == []

    status, headers, body = call(f"{server}/media/file/m1", headers={"Range": "bytes=10-19"})
    assert status == 206 and body == bytes(range(10, 20))
    assert headers["Content-Range"] == "bytes 10-19/2048"

    status, _, _ = call(f"{server}/api/progress", "POST", {"item": "m1", "position": 300, "duration": 888})
    assert status == 200
    call(f"{server}/api/progress", "POST", {"item": "scene:13:1", "position": 5, "duration": 60})
    data = json.loads(call(f"{server}/api/media")[2])
    assert [c["id"] for c in data["continue"]] == ["m1"]  # home videos aren't in movie rows
    assert next(m for m in data["movies"] if m["id"] == "m1")["progress"]["position"] == 300
    progress = json.loads(call(f"{server}/api/progress")[2])["progress"]
    assert set(progress) == {"m1", "scene:13:1"}

    call(f"{server}/api/progress", "POST", {"item": "e701", "position": 1790, "duration": 1800})
    episodes = json.loads(call(f"{server}/api/media/series/s7")[2])["episodes"]
    assert episodes[0]["progress"]["watched"] is True

    status, _, body = call(f"{server}/media/art/m1/poster")
    assert status == 200 and body.endswith(b"poster")
    status, _, _ = call(f"{server}/media/art/m1/banner")
    assert status == 404


def _show(sid, title, episodes, runtime=30):
    """A show's ``parts`` in a FakeList; ``episodes``: [(id, season, episode, file id)]."""
    return {sid: ([{"id": i, "seasonNumber": s, "episodeNumber": n, "title": f"{title} {s}x{n}", "hasFile": True,
                    "episodeFileId": f} for i, s, n, f in episodes],
                  [{"id": f, "path": f"TV/{title}/{f}.mp4", "size": 500, "dateAdded": f"2026-12-{sid:02}T10:00:00Z",
                    "mediaInfo": {"videoCodec": "h264", "audioCodec": "AAC"}} for f in dict.fromkeys(e[3] for e in episodes)])}


def test_a_show_goes_on_where_it_was_left(server, media):
    # With a special, and 1x2 and 1x3 in one file.
    media.own.parts.update(_show(7, "Show", [(9, 0, 1, 90), (1, 1, 1, 10), (2, 1, 2, 20), (3, 1, 3, 20), (5, 2, 1, 50)]))
    call = _signed_in(server)

    def after(*watched):
        for item, position in watched:
            call(f"{server}/api/progress", "POST", {"item": item, "position": position, "duration": 1800})
        show = json.loads(call(f"{server}/api/media")[2])["series"][0]
        page = json.loads(call(f"{server}/api/media/series/s7")[2])
        assert page["series"]["next"] == (show["next"] and show["next"]["id"])
        return page["series"]["next"], show["next"] and (show["next"].get("progress") or {}).get("position")

    page = json.loads(call(f"{server}/api/media/series/s7")[2])
    assert [(e["id"], e.get("shares")) for e in page["episodes"]] == [
        ("e9", None), ("e1", None), ("e2", None), ("e3", "e2"), ("e5", None)]
    assert after() == ("e1", None)  # not the special
    assert after(("e1", 600)) == ("e1", 600)
    assert after(("e1", 1800)) == ("e2", None)
    assert after(("e2", 1800)) == ("e5", None)  # (1x3 was in the same file)
    assert after(("e5", 1800)) == (None, None)
    assert after(("e9", 1800)) == (None, None)  # the only special: no episode follows it
    assert after(("e1", 30)) == ("e1", 30)  # once more from the start


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_which_episode_comes_after():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {episodeAfter} = await import(process.argv[1]);
const all = [["e8", 0], ["e9", 0], ["e1", 1], ["e2", 1], ["e3", 1, "e2"], ["e5", 2]].map(([id, season, shares]) => ({id, season, shares}));
console.log(JSON.stringify(all.map(e => (episodeAfter(all, e) || {}).id || null)));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)],
                         capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == ["e9", None, "e2", "e5", "e5", None]


def test_art_is_fetched_once(media):
    assert media.art("m1", "poster") == media.art("m1", "poster")
    assert media.own.covers == 1
    assert media.art("e701", "poster").endswith(b"poster")  # an episode uses its series' poster


def test_art_fetched_by_overlapping_requests(media):
    results = []
    threads = [threading.Thread(target=lambda: results.append(media.art("m1", "fanart"))) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8 and all(r and r.endswith(b"fanart") for r in results)
    assert not list(media.art_cache.glob("*.part"))


def test_logins_outside_media_logins_see_nothing(server):
    call = _signed_in(server, "guest")
    assert call(f"{server}/api/media")[0] == 404
    assert call(f"{server}/media/file/m1")[0] == 404
    # Progress still works for home videos.
    assert call(f"{server}/api/progress", "POST", {"item": "scene:1", "position": 1, "duration": 2})[0] == 200


def test_who_may_watch_is_chosen_per_login(server):
    """The one choice for the apps and the website; --media-logins only until it is made.
    The website goes on hiding movies from the others until an admin shows them there."""
    admin, guest = _signed_in(server), _signed_in(server, "guest")

    def page():
        out = json.loads(guest(f"{server}/api/library")[2])
        return out["movies"], out["movies_page"]
    users = {u["username"]: u["can_watch"] for u in json.loads(admin(f"{server}/api/admin/users")[2])["users"]}
    assert users["ben"] is True and users["guest"] is False
    assert guest(f"{server}/api/admin/users/guest", "PATCH", {"can_watch": True})[0] == 403
    status, _, body = admin(f"{server}/api/admin/users/guest", "PATCH", {"can_watch": True})
    assert status == 200 and json.loads(body)["user"]["can_watch"] is True
    assert guest(f"{server}/api/media")[0] == 200 and page() == (True, False)
    admin(f"{server}/api/site", "POST", {"movies_for_all": True})
    assert page() == (True, True)
    admin(f"{server}/api/admin/users/guest", "PATCH", {"can_watch": False})
    assert guest(f"{server}/api/media")[0] == 404 and page() == (False, False)


def test_watched_scales_with_length():
    from homevideo.site.store import watched
    assert not watched(6, 20) and not watched(18, 20) and watched(19.5, 20)
    assert not watched(6900, 7200) and watched(7000, 7200) and watched(7190, 7200)


def test_progress_rejects_nonsense(server):
    call = _signed_in(server)
    assert call(f"{server}/api/progress", "POST", {"item": "", "position": 1, "duration": 2})[0] == 400
    assert call(f"{server}/api/progress", "POST", {"item": "m1", "position": 1, "duration": 0})[0] == 400


def test_restricted_movies_and_episodes_disappear(tmp_path, media):
    (tmp_path / "out").mkdir()
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_user("walt", "Walt", "testpassword")
    store.set_visibility("media:m2", "private", [], "ben")
    store.set_visibility("media:e701", "logins", ["ben"], "ben")
    app = App(Library(tmp_path / "out"), store, media=media)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        ben, walt = _signed_in(base), _signed_in(base, "walt")
        assert {m["id"] for m in json.loads(ben(f"{base}/api/media")[2])["movies"]} == {"m1", "m2"}
        data = json.loads(walt(f"{base}/api/media")[2])
        # The series' only episode is restricted: the series goes too, with its counts.
        assert [m["id"] for m in data["movies"]] == ["m1"] and data["series"] == []
        assert walt(f"{base}/api/media/series/s7")[0] == 404
        assert json.loads(ben(f"{base}/api/media/series/s7")[2])["series"]["episode_count"] == 1
        # In one file with an episode this login may see, only that one is listed, by itself.
        media.own.parts.update(_show(7, "Show", [(701, 1, 1, 70), (702, 1, 2, 70)]))
        media.refresh(force=True)
        rows = {who: json.loads(call(f"{base}/api/media/series/s7")[2])["episodes"]
                for who, call in (("ben", ben), ("walt", walt))}
        assert [(e["id"], e.get("shares")) for e in rows["ben"]] == [("e701", None), ("e702", "e701")]
        assert [(e["id"], e.get("shares")) for e in rows["walt"]] == [("e702", None)]
        for url in ("/media/file/m2", "/media/art/m2/poster", "/media/file/e701"):
            assert walt(base + url)[0] == 404, url
        assert walt(f"{base}/api/progress", "POST",
                    {"item": "e701", "position": 5, "duration": 60})[0] == 404
    finally:
        httpd.shutdown()


# ---- downloads for offline viewing ------------------------------------------

import shutil
import subprocess
import sys
import time

from homevideo.site.downloads import Downloads, copy_command


def _wait(call, url, want, timeout=60):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        data = json.loads(call(url)[2])
        if data["copy"]["state"] in want:
            return data
        time.sleep(0.2)
    raise AssertionError(f"copy never reached {want}: {data}")


@pytest.fixture
def big(tmp_path):
    """A library with one '4K' film (a tiny real video the list calls 3840x2160)."""
    if shutil.which("ffmpeg") is None:
        pytest.skip("needs ffmpeg")
    root = tmp_path / "big"
    (root / "Movies" / "Wide").mkdir(parents=True)
    src = root / "Movies" / "Wide" / "Wide.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=size=320x180:rate=10:duration=2", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(src)], check=True)
    movie = _movie(5, "Wide", "Wide.mp4")
    movie["movieFile"]["size"] = 40 * 1024 ** 3
    movie["movieFile"]["mediaInfo"]["resolution"] = "3840x2160"
    media = MediaLibrary(FakeList(root, [movie, _movie(1, "Sintel", "Sintel.mp4")]), tmp_path / "art")
    (root / "Movies" / "Sintel").mkdir(parents=True)
    (root / "Movies" / "Sintel" / "Sintel.mp4").write_bytes(b"s" * 2048)
    return media, src


def _serve(tmp_path, media):
    (tmp_path / "out").mkdir(exist_ok=True)
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.set_user("guest", "Guest", "testpassword")
    app = App(Library(tmp_path / "out"), store, media=media, media_logins={"ben"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def test_big_film_downloads_as_a_phone_copy(tmp_path, big):
    media, src = big
    media.downloads = Downloads(tmp_path / "copies", min_free=0)
    httpd, base = _serve(tmp_path, media)
    try:
        call = _signed_in(base)
        # A small film that plays as it is: the phone gets the file itself.
        small = json.loads(call(f"{base}/api/media/m1/download")[2])
        assert small["use"] == "original" and small["copy"] is None
        assert small["src"] == "/media/file/m1" and small["original"]["bytes"] == 1024
        # The 4K one needs a copy; asking only looks, POST puts it in line.
        data = json.loads(call(f"{base}/api/media/m5/download")[2])
        assert data["use"] == "copy" and data["copy"] == {"state": "none"}
        assert data["src"] == "/media/download/m5"
        assert call(f"{base}/media/download/m5")[0] == 404
        status, _, body = call(f"{base}/api/media/m5/download", "POST")
        assert status == 200 and json.loads(body)["copy"]["state"] in ("queued", "making", "ready")
        data = _wait(call, f"{base}/api/media/m5/download", {"ready", "failed"})
        assert data["copy"]["state"] == "ready", data
        status, headers, body = call(f"{base}/media/download/m5", headers={"Range": "bytes=0-99"})
        assert status == 206 and len(body) == 100 and headers["Content-Type"] == "video/mp4"
        copies = list((tmp_path / "copies").iterdir())
        assert len(copies) == 1 and copies[0].name.startswith("m5-") and copies[0].suffix == ".mp4"
        assert copies[0].stat().st_size == data["copy"]["bytes"]
        # The original is untouched, and nobody outside the media logins gets anything.
        assert src.stat().st_size > 0
        guest = _signed_in(base, "guest")
        assert guest(f"{base}/api/media/m5/download")[0] == 404
        assert guest(f"{base}/api/media/m5/download", "POST")[0] == 404
        assert guest(f"{base}/media/download/m5")[0] == 404
        # The library mounted somewhere else keeps its copy.
        moved = tmp_path / "moved"
        shutil.copytree(src.parents[2], moved, copy_function=shutil.copy2)
        media.own.root = moved
        media.refresh(force=True)
        assert json.loads(call(f"{base}/api/media/m5/download")[2])["copy"]["state"] == "ready"
        src = moved / "Movies" / "Wide" / "Wide.mp4"
        # A replaced original gets a new copy, and the old one goes once it is made.
        src.write_bytes(src.read_bytes() + b"\0")
        assert json.loads(call(f"{base}/api/media/m5/download")[2])["copy"]["state"] == "none"
        call(f"{base}/api/media/m5/download", "POST")
        _wait(call, f"{base}/api/media/m5/download", {"ready", "failed"})
        again = list((tmp_path / "copies").iterdir())
        assert len(again) == 1 and again[0].name != copies[0].name
    finally:
        httpd.shutdown()


def test_a_phone_picks_a_quality_and_sees_each_size(tmp_path, big):
    media, src = big
    media.downloads = Downloads(tmp_path / "copies", min_free=0)
    httpd, base = _serve(tmp_path, media)
    try:
        call = _signed_in(base)
        data = json.loads(call(f"{base}/api/media/m5/download")[2])
        opts = {o["quality"]: o for o in data["options"]}
        assert [o["quality"] for o in data["options"]] == ["original", "1080", "720"]
        assert data["default"] == "1080"
        assert opts["original"] == {"quality": "original", "label": "Original", "bytes": 40 * 1024 ** 3,
                                    "exact": True, "state": "ready", "src": "/media/file/m5"}
        # Not made yet: sizes from the running time (14 minutes), the smaller one smaller.
        assert opts["1080"]["state"] == "none" and not opts["1080"]["exact"]
        assert 400e6 < opts["1080"]["bytes"] < 600e6 and 200e6 < opts["720"]["bytes"] < 300e6
        assert opts["720"]["src"] == "/media/download/m5?quality=720"
        # Asking for the 720p one makes only that one; it is served at its own address.
        status, _, body = call(f"{base}/api/media/m5/download?quality=720", "POST")
        assert status == 200
        assert {o["quality"]: o for o in json.loads(body)["options"]}["720"]["state"] in ("queued", "making", "ready")
        end = time.monotonic() + 60
        while True:
            data = json.loads(call(f"{base}/api/media/m5/download")[2])
            opts = {o["quality"]: o for o in data["options"]}
            if opts["720"]["state"] in ("ready", "failed") or time.monotonic() > end:
                break
            time.sleep(0.2)
        assert opts["720"]["state"] == "ready" and opts["720"]["exact"], opts
        assert opts["1080"]["state"] == "none" and data["copy"] == {"state": "none"}
        copy = next((tmp_path / "copies").glob("m5-*-720.mp4"))
        assert opts["720"]["bytes"] == copy.stat().st_size
        assert call(f"{base}/media/download/m5")[0] == 404
        status, _, body = call(f"{base}/media/download/m5?quality=720", headers={"Range": "bytes=0-9"})
        assert status == 206 and len(body) == 10
        # Then the 1080p one too: both stay, side by side.
        call(f"{base}/api/media/m5/download?quality=1080", "POST")
        _wait(call, f"{base}/api/media/m5/download", {"ready", "failed"})
        assert len(list((tmp_path / "copies").glob("m5-*.mp4"))) == 2
        # A replaced original: its new copy clears the old file's copies of both sizes.
        src.write_bytes(src.read_bytes() + b"\0")
        call(f"{base}/api/media/m5/download", "POST")
        _wait(call, f"{base}/api/media/m5/download", {"ready", "failed"})
        left = [p.name for p in (tmp_path / "copies").glob("m5-*.mp4")]
        assert len(left) == 1 and not left[0].endswith("-720.mp4") and left[0] != copy.name
        # A quality that isn't one, or isn't offered for this film: refused.
        assert call(f"{base}/api/media/m5/download?quality=4k", "POST")[0] == 400
        small = json.loads(call(f"{base}/api/media/m1/download")[2])
        assert [o["quality"] for o in small["options"]] == ["original"]  # 720p would hardly be smaller
        assert call(f"{base}/api/media/m1/download?quality=1080", "POST")[0] == 400
        assert call(f"{base}/media/download/m1?quality=720")[0] == 404
    finally:
        httpd.shutdown()


def test_without_a_downloads_folder_a_big_film_says_why(tmp_path, big):
    media, _ = big
    httpd, base = _serve(tmp_path, media)
    try:
        call = _signed_in(base)
        data = json.loads(call(f"{base}/api/media/m5/download", "POST")[2])
        assert data["use"] == "copy" and data["copy"]["state"] == "unavailable"
        assert "set up to convert" in data["copy"]["why"]
        assert call(f"{base}/api/media/s7/download")[0] == 404  # no such item here
    finally:
        httpd.shutdown()


def test_a_copy_that_cannot_be_made_is_failed_until_asked_again(tmp_path, big):
    media, src = big
    media.downloads = Downloads(tmp_path / "copies", min_free=0)
    src.write_bytes(b"not a video")
    item = media.item("m5")
    media.downloads.state(item, start=True)
    end = time.monotonic() + 30
    while media.downloads.state(item)["copy"]["state"] in ("queued", "making"):
        assert time.monotonic() < end
        time.sleep(0.1)
    data = media.downloads.state(item)
    assert data["copy"]["state"] == "failed" and data["copy"]["why"]
    assert media.downloads.state(item, start=True)["copy"]["state"] in ("queued", "making", "failed")
    assert not any(p.suffix == ".part" for p in (tmp_path / "copies").glob("*"))


def test_copy_command_keeps_hdr_on_hevc():
    hdr = {"transfer": "smpte2084", "pix_fmt": "yuv420p10le"}
    cmd = copy_command("ffmpeg", Path("in.mov"), Path("out.mp4.part"), hdr, {"hevc_videotoolbox"})
    assert "hevc_videotoolbox" in cmd and "main10" in cmd and "smpte2084" in cmd
    assert cmd[cmd.index("-tag:v") + 1] == "hvc1"
    sdr = copy_command("ffmpeg", Path("in.mov"), Path("o"), {"pix_fmt": "yuv420p"}, {"libx265"})
    assert "libx265" in sdr and "yuv420p" in sdr and "-color_trc" not in sdr
    plain = copy_command("ffmpeg", Path("in.mov"), Path("o"), hdr, set())
    assert "libx264" in plain and "-color_trc" not in plain
    small = copy_command("ffmpeg", Path("in.mov"), Path("o"), hdr, {"hevc_videotoolbox"}, "720")
    assert "scale='min(1280,iw)':-2" in small and small[small.index("-b:v") + 1] == "2200k"


def test_progress_saved_offline_keeps_the_newer(tmp_path):
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    now = time.time()
    assert store.set_progress("ben", "m1", 600, 5400) is True  # on the TV, now
    assert store.set_progress("ben", "m1", 300, 5400, at=now - 3600) is False  # plane, earlier
    assert store.progress("ben")["m1"]["position"] == 600
    assert store.set_progress("ben", "m1", 900, 5400, at=now + 5) is True  # later (clock ahead)
    got = store.progress("ben")["m1"]
    assert got["position"] == 900 and got["updated_at"] <= time.time()
    with pytest.raises(ValueError):
        store.set_progress("ben", "m1", 1, 10, at=-5)


def test_a_noisy_encoder_does_not_stall_the_copy(tmp_path, big, monkeypatch):
    """Lots of warnings on stderr must not block reading the progress."""
    import homevideo.site.downloads as downloads
    media, src = big
    noisy = ("import sys\n"
             "sys.stderr.write('warning: bad frame\\n' * 20000)\n"
             "print('out_time_us=1000000', flush=True)\n"
             "open(sys.argv[1], 'wb').write(b'copy')\n")
    monkeypatch.setattr(downloads, "copy_command",
                        lambda ffmpeg, src, part, info, enc, quality="1080": [sys.executable, "-c", noisy, str(part)])
    copies = Downloads(tmp_path / "copies", min_free=0)
    out = tmp_path / "copies" / "m5-0123456789ab.mp4"
    done = []
    worker = threading.Thread(target=lambda: done.append(copies.make("m5", src, out)), daemon=True)
    worker.start()
    worker.join(30)
    assert done == [None] and out.read_bytes() == b"copy"


def test_the_movies_page_is_for_admins_until_one_opens_it(tmp_path, media):
    """The website's Movies section shows for admins only; one setting opens it to
    every login that may watch movies, and never to one that may not. The apps
    (``movies``) are not changed by it."""
    (tmp_path / "out").mkdir()
    store = Store(tmp_path / "site.db")
    for name in ("ben", "walt", "guest"):
        store.set_user(name, name.title(), "testpassword")
    store.update_user("ben", is_admin=True)
    app = App(Library(tmp_path / "out"), store, media=media, media_logins={"ben", "walt"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    calls = {name: _signed_in(base, name) for name in ("ben", "walt", "guest")}

    def flags(name):
        data = json.loads(calls[name](f"{base}/api/library")[2])
        return data["movies"], data["movies_page"], data.get("movies_for_all")

    def switch(name, on):
        status, _, body = calls[name](f"{base}/api/site", "POST", {"movies_for_all": on})
        return status, json.loads(body).get("movies_for_all")

    try:
        assert [flags(n) for n in calls] == [(True, True, False), (True, False, None), (False, False, None)]
        assert switch("walt", True)[0] == 403 and switch("ben", "yes")[0] == 400
        assert switch("ben", True) == (200, True)
        assert [flags(n) for n in calls] == [(True, True, True), (True, True, None), (False, False, None)]
        # The site's name is another form: saving it leaves this as it is.
        assert calls["ben"](f"{base}/api/site", "POST", {"title": "Ours"})[0] == 200
        assert flags("walt")[1] is True
        assert switch("ben", False) == (200, False) and flags("walt")[1] is False
        assert store.setting("site_title") == "Ours"
        # A problem reported from a movie the asking admin may not see comes without its address.
        store.set_visibility("media:m1", "logins", ["walt"], "walt")
        calls["walt"](f"{base}/api/reports", "POST", {"text": "No sound", "address": "#movie=m1&play=m1"})
        calls["walt"](f"{base}/api/reports", "POST", {"text": "Dark", "address": "#movie=m2"})
        rows = json.loads(calls["ben"](f"{base}/api/reports")[2])["reports"]
        assert {r["text"]: r["address"] for r in rows} == {"No sound": "", "Dark": "#movie=m2"}
        store.set_visibility("media:s7", "logins", ["walt"], "walt")
        calls["walt"](f"{base}/api/reports", "POST", {"text": "Too quiet", "address": "#show=s7"})
        rows = json.loads(calls["ben"](f"{base}/api/reports")[2])["reports"]
        assert {r["text"]: r["address"] for r in rows}["Too quiet"] == ""
    finally:
        httpd.shutdown()


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_what_a_browser_can_play_of_a_movie():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {playsHere, spotOf} = await import(process.argv[1]);
const file = (video, audio, more = {}) => ({playable: true, video, audio, ...more});
const has = list => type => list.some(c => type.includes(c)) ? "probably" : "";
const chrome = has(["avc1", "mp4a", "hvc1.1"]), all = has(["avc1", "mp4a", "hvc1", "ac-3", "ec-3"]);
console.log(JSON.stringify([
  playsHere(file("h264", "AAC"), chrome), playsHere(file("x264", "EAC3 Atmos"), chrome),
  playsHere(file("h264", "AC3"), chrome), playsHere(file("h264", "EAC3"), all),
  playsHere(file("x265", "AAC"), chrome), playsHere(file("HEVC", "AAC", {hdr: "HDR10"}), chrome),
  playsHere(file("HEVC", "AAC", {hdr: "HDR10"}), all), playsHere(file(null, null), has([])),
  playsHere(file("something new", "AAC"), chrome), playsHere(file("h264", "DTS", {playable: false}), all),
  // Not for Apple TV, but this browser has it: played.
  playsHere(file("AV1", "Opus", {playable: false}), has(["av01", "opus"])), playsHere(file("AV1", "AAC", {playable: false}), all),
  [[6, 20], [19.5, 20], [6900, 7200], [7190, 7200]].map(([a, b]) => spotOf(a, b).watched)]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)],
                         capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == ["", "sound", "sound", "", "", "picture", "", "", "", "sound", "", "picture",
                                      [False, True, False, True]]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_which_stream_a_browser_gets():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {streamFor} = await import(process.argv[1]);
const stream = {state: "ready", src: "/hevc", compatible_src: "/h264",
  qualities: [{codecs: "hvc1.2.4.L120.90,mp4a.40.2"}], compatible: [{codecs: "avc1.64001f,mp4a.40.2"}]};
const has = list => type => list.some(c => type.includes(c));
console.log(JSON.stringify([
  streamFor(stream, has(["hvc1", "avc1"])), streamFor(stream, has(["avc1"])), streamFor(stream, has([])),
  streamFor({...stream, compatible_src: null, compatible: []}, has(["avc1"])),
  streamFor({state: "none", original: {src: "/file"}}, has(["hvc1"])), streamFor(undefined, has(["hvc1"]))]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)],
                         capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == ["/hevc", "/h264", "", "", "", ""]


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_which_subtitles_a_film_starts_with():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {filmSound, isForced, subtitlesFor} = await import(process.argv[1]);
const words = [{lang: "fr"}, {lang: "en", forced: true}, {lang: "en"}];
console.log(JSON.stringify([
  subtitlesFor("fr", words, "en-US"), subtitlesFor("en", words, "en-US"), subtitlesFor("fr", words, "fr"),
  subtitlesFor("de", words, "fr-CA"), subtitlesFor("fr", words, "it"), subtitlesFor(null, words, "en"),
  subtitlesFor("fr", [], "en"), subtitlesFor("fre", [{lang: "eng"}], "en-US"), subtitlesFor("fra", words, "fr"),
  subtitlesFor("und", words, "en"), subtitlesFor("en", [{lang: "en"}], "en"), subtitlesFor("fr", words.slice(0, 2), "en"),
  filmSound([{label: "Commentary by A"}, {label: "French"}], "French"),
  filmSound([{label: "Commentary by A"}, {label: "Français"}], undefined),
  filmSound([{label: "", kind: "commentary"}, {label: "", kind: "main"}], undefined),
  filmSound([{label: "Commentary by A"}], "French"),
  filmSound([{label: "English", kind: "alternative"}, {label: "French", kind: "main"}], undefined),
  filmSound([{label: "Commentary by A", kind: "main"}, {label: "French", kind: ""}], undefined),
  [{kind: "forced"}, {label: "English (forced)"}, {label: "Signs"}, {label: "English"}].map(t =>
    isForced(t, [{name: "Signs", forced: true}, {name: "English", forced: false}])), isForced({}, null)]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)],
                         capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == [2, 1, -1, 0, -1, 1, -1, 0, -1, 1, -1, 1, 1, 1, 1, 0, 1, 1,
                                      [True, True, True, False], False]
