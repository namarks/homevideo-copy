"""What the family writes under a photo: anyone who may edit, on photos they may see."""

import json

from test_site import lib  # noqa: F401  (fixture)
from homevideo.site.store import Store
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def test_a_caption_under_a_photo(site, tmp_path):
    base, app, ids = site
    store = Store(tmp_path / "site.db")
    store.set_user("guest", "Guest", "testpassword", can_edit=False)
    ben, walt, guest = _login(base, "ben"), _login(base, "walt"), _login(base, "guest")
    josephine, tabitha = ids["josephine.jpg"], ids["tabitha.jpg"]
    row = lambda call, i: next((r for r in _get(call, base + "/api/items")[1]["items"]  # noqa: E731
                                if r["key"] == f"photo:{i}"), None)

    status, _, body = ben(base + f"/api/photo/{josephine}/caption", "POST",
                          {"caption": "  Mom at  the coast,\n1988 "})
    assert status == 200 and json.loads(body) == {"id": josephine, "caption": "Mom at the coast, 1988"}
    assert row(ben, josephine)["caption"] == "Mom at the coast, 1988"
    assert "caption" not in row(ben, tabitha)
    assert _get(ben, base + f"/api/photo/{josephine}")[1]["family_caption"] == "Mom at the coast, 1988"
    assert next(p for p in _get(ben, base + "/api/photos")[1]["photos"]
                if p["id"] == josephine)["caption"] == "Mom at the coast, 1988"

    # Walt may not see the photo yet: for him it is not there, caption and all.
    assert row(walt, josephine) is None
    assert walt(base + f"/api/photo/{josephine}/caption", "POST", {"caption": "x"})[0] == 404
    for call in (ben,):
        assert call(base + "/api/photo-settings", "POST", {"family": True})[0] == 200
        assert call(base + "/api/visibility", "POST",
                    {"items": [f"photo:{josephine}"], "level": "family"})[0] == 200
    assert row(walt, josephine)["caption"] == "Mom at the coast, 1988"
    assert row(guest, josephine)["caption"] == "Mom at the coast, 1988"
    # Anyone who may edit can change it; a view-only login can't.
    assert walt(base + f"/api/photo/{josephine}/caption", "POST",
                {"caption": "Mom at Carmel"})[0] == 200
    assert guest(base + f"/api/photo/{josephine}/caption", "POST", {"caption": "x"})[0] == 403
    assert row(ben, josephine)["caption"] == "Mom at Carmel"
    # Too long, not words, no such photo.
    assert walt(base + f"/api/photo/{josephine}/caption", "POST", {"caption": "x" * 501})[0] == 400
    assert walt(base + f"/api/photo/{josephine}/caption", "POST", {"caption": ["x"]})[0] == 400
    assert walt(base + "/api/photo/99999/caption", "POST", {"caption": "x"})[0] == 404
    assert row(ben, josephine)["caption"] == "Mom at Carmel"
    # Nothing takes it away again; every change was kept.
    assert walt(base + f"/api/photo/{josephine}/caption", "POST", {"caption": ""})[0] == 200
    assert "caption" not in row(ben, josephine)
    kept = Store(tmp_path / "site.db")._db().execute(
        "SELECT caption, username FROM photo_captions ORDER BY id").fetchall()
    assert [tuple(r) for r in kept] == [("Mom at the coast, 1988", "ben"),
                                        ("Mom at Carmel", "walt"), ("", "walt")]
