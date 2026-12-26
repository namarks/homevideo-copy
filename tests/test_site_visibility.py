"""Who may see what: private and restricted videos and photos, and photos of family-tree
people shared only once an admin approves them."""

import json
import shutil
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from test_site import _client, lib  # noqa: F401  (fixture)

from homevideo.faces.store import FaceStore
from homevideo.site.access import Access
from homevideo.site.photos import Photos
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store


def _jpeg(path: Path, size="64x48"):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=red:s={size}", "-frames:v", "1", str(path)], check=True)


@pytest.fixture
def site(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_user("walt", "Walt", "testpassword")
    store.set_user("flora", "Flora", "testpassword")
    faces = FaceStore(tmp_path / "faces.db")
    photos_root = tmp_path / "nas" / "icloud"
    app = App(lib, store, faces=faces, faces_root=Path("/mac/out"),
              photos=Photos(faces, [photos_root], tmp_path / "cache"))
    # A face on video 13:1 and one on 13:2, both Walt.
    for sid, i in (("13:1", 1), ("13:2", 0)):
        faces.add_face(app.still_paths(lib.get(sid))[i], (0.1, 0.1, 0.3, 0.4), "importer",
                       name="Walt Calloway", drawn=False, source="apple", lock=True)
    # Photos: Josephine confirmed; Josephine only guessed; Tabitha confirmed; one outside the roots.
    pics = {}
    for name in ("josephine.jpg", "guess.jpg", "tabitha.jpg"):
        _jpeg(photos_root / "2019" / name)
        pics[name] = str(photos_root / "2019" / name)
    with faces.connect(write=True) as db:
        for n, path in enumerate(pics.values()):
            faces.media_id(db, path, kind="image", library="iCloud originals (NAS)",
                           taken_at=f"2019-0{n + 1}-01T10:00:00", width=64, height=48)
    faces.add_face(pics["josephine.jpg"], (0.2, 0.2, 0.4, 0.5), "importer", name="Josephine Calloway",
                   drawn=False, source="apple", lock=True)
    faces.add_face(pics["josephine.jpg"], (0.6, 0.2, 0.8, 0.5), "importer", name="Some Friend",
                   drawn=False, source="immich", lock=False)
    faces.add_face(pics["guess.jpg"], (0.2, 0.2, 0.4, 0.5), "importer", name="Josephine Calloway",
                   drawn=False, source="immich", lock=False)
    faces.add_face(pics["tabitha.jpg"], (0.2, 0.2, 0.4, 0.5), "importer", name="Tabitha Finch",
                   drawn=False, source="apple", lock=True)
    faces.add_face("/elsewhere/x.jpg", (0.2, 0.2, 0.4, 0.5), "importer", name="Josephine Calloway",
                   drawn=False, source="apple", lock=True)
    ids = {}
    with faces.connect() as db:
        for name, path in pics.items():
            ids[name] = faces.media_id(db, path, create=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", app, ids
    httpd.shutdown()


def _login(base, name):
    call = _client()
    call(base + "/api/login", "POST", {"username": name, "password": "testpassword"})
    return call


def _get(call, url):
    status, _, body = call(url)
    return status, (json.loads(body) if body and status == 200 and "/media/" not in url else body)


def test_access_rules():
    rules = {"scene:a": {"level": "private", "logins": ["ben"]},
             "scene:b": {"level": "logins", "logins": ["ben", "walt"]},
             "photo:1": {"level": "family", "logins": []}}
    ben, walt = Access(rules, {"username": "ben", "is_admin": 1}), Access(rules, {"username": "walt"})
    flora = Access(rules, {"username": "flora"})
    assert ben.scene("a") and not walt.scene("a") and walt.scene("b") and not flora.scene("b")
    assert flora.scene("c")  # no rule: videos are for everyone
    assert flora.photo(1) and not flora.photo(2)  # photos only when shared
    assert ben.photo(2)  # admins see unshared photos
    assert walt.hidden_scenes() == {"a"} and flora.hidden_scenes() == {"a", "b"}
    assert walt.rule("scene:a") is None and ben.rule("scene:b")["level"] == "logins"


def test_private_video_is_gone_for_everyone_else(site):
    base, app, _ = site
    ben, walt, flora = (_login(base, n) for n in ("ben", "walt", "flora"))
    assert ben(base + "/api/visibility", "POST",
               {"items": ["scene:13:2"], "level": "private"})[0] == 200
    assert ben(base + "/api/visibility", "POST",
               {"items": ["scene:13:1"], "level": "logins", "logins": ["walt"]})[0] == 200
    # Only admins set it.
    assert walt(base + "/api/visibility", "POST",
                {"items": ["scene:13:1"], "level": "family"})[0] == 403
    lib_b = _get(ben, base + "/api/library")[1]
    assert {s["id"]: s["visibility"]["level"] for s in lib_b["scenes"]} == \
        {"13:1": "logins", "13:2": "private"}
    lib_w = _get(walt, base + "/api/library")[1]
    assert [s["id"] for s in lib_w["scenes"]] == ["13:1"]
    assert "visibility" not in lib_w["scenes"][0]
    assert _get(flora, base + "/api/library")[1]["scenes"] == []
    # Every route of a hidden video answers as if it did not exist.
    for url in ("/media/video/13%3A2", "/media/thumb/13%3A2/0", "/media/frame/13%3A2/0",
                "/media/vframe/13%3A2/0", "/api/scenes/13%3A2/faces",
                "/api/scenes/13%3A2/history"):
        assert walt(base + url)[0] == 404, url
    assert walt(base + "/api/scenes/13%3A2", "PATCH", {"title": "x"})[0] == 404
    assert walt(base + "/api/scenes/13%3A2/comments", "POST", {"text": "hi"})[0] == 404
    assert walt(base + "/api/progress", "POST",
                {"item": "scene:13:2", "position": 5, "duration": 20})[0] == 404
    # People counts, the person page and covers count only what they may see.
    people_s = _get(walt, base + "/api/people")[1]
    walt_entry = next(p for p in people_s["named"] if p["name"] == "Walt Calloway")
    assert walt_entry["faces"] == 1 and walt_entry["videos"] == 1
    assert walt_entry["cover"]["scene"] == "13:1"
    assert _get(walt, base + "/api/person?name=Walt%20Calloway")[1]["videos"] == ["13:1"]
    assert _get(flora, base + "/api/person?name=Walt%20Calloway")[0] == 404
    people_a = _get(flora, base + "/api/people")[1]
    assert all(p["name"] not in ("Walt Calloway", "Gilbert") for p in people_a["named"])
    people_n = _get(ben, base + "/api/people")[1]
    assert next(p for p in people_n["named"] if p["name"] == "Walt Calloway")["videos"] == 2
    # Back to the default: everyone again.
    ben(base + "/api/visibility", "POST", {"items": ["scene:13:2", "scene:13:1"], "level": None})
    assert len(_get(flora, base + "/api/library")[1]["scenes"]) == 2
    assert ben(base + "/api/visibility", "POST",
               {"items": ["scene:99:9"], "level": "private"})[0] == 404


def test_photos_need_an_admins_yes(site):
    base, app, ids = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    # Before anything: Ben sees all three photos (not the one outside the roots),
    # family sees no Photos at all.
    data = _get(ben, base + "/api/photos")[1]
    assert data["on"] and data["total"] == 3 and data["family_on"] is False
    assert [p["id"] for p in data["photos"]] == [ids["tabitha.jpg"], ids["guess.jpg"],
                                                 ids["josephine.jpg"]]
    assert _get(ben, base + "/api/library")[1]["photos"] is True
    assert _get(walt, base + "/api/library")[1]["photos"] is False
    assert _get(walt, base + "/api/photos")[1] == {"on": False, "total": 0, "offset": 0,
                                                   "people": [], "photos": []}
    assert walt(base + f"/media/photo/{ids['josephine.jpg']}/thumb")[0] == 404
    status, headers, body = ben(base + f"/media/photo/{ids['josephine.jpg']}/thumb")
    assert status == 200 and body[:2] == b"\xff\xd8"
    # The share list suggests candidates: only confirmed faces count.
    for name in ("Josephine Calloway", "Walt Calloway"):
        ben(base + "/api/photo-people", "POST", {"name": name, "on": True})
    review = _get(ben, base + "/api/photos?show=review")[1]
    assert [p["id"] for p in review["photos"]] == [ids["josephine.jpg"]]
    assert review["review_count"] == 1 and review["share_people"] == ["Josephine Calloway", "Walt Calloway"]
    josephine = review["photos"][0]
    assert josephine["candidate"] and josephine["visibility"] is None
    assert {f["name"]: f["guess"] for f in josephine["faces"]} == {"Josephine Calloway": False,
                                                                   "Some Friend": True}
    # Ben approves it; still nothing for family until photos are on.
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['josephine.jpg']}"],
                                           "level": "family"})
    assert _get(walt, base + "/api/photos")[1]["on"] is False
    assert walt(base + "/api/photo-settings", "POST", {"family": True})[0] == 403
    ben(base + "/api/photo-settings", "POST", {"family": True})
    data = _get(walt, base + "/api/photos")[1]
    assert data["on"] and [p["id"] for p in data["photos"]] == [ids["josephine.jpg"]]
    # Family only hears confirmed names, and no admin fields.
    assert data["photos"][0]["people"] == ["Josephine Calloway"]
    assert "visibility" not in data["photos"][0] and "candidate" not in data["photos"][0]
    josephine = app.person_ids(["Josephine Calloway"])[0]
    assert josephine and data["people"] == [{"name": "Josephine Calloway", "count": 1, "id": josephine}]
    assert walt(base + f"/media/photo/{ids['josephine.jpg']}/large")[0] == 200
    assert walt(base + f"/media/photo/{ids['tabitha.jpg']}/thumb")[0] == 404
    assert walt(base + f"/media/photo/{ids['josephine.jpg']}/huge")[0] == 404
    # The person page lists the photos they may see.
    person = _get(walt, base + "/api/person?name=Josephine%20Calloway")[1]
    assert [p["id"] for p in person["photos"]] == [ids["josephine.jpg"]]
    assert [p["id"] for p in _get(ben, base + "/api/person?name=Josephine%20Calloway")[1]["photos"]] \
        == [ids["guess.jpg"], ids["josephine.jpg"]]
    # Someone known only from Ben's photos: no page, no name suggestion for family.
    assert _get(walt, base + "/api/person?name=Tabitha%20Finch")[0] == 404
    assert _get(ben, base + "/api/person?name=Tabitha%20Finch")[0] == 200
    names = _get(walt, base + "/api/scenes/13%3A1/faces")[1]["people"]
    assert "Tabitha Finch" not in names
    # Josephine is named (confirmed) on a photo shared with the family: Walt sees that
    # name already, so it may be suggested.
    assert "Josephine Calloway" in names
    assert "Tabitha Finch" in _get(ben, base + "/api/scenes/13%3A1/faces")[1]["people"]
    # Made private again: gone at once, even with photos on.
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['josephine.jpg']}"],
                                           "level": "private"})
    assert _get(walt, base + "/api/photos")[1]["on"] is False
    assert walt(base + f"/media/photo/{ids['josephine.jpg']}/thumb")[0] == 404
    assert _get(ben, base + "/api/photos?show=private")[1]["total"] == 1


def test_photo_shared_with_chosen_logins(site):
    base, app, ids = site
    ben, walt, flora = (_login(base, n) for n in ("ben", "walt", "flora"))
    ben(base + "/api/photo-settings", "POST", {"family": True})
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['tabitha.jpg']}"],
                                           "level": "logins", "logins": ["flora"]})
    assert _get(flora, base + "/api/photos")[1]["total"] == 1
    assert _get(walt, base + "/api/photos")[1]["on"] is False
    shared = _get(ben, base + "/api/photos?show=shared")[1]
    assert shared["photos"][0]["visibility"] == {"level": "logins", "logins": ["ben", "flora"]}
    assert ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['tabitha.jpg']}"],
                                                  "level": "logins",
                                                  "logins": ["nobody"]})[0] == 400


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_picture_is_cached(site, tmp_path):
    base, app, ids = site
    photo = app.photos.catalog()[ids["josephine.jpg"]]
    first = app.photos.picture(photo, "thumb")
    assert first and first.exists() and app.photos.picture(photo, "thumb") == first
    assert app.photos.picture(photo, "nope") is None


def test_export_visibility_lists_scenes_not_for_everyone(tmp_path, capsys):
    from homevideo.site.__main__ import main
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "pw-long-enough")
    store.set_user("walt", "Walt", "pw-long-enough")
    store.set_visibility("scene:13:2", "private", [], "ben")
    store.set_visibility("scene:06:1", "logins", ["walt"], "ben")
    store.set_visibility("scene:07:3", "family", [], "ben")
    store.set_visibility("photo:5", "private", [], "ben")
    assert main(["export-visibility", "--db", str(tmp_path / "site.db")]) == 0
    assert json.loads(capsys.readouterr().out) == ["06:1", "13:2"]


def test_same_picture_asked_twice_at_once(site):
    base, app, ids = site
    photo = app.photos.catalog()[ids["guess.jpg"]]
    results = []
    threads = [threading.Thread(target=lambda: results.append(app.photos.picture(photo, "large")))
               for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(results)) == 1 and results[0] and results[0].exists()
    assert not list(results[0].parent.glob("*.part.jpg"))


def test_items_list_photos_a_login_may_see(site):
    base, app, ids = site
    ben, walt = _client(), _client()
    ben(base + "/api/login", "POST", {"username": "ben", "password": "testpassword"})
    walt(base + "/api/login", "POST", {"username": "walt", "password": "testpassword"})
    first = json.loads(ben(base + "/api/items")[2])  # not gathered yet: ask again
    assert first == {"items": [], "warming": True} or first["items"]
    app.photos.catalog()
    rows = json.loads(ben(base + "/api/items")[2])["items"]
    assert {r["key"] for r in rows} == {f"photo:{ids[n]}" for n in ("josephine.jpg", "guess.jpg",
                                                                    "tabitha.jpg")}
    guess = next(r for r in rows if r["id"] == ids["guess.jpg"])
    assert guess["people"] == ["Josephine Calloway"] and guess["visibility"] is None  # admins see guesses
    assert json.loads(walt(base + "/api/items")[2])["items"] == []  # photos off for family
    app.store.set_setting("photos_family", "1")
    app.store.set_visibility(f"photo:{ids['guess.jpg']}", "family", [], "ben")
    rows = json.loads(walt(base + "/api/items")[2])["items"]
    assert [(r["id"], r["people"]) for r in rows] == [(ids["guess.jpg"], [])]  # no guessed names
    assert "visibility" not in rows[0]


def test_person_page_says_photos_are_still_coming(site):
    base, app, ids = site
    ben = _login(base, "ben")
    real = app.photos._build
    gate = threading.Event()

    def slow():
        gate.wait(5)
        return real()
    app.photos._build = slow
    first = _get(ben, base + "/api/person?name=Walt%20Calloway")[1]
    assert first["photos"] == [] and first["photos_warming"] is True
    gate.set()
    for _ in range(100):
        if app.photos.ready():
            break
        time.sleep(0.05)
    again = _get(ben, base + "/api/person?name=Walt%20Calloway")[1]
    assert "photos_warming" not in again


def test_admin_renames_the_site(site):
    base, _, _ = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    status, _, page = ben(base + "/")
    assert status == 200 and b"<title>Family Library</title>" in page and b"__SITE_" not in page
    assert b"This is your family&#x27;s home videos." in page and b"Ask whoever invited you for" in page
    assert walt(base + "/api/site", "POST", {"title": "x"})[0] == 403
    status, _, body = ben(base + "/api/site", "POST", {"title": "  Calloway  <Family> Archive ", "short": "Family"})
    assert status == 200 and json.loads(body) == {"title": "Calloway <Family> Archive", "short": "Family",
                                                  "family": "", "contact": ""}
    page = _client()(base + "/")[2]  # signed out too: the sign-in page shows it
    assert b"<title>Calloway &lt;Family&gt; Archive</title>" in page
    assert b'apple-mobile-web-app-title" content="Family"' in page
    assert ben(base + "/api/site", "POST", {"title": "x" * 61})[0] == 400
    assert ben(base + "/api/site", "POST", {"family": "x" * 41})[0] == 400
    ben(base + "/api/site", "POST", {"title": "", "short": ""})  # blank: back to the default
    assert b"<title>Family Library</title>" in _client()(base + "/")[2]
    # The family's name and who to ask: in the welcome message, and the title
    # follows the family name while nobody typed one.
    status, _, body = ben(base + "/api/site", "POST", {"family": " Smith ", "contact": 'Pat "P"'})
    assert status == 200 and json.loads(body) == {"title": "Smith Family Library", "short": "Family Library",
                                                  "family": "Smith", "contact": 'Pat "P"'}
    page = _client()(base + "/")[2]
    assert b"<title>Smith Family Library</title>" in page
    assert b"This is the Smith family&#x27;s home videos." in page
    assert b"Ask Pat &quot;P&quot; for a new one" in page
    assert b'name="site_family" maxlength="40" value="Smith"' in page
    # The settings form holds only what was typed: saving it as shown (blank
    # title) keeps the title following the family name.
    assert b'name="site_title" maxlength="60" value="" placeholder="Smith Family Library"' in page
    form = {"title": "", "short": "", "family": "Smith", "contact": "Pat"}
    assert json.loads(ben(base + "/api/site", "POST", form)[2])["title"] == "Smith Family Library"
    ben(base + "/api/site", "POST", {"family": "Jones"})
    assert b"<title>Jones Family Library</title>" in _client()(base + "/")[2]
    ben(base + "/api/site", "POST", {"title": "Our Videos"})  # other fields stay as they are
    page = _client()(base + "/")[2]
    assert b"<title>Our Videos</title>" in page and b"the Jones family&#x27;s" in page
    assert b'name="site_title" maxlength="60" value="Our Videos"' in page


def test_people_list_has_people_only_on_photos(site):
    """Someone named only on photos is on the People list (with a photo face as
    their picture), as far as this login may see them."""
    base, app, ids = site
    app.photos.catalog()
    ben, walt = _login(base, "ben"), _login(base, "walt")
    named = {p["name"]: p for p in _get(ben, base + "/api/people")[1]["named"]}
    tabitha = named["Tabitha Finch"]
    assert tabitha["photos"] == 1 and tabitha["videos"] == 0
    # (Cut from the large picture: on the small one the face is only a few pixels.)
    assert tabitha["cover"] == {"photo": ids["tabitha.jpg"], "box": [0.2, 0.2, 0.4, 0.5],
                                "size": "large"}
    assert "Some Friend" in named  # admins see guessed names too
    assert named["Walt Calloway"]["cover"]["scene"]  # a video face stays the picture
    assert all("cover_from" not in p for p in named.values())
    # Walt: no photos shared, so nobody from the photos.
    seen = {p["name"] for p in _get(walt, base + "/api/people")[1]["named"]}
    assert "Tabitha Finch" not in seen and "Some Friend" not in seen
    # Shared with the family: only confirmed names count.
    app.store.set_setting("photos_family", "1")
    for n in ("josephine.jpg", "tabitha.jpg"):
        app.store.set_visibility(f"photo:{ids[n]}", "family", [], "ben")
    seen = {p["name"] for p in _get(walt, base + "/api/people")[1]["named"]}
    assert {"Tabitha Finch", "Josephine Calloway"} <= seen and "Some Friend" not in seen
