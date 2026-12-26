"""Discs and requested titles: what is said of each, who may ask, who sees it at all."""

import json
import subprocess
import sys
import threading
from http.server import ThreadingHTTPServer

import pytest

from homevideo.site.discs import coming, disc_fields, disc_state, find, import_discs, same, wanted
from homevideo.site.library import Library
from homevideo.site.media import MediaLibrary
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store
from homevideo.site.uploads import Uploads

from test_site_media import FakeArr, _movie, _signed_in

JPEG = b"\xff\xd8\xff-made-up"


def _row(title, year=None, kind="movie", **more):
    return {"kind": kind, "title": title, "year": year, "number": None, "what": "main", "season": None,
            "state": None, **more}


def _upload(title, year, parts=("movie",), stage="working", kind="movie", number=99, season=None):
    return {"stage": stage, "kind": kind, "match": {"id": number, "title": title, "year": year},
            "files": [{"part": p, "season": season} for p in parts]}


def test_the_same_title_by_number_or_by_name_and_year():
    assert same(_row("The Long Picnic", 1950), _row("Long Picnic", 1951))
    assert not same(_row("The Long Picnic", 1950), _row("The Long Picnic", 1968))
    assert not same(_row("The Long Picnic", 1950), _row("The Long Picnic", 1950, kind="tv"))
    # Numbers decide when both have one, whatever the title says.
    assert same(_row("Picnic", 1950, number=5), _row("Le pique-nique", 1949, number=5))
    assert not same(_row("Picnic", 1950, number=5), _row("Picnic", 1950, number=6))
    two = [_row("Picnic", 1950, id="m1"), _row("Picnic", 1968, id="m2")]
    assert find(_row("Picnic", 1968), two)["id"] == "m2"
    assert find(_row("Picnic", 1951), two)["id"] == "m1"
    assert find(_row("Picnic"), two) is None  # which of the two can't be said


def test_what_is_on_its_way_is_the_disc_that_was_sent():
    main, extras = _row("Picnic", 1950), _row("Picnic", 1950, what="extras")
    assert coming(main, [_upload("Picnic", 1950, ("movie", "extra"))])
    assert not coming(extras, [_upload("Picnic", 1950, ("movie", "extra"))])
    assert coming(extras, [_upload("Picnic", 1950, ("extra", "extra"))])
    assert not coming(main, [_upload("Picnic", 1950, stage="added")])
    assert not coming(main, [_upload("Picnic", 1950, stage="stopped")])
    show = _row("Picnic Street", 1990, "tv", season=3)
    assert coming(show, [_upload("Picnic Street", 1990, ("episode",), kind="tv", season=3)])
    assert not coming(show, [_upload("Picnic Street", 1990, ("episode",), kind="tv", season=2)])


def test_a_discs_state():
    movie = {"id": "m1", "kind": "movie"}
    assert disc_state(_row("Picnic"), None, [])["state"] == "todo"
    assert disc_state(_row("Picnic", state="copied"), None, [])["state"] == "copied"
    assert disc_state(_row("Picnic", state="copied"), movie, [])["state"] == "library"
    assert disc_state(_row("Picnic", state="copy"), movie, [])["state"] == "copy"
    # Nothing tells whether a disc's extras are in: only a person can.
    assert disc_state(_row("Picnic", what="extras"), movie, [])["state"] == "todo"
    assert disc_state(_row("Picnic", what="extras", state="library"), movie, [])["state"] == "library"
    show = {"id": "s1", "kind": "tv", "have": {1: 2, 2: 6}, "total": {1: 6, 2: 6}}
    first = disc_state(_row("Street", kind="tv", season=1), show, [])
    assert (first["state"], first["have"], first["total"]) == ("todo", 2, 6)
    assert disc_state(_row("Street", kind="tv", season=2), show, [])["state"] == "library"
    assert disc_state(_row("Street", kind="tv", season=9), show, [])["state"] == "todo"


def test_a_request_for_one_season_is_for_that_seasons_discs():
    ask = _row("Street", kind="tv", note="Season 2", people=["rosa"])
    first, second = _row("Street", kind="tv", season=1), _row("Street", kind="tv", season=2)
    assert not wanted(ask, first) and wanted(ask, second)
    assert wanted(ask | {"note": ""}, first) and wanted(ask | {"note": "the early ones"}, first)
    sent = _upload("Street", None, ("episode",), kind="tv", season=1)
    assert not coming(ask, [sent]) and coming(ask | {"note": ""}, [sent])
    assert coming(ask, [_upload("Street", None, ("episode",), kind="tv", season=2)])
    assert not wanted(ask, second | {"state": "copy"}) and not wanted(ask, second | {"what": "extras"})


def test_a_discs_fields_are_checked():
    assert disc_fields({"title": " The  Long Picnic "})["title"] == "The Long Picnic"
    assert disc_fields({"note": ""}, whole=False) == {"note": ""}
    for bad in ({}, {"title": "x", "year": "1950"}, {"title": "x", "kind": "book"}, {"title": 5},
                {"title": "x", "state": "gone"}, {"title": "x", "season": -1}, {"title": "x", "kind": ["tv"]}):
        with pytest.raises(ValueError):
            disc_fields(bad)


class Arr(FakeArr):
    def get(self, path):
        if path.startswith("movie/lookup"):
            return [{"tmdbId": 501, "title": "Sintel", "year": 2010, "id": 1, "images": []},
                    {"tmdbId": 77, "title": "The Long Picnic", "year": 1950, "overview": "A basket.",
                     "images": [{"coverType": "poster", "remoteUrl": "https://image.tmdb.org/t/p/original/a.jpg"}]}]
        return super().get(path)


@pytest.fixture
def app(tmp_path):
    root = tmp_path / "library"
    root.mkdir()
    (tmp_path / "out").mkdir()
    (tmp_path / "uploads").mkdir()
    radarr = Arr({"movie": [_movie(1, "Sintel", "Sintel.mp4") | {"tmdbId": 501}]})
    sonarr = FakeArr({
        "series": [{"id": 7, "title": "Picnic Street", "year": 1990, "tvdbId": 9,
                    "seasons": [{"seasonNumber": 1, "statistics": {"totalEpisodeCount": 2}}]}],
        "episodefile?seriesId=7": [{"id": 70, "path": "/media/TV/e1.mp4", "size": 5}],
        "episode?seriesId=7": [{"id": 701, "seasonNumber": 1, "episodeNumber": 1, "hasFile": True, "episodeFileId": 70}]})
    store = Store(tmp_path / "site.db")
    for name in ("ben", "guest", "walt"):
        store.set_user(name, name.title(), "testpassword", can_edit=name != "guest")
    store.update_user("ben", is_admin=True)
    return App(Library(tmp_path / "out"), store, media=MediaLibrary(radarr, sonarr, {"/media": root}),
               media_logins={"ben", "guest"}, uploads=Uploads(tmp_path / "uploads"))


@pytest.fixture
def ask(app):
    """ask("ben", "GET", "/api/discs") -> (status, answer)."""
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base, signed = f"http://127.0.0.1:{httpd.server_address[1]}", {}

    def call(who, method, path, body=None):
        if who not in signed:
            signed[who] = _signed_in(base, who)
        status, headers, data = signed[who](base + path, method, body)
        return status, json.loads(data) if "json" in headers.get("Content-Type", "") else data
    yield call
    httpd.shutdown()


EVERY = [("GET", "/api/discs", None), ("POST", "/api/requests", {"title": "Picnic"}),
         ("POST", "/api/requests/1", {"on": True}), ("GET", "/api/requests/search?kind=movie&name=x", None),
         ("GET", "/media/disc/1", None), ("GET", "/media/request/1", None), ("POST", "/api/discs", {"title": "x"}),
         ("PATCH", "/api/discs/1", {"title": "x"}), ("DELETE", "/api/discs/1", None),
         ("PATCH", "/api/requests/1", {"outcome": "no"}), ("DELETE", "/api/requests/1", None),
         ("POST", "/api/requests/seen", {})]


def test_nobody_without_movies_on_the_page_finds_any_of_it(app, ask):
    app.store.add_discs([disc_fields({"title": "Sintel"}) | {"picture": JPEG}], "ben")
    app.ask_for({"title": "Picnic"}, {"username": "ben"})
    for method, path, body in EVERY:  # (guest has movies in the apps, not on the page yet)
        assert ask("guest", method, path, body)[0] == 404, path
        assert ask("walt", method, path, body)[0] == 404, path
    assert "requests_new" not in ask("guest", "GET", "/api/library")[1]
    app.store.set_setting("movies_for_all", "1")
    assert ask("guest", "GET", "/api/discs")[0] == 200
    assert ask("guest", "GET", "/media/disc/1") == (200, JPEG)
    assert ask("walt", "GET", "/api/discs")[0] == 404  # (may not watch at all)
    for method, path, body in EVERY[6:]:
        assert ask("guest", method, path, body)[0] == 403, path


def test_the_list_follows_the_library(app, ask):
    app.store.add_discs([disc_fields(d) for d in (
        {"title": "Sintel", "year": 2010, "state": "copied"}, {"title": "The Long Picnic", "year": 1950, "note": "scratched"},
        {"title": "Picnic Street", "kind": "tv", "season": 1}, {"title": "Sintel", "year": 2010, "state": "copy"})], "ben")
    status, data = ask("ben", "GET", "/api/discs")
    assert status == 200 and [d["state"] for d in data["discs"]] == ["library", "todo", "todo", "copy"]
    assert data["discs"][0]["item"] == "m1" and (data["discs"][2]["have"], data["discs"][2]["total"]) == (1, 2)
    started = app.uploads.start({"kind": "movie", "match": {"id": 77, "title": "The Long Picnic", "year": 1950},
                                 "files": [{"name": "a.mkv", "size": 5, "part": "movie"}]}, "ben")
    assert started["stage"] == "sending"
    assert ask("ben", "GET", "/api/discs")[1]["discs"][1]["state"] == "on_way"
    # A note is the admins'; a movie somebody may not see is not said to be there.
    app.store.set_setting("movies_for_all", "1")
    app.store.set_visibility("media:m1", "private", ["ben"], "ben")
    seen = ask("guest", "GET", "/api/discs")[1]["discs"]
    assert "note" not in seen[1] and "hand" not in seen[1]
    assert (seen[0]["state"], seen[0]["item"]) == ("copied", None)


def test_an_admin_changes_the_list(app, ask):
    status, data = ask("ben", "POST", "/api/discs", {"title": "Picnic", "year": 1950, "number": 77})
    n = data["discs"][0]["id"]
    assert status == 200 and data["discs"][0]["state"] == "todo"
    assert ask("ben", "PATCH", f"/api/discs/{n}", {"state": "library"})[1]["discs"][0]["state"] == "library"
    assert app.store.discs()[0]["number"] == 77
    ask("ben", "PATCH", f"/api/discs/{n}", {"title": "Sintel", "year": 2010, "state": None})
    assert app.store.discs()[0]["number"] is None  # (it was the other title's)
    assert ask("ben", "GET", "/api/discs")[1]["discs"][0]["item"] == "m1"
    assert ask("ben", "PATCH", f"/api/discs/{n}", {"title": ""})[0] == 400
    assert ask("ben", "PATCH", "/api/discs/99", {"title": "x"})[0] == 404
    assert ask("ben", "DELETE", f"/api/discs/{n}")[1]["discs"] == []
    assert ask("ben", "DELETE", f"/api/discs/{n}")[0] == 404


def test_asking_for_a_title(app, ask, monkeypatch):
    app.store.set_setting("movies_for_all", "1")
    app.store.add_discs([disc_fields({"title": "The Long Picnic", "year": 1950})], "ben")
    monkeypatch.setattr(app.uploads, "poster", lambda kind, number: JPEG if (kind, number) == ("movie", "77") else None)
    found = ask("guest", "GET", "/api/requests/search?kind=movie&name=The%20Long%20Picnic")[1]["matches"]
    assert [(m["id"], m["item"]) for m in found] == [(77, None), (501, "m1")]
    assert ask("guest", "POST", "/api/requests", {"title": "Sintel", "year": 2010})[0] == 409
    want = {"title": "The Long Picnic", "year": 1950, "number": 77}
    status, data = ask("guest", "POST", "/api/requests", want)
    one = data["requests"][0]
    assert status == 200 and (one["state"], one["people"], one["mine"]) == ("on_disc", ["Guest"], True)
    assert data["discs"][0]["asked"] == one["id"]
    assert ask("guest", "GET", f"/media/request/{one['id']}") == (200, JPEG)
    assert ask("ben", "GET", "/api/library")[1]["requests_new"] == 1
    ask("ben", "POST", "/api/requests/seen", {})
    assert ask("ben", "GET", "/api/library")[1]["requests_new"] == 0
    # Asked for again, from the list this time: the same request, by two.
    data = ask("ben", "POST", "/api/requests", {"disc": data["discs"][0]["id"]})[1]
    assert [r["people"] for r in data["requests"]] == [["Guest", "Ben"]]
    assert ask("guest", "POST", f"/api/requests/{one['id']}", {"on": False})[1]["requests"][0]["people"] == ["Ben"]
    assert ask("ben", "POST", f"/api/requests/{one['id']}", {"on": False})[1]["requests"] == []
    assert ask("guest", "POST", f"/api/requests/{one['id']}", {"on": True})[0] == 404
    for bad in ({}, {"title": "x", "kind": "book"}, {"disc": 99}, {"title": "x", "number": "77"}):
        assert ask("guest", "POST", "/api/requests", bad)[0] in (400, 404)


def test_an_admin_answers_a_request(app, ask):
    app.store.set_setting("movies_for_all", "1")
    rid = ask("guest", "POST", "/api/requests", {"title": "Picnic", "year": 1950})[1]["requests"][0]["id"]
    one = ask("ben", "PATCH", f"/api/requests/{rid}", {"outcome": "no", "answer": "Not on any disc"})[1]["requests"][0]
    assert (one["state"], one["answer"]) == ("no", "Not on any disc")
    status, said = ask("guest", "POST", "/api/requests", {"title": "Picnic", "year": 1950})
    assert status == 409 and "Not on any disc" in said["error"]
    assert ask("ben", "PATCH", f"/api/requests/{rid}", {"outcome": None})[1]["requests"][0]["state"] == "asked"
    assert ask("ben", "PATCH", f"/api/requests/{rid}", {"outcome": "soon"})[0] == 400
    # A show can be there in part: only an admin says that it is what was meant.
    show = {"kind": "tv", "title": "Picnic Street", "year": 1990, "number": 9}
    asked = ask("guest", "POST", "/api/requests", show | {"note": "Season 2"})[1]["requests"]
    street = next(r for r in asked if r["kind"] == "tv")
    assert (street["state"], street["item"], street["have"]) == ("asked", "s7", 1)
    assert len(ask("guest", "POST", "/api/requests", show | {"note": "Season 3"})[1]["requests"]) == 3
    done = ask("ben", "PATCH", f"/api/requests/{street['id']}", {"outcome": "added"})[1]["requests"]
    assert next(r for r in done if r["id"] == street["id"])["state"] == "library" and done[-1]["id"] == street["id"]
    assert len(ask("ben", "DELETE", f"/api/requests/{rid}")[1]["requests"]) == 2


def test_a_list_is_imported_once(app, tmp_path):
    folder = tmp_path / "list"
    folder.mkdir()
    (folder / "01.jpg").write_bytes(JPEG)
    file = folder / "discs.json"
    file.write_text(json.dumps({"title": "The top shelf", "discs": [
        {"title": "Picnic", "year": 1950, "picture": "01.jpg"}, {"title": "Sintel", "state": "library"}]}))
    assert import_discs(app.store, file, "ben", dry_run=True) == 2 and app.store.discs() == []
    run = subprocess.run([sys.executable, "-m", "homevideo.site", "import-discs", "--db", app.store.path, str(file)],
                         capture_output=True, text=True)
    assert run.returncode == 0 and "2 discs added" in run.stdout, run.stderr
    first = app.store.discs()[0]
    assert app.store.disc_picture(first["id"]) == JPEG
    assert app.discs_payload({"username": "ben", "is_admin": 1})["title"] == "The top shelf"
    with pytest.raises(ValueError):
        import_discs(app.store, file, "ben")
    assert len(app.store.discs()) == 2
    (folder / "01.jpg").write_bytes(b"GIF89a")
    with pytest.raises(ValueError):
        import_discs(Store(tmp_path / "other.db"), file, "ben")
