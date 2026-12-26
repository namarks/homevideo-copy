"""Favourites (one login's own) and albums (made by editors, for everyone)."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def _post(call, url, body):
    status, _, answer = call(url, "POST", body)
    return status, json.loads(answer)


def test_favorites_are_each_logins_own(site):  # noqa: F811
    base, app, ids = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    photo = f"photo:{ids['josephine.jpg']}"
    assert _get(walt, base + "/api/collections")[1] == {"favorites": [], "albums": []}
    assert _post(walt, base + "/api/favorites", {"item": "scene:13:1", "on": True}) == (
        200, {"item": "scene:13:1", "on": True})
    # Nothing that isn't there, and nothing this login may not see.
    for key in ("scene:nope", "photo:999999", photo, "doc:1", "recipe:x", "13:1", ""):
        assert _post(walt, base + "/api/favorites", {"item": key, "on": True})[0] == 404
    assert _post(ben, base + "/api/favorites", {"item": photo, "on": True})[0] == 200
    assert _post(ben, base + "/api/favorites", {"item": "scene:13:2", "on": True})[0] == 200
    assert _get(walt, base + "/api/collections")[1]["favorites"] == ["scene:13:1"]
    assert _get(ben, base + "/api/collections")[1]["favorites"] == ["scene:13:2", photo]
    assert _post(ben, base + "/api/favorites", {"item": photo, "on": False})[0] == 200
    assert _get(ben, base + "/api/collections")[1]["favorites"] == ["scene:13:2"]
    # A favourite the login may no longer see is not sent (and comes back with the item).
    ben(base + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})
    assert _get(walt, base + "/api/collections")[1]["favorites"] == []
    ben(base + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": None})
    assert _get(walt, base + "/api/collections")[1]["favorites"] == ["scene:13:1"]


def test_albums_hold_any_kind_and_show_each_login_what_it_may_see(site):  # noqa: F811
    base, app, ids = site
    app.store.set_user("viewer", "Viewer", "testpassword", can_edit=False)
    ben, walt, flora, viewer = (_login(base, n) for n in ("ben", "walt", "flora", "viewer"))
    photo = f"photo:{ids['josephine.jpg']}"
    assert _post(viewer, base + "/api/albums", {"title": "Mine"})[0] == 403
    for title in ("", "   ", "Favorites", "x" * 81):
        assert _post(walt, base + "/api/albums", {"title": title})[0] == 400
    status, made = _post(walt, base + "/api/albums", {
        "title": "  Summer  1996 ", "description": "The lake.", "items": ["scene:13:1", photo]})
    assert status == 200
    album = made["album"]
    assert album == {"id": made["id"], "title": "Summer 1996", "description": "The lake.",
                     "by": "Walt", "items": ["scene:13:1"], "mine": True}  # (not the photo)
    assert _post(flora, base + "/api/albums", {"title": "summer 1996"})[0] == 400
    aid = album["id"]

    # Any editor adds and takes out; the admin's photo is in it, for the admin only.
    status, got = _post(ben, base + f"/api/albums/{aid}", {"add": [photo, "scene:13:2", "scene:nope"]})
    assert status == 200 and got["album"]["items"] == ["scene:13:1", photo, "scene:13:2"]
    assert _get(walt, base + "/api/collections")[1]["albums"][0]["items"] == ["scene:13:1", "scene:13:2"]
    assert _get(viewer, base + "/api/collections")[1]["albums"][0]["mine"] is False
    assert _post(flora, base + f"/api/albums/{aid}", {"remove": ["scene:13:2", photo]})[1]["album"][
        "items"] == ["scene:13:1"]  # she cannot take out what she cannot see
    assert _get(ben, base + "/api/collections")[1]["albums"][0]["items"] == ["scene:13:1", photo]

    # Its name, its words and deleting it: whoever made it, or an admin.
    assert _post(flora, base + f"/api/albums/{aid}", {"title": "Hers"})[0] == 403
    assert _post(flora, base + f"/api/albums/{aid}", {"deleted": True})[0] == 403
    assert _post(walt, base + f"/api/albums/{aid}", {"title": "Lake days", "description": ""})[1][
        "album"]["title"] == "Lake days"
    assert _post(ben, base + f"/api/albums/{aid}", {"description": "Every July."})[0] == 200
    assert _post(walt, base + "/api/albums/999", {"add": ["scene:13:1"]})[0] == 404

    # An album with nothing this login may see is not sent at all, name included.
    status, private = _post(ben, base + "/api/albums", {"title": "Josephine alone", "items": [photo]})
    assert [a["title"] for a in _get(ben, base + "/api/collections")[1]["albums"]] == [
        "Josephine alone", "Lake days"]
    assert [a["title"] for a in _get(walt, base + "/api/collections")[1]["albums"]] == ["Lake days"]
    assert _post(walt, base + f"/api/albums/{private['id']}", {"add": ["scene:13:1"]})[0] == 404

    # Deleting is a mark: gone for everyone, and its maker or an admin can bring it back.
    assert _post(walt, base + f"/api/albums/{aid}", {"deleted": True}) == (200, {"album": None, "id": aid})
    assert [a["title"] for a in _get(walt, base + "/api/collections")[1]["albums"]] == []
    assert _post(flora, base + f"/api/albums/{aid}", {"add": ["scene:13:2"]})[0] == 404
    assert _post(flora, base + "/api/albums", {"title": "Lake days"})[0] == 200  # the name is free
    assert _post(walt, base + f"/api/albums/{aid}", {"deleted": False})[0] == 400  # ... so taken now
    status, back = _post(walt, base + f"/api/albums/{aid}", {"deleted": False, "title": "Lake days 2"})
    assert status == 200 and back["album"]["title"] == "Lake days 2"
    assert back["album"]["items"] == ["scene:13:1"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_page_tells_albums_apart_by_their_exact_names():
    """The store keeps "Christmas" and "Christmas's" as two albums, so the Album
    filter must too (a person's name is read more forgivingly), and an album opens
    and closes as a step of its own in the address."""
    script = """
const {matches, sigOf, FACETS, ALBUMS_OF} = await import(process.argv[1]);
ALBUMS_OF.set("scene:13:1", ["Christmas"]);
ALBUMS_OF.set("scene:13:2", ["Christmas's"]);
ALBUMS_OF.set("photo:7", ["Mom’s 60th", "Christmas"]);
const row = id => ({id, people: ["Josephine Calloway"], occasions: [], activities: [], comments: []});
const photo = {...row("photo:7"), key: "photo:7"};
const f = (album, who) => Object.fromEntries(FACETS.map(([k]) =>
  [k, new Set(k === "albums" ? [album] : k === "people" && who ? [who] : [])]));
const sig = q => sigOf(new URLSearchParams(q));
console.log(JSON.stringify({
  plain: ["13:1", "13:2"].map(id => matches(row(id), f("Christmas"), [])).concat(matches(photo, f("Christmas"), [])),
  possessive: ["13:1", "13:2"].map(id => matches(row(id), f("Christmas's"), [])),
  quote: [matches(photo, f("Mom’s 60th"), []), matches(photo, f("Moms 60th"), []), matches(photo, f("christmas"), [])],
  people: matches(row("13:1"), f("Christmas", "Josephine Calloway's"), []),
  steps: [sig("scene=13%3A1") !== sig("scene=13%3A1&addto=scene%3A13%3A1"),
          sig("item=photo%3A7") !== sig("item=photo%3A7&addto=photo%3A7"), sig("lib=1") !== sig("lib=1&addto=new"),
          sig("item=photo%3A7") !== sig("item=photo%3A7&sees=1")],
}));
"""
    app_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         check=True)
    out = json.loads(res.stdout)
    assert out["plain"] == [True, False, True]
    assert out["possessive"] == [False, True]
    assert out["quote"] == [True, False, False]
    assert out["people"] is True  # (names stay forgiving)
    assert out["steps"] == [True, True, True, True]
