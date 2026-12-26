"""One answer for a tape: a town given to every video of it that has no place yet."""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer

import pytest
from test_site import _client, _tape

from homevideo.site.library import Library
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store


@pytest.fixture
def tapes(tmp_path):
    out, media = tmp_path / "out", tmp_path / "media"
    titles = ["Beach", "Lunch", "Blank or noise", "Sunset", "Drive home"]
    _tape(out, "7",
          [{"event": i, "first_clip": i, "last_clip": i, "title": t}
           for i, t in enumerate(titles, 1)],
          [{"scene": i, "file": f"7_scene{i:03d}.mp4", "first_clip": i, "last_clip": i,
            "date": "1997-07-04", "people": [], "tags": ["Tape/7"]}
           for i in range(1, len(titles) + 1)], media)
    _tape(out, "8", [{"event": 1, "first_clip": 1, "last_clip": 1, "title": "Snow"}],
          [{"scene": 1, "file": "8_scene001.mp4", "first_clip": 1, "last_clip": 1}], media)
    library = Library(out)
    library.refresh()
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_user("walt", "Walt", "testpassword")
    store.set_user("viewer", "Viewer", "testpassword", can_edit=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(library, store)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def _login(base, name):
    call = _client()
    assert call(base + "/api/login", "POST", {"username": name, "password": "testpassword"})[0] == 200
    return call


def _areas(call, base):
    scenes = json.loads(call(base + "/api/library")[2])["scenes"]
    return {s["id"]: s["area"] for s in scenes}


def test_a_town_for_the_rest_of_a_tape(tapes):
    base = tapes
    ben, walt, viewer = _login(base, "ben"), _login(base, "walt"), _login(base, "viewer")
    # Two videos of tape 7 already say where: a town on one, only a spot on another.
    assert walt(base + "/api/scenes/7%3A1", "PATCH", {"area": "Carmel, California"})[0] == 200
    assert walt(base + "/api/scenes/7%3A4", "PATCH", {"location": "Point Lobos"})[0] == 200

    assert viewer(base + "/api/tapes/7/area", "POST", {"area": "Monterey, California"})[0] == 403
    assert walt(base + "/api/tapes/7/area", "POST", {"area": "  "})[0] == 400
    assert walt(base + "/api/tapes/7/area", "POST", {})[0] == 400

    status, _, body = walt(base + "/api/tapes/7/area", "POST", {"area": "Monterey, California"})
    assert status == 200
    changed = json.loads(body)["scenes"]
    # Only the ones with no place at all, and not the blank one; tape 8 is untouched.
    assert sorted(s["id"] for s in changed) == ["7:2", "7:5"]
    assert all(s["area"] == "Monterey, California" and "area" in s["edited"] for s in changed)
    assert _areas(walt, base) == {
        "7:1": "Carmel, California", "7:2": "Monterey, California", "7:3": "",
        "7:4": "", "7:5": "Monterey, California", "8:1": ""}
    # Asking again changes nothing.
    assert json.loads(walt(base + "/api/tapes/7/area", "POST",
                           {"area": "Santa Cruz, California"})[2])["scenes"] == []
    assert json.loads(walt(base + "/api/tapes/nope/area", "POST",
                           {"area": "Santa Cruz, California"})[2])["scenes"] == []

    # Recent changes lists it as one change, and one Undo takes all of it back.
    changes = json.loads(walt(base + "/api/changes")[2])["changes"]
    assert [c["what"] for c in changes] == [
        "Changed the area of 2 videos on tape 7",
        "Changed the place of “Sunset”",
        "Changed the area of “Beach”"]
    undo = changes[0]["undo"]
    assert len(undo["edits"]) == 2
    assert walt(base + "/api/changes/undo", "POST", undo)[0] == 200
    assert _areas(walt, base)["7:2"] == "" and _areas(walt, base)["7:5"] == ""
    assert _areas(walt, base)["7:1"] == "Carmel, California"
    again = json.loads(walt(base + "/api/changes")[2])["changes"]
    assert again[0]["undone"] is True and again[0]["undo"] is None


def test_a_tape_answer_skips_videos_the_login_cannot_see(tapes):
    base = tapes
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert ben(base + "/api/visibility", "POST", {"items": ["scene:7:2"], "level": "private"})[0] == 200
    changed = json.loads(walt(base + "/api/tapes/7/area", "POST", {"area": "Monterey, California"})[2])["scenes"]
    assert sorted(s["id"] for s in changed) == ["7:1", "7:4", "7:5"]
    assert _areas(ben, base)["7:2"] == ""
    # The admin's own answer reaches the private one, and Walt's list does not
    # show a change that includes a video he cannot see.
    changed = json.loads(ben(base + "/api/tapes/7/area", "POST", {"area": "Santa Cruz, California"})[2])["scenes"]
    assert [s["id"] for s in changed] == ["7:2"]
    whats = [c["what"] for c in json.loads(walt(base + "/api/changes")[2])["changes"]]
    assert whats == ["Changed the area of 3 videos on tape 7"]


def test_a_place_given_meanwhile_is_not_written_over(tmp_path):
    """Walt asks for one town for tape 7 while Ben is giving one of its videos a
    place of its own: Ben's lands between Walt's look and Walt's write, and stays."""
    out, media = tmp_path / "out", tmp_path / "media"
    _tape(out, "7",
          [{"event": i, "first_clip": i, "last_clip": i, "title": t}
           for i, t in enumerate(["Beach", "Lunch", "Sunset"], 1)],
          [{"scene": i, "file": f"7_scene{i:03d}.mp4", "first_clip": i, "last_clip": i,
            "date": "1997-07-04", "people": [], "tags": ["Tape/7"]} for i in (1, 2, 3)], media)
    library = Library(out)
    library.refresh()
    store = Store(tmp_path / "site.db")
    app = App(library, store)
    write = store.add_edits_many

    def meanwhile(changes, username, keep=None):
        assert sorted(changes) == ["7:1", "7:2", "7:3"]  # (as Walt saw the tape)
        store.add_edits("7:2", {"location": "Point Lobos"}, "ben")
        store.add_edits("7:3", {"area": "Carmel, California"}, "ben")
        return write(changes, username, keep)

    store.add_edits_many = meanwhile
    changed = app.tape_area("7", "Monterey, California", "walt")
    assert [s["id"] for s in changed] == ["7:1"]
    assert store.scene_edits("7:1") == {"area": "Monterey, California"}
    assert store.scene_edits("7:2") == {"location": "Point Lobos"}
    assert store.scene_edits("7:3") == {"area": "Carmel, California"}
    # Without the second look the store writes what it is handed.
    assert write({"7:3": {"area": "Monterey, California"}}, "walt") == ["7:3"]
