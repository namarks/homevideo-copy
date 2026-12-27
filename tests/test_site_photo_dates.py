"""When a photo is from, as the family says it (POST /api/photo/<id>/date)."""

import json

from test_site import lib  # noqa: F401  (fixture)
from homevideo.site.store import Store
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def test_a_photo_is_from_when_the_family_says(site, tmp_path):  # noqa: F811
    base, app, ids = site
    Store(tmp_path / "site.db").set_user("guest", "Guest", "testpassword", can_edit=False)
    ben, walt, guest = _login(base, "ben"), _login(base, "walt"), _login(base, "guest")
    photo = ids["josephine.jpg"]
    app.photos.catalog()
    row = lambda: next(r for r in _get(ben, base + "/api/items")[1]["items"] if r["key"] == f"photo:{photo}")  # noqa: E731
    say = lambda who, **what: who(base + f"/api/photo/{photo}/date", "POST", what)  # noqa: E731
    was = row()["date"]
    status, _, body = say(ben, date="1978", approximate=True)
    assert status == 200 and json.loads(body) == {"id": photo, "date": "1978", "approximate": True, "said": True}
    assert row()["date"] == "1978" and row()["approximate"] is True
    assert _get(ben, base + f"/api/photo/{photo}")[1]["when"] == {"date": "1978", "approximate": True}
    # Newest first goes by it too: the oldest of all now.
    listed = [p["id"] for p in _get(ben, base + "/api/photos")[1]["photos"]]
    assert len(listed) > 1 and listed[-1] == photo
    # Not a date; a view-only login; and one who may not see it yet: for him it isn't there.
    assert say(ben, date="long ago")[0] == 400
    assert say(guest, date="1979")[0] == 403 and say(walt, date="1979")[0] == 404
    # Taken back: what the photo itself says counts again.
    assert json.loads(say(ben, date="")[2])["said"] is False
    assert row()["date"] == was and "approximate" not in row()
    assert "when" not in _get(ben, base + f"/api/photo/{photo}")[1]
