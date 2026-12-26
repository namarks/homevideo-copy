"""The People page: everyone on the family videos, named or not, and fixing them."""

import json

from test_site import lib  # noqa: F401  (fixture)
from homevideo.site.store import Store
from test_site_faces import _login, _people, _vec, site  # noqa: F401  (fixture)


def _group(faces, *ids):
    with faces.connect(write=True) as db:  # an unnamed group, as the importer leaves them
        group = db.execute("INSERT INTO person (name, name_key, created_at) "
                           "VALUES ('', '', 0)").lastrowid
        marks = ", ".join("?" for _ in ids)
        db.execute(f"UPDATE face SET person_id = ? WHERE id IN ({marks})", (group, *ids))
    return group


def test_people_list_named_unknown_and_typed(site):
    base, faces, found, other = site
    call = _login(base, "viewer")
    group = _group(faces, found, other)
    # A photo face in the same group is not on a family video: not counted.
    faces.add_face("/photos/IMG_1.jpg", (0.1, 0.1, 0.2, 0.2), "importer", drawn=False,
                   source="detected", lock=False)
    data = json.loads(call(base + "/api/people")[2])
    # Gilbert is only typed into People (no face yet): still someone.
    assert data["named"] == [{"name": "Gilbert", "faces": 0, "videos": 1, "cover": None}]
    assert data["unknown"] == [{"group": group, "faces": 2, "videos": 2, "tapes": 1,
                                "cover": {"scene": "13:1", "still": 1, "box": [0.1, 0.1, 0.3, 0.4]}}]
    assert data["loose"] == 0

    detail = json.loads(call(base + f"/api/person?group={group}")[2])
    assert [f["id"] for f in detail["faces"]] == [found, other]
    assert detail["faces"][0]["scene"] == "13:1" and detail["faces"][0]["still"] == 1
    assert detail["videos"] == ["13:1", "13:2"] and detail["total"] == 2
    gilbert = json.loads(call(base + "/api/person?name=gilbert")[2])
    assert gilbert["name"] == "Gilbert" and gilbert["faces"] == [] and gilbert["videos"] == ["13:1"]
    assert call(base + "/api/person?name=Nobody")[0] == 404
    # View-only logins look but don't change.
    assert call(base + "/api/people/assign", "POST", {"ids": [found], "name": "X"})[0] == 403


def test_name_a_group_take_out_a_face_and_undo(site):
    base, faces, found, other = site
    call = _login(base, "walt")
    group = _group(faces, found, other)
    faces.set_embedding(found, _vec(1.0, 0.1), "buffalo_l")
    faces.set_embedding(other, _vec(0.9, 0.2), "buffalo_l")

    res = json.loads(call(base + "/api/people/assign", "POST",
                          {"ids": [found, other], "name": "imogen"})[2])
    assert res["named"] == 2 and res["name"] == "imogen"
    assert {s["id"] for s in res["others"]} == {"13:1", "13:2"}
    assert "imogen" in _people(call, base, "13%3A2")
    people = json.loads(call(base + "/api/people")[2])
    assert people["unknown"] == []
    imogen = next(p for p in people["named"] if p["name"] == "imogen")
    assert imogen["faces"] == 2 and imogen["videos"] == 2

    # One of them is not her: it leaves her, and her name leaves that video.
    res = json.loads(call(base + "/api/people/reject", "POST", {"ids": [other]})[2])
    assert res["rejected"] == 1 and faces.face(other)["name"] is None
    assert "imogen" not in _people(call, base, "13%3A2")
    # Undo puts it back.
    res = json.loads(call(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[2])
    assert faces.face(other)["name"] == "imogen"
    assert "imogen" in _people(call, base, "13%3A2")
    assert any(s["id"] == "13:2" for s in res["others"])

    # A new unnamed group that looks like her gets her name suggested.
    third, _ = faces.add_face("/mac/out/13/keyframes/k1.jpg", (0.5, 0.1, 0.6, 0.3), "importer",
                              drawn=False, source="detected", lock=False)
    faces.set_embedding(third, _vec(0.95, 0.15), "buffalo_l")
    new_group = _group(faces, third)
    assert json.loads(call(base + f"/api/person?group={new_group}")[2])["suggest"] == "imogen"
    # Faces off the family videos are refused.
    photo, _ = faces.add_face("/photos/IMG_2.jpg", (0.1, 0.1, 0.2, 0.2), "importer",
                              drawn=False, source="detected", lock=False)
    assert call(base + "/api/people/assign", "POST", {"ids": [photo], "name": "X"})[0] == 404


def test_rename_merge_and_undo(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Grandpa Gus"})
    assert set(_people(ben, base, "13%3A1")) == {"Gilbert", "Buster"}
    # Only admins rename or merge.
    assert walt(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})[0] == 403

    # Rename: the faces and every People list follow.
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})[2])
    assert res["name"] == "Bob" and res["videos"] == 1
    assert faces.face(found)["name"] == "Bob"
    assert set(_people(ben, base, "13%3A1")) == {"Gilbert", "Bob"}
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert faces.face(found)["name"] == "Buster"
    assert set(_people(ben, base, "13%3A1")) == {"Gilbert", "Buster"}

    # Merge: renaming to someone who exists joins them, in their spelling.
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Buster", "new": "grandpa gus"})[2])
    assert res["name"] == "Grandpa Gus" and faces.face(found)["name"] == "Grandpa Gus"
    assert set(_people(ben, base, "13%3A1")) == {"Gilbert", "Grandpa Gus"}
    names = [p["name"] for p in json.loads(ben(base + "/api/people")[2])["named"]]
    assert "Buster" not in names and "Grandpa Gus" in names
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert faces.face(found)["name"] == "Buster"
    assert set(_people(ben, base, "13%3A1")) == {"Gilbert", "Buster"}

    # Someone only typed into People (no face) can be renamed too.
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Gilbert", "new": "Albert"})[2])
    assert res["videos"] == 1 and set(_people(ben, base, "13%3A1")) == {"Albert", "Buster"}
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert set(_people(ben, base, "13%3A1")) == {"Gilbert", "Buster"}
    assert ben(base + "/api/people/rename", "POST", {"name": "Nobody", "new": "X"})[0] == 404


def test_rename_undo_resyncs_faces_named_after_the_rename(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})[2])
    # Someone names a face on another video after the rename.
    walt(base + "/api/people/assign", "POST", {"ids": [other], "name": "Bob"})
    assert "Bob" in _people(walt, base, "13%3A2")
    out = json.loads(ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[2])
    assert faces.face(other)["name"] == "Buster"
    people = _people(ben, base, "13%3A2")
    assert "Buster" in people and "Bob" not in people
    assert any(s["id"] == "13:2" for s in out["others"])


def test_renaming_a_merged_away_name_leaves_the_survivor(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Bob"})
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})
    # Someone types the old name again on a video.
    people = _people(ben, base, "13%3A2")
    ben(base + "/api/scenes/13%3A2", "PATCH", {"people": people + ["Buster"]})
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Buster", "new": "Robert"})[2])
    assert res["videos"] == 1
    assert faces.face(found)["name"] == "Bob" and faces.face(other)["name"] == "Bob"
    people = _people(ben, base, "13%3A2")
    assert "Robert" in people and "Bob" in people and "Buster" not in people


def test_rename_undo_after_a_people_edit_keeps_the_edit(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})[2])
    people = _people(ben, base, "13%3A1")
    ben(base + "/api/scenes/13%3A1", "PATCH", {"people": people + ["Imogen"]})
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert faces.face(found)["name"] == "Buster"
    assert set(_people(ben, base, "13%3A1")) == {"Gilbert", "Buster", "Imogen"}


def test_renaming_a_survivor_to_its_merged_away_name_is_refused(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Bob"})
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})
    status, _, body = ben(base + "/api/people/rename", "POST", {"name": "Bob", "new": "Buster"})
    assert status == 400 and b"merged" in body
    assert faces.face(found)["name"] == "Bob" and faces.face(other)["name"] == "Bob"


def test_rename_undo_refused_when_the_old_name_was_reused(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})[2])
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Buster"})
    status, _, body = ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert status == 409 and b"someone else" in body
    assert faces.face(found)["name"] == "Bob" and faces.face(other)["name"] == "Buster"
    assert "Bob" in _people(ben, base, "13%3A1")


def test_people_without_faces(lib, tmp_path):  # noqa: F811
    from homevideo.site.server import App
    app = App(lib, Store(tmp_path / "site.db"))
    data = app.people_payload()
    assert data == {"named": [{"name": "Gilbert", "faces": 0, "videos": 1, "cover": None}],
                    "unknown": [], "loose": 0, "aside": []}
    assert app.person_detail(name="Gilbert")["videos"] == ["13:1"]


def test_rename_undo_without_faces_and_typed_target_stays_typed(lib, tmp_path):  # noqa: F811
    import threading
    from http.server import ThreadingHTTPServer

    from homevideo.site.server import App, make_handler
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    app = App(lib, store)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{httpd.server_address[1]}"
    try:
        call = _login(base, "ben")
        res = json.loads(call(base + "/api/people/rename", "POST", {"name": "Gilbert", "new": "Albert"})[2])
        assert _people(call, base, "13%3A1") == ["Albert"]
        assert call(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
        assert _people(call, base, "13%3A1") == ["Gilbert"]
    finally:
        httpd.shutdown()


def test_merging_into_a_typed_name_keeps_it_typed(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    call = _login(base, "ben")
    call(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    # Gilbert is typed by hand on 13:1; Buster is face-given there. Merge Buster into Gilbert.
    res = json.loads(call(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Gilbert"})[2])
    assert _people(call, base, "13%3A1") == ["Gilbert"] and faces.face(found)["name"] == "Gilbert"
    # The face turns out not to be Gilbert: the typed Gilbert stays.
    call(base + "/api/people/reject", "POST", {"ids": [found]})
    assert _people(call, base, "13%3A1") == ["Gilbert"]


def test_person_pages(site):
    base, faces, found, other = site
    call = _login(base, "ben")
    group = _group(faces, found, other)
    first = json.loads(call(base + f"/api/person?group={group}&limit=1")[2])
    rest = json.loads(call(base + f"/api/person?group={group}&limit=1&offset=1")[2])
    assert first["total"] == rest["total"] == 2
    assert [f["id"] for f in first["faces"] + rest["faces"]] == [found, other]


def test_faces_that_dont_look_like_the_rest_get_a_low_fit(site):
    base, faces, found, other = site
    call = _login(base, "walt")
    still = faces.face(found)["path"]
    ids = [found]
    for i in range(5):
        fid, _ = faces.add_face(still, (0.1 * i, 0.5, 0.1 * i + 0.08, 0.6), "importer",
                                drawn=False, source="detected", lock=False)
        ids.append(fid)
    for fid in ids:
        faces.set_embedding(fid, _vec(1.0, 0.05 * (fid % 3)), "buffalo_l")
    faces.set_embedding(other, _vec(0.0, 1.0), "buffalo_l")  # someone else, misnamed
    call(base + "/api/people/assign", "POST", {"ids": ids + [other], "name": "Imogen"})
    data = json.loads(call(base + "/api/person?name=Imogen")[2])
    fit = {f["id"]: f["fit"] for f in data["faces"]}
    assert fit[other] < 0.3 and all(fit[i] > 0.9 for i in ids)


def test_a_picture_from_the_video_for_faces_found_on_it(site, lib):  # noqa: F811
    import shutil
    import subprocess

    if not shutil.which("ffmpeg"):
        import pytest
        pytest.skip("ffmpeg missing")
    base, _, _, _ = site
    video = lib.get("13:2")["_video"]
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=704x480:rate=30:duration=2", "-vf", "setsar=10/11",
                    "-pix_fmt", "yuv420p", "-f", "mp4", str(video)], check=True,
                   stdin=subprocess.DEVNULL)
    call = _login(base, "viewer")
    status, headers, body = call(base + "/media/vframe/13%3A2/1000")
    assert status == 200 and body[:2] == b"\xff\xd8"
    etag = headers["ETag"]
    assert "no-cache" in headers["Cache-Control"]  # the browser asks again each time
    assert call(base + "/media/vframe/13%3A2/1000", headers={"If-None-Match": etag})[0] == 304
    # The video is joined again (a clip moved): same time, other footage, new picture.
    import os
    subprocess.run(["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i",
                    "color=c=red:size=704x480:rate=30:duration=3", "-pix_fmt", "yuv420p",
                    "-f", "mp4", str(video)], check=True, stdin=subprocess.DEVNULL)
    st = os.stat(video)
    os.utime(video, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    status, headers, again = call(base + "/media/vframe/13%3A2/1000",
                                  headers={"If-None-Match": etag})
    assert status == 200 and headers["ETag"] != etag and again != body
    assert call(base + "/media/vframe/13%3A2/abc")[0] == 404
    assert call(base + "/media/vframe/nope/1000")[0] == 404
    from test_site import _client
    assert _client()(base + "/media/vframe/13%3A2/1000")[0] == 401


def test_person_faces_say_where_their_name_came_from(site):
    base, faces, found, other = site
    call = _login(base, "walt")
    call(base + "/api/people/assign", "POST", {"ids": [found], "name": "Pepper"})
    with faces.connect(write=True) as db:  # as the importer leaves an Immich guess
        pid = db.execute("SELECT person_id FROM face WHERE id = ?", (found,)).fetchone()[0]
        db.execute("UPDATE face SET person_id = ?, source = 'immich', locked = 0, "
                   "assigned_by = 'import' WHERE id = ?", (pid, other))
    data = json.loads(call(base + "/api/person?name=Pepper")[2])
    by = {f["id"]: f["named_by"] for f in data["faces"]}
    assert by[found]["how"] == "site" and by[found]["who"] == "walt" and by[found]["when"]
    assert by[other] == {"how": "immich"}


def test_a_guess_the_face_scan_wrote_into_the_history_is_still_a_guess(site):
    """The scan of the videos adds its faces with a history row of its own (by
    "engine"). That is not a name somebody gave on the site: such a face must
    still be asked about, until a person says yes."""
    base, faces, found, other = site
    call = _login(base, "walt")
    call(base + "/api/people/assign", "POST", {"ids": [found], "name": "Pepper"})
    with faces.connect(write=True) as db:  # as homevideo.faces.track_import leaves a guess
        pid = db.execute("SELECT person_id FROM face WHERE id = ?", (found,)).fetchone()[0]
        db.execute("UPDATE face SET person_id = ?, source = 'engine', locked = 0, "
                   "assigned_by = 'engine' WHERE id = ?", (pid, other))
        db.execute("""INSERT INTO face_history (batch, face_id, old_person_id, new_person_id,
                      old_source, new_source, old_locked, new_locked, username, reason, created_at)
                      VALUES ('scan', ?, NULL, ?, NULL, 'engine', NULL, 0, 'engine', 'track named', 1)""",
                   (other, pid))
    data = json.loads(call(base + "/api/person?name=Pepper")[2])
    by = {f["id"]: f for f in data["faces"]}
    assert by[other]["named_by"] == {"how": "engine"}
    assert by[other]["source"] == "engine" and by[other]["locked"] is False  # what the page goes by
    # A person says yes: now it is theirs, named on the site.
    res = json.loads(call(base + "/api/people/assign", "POST", {"ids": [other], "name": "Pepper"})[2])
    data = json.loads(call(base + "/api/person?name=Pepper")[2])
    by = {f["id"]: f for f in data["faces"]}
    assert by[other]["named_by"]["how"] == "site" and by[other]["named_by"]["who"] == "walt"
    assert by[other]["locked"] is True and by[other]["source"] == "human"
    # Undo: the scan's guess again.
    call(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    data = json.loads(call(base + "/api/person?name=Pepper")[2])
    assert {f["id"]: f["named_by"] for f in data["faces"]}[other] == {"how": "engine"}


def test_a_persons_guesses_are_counted_and_come_first(site):
    """A person's page splits their faces into "To check" (the computer's guesses
    nobody confirmed) and "Confirmed": it is told how many guesses there are in
    all, and gets them first, so a Yes visibly empties the list."""
    base, faces, found, other = site
    call = _login(base, "walt")
    call(base + "/api/people/assign", "POST", {"ids": [found], "name": "Pepper"})
    with faces.connect(write=True) as db:  # the other face: the face scan's guess
        pid = db.execute("SELECT person_id FROM face WHERE id = ?", (found,)).fetchone()[0]
        db.execute("UPDATE face SET person_id = ?, source = 'engine', locked = 0 WHERE id = ?",
                   (pid, other))
    first = json.loads(call(base + "/api/person?name=Pepper&limit=1")[2])
    assert first["to_check"] == 1 and first["total"] == 2
    assert [f["id"] for f in first["faces"]] == [other]
    rest = json.loads(call(base + "/api/person?name=Pepper&limit=1&offset=1")[2])
    assert [f["id"] for f in rest["faces"]] == [found]
    call(base + "/api/people/assign", "POST", {"ids": [other], "name": "Pepper"})  # "Yes"
    data = json.loads(call(base + "/api/person?name=Pepper")[2])
    assert data["to_check"] == 0 and len(data["faces"]) == 2
    group = _group(faces, found)  # an unnamed group's page counts nothing
    assert "to_check" not in json.loads(call(base + f"/api/person?group={group}")[2])


def test_undo_brings_back_who_named_a_face_not_who_pressed_undo(site):
    base, faces, found, other = site
    walt, ben = _login(base, "walt"), _login(base, "ben")
    walt(base + "/api/people/assign", "POST", {"ids": [found], "name": "Pepper"})
    with faces.connect(write=True) as db:  # a hand merge in Immich, as imported
        pid = db.execute("SELECT person_id FROM face WHERE id = ?", (found,)).fetchone()[0]
        db.execute("UPDATE face SET person_id = ?, source = 'human', locked = 1, "
                   "assigned_by = 'import' WHERE id = ?", (pid, other))
    res = json.loads(ben(base + "/api/people/reject", "POST", {"ids": [found, other]})[2])
    assert faces.face(found)["name"] is None and faces.face(other)["name"] is None
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    data = json.loads(ben(base + "/api/person?name=Pepper")[2])
    by = {f["id"]: f["named_by"] for f in data["faces"]}
    assert by[found]["how"] == "site" and by[found]["who"] == "walt"
    assert by[other] == {"how": "immich-hand"}


def test_fit_compares_with_faces_a_person_named(site):
    base, faces, found, other = site
    call = _login(base, "walt")
    still = faces.face(found)["path"]
    checked = []
    for i in range(4):
        fid, _ = faces.add_face(still, (0.1 * i, 0.1, 0.1 * i + 0.08, 0.2), "importer",
                                drawn=False, source="detected", lock=False)
        faces.set_embedding(fid, _vec(1.0, 0.0), "buffalo_l")
        checked.append(fid)
    call(base + "/api/people/assign", "POST", {"ids": checked, "name": "Imogen"})  # locked
    guesses = []
    for i in range(6):  # more computer guesses than checked faces, all alike
        fid, _ = faces.add_face(still, (0.1 * i, 0.7, 0.1 * i + 0.08, 0.8), "immich",
                                name="Imogen", drawn=False, source="immich", lock=False)
        faces.set_embedding(fid, _vec(0.0, 1.0), "buffalo_l")
        guesses.append(fid)
    data = json.loads(call(base + "/api/person?name=Imogen")[2])
    fit = {f["id"]: f["fit"] for f in data["faces"]}
    assert all(fit[i] > 0.9 for i in checked) and all(fit[i] < 0.3 for i in guesses)


def test_groups_set_aside_as_not_family_and_back(site):
    """A group of strangers leaves the list (and the video's "Who?" faces) for
    everyone; whoever did it, or an admin, can undo, and it can be brought back."""
    base, faces, found, other = site
    walt, viewer = _login(base, "walt"), _login(base, "viewer")
    crowd = _group(faces, found)
    kept = _group(faces, other)
    people = lambda call: json.loads(call(base + "/api/people")[2])
    assert {g["group"] for g in people(walt)["unknown"]} == {crowd, kept}
    assert people(walt)["aside"] == []
    assert viewer(base + "/api/people/not-family", "POST", {"groups": [crowd]})[0] == 403
    assert walt(base + "/api/people/not-family", "POST", {"groups": "all"})[0] == 400
    assert walt(base + "/api/people/not-family", "POST", {"groups": [987654]})[0] == 404

    status, _, body = walt(base + "/api/people/not-family", "POST", {"groups": [crowd]})
    res = json.loads(body)
    assert status == 200 and res["groups"] == 1 and res["on"] is True
    data = people(viewer)
    assert [g["group"] for g in data["unknown"]] == [kept]
    assert [g["group"] for g in data["aside"]] == [crowd]
    # Its face is still on the video, marked so the page asks no "Who?" about it.
    stills = json.loads(walt(base + "/api/scenes/13%3A1/faces")[2])["stills"]
    marked = {f["id"]: f.get("aside") for still in stills for f in still}
    assert marked[found] is True
    page = json.loads(walt(base + f"/api/person?group={crowd}")[2])
    assert page["aside"] is True and [f["id"] for f in page["faces"]] == [found]

    # Undo, then set aside again and bring back by hand.
    assert walt(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert {g["group"] for g in people(walt)["unknown"]} == {crowd, kept}
    walt(base + "/api/people/not-family", "POST", {"groups": [crowd]})
    walt(base + "/api/people/not-family", "POST", {"groups": [crowd], "on": False})
    assert people(walt)["aside"] == []
    # A named person is never set aside this way.
    walt(base + "/api/people/assign", "POST", {"ids": [other], "name": "Imogen"})
    with faces.connect() as db:
        imogen = faces.person_id(db, "Imogen", "walt", create=False)
    assert walt(base + "/api/people/not-family", "POST", {"groups": [imogen]})[0] == 400


def test_unnamed_groups_come_likely_family_first(site):
    """Seen on more tapes beats more faces: a crowd at one concert goes below."""
    base, faces, found, other = site
    call = _login(base, "walt")
    family = _group(faces, found, other)  # two videos
    extra = [faces.add_face("/mac/out/13/keyframes/k1.jpg", (0.5 + i / 20, 0.1, 0.54 + i / 20, 0.3),
                            "importer", drawn=False, source="detected", lock=False)[0]
             for i in range(3)]
    crowd = _group(faces, *extra)  # three faces, one video
    rows = json.loads(call(base + "/api/people")[2])["unknown"]
    assert [(r["group"], r["faces"], r["videos"]) for r in rows] == [(family, 2, 2), (crowd, 3, 1)]


def test_where_someone_shows_best_in_each_video():
    from homevideo.site.app import App
    face = lambda size, where, **more: {"box": [0.0, 0.0, size, size], "where": where, **more}  # noqa: E731
    shots = App.shots([
        face(0.2, [("1:1", 0)]), face(0.3, [("1:1", 2)]),  # the larger still
        face(0.25, [("1:2", 1)]), face(0.3, [("1:2", None)], frame_ms=4000),  # nearly as large on a still
        face(0.1, [("1:3", 1)]), face(0.4, [("1:3", None)], frame_ms=2500.0),  # much larger on the video
        face(0.9, [("1:4", None)], frame_ms=10, body=True), face(0.5, [("1:5", None)])])
    assert shots == {"1:1": {"still": 2, "area": 0.09}, "1:2": {"still": 1, "area": 0.0625},
                     "1:3": {"ms": 2500, "area": 0.16}}


def test_people_list_says_a_birthday_only_when_it_is_known(site):
    base, *_ = site
    walt = _login(base, "walt")
    def gilbert(**info):
        assert walt(base + "/api/people/info", "POST", {"name": "Gilbert", **info})[0] == 200
        return next(p for p in json.loads(walt(base + "/api/people")[2])["named"] if p["name"] == "Gilbert")
    row = gilbert(born="1931-05-17")
    assert (row["born"], row["birthday"]) == ("1931", "1931-05-17")
    row = gilbert(born="1931", born_approx=True)  # (a guess: no age is worked out from it)
    assert row["born"] == "1931" and "birthday" not in row


def test_people_list_marks_pets(site):
    base, *_ = site
    walt = _login(base, "walt")
    def gilbert(kind):
        assert walt(base + "/api/people/info", "POST", {"name": "Gilbert", "kind": kind})[0] == 200
        return next(p for p in json.loads(walt(base + "/api/people")[2])["named"] if p["name"] == "Gilbert")
    assert "pet" not in gilbert("person")
    assert gilbert("pet")["pet"] is True
    assert "pet" not in gilbert("friend")
