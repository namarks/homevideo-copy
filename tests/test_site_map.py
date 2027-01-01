"""The library's map: where places are, the map's pictures, /api/map, and where a
phone's video was taken."""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture, for ``site``)
from test_site_places import _places
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import maptiles
from homevideo.site.maptiles import Tiles
from homevideo.site.photos import read_places, video_gps
from homevideo.site.videotags import parse_iso6709

PNG = b"\x89PNG\r\n\x1a\n" + b"tile"


def test_a_place_name_is_found_on_the_town_list(tmp_path):
    places = _places(tmp_path)
    assert places.locate("Springfield, Illinois") == (39.8, -89.64)
    assert places.locate("springfield, il") == (39.8, -89.64)  # a state's two letters
    assert places.locate("Springfield, Mis") == (37.21, -93.3)  # the start of its name
    assert places.locate("Springfield") == (37.21, -93.3)  # the biggest namesake
    assert places.locate("Springfield, USA") == (37.21, -93.3)
    assert places.locate("Munchen, Germany") == (48.14, 11.58)  # accents forgiven
    assert places.locate("Springfield, France") is None
    assert places.locate("Grandma's farm, Iowa") is None
    assert places.locate("") is None


def test_map_pictures_are_fetched_once_and_kept(tmp_path):
    asked = []

    def fetch(url):
        asked.append(url)
        return PNG

    tiles = Tiles("https://tiles.example/{z}/{x}/{y}.png", tmp_path / "t", fetch=fetch)
    assert tiles.get(3, 2, 1) == PNG and tiles.get(3, 2, 1) == PNG
    assert asked == ["https://tiles.example/3/2/1.png"]
    assert tiles.path(3, 2, 1).read_bytes() == PNG
    # Another tile server, the same folder: its own pictures, not the last one's.
    other = Tiles("https://other.example/{z}/{x}/{y}.png", tmp_path / "t", fetch=fetch)
    assert other.path(3, 2, 1) != tiles.path(3, 2, 1)
    assert other.get(3, 2, 1) == PNG and asked[-1] == "https://other.example/3/2/1.png"
    # Numbers no map has: nothing is asked.
    assert tiles.get(3, 8, 0) is None and tiles.get(20, 0, 0) is None and len(asked) == 2
    with pytest.raises(ValueError):
        Tiles("https://tiles.example/{z}/{x}.png", tmp_path)


def test_an_unreachable_map_server_still_shows_what_was_kept(tmp_path, monkeypatch):
    calls = []

    def down(url):
        calls.append(url)
        raise OSError("no network")

    tiles = Tiles("https://tiles.example/{z}/{x}/{y}.png", tmp_path, fetch=down)
    old = tiles.path(1, 0, 0)
    old.parent.mkdir(parents=True)
    old.write_bytes(PNG)
    monkeypatch.setattr(maptiles, "KEEP_DAYS", 0)  # (every kept tile is old)
    assert tiles.get(1, 0, 0) == PNG and len(calls) == 1
    # Down a moment ago: not asked again right away, kept tiles still answer.
    assert tiles.get(1, 1, 0) is None and tiles.get(1, 0, 0) == PNG and len(calls) == 1


def test_where_a_phone_video_was_taken(tmp_path):
    assert parse_iso6709("+37.7749-122.4194+050.000/") == {"lat": 37.7749, "lon": -122.4194}
    assert parse_iso6709("-33.8688+151.2093/") == {"lat": -33.8688, "lon": 151.2093}
    assert parse_iso6709("+00.0000+000.0000/") is None and parse_iso6709("nowhere") is None
    with pytest.raises(OSError):
        video_gps(str(tmp_path / "gone.mov"))
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    made = []
    for name, tags in (("iphone.mov", ["-movflags", "use_metadata_tags", "-metadata",
                                       "com.apple.quicktime.location.ISO6709=+37.7749-122.4194+050.000/"]),
                       ("android.mp4", ["-metadata", "location=+37.7749-122.4194/"]),
                       ("none.mp4", [])):
        out = tmp_path / name
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=d=0.2:s=32x24",
                        *tags, "-y", str(out)], check=True, stdin=subprocess.DEVNULL)
        made.append(video_gps(str(out)))
    assert made == [{"lat": 37.7749, "lon": -122.4194}] * 2 + [None]


def test_the_map_says_where_things_are_as_each_login_may_see(site, tmp_path, monkeypatch):  # noqa: F811
    base, app, ids = site
    app.places = _places(tmp_path)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    # Before any sign-in, nothing.
    from test_site import _client
    assert _client()(base + "/api/map")[0] == 401
    assert _client()(base + "/map/tile/1/0/0.png")[0] == 401
    # Videos: an area on the town list, one that isn't, and a map point.
    ben(base + "/api/scenes/13%3A1", "PATCH", {"area": "Springfield, Illinois"})
    ben(base + "/api/scenes/13%3A2", "PATCH", {"area": "Grandma's farm", "gps": "34.3, -118.0"})
    app.store.set_photo_places([(ids["josephine.jpg"], 37.7749, -122.4194, "San Francisco, California"),
                                (ids["guess.jpg"], None, None, None)])
    # (While the photos are first gathered, the map says so and is asked again.)
    # Said to be still gathering here: really doing so, it may be done before the answer.
    with monkeypatch.context() as m:
        m.setattr(app.photos, "ready", lambda *a, **k: False)
        assert _get(ben, base + "/api/map")[1].get("warming") is True
    app.photos.catalog()
    got = _get(ben, base + "/api/map")[1]
    assert "warming" not in got
    assert got["towns"] == {"Springfield, Illinois": [39.8, -89.64], "San Francisco, California": [37.77, -122.42]}
    assert got["photos"] == {str(ids["josephine.jpg"]): [37.7749, -122.4194]}
    assert got["tiles"] is False and got["credit"] == ""
    lib_rows = {s["id"]: s for s in _get(ben, base + "/api/library")[1]["scenes"]}
    assert lib_rows["13:2"]["gps"] == [34.3, -118.0]  # (a video's own point)
    # Another login gets the points of the photos shared with it, and no others
    # (nor the photos' towns, which stay with the admins' rows).
    assert _get(walt, base + "/api/map")[1]["photos"] == {}
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['josephine.jpg']}"], "level": "family"})
    ben(base + "/api/photo-settings", "POST", {"family": True})
    got = _get(walt, base + "/api/map")[1]
    assert got["photos"] == {str(ids["josephine.jpg"]): [37.7749, -122.4194]}
    assert got["towns"] == {"Springfield, Illinois": [39.8, -89.64]}
    rows = {r["key"]: r for r in _get(walt, base + "/api/items")[1]["items"]}
    assert "area" not in rows[f"photo:{ids['josephine.jpg']}"]
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{ids['josephine.jpg']}"], "level": "private"})
    assert _get(walt, base + "/api/map")[1]["photos"] == {}
    # (Nor to another admin kept from that photo: not even its town.)
    app.store.update_user("walt", is_admin=True)
    got = _get(walt, base + "/api/map")[1]
    assert got["photos"] == {} and got["towns"] == {"Springfield, Illinois": [39.8, -89.64]}
    assert "San Francisco, California" in _get(ben, base + "/api/map")[1]["towns"]
    app.store.update_user("walt", is_admin=False)
    # A video hidden from a login: its town is not sent to that login.
    ben(base + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})
    assert _get(walt, base + "/api/map")[1]["towns"] == {}

    # Map pictures, through the site.
    assert walt(base + "/map/tile/1/0/0.png")[0] == 404  # (none set up)
    app.tiles = Tiles("https://tiles.example/{z}/{x}/{y}.png", tmp_path / "tiles",
                      fetch=lambda url: PNG)
    got = _get(walt, base + "/api/map")[1]
    assert got["tiles"] is True and "OpenStreetMap" in got["credit"]
    status, headers, body = walt(base + "/map/tile/1/0/0.png")
    assert status == 200 and body == PNG and headers["Content-Type"] == "image/png"
    for bad in ("/map/tile/1/2/0.png", "/map/tile/1/0/x.png", "/map/tile/1/0/0.jpg"):
        assert walt(base + bad)[0] == 404


def test_the_photo_places_job_reads_phone_videos_too(site, monkeypatch):  # noqa: F811
    from test_site_phone_videos import _add_video

    from homevideo.site import photos as photos_mod

    base, app, ids = site
    mid = _add_video(app)
    monkeypatch.setattr(photos_mod, "video_gps", lambda path: {"lat": 38.58, "lon": -121.49})

    class Near:
        def nearest(self, lat, lon):
            return {"name": "Sacramento, California", "km": 1.0}
    counts = read_places(app.photos, app.store, Near(), log=lambda m: None)
    assert counts["todo"] == 4 and app.store.photo_places()[mid] == (38.58, -121.49)
    assert app.store.photo_points()[mid] == (38.58, -121.49)


def test_the_map_is_a_place_of_its_own_for_the_back_button():
    search_js = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
const {sigOf} = await import(process.argv[1]);
console.log(JSON.stringify(["lib=1", "lib=1&map=1", "q=beach&map=1", "map=1&item=photo:3",
  "map=1&view=people"].map(h => sigOf(new URLSearchParams(h)))));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(search_js)],
                         capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == ["library", "map", "map", "map|item", "people"]
