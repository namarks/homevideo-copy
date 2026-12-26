"""Tap a face on a still to name it: the site writes through the faces database."""

import json
import threading
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from test_site import _client, lib  # noqa: F401  (fixture)

from homevideo.faces.store import FaceStore
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store


@pytest.fixture
def site(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.set_user("walt", "Walt", "testpassword")
    store.set_user("viewer", "Viewer", "testpassword", can_edit=False)
    faces = FaceStore(tmp_path / "faces.db")
    # The face machine keeps OUT somewhere else: the site maps its paths there.
    app = App(lib, store, faces=faces, faces_root=Path("/mac/out"))
    still = app.still_paths(lib.get("13:1"))[1]
    assert still == "/mac/out/13/keyframes/k2.jpg"
    with faces.connect() as db:  # as the importer leaves it
        faces.media_id(db, still, library="Tape keyframes",
                       immich_path="/mnt/tapes-output/13/keyframes/k2.jpg")
    found, _ = faces.add_face(still, (0.1, 0.1, 0.3, 0.4), "importer", drawn=False,
                              source="detected", lock=False)
    other, _ = faces.add_face(app.still_paths(lib.get("13:2"))[0], (0.5, 0.5, 0.6, 0.6),
                              "importer", drawn=False, source="detected", lock=False)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", faces, found, other
    httpd.shutdown()


def _login(base, name):
    call = _client()
    call(base + "/api/login", "POST", {"username": name, "password": "testpassword"})
    return call


def test_faces_on_a_scene(site):
    base, _, found, _ = site
    call = _login(base, "viewer")
    assert json.loads(call(base + "/api/library")[2])["faces"] is True
    data = json.loads(call(base + "/api/scenes/13%3A1/faces")[2])
    assert [len(s) for s in data["stills"]] == [0, 1]
    assert data["stills"][1][0] == {"id": found, "box": [0.1, 0.1, 0.3, 0.4], "name": None,
                                    "source": "detected", "locked": False, "drawn": False,
                                    "frame_ms": None}
    assert data["video"] == []
    # View-only logins see faces but cannot name them.
    assert call(base + f"/api/faces/{found}", "POST", {"name": "Gilbert", "scene": "13:1"})[0] == 403


def test_naming_a_face_also_names_the_video(site):
    base, faces, found, other = site
    call = _login(base, "ben")
    status, _, body = call(base + f"/api/faces/{found}", "POST", {"name": "imogen", "scene": "13:1"})
    res = json.loads(body)
    assert status == 200 and res["face"]["name"] == "imogen" and res["face"]["locked"]
    assert res["scene"]["people"] == ["Gilbert", "imogen"]
    # A name already on the video keeps its spelling.
    _, _, body = call(base + f"/api/faces/{found}", "POST", {"name": "GILBERT", "scene": "13:1"})
    assert json.loads(body)["face"]["name"] == "Gilbert"
    # A face on another video can't be named from this one.
    assert call(base + f"/api/faces/{other}", "POST", {"name": "X", "scene": "13:1"})[0] == 404
    # "Not this person" takes the name off and remembers it.
    _, _, body = call(base + f"/api/faces/{found}", "POST", {"name": None, "scene": "13:1"})
    assert json.loads(body)["face"]["name"] is None
    with faces.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM rejection").fetchone()[0] == 1


def test_drawn_boxes_and_undo(site):
    base, faces, _, _ = site
    call = _login(base, "ben")
    status, _, body = call(base + "/api/scenes/13%3A1/faces", "POST",
                           {"still": 0, "box": [0.2, 0.2, 0.4, 0.5], "name": "Josephine Calloway"})
    res = json.loads(body)
    assert status == 200 and res["face"]["drawn"] and res["face"]["name"] == "Josephine Calloway"
    assert "Josephine Calloway" in res["scene"]["people"]
    # A still nobody had faces on joins the keyframes library, for `homevideo people`.
    with faces.connect() as db:
        row = db.execute("SELECT library, immich_path FROM media WHERE path = ?",
                         ("/mac/out/13/keyframes/k1.jpg",)).fetchone()
    assert tuple(row) == ("Tape keyframes", "/mnt/tapes-output/13/keyframes/k1.jpg")
    # On a paused video frame: stored against the scene's video at that moment.
    _, _, body = call(base + "/api/scenes/13%3A1/faces", "POST",
                      {"frame_ms": 12500, "box": [0.1, 0.1, 0.2, 0.2], "name": "Gilbert"})
    video_face = json.loads(body)
    data = json.loads(call(base + "/api/scenes/13%3A1/faces")[2])
    assert [f["frame_ms"] for f in data["video"]] == [12500]
    assert len(data["stills"][0]) == 1
    assert call(base + "/api/scenes/13%3A1/faces", "POST",
                {"still": 9, "box": [0, 0, 1, 1], "name": "X"})[0] == 400
    assert call(base + "/api/scenes/13%3A1/faces", "POST",
                {"still": 0, "box": [0.5, 0.5, 0.4, 0.6], "name": "X"})[0] == 400
    # Only the person who made a change (or an admin) can undo it.
    walt = _login(base, "walt")
    assert walt(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 403
    status, _, body = call(base + "/api/faces/undo", "POST",
                           {"batch": res["batch"], "scene": "13:1"})
    undone = json.loads(body)
    # The name the face brought is taken off the video again; Gilbert still has a face.
    assert status == 200 and undone["undone"] == 1
    assert undone["scene"]["people"] == ["Gilbert"]
    data = json.loads(call(base + "/api/scenes/13%3A1/faces")[2])
    assert data["stills"][0] == [] and len(data["video"]) == 1
    assert call(base + "/api/faces/undo", "POST", {"batch": "nope"})[0] == 404
    assert video_face["face"]["frame_ms"] == 12500


def test_site_without_faces(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(lib, store)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        call = _login(base, "ben")
        assert json.loads(call(base + "/api/library")[2])["faces"] is False
        data = json.loads(call(base + "/api/scenes/13%3A1/faces")[2])
        assert data["off"] and data["stills"] == [[], []]
        assert call(base + "/api/faces/1", "POST", {"name": "A", "scene": "13:1"})[0] == 404
    finally:
        httpd.shutdown()


def _people(call, base, sid="13%3A1"):
    scenes = json.loads(call(base + "/api/library")[2])["scenes"]
    return next(s["people"] for s in scenes if s["id"] == sid.replace("%3A", ":"))


def test_people_follow_corrections_and_undo(site):
    base, _, found, _ = site
    call = _login(base, "ben")
    face = lambda name: call(base + f"/api/faces/{found}", "POST",
                             {"name": name, "scene": "13:1"})
    face("Wrong Name")
    assert _people(call, base) == ["Gilbert", "Wrong Name"]
    # Correcting the face takes the wrong name off the video.
    fix = json.loads(face("Right Name")[2])
    assert fix["scene"]["people"] == ["Gilbert", "Right Name"]
    # Undoing the correction puts the old name back.
    call(base + "/api/faces/undo", "POST", {"batch": fix["batch"], "scene": "13:1"})
    assert _people(call, base) == ["Gilbert", "Wrong Name"]
    # "Not Wrong Name" takes it off as well.
    face(None)
    assert _people(call, base) == ["Gilbert"]
    # Taken off People by hand and typed back: the name is theirs now.
    face("Amy")
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"]})
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Amy"]})
    face(None)
    assert _people(call, base) == ["Gilbert", "Amy"]
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"]})
    # The same with a name SQLite's NOCASE cannot fold.
    face("Éva")
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"]})
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Éva"]})
    face(None)
    assert _people(call, base) == ["Gilbert", "Éva"]
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"]})
    # A name typed into People by hand stays, whatever happens to faces.
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Imogen"]})
    face("Imogen")
    face(None)
    assert _people(call, base) == ["Gilbert", "Imogen"]


def test_two_faces_one_name_and_merged_names(site):
    base, faces, found, _ = site
    call = _login(base, "ben")
    first = json.loads(call(base + f"/api/faces/{found}", "POST",
                            {"name": "Cousin Amy", "scene": "13:1"})[2])
    second = json.loads(call(base + "/api/scenes/13%3A1/faces", "POST",
                             {"still": 0, "box": [0.5, 0.5, 0.7, 0.8], "name": "cousin amy"})[2])
    assert second["face"]["name"] == "Cousin Amy"
    call(base + "/api/faces/undo", "POST", {"batch": first["batch"], "scene": "13:1"})
    assert _people(call, base) == ["Gilbert", "Cousin Amy"]  # still on the other face
    call(base + "/api/faces/undo", "POST", {"batch": second["batch"], "scene": "13:1"})
    assert _people(call, base) == ["Gilbert"]
    # A name merged into another person is saved as the surviving name.
    with faces.connect() as db:
        alias = faces.person_id(db, "Buster", "ben")
        canon = faces.person_id(db, "Grandpa Gilbert", "ben")
    faces.merge_people(alias, canon, "ben")
    res = json.loads(call(base + f"/api/faces/{found}", "POST",
                          {"name": "Buster", "scene": "13:1"})[2])
    assert res["face"]["name"] == "Grandpa Gilbert"
    assert res["scene"]["people"] == ["Gilbert", "Grandpa Gilbert"]


def _vec(*head):
    return list(head) + [0.0] * (512 - len(head))


def test_name_once_look_alikes_and_groups(site):
    """Naming one face offers the same person's other faces, here and on other videos."""
    base, faces, found, other = site
    call = _login(base, "ben")
    app_still = "/mac/out/13/keyframes/k1.jpg"  # 13:1 still 0
    alike, _ = faces.add_face(app_still, (0.1, 0.1, 0.2, 0.3), "importer", drawn=False,
                              source="detected", lock=False)
    stranger, _ = faces.add_face(app_still, (0.6, 0.1, 0.7, 0.3), "importer", drawn=False,
                                 source="detected", lock=False)
    faces.set_embedding(found, _vec(1.0, 0.1), "buffalo_l")
    faces.set_embedding(alike, _vec(0.9, 0.2), "buffalo_l")
    faces.set_embedding(stranger, _vec(0.0, 1.0), "buffalo_l")
    with faces.connect(write=True) as db:  # an unnamed group, as the importer leaves them
        group = db.execute("INSERT INTO person (name, name_key, created_at) VALUES ('', '', 0)").lastrowid
        db.execute("UPDATE face SET person_id = ? WHERE id IN (?, ?)", (group, found, other))

    res = json.loads(call(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[2])
    assert [f["id"] for f in res["similar"]] == [alike]  # the stranger is not offered
    assert res["similar"][0]["still"] == 0 and res["similar"][0]["score"] > 0.9
    assert res["elsewhere"] == {"group": group, "faces": 1, "videos": 1}
    # Unnamed faces in the video carry the suggestion too.
    listing = json.loads(call(base + "/api/scenes/13%3A1/faces")[2])
    hints = {f["id"]: f.get("suggest") for f in listing["stills"][0]}
    assert hints == {alike: "Imogen", stranger: None}

    # Name the look-alikes in this video at once.
    res = json.loads(call(base + "/api/faces/group", "POST",
                          {"scene": "13:1", "name": "imogen", "ids": [alike]})[2])
    assert res["named"] == 1 and res["name"] == "Imogen"
    assert faces.face(alike)["name"] == "Imogen" and faces.face(alike)["locked"]
    # Faces from another video are refused.
    assert call(base + "/api/faces/group", "POST",
                {"scene": "13:1", "name": "Imogen", "ids": [other]})[0] == 404

    # A group face on THIS video that the person left unticked stays unnamed.
    left, _ = faces.add_face(app_still, (0.3, 0.5, 0.4, 0.7), "importer", drawn=False,
                             source="detected", lock=False)
    with faces.connect(write=True) as db:
        db.execute("UPDATE face SET person_id = ? WHERE id = ?", (group, left))

    # The rest of the group, on other videos, also gets the name and its People.
    res = json.loads(call(base + "/api/faces/group", "POST",
                          {"scene": "13:1", "name": "Imogen", "group": group})[2])
    assert res["named"] == 1 and faces.face(other)["name"] == "Imogen"
    assert faces.face(left)["name"] in (None, "")
    assert "Imogen" in _people(call, base, "13%3A2")
    # The other videos come back so the browser can refresh them.
    assert [s["id"] for s in res["others"]] == ["13:2"] and "Imogen" in res["others"][0]["people"]
    # Undo takes it back on that video too, and returns it again.
    res = json.loads(call(base + "/api/faces/undo", "POST",
                          {"batch": res["batch"], "scene": "13:1"})[2])
    assert faces.face(other)["name"] in (None, "")
    assert "Imogen" not in _people(call, base, "13%3A2")
    assert [s["id"] for s in res["others"]] == ["13:2"] and "Imogen" not in res["others"][0]["people"]
    # A face someone said is not Imogen is never offered as her.
    faces.reject(alike, "ben")
    res = json.loads(call(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[2])
    assert res["similar"] == []
    # View-only logins can't name groups.
    assert _login(base, "viewer")(base + "/api/faces/group", "POST",
                                  {"scene": "13:1", "name": "X", "ids": [alike]})[0] == 403


def test_face_given_names_follow_a_moved_clip(site, lib):  # noqa: F811
    base, _, found, _ = site  # tape 13: scene 1 = clips 1-2 (face on clip 2), scene 2 = clip 3
    call = _login(base, "ben")
    call(base + f"/api/faces/{found}", "POST", {"name": "Alice", "scene": "13:1"})
    call(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Alice", "Imogen"]})
    before = _people(call, base, "13%3A2")
    assert "Alice" not in before
    assert call(base + "/api/scenes/13%3A1/move-clip", "POST", {"clip": 2, "to": "next"})[0] == 200
    # The daily job moves clip 2 (and its face) to scene 2.
    path = lib.out_root / "13" / "clips.json"
    manifest = json.loads(path.read_text())
    manifest["scenes"][0]["last_clip"] = 1
    manifest["scenes"][1]["first_clip"] = 2
    path.write_text(json.dumps(manifest))
    lib.min_interval = 0
    # Alice's only face left scene 1, so she follows it; hand-typed Imogen stays.
    assert _people(call, base) == ["Gilbert", "Imogen"]
    assert _people(call, base, "13%3A2") == before + ["Alice"]
    # Asking again changes nothing (the move is done).
    assert _people(call, base, "13%3A2") == before + ["Alice"]


def test_names_on_video_faces_reach_search_and_people(site, lib):  # noqa: F811
    """A face the face scan named on the video itself (not through the site, so
    not on the video's People list) still finds the video, and an unnamed
    group whose faces are all on the video gets a picture from the video."""
    base, faces, _, _ = site
    call = _login(base, "viewer")
    video = str(lib.get("13:2")["_video"])
    jed, _ = faces.add_face(video, (0.2, 0.2, 0.4, 0.5), "scan", name="Jed Pruitt", frame_ms=4000,
                            media_kind="video", drawn=False, source="engine", lock=False)
    small, _ = faces.add_face(video, (0.6, 0.6, 0.65, 0.66), "scan", frame_ms=1000,
                              media_kind="video", drawn=False, source="engine", lock=False)
    big, _ = faces.add_face(video, (0.1, 0.1, 0.3, 0.4), "scan", frame_ms=2500,
                            media_kind="video", drawn=False, source="engine", lock=False)
    with faces.connect(write=True) as db:
        group = db.execute("INSERT INTO person (name, name_key, created_at) VALUES ('', '', 0)").lastrowid
        db.execute("UPDATE face SET person_id = ? WHERE id IN (?, ?)", (group, small, big))
    people = json.loads(call(base + "/api/people")[2])  # builds faces
    row = next(g for g in people["unknown"] if g["group"] == group)
    assert row["cover"] == {"scene": "13:2", "ms": 2500, "box": [0.1, 0.1, 0.3, 0.4]}
    jed_row = next(p for p in people["named"] if p["name"] == "Jed Pruitt")
    assert jed_row["cover"]["ms"] == 4000 and jed_row["videos"] == 1
    scenes = {s["id"]: s for s in json.loads(call(base + "/api/library")[2])["scenes"]}
    assert scenes["13:2"]["on_faces"] == ["Jed Pruitt"]
    assert "Jed Pruitt" not in scenes["13:2"]["people"]  # the People list is left alone
    assert scenes["13:1"]["on_faces"] == []
    # The face scan names faces outside the site: the library notices on a later look.
    faces.assign(jed, "Ira Pruitt", "scan")
    App.REBUILD_EVERY = 0.0
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            scenes = {s["id"]: s for s in json.loads(call(base + "/api/library")[2])["scenes"]}
            if scenes["13:2"]["on_faces"] == ["Ira Pruitt"]:
                break
            time.sleep(0.2)
        assert scenes["13:2"]["on_faces"] == ["Ira Pruitt"]
    finally:
        App.REBUILD_EVERY = 30.0
    # A face change through the site answers with the video's names as they are now.
    ben = _login(base, "ben")
    res = json.loads(ben(base + f"/api/faces/{jed}", "POST", {"name": None, "scene": "13:2"})[2])
    assert res["scene"]["on_faces"] == []


def test_small_and_blurry_groups_wait_behind_a_button(site, lib):  # noqa: F811
    """Unnamed groups only on blurry or brief face-scan tracks are marked small."""
    base, faces, found, _ = site
    call = _login(base, "ben")
    video = str(lib.get("13:2")["_video"])
    ids = {}
    for key, ms, q in [("clear", 30000, 0.6), ("blurry", 30000, 0.1), ("brief", 3000, 0.6)]:
        f, _ = faces.add_face(video, (0.1, 0.1, 0.3, 0.4), "scan", frame_ms=1000,
                              media_kind="video", drawn=False, source="engine", lock=False)
        faces.set_embedding(f, _vec(1.0), "buffalo_l")
        ids[key] = f
    with faces.connect(write=True) as db:
        media = db.execute("SELECT media_id FROM face WHERE id = ?", (ids["clear"],)).fetchone()[0]
        groups = {}
        for key, ms, q in [("clear", 30000, 0.6), ("blurry", 30000, 0.1), ("brief", 3000, 0.6)]:
            t = db.execute("INSERT INTO track (media_id, scan_key, video_person, start_ms, end_ms,"
                           " quality, run, created_at) VALUES (?, 'k', 1, 0, ?, ?, 'r', 0)",
                           (media, ms - 1000, q)).lastrowid
            g = db.execute("INSERT INTO person (name, name_key, created_at) VALUES ('', '', 0)").lastrowid
            db.execute("UPDATE face SET person_id = ?, track_id = ? WHERE id = ?", (g, t, ids[key]))
            groups[key] = g
        # A group with a face on a still (not from the scan) always stays listed.
        still = db.execute("INSERT INTO person (name, name_key, created_at) VALUES ('', '', 0)").lastrowid
        db.execute("UPDATE face SET person_id = ? WHERE id = ?", (still, found))
    unknown = {g["group"]: g for g in json.loads(call(base + "/api/people")[2])["unknown"]}
    assert not unknown[groups["clear"]].get("small")
    assert unknown[groups["blurry"]]["small"] and unknown[groups["brief"]]["small"]
    assert not unknown[still].get("small")


def test_video_faces_say_when_they_are_on_screen_and_whose_group(site, lib):  # noqa: F811
    """A face the scan followed carries its track's span, so the page can ask who
    it is while it is on screen; an unnamed one also carries its look-alike group."""
    base, faces, _, _ = site
    call = _login(base, "ben")
    video = str(lib.get("13:2")["_video"])
    followed, _ = faces.add_face(video, (0.1, 0.1, 0.3, 0.4), "scan", frame_ms=4000,
                                 media_kind="video", drawn=False, source="engine", lock=False)
    drawn, _ = faces.add_face(video, (0.5, 0.5, 0.6, 0.7), "ben", frame_ms=9000, media_kind="video")
    with faces.connect(write=True) as db:
        media = db.execute("SELECT media_id FROM face WHERE id = ?", (followed,)).fetchone()[0]
        track = db.execute("INSERT INTO track (media_id, scan_key, video_person, start_ms, end_ms,"
                           " run, created_at) VALUES (?, 'k', 1, 3000, 12000, 'r', 0)", (media,)).lastrowid
        group = db.execute("INSERT INTO person (name, name_key, created_at) VALUES ('', '', 0)").lastrowid
        db.execute("UPDATE face SET person_id = ?, track_id = ? WHERE id = ?", (group, track, followed))
    got = {f["id"]: f for f in json.loads(call(base + "/api/scenes/13%3A2/faces")[2])["video"]}
    assert got[followed]["on"] == [3000, 12000] and got[followed]["group"] == group
    assert "on" not in got[drawn] and "group" not in got[drawn]
    # Named, it keeps its span (the cast row lights up by it) and is no group's any more.
    call(base + f"/api/faces/{followed}", "POST", {"name": "Gilbert", "scene": "13:2"})
    got = {f["id"]: f for f in json.loads(call(base + "/api/scenes/13%3A2/faces")[2])["video"]}
    assert got[followed]["name"] == "Gilbert" and got[followed]["on"] == [3000, 12000]
    assert "group" not in got[followed]


def test_wrong_box_removed_and_undone(site):
    base, faces, found, other = site
    call = _login(base, "ben")
    call(base + f"/api/faces/{found}", "POST", {"name": "Wrong Box", "scene": "13:1"})
    assert _people(call, base) == ["Gilbert", "Wrong Box"]
    # View-only logins can't, and a face on another video can't be removed from this one.
    viewer = _login(base, "viewer")
    assert viewer(base + f"/api/faces/{found}", "POST", {"remove": True, "scene": "13:1"})[0] == 403
    assert call(base + f"/api/faces/{other}", "POST", {"remove": True, "scene": "13:1"})[0] == 404
    status, _, body = call(base + f"/api/faces/{found}", "POST", {"remove": True, "scene": "13:1"})
    res = json.loads(body)
    # The box is gone, and the name it brought leaves the video's People.
    assert status == 200 and res["removed"] == found
    assert res["scene"]["people"] == ["Gilbert"]
    data = json.loads(call(base + "/api/scenes/13%3A1/faces")[2])
    assert data["stills"][1] == []
    assert call(base + f"/api/faces/{found}", "POST", {"remove": True, "scene": "13:1"})[0] == 404
    # Undo brings the box back with its name.
    status, _, body = call(base + "/api/faces/undo", "POST", {"batch": res["batch"], "scene": "13:1"})
    assert status == 200 and json.loads(body)["scene"]["people"] == ["Gilbert", "Wrong Box"]
    data = json.loads(call(base + "/api/scenes/13%3A1/faces")[2])
    assert [f["name"] for f in data["stills"][1]] == ["Wrong Box"]
    assert faces.face(found)["name"] == "Wrong Box"


def test_still_paths_are_worked_out_once_for_a_scene_as_read(lib, tmp_path, monkeypatch):  # noqa: F811
    app = App(lib, Store(tmp_path / "site.db"))
    lib.min_interval = 0
    first = app.still_paths(lib.get("13:1"))
    first.append("the caller's own list")
    looked = []
    was = Path.resolve
    monkeypatch.setattr(Path, "resolve", lambda self, *a, **k: looked.append(self) or was(self, *a, **k))
    again = app.still_paths(lib.get("13:1"))
    assert again == first[:-1] and not looked
    # A tape that is written anew is looked at anew.
    path = lib.out_root / "13" / "clips.json"
    tape = json.loads(path.read_text())
    tape["scenes"][0]["last_clip"] = 1
    path.write_text(json.dumps(tape))
    assert app.still_paths(lib.get("13:1")) == again[:1] and looked
