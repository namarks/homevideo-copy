"""A login that has movies and TV shows only: it can watch, and nothing else here is
there for it, whoever that is shared with, in the page and in the apps alike."""

import json
import re
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

from conftest import needs_ffmpeg
from homevideo.site import demo
from homevideo.site.__main__ import main
from homevideo.site.access import Access
from homevideo.site.server import make_handler
from homevideo.site.store import Store
from homevideo.site.web import routes
from homevideo.site.web.moviesonly import MoviesOnly

from test_site import _client
from test_site_media import media  # noqa: F401  (fixture)

JS = Path(__file__).parents[1] / "src/homevideo/site/static/js"
# Every address the site says it answers ("PATCH, DELETE /api/discs/<n>" is two).
ROUTES = [(method, path) for methods, path in re.findall(
    r"^    ((?:GET|POST|PATCH|DELETE)(?:, (?:PATCH|DELETE))*) +(/\S*)", routes.__doc__, re.M)
    for method in methods.split(", ")]
# What such a login is answered, as the routes are written there. (Before anyone is signed
# in, or to sign in and out: the first group.)
OPEN = {("GET", "/"), ("GET", "/static/<file>"), ("GET", "/static/v/<version>/<file>"), ("GET", "/api/version"),
        ("GET", "/api/me"), ("POST", "/api/login"), ("POST", "/api/logout"), ("GET", "/api/invite/<token>"),
        ("POST", "/api/invite/<token>")}
THEIRS = {
    ("GET", "/api/library"), ("GET", "/api/items"), ("GET", "/api/collections"),  # (empty)
    ("POST", "/api/password"), ("POST", "/api/reports"), ("GET", "/api/progress"), ("POST", "/api/progress"),
    ("GET", "/api/media"), ("GET", "/api/media/series/<id>"), ("GET", "/api/media/movie/<id>"),
    ("GET", "/api/media/<id>/download"), ("POST", "/api/media/<id>/download"), ("GET", "/api/media/<id>/stream"),
    ("GET", "/media/file/<id>"), ("GET", "/media/still/<id>/<n>"), ("GET", "/media/download/<id>"),
    ("GET", "/media/stream/<id>/<key>/<file>"), ("GET", "/media/art/<id>/<kind>"),
    ("GET", "/api/discs"), ("GET", "/api/requests/search?kind=movie|tv&name="), ("GET", "/api/requests/poster/<kind>/<id>"),
    ("POST", "/api/requests"), ("POST", "/api/requests/<n>"), ("GET", "/media/disc/<n>"), ("GET", "/media/request/<n>")}
GONE = {"error": "not found", "movies_only": True}


@pytest.fixture
def site(tmp_path, media):  # noqa: F811
    """The demo library, with movies: Ben looks after it, Walt may edit, Guest may look."""
    app = demo.demo_app(demo.build(tmp_path / "demo"))
    app.media = media
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", app
    httpd.shutdown()


def _sign_in(base, name):
    call = _client()

    def ask(path, method="GET", body=None, **more):
        status, headers, data = call(base + path, method, body, **more)
        return status, json.loads(data) if data and "json" in (headers["Content-Type"] or "") else data, headers
    assert ask("/api/login", "POST", {"username": name, "password": demo.PASSWORD})[0] == 200
    return ask


def _keep_to_movies(ask, login="walt", on=True):
    status, data, _ = ask(f"/api/admin/users/{login}", "PATCH", {"movies_only": on})
    assert status == 200, data
    return data["user"]


def test_no_rule_shows_such_a_login_anything_but_movies():
    rules = {f"{k}:1": {"level": "family", "logins": []} for k in ("scene", "photo", "doc", "recipe", "person", "media")}
    rules |= {f"{k}:2": {"level": "logins", "logins": ["ben", "walt"]} for k in ("scene", "photo", "doc", "media")}
    rules["media:3"] = {"level": "private", "logins": ["ben"]}
    owners = {"photo:2": "ben", "doc:4": "walt"}
    # (Also when the database says of the same login that it manages the site.)
    for admin in (0, 1):
        walt = Access(rules, {"username": "walt", "movies_only": 1, "is_admin": admin}, owners, "walt")
        for item in [*rules, *owners, "scene:9", "photo:9", "doc:9", "recipe:9", "person:9", "something-new:1"]:
            assert walt.can_see(item) == (item in ("media:1", "media:2")), item
            assert not walt.may_share(item) and walt.rule(item) is None
        assert walt.can_see("media:9") and not walt.admin
    assert Access(rules, {"username": "walt"}, owners, "ben").can_see("doc:4")


def test_every_address_is_refused_but_for_the_ones_listed():
    """As the site lists its addresses (routes.py), and any it does not list."""
    assert len(ROUTES) > 120 and OPEN <= set(ROUTES) and THEIRS <= set(ROUTES)

    def answered(method, path):
        path = path.split("?")[0].split("|")[0]
        return MoviesOnly.theirs(method, re.sub(r"<[^>]+>", "7", path).strip("/").split("/"))
    assert {r for r in set(ROUTES) - OPEN if answered(*r)} == THEIRS
    for method, path in (("GET", "/api/brand-new"), ("GET", "/api/media/x/y/z"), ("GET", "/media/video/1"),
                         ("DELETE", "/api/progress"), ("PUT", "/api/progress"), ("GET", "/api/person/pictures"), ("GET", "/api")):
        assert not answered(method, path), path
    # (One address dressed up as another.)
    assert not MoviesOnly.theirs("GET", ["media", "file", "../photo/7"])
    assert not MoviesOnly.theirs("GET", ["api/media", "movie", "m1"])
    assert not MoviesOnly.theirs("GET", ["api", "media\n"]) and not MoviesOnly.theirs("GET", ["", "api", "media"])


@needs_ffmpeg
def test_what_walt_saw_is_gone_from_the_moment_ben_says_so(site):
    base, app = site
    ben, walt, guest = (_sign_in(base, n) for n in ("ben", "walt", "guest"))
    library = walt("/api/library?as=walt")
    scene = next(s for s in library[1]["scenes"] if s["people"])
    photo = next(i for i in ben("/api/items")[1]["items"] if i["kind"] == "photo" and not i.get("clip"))
    docs = [i for i in ben("/api/items")[1]["items"] if i["kind"] == "document" and i["files"][0]["mime"] == "image/jpeg"]
    doc, slug = docs[0], next(iter(app.recipes.catalog()))
    ben("/api/photo-settings", "POST", {"family": True})
    # Shared with everyone, shared with Walt by name, and Walt's own.
    assert ben("/api/visibility", "POST", {"items": [photo["key"], doc["key"]], "level": "family"})[0] == 200
    assert ben("/api/visibility", "POST", {"items": [f"recipe:{slug}", f"scene:{scene['id']}"], "level": "logins",
                                           "logins": ["walt"]})[0] == 200
    app.store.set_owner([docs[-1]["key"]], "walt")
    album = walt("/api/albums", "POST", {"title": "The ferry", "items": [f"scene:{scene['id']}", photo["key"], doc["key"]]})[1]
    assert walt("/api/favorites", "POST", {"item": f"scene:{scene['id']}", "on": True})[0] == 200
    assert walt("/api/progress", "POST", {"item": f"scene:{scene['id']}", "position": 20, "duration": 60})[0] == 200
    assert walt(f"/api/scenes/{scene['id']}/comments", "POST", {"text": "I was there"})[0] == 200
    sid, pid = scene["id"].replace(":", "%3A"), photo["id"]
    seen = ["/api/map", "/api/places?q=a", "/api/edits", "/api/changes", "/api/questions", "/api/people", "/api/family",
            f"/api/person?name={scene['people'][0].replace(' ', '%20')}", f"/api/person/pictures?name={scene['people'][0].replace(' ', '%20')}",
            f"/api/tape/{scene['tape']}", f"/api/scenes/{sid}/history", f"/api/scenes/{sid}/faces", "/api/search?q=ferry",
            "/api/moments?q=ferry", f"/api/photo/{pid}", "/api/photos", "/api/recipes", f"/api/recipes/{slug}",
            f"/media/thumb/{sid}/0", f"/media/frame/{sid}/0", f"/media/video/{sid}", f"/media/photo/{pid}/thumb",
            f"/media/photo/{pid}/large", f"/media/photo/{pid}/screen", f"/media/item/{doc['id']}/thumb",
            f"/media/item/{doc['id']}/file/0", f"/media/item/{docs[-1]['id']}/thumb", "/api/deleted"]
    for path in seen:
        assert walt(path)[0] == 200, path
    assert walt("/api/collections")[1]["albums"] and len(walt("/api/items")[1]["items"]) > 2
    everyone = ben("/api/library")[1]["circle"]
    assert {u["username"] for u in everyone["logins"]} == {"ben", "walt", "guest"} and everyone["movies_only"] == []

    assert walt("/api/admin/users/walt", "PATCH", {"movies_only": False})[0] == 403  # (only an admin says who has what)
    said = _keep_to_movies(ben)
    assert said["movies_only"] == 1 and said["can_watch"] is True

    # The same signed-in browser, the next moment: the addresses it knows are not there.
    for path in seen:
        assert walt(path)[:2] == (404, GONE), path
        assert walt(path, "HEAD")[0] == 404
    # What a page or an app starts with has nothing in it, also when it asks "is it still the same?".
    status, data, _ = walt("/api/library?as=walt", headers={"If-None-Match": library[2]["ETag"]})
    assert status == 200 and data["movies_page"] is True and data["movies"] is True
    assert {k: v for k, v in data.items() if not k.startswith("movies")} == {"scenes": [], "aliases": {}, "names": []}
    assert walt("/api/items")[1] == {"items": [], "movies_only": True}
    assert walt("/api/collections")[1] == {"favorites": [], "albums": [], "movies_only": True}
    assert walt("/api/progress")[1] == {"progress": {}}
    # No change gets in either: not to what was theirs, nor by asking about names.
    who = scene["people"][0]
    for path, body in ((f"/api/scenes/{sid}/comments", {"text": "hi"}), ("/api/favorites", {"item": photo["key"], "on": True}),
                       (f"/api/albums/{album['album']['id'] if 'album' in album else 1}", {"title": "Mine"}), ("/api/me", {"i_am": None}),
                       ("/api/people/info", {"name": who, "notes": "x"}), ("/api/people/family", {"name": who, "action": "remove"}),
                       ("/api/visibility", {"items": [docs[-1]["key"]], "level": "family"}), ("/api/add", {"name": "a.jpg", "size": 3}),
                       ("/api/phone/check", {}), ("/api/deleted", {"items": [docs[-1]["key"]], "do": "erase"}),
                       ("/api/icloud/start", {}), (f"/api/photo/{pid}/caption", {"caption": "x"}), ("/api/uploads", {}), ("/api/site", {"title": "x"}),
                       ("/api/admin/users", {"username": "me2", "display_name": "Me"}), ("/api/discs", {"title": "x"}), ("/api/label-marks", {})):
        status, data, _ = walt(path, "POST", body)
        assert status in (403, 404) and set(data) <= {"error", "movies_only"}, path
    assert walt(f"/api/scenes/{sid}", "PATCH", {"title": "x"})[:2] == (404, GONE)
    assert walt("/api/admin/users/walt", "PATCH", {"movies_only": False})[:2] == (404, GONE)
    assert walt("/api/progress", "POST", {"item": f"scene:{scene['id']}", "position": 9, "duration": 60})[0] == 404
    assert app.library.get(scene["id"]) and app.store.get_user("me2") is None
    # A name in the body of what they may send is not looked at: the answer never says who is known here.
    ask = {"text": "The sound is off", "name": who, "person_id": 1, "people": [who, "Nobody"], "people_ids": [1, 999]}
    assert walt("/api/reports", "POST", ask)[0] == 200
    # An iPhone's own sending, which signs in another way.
    token = app.store.new_session("walt")
    assert _client()(f"{base}/api/phone/check", "POST", b"x", headers={"Authorization": f"Bearer {token}"})[0] == 404
    # The others: Walt is nobody they can share with, and they are told so by name.
    circle = ben("/api/library")[1]["circle"]
    assert {u["username"] for u in circle["logins"]} == {"ben", "guest"} and circle["movies_only"] == ["Walt"]
    assert guest(f"/media/photo/{pid}/thumb")[0] == 200 and guest("/api/people")[0] == 200
    rows = {u["username"]: u for u in ben("/api/visibility")[1]["logins"]}
    assert rows["walt"]["movies_only"] == 1 and rows["guest"]["movies_only"] == 0
    assert ben("/api/photo-follow", "POST", {"login": "walt", "name": who})[0] == 400

    # Shared with everyone after that: not with Walt.
    assert ben("/api/visibility", "POST", {"items": [i["key"] for i in docs[:3]], "level": "family"})[0] == 200
    assert walt("/api/items")[1]["items"] == [] and walt(f"/media/item/{docs[1]['id']}/thumb")[0] == 404
    # And back: it is all as it was.
    _keep_to_movies(ben, on=False)
    for path in seen:
        assert walt(path)[0] == 200, path
    assert len(walt("/api/library")[1]["scenes"]) == len(library[1]["scenes"])


@needs_ffmpeg
def test_movies_go_on_as_ever(site):
    base, app = site
    ben, walt = _sign_in(base, "ben"), _sign_in(base, "walt")
    assert walt("/api/library")[1]["movies_page"] is False  # (not opened to everyone on the page)
    ben("/api/requests", "POST", {"kind": "movie", "title": "The Long Picnic", "year": 1950})
    _keep_to_movies(ben)
    status, me, headers = walt("/api/me")
    assert me["user"]["movies_only"] is True and me["user"]["can_edit"] is False and me["user"]["is_admin"] is False
    # The browser lets go of the pictures it kept, once.
    assert headers["Clear-Site-Data"] == '"cache"' and walt("/api/me")[2]["Clear-Site-Data"] is None
    assert ben("/api/me")[2]["Clear-Site-Data"] is None
    assert walt("/api/library")[1]["movies_page"] is True
    assert {m["id"] for m in walt("/api/media")[1]["movies"]} == {"m1", "m2"}
    for path in ("/api/media/movie/m1", "/api/media/series/s7", "/api/media/m1/stream", "/api/media/m1/download",
                 "/media/file/m1", "/media/file/e701", "/media/art/m1/poster", "/api/discs"):
        assert walt(path)[0] == 200, path
    assert walt("/media/file/m1", headers={"Range": "bytes=0-3"})[0] == 206
    assert walt("/api/progress", "POST", {"item": "m1", "position": 300, "duration": 840})[0] == 200
    assert list(walt("/api/progress")[1]["progress"]) == ["m1"] and walt("/api/media")[1]["continue"][0]["id"] == "m1"
    # A movie an admin keeps to themselves stays so, and what is for admins too.
    ben("/api/visibility", "POST", {"items": ["media:m2"], "level": "private"})
    assert walt("/media/file/m2")[0] == 404 and [m["id"] for m in walt("/api/media")[1]["movies"]] == ["m1"]
    assert walt("/api/media/extras")[0] == 404 and walt("/api/uploads")[0] == 404
    # Wishes: they can have one, and join one, without being told who else is here.
    asked = walt("/api/discs")[1]["requests"]
    assert [(r["title"], r["people"], r["mine"]) for r in asked] == [("The Long Picnic", [], False)]
    assert walt(f"/api/requests/{asked[0]['id']}", "POST", {"on": True})[1]["requests"][0]["people"] == ["Walt"]
    assert ben("/api/discs")[1]["requests"][0]["people"] == ["Ben", "Walt"]
    # Their own password, and signing out.
    assert walt("/api/password", "POST", {"current": demo.PASSWORD, "new": "another-password"})[0] == 200
    assert walt("/api/media")[0] == 200
    assert walt("/api/logout", "POST")[0] == 200 and walt("/api/media")[0] == 401


@needs_ffmpeg
def test_who_can_be_kept_to_movies(site, capsys):
    base, app = site
    ben = _sign_in(base, "ben")
    assert ben("/api/admin/users/ben", "PATCH", {"movies_only": True})[0] == 400
    _keep_to_movies(ben)
    for wrong in ({"is_admin": True}, {"can_watch": False}):  # (never by a side door)
        assert ben("/api/admin/users/walt", "PATCH", wrong)[0] == 400
    now = app.store.get_user("walt")
    assert (now["movies_only"], now["is_admin"], now["can_watch"]) == (1, 0, 1)
    assert main(["admin", "--db", str(app.store.path), "walt"]) == 2 and "movies" in capsys.readouterr().err
    # From the first day: never more than that for a moment.
    status, data, _ = ben("/api/admin/users", "POST", {"username": "nan", "display_name": "Nan", "movies_only": True})
    assert status == 200 and data["user"]["movies_only"] == 1 and data["user"]["can_watch"] is True
    assert ben("/api/admin/users", "POST", {"username": "x", "display_name": "X", "movies_only": True, "is_admin": True})[0] == 400
    link = ben("/api/admin/users/nan/invite", "POST")[1]["link"]
    token = link.split("welcome=")[1]
    assert _client()(f"{base}/api/invite/{token}")[2] == b'{"username":"nan","display_name":"Nan","movies_only":true}'
    # A site without movies has no such thing.
    app.media = None
    assert ben("/api/admin/users/guest", "PATCH", {"movies_only": True})[0] == 400
    assert all("movies_only" not in u for u in ben("/api/admin/users")[1]["users"])


def test_a_database_from_before(tmp_path):
    store = Store(tmp_path / "site.db")
    store.set_user("walt", "Walt", "testpassword")
    with store._db() as db:
        db.execute("ALTER TABLE users DROP COLUMN movies_only")
    assert Store(tmp_path / "site.db").get_user("walt")["movies_only"] == 0


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_page_counts_and_names_nobody_who_has_only_movies():
    script = """
const js = process.argv[1];
const {SHARING, family, moviesOnly, seesIt, setSharing} = await import(js + "/search.js");
const {everyone, others, setCircle, whoSees} = await import(js + "/owners.js");
const walt = {username: "walt", display_name: "Walt", movies_only: 1}, flora = {username: "flora", display_name: "Flora", movies_only: 0};
setSharing({photos_family: true, logins: [walt, flora]}, "ben");
const rules = [null, {level: "family", logins: []}, {level: "logins", logins: ["ben", "walt", "flora"]}];
const out = [["video", "photo", "document", "recipe"].flatMap(kind => rules.map(visibility => seesIt(walt, {kind, visibility}))),
  seesIt({...walt, is_admin: 1}, {kind: "photo", owner: {login: "walt", level: "family"}}),
  family().map(u => u.username), moviesOnly(), SHARING.logins.length];
setCircle({keeper: "ben", movies_only: ["Walt"], logins: [{username: "ben", display_name: "Ben"}, {username: "flora", display_name: "Flora"}]}, "ben");
const of = logins => whoSees({owner: {login: "flora", name: "Flora", level: "logins", logins}}).title;
out.push(everyone(), others().map(u => u.name), of(["flora", "walt"]), of(["flora", "walt", "ben"]));
console.log(JSON.stringify(out));
"""
    out = json.loads(subprocess.run(["node", "--input-type=module", "-e", script, str(JS)], text=True,
                                    capture_output=True, check=True).stdout)
    assert out == [[False] * 12, False, ["flora"], "Walt", 2, "Flora", ["Flora"],
                   "Only Flora and you see this", "Flora shared this with you"]
