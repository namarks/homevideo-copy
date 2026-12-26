"""Where photos were taken: the photo-places job and the town on the grid's rows."""
from __future__ import annotations

import pytest
from test_site import lib  # noqa: F401  (fixture, for ``site``)
from test_site_visibility import site  # noqa: F401  (fixture)


def test_photo_places_job_and_the_town_on_admin_rows(site, tmp_path):  # noqa: F811
    import time
    from pathlib import Path

    from test_site_exif import IPHONE, _jpeg_with, tiff
    from test_site_visibility import _get
    from test_site_visibility import _login as sign_in

    from homevideo.site.photos import read_places
    from homevideo.site.places import Places

    base, app, ids = site
    catalog = app.photos.catalog()
    with_gps = _jpeg_with(tmp_path, tiff(**IPHONE))
    Path(catalog[ids["josephine.jpg"]]["path"]).write_bytes(with_gps.read_bytes())
    gone = Path(catalog[ids["tabitha.jpg"]]["path"])
    kept = gone.read_bytes()
    gone.unlink()  # (the NAS is away for this one)
    places = Places()
    places._add("Pasadena, California", (34.1478, -118.1445), 138000)
    said = []

    # Outside the window nothing is read.
    night = time.struct_time((2026, 12, 15, 23, 30, 0, 1, 349, 0))
    counts = read_places(app.photos, app.store, places, window="08:00-21:00",
                         clock=lambda: night, log=said.append)
    assert counts["read"] == 0 and counts["stopped"] == "outside 08:00-21:00"
    assert app.store.photo_places() == {}

    counts = read_places(app.photos, app.store, places, log=said.append)
    assert (counts["todo"], counts["read"], counts["gps"], counts["town"]) == (3, 2, 1, 1)
    assert counts["unreachable"] == 1
    kept_places = app.store.photo_places()
    assert set(kept_places) == {ids["josephine.jpg"], ids["guess.jpg"]}
    assert kept_places[ids["guess.jpg"]] is None
    assert kept_places[ids["josephine.jpg"]][0] == pytest.approx(34.146019, abs=1e-5)
    assert app.store.photo_towns() == {ids["josephine.jpg"]: "Pasadena, California"}

    # The next run reads only what it could not reach before.
    gone.write_bytes(kept)
    counts = read_places(app.photos, app.store, places, log=said.append)
    assert (counts["todo"], counts["read"], counts["unreachable"]) == (1, 1, 0)
    assert read_places(app.photos, app.store, places, log=said.append)["todo"] == 0

    # A new town list: the towns are worked out again without reading a file.
    closer = Places()
    closer._add("Altadena, California", (34.1461, -118.1430), 42000)
    counts = read_places(app.photos, app.store, closer, again=True, log=said.append)
    assert counts["read"] == 0 and counts["town"] == 1
    assert app.store.photo_towns() == {ids["josephine.jpg"]: "Altadena, California"}

    # The grid: the admin's row carries the town; a login the photo is shared
    # with does not get it.
    ben, walt = sign_in(base, "ben"), sign_in(base, "walt")
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['josephine.jpg']}"],
                                           "level": "family"})
    ben(base + "/api/photo-settings", "POST", {"family": True})
    rows = {r["key"]: r for r in _get(ben, base + "/api/items")[1]["items"]}
    assert rows[f"photo:{ids['josephine.jpg']}"]["area"] == "Altadena, California"
    assert "area" not in rows[f"photo:{ids['guess.jpg']}"]
    rows = {r["key"]: r for r in _get(walt, base + "/api/items")[1]["items"]}
    assert f"photo:{ids['josephine.jpg']}" in rows and "area" not in rows[f"photo:{ids['josephine.jpg']}"]


def test_a_file_that_stops_reading_halfway_is_tried_again(site, tmp_path, monkeypatch):  # noqa: F811
    """The share goes away while a photo is being read: nothing is kept for it (not
    "no GPS point"), and the next run reads it."""
    from pathlib import Path

    from test_site_exif import IPHONE, _jpeg_with, tiff

    from homevideo.site import exif
    from homevideo.site.photos import read_places
    from homevideo.site.places import Places

    base, app, ids = site
    path = Path(app.photos.catalog()[ids["josephine.jpg"]]["path"])
    path.write_bytes(_jpeg_with(tmp_path, tiff(**IPHONE)).read_bytes())
    places = Places()
    places._add("Pasadena, California", (34.1478, -118.1445), 138000)
    whole = exif._jpeg

    def cut_off(fh, out):
        if fh.name == str(path):
            raise OSError(5, "Input/output error")
        return whole(fh, out)

    monkeypatch.setattr(exif, "_jpeg", cut_off)
    counts = read_places(app.photos, app.store, places, log=lambda m: None)
    assert counts["unreachable"] == 1 and ids["josephine.jpg"] not in app.store.photo_places()
    monkeypatch.setattr(exif, "_jpeg", whole)
    counts = read_places(app.photos, app.store, places, log=lambda m: None)
    assert (counts["todo"], counts["read"], counts["town"]) == (1, 1, 1)
    assert app.store.photo_towns() == {ids["josephine.jpg"]: "Pasadena, California"}
    # Elsewhere a file that cannot be read still just has nothing to say.
    assert exif.read(tmp_path / "nowhere.jpg") == {"exif": {}, "xmp": None}
