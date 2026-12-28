"""Photos stay quick on a busy Mac: Immich's ready thumbnails, pictures already made
answered without touching the NAS, and a catalog rebuilt in the background."""

import json
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from homevideo.faces.store import FaceStore
from homevideo.site.photos import Photos, parse_window
from homevideo.site.store import Store


def _jpeg(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=blue:s=64x48", "-frames:v", "1", str(path)], check=True)


def _setup(tmp_path, asset="0a1b2c3d-1111-2222-3333-444455556666"):
    faces = FaceStore(tmp_path / "faces.db")
    root = tmp_path / "nas"
    pic = root / "2020" / "a.jpg"
    _jpeg(pic)
    with faces.connect(write=True) as db:
        mid = faces.media_id(db, str(pic), kind="image", taken_at="2020-01-01T10:00:00",
                             width=64, height=48, immich_asset_ids=json.dumps([asset]))
    faces.add_face(str(pic), (0.2, 0.2, 0.4, 0.5), "importer", name="Josephine Calloway",
                   drawn=False, source="apple", lock=True)
    return faces, root, pic, mid


@pytest.mark.parametrize("sep", ["_", "-"])  # Immich today writes "_"
def test_immich_thumbnail_is_used_as_it_is(tmp_path, sep):
    asset = "0a1b2c3d-1111-2222-3333-444455556666"
    faces, root, pic, mid = _setup(tmp_path, asset)
    thumbs = tmp_path / "thumbs"
    made = thumbs / "owner-1" / asset[:2] / asset[2:4] / f"{asset}{sep}thumbnail.webp"
    made.parent.mkdir(parents=True)
    made.write_bytes(b"RIFF....WEBP")
    (made.parent / f"{asset}{sep}preview.jpeg").write_bytes(b"\xff\xd8")
    photos = Photos(faces, [root], tmp_path / "cache", immich_thumbs=thumbs)
    photo = photos.catalog()[mid]
    assert photos.picture(photo, "thumb") == made
    # The big picture is Immich's preview: nothing to convert, no NAS trip.
    assert photos.picture(photo, "large") == made.parent / f"{asset}{sep}preview.jpeg"
    # No Immich pictures: both are made from the original.
    other = Photos(faces, [root], tmp_path / "cache2", immich_thumbs=tmp_path / "none")
    assert other.picture(other.catalog()[mid], "thumb").suffix == ".jpg"
    large = other.picture(other.catalog()[mid], "large")
    assert large and large.suffix == ".jpg" and large.parent.parent.name == "large"


def test_big_picture_does_not_wait_behind_thumbnails(tmp_path):
    faces, root, pic, mid = _setup(tmp_path)
    photos = Photos(faces, [root], tmp_path / "cache")
    photo = photos.catalog()[mid]
    for _ in range(2):  # every thumbnail slot busy
        photos._slots.acquire()
    try:
        done = []
        t = threading.Thread(target=lambda: done.append(photos.picture(photo, "large")))
        t.start()
        t.join(10)
        assert done and done[0] is not None
    finally:
        for _ in range(2):
            photos._slots.release()


def test_a_picture_already_made_needs_no_trip_to_the_nas(tmp_path):
    faces, root, pic, mid = _setup(tmp_path)
    photos = Photos(faces, [root], tmp_path / "cache")
    photo = photos.catalog()[mid]
    made = photos.picture(photo, "thumb")
    pic.unlink()  # as if the NAS were slow or away
    assert photos.picture(photo, "thumb") == made
    # A fresh server finds it in the cache folder too.
    again = Photos(faces, [root], tmp_path / "cache")
    assert again.picture(again.catalog()[mid], "thumb") == made


def test_catalog_is_rebuilt_in_the_background(tmp_path):
    faces, root, pic, mid = _setup(tmp_path)
    photos = Photos(faces, [root], tmp_path / "cache")
    photos.REBUILD_EVERY = 0
    assert [f["name"] for f in photos.catalog()[mid]["faces"]] == ["Josephine Calloway"]
    faces.add_face(str(pic), (0.6, 0.2, 0.8, 0.5), "importer", name="Walt Calloway",
                   drawn=False, source="apple", lock=True)
    photos.catalog()  # answers at once with what it had, and rebuilds
    for _ in range(100):
        if len(photos.catalog()[mid]["faces"]) == 2:
            break
        time.sleep(0.05)
    assert sorted(f["name"] for f in photos.catalog()[mid]["faces"]) == ["Josephine Calloway",
                                                                         "Walt Calloway"]


def test_visibility_is_remembered_until_it_changes(tmp_path):
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    assert store.visibility() == {}
    assert store.visibility() is store.visibility()  # no query each time
    store.set_visibility("photo:3", "family", [], "ben")
    assert store.visibility()["photo:3"]["level"] == "family"
    store.set_visibility("photo:3", None, [], "ben")
    assert store.visibility() == {}


def test_a_change_while_reading_is_not_hidden_by_the_cache(tmp_path):
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.set_visibility("photo:3", "family", [], "ben")
    store.visibility()
    store.set_visibility("photo:3", "family", [], "ben")  # empties the cache
    real = store._db

    class Racing:  # another request makes it private mid-read
        def __init__(self, db):
            self.db = db

        def execute(self, sql, *args):
            cur = self.db.execute(sql, *args)
            if sql == "SELECT * FROM visibility":
                rows = cur.fetchall()
                store._db = real
                store.set_visibility("photo:3", "private", [], "ben")
                return type("Rows", (), {"fetchall": lambda self: rows})()
            return cur

    store._db = lambda: Racing(real())
    assert store.visibility()["photo:3"]["level"] == "family"  # what it read
    assert store.visibility()["photo:3"]["level"] == "private"  # not cached stale


def test_a_page_need_not_wait_for_the_first_build(tmp_path):
    faces, root, pic, mid = _setup(tmp_path)
    photos = Photos(faces, [root], tmp_path / "cache")
    real = photos._build

    def slow():
        time.sleep(0.3)
        return real()
    photos._build = slow
    start = time.monotonic()
    assert photos.catalog(wait=False) == {} and not photos.ready()
    assert time.monotonic() - start < 0.2
    for _ in range(100):
        if photos.ready():
            break
        time.sleep(0.05)
    assert mid in photos.catalog(wait=False)


def test_a_burst_of_thumbnails_is_not_dropped(tmp_path):
    """A grid asks for hundreds of thumbnails at once; with the standard backlog of 5
    the overflow waited out TCP retries (20-50 s each). Every one must be quick."""
    import concurrent.futures
    import urllib.request

    from homevideo.site.server import SiteServer

    assert SiteServer.request_queue_size >= 128 and SiteServer.daemon_threads

    class Quick(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *a):
            pass

    httpd = SiteServer(("127.0.0.1", 0), Quick)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{httpd.server_address[1]}/"

    def one(_):
        start = time.monotonic()
        with urllib.request.urlopen(url, timeout=30) as r:
            r.read()
        return time.monotonic() - start

    try:
        with concurrent.futures.ThreadPoolExecutor(100) as pool:
            took = sorted(pool.map(one, range(400)))
    finally:
        httpd.shutdown()
    assert took[-1] < 0.9, f"slowest {took[-1]:.2f}s: connections were dropped and retried"


def test_prebuild_makes_the_sites_own_pictures(tmp_path):
    """Without Immich: every photo gets its own large picture and thumbnail ahead of
    time, newest first; a second run touches nothing; the thumbnail is made from the
    large picture, not from the NAS original."""
    from homevideo.site.photos import PHOTO_SIZES
    faces, root, pic, mid = _setup(tmp_path)
    second = root / "2021" / "b.jpg"
    _jpeg(second)
    with faces.connect(write=True) as db:
        faces.media_id(db, str(second), kind="image", taken_at="2021-01-01T10:00:00",
                       width=64, height=48)
    assert PHOTO_SIZES["large"] == 1600
    with pytest.raises(ValueError):
        Photos(faces, [root], tmp_path / "c", immich_thumbs=tmp_path).prebuild()
    photos = Photos(faces, [root], tmp_path / "cache")
    lines = []
    counts = photos.prebuild(jobs=2, min_free=0, log=lines.append)
    assert counts == {"todo": 2, "made": 2, "failed": 0, "stopped": None}
    for p in photos.catalog().values():
        assert photos.cached(p, "large").exists() and photos.cached(p, "thumb").exists()
    assert Photos(faces, [root], tmp_path / "cache").prebuild(min_free=0, log=lines.append)["todo"] == 0
    # A thumbnail made after the large one needs no original.
    fresh = Photos(faces, [root], tmp_path / "cache3")
    photo = fresh.catalog()[mid]
    assert fresh.picture(photo, "large")
    pic.unlink()
    assert fresh.picture(photo, "thumb") == fresh.cached(photo, "thumb")


def test_prebuild_stops_at_night_and_on_a_full_disk(tmp_path):
    faces, root, _pic, _mid = _setup(tmp_path)
    photos = Photos(faces, [root], tmp_path / "cache")
    night = photos.prebuild(window="08:00-21:00", min_free=0, log=lambda m: None,
                            clock=lambda: time.struct_time((2026, 12, 13, 23, 0, 0, 6, 347, 0)))
    assert night["made"] == 0 and night["stopped"] == "outside 08:00-21:00"
    # minutes count: 08:10 is before an 08:30 start
    early = photos.prebuild(window="08:30-21:30", min_free=0, log=lambda m: None,
                            clock=lambda: time.struct_time((2026, 12, 14, 8, 10, 0, 0, 348, 0)))
    assert early["made"] == 0 and early["stopped"] == "outside 08:30-21:30"
    full = photos.prebuild(min_free=float("inf"), log=lambda m: None)
    assert full["made"] == 0 and full["stopped"] == "disk nearly full"
    day = photos.prebuild(window="08:30-21:30", min_free=0, log=lambda m: None,
                          clock=lambda: time.struct_time((2026, 12, 14, 21, 15, 0, 0, 348, 0)))
    assert day["made"] == 1


def test_prebuild_window_parsing_and_a_missing_cache_parent(tmp_path):
    assert parse_window("08:30-21:30") == (510, 1290)
    assert parse_window("8-21") == (480, 1260)
    assert parse_window("22:00-06:00") == (1320, 360)
    for bad in ("08:00", "25:00-26:00", "08:61-09:00", "x-y"):
        try:
            parse_window(bad)
        except ValueError:
            continue
        raise AssertionError(bad)
    faces, root, _pic, _mid = _setup(tmp_path)
    deep = tmp_path / "not" / "there" / "yet" / "cache"
    photos = Photos(faces, [root], deep)
    late = photos.prebuild(window="22:00-06:00", min_free=0, log=lambda m: None,
                           clock=lambda: time.struct_time((2026, 12, 14, 2, 0, 0, 0, 348, 0)))
    assert late["made"] == 1 and late["stopped"] is None


def test_prebuild_thumbs_only(tmp_path):
    faces, root, _pic, mid = _setup(tmp_path)
    photos = Photos(faces, [root], tmp_path / "cache")
    assert photos.prebuild(min_free=0, sizes=("thumb",), log=lambda m: None)["made"] == 1
    photo = photos.catalog()[mid]
    assert photos.cached(photo, "thumb").exists() and not photos.cached(photo, "large").exists()
    assert photos.prebuild(min_free=0, sizes=("thumb",), log=lambda m: None)["todo"] == 0
    assert photos.prebuild(min_free=0, log=lambda m: None)["todo"] == 1  # large still to make


def test_a_grid_burst_asks_the_faces_database_once(tmp_path):
    """Every grid thumbnail used to run the same full faces.version() query at once
    (the catalog's "checked at" never moved on when nothing changed, and nothing kept
    the queries from piling up): ~40 s a thumbnail. Now one request asks, the rest
    answer from the catalog they have, and an unchanged answer counts as fresh."""
    import concurrent.futures

    faces, root, _pic, mid = _setup(tmp_path)
    photos = Photos(faces, [root], tmp_path / "cache")
    real, calls = faces.version, []

    def slow():
        calls.append(1)
        time.sleep(0.3)
        return real()

    photos.version = slow
    assert mid in photos.catalog()
    calls.clear()
    v, cat, _ = photos._cache
    photos._cache = (v, cat, time.monotonic() - photos.REBUILD_EVERY - 1)
    start = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(50) as pool:
        got = list(pool.map(lambda _: photos.catalog(), range(200)))
    assert all(mid in g for g in got)
    assert len(calls) == 1
    assert time.monotonic() - start < 1.5
    photos.catalog()
    assert len(calls) == 1  # unchanged: fresh for another minute


def test_faces_version_is_asked_once_by_a_burst():
    import concurrent.futures
    import types

    from homevideo.site.server import App

    calls = []

    def version():
        calls.append(1)
        time.sleep(0.3)
        return (len(calls),)

    # (The reuse time as the site runs with it: the tests' own is 0, see below.)
    app = types.SimpleNamespace(VERSION_TTL=2.0, _version_cache=None,
                                _version_lock=threading.Lock(), _local=threading.local(),
                                faces=types.SimpleNamespace(version=version))

    def ask(_=None):
        return App.faces_version(app)

    assert ask() == (1,)
    app._version_cache = (time.monotonic() - app.VERSION_TTL - 1, (1,))
    with concurrent.futures.ThreadPoolExecutor(50) as pool:
        got = list(pool.map(ask, range(200)))
    assert len(calls) == 2  # one more query for the whole burst
    assert set(got) <= {(1,), (2,)}
    app._local.fresh = True  # a change made through the site: asks
    assert ask() == (3,)
    # With no reuse time (the tests, which write to the database themselves and
    # look right away) nobody goes on with an older answer while another asks.
    app._local.fresh = False
    app.VERSION_TTL = 0.0
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        got = list(pool.map(ask, range(4)))
    assert sorted(got) == [(4,), (5,), (6,), (7,)]


def test_a_television_gets_a_larger_picture_when_there_is_room(tmp_path, monkeypatch):
    """``screen``: the site's own, never Immich's; the usual large one while the disk is
    short of room; and gone with the photo."""
    from homevideo.site import photos as photos_mod
    asset = "0a1b2c3d-1111-2222-3333-444455556666"
    faces, root, _, mid = _setup(tmp_path, asset)
    preview = tmp_path / "thumbs" / "owner-1" / asset[:2] / asset[2:4] / f"{asset}_preview.jpeg"
    preview.parent.mkdir(parents=True)
    preview.write_bytes(b"\xff\xd8")
    photos = Photos(faces, [root], tmp_path / "cache", immich_thumbs=tmp_path / "thumbs")
    photo, made = photos.catalog()[mid], []
    real = photos_mod.make_jpeg
    monkeypatch.setattr(photos_mod, "make_jpeg", lambda src, out, edge: made.append(edge) or real(src, out, edge))
    monkeypatch.setattr(photos_mod, "SCREEN_FREE", 1 << 60)
    assert photos.picture(photo, "screen") == preview and made == []
    monkeypatch.setattr(photos_mod, "SCREEN_FREE", 0)
    screen = photos.picture(photo, "screen")
    assert screen == photos.cached(photo, "screen") and screen.exists() and made == [2880]
    monkeypatch.setattr(photos_mod, "SCREEN_FREE", 1 << 60)  # (one that is made stays in use)
    assert photos.picture(photo, "screen") == screen
    photos.forget(mid)
    assert not screen.exists()
