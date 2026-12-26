"""Suggested titles (serve --titles): shown wherever nobody typed a title, never
naming someone a login may not see, and a town only to admins."""

import json
import os

from test_site import lib  # noqa: F401  (fixture)
from homevideo.site.titles import Titles
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def _write(path, data):
    path.write_text(json.dumps(data))
    st = path.stat()  # a new size or time: read again
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


def _pid(app, name):
    with app.faces.connect() as db:
        return db.execute("SELECT id FROM person WHERE name = ?", (name,)).fetchone()["id"]


def _scenes(call, base):
    return {s["id"]: s for s in _get(call, base + "/api/library")[1]["scenes"]}


def test_suggested_titles_for_videos(site, tmp_path, monkeypatch):
    base, app, _ = site
    monkeypatch.setattr(Titles, "CHECK_EVERY", 0.0)
    walt_id = _pid(app, "Walt Calloway")
    path = tmp_path / "titles.json"
    _write(path, {"scenes": {"13:1": {"title": "Walt  at the lake", "people": [walt_id]},
                             "13:2": {"title": "A day at the lake", "people": []},
                             "13:3": {"people": []},  # no title: left out
                             "13:4": {"title": "x", "people": [True]}}})
    ben, walt, flora = (_login(base, n) for n in ("ben", "walt", "flora"))
    plain = {sid: s["title"] for sid, s in _scenes(ben, base).items()}
    app.titles = Titles(path)

    shown = _scenes(ben, base)
    assert shown["13:1"]["title"] == "Walt at the lake" and shown["13:1"]["title_suggested"]
    # "Blank or noise" stays what it is until someone types a title.
    assert shown["13:2"]["title"] == "Blank or noise" and "title_suggested" not in shown["13:2"]
    assert app.titles.scene("13:3") is None and app.titles.scene("13:4") is None

    # Walt is kept from Flora: she gets the tape's own title on his video.
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Walt Calloway", "level": "logins", "logins": ["walt"]})[0] == 200
    seen = _scenes(flora, base)
    assert seen["13:1"]["title"] == plain["13:1"] and "title_suggested" not in seen["13:1"]
    assert _scenes(walt, base)["13:1"]["title"] == "Walt at the lake"
    ben(base + "/api/person-visibility", "POST", {"name": "Walt Calloway", "level": None})

    # Saving the suggested title as it was shown is no edit: the video keeps
    # following the file. A title someone types wins over it.
    status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH", {"title": "Walt at the lake"})
    assert status == 200 and json.loads(body)["title_suggested"]
    assert app.store.scene_edits("13:1").get("title") is None
    status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH", {"title": "Swimming with Dad"})
    after = json.loads(body)
    assert after["title"] == "Swimming with Dad" and "title_suggested" not in after
    changes = _get(ben, base + "/api/changes")[1]["changes"]
    assert changes[0]["title"] == "Swimming with Dad"

    # Back to the tape's title (null): the suggested one shows again.
    status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH", {"title": None})
    assert json.loads(body)["title"] == "Walt at the lake"

    # A new file is read without a restart; a broken one keeps the last.
    _write(path, {"scenes": {"13:1": {"title": "Walt fishing", "people": [walt_id]}}})
    assert _scenes(ben, base)["13:1"]["title"] == "Walt fishing"
    path.write_text("{not json")
    assert _scenes(ben, base)["13:1"]["title"] == "Walt fishing"
    assert app.scene_title(app.library.get("13:1")) == "Walt fishing"

    # A title someone typed stays theirs, also once the file suggests the same
    # words and they save another field (the page sends the title with every save).
    _write(path, {"scenes": {"13:1": {"title": "Walt fishing", "people": [walt_id]}}})
    walt(base + "/api/scenes/13%3A1", "PATCH", {"title": "Walt at the lake"})
    _write(path, {"scenes": {"13:1": {"title": "Walt at the lake", "people": [walt_id]}}})
    status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH",
                           {"title": "Walt at the lake", "description": "Swimming"})
    assert status == 200 and "title_suggested" not in json.loads(body)
    assert app.store.scene_edits("13:1").get("title") == "Walt at the lake"
    _write(path, {"scenes": {"13:1": {"title": "Walt fishing", "people": [walt_id]}}})
    assert _scenes(ben, base)["13:1"]["title"] == "Walt at the lake"


def test_home_cards_put_a_caption_before_a_suggested_title():
    from pathlib import Path
    js = (Path(__file__).parents[1] / "src/homevideo/site/static/js/home.js").read_text()
    assert "const title = x.caption || x.title ||" in js


def test_suggested_titles_for_photos(site, tmp_path, monkeypatch):
    base, app, ids = site
    monkeypatch.setattr(Titles, "CHECK_EVERY", 0.0)
    josephine, tabitha = ids["josephine.jpg"], ids["tabitha.jpg"]
    path = tmp_path / "titles.json"
    _write(path, {"photos": {
        str(josephine): {"title": "Josephine at Carmel", "family_title": "Josephine at the beach",
                         "people": [_pid(app, "Josephine Calloway")]},
        str(tabitha): {"title": "Tabitha in Pasadena", "family_title": "",
                       "people": [_pid(app, "Tabitha Finch")]}}})
    app.titles = Titles(path)
    app.photos.catalog()  # built: no "ask again shortly"
    ben, walt = _login(base, "ben"), _login(base, "walt")
    row = lambda call, i: next((r for r in _get(call, base + "/api/items")[1]["items"]  # noqa: E731
                                if r["key"] == f"photo:{i}"), None)

    assert row(ben, josephine)["title"] == "Josephine at Carmel"
    assert _get(ben, base + f"/api/photo/{josephine}")[1]["title"] == "Josephine at Carmel"
    assert next(p for p in _get(ben, base + "/api/photos")[1]["photos"]
                if p["id"] == josephine)["title"] == "Josephine at Carmel"

    # Shared with the family: the others get the title without the town, or none.
    assert ben(base + "/api/photo-settings", "POST", {"family": True})[0] == 200
    assert ben(base + "/api/visibility", "POST",
               {"items": [f"photo:{josephine}", f"photo:{tabitha}"], "level": "family"})[0] == 200
    assert row(walt, josephine)["title"] == "Josephine at the beach"
    assert "title" not in row(walt, tabitha)
    assert _get(walt, base + f"/api/photo/{tabitha}")[1]["title"] == ""

    # Tabitha kept from Walt: a title naming her is never sent to him.
    assert ben(base + "/api/photo-settings", "POST", {"family": True})[0] == 200
    _write(path, {"photos": {str(tabitha): {"title": "Tabitha in Pasadena", "people": ["Tabitha Finch"]},
                             str(josephine): {"title": "Josephine with Tabitha",
                                              "people": [_pid(app, "Josephine Calloway"),
                                                         _pid(app, "Tabitha Finch")]}}})
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Tabitha Finch", "level": "logins", "logins": ["flora"]})[0] == 200
    assert row(walt, tabitha) is None or "title" not in row(walt, tabitha)
    assert "title" not in row(walt, josephine)
    assert row(ben, josephine)["title"] == "Josephine with Tabitha"
