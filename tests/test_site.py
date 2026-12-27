import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

import pytest

from homevideo.site.library import Library, apply_edits, check_edit, date_label
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store
from http.server import ThreadingHTTPServer


def _clip(i, keyframe=True):
    c = {"index": i, "file": f"c{i:03d}.mp4", "start": 10.0 * i, "end": 10.0 * i + 10,
         "duration": 10.0}
    if i == 1:  # only a DV timestamp gives a time of day
        c.update(recorded_at="1996-09-14T10:20:30", recorded_at_source="dv-timestamp")
    if i == 2:
        c.update(recorded_at="1996-09-14T00:00:00", recorded_at_source="on-screen")
    if keyframe:
        c["keyframes"] = [f"keyframes/k{i}.jpg"]
    return c


def _tape(out, stem, events, scenes, media):
    folder = out / stem
    (folder / "keyframes").mkdir(parents=True)
    n = max(e["last_clip"] for e in events)
    for i in range(1, n + 1):
        (folder / "keyframes" / f"k{i}.jpg").write_bytes(b"\xff\xd8" + b"x" * (10 * i))
    (folder / "clips.json").write_text(json.dumps({
        "source": {"file": f"{stem}.mov"}, "clips": [_clip(i) for i in range(1, n + 1)],
        "events": events, "scenes": scenes, "scenes_dir": str(media / stem)}))
    (media / stem).mkdir(parents=True, exist_ok=True)
    for s in scenes:
        (media / stem / s["file"]).write_bytes(bytes(range(256)) * 4)


@pytest.fixture
def lib(tmp_path):
    out, media = tmp_path / "out", tmp_path / "media"
    _tape(out, "13", [
        {"event": 1, "first_clip": 1, "last_clip": 2, "title": "Birthday cake",
         "description": "Candles."},
        {"event": 2, "first_clip": 3, "last_clip": 3, "title": "Blank or noise"},
        {"event": 3, "first_clip": 4, "last_clip": 4, "title": "Broken"},
    ], [
        {"scene": 1, "file": "13_scene001.mp4", "first_clip": 1, "last_clip": 2,
         "date": "1996-09-14", "date_source": "on-screen", "people": ["Gilbert"],
         "tags": ["People/Gilbert", "Occasion/Birthday", "Tape/13"],
         "source": {"file": "13.mov", "start": 10.0, "end": 30.0}},
        {"scene": 2, "file": "13_scene002.mp4", "first_clip": 3, "last_clip": 3,
         "date": None, "date_estimate": {"date": "1994-01-01", "precision": "guess"},
         "people": [], "tags": ["Tape/13", "Date/Undated"]},
        {"scene": 3, "file": "13_scene003.mp4", "first_clip": 4, "last_clip": 4,
         "problem": "different stream settings"},
    ], media)
    _tape(out, "#1", [{"event": 1, "first_clip": 1, "last_clip": 1, "title": "TV"}],
          [{"scene": 1, "file": "x.mp4", "first_clip": 1, "last_clip": 1}], media)
    library = Library(out, exclude=["#1"])
    library.refresh()
    return library


def test_library_reads_written_scenes_only(lib):
    assert sorted(lib.scenes) == ["13:1", "13:2"]
    s = lib.scenes["13:1"]
    assert s["people"] == ["Gilbert"] and s["occasions"] == ["Birthday"]
    assert s["clip_offsets"] == [0.0, 10.0] and s["duration"] == 20.0
    assert s["clip_durations"] == [10.0, 10.0]
    # One keyframe per clip, in the middle of it (batch's keyframe_times).
    assert s["frames"] == [[5.0, 0], [15.0, 1]] and len(s["_frames"]) == 2
    assert s["clip_clock"] == ["1996-09-14T10:20:30", None]
    assert s["cover"] == 1  # the larger keyframe
    assert s["_video"].name == "13_scene001.mp4"
    shown = apply_edits(s, {})
    assert shown["date_label"] == "Sep 14, 1996" and shown["year"] == 1996
    assert not shown["approximate"] and "_video" not in shown
    guess = apply_edits(lib.scenes["13:2"], {})
    assert guess["blank"] and guess["year"] is None and guess["date_label"] == "Date unknown"


def test_reload_only_when_a_manifest_changes(lib):
    lib.min_interval = 0
    assert lib.refresh() is False
    path = lib.out_root / "13" / "clips.json"
    data = json.loads(path.read_text())
    data["events"][0]["title"] = "Birthday party"
    path.write_text(json.dumps(data))
    assert lib.refresh() is True
    assert lib.scenes["13:1"]["title"] == "Birthday party"
    # Half-written manifest: the tape keeps its scenes until it reads again.
    path.write_text('{"clips": [')
    assert lib.refresh() is False and "13:1" in lib.scenes
    data["events"][0]["title"] = "Birthday party, take two"
    path.write_text(json.dumps(data))
    os.utime(path, ns=(time.time_ns(), time.time_ns() + 1_000_000))
    assert lib.refresh() is True
    assert lib.scenes["13:1"]["title"] == "Birthday party, take two"
    # Within min_interval nothing is looked at again.
    lib.min_interval = 60
    path.write_text(json.dumps({**data, "scenes": []}))
    assert lib.refresh() is False and "13:1" in lib.scenes


def test_edits_layer_over_pipeline(lib):
    s = lib.scenes["13:2"]
    shown = apply_edits(s, {"date": "1995-07", "title": "Pool party", "people": ["Imogen"]})
    assert shown["date_label"] == "Jul 1995" and shown["year"] == 1995
    assert shown["title"] == "Pool party" and not shown["blank"]
    assert shown["edited"] == ["date", "people", "title"]
    approx = apply_edits(s, {"date": "1995", "date_approximate": True})
    assert approx["date_label"] == "about 1995" and approx["approximate"]
    assert date_label("1996-09-14", "before") == "before Sep 14, 1996"


@pytest.mark.parametrize("field,value", [
    ("date", "1996-13-01"), ("date", "96"), ("people", "Gilbert"), ("people", [""]),
    ("title", "x" * 201), ("secret", "x"), ("date_approximate", "yes")])
def test_bad_edits_are_refused(field, value):
    with pytest.raises(ValueError):
        check_edit(field, value)


def test_gps_is_read_from_numbers_links_and_degrees():
    from homevideo.site.library import parse_gps

    assert parse_gps("34.1478, -118.1445") == [34.1478, -118.1445]
    assert parse_gps("https://www.google.com/maps/place/x/@34.1478,-118.1445,17z") == \
        [34.1478, -118.1445]
    assert parse_gps("https://maps.apple.com/?ll=34.15,-118.14&q=Pin") == [34.15, -118.14]
    assert parse_gps("34°08'52.1\"N 118°08'40.2\"W") == [34.147806, -118.1445]
    for bad in ("Pasadena", "95, 10", "45N 10N"):
        with pytest.raises(ValueError):
            parse_gps(bad)
    assert check_edit("gps", "") is None


def test_edit_cleanup():
    assert check_edit("people", [" Gilbert ", "gilbert", "Imogen"]) == ["Gilbert", "Imogen"]
    assert check_edit("date", "") is None


def test_store_history_and_logins(tmp_path):
    store = Store(tmp_path / "s.db")
    store.set_user("Walt", "Walt", "longpassword")
    assert store.check_login("walt", "longpassword")["display_name"] == "Walt"
    assert store.check_login("walt", "wrong") is None
    token = store.new_session("walt")
    assert store.session_user(token)["username"] == "walt"
    store.set_user("walt", "Walt", "newpassword1")  # new password signs out
    assert store.session_user(token) is None
    assert store.add_edits("13:1", {"title": "A", "people": None}, "walt") == 1
    assert store.add_edits("13:1", {"title": "A"}, "walt") == 0
    store.add_edits("13:1", {"title": None}, "walt")
    assert store.current_edits() == {}
    assert [h["value"] for h in store.history("13:1")] == [None, "A"]
    cid = store.add_comment("13:1", "walt", " hi ")
    assert store.comments()["13:1"][0]["text"] == "hi"
    assert not store.delete_comment(cid, "ben") and store.delete_comment(cid, "walt")


@pytest.fixture
def server(lib, tmp_path):
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.set_user("viewer", "Viewer", "testpassword", can_edit=False)
    store.update_user("ben", is_admin=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(lib, store)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _client():
    jar = CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))

    def call(url, method="GET", body=None, headers=None, fetch=True):
        h = dict(headers or {})
        if fetch:
            h["X-Requested-With"] = "fetch"
        data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
        if data and not isinstance(body, bytes):
            h["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, method=method, headers=h)
        try:
            with opener.open(req) as r:
                return r.status, r.headers, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers, e.read()
    return call


def test_api_needs_login_and_checks_edits(server):
    call = _client()
    assert call(server + "/api/library")[0] == 401
    assert call(server + "/media/video/13%3A1")[0] == 401
    assert call(server + "/api/login", "POST", {"username": "ben", "password": "x"})[0] == 401
    # A form on another site cannot add the header.
    assert call(server + "/api/login", "POST", {"username": "ben", "password": "testpassword"},
                fetch=False)[0] == 403
    status, headers, _ = call(server + "/api/login", "POST",
                              {"username": "Ben", "password": "testpassword"})
    assert status == 200 and "HttpOnly" in headers["Set-Cookie"]
    status, _, body = call(server + "/api/library")
    scenes = {s["id"]: s for s in json.loads(body)["scenes"]}
    assert set(scenes) == {"13:1", "13:2"}
    status, _, body = call(server + "/api/scenes/13%3A1", "PATCH",
                           {"people": ["Gilbert", "Imogen"], "date": "1996-09-13",
                            "date_approximate": False})
    shown = json.loads(body)
    assert status == 200 and shown["people"] == ["Gilbert", "Imogen"]
    assert shown["date_label"] == "Sep 13, 1996"
    assert call(server + "/api/scenes/13%3A1", "PATCH", {"date": "soon"})[0] == 400
    assert call(server + "/api/scenes/nope", "PATCH", {"title": "x"})[0] == 404
    # Setting a field back to the pipeline's value removes the edit.
    _, _, body = call(server + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"]})
    assert "people" not in json.loads(body)["edited"]
    _, _, body = call(server + "/api/scenes/13%3A1/comments", "POST", {"text": "That is me!"})
    assert json.loads(body)["comments"][0]["display_name"] == "Ben"
    _, _, body = call(server + "/api/scenes/13%3A2", "PATCH",
                      {"area": "Pasadena, California", "gps": "34.1478, -118.1445", "location": ""})
    shown = json.loads(body)
    assert shown["area"] == "Pasadena, California" and shown["gps"] == [34.1478, -118.1445]
    assert sorted(shown["edited"]) == ["area", "gps"]
    _, _, body = call(server + "/api/edits")
    assert json.loads(body) == {
        "13:1": {"date": "1996-09-13", "date_approximate": False},
        "13:2": {"area": "Pasadena, California", "gps": [34.1478, -118.1445]}}


def test_welcome_links_set_a_password_once(tmp_path):
    store = Store(tmp_path / "s.db")
    store.add_user("Walt", "Walt Calloway")
    assert store.check_login("walt", "") is None  # no password yet: can't sign in
    first = store.new_invite("walt", "ben")
    token = store.new_invite("walt", "ben")
    assert store.invite_user(first) is None  # a new link replaces the old one
    assert store.invite_user(token)["display_name"] == "Walt Calloway"
    with pytest.raises(ValueError):
        store.redeem_invite(token, "short")
    assert store.redeem_invite(token, "a long password") == "walt"
    assert store.redeem_invite(token, "another password") is None  # works once
    assert store.check_login("walt", "a long password")["username"] == "walt"
    reset = store.new_invite("walt", "ben")
    store.set_password("walt", "changed it myself")
    assert store.invite_user(reset) is None  # a password change cancels open links
    reset = store.new_invite("walt", "ben")
    store.set_user("walt", "Walt Calloway", "set from the command line")
    assert store.invite_user(reset) is None
    expired = store.new_invite("walt", "ben", days=-1)
    assert store.invite_user(expired) is None
    session = store.new_session("walt")
    store.update_user("walt", disabled=True)
    assert store.session_user(session) is None
    assert store.check_login("walt", "set from the command line") is None
    with pytest.raises(ValueError):
        store.new_invite("walt")
    with pytest.raises(ValueError):
        store.add_user("walt", "Again")


def test_an_old_database_gains_the_new_columns(tmp_path):
    import sqlite3
    db = sqlite3.connect(tmp_path / "old.db")
    db.execute("CREATE TABLE users (username TEXT PRIMARY KEY, display_name TEXT NOT NULL,"
               " password_hash TEXT NOT NULL, can_edit INTEGER NOT NULL DEFAULT 1,"
               " created_at REAL NOT NULL)")
    db.commit()
    db.close()
    store = Store(tmp_path / "old.db")
    store.set_user("ben", "Ben", "testpassword")
    assert store.users()[0]["is_admin"] == 0


def test_admin_invites_and_manages_logins(server):
    admin, other, guest = _client(), _client(), _client()
    admin(server + "/api/login", "POST", {"username": "ben", "password": "testpassword"})
    other(server + "/api/login", "POST", {"username": "viewer", "password": "testpassword"})
    _, _, body = admin(server + "/api/me")
    assert json.loads(body)["user"]["is_admin"] is True
    assert other(server + "/api/admin/users")[0] == 403
    assert other(server + "/api/admin/users", "POST",
                 {"username": "x", "display_name": "X"})[0] == 403
    status, _, body = admin(server + "/api/admin/users", "POST",
                            {"username": "Flora", "display_name": "Phoebe Ellsworth"})
    assert status == 200 and json.loads(body)["user"]["has_password"] == 0
    status, _, body = admin(server + "/api/admin/users/flora/invite", "POST")
    link = json.loads(body)["link"]
    assert status == 200 and link.startswith(server + "/#welcome=")
    token = link.split("=", 1)[1]
    _, _, body = guest(server + f"/api/invite/{token}")
    assert json.loads(body)["display_name"] == "Phoebe Ellsworth"
    assert guest(server + f"/api/invite/{token}", "POST", {"password": "x"})[0] == 400
    status, headers, body = guest(server + f"/api/invite/{token}", "POST",
                                  {"password": "a long password"})
    assert status == 200 and json.loads(body)["user"]["username"] == "flora"
    assert "HttpOnly" in headers["Set-Cookie"]
    assert guest(server + "/api/library")[0] == 200  # signed in straight away
    assert guest(server + f"/api/invite/{token}")[0] == 404  # used up
    # Change your own password: needs the current one, keeps this device signed in.
    assert guest(server + "/api/password", "POST",
                 {"current": "wrong", "new": "brand new password"})[0] == 403
    assert guest(server + "/api/password", "POST",
                 {"current": "a long password", "new": "brand new password"})[0] == 200
    assert guest(server + "/api/library")[0] == 200
    # Admin turns the login off: it is signed out at once.
    assert admin(server + "/api/admin/users/flora", "PATCH", {"can_edit": False})[0] == 200
    assert admin(server + "/api/admin/users/flora", "PATCH", {"disabled": True})[0] == 200
    assert guest(server + "/api/library")[0] == 401
    assert guest(server + "/api/login", "POST",
                 {"username": "flora", "password": "brand new password"})[0] == 401
    assert admin(server + "/api/admin/users/ben", "PATCH", {"disabled": True})[0] == 400
    assert admin(server + "/api/admin/users/nope", "PATCH", {"disabled": True})[0] == 404
    _, _, body = admin(server + "/api/admin/users")
    users = {u["username"]: u for u in json.loads(body)["users"]}
    assert users["flora"]["disabled"] == 1 and users["flora"]["can_edit"] == 0
    assert "password_hash" not in users["flora"]


def test_view_only_login_cannot_edit(server):
    call = _client()
    call(server + "/api/login", "POST", {"username": "viewer", "password": "testpassword"})
    assert call(server + "/api/scenes/13%3A1", "PATCH", {"title": "x"})[0] == 403
    assert call(server + "/api/scenes/13%3A1/comments", "POST", {"text": "hi"})[0] == 200


def test_video_ranges_and_thumbs(server):
    call = _client()
    call(server + "/api/login", "POST", {"username": "ben", "password": "testpassword"})
    status, headers, body = call(server + "/media/video/13%3A1", headers={"Range": "bytes=10-19"})
    assert status == 206 and body == bytes(range(10, 20))
    assert headers["Content-Range"] == "bytes 10-19/1024"
    status, _, body = call(server + "/media/video/13%3A1", headers={"Range": "bytes=-4"})
    assert status == 206 and body == bytes(range(252, 256))
    assert call(server + "/media/video/13%3A1", headers={"Range": "bytes=5000-"})[0] == 416
    status, headers, body = call(server + "/media/video/13%3A1")
    assert status == 200 and len(body) == 1024 and headers["Accept-Ranges"] == "bytes"
    # A download that was cut off carries on while the file is the same, and starts over when it isn't.
    rest = {"Range": "bytes=1000-", "If-Range": headers["ETag"]}
    assert call(server + "/media/video/13%3A1", headers=rest)[0] == 206
    status, headers, body = call(server + "/media/video/13%3A1", headers={**rest, "If-Range": '"another"'})
    assert status == 200 and len(body) == 1024 and "Content-Range" not in headers
    status, headers, body = call(server + "/media/thumb/13%3A1/1")
    assert status == 200 and headers["Content-Type"] == "image/jpeg"
    assert call(server + "/media/frame/13%3A1/1")[0] == 200
    assert call(server + "/media/frame/13%3A1/2")[0] == 404
    assert call(server + "/media/thumb/13%3A1/7")[0] == 404
    assert call(server + "/static/..%2Fserver.py")[0] == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_search_parser():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {parseQuery} = await import(process.argv[1]);
const vocab = {people: ["Gilbert", "Ben Calloway", "Josephine Calloway", "Phoebe Ellsworth", "Imogen"],
  aliases: {Flora: "Phoebe Ellsworth"}, occasions: ["Birthday", "Christmas"],
  activities: ["Swimming", "Lake"], tapes: ["02a", "13", "VHS 2", "VHS 4"]};
const out = {};
for (const q of ["Gilbert birthday 1990s", "ben calloway christmas 95", "flora's xmas",
                 "tape 13 pool summer", "vhs 2", "gil", "1994-1996 lake house", "\\"lake house\\"",
                 "t2a", "videos of Josephine in the 80s", "undated"])
  out[q] = parseQuery(q, vocab).map(p => p.kind + ":" + p.value);
console.log(JSON.stringify(out));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    out = json.loads(res.stdout)
    assert out["Gilbert birthday 1990s"] == ["people:Gilbert", "occasions:Birthday", "decades:1990s"]
    assert out["ben calloway christmas 95"] == ["people:Ben Calloway", "occasions:Christmas",
                                                "text:95"]
    assert out["flora's xmas"] == ["people:Phoebe Ellsworth", "occasions:Christmas"]
    assert out["tape 13 pool summer"] == ["tapes:13", "activities:Swimming", "seasons:Summer"]
    assert out["vhs 2"] == ["tapes:VHS 2"]
    assert out["gil"] == ["people:Gilbert"]
    assert out["1994-1996 lake house"] == ["years:1994", "years:1995", "years:1996",
                                           "activities:Lake", "text:house"]
    assert out['"lake house"'] == ["text:lake house"]
    assert out["t2a"] == ["tapes:02a"]
    assert out["videos of Josephine in the 80s"] == ["people:Josephine Calloway", "decades:1980s"]
    assert out["undated"] == ["status:Date unknown"]


def test_each_request_closes_its_database_connection(server, monkeypatch):
    # Every request runs on a new thread; its connection must be closed when the
    # request ends, not left for garbage collection (that ran the live server out
    # of file descriptors and broke covers and videos).
    import sqlite3
    opened = []
    real = sqlite3.connect

    class Tracked(sqlite3.Connection):
        closed = False

        def close(self):
            self.closed = True
            super().close()

    def connect(*args, **kwargs):
        conn = real(*args, factory=Tracked, **kwargs)
        opened.append(conn)  # a strong reference: only an explicit close counts
        return conn

    monkeypatch.setattr(sqlite3, "connect", connect)
    call = _client()
    call(server + "/api/login", "POST", {"username": "ben", "password": "testpassword"})
    for _ in range(20):
        assert call(server + "/media/thumb/13%3A1/0")[0] == 200
    deadline = time.time() + 5
    while time.time() < deadline and not all(c.closed for c in opened):
        time.sleep(0.05)
    assert len(opened) >= 20
    assert all(c.closed for c in opened)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_one_library_kinds():
    """Photos sit in the same grid as videos: a Type facet, "photos of" in search
    (only when there is more than one kind), and rows shaped like scenes."""
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {parseQuery, matches, sceneValues, itemRow} = await import(process.argv[1]);
const both = {people: ["Josephine Calloway"], kinds: ["Videos", "Photos"]};
const one = {people: ["Josephine Calloway"], kinds: ["Videos"]};
const photo = itemRow({key: "photo:7", kind: "photo", id: 7, date: "2019-07-04T10:00:00",
                       people: ["Josephine Calloway"], w: 64, h: 48});
const video = {id: "13:1", tape: "13", scene: 1, title: "Lake", description: "", setting: "",
  location: "", people: ["Josephine Calloway"], occasions: [], activities: [], year: 1994,
  decade: "1990s", date: "1994-07-04", comments: [], edited: []};
const f = k => Object.fromEntries(["kinds", "people", "occasions", "activities", "areas",
  "decades", "years", "seasons", "tapes", "status"].map(x => [x, new Set(x === "kinds" ? k : [])]));
console.log(JSON.stringify({
  both: parseQuery("photos of josephine", both).map(p => p.kind + ":" + p.value),
  one: parseQuery("videos of josephine", one).map(p => p.kind + ":" + p.value),
  row: [photo.id, photo.mid, photo.year, photo.decade, photo.date_label, photo.tape],
  kinds: [sceneValues(photo, "kinds"), sceneValues(video, "kinds"), sceneValues(photo, "status"),
          sceneValues(photo, "seasons"), sceneValues(photo, "tapes")],
  match: [matches(photo, f(["Photos"]), []), matches(video, f(["Photos"]), []),
          matches(photo, f([]), ["josephine"])],
  doc: (d => [d.id, d.mid, d.title, d.year, d.date_label, sceneValues(d, "kinds"),
              matches(d, f([]), ["harbor"])])(
    itemRow({key: "doc:3", kind: "document", id: 3, title: "Harbor pass", date: "1952-05",
             approximate: true, people: ["Gilbert Calloway"], files: [{n: 0}]})),
}));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    out = json.loads(res.stdout)
    assert out["both"] == ["kinds:Photos", "people:Josephine Calloway"]
    assert out["one"] == ["people:Josephine Calloway"]  # one kind: "videos" is just a word
    assert out["row"] == ["photo:7", 7, 2019, "2010s", "Jul 4, 2019", None]
    assert out["kinds"] == [["Photos"], ["Videos"], [], ["Summer"], []]
    assert out["match"] == [True, False, True]
    assert out["doc"] == ["doc:3", 3, "Harbor pass", 1952, "About May 1952",
                          ["Documents"], True]


def test_sessions_renew_while_used(tmp_path, monkeypatch):
    import homevideo.site.store as store_mod
    store = Store(tmp_path / "s.db")
    store.set_user("flora", "Flora", "testpassword")
    token = store.new_session("flora")
    clock = [time.time()]
    monkeypatch.setattr(store_mod.time, "time", lambda: clock[0])
    clock[0] += 80 * 86400  # used after 80 days...
    assert store.session_user(token)["username"] == "flora"
    clock[0] += 80 * 86400  # ...so still good 160 days in
    assert store.session_user(token) is not None
    clock[0] += 91 * 86400  # unused for 91 days: gone
    assert store.session_user(token) is None


def test_a_refused_request_body_is_not_read_as_the_next_request(server):
    import http.client
    from urllib.parse import urlparse

    u = urlparse(server)
    conn = http.client.HTTPConnection(u.hostname, u.port)
    body = json.dumps({"text": "hello"})
    # Refused before the body is read (no X-Requested-With): the server closes
    # the connection rather than read {"text": ...} as the next request line.
    conn.request("POST", "/api/scenes/13%3A1/comments", body,
                 {"Content-Type": "application/json"})
    r = conn.getresponse()
    assert r.status == 403
    r.read()
    conn.request("GET", "/api/me")
    assert conn.getresponse().status == 200  # not 400 "Bad request syntax"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_search_finds_people_named_only_on_faces():
    """"jed pruitt" finds a video whose face is named but whose People list isn't."""
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {parseQuery, matches, sceneValues} = await import(process.argv[1]);
const video = {id: "06:3", tape: "06", title: "Birthday cake", description: "", setting: "",
  location: "", people: ["Ira Pruitt"], on_faces: ["ira pruitt", "Jed Pruitt"], occasions: [],
  activities: [], year: 1998, decade: "1990s", comments: [], edited: []};
const vocab = {people: [...new Set(sceneValues(video, "people"))]};
const f = p => Object.fromEntries(["kinds", "people", "occasions", "activities", "areas",
  "decades", "years", "seasons", "tapes", "status"].map(x => [x, new Set(x === "people" ? p : [])]));
console.log(JSON.stringify({
  people: sceneValues(video, "people"),
  parsed: parseQuery("jed pruitt", vocab).map(p => p.kind + ":" + p.value),
  filter: matches(video, f(["Jed Pruitt"]), []),
  words: matches(video, f([]), ["jed", "pruitt"]),
  status: sceneValues(video, "status"),
}));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    out = json.loads(res.stdout)
    assert out["people"] == ["Ira Pruitt", "Jed Pruitt"]
    assert out["parsed"] == ["people:Jed Pruitt"]
    assert out["filter"] is True and out["words"] is True


def test_cards_use_first_names_unless_two_people_share_one():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {shortNamesOf} = await import(process.argv[1]);
console.log(JSON.stringify([...shortNamesOf(["Josephine Calloway", "Ben Calloway", "Phoebe Ellsworth",
  "Phoebe Smith", "Pepper"])]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    assert dict(json.loads(res.stdout)) == {
        "Josephine Calloway": "Josephine", "Ben Calloway": "Ben", "Phoebe Ellsworth": "Phoebe Ellsworth",
        "Phoebe Smith": "Phoebe Smith", "Pepper": "Pepper"}


def test_an_address_names_one_place_for_the_back_button():
    """Moving between places (People, a person, the tree, Help label, an opened photo)
    is a step Back can undo; moving inside one (the next photo, the tree drawn around
    someone else) is not."""
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {sigOf} = await import(process.argv[1]);
const sig = h => sigOf(new URLSearchParams(h));
console.log(JSON.stringify(["", "view=people", "person=Gilbert", "person=Imogen", "group=7",
  "view=loose", "tree=Gilbert", "tree=Imogen", "view=help", "item=doc:2", "item=doc:3",
  "person=Gilbert&item=photo:3", "view=changes", "view=extras", "view=sharing", "view=server",
  "view=movies", "movie=m1", "movie=m2", "movie=m1&play=m1", "movie=m1&play=x1-0a0a0a0a",
  "view=tv", "show=s7", "show=s7&season=2", "show=s7&play=e1", "show=s7&play=e2"].map(sig)));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    assert json.loads(res.stdout) == [
        "home", "people", "person:Gilbert", "person:Imogen", "group:7", "loose", "tree", "tree",
        "help", "home|item", "home|item", "person:Gilbert|item", "changes", "extras", "manage", "manage",
        "movies", "movie:m1", "movie:m2", "movie:m1|play", "movie:m1|play",
        "tv", "show:s7", "show:s7", "show:s7|play", "show:s7|play"]


def test_names_offered_for_a_face_fit_the_video():
    """The names offered for a face: the suggestion, the people in the video, then the
    tape's regulars. A pet, or someone not born when it was filmed, is never offered,
    wherever the name comes from; only the name the face already has stays. Each name
    comes with the id of the person the People list knows by it."""
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {faceNames} = await import(process.argv[1]);
const known = [{name: "Gilbert", born: "1926", id: 4}, {name: "Rex", pet: true}, {name: "Wendy", born: "2004"},
  {name: "Walt", born: "1991", id: 9}, {name: "Imogen"}];
const scenes = [{tape: "13", people: ["Gilbert", "Rex", "Walt"]}, {tape: "13", people: ["Walt", "Wendy"]},
  {tape: "14", people: ["Imogen", "Gilbert", "Typed By Hand"]}, {tape: "14", people: ["Imogen"]}, {tape: "14", people: ["Imogen"]}];
const scene = {tape: "13", year: 1996, people: ["Walt", "Rex"]};
const ask = more => { const r = faceNames({scene, scenes, known, ...more}); return [r.hint, r.names.map(c => c.name + (c.note ? ` (${c.note})` : ""))]; };
console.log(JSON.stringify([
  ask({onFaces: ["Gilbert", "Wendy"]}),
  ask({suggest: "Wendy"}),
  ask({suggest: "Imogen", most: 2}),
  ask({suggest: "Gilbert", current: "Rex"}),
  faceNames({scene: {...scene, approximate: true, year: 2002}, scenes, known}).names.map(c => c.name),
  faceNames({scene: {...scene, date_precision: "guess"}, scenes, known}).names.map(c => c.name),
  faceNames({scene, scenes, known}).names.map(c => c.id),
]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    assert json.loads(res.stdout) == [
        # In the video first (not the pet on its People, nor the face named for someone
        # born later), then the tape's, then the rest by how often they are filmed.
        [None, ["Walt (in this video)", "Gilbert (in this video)", "Imogen", "Typed By Hand"]],
        # A suggestion that cannot be right is not put as the question.
        [None, ["Walt (in this video)", "Gilbert (on this tape)", "Imogen", "Typed By Hand"]],
        ["Imogen", ["Imogen (looks like them)", "Walt (in this video)"]],
        # A face that has a name is not asked "is this ...?", and keeps the name it has.
        [None, ["Rex", "Walt (in this video)", "Gilbert (on this tape)", "Imogen", "Typed By Hand"]],
        # An estimated date may be a few years out; a placeholder date rules nobody out.
        ["Walt", "Gilbert", "Wendy", "Imogen", "Typed By Hand"],
        ["Walt", "Gilbert", "Wendy", "Imogen", "Typed By Hand"],
        # Each says who it is where the People list knows them (a name only typed: nobody).
        [9, 4, None, None],
    ]


def test_what_the_page_says_of_sharing_is_what_the_server_does():
    """The Manage page counts with its own copy of the rules (search.js seesIt): the
    same answer as the server's (access.py) for every kind, rule and login."""
    from homevideo.site.access import Access
    users = [{"username": "walt", "is_admin": 0}, {"username": "flora", "is_admin": 1}]
    rules = [None, {"level": "private", "logins": ["ben"]}, {"level": "logins", "logins": ["ben", "walt"]},
             {"level": "family", "logins": []}]
    kinds = {"scene": "video", "photo": "photo", "doc": "document", "recipe": "recipe"}
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {SHARING, seesIt, sharedWith} = await import(process.argv[1]);
const [users, rules, kinds] = JSON.parse(process.argv[2]);
SHARING.photos = true;
console.log(JSON.stringify([
  Object.values(kinds).map(kind => rules.map(visibility => users.map(u => seesIt(u, {kind, visibility})))),
  Object.values(kinds).map(kind => rules.map(visibility => sharedWith({kind, visibility}))),
  (SHARING.photos = false, users.map(u => seesIt(u, {kind: "photo", visibility: rules[3]})))]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js), json.dumps([users, rules, kinds])],
                         capture_output=True, text=True, check=True)
    sees, words, off = json.loads(res.stdout)
    assert sees == [[[Access({f"{k}:1": r} if r else {}, u).can_see(f"{k}:1") for u in users]
                     for r in rules] for k in kinds]
    assert words[0] == ["Everyone", "Not shared", "Chosen people", "Everyone"]
    assert words[1] == words[2] == words[3] == ["Not shared", "Not shared", "Chosen people", "Everyone"]
    assert off == [False, True]


def test_home_and_the_library_are_two_places():
    """A bare address is Home; the library is asked for by name (lib), a search or a
    filter, and going from one to the other is a step Back takes back."""
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {sigOf} = await import(process.argv[1]);
console.log(JSON.stringify(["", "sort=new", "lib=1", "q=beach", "people=Gilbert", "decades=1990s",
  "lib=1&view=people", "scene=02:5", "lib=1&filters=1"].map(h => sigOf(new URLSearchParams(h)))));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    assert json.loads(res.stdout) == ["home", "home", "library", "library", "library",
                                      "library", "people", "home", "library|filters"]


def test_on_this_day_picks_the_day_then_the_days_around_it():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {onThisDay} = await import(process.argv[1]);
const row = (id, date, more = {}) => ({id, date, year: +date.slice(0, 4), date_precision: "day", ...more});
const all = [row("a", "1994-12-15"), row("b", "1991-12-15", {kind: "photo"}), row("c", "1991-12-15"),
  row("d", "1996-12-17"), row("e", "1995-12-15", {approximate: true}),
  row("f", "1993-12", {date_precision: "month"}), row("g", "2026-12-15"),
  ...[1, 2, 3, 4].map(i => row("p" + i, "1999-12-15", {kind: "photo"}))];
const day = d => { const r = onThisDay(all, new Date(2026, 11, d)); return [r.exact, r.list.map(x => x.id)]; };
console.log(JSON.stringify([day(15), day(18), day(25), onThisDay(all, new Date(2027, 0, 1)).list.length]));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    assert json.loads(res.stdout) == [
        # The day itself: oldest year first, the video before the photo, three a year;
        # guesses, month-only dates and this year's own are left out.
        [True, ["c", "b", "a", "p1", "p2", "p3"]],
        [False, ["c", "b", "a", "d", "p1", "p2", "p3"]],  # nothing on the 18th: within three days
        [False, []], 0]


def test_typed_dates_are_read_as_partial_dates():
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {partialDate} = await import(process.argv[1]);
const read = t => { const r = partialDate(t); return r && (r.about ? "~" : "") + r.date; };
console.log(JSON.stringify(["1967", "1967-5", "1967-05-17", "5/17/1967", "5/1967", "May 1967", "may 17, 1967",
  "17 May 1967", "Sept. 5th, 1920", "about 1920", "c. March 1941", "~1916", "",
  "sometime", "13/1967", "2/30/1967", "May", "61", "Mayhem 1967"].map(read)));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    assert json.loads(res.stdout) == [
        "1967", "1967-05", "1967-05-17", "1967-05-17", "1967-05", "1967-05", "1967-05-17",
        "1967-05-17", "1920-09-05", "~1920", "~1941-03", "~1916", "",  # empty: no date
        None, None, None, None, None, None]  # unreadable: asked again


def test_session_cookie_names_old_and_new(server):
    """The session cookie is homevideo_session; apps and browsers from before the
    rename still find and send family_session, and the server says who it is."""
    call = _client()
    status, headers, _ = call(server + "/api/login", "POST",
                              {"username": "ben", "password": "testpassword"})
    assert status == 200
    lines = headers.get_all("Set-Cookie")
    names = [line.split("=", 1)[0] for line in lines]
    assert names == ["homevideo_session", "family_session"]
    token = lines[0].split("=", 1)[1].split(";", 1)[0]
    assert lines[1].split("=", 1)[1].split(";", 1)[0] == token
    assert all("HttpOnly" in line for line in lines)
    assert headers["Server"].startswith("homevideo/")
    bare = _client()
    for name in ("homevideo_session", "family_session"):
        status, _, body = bare(server + "/api/me", headers={"Cookie": f"{name}={token}"})
        assert status == 200 and json.loads(body)["user"]["username"] == "ben"
    assert json.loads(bare(server + "/api/me", headers={"Cookie": "family_session="})[2])["user"] is None
    status, headers, _ = call(server + "/api/logout", "POST")
    assert status == 200
    assert all("Max-Age=0" in line for line in headers.get_all("Set-Cookie"))
    assert call(server + "/api/library")[0] == 401
