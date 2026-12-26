"""Two relatives with one name on the site: "someone else called X" makes a
second person, each goes by a label that tells them apart (the birth year, where
known), what was written with the bare name is tied to the person who had it,
and a bare shared name is never taken for one of them."""

import json

from test_site import lib  # noqa: F401  (fixture)
from test_site_faces import _login, _people, site  # noqa: F401  (fixture)
from test_site_people_links import _admin, _old_list, _person, _rows

from homevideo.site.app.names import names_now, read_people, renamed
from homevideo.site.store import Store


def _tells_born(body: bytes) -> bool:
    """Whether an answer gives away the hidden person's birth year: in any text
    it carries, or as the year itself. (Not a bare byte search: times such as
    1797451978.2 hold the same digits by chance.)"""
    try:
        data = json.loads(body)
    except ValueError:
        return b"1978" in body
    stack = [data]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            stack.extend(x.keys())
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
        elif (isinstance(x, str) and "1978" in x) or (type(x) is int and x == 1978):
            return True
    return False


def _shared(tmp_path, faces):
    """The photo share list as it reads today."""
    return sorted(Store(tmp_path / "site.db").photo_people(read_people(faces)["now"]).values())


def _list(tmp_path, faces, sid):
    """A video's stored People list: (as it reads today, who each entry is)."""
    edits = Store(tmp_path / "site.db").current_edits()[sid]
    ids = edits.get("people_ids")
    return names_now(edits["people"], ids, read_people(faces)["now"]), ids


def _share(call, base, name, on=True):
    status, _, body = call(base + "/api/photo-people", "POST", {"name": name, "on": on})
    assert status == 200, body
    return json.loads(body)["share_people"]


def _labels(faces):
    """Everyone with a name, a face or none: {the name they go by: id}."""
    with faces.connect() as db:
        return {r[1]: r[0] for r in db.execute(
            "SELECT id, name FROM person WHERE name <> '' AND merged_into IS NULL")}


def _named(call, base):
    return {p["name"]: p.get("id") for p in json.loads(call(base + "/api/people")[2])["named"]}


def test_someone_else_of_a_name(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    # Gilbert is on tape 13:1's own list (text); a face on the next video makes him a person.
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Gilbert"})
    first = _person(faces, "Gilbert")
    assert _people(ben, base) == ["Gilbert"] and _rows(tmp_path) == []
    store = Store(tmp_path / "site.db")
    # His photos are offered for sharing: on the list by name, as before the list
    # kept people (a row from then).
    store.set_photo_person("Gilbert", True, "ben")
    status, _, body = ben(base + "/api/people/new", "POST", {"name": "Gilbert", "born": "1978"})
    res = json.loads(body)
    assert status == 200 and res["name"] == "Gilbert (b. 1978)"
    second = res["id"]
    # The first Gilbert is told apart too, and what the tape wrote is his: by id now.
    assert _named(ben, base) == {"Gilbert (1)": first, "Gilbert (b. 1978)": second}
    assert _people(ben, base) == ["Gilbert (1)"]
    # And still are: the list keeps the person the name was, from here on.
    assert _shared(tmp_path, faces) == ["Gilbert (1)"] and store.photo_people() == {}
    assert Store(tmp_path / "site.db").current_edits()["13:1"] == {
        "people": ["Gilbert (1)"], "people_ids": [first]}
    assert {"13:1", "13:2"} <= {s["id"] for s in res["others"]}
    # The bare name means nobody in particular, wherever a name is taken.
    for path, method, sent in (
            ("/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"]}),
            ("/api/people/assign", "POST", {"ids": [found], "name": "gilbert"}),
            (f"/api/faces/{found}", "POST", {"name": "Gilbert", "scene": "13:1"}),
            ("/api/people/family", "POST", {"name": "Gilbert (1)", "action": "child", "other": "Gilbert"}),
            ("/api/people/rename", "POST", {"name": "Gilbert", "new": "Buster"}),
            ("/api/people/rename", "POST", {"name": "Gilbert (1)", "new": "Gilbert"})):
        status, _, body = ben(base + path, method, sent)
        assert status == 409, (path, sent, body)
        assert json.loads(body)["choices"] == ["Gilbert (1)", "Gilbert (b. 1978)"]
    assert _named(ben, base) == {"Gilbert (1)": first, "Gilbert (b. 1978)": second}
    # A label says whom.
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "gilbert (b. 1978)"})
    assert _people(ben, base) == ["Gilbert (1)", "Gilbert (b. 1978)"]
    # His birth year: both lists read it, and nothing is written for it.
    rows = _rows(tmp_path)
    res = json.loads(ben(base + "/api/people/info", "POST", {"name": "Gilbert (1)", "born": "1926"})[2])
    assert res["name"] == "Gilbert (b. 1926)"
    assert [s["people"] for s in res["others"] if s["id"] == "13:1"] == [
        ["Gilbert (b. 1926)", "Gilbert (b. 1978)"]]
    assert _people(ben, base) == ["Gilbert (b. 1926)", "Gilbert (b. 1978)"] and _rows(tmp_path) == rows
    assert _named(ben, base) == {"Gilbert (b. 1926)": first, "Gilbert (b. 1978)": second}
    # The People list says the year and the name itself, for the page's name boxes.
    listed = json.loads(ben(base + "/api/people")[2])["named"]
    assert [(p["name"], p["plain"], p["born"]) for p in listed] == [
        ("Gilbert (b. 1926)", "Gilbert", "1926"), ("Gilbert (b. 1978)", "Gilbert", "1978")]
    # Each has a page of their own, by label or by id.
    for name, pid in (("Gilbert (b. 1926)", first), ("Gilbert (b. 1978)", second)):
        page = json.loads(ben(base + f"/api/person?id={pid}")[2])
        assert page["name"] == name and page["id"] == pid
    # Undo of the birth year: told apart by place again, still no list written.
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert _people(ben, base) == ["Gilbert (1)", "Gilbert (b. 1978)"] and _rows(tmp_path) == rows
    # The two were one person after all: one Gilbert, by the bare name again.
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Gilbert (b. 1978)", "new": "Gilbert (1)"})[2])
    assert res["name"] == "Gilbert"
    assert _people(ben, base) == ["Gilbert"] and _named(ben, base) == {"Gilbert": first}
    listed = json.loads(ben(base + "/api/people")[2])["named"]
    assert [p["born"] for p in listed] == ["1978"] and "plain" not in listed[0]  # (his, from the merge)
    assert _shared(tmp_path, faces) == ["Gilbert"]
    assert ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Imogen"]})[0] == 200


def test_renaming_someone_to_a_name_another_person_has(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Gilbert"})
    buster, gilbert = _person(faces, "Buster"), _person(faces, "Gilbert")
    assert _people(ben, base) == ["Gilbert", "Buster"]
    # Not the same person: nobody is merged, and both are told apart.
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Buster", "new": "Gilbert", "apart": True})[2])
    assert res["name"] == "Gilbert (1)" and _named(ben, base) == {"Gilbert (1)": buster, "Gilbert (2)": gilbert}
    # The tape's "Gilbert" was the other one; Buster's entry still knows it is him.
    assert _people(ben, base) == ["Gilbert (2)", "Gilbert (1)"]
    assert _list(tmp_path, faces, "13:1") == (["Gilbert (2)", "Gilbert (1)"], [gilbert, buster])
    # Undo: Buster again, and Gilbert alone with his name; every list follows by itself.
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _named(ben, base) == {"Buster": buster, "Gilbert": gilbert}
    assert _people(ben, base) == ["Gilbert", "Buster"]
    # Without the flag it is what it always was: a merge into the one person of that name.
    assert _share(ben, base, "buster") == ["Buster"]
    res = json.loads(ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Gilbert"})[2])
    assert res["name"] == "Gilbert" and _named(ben, base) == {"Gilbert": gilbert}
    assert _shared(tmp_path, faces) == ["Gilbert"]
    assert _people(ben, base) == ["Gilbert"]
    # The merge taken back: Buster is on the share list again, and Gilbert, who never
    # was put on it, is not.
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _named(ben, base) == {"Buster": buster, "Gilbert": gilbert}
    assert _shared(tmp_path, faces) == ["Buster"]


def test_the_photo_share_list_keeps_people_not_names(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Gilbert"})
    buster, gilbert = _person(faces, "Buster"), _person(faces, "Gilbert")
    young = json.loads(ben(base + "/api/people/new", "POST", {"name": "Gilbert"})[2])["id"]
    assert buster < gilbert < young
    assert _labels(faces) == {"Buster": buster, "Gilbert (1)": gilbert, "Gilbert (2)": young}
    # Only Buster's photos are offered; a name nobody has is kept as typed.
    assert _share(ben, base, "Buster") == ["Buster"]
    assert _share(ben, base, "Greta") == ["Buster", "Greta"]
    store = Store(tmp_path / "site.db")
    assert store.photo_people() == {"greta": "Greta"}
    # He is called Gilbert too: three labels change at once ("Gilbert (1)" is his now,
    # the one who had it is "Gilbert (2)"), and the list still means him alone.
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Buster", "new": "Gilbert", "apart": True})[2])
    assert res["name"] == "Gilbert (1)"
    assert _labels(faces) == {"Gilbert (1)": buster, "Gilbert (2)": gilbert, "Gilbert (3)": young}
    assert _shared(tmp_path, faces) == ["Gilbert (1)", "Greta"]
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _shared(tmp_path, faces) == ["Buster", "Greta"]
    # A birth year, a plain rename: the same person under another name.
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})
    assert _shared(tmp_path, faces) == ["Grandpa", "Greta"]
    # Greta becomes someone: her entry is hers from the next change of names on.
    with faces.connect(write=True) as db:
        greta = faces.person_id(db, "Greta", "ben")
    ben(base + "/api/people/rename", "POST", {"name": "Greta", "new": "Greta Calloway"})
    assert _shared(tmp_path, faces) == ["Grandpa", "Greta Calloway"] and store.photo_people() == {}
    # Merged into Grandpa, the list reads one person; taking Grandpa off it takes
    # her entry too, so the merge undone puts nobody back.
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Greta Calloway", "new": "Grandpa"})[2])
    assert _shared(tmp_path, faces) == ["Grandpa"]
    assert _share(ben, base, "grandpa", on=False) == []
    ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})
    assert _labels(faces)["Greta Calloway"] == greta and _shared(tmp_path, faces) == []
    # On again, and off by the name they go by.
    assert _share(ben, base, "Gilbert (2)") == ["Gilbert (2)"]
    assert _share(ben, base, "Gilbert (2)") == ["Gilbert (2)"]
    assert _share(ben, base, "gilbert (2)", on=False) == []


def test_a_rename_onto_a_shared_name_keeps_everyone_typed_on_a_list(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Gilbert"})
    buster, gilbert = _person(faces, "Buster"), _person(faces, "Gilbert")
    young = json.loads(ben(base + "/api/people/new", "POST", {"name": "Gilbert"})[2])["id"]
    assert _labels(faces) == {"Buster": buster, "Gilbert (1)": gilbert, "Gilbert (2)": young}
    # Lists from before lists knew who their names are: all three, as typed text.
    store = Store(tmp_path / "site.db")
    _old_list(store, "13:1", ["buster", "Gilbert (1)", "Gilbert (2)", "Greta"])
    _old_list(store, "13:2", ["Gilbert (2)", "Gilbert (1)"])
    assert "people_ids" not in store.current_edits()["13:1"]
    # Buster is a Gilbert too: he takes the label one of them had, who takes the
    # other's. Nobody on a list becomes someone else, and nobody is lost.
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Buster", "new": "Gilbert", "apart": True})[2])
    assert res["name"] == "Gilbert (1)"
    assert _labels(faces) == {"Gilbert (1)": buster, "Gilbert (2)": gilbert, "Gilbert (3)": young}
    assert _list(tmp_path, faces, "13:1") == (
        ["Gilbert (1)", "Gilbert (2)", "Gilbert (3)", "Greta"], [buster, gilbert, young, None])
    assert _list(tmp_path, faces, "13:2") == (["Gilbert (3)", "Gilbert (2)"], [young, gilbert])
    assert _people(ben, base) == ["Gilbert (1)", "Gilbert (2)", "Gilbert (3)", "Greta"]
    assert {"13:1", "13:2"} <= {s["id"] for s in res["others"]}
    # Undo: everyone as they were called.
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _labels(faces) == {"Buster": buster, "Gilbert (1)": gilbert, "Gilbert (2)": young}
    assert _list(tmp_path, faces, "13:1")[0] == ["Buster", "Gilbert (1)", "Gilbert (2)", "Greta"]
    assert _list(tmp_path, faces, "13:2")[0] == ["Gilbert (2)", "Gilbert (1)"]
    # The two Gilberts were one person: a list that named both as typed text reads
    # one name, and both again once the merge is taken back.
    _old_list(store, "13:2", ["Gilbert (1)", "Gilbert (2)", "buster"])
    res = json.loads(ben(base + "/api/people/rename", "POST",
                         {"name": "Gilbert (2)", "new": "Gilbert (1)"})[2])
    assert res["name"] == "Gilbert" and _labels(faces) == {"Buster": buster, "Gilbert": gilbert}
    assert _list(tmp_path, faces, "13:2") == (["Gilbert", "Buster"], [gilbert, young, buster])
    assert _list(tmp_path, faces, "13:1")[0] == ["Buster", "Gilbert", "Greta"]
    assert ben(base + "/api/faces/undo", "POST", {"batch": res["batch"]})[0] == 200
    assert _labels(faces) == {"Buster": buster, "Gilbert (1)": gilbert, "Gilbert (2)": young}
    assert _list(tmp_path, faces, "13:2") == (["Gilbert (1)", "Gilbert (2)", "Buster"], [gilbert, young, buster])
    assert _list(tmp_path, faces, "13:1")[0] == ["Buster", "Gilbert (1)", "Gilbert (2)", "Greta"]


def test_a_list_through_labels_that_change_hands():
    # Two people swap labels in one change: typed text meant who had the label,
    # and the list to store says who each entry is.
    was, now = {1: "Ann (1)", 2: "Ann (2)"}, {1: "Ann (2)", 2: "Ann (1)"}
    ids = {"ann (1)": 1, "ann (2)": 2}
    assert renamed(["ann (1)", "Ann (2)", "Greta"], None, was, now, "Ann (1)", "Ann (2)", ids) == (
        ["ann (1)", "Ann (2)", "Greta"], ["Ann (2)", "Ann (1)", "Greta"],
        (["ann (1)", "Ann (2)", "Greta"], [1, 2, None]))
    # A list that says who its names are reads the same way; a typed name beside them too.
    assert renamed(["Ann", "ann (2)"], [1, None], was, now, "Ann (1)", "Ann (2)", ids) == (
        ["Ann (1)", "ann (2)"], ["Ann (2)", "Ann (1)"], (["Ann", "ann (2)"], [1, 2]))
    # Two people who are one now stay two entries (one name), for the merge's Undo.
    assert renamed(["Buster", "Gilbert", "gilbert"], None, {1: "Buster", 2: "Gilbert"}, {1: "Gilbert", 2: "Gilbert"},
                   "Buster", "Gilbert", {"buster": 1, "gilbert": 2}) == (
        ["Buster", "Gilbert"], ["Gilbert"], (["Buster", "Gilbert"], [1, 2]))
    # Without the names of before, typed text is read as it stands.
    assert renamed(["Buster", "gilbert", "Grandpa"], None, None, {}, "Buster", "Grandpa") == (
        ["Buster", "gilbert", "Grandpa"], ["Grandpa", "gilbert"], (["Grandpa", "gilbert"], [None, None]))
    assert renamed(["Greta"], None, was, now, "Ann (1)", "Ann (2)", ids) is None


def test_a_new_person_is_found_and_a_birth_year_moves_their_faces(site, tmp_path, monkeypatch):
    from homevideo.site.server import App

    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    # Someone new, nothing known of them yet: on People, with a page to add to.
    alice = json.loads(ben(base + "/api/people/new", "POST", {"name": "Alice"})[2])
    assert _named(ben, base)["Alice"] == alice["id"]
    page = json.loads(ben(base + f"/api/person?id={alice['id']}")[2])
    assert page["name"] == "Alice" and page["id"] == alice["id"]
    # Undo takes her away whole.
    assert ben(base + "/api/faces/undo", "POST", {"batch": alice["batch"]})[0] == 200
    assert "Alice" not in _named(ben, base)
    assert ben(base + f"/api/person?id={alice['id']}")[0] == 404
    # "About 1920" in the Born box stays a guess, as on a person's own details.
    bea = json.loads(ben(base + "/api/people/new", "POST",
                         {"name": "Bea", "born": "1920", "born_approx": True})[2])
    info = json.loads(ben(base + f"/api/person?id={bea['id']}")[2])["info"]
    assert (info["born"], bool(info["born_approx"])) == ("1920", True)
    assert ben(base + "/api/faces/undo", "POST", {"batch": bea["batch"]})[0] == 200

    # Pages answer from the faces as last worked out (the scan writes all day):
    # a birth year that changes a label must not leave the faces under the old one.
    ben(base + "/api/people/assign", "POST", {"ids": [found, other], "name": "Gilbert"})
    first = _person(faces, "Gilbert")
    ben(base + "/api/people/new", "POST", {"name": "Gilbert", "born": "1978"})
    monkeypatch.setattr(App, "STALE_OK", True)
    monkeypatch.setattr(App, "REBUILD_EVERY", 3600.0)

    def listed():
        return {p["name"]: p["faces"] for p in json.loads(ben(base + "/api/people")[2])["named"]}
    assert listed() == {"Gilbert (1)": 2, "Gilbert (b. 1978)": 0}
    res = json.loads(ben(base + "/api/people/info", "POST", {"name": "Gilbert (1)", "born": "1926"})[2])
    assert res["name"] == "Gilbert (b. 1926)"
    assert listed() == {"Gilbert (b. 1926)": 2, "Gilbert (b. 1978)": 0}
    page = json.loads(ben(base + f"/api/person?id={first}")[2])
    assert page["name"] == "Gilbert (b. 1926)" and page["total"] == 2 and page["cover"]


def test_a_shared_name_and_someone_a_login_may_not_see(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Gilbert"})
    ben(base + "/api/people/new", "POST", {"name": "Gilbert", "born": "1978"})
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Gilbert (b. 1978)"})
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Gilbert (b. 1978)", "level": "private"})[0] == 200
    walt = _login(base, "walt")
    assert _people(walt, base) == ["Gilbert (1)"]
    assert list(_named(walt, base)) == ["Gilbert (1)"]
    # The bare name could be the person Walt may not see: it is refused like
    # that person's own name, and nothing says who else is called it.
    for sent in ({"people": ["Gilbert"]}, {"people": ["Gilbert (b. 1978)"]}):
        status, _, body = walt(base + "/api/scenes/13%3A2", "PATCH", sent)
        assert status == 400 and not _tells_born(body) and b"choices" not in body
    assert walt(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert (1)"]})[0] == 200
    for path in ("/api/library", "/api/people", "/api/family", "/api/items", "/api/edits",
                 "/api/person?name=Gilbert%20(1)", "/api/scenes/13%3A1/faces", "/api/changes"):
        status, _, body = walt(base + path)
        assert status == 200 and not _tells_born(body), path
    assert walt(base + "/api/person?name=Gilbert")[0] == 404
    status, _, body = walt(base + "/api/people/new", "POST", {"name": "Gilbert"})
    assert status == 400 and not _tells_born(body)
