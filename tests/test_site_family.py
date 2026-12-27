"""Details on a person and their family, on the People page."""

import json

import pytest

from test_site import lib  # noqa: F401  (fixture)
from homevideo.site.store import Store
from test_site_faces import _login, site  # noqa: F401  (fixture)


def test_details_and_family_by_any_editor(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    walt, ben, viewer = (_login(base, n) for n in ("walt", "ben", "viewer"))
    # Gilbert is only typed into a video's People: details still go on him.
    status, _, body = walt(base + "/api/people/info", "POST",
                           {"name": "gilbert", "born": "1931", "born_approx": True})
    res = json.loads(body)
    assert status == 200 and res["info"]["born"] == "1931" and res["info"]["born_approx"]
    assert viewer(base + "/api/people/info", "POST", {"name": "Gilbert", "born": "1"})[0] == 403
    assert walt(base + "/api/people/info", "POST",
                {"name": "Gilbert", "born": "soon"})[0] == 400
    assert walt(base + "/api/people/info", "POST", {"name": "Nobody", "born": "1950"})[0] == 404

    # Any editor links people (a view-only login can't). A relative never filmed
    # gets a page of their own.
    assert viewer(base + "/api/people/family", "POST",
                  {"name": "Gilbert", "action": "child", "other": "Ben Example"})[0] == 403
    res = json.loads(ben(base + "/api/people/family", "POST",
                         {"name": "Gilbert", "action": "parent", "other": "Great Gran"})[2])
    assert [p["name"] for p in res["family"]["parents"]] == ["Great Gran"]
    gran = json.loads(viewer(base + "/api/person?name=great%20gran")[2])
    assert gran["faces"] == [] and gran["videos"] == []
    assert [c["name"] for c in gran["family"]["children"]] == ["Gilbert"]
    people = json.loads(viewer(base + "/api/people")[2])
    assert any(p["name"] == "Great Gran" for p in people["named"])

    # Undo by the admin who made it; not by someone else.
    assert walt(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 403
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    gilbert = json.loads(viewer(base + "/api/person?name=Gilbert")[2])
    assert gilbert["family"]["parents"] == [] and gilbert["info"]["born"] == "1931"
    assert viewer(base + "/api/person?name=great%20gran")[0] == 404

    # Walt adds one himself, and takes it back himself.
    status, _, body = walt(base + "/api/people/family", "POST",
                           {"name": "Gilbert", "action": "child", "other": "Ben Example"})
    res = json.loads(body)
    assert status == 200 and [c["name"] for c in res["family"]["children"]] == ["Ben Example"]
    assert walt(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200


def test_couple_details_and_remove(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    res = json.loads(ben(base + "/api/people/family", "POST",
                         {"name": "Gilbert", "action": "partner", "other": "Imogen"})[2])
    fam = res["family"]["partners"][0]["family"]
    res = json.loads(ben(base + "/api/people/family", "POST",
                         {"name": "Gilbert", "action": "couple", "family": fam,
                          "kind": "married", "since": "1955"})[2])
    assert res["family"]["partners"][0]["kind"] == "married"
    assert res["family"]["partners"][0]["since"] == "1955"
    assert ben(base + "/api/people/family", "POST",
               {"name": "Gilbert", "action": "couple", "family": fam + 99, "kind": "married"})[0] == 404
    res = json.loads(ben(base + "/api/people/family", "POST",
                         {"name": "Gilbert", "action": "remove", "other": "Imogen"})[2])
    assert res["family"]["partners"] == []


def test_family_tree_for_drawing(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, viewer = _login(base, "ben"), _login(base, "viewer")
    empty = json.loads(viewer(base + "/api/family")[2])
    assert empty["people"] == [] and empty["families"] == []
    # Everyone the site knows by name is offered to place in the tree.
    assert "Gilbert" in {p["name"] for p in empty["others"]}
    ben(base + "/api/people/family", "POST", {"name": "Gilbert", "action": "partner", "other": "Imogen"})
    ben(base + "/api/people/family", "POST",
        {"name": "Gilbert", "action": "child", "other": "Kid Example", "with": "Imogen"})
    ben(base + "/api/people/info", "POST", {"name": "Gilbert", "born": "1931", "born_approx": True})
    tree = json.loads(viewer(base + "/api/family")[2])
    by = {p["name"]: p for p in tree["people"]}
    assert set(by) == {"Gilbert", "Imogen", "Kid Example"}
    assert by["Gilbert"]["born"] == "1931" and by["Gilbert"]["born_approx"]
    assert by["Kid Example"]["videos"] == 0 and by["Kid Example"]["cover"] is None
    assert "Gilbert" not in {p["name"] for p in tree["others"]}
    [fam] = tree["families"]
    assert set(fam["parents"]) == {by["Gilbert"]["id"], by["Imogen"]["id"]}
    assert fam["children"] == [[by["Kid Example"]["id"], ""]]
    # Whose family it is depends on who asks: nobody here is called Viewer.
    assert tree["me"] is None and json.loads(ben(base + "/api/family")[2])["me"] is None
    ben(base + "/api/people/info", "POST", {"name": "Imogen", "nickname": "Ben"})
    assert json.loads(ben(base + "/api/family")[2])["me"] == by["Imogen"]["id"]
    assert json.loads(viewer(base + "/api/family")[2])["me"] is None
    # Each says for themselves who they are, view-only logins too; it counts over the name.
    who = lambda call, pid: call(base + "/api/me", "POST", {"i_am": pid})
    assert json.loads(viewer(base + "/api/me")[2])["user"]["asked_who"] is False
    assert who(viewer, 987654)[0] == 404 and who(viewer, "Imogen")[0] == 404
    status, _, body = who(viewer, by["Kid Example"]["id"])
    assert status == 200 and json.loads(body)["user"]["asked_who"] is True
    assert json.loads(viewer(base + "/api/family")[2])["me"] == by["Kid Example"]["id"]
    assert json.loads(ben(base + "/api/family")[2])["me"] == by["Imogen"]["id"]
    # Passed over: not asked again, and nobody.
    assert json.loads(who(viewer, None)[2])["user"]["asked_who"] is True
    assert json.loads(viewer(base + "/api/family")[2])["me"] is None


def test_tree_comes_first_while_faces_are_worked_out_and_pets_are_not_offered(lib, tmp_path):  # noqa: F811
    from pathlib import Path

    from homevideo.faces.store import FaceStore
    from homevideo.site.server import App

    faces = FaceStore(tmp_path / "faces.db")
    app = App(lib, Store(tmp_path / "site.db"), faces=faces, faces_root=Path("/mac/out"))
    still = app.still_paths(lib.get("13:1"))[1]
    for box, name in (((0.1, 0.1, 0.3, 0.4), "Gilbert"), ((0.5, 0.5, 0.7, 0.7), "Rex")):
        faces.add_face(still, box, "ben", name=name)
    faces.link("partner", _pid(faces, "Gilbert"), _pid(faces, "Imogen", create=True), "ben")
    # Someone else is still working out every face (just after a start): don't wait.
    app._family_lock.acquire()
    try:
        tree = app.family_tree()
    finally:
        app._family_lock.release()
    assert tree["warming"] and {p["name"] for p in tree["people"]} == {"Gilbert", "Imogen"}
    assert all(p["cover"] is None for p in tree["people"]) and tree["others"] == []
    tree = app.family_tree()
    assert "warming" not in tree
    assert [o["name"] for o in tree["others"]] == ["Rex"]
    faces.add_face(still, (0.6, 0.1, 0.8, 0.3), "ben", name="Rex old")
    faces.set_person_info(_pid(faces, "Rex old"), {"kind": "pet"}, "ben")
    assert [o["name"] for o in app.family_tree()["others"]] == ["Rex"]
    # Merged into Rex, the pet's details go with it: Rex isn't offered either.
    faces.rename_person(_pid(faces, "Rex old"), "Rex", "ben")
    assert faces.person_info(_pid(faces, "Rex"))["kind"] == "pet"
    assert app.family_tree()["others"] == []  # a pet: not offered for the tree
    # Set back to a person on their own page: offered again.
    faces.set_person_info(_pid(faces, "Rex"), {"kind": "person"}, "ben")
    assert [o["name"] for o in app.family_tree()["others"]] == ["Rex"]
    # "Not family" (a friend, a neighbour): not offered, but listed apart so the
    # answer can be taken back; Undo of the change offers them again.
    batch = faces.set_person_info(_pid(faces, "Rex"), {"kind": "friend"}, "ben")
    tree = app.family_tree()
    assert tree["others"] == [] and [o["name"] for o in tree["aside"]] == ["Rex"]
    faces.undo(batch, "ben")
    tree = app.family_tree()
    assert [o["name"] for o in tree["others"]] == ["Rex"] and tree["aside"] == []
    with pytest.raises(ValueError):
        faces.set_person_info(_pid(faces, "Rex"), {"kind": "robot"}, "ben")


def test_faces_version_is_reused_briefly_but_not_after_a_change(lib, tmp_path, monkeypatch):  # noqa: F811
    from pathlib import Path

    from homevideo.faces.store import FaceStore
    from homevideo.site.server import App

    monkeypatch.setattr(App, "VERSION_TTL", 60.0)
    faces = FaceStore(tmp_path / "faces.db")
    app = App(lib, Store(tmp_path / "site.db"), faces=faces, faces_root=Path("/mac/out"))
    first = app.faces_version()
    faces.add_face(app.still_paths(lib.get("13:1"))[1], (0.1, 0.1, 0.3, 0.4), "ben", name="Gilbert")
    assert app.faces_version() == first  # a page load reuses it
    app._local.fresh = True  # a change through the site asks afresh
    try:
        assert app.faces_version() != first
    finally:
        app._local.fresh = False


def _pid(faces, name, create=False):
    with faces.connect(write=create) as db:
        return faces.person_id(db, name, "ben", create=create)


def test_tree_never_works_faces_out_inside_the_request(lib, tmp_path, monkeypatch):  # noqa: F811
    import time
    from pathlib import Path

    from homevideo.faces.store import FaceStore
    from homevideo.site.server import App

    faces = FaceStore(tmp_path / "faces.db")
    app = App(lib, Store(tmp_path / "site.db"), faces=faces, faces_root=Path("/mac/out"))
    faces.add_face(app.still_paths(lib.get("13:1"))[1], (0.1, 0.1, 0.3, 0.4), "ben", name="Gilbert")
    build = App._build_family

    def slow(self, scenes, version):  # a cold build on a busy Mac
        time.sleep(1.0)
        return build(self, scenes, version)
    monkeypatch.setattr(App, "_build_family", slow)
    monkeypatch.setattr(App, "TREE_WAIT", 0.2)
    started = time.monotonic()
    tree = app.family_tree()  # nobody else is building: still no wait
    assert tree["warming"] and time.monotonic() - started < 0.8
    for _ in range(40):  # the background build finishes on its own
        if app.family_ready():
            break
        time.sleep(0.1)
    assert "warming" not in app.family_tree()


def test_an_older_faces_build_answers_while_the_scan_writes(lib, tmp_path, monkeypatch):  # noqa: F811
    import time
    from pathlib import Path

    from homevideo.faces.store import FaceStore
    from homevideo.site.server import App

    monkeypatch.setattr(App, "STALE_OK", True)
    faces = FaceStore(tmp_path / "faces.db")
    app = App(lib, Store(tmp_path / "site.db"), faces=faces, faces_root=Path("/mac/out"))
    still = app.still_paths(lib.get("13:1"))[1]
    faces.add_face(still, (0.1, 0.1, 0.3, 0.4), "ben", name="Gilbert")
    first = app.family_faces()
    assert len(first["faces"]) == 1
    # Another tool (the face scan) writes faces.db: pages keep the last build
    # and a new one is made in the background, not more often than REBUILD_EVERY.
    monkeypatch.setattr(App, "REBUILD_EVERY", 3600.0)
    faces.add_face(still, (0.5, 0.5, 0.7, 0.7), "engine", name=None, source="engine", lock=False)
    assert app.family_faces() is first and app.family_ready()
    monkeypatch.setattr(App, "REBUILD_EVERY", 0.0)
    app.family_faces()
    for _ in range(40):
        if len(app.family_faces()["faces"]) == 2:
            break
        time.sleep(0.05)
    assert len(app.family_faces()["faces"]) == 2
    # A face changed through the site is built at once (people see their own change).
    monkeypatch.setattr(App, "REBUILD_EVERY", 3600.0)
    faces.add_face(still, (0.6, 0.1, 0.8, 0.3), "ben", name="Rex")
    app.face_changed()
    assert len(app.family_faces()["faces"]) == 3


def test_site_face_changes_show_at_once_while_the_scan_writes(site, monkeypatch):
    from homevideo.site.server import App

    base, faces, found, _ = site
    monkeypatch.setattr(App, "STALE_OK", True)
    monkeypatch.setattr(App, "REBUILD_EVERY", 3600.0)
    ben = _login(base, "ben")
    assert ben(base + "/api/people")[0] == 200  # the first build
    # The scan writes faces.db: older builds may answer from now on...
    faces.add_face("/mac/out/13/keyframes/k2.jpg", (0.6, 0.6, 0.8, 0.8), "engine",
                   source="engine", lock=False)
    # ...but a name given on the site shows at once, even though checking the
    # request worked faces out again before the name was written.
    assert ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Zed"})[0] == 200
    named = json.loads(ben(base + "/api/people")[2])["named"]
    assert [p["faces"] for p in named if p["name"] == "Zed"] == [1]
    # Details edits don't make faces be worked out again.
    ben(base + "/api/people/info", "POST", {"name": "Zed", "born": "1950"})
    assert ben(base + "/api/people")[0] == 200


def test_a_maiden_name_finds_and_names_the_person(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    assert ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Josephine Calloway"})[0] == 200
    assert ben(base + "/api/people/info", "POST",
               {"name": "Josephine Calloway", "birth_name": "Josephine Ruth Ellsworth",
                "other_names": "Josephine Smith"})[0] == 200
    person = json.loads(ben(base + "/api/person?name=Josephine%20Calloway")[2])
    assert person["info"]["birth_name"] == "Josephine Ruth Ellsworth"
    named = {p["name"]: p for p in json.loads(ben(base + "/api/people")[2])["named"]}
    assert named["Josephine Calloway"]["aka"] == ["Josephine Ruth Ellsworth", "Josephine Smith"]
    # Naming a face by her maiden name names Josephine Calloway, not a new person.
    status, _, body = ben(base + "/api/people/assign", "POST",
                          {"ids": [found], "name": "josephine ruth ellsworth"})
    assert status == 200 and json.loads(body)["name"] == "Josephine Calloway"
    assert not any(p["name"].lower() == "josephine ruth ellsworth" for p in faces.people())
    # The family tree knows her by her other names too (here: taking a link off).
    res = json.loads(ben(base + "/api/people/family", "POST",
                         {"name": "Josephine Calloway", "action": "parent", "other": "Gran Calloway"})[2])
    assert [p["name"] for p in res["family"]["parents"]] == ["Gran Calloway"]
    status, _, body = ben(base + "/api/people/family", "POST",
                          {"name": "Gran Calloway", "action": "remove", "other": "Josephine Smith"})
    assert status == 200 and json.loads(body)["family"]["children"] == []


def test_tree_people_offered_when_tagging(site, tmp_path):
    """Everyone in the family tree is offered as a name, filmed or not, and naming
    a face with one of them tags that same person (no second one)."""
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt, viewer = (_login(base, n) for n in ("ben", "walt", "viewer"))
    ben(base + "/api/people/family", "POST",
        {"name": "Gilbert", "action": "parent", "other": "Ellen Example"})
    with faces.connect() as db:  # a hidden name nobody should be offered
        hidden = faces.person_id(db, "Hidden Hal", "test")
        db.execute("UPDATE person SET hidden = 1 WHERE id = ?", (hidden,))
    for call in (ben, viewer):
        names = json.loads(call(base + "/api/library")[2])["names"]
        assert "Ellen Example" in names and "Gilbert" in names
        assert "Hidden Hal" not in names
    assert walt(base + f"/api/faces/{found}", "POST",
                {"name": "ellen example", "scene": "13:1"})[0] == 200
    with faces.connect() as db:
        rows = db.execute("SELECT id FROM person WHERE name_key = 'ellen example'").fetchall()
        assert len(rows) == 1
        assert db.execute("SELECT person_id FROM face WHERE id = ?",
                          (found,)).fetchone()[0] == rows[0][0]


def _tree_names(call, base):
    return {p["name"] for p in json.loads(call(base + "/api/family")[2])["people"]}


def _named(call, base):
    return {p["name"] for p in json.loads(call(base + "/api/people")[2])["named"]}


def test_someone_added_to_the_tree_by_accident_is_removed_for_good_and_can_come_back(site):
    base, faces, found, other = site
    walt, viewer = _login(base, "walt"), _login(base, "viewer")

    def family(**body):
        status, _, answer = walt(base + "/api/people/family", "POST", body)
        return status, json.loads(answer)
    assert family(name="Gilbert", action="child", other="Jon Typo")[0] == 200
    # Details are typed for them too: without their links those alone would keep them.
    assert walt(base + "/api/people/info", "POST", {"name": "Jon Typo", "born": "1967"})[0] == 200
    assert viewer(base + "/api/people/family", "POST", {"name": "Jon Typo", "action": "detach"})[0] == 403
    status, res = family(name="Jon Typo", action="detach")
    assert status == 200 and res["gone"] is True and res["name"] == "Jon Typo"
    assert _tree_names(viewer, base) == set()
    tree = json.loads(viewer(base + "/api/family")[2])
    assert "Jon Typo" not in {p["name"] for p in tree["others"] + tree["aside"]}
    assert "Jon Typo" not in _named(viewer, base)
    assert "Jon Typo" not in json.loads(viewer(base + "/api/library")[2])["names"]
    assert viewer(base + "/api/person?name=Jon%20Typo")[0] == 404
    # Recent changes says who went, and its Undo brings them back, details and all.
    change = json.loads(walt(base + "/api/changes")[2])["changes"][0]
    assert "Took Jon Typo off Gilbert in the family tree" in change["what"]
    assert change["undo"] == {"batch": res["batch"]} and change["person"] == "Gilbert"
    assert walt(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _tree_names(viewer, base) == {"Gilbert", "Jon Typo"}
    assert json.loads(viewer(base + "/api/person?name=Jon%20Typo")[2])["info"]["born"] == "1967"


def test_removing_someone_from_the_tree_never_touches_videos_or_faces(site):
    base, faces, found, other = site
    ben = _login(base, "ben")
    scenes = {s["id"]: s["people"] for s in json.loads(ben(base + "/api/library")[2])["scenes"]}
    assert any("Gilbert" in people for people in scenes.values())  # only typed on a video: no face
    assert ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Zed"})[0] == 200
    scenes = {s["id"]: s["people"] for s in json.loads(ben(base + "/api/library")[2])["scenes"]}
    ben(base + "/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": "Zed"})
    for name in ("Zed", "Gilbert"):
        if name == "Gilbert":  # (Zed took the only link with him)
            ben(base + "/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": "Kid"})
        status, _, body = ben(base + "/api/people/family", "POST", {"name": name, "action": "detach"})
        assert status == 200 and json.loads(body)["gone"] is False
        assert name in _named(ben, base)
    assert faces.face(found)["name"] == "Zed"
    assert {s["id"]: s["people"] for s in json.loads(ben(base + "/api/library")[2])["scenes"]} == scenes
    # Out of the tree they are offered for it again.
    others = {p["name"] for p in json.loads(ben(base + "/api/family")[2])["others"]}
    assert {"Zed", "Gilbert"} <= others


def test_someone_an_admin_set_a_rule_on_is_not_forgotten(site, tmp_path):
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    store.update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    ben(base + "/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": "Kept Kim"})
    pid = _pid(faces, "Kept Kim")
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Kept Kim", "level": "logins", "logins": ["walt"]})[0] == 200
    assert ben(base + "/api/people/family", "POST", {"name": "Kept Kim", "action": "detach"})[0] == 200
    assert faces.named_person(pid)["name"] == "Kept Kim"


def test_a_link_is_said_again_on_the_site(site):
    base, faces, found, other = site
    ben, viewer = _login(base, "ben"), _login(base, "viewer")

    def family(call=ben, **body):
        status, _, answer = call(base + "/api/people/family", "POST", body)
        return status, json.loads(answer)
    family(name="Gilbert", action="sibling", other="Kid Example")
    change = {"name": "Gilbert", "action": "change", "other": "Kid Example", "to": "child"}
    assert family(viewer, **change)[0] == 403
    status, res = family(**change, child_kind="adopted")
    assert status == 200 and res["family"]["siblings"] == []
    assert [(c["name"], c["child_kind"]) for c in res["family"]["children"]] == [("Kid Example", "adopted")]
    assert family(**change, child_kind="adopted")[0] == 400  # already so
    assert family(**{**change, "to": "cousin"})[0] == 400
    assert family(**{**change, "other": "Nobody Known"})[0] == 404  # and nobody is made up
    assert _pid(faces, "Nobody Known") is None
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    gilbert = json.loads(ben(base + "/api/person?name=Gilbert")[2])["family"]
    assert [s["name"] for s in gilbert["siblings"]] == ["Kid Example"] and gilbert["children"] == []
