"""People lists keep who their names are: beside each name that is a known
person's, that person's id in the faces database. A rename or a merge then
changes no list, an Undo goes back to people and not only to names, and the
lists written before this are linked once with `link-people`."""

import json
import sqlite3
import threading
from http.server import ThreadingHTTPServer

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_faces import _login, _people, site  # noqa: F401  (fixture)
from test_site_items import _folder

from homevideo.faces.store import FaceStore
from homevideo.site.__main__ import main
from homevideo.site.items import Items, import_dir
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store


def _person(faces, name):
    return next(p["id"] for p in faces.people() if p["name"] == name)


def _rows(tmp_path, sid="13:1"):
    """The People edit rows of a video, oldest first: (id, names as written)."""
    db = sqlite3.connect(tmp_path / "site.db")
    try:
        return [(r[0], json.loads(r[1]) if r[1] else None) for r in db.execute(
            "SELECT id, value FROM edits WHERE scene_id = ? AND field = 'people' ORDER BY id",
            (sid,))]
    finally:
        db.close()


def _admin(base, tmp_path):
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    return _login(base, "ben")


def test_a_list_keeps_who_its_names_are(site, tmp_path):
    base, faces, found, other = site
    ben = _login(base, "ben")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    buster = _person(faces, "Buster")
    store = Store(tmp_path / "site.db")
    # Gilbert is the tape's own text; Buster is someone.
    assert store.current_edits()["13:1"] == {"people": ["Gilbert", "Buster"], "people_ids": [None, buster]}
    # A list a login types: known people by id, the rest as typed text.
    ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["buster", "Imogen"]})
    assert store.current_edits()["13:1"] == {"people": ["buster", "Imogen"], "people_ids": [buster, None]}
    assert _people(ben, base) == ["Buster", "Imogen"]  # (as the person is spelled)
    # Sent back as it reads, it is no change.
    rows = _rows(tmp_path)
    for same in (["Buster", "Imogen"], ["BUSTER", "Imogen"]):
        ben(base + "/api/scenes/13%3A1", "PATCH", {"people": same})
        assert _rows(tmp_path) == rows
    # The edits a login is sent are names, as they read today.
    assert json.loads(ben(base + "/api/edits")[2])["13:1"] == {"people": ["Buster", "Imogen"]}
    # A list with no known person says nothing of ids.
    ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Imogen"]})
    assert store.current_edits()["13:2"] == {"people": ["Imogen"]}


def test_a_rename_changes_no_list_that_knows_the_person(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    rows = _rows(tmp_path)
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})[2])
    # The video reads the new name, is counted and sent back to the page...
    assert res["videos"] == 1 and [s["id"] for s in res["others"]] == ["13:1"]
    assert _people(ben, base) == ["Gilbert", "Grandpa"]
    assert res["others"][0]["people"] == ["Gilbert", "Grandpa"]
    # ...and nothing was written for it.
    assert _rows(tmp_path) == rows
    # Who changed what reads by today's names too.
    history = json.loads(ben(base + "/api/scenes/13%3A1/history")[2])
    assert [h["value"] for h in history if h["field"] == "people"] == [["Gilbert", "Grandpa"]]
    assert all("people_ids" not in h for h in history)
    # The name is still there for its face: it leaves with it.
    out = json.loads(ben(base + "/api/people/reject", "POST", {"ids": [found]})[2])
    assert _people(ben, base) == ["Gilbert"]
    ben(base + "/api/faces/undo", "POST", {"batch": out["batch"]})
    assert _people(ben, base) == ["Gilbert", "Grandpa"]
    # Taking the rename back needs no list either.
    rows = _rows(tmp_path)
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Buster"] and _rows(tmp_path) == rows
    ben(base + "/api/people/reject", "POST", {"ids": [found]})
    assert _people(ben, base) == ["Gilbert"]


def test_a_merge_and_its_undo_keep_every_list(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Bob"})
    # Both are on the second video, one typed there by hand.
    ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Bob", "Buster"]})
    rows = _rows(tmp_path), _rows(tmp_path, "13:2")
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Bob"})[2])
    assert res["videos"] == 2
    assert _people(ben, base) == ["Gilbert", "Bob"] and _people(ben, base, "13%3A2") == ["Bob"]
    assert (_rows(tmp_path), _rows(tmp_path, "13:2")) == rows
    # The merge taken back: two people again, on every list, each where they were.
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Buster"]
    assert _people(ben, base, "13%3A2") == ["Bob", "Buster"]
    assert (_rows(tmp_path), _rows(tmp_path, "13:2")) == rows


def test_typed_text_is_still_written_again_by_a_rename(site, tmp_path):
    """The tape's own list and names typed before the person was known hold text:
    a rename writes those lists, as it always did, and then they know who it is."""
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Buster"]})  # nobody yet
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    buster = _person(faces, "Buster")
    store = Store(tmp_path / "site.db")
    assert store.current_edits()["13:2"] == {"people": ["Buster"]}
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})[2])
    assert res["videos"] == 2 and _people(ben, base, "13%3A2") == ["Grandpa"]
    assert store.current_edits()["13:2"] == {"people": ["Grandpa"], "people_ids": [buster]}
    # Undo: the text is back, and it is the same person's name again.
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _people(ben, base, "13%3A2") == ["Buster"] and _people(ben, base) == ["Gilbert", "Buster"]


def test_an_undo_goes_back_to_the_people_not_only_the_names(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    buster = _person(faces, "Buster")
    ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Imogen"]})
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})
    assert _people(ben, base) == ["Imogen"]
    change = json.loads(ben(base + "/api/changes")[2])["changes"]
    removal = next(c for c in change if c.get("undo") and "edits" in c["undo"])
    assert ben(base + "/api/changes/undo", "POST", removal["undo"])[0] == 200
    # The list from before held Buster, who is Grandpa now.
    assert _people(ben, base) == ["Gilbert", "Grandpa"]
    assert Store(tmp_path / "site.db").current_edits()["13:1"] == {
        "people": ["Gilbert", "Buster"], "people_ids": [None, buster]}


def test_someone_left_out_stays_out_under_every_name(site, tmp_path):
    """The names a list was written with are kept: none of them reaches a login
    that may not see the person, whatever they are called now."""
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Buster", "Imogen"]})
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Grandpa", "level": "private"})[0] == 200
    walt = _login(base, "walt")
    for path in ("/api/library", "/api/edits", "/api/scenes/13%3A1/history", "/api/changes",
                 "/api/people"):
        status, _, body = walt(base + path)
        assert status == 200 and b"Buster" not in body and b"Grandpa" not in body, path
    # What Walt saves keeps the person where they were, by id.
    assert walt(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Greta"]})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Grandpa", "Greta"]
    assert Store(tmp_path / "site.db").current_edits()["13:1"]["people_ids"] == [
        None, _person(faces, "Grandpa"), None]


def _old_list(store, sid, names, user="walt"):
    """A People edit as the site wrote them before lists knew ids."""
    store.add_edits(sid, {"people": names}, user)


def test_link_people_says_who_the_names_already_there_are(site, tmp_path, capsys):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    store = Store(tmp_path / "site.db")
    db, faces_db, record = (str(tmp_path / n) for n in ("site.db", "faces.db", "linked.json"))
    faces.assign([found], "Buster", "ben")
    faces.assign([other], "Imogen Ellsworth", "ben")
    buster, imogen = _person(faces, "Buster"), _person(faces, "Imogen Ellsworth")
    _old_list(store, "13:1", ["Gilbert", "Buster"])
    _old_list(store, "13:1", ["Gilbert", "buster", "imogen  ellsworth", "Greta"])
    _old_list(store, "13:2", ["Greta"])
    store.set_face_name("13:1", "Buster", True)
    store.set_photo_person("buster", True, "ben")  # the photo share list, by name
    store.set_photo_person("Greta", True, "ben")
    before = _rows(tmp_path), _rows(tmp_path, "13:2")

    # A dry run says what it would do and changes nothing.
    assert main(["link-people", "--db", db, "--faces", faces_db]) == 0
    out = capsys.readouterr().out
    assert "would link: 3 names on 2 People lists" in out and "1 face-given marks" in out
    assert "to 2 people" in out and "nothing was changed" in out
    assert "1 names on the photo share list" in out
    assert sorted(store.photo_people()) == ["buster", "greta"]
    assert "  Greta: 2" in out and "  Gilbert: 1" in out
    assert "people_ids" not in store.current_edits()["13:1"]
    # --apply wants a record.
    try:
        main(["link-people", "--db", db, "--faces", faces_db, "--apply"])
    except SystemExit as exc:
        assert exc.code == 2
    capsys.readouterr()

    # A record that cannot be written: nothing is linked (there would be no way back).
    assert main(["link-people", "--db", db, "--faces", faces_db, "--apply",
                 "--record", str(tmp_path / "no" / "such" / "folder.json")]) == 1
    assert "nothing was changed" in capsys.readouterr().err
    assert "people_ids" not in store.current_edits()["13:1"]
    assert store.face_names("13:1", {buster: "Grandpa"}) == {"buster"}  # (the mark neither)

    assert main(["link-people", "--db", db, "--faces", faces_db, "--apply", "--record", record]) == 0
    assert "linked: 3 names on 2 People lists" in capsys.readouterr().out
    assert json.loads((tmp_path / "linked.json").read_text())["applied"] is True
    # Every list reads as before, and says who its names are: today's and the one before.
    assert (_rows(tmp_path), _rows(tmp_path, "13:2")) == before
    assert store.current_edits()["13:1"] == {"people": ["Gilbert", "buster", "imogen  ellsworth", "Greta"],
                                             "people_ids": [None, buster, imogen, None]}
    assert store.current_edits()["13:2"] == {"people": ["Greta"]}
    assert _people(ben, base) == ["Gilbert", "Buster", "Imogen Ellsworth", "Greta"]
    first = _rows(tmp_path)[0][0]
    assert store.people_ids_of([first]) == {first: {1: buster}}
    # The photo share list keeps Buster as a person, and Greta, who is nobody yet, as typed.
    assert store.photo_people() == {"greta": "Greta"}
    assert store.photo_people({buster: "Buster"}) == {"greta": "Greta", "buster": "Buster"}
    # So a rename from now on writes nothing, and the mark follows the person.
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})
    assert _rows(tmp_path) == before[0]
    assert _people(ben, base) == ["Gilbert", "Grandpa", "Imogen Ellsworth", "Greta"]
    ben(base + "/api/people/reject", "POST", {"ids": [found]})
    assert _people(ben, base) == ["Gilbert", "Imogen Ellsworth", "Greta"]
    ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Grandpa", "Greta"]})

    # A second run finds only what is new; a record is one run's.
    try:
        main(["link-people", "--db", db, "--faces", faces_db, "--apply", "--record", record])
    except SystemExit as exc:
        assert exc.code == 2
    capsys.readouterr()
    assert main(["link-people", "--db", db, "--faces", faces_db]) == 0
    assert "would link: 0 names on 0 People lists" in capsys.readouterr().out

    # Taking the run back: the names it linked are text again, the rest stays.
    assert main(["link-people", "--db", db, "--undo", record]) == 0
    out = capsys.readouterr().out
    assert "taken back: 3 names" in out and "1 names on the photo share list" in out
    assert store.photo_people() == {"greta": "Greta", "buster": "buster"}
    assert store.people_ids_of([first]) == {}
    assert store.current_edits()["13:1"]["people_ids"] == [None, buster, None]  # (typed since)
    assert main(["link-people", "--db", db, "--undo", record]) == 1
    assert "already taken back" in capsys.readouterr().err
    other_db = str(tmp_path / "other.db")
    Store(other_db)
    assert main(["link-people", "--db", other_db, "--undo", record]) == 1


def test_export_edits_names_people_as_they_are_called_today(site, tmp_path, capsys):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Buster", "Greta"], "title": "Party"})
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})
    db, faces_db = str(tmp_path / "site.db"), str(tmp_path / "faces.db")
    assert main(["export-edits", "--db", db, "--faces", faces_db]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["13:1"] == {"people": ["Gilbert", "Grandpa", "Greta"], "title": "Party"}
    assert out.err == ""
    # Without the faces database: as written, and it says what that misses.
    assert main(["export-edits", "--db", db]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["13:1"] == {"people": ["Gilbert", "Buster", "Greta"], "title": "Party"}
    assert "pass --faces" in out.err


# ---- documents ---------------------------------------------------------------

@pytest.fixture
def papers(lib, tmp_path):  # noqa: F811
    """A site with faces and three of Gilbert Calloway's papers, imported by name."""
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    faces = FaceStore(tmp_path / "faces.db")
    with faces.connect(write=True) as db:
        gilbert = faces.person_id(db, "Gilbert Calloway", "ben")
    root = tmp_path / "nas" / "Family documents"
    import_dir(store, _folder(root), kind="document", people=["Gilbert Calloway"], username="import")
    app = App(lib, store, faces=faces, items=Items(store, [root], tmp_path / "cache"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", store, faces, gilbert
    httpd.shutdown()


def _item_people(tmp_path):
    """Every document's People as kept: {item id: [(name as written, person id)]}."""
    db = sqlite3.connect(tmp_path / "site.db")
    try:
        out = {}
        for item, name, person in db.execute(
                "SELECT item_id, name, person_id FROM item_person ORDER BY rowid"):
            out.setdefault(item, []).append((name, person))
        return out
    finally:
        db.close()


def _docs(call, base):
    return {r["id"]: r for r in json.loads(call(base + "/api/items")[2])["items"]
            if r["kind"] == "document"}


def test_documents_keep_who_their_people_are(papers, tmp_path, capsys):
    base, store, faces, gilbert = papers
    ben = _login(base, "ben")
    db, faces_db, record = (str(tmp_path / n) for n in ("site.db", "faces.db", "linked.json"))
    docs = _docs(ben, base)
    doc = next(iter(docs))
    assert len(docs) == 3 and all(r["people"] == ["Gilbert Calloway"] for r in docs.values())
    # Imported by name: text, until linked.
    assert set(_item_people(tmp_path)[doc]) == {("Gilbert Calloway", None)}
    assert main(["link-people", "--db", db, "--faces", faces_db, "--apply", "--record", record]) == 0
    assert "3 names on documents" in capsys.readouterr().out
    kept = _item_people(tmp_path)
    assert all(rows == [("Gilbert Calloway", gilbert)] for rows in kept.values())

    # A rename changes no document that knows the person, and counts them all.
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Gilbert Calloway", "new": "Gilbert Ellsworth"})[2])
    assert res["items_changed"] == 3 and _item_people(tmp_path) == kept
    assert all(r["people"] == ["Gilbert Ellsworth"] and r["people_ids"] == [gilbert]
               for r in _docs(ben, base).values())
    person = json.loads(ben(base + "/api/person?name=Gilbert%20Ellsworth")[2])
    assert sorted(i["id"] for i in person["items"]) == sorted(docs)
    # Its Undo neither.
    out = json.loads(ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[2])
    assert out["items_changed"] == 3 and _item_people(tmp_path) == kept
    assert all(r["people"] == ["Gilbert Calloway"] for r in _docs(ben, base).values())

    # A list an admin types: known people by id, the rest as text.
    status, _, body = ben(base + f"/api/items/{doc}", "PATCH", {"people": ["gilbert calloway", "Greta"]})
    assert status == 200 and json.loads(body)["item"]["people"] == ["Gilbert Calloway", "Greta"]
    assert _item_people(tmp_path)[doc] == [("gilbert calloway", gilbert), ("Greta", None)]
    # Someone merged into another reads as that person, once.
    with faces.connect(write=True) as conn:
        faces.person_id(conn, "Greta", "ben")
    ben(base + f"/api/items/{doc}", "PATCH", {"people": ["Gilbert Calloway", "Greta"]})
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Greta", "new": "Gilbert Calloway"})[2])
    assert res["items_changed"] == 1 and _docs(ben, base)[doc]["people"] == ["Gilbert Calloway"]
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert _docs(ben, base)[doc]["people"] == ["Gilbert Calloway", "Greta"]

    # Taking the linking back: the names it linked are text again (they still
    # read the same: a name that is someone's means that person).
    assert main(["link-people", "--db", db, "--undo", record]) == 0
    assert "3 names on documents" in capsys.readouterr().out
    left = _item_people(tmp_path)
    assert left[doc] == [("Gilbert Calloway", None), ("Greta", _person(faces, "Greta"))]
    assert all(rows == [("Gilbert Calloway", None)] for item, rows in left.items() if item != doc)
    assert _docs(ben, base)[doc]["people"] == ["Gilbert Calloway", "Greta"]
