"""Typo-proof place suggestions for the "Where was it?" box."""

import json
import threading
from http.server import ThreadingHTTPServer

from test_site import _client, lib  # noqa: F401  (fixture)

from homevideo.site.places import Places, build
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store


def _city(gid, name, lat, lon, cc, admin1, pop):
    cols = [str(gid), name, name, "", str(lat), str(lon), "P", "PPL", cc, "", admin1,
            "", "", "", str(pop), "", "", "America/Los_Angeles", "2024-01-01"]
    return "\t".join(cols)


CITIES = "\n".join([
    _city(1, "San Francisco", 37.77, -122.42, "US", "CA", 864816),
    _city(2, "San Fernando", 34.28, -118.44, "US", "CA", 24322),
    _city(3, "Springfield", 37.21, -93.3, "US", "MO", 169176),
    _city(4, "Springfield", 39.8, -89.64, "US", "IL", 114394),
    _city(5, "Sacramento", 38.58, -121.49, "US", "CA", 524943),
    _city(6, "München", 48.14, 11.58, "DE", "02", 1260391),
    _city(7, "Paris", 48.85, 2.35, "FR", "11", 2138551),
])
COUNTRIES = "#ISO\tISO3\tnum\tfips\tCountry\nDE\tDEU\t276\tGM\tGermany\nFR\tFRA\t250\tFR\tFrance\n"
ADMIN1 = "US.CA\tCalifornia\tCalifornia\t1\nUS.MO\tMissouri\tMissouri\t2\nUS.IL\tIllinois\tIllinois\t3\n"


def _places(tmp_path):
    path = tmp_path / "places.tsv"
    assert build(CITIES, COUNTRIES, path, ADMIN1) == 7
    return Places(path)


def names(results):
    return [r["name"] for r in results]


def test_list_is_built_with_state_and_country_names(tmp_path):
    places = _places(tmp_path)
    assert len(places) == 7
    assert places.names[0] == "Paris, France"  # biggest first
    assert "San Francisco, California" in places.names
    assert "München, Germany" in places.names


def test_misspellings_still_find_the_town(tmp_path):
    places = _places(tmp_path)
    assert names(places.search("san frnaciso"))[0] == "San Francisco, California"
    assert names(places.search("sacramneto"))[0] == "Sacramento, California"
    assert names(places.search("munchen"))[0] == "München, Germany"
    assert names(places.search("san f"))[:2] == ["San Francisco, California",
                                                 "San Fernando, California"]
    assert places.search("s") == []
    hit = places.search("San Francisco")[0]
    assert (round(hit["lat"]), round(hit["lon"])) == (38, -122) and hit["used"] == 0


def test_places_already_used_come_first(tmp_path):
    places = _places(tmp_path)
    got = places.search("sprngfield", {"Springfield, Illinois": 3})
    assert names(got)[:2] == ["Springfield, Illinois", "Springfield, Missouri"]
    assert got[0]["used"] == 3 and "lat" in got[0]
    # A place only the family knows still shows, with no town list at all.
    assert names(Places().search("grandma", {"Grandma's farm, Iowa": 1})) == [
        "Grandma's farm, Iowa"]


def test_places_api(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    app = App(lib, store, places=_places(tmp_path))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        call = _client()
        assert call(base + "/api/places?q=springfield")[0] == 401
        call(base + "/api/login", "POST", {"username": "ben", "password": "testpassword"})
        call(base + "/api/scenes/13%3A1", "PATCH", {"area": "Springfield, Illinois"})
        status, _, body = call(base + "/api/places?q=sprngfield%20")
        got = json.loads(body)["places"]
        assert status == 200 and got[0] == {
            "name": "Springfield, Illinois", "used": 1, "lat": 39.8, "lon": -89.64}
        assert json.loads(call(base + "/api/places?q=")[2]) == {"places": []}
    finally:
        httpd.shutdown()
