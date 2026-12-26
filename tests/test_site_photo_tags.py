"""Tagging people on a photo from the photo viewer: name a face that was found,
fix a guess, or put someone on the photo with a box drawn around them."""

import json

from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def _post(call, url, body):
    status, _, raw = call(url, "POST", body)
    return status, (json.loads(raw) if raw else None)


def test_tag_people_on_a_photo(site):  # noqa: F811
    base, app, ids = site
    ben = _login(base, "ben")
    mid = ids["josephine.jpg"]
    url = f"{base}/api/photo/{mid}/faces"
    status, info = _get(ben, f"{base}/api/photo/{mid}")
    friend = next(f for f in info["faces"] if f["name"] == "Some Friend")
    assert friend["guess"] and isinstance(friend["id"], int)

    # A guess fixed: it's Tabitha. Shown at once, and in the grid's people.
    status, out = _post(ben, url, {"face": friend["id"], "name": "tabitha finch"})
    assert status == 200, out
    names = {f["name"]: f for f in out["info"]["faces"]}
    assert "Tabitha Finch" in names and not names["Tabitha Finch"]["guess"]  # spelling everyone uses
    assert "Some Friend" not in names
    assert "Tabitha Finch" in app.photos.people_in(app.photos.catalog()[mid])

    # Someone far away with no face found: a box drawn around them.
    status, out = _post(ben, url, {"box": [0.85, 0.6, 0.9, 0.7], "name": "Ben Calloway"})
    assert status == 200, out
    drawn = next(f for f in out["info"]["faces"] if f["name"] == "Ben Calloway")
    assert drawn["box"] == [0.85, 0.6, 0.9, 0.7] and not drawn["guess"]

    # Undo takes the box back off the photo straight away.
    status, _ = _post(ben, f"{base}/api/faces/undo", {"batch": out["batch"]})
    assert status == 200
    status, info = _get(ben, f"{base}/api/photo/{mid}")
    assert "Ben Calloway" not in {f["name"] for f in info["faces"]}

    # "Not this person" leaves the face unnamed.
    tabitha = next(f for f in info["faces"] if f["name"] == "Tabitha Finch")
    status, out = _post(ben, url, {"face": tabitha["id"], "name": None})
    assert status == 200
    assert next(f for f in out["info"]["faces"] if f["id"] == tabitha["id"])["name"] is None


def test_tagging_a_photo_checks_what_is_asked(site):  # noqa: F811
    base, app, ids = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    mid = ids["josephine.jpg"]
    url = f"{base}/api/photo/{mid}/faces"
    other = next(f["id"] for f in app.photos.catalog()[ids["tabitha.jpg"]]["faces"])
    assert _post(ben, url, {"face": other, "name": "X"})[0] == 404  # not on this photo
    assert _post(ben, url, {"box": [0.1, 0.1, 0.2, 0.2]})[0] == 400  # no name
    assert _post(ben, url, {"box": [0.1, 0.1], "name": "X"})[0] == 400  # bad box
    assert _post(ben, url, {"box": [0.1, 0.1, 0.2, 0.2], "name": "  "})[0] == 400
    assert _post(ben, f"{base}/api/photo/999999/faces", {"box": [0, 0, 1, 1], "name": "X"})[0] == 404
    # Walt may edit but can't see this photo (photos are admins-only here).
    assert _post(walt, url, {"box": [0.1, 0.1, 0.2, 0.2], "name": "X"})[0] == 404
