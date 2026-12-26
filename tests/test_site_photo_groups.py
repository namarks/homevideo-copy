"""Unnamed look-alike groups found only on photos (``faces group`` on a database
that never saw Immich): on the People page and their own page, for admins, who
are the only logins sent faces nobody confirmed."""

import json

from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def _post(call, url, body):
    status, _, raw = call(url, "POST", body)
    return status, (json.loads(raw) if raw else None)


def _photo_group(app, ids):
    """Two unnamed faces on two photos, made one unnamed group (as `faces group` does)."""
    faces = []
    for pic in ("guess.jpg", "tabitha.jpg"):
        path = app.photos.catalog()[ids[pic]]["path"]
        fid, _ = app.faces.add_face(path, (0.6, 0.1, 0.9, 0.6), "engine", drawn=False,
                                    source="detected", lock=False)
        faces.append(fid)
    with app.faces.connect(write=True) as db:
        group = db.execute("INSERT INTO person (name, name_key, created_at, created_by) "
                           "VALUES ('', '', 0, 'engine')").lastrowid
        db.executemany("UPDATE face SET person_id = ? WHERE id = ?", [(group, f) for f in faces])
    app.photos._cache = None
    app.photos.catalog()  # (the site builds it in the background)
    return group, faces


def test_a_group_only_on_photos_is_asked_about(site):  # noqa: F811
    base, app, ids = site
    group, faces = _photo_group(app, ids)
    ben, walt = _login(base, "ben"), _login(base, "walt")

    row = next(g for g in _get(ben, base + "/api/people")[1]["unknown"] if g["group"] == group)
    assert (row["faces"], row["videos"], row["tapes"], row["photos"]) == (2, 0, 0, 2)
    assert row["cover"]["photo"] in (ids["guess.jpg"], ids["tabitha.jpg"])
    # Walt is never sent a face nobody confirmed on a photo: no such group for him.
    assert group not in {g["group"] for g in _get(walt, base + "/api/people")[1]["unknown"]}

    status, page = _get(ben, f"{base}/api/person?group={group}")
    assert status == 200 and page["total"] == 2 and page["on_photos"] == 2
    assert {f["id"] for f in page["faces"]} == set(faces)
    assert all(f["photo"] in (ids["guess.jpg"], ids["tabitha.jpg"]) and f["crop"]
               and f["scene"] is None for f in page["faces"])
    status, page = _get(walt, f"{base}/api/person?group={group}")
    assert status != 200 or (page["total"] == 0 and "on_photos" not in page)

    # Walt can neither name nor set aside faces he is never shown.
    assert _post(walt, base + "/api/people/assign", {"ids": faces, "name": "Kate"})[0] == 404
    assert _post(walt, base + "/api/people/not-family", {"groups": [group]})[0] == 404

    # Named in one go from the group's page: on the photos at once, and off the list.
    status, out = _post(ben, base + "/api/people/assign", {"ids": faces, "name": "Kate Calloway"})
    assert status == 200 and out["named"] == 2, out
    for pic in ("guess.jpg", "tabitha.jpg"):
        assert "Kate Calloway" in app.photos.people_in(app.photos.catalog()[ids[pic]])
    people = _get(ben, base + "/api/people")[1]
    assert group not in {g["group"] for g in people["unknown"]}
    assert any(p["name"] == "Kate Calloway" and p["photos"] == 2 for p in people["named"])
    assert _post(ben, base + "/api/faces/undo", {"batch": out["batch"]})[0] == 200


def test_a_photo_group_can_be_set_aside(site):  # noqa: F811
    base, app, ids = site
    group, faces = _photo_group(app, ids)
    ben = _login(base, "ben")
    status, out = _post(ben, base + "/api/people/not-family", {"groups": [group]})
    assert status == 200, out
    people = _get(ben, base + "/api/people")[1]
    assert group not in {g["group"] for g in people["unknown"]}
    assert group in {g["group"] for g in people["aside"]}
    # Taking it back out of a group: "Not the same person" from its page.
    status, out = _post(ben, base + "/api/people/reject", {"ids": faces[:1]})
    assert status == 200 and out["rejected"] == 1
