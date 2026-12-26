"""Person ids beside names: what a login is sent says who each name is (the id
of the person in the faces database), and a person can be asked for by id."""

import json
import threading
from http.server import ThreadingHTTPServer

from conftest import needs_ffmpeg
from test_site import _client, lib  # noqa: F401  (fixture)
from test_site_faces import _login, site  # noqa: F401  (fixture)

from homevideo.site.server import App, make_handler
from homevideo.site.store import Store


def _scene(call, base, sid):
    return next(s for s in json.loads(call(base + "/api/library")[2])["scenes"] if s["id"] == sid)


def _ids(call, base, sid):
    scene = _scene(call, base, sid)
    assert len(scene["people"]) == len(scene["people_ids"])
    return dict(zip(scene["people"], scene["people_ids"]))


def _person(faces, name):
    return next(p["id"] for p in faces.people() if p["name"] == name)


def test_rows_say_who_each_name_is(site):
    base, faces, found, other = site
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    buster = _person(faces, "Buster")
    # Buster is someone in the faces database; Gilbert is only typed into the list.
    assert _ids(ben, base, "13:1") == {"Gilbert": None, "Buster": buster}
    named = {p["name"]: p for p in json.loads(ben(base + "/api/people")[2])["named"]}
    assert named["Buster"]["id"] == buster and "id" not in named["Gilbert"]
    # The person by id, whatever they are called.
    detail = json.loads(ben(base + f"/api/person?id={buster}")[2])
    assert detail["name"] == "Buster" and detail["id"] == buster and detail["videos"] == ["13:1"]
    assert "id" not in json.loads(ben(base + "/api/person?name=Gilbert")[2])
    for wrong, status in (("999", 404), ("0", 404), ("-1", 404), ("", 404), ("abc", 400),
                          ("%C2%B2", 400), ("9" * 5000, 400)):
        assert ben(base + f"/api/person?id={wrong}")[0] == status
    # The reply to an edit carries them too.
    res = json.loads(ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Buster", "Imogen"]})[2])
    assert res["people"] == ["Buster", "Imogen"] and res["people_ids"] == [buster, None]


def test_an_id_stays_through_a_rename_and_follows_a_merge(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Bob"})
    buster, bob = _person(faces, "Buster"), _person(faces, "Bob")
    # A new name, the same person.
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})
    assert _ids(ben, base, "13:1")["Grandpa"] == buster
    assert json.loads(ben(base + f"/api/person?id={buster}")[2])["name"] == "Grandpa"
    # Two records of one person become one: the id that is left is his.
    ben(base + "/api/people/rename", "POST", {"name": "Grandpa", "new": "Bob"})
    assert _ids(ben, base, "13:1")["Bob"] == bob and _ids(ben, base, "13:2")["Bob"] == bob
    merged = json.loads(ben(base + f"/api/person?id={buster}")[2])  # an id kept from before
    assert merged["name"] == "Bob" and merged["id"] == bob
    assert set(merged["videos"]) == {"13:1", "13:2"}
    # The name he had, typed again, is a typed name like any other (as the People
    # list and its own page treat it): nobody's id.
    ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Bob", "Grandpa"]})
    assert _ids(ben, base, "13:2") == {"Bob": bob, "Grandpa": None}
    assert "13:2" in json.loads(ben(base + f"/api/person?id={bob}")[2])["videos"]
    ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Bob"]})
    # Undo the merge: two people again, each with the id they had.
    batch = next(c for c in json.loads(ben(base + "/api/changes")[2])["changes"]
                 if c.get("undo", {}).get("batch"))["undo"]["batch"]
    ben(base + "/api/faces/undo", "POST", {"batch": batch})
    assert _ids(ben, base, "13:1")["Grandpa"] == buster
    assert json.loads(ben(base + f"/api/person?id={buster}")[2])["name"] == "Grandpa"


def test_ids_keep_to_the_people_a_login_may_see(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, viewer = _login(base, "ben"), _login(base, "viewer")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    buster = _person(faces, "Buster")
    assert _ids(viewer, base, "13:1")["Buster"] == buster
    assert ben(base + "/api/person-visibility", "POST", {"name": "Buster", "level": "private"})[0] == 200
    assert _ids(viewer, base, "13:1") == {"Gilbert": None}  # no name and no id for it
    assert viewer(base + f"/api/person?id={buster}")[0] == 404
    assert all(p.get("id") != buster for p in json.loads(viewer(base + "/api/people")[2])["named"])
    assert _ids(ben, base, "13:1")["Buster"] == buster
    assert ben(base + f"/api/person?id={buster}")[0] == 200


def test_a_site_without_faces_has_names_only(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(lib, store)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        ben = _login(base, "ben")
        scene = _scene(ben, base, "13:1")
        assert scene["people"] == ["Gilbert"] and "people_ids" not in scene
        assert ben(base + "/api/person?id=1")[0] == 404
        assert json.loads(ben(base + "/api/person?name=Gilbert")[2])["name"] == "Gilbert"
    finally:
        httpd.shutdown()


def test_a_name_is_looked_up_the_way_the_site_compares_names(site):
    """An entry has a person's id exactly when that person's page lists the video:
    both go by the site's own comparison (case and spaces, nothing more)."""
    base, faces, found, other = site
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    buster = _person(faces, "Buster")
    wide = "\uff22\uff55\uff53\uff54\uff45\uff52"  # full-width letters: the face store folds them
    for typed, who in (("bUSTER", buster), (wide, None)):
        res = json.loads(ben(base + "/api/scenes/13%3A2", "PATCH", {"people": [typed]})[2])
        assert res["people_ids"] == [who] and len(res["people"]) == 1
        on_page = "13:2" in json.loads(ben(base + f"/api/person?id={buster}")[2])["videos"]
        assert on_page == (who is not None)


@needs_ffmpeg
def test_every_id_opens_the_page_that_lists_the_row(tmp_path):
    """On the demo library, for an admin and for a view-only login: every id
    sent beside a name is that person's, and their page holds the row."""
    from homevideo.site import demo
    from homevideo.site.store import name_key

    app = demo.demo_app(demo.build(tmp_path / "demo"))
    app.photos.catalog()
    for login in ("ben", "guest"):
        app.set_viewer(next(u for u in app.store.users() if u["username"] == login))
        rows = [("videos", s["id"], s) for s in app.library_payload()["scenes"]]
        for r in app.items_payload()["items"]:
            where = {"photo": "photos", "document": "items", "recipe": "recipes"}[r["kind"]]
            rows.append((where, r["id"] if r["kind"] != "recipe" else r["key"], r))
        pages, pairs = {}, 0
        for where, ident, row in rows:
            assert len(row["people"]) == len(row["people_ids"]), row
            for name, pid in zip(row["people"], row["people_ids"]):
                if pid is None:
                    continue
                pairs += 1
                assert name_key(app.person_named(pid)) == name_key(name)
                page = pages.get(pid) or pages.setdefault(pid, app.person_detail(
                    name=app.person_named(pid)))
                assert page["id"] == pid
                listed = page.get(where) or []
                assert ident in [x if isinstance(x, str) else x.get("key" if where == "recipes" else "id")
                                 for x in listed], (login, where, ident, name)
        assert pairs > 20, (login, pairs)
        # The Photos page: its photos, and the people it offers to filter by.
        page = app.photos_payload(None, "all", 0, 500)
        assert page["photos"] and all(len(p["people"]) == len(p["people_ids"]) for p in page["photos"])
        assert page["people"] and all(app.person_named(e["id"]) == e["name"] for e in page["people"])


def test_documents_say_who_each_name_is(lib, tmp_path):  # noqa: F811
    from test_site_items import _folder
    from homevideo.faces.store import FaceStore
    from homevideo.site.items import Items, import_dir

    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)  # documents start as admins' only
    root = tmp_path / "nas" / "Family documents"
    import_dir(store, _folder(root), kind="document", people=["Gilbert Calloway", "A cousin"],
               username="import")
    faces = FaceStore(tmp_path / "faces.db")
    with faces.connect(write=True) as db:
        gilbert = faces.person_id(db, "Gilbert Calloway", "ben")
    app = App(lib, store, faces=faces, items=Items(store, [root], tmp_path / "cache"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        ben = _login(f"http://127.0.0.1:{httpd.server_address[1]}", "ben")
        rows = json.loads(ben(f"http://127.0.0.1:{httpd.server_address[1]}/api/items")[2])["items"]
        docs = [r for r in rows if r["kind"] == "document"]
        assert docs and all(r["people"] == ["Gilbert Calloway", "A cousin"]
                            and r["people_ids"] == [gilbert, None] for r in docs)
    finally:
        httpd.shutdown()
