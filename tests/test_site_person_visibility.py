"""People an admin keeps from other logins: their name, faces, page and place in the
tree are left out of everything such a login is sent."""

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote

from test_site import lib  # noqa: F401  (fixture)
from homevideo.faces.store import FaceStore
from homevideo.site.items import Items
from homevideo.site.photos import Photos
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store
from homevideo.site.titles import Titles
from homevideo.site.understanding import Gather, beside, connect
from homevideo.site.words import import_words
from test_site_faces import _login, _people, site  # noqa: F401  (fixture)
from test_site_visibility import _jpeg


def _get(call, url):
    status, _, body = call(url)
    assert status == 200, (url, status, body)
    return json.loads(body)


def _setup(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben = _login(base, "ben")
    # Imogen is on a face of 13:1 (so on its People list), and in the tree as Gilbert's mother.
    assert ben(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    for other_name, action in (("Imogen", "parent"), ("Phoebe", "sibling")):
        assert ben(base + "/api/people/family", "POST",
                   {"name": "Gilbert", "action": action, "other": other_name})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Imogen"]
    return base, faces, found, ben


def test_a_hidden_person_is_left_out_of_everything_others_are_sent(site, tmp_path):
    base, faces, found, ben = _setup(site, tmp_path)
    walt = _login(base, "walt")
    assert _people(walt, base) == ["Gilbert", "Imogen"]  # until she is hidden
    assert walt(base + "/api/person-visibility", "POST",
                {"name": "Imogen", "level": "private"})[0] == 403  # admins only

    res = json.loads(ben(base + "/api/person-visibility", "POST",
                         {"name": "imogen", "level": "private"})[2])
    assert res["rule"] == {"level": "private", "logins": ["ben"]}

    lib_ = _get(walt, base + "/api/library")
    scene = next(s for s in lib_["scenes"] if s["id"] == "13:1")
    assert scene["people"] == ["Gilbert"] and "Imogen" not in scene["on_faces"]
    assert "Imogen" not in lib_["names"]
    people = _get(walt, base + "/api/people")
    assert [p["name"] for p in people["named"]] == ["Gilbert", "Phoebe"]
    assert walt(base + "/api/person?name=Imogen")[0] == 404
    assert _get(walt, base + "/api/person?name=Gilbert")["family"]["parents"] == []
    shown = _get(walt, base + "/api/scenes/13%3A1/faces")
    assert shown["stills"] == [[], []]  # her face isn't offered as "Who?" either
    assert "Imogen" not in shown["people"]
    tree = _get(walt, base + "/api/family")
    assert sorted(p["name"] for p in tree["people"]) == ["Gilbert", "Phoebe"]
    assert all(len(f["parents"]) + len(f["children"]) >= 2 for f in tree["families"])
    assert "Imogen" not in json.dumps(_get(walt, base + "/api/edits"))
    assert "Imogen" not in json.dumps(_get(walt, base + "/api/scenes/13%3A1/history"))

    # The admin who hid her still sees her, and that she is hidden.
    assert _people(ben, base) == ["Gilbert", "Imogen"]
    imogen = next(p for p in _get(ben, base + "/api/people")["named"] if p["name"] == "Imogen")
    assert imogen["visibility"] == {"level": "private", "logins": ["ben"]}
    assert _get(ben, base + "/api/person?name=Imogen")["visibility"]["level"] == "private"
    assert "Imogen" in [p["name"] for p in _get(ben, base + "/api/family")["people"]]


def test_editing_a_people_list_keeps_the_hidden_names_on_it(site, tmp_path):
    base, faces, found, ben = _setup(site, tmp_path)
    ben(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})
    walt = _login(base, "walt")
    # Walt was sent ["Gilbert"]; what he sends back never takes Imogen off.
    status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", "Walt"]})
    assert status == 200 and json.loads(body)["people"] == ["Gilbert", "Walt"]
    assert _people(ben, base) == ["Gilbert", "Imogen", "Walt"]
    walt(base + "/api/scenes/13%3A1", "PATCH", {"people": []})
    assert _people(ben, base) == ["Imogen"] and _people(walt, base) == []
    # "As the tape says" (people: null) is no way around it either: the tape names
    # Gilbert, and Imogen, who came from a face, stays where she was.
    status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH", {"people": None})
    assert status == 200 and json.loads(body)["people"] == ["Gilbert"]
    assert _people(ben, base) == ["Gilbert", "Imogen"] and _people(walt, base) == ["Gilbert"]
    # ...and she is still there through her face: taking the name off the face takes
    # her off the list, as for anyone a face put there.
    assert ben(base + f"/api/faces/{found}", "POST", {"name": None, "scene": "13:1"})[0] == 200
    assert _people(ben, base) == ["Gilbert"]


def test_chosen_logins_and_back_to_everyone(site, tmp_path):
    base, faces, found, ben = _setup(site, tmp_path)
    walt, viewer = _login(base, "walt"), _login(base, "viewer")
    res = json.loads(ben(base + "/api/person-visibility", "POST",
                         {"name": "Imogen", "level": "logins", "logins": ["walt"]})[2])
    assert res["rule"] == {"level": "logins", "logins": ["ben", "walt"]}
    assert _people(walt, base) == ["Gilbert", "Imogen"] and _people(viewer, base) == ["Gilbert"]
    assert viewer(base + "/api/person?name=Imogen")[0] == 404
    # Everyone again: no rule is kept.
    res = json.loads(ben(base + "/api/person-visibility", "POST",
                         {"name": "Imogen", "level": "family"})[2])
    assert res["rule"] is None
    assert _people(viewer, base) == ["Gilbert", "Imogen"]
    assert viewer(base + "/api/person?name=Imogen")[0] == 200
    # A rename keeps the rule (it is on the person, not the name).
    ben(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})
    assert ben(base + "/api/people/rename", "POST", {"name": "Imogen", "new": "Imogen Elder"})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Imogen Elder"] and _people(viewer, base) == ["Gilbert"]


SECRET = ("Zelda", "Quince", "Zeldie", "Marigold", "Hollis", "Zee")


# What is on every second of a video, for the search.
SEEN = [{"item": "scene:13:1", "kind": "seen", "segments": [
    {"at": t, "text": "They dance at a party."} for t in range(0, 600, 10)]}]


def _leaks(text):
    return [w for w in SECRET if w.lower() in text.lower()]


def test_no_answer_to_another_login_carries_any_of_a_hidden_persons_names(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt, viewer = _login(base, "ben"), _login(base, "walt"), _login(base, "viewer")
    # Zelda: a face on 13:1, a guess on 13:2's face, every kind of name, a place in the
    # tree between Gilbert and Phoebe, typed onto a People list by hand as well.
    assert ben(base + f"/api/faces/{found}", "POST", {"name": "Zelda Quince", "scene": "13:1"})[0] == 200
    assert ben(base + "/api/people/info", "POST", {
        "name": "Zelda Quince", "full_name": "Zelda Marigold Quince", "nickname": "Zeldie",
        "birth_name": "Zelda Hollis", "other_names": "Zee Quince", "born": "1931",
        "notes": "Zelda's notes"})[0] == 200
    for name, action, who in (("Gilbert", "parent", "Zelda Quince"), ("Zelda Quince", "parent", "Phoebe"),
                              ("Zelda Quince", "partner", "Bert")):
        assert ben(base + "/api/people/family", "POST",
                   {"name": name, "action": action, "other": who})[0] == 200
    assert ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Zelda Hollis", "Gilbert"]})[0] == 200
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Zelda Quince", "level": "private"})[0] == 200
    assert _leaks(ben(base + "/api/library")[2].decode()) != []  # (the admin still sees her)
    # ... and in the moments a search is answered with.
    import_words(Store(tmp_path / "site.db"), SEEN)
    together = "/api/moments?q=dancing&with=Zelda%20Quince&with=Gilbert"
    assert _leaks(ben(base + together)[2].decode()) != []
    assert "They dance" in walt(base + together)[2].decode()

    gets = ["/api/me", "/api/library", "/api/people", "/api/family", "/api/edits", "/api/items",
            "/api/questions", "/api/progress", "/api/photos", "/api/places?q=Zel",
            "/api/places?q=Quince", "/api/person?name=Gilbert", "/api/person?name=Phoebe",
            "/api/person?name=Bert", "/api/person?loose=1", "/api/scenes/13%3A1/faces",
            "/api/scenes/13%3A2/faces", "/api/scenes/13%3A1/history", "/api/scenes/13%3A2/history",
            "/api/label-marks", "/api/changes", "/api/visibility", "/api/reports",
            "/api/person/pictures?name=Gilbert", "/api/person/pictures?name=Phoebe", "/api/map",
            "/api/deleted", "/media/deleted/photo:1", "/api/admin/understanding",
            together, "/api/moments?q=dancing&with=Zeldie"]
    for call, who in ((walt, "walt"), (viewer, "viewer")):
        for path in gets:
            status, _, body = call(base + path)
            assert status in (200, 403, 404), (who, path, status)
            assert _leaks(body.decode()) == [], (who, path)
        for name in ("Zelda Quince", "Zeldie", "Zelda Hollis", "Zee Quince", "Zelda Marigold Quince"):
            for page in ("/api/person?name=", "/api/person/pictures?name="):
                status, _, body = call(base + page + name.replace(" ", "%20"))
                assert status == 404 and _leaks(body.decode()) == [], (who, page, name)

    # What an editor's own changes answer with.
    posts = [("/api/scenes/13%3A1", "PATCH", {"title": "Cake"}),
             ("/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert", "Walt"]}),
             (f"/api/faces/{other}", "POST", {"name": "Gilbert", "scene": "13:2"}),
             ("/api/people/info", "POST", {"name": "Gilbert", "born": "1955"}),
             ("/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": "Greta"}),
             ("/api/scenes/13%3A1/comments", "POST", {"text": "hello"}),
             ("/api/faces/undo", "POST", {"batch": "nope"}),
             ("/api/people/picture", "POST", {"name": "Gilbert", "face": None})]
    for path, method, body in posts:
        status, _, answer = walt(base + path, method, body)
        assert _leaks(answer.decode()) == [], (path, body, status)

    # Typing one of her names is refused wherever a name is taken: it would land on
    # her unseen (or, for another of her names, make a second person of her).
    def state():
        with faces.connect() as db:
            rows = [[tuple(r) for r in db.execute(q)] for q in (
                "SELECT id, name, merged_into FROM person ORDER BY id",
                "SELECT id, person_id FROM face ORDER BY id",
                "SELECT family_id, person_id, role FROM family_member ORDER BY 1, 2")]
        return rows, {s["id"]: s["people"] for s in _get(ben, base + "/api/library")["scenes"]}
    before = state()
    typed = [("/api/people/family", "POST", {"name": "Gilbert", "action": "parent", "other": "Zelda Quince"}),
             ("/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": "Greta",
                                             "with": "zelda  quince"}),
             ("/api/people/family", "POST", {"name": "Zelda Hollis", "action": "child", "other": "Greta"}),
             ("/api/people/info", "POST", {"name": "Zelda Quince", "born": "1930"}),
             ("/api/people/rename", "POST", {"name": "Gilbert", "new": "Zee Quince"}),
             ("/api/people/assign", "POST", {"ids": [other], "name": "Zelda Hollis"}),
             ("/api/faces/group", "POST", {"scene": "13:2", "name": "Zelda Marigold Quince", "ids": [other]}),
             (f"/api/faces/{other}", "POST", {"name": "ZELDA QUINCE", "scene": "13:2"}),
             ("/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert", "Zee Quince"]})]
    for path, method, body in typed:
        status, _, answer = walt(base + path, method, body)
        assert status == 400 and json.loads(answer) == {"error": "That name can't be used here."}, (path, body)
    assert state() == before
    # (The admin who hid her uses her names as before.)
    assert ben(base + "/api/people/info", "POST", {"name": "Zelda Quince", "born": "1930"})[0] == 200


def test_changes_by_number_cannot_reach_a_hidden_person(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    # Walt himself named her face and gave her a family, before she was hidden:
    # his page still holds the face's number and the Undo of each change.
    named = json.loads(walt(base + f"/api/faces/{found}", "POST",
                            {"name": "Zelda Quince", "scene": "13:1"})[2])
    linked = json.loads(walt(base + "/api/people/family", "POST",
                             {"name": "Gilbert", "action": "partner", "other": "Zelda Quince"})[2])
    info = json.loads(walt(base + "/api/people/info", "POST",
                           {"name": "Zelda Quince", "born": "1931"})[2])
    tree = _get(walt, base + "/api/family")
    couple = next(f["id"] for f in tree["families"] if len(f["parents"]) == 2)
    with faces.connect() as db:
        zelda = db.execute("SELECT id FROM person WHERE name = 'Zelda Quince'").fetchone()[0]
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Zelda Quince", "level": "private"})[0] == 200

    def stored():
        with faces.connect() as db:
            return ([tuple(r) for r in db.execute(
                         "SELECT id, person_id, locked, deleted_at IS NULL FROM face ORDER BY id")],
                    [tuple(r) for r in db.execute(
                        "SELECT family_id, person_id, removed_at IS NULL FROM family_member ORDER BY 1, 2")],
                    [tuple(r) for r in db.execute("SELECT id, kind FROM family ORDER BY id")],
                    _people(ben, base))
    before = stored()
    tries = [(f"/api/faces/{found}", {"scene": "13:1", "name": None}),
             (f"/api/faces/{found}", {"scene": "13:1", "name": "Gilbert"}),
             (f"/api/faces/{found}", {"scene": "13:1", "remove": True}),
             ("/api/faces/group", {"scene": "13:1", "name": "Gilbert", "ids": [found]}),
             ("/api/faces/group", {"scene": "13:2", "name": "Gilbert", "group": zelda}),
             ("/api/people/assign", {"ids": [found], "name": "Gilbert"}),
             ("/api/people/reject", {"ids": [found]}),
             ("/api/people/not-family", {"groups": [zelda], "on": True}),
             ("/api/faces/undo", {"batch": named["batch"], "scene": "13:1"}),
             ("/api/faces/undo", {"batch": linked["batch"]}),
             ("/api/faces/undo", {"batch": info["batch"]}),
             ("/api/people/family", {"name": "Gilbert", "action": "couple", "family": couple,
                                     "kind": "divorced"})]
    for path, body in tries:
        status, _, answer = walt(base + path, "POST", body)
        assert status in (404, 409), (path, body, status, answer)
        assert _leaks(answer.decode()) == [], (path, body)
    assert stored() == before
    assert walt(base + f"/api/person?group={zelda}")[0] == 404
    assert _leaks(walt(base + "/api/scenes/13%3A1/faces")[2].decode()) == []

    # Naming another face on her video leaves her on its People list (the list is
    # kept in step with every face, not with the ones this login is shown).
    still = _get(ben, base + "/api/scenes/13%3A1/faces")
    assert [f["name"] for f in still["stills"][1]] == ["Zelda Quince"]
    status, _, body = walt(base + "/api/scenes/13%3A1/faces", "POST",
                           {"still": 0, "box": [0.5, 0.5, 0.7, 0.8], "name": "Walt"})
    assert status == 200 and json.loads(body)["scene"]["people"] == ["Gilbert", "Walt"]
    assert _people(ben, base) == ["Gilbert", "Zelda Quince", "Walt"]
    # ... and so does the admin's own Undo of something else there.
    extra = json.loads(ben(base + "/api/scenes/13%3A1/faces", "POST",
                           {"still": 0, "box": [0.1, 0.5, 0.3, 0.8], "name": "Greta"})[2])
    assert walt(base + "/api/faces/undo", "POST", {"batch": extra["batch"]})[0] == 403
    assert ben(base + "/api/faces/undo", "POST", {"batch": extra["batch"], "scene": "13:1"})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Zelda Quince", "Walt"]


def test_a_rule_follows_the_person_through_a_merge(site, tmp_path):
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert ben(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    assert ben(base + f"/api/faces/{other}", "POST", {"name": "Imogen Elder", "scene": "13:2"})[0] == 200
    assert ben(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200
    assert _people(walt, base) == ["Gilbert"] and _people(walt, base, "13%3A2") == ["Imogen Elder"]
    # Imogen turns out to be Imogen Elder: the merged person is still kept from Walt.
    assert ben(base + "/api/people/rename", "POST", {"name": "Imogen", "new": "Imogen Elder"})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Imogen Elder"]
    assert _people(walt, base) == ["Gilbert"] and _people(walt, base, "13%3A2") == []
    assert walt(base + "/api/person?name=Imogen%20Elder")[0] == 404
    assert "Imogen" not in walt(base + "/api/people")[2].decode()
    imogen = next(p for p in _get(ben, base + "/api/people")["named"] if p["name"] == "Imogen Elder")
    assert imogen["visibility"]["level"] == "private"
    # Her page shows the rule in force too (it came with the person merged into her),
    # so the admin sees the real setting, and changing it answers with what holds now.
    assert _get(ben, base + "/api/person?name=Imogen%20Elder")["visibility"] == {
        "level": "private", "logins": ["ben"]}
    res = json.loads(ben(base + "/api/person-visibility", "POST",
                         {"name": "Imogen Elder", "level": "logins", "logins": ["viewer"]})[2])
    assert res["rule"] == {"level": "logins", "logins": ["ben", "viewer"]}
    assert _get(ben, base + "/api/person?name=Imogen%20Elder")["visibility"] == res["rule"]
    assert _people(walt, base) == ["Gilbert"]
    # "Everyone" on the merged person ends it, whichever of the two the rule was on.
    res = json.loads(ben(base + "/api/person-visibility", "POST",
                         {"name": "Imogen Elder", "level": "family"})[2])
    assert res["rule"] is None
    assert _people(walt, base) == ["Gilbert", "Imogen Elder"]
    assert not any(k.startswith("person:") for k in Store(tmp_path / "site.db").visibility())


def test_after_a_merge_every_rule_and_every_name_still_holds(site, tmp_path):
    """Both people had a rule and their own other names: the merged person is kept
    from a login either rule left out, under every name either of them went by."""
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt, viewer = _login(base, "ben"), _login(base, "walt"), _login(base, "viewer")
    assert ben(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    assert ben(base + f"/api/faces/{other}", "POST", {"name": "Imogen Elder", "scene": "13:2"})[0] == 200
    assert ben(base + "/api/people/info", "POST", {
        "name": "Imogen", "birth_name": "Imogen Vela", "full_name": "Imogen Estelle Vela",
        "other_names": "Nonna Vela"})[0] == 200
    assert ben(base + "/api/people/info", "POST", {
        "name": "Imogen Elder", "birth_name": "Imogen Hollis", "full_name": "Imogen Ann Elder",
        "other_names": "May Elder"})[0] == 200
    # (A People list can hold one of her other names, typed by hand.)
    assert ben(base + "/api/scenes/13%3A2", "PATCH",
               {"people": ["Imogen Elder", "Nonna Vela", "Gilbert"]})[0] == 200
    # Imogen is kept from Walt; Imogen Elder is for Ben and Walt (so not for the viewer).
    assert ben(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Imogen Elder", "level": "logins", "logins": ["walt"]})[0] == 200
    assert _people(walt, base, "13%3A2") == ["Imogen Elder", "Gilbert"]
    status, _, body = ben(base + "/api/people/rename", "POST", {"name": "Imogen", "new": "Imogen Elder"})
    assert status == 200
    merged = json.loads(body)

    words = ("Imogen", "Vela", "Nonna", "Hollis", "Estelle", "May Elder")
    for call, who in ((walt, "walt"), (viewer, "viewer")):
        assert _people(call, base) == ["Gilbert"] and _people(call, base, "13%3A2") == ["Gilbert"], who
        for path in ("/api/library", "/api/people", "/api/family", "/api/edits",
                     "/api/scenes/13%3A2/history"):
            body = call(base + path)[2].decode()
            assert [w for w in words if w in body] == [], (who, path)
    for name in ("Imogen Vela", "Nonna Vela", "Imogen Hollis", "Imogen Estelle Vela", "May Elder"):
        status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", name]})
        assert status == 400 and "can't be used" in body.decode(), name
        assert walt(base + "/api/person?name=" + name.replace(" ", "%20"))[0] == 404, name
    # The admin sees what the two rules come to, and one new setting replaces both.
    assert _get(ben, base + "/api/person?name=Imogen%20Elder")["visibility"] == {
        "level": "private", "logins": ["ben"]}
    imogen = next(p for p in _get(ben, base + "/api/people")["named"] if p["name"] == "Imogen Elder")
    assert imogen["visibility"] == {"level": "private", "logins": ["ben"]}
    res = json.loads(ben(base + "/api/person-visibility", "POST",
                         {"name": "Imogen Elder", "level": "logins", "logins": ["walt"]})[2])
    assert res["rule"] == {"level": "logins", "logins": ["ben", "walt"]}
    assert _people(walt, base, "13%3A2") == ["Imogen Elder", "Nonna Vela", "Gilbert"]
    assert _people(viewer, base, "13%3A2") == ["Gilbert"]
    # (It is on both of them, so taking the merge back hides neither less.)
    rules = [r for k, r in Store(tmp_path / "site.db").visibility().items() if k.startswith("person:")]
    assert len(rules) == 2 and all(r["logins"] == ["ben", "walt"] for r in rules)
    assert ben(base + "/api/faces/undo", "POST", {"batch": merged["batch"]})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Imogen"] and _people(walt, base) == ["Gilbert", "Imogen"]
    assert _people(viewer, base) == ["Gilbert"] and viewer(base + "/api/person?name=Imogen")[0] == 404


def test_a_name_she_went_by_before_is_still_hers(site, tmp_path):
    """A rename, or a changed birth name, leaves the earlier name in what was written
    before (a video's history, a People list typed by hand): it stays hidden."""
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert ben(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    assert ben(base + "/api/people/info", "POST",
               {"name": "Imogen", "birth_name": "Imogen Velat"})[0] == 200
    assert ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Imogen Velat", "Gilbert"]})[0] == 200
    assert ben(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200
    # She gets her full name, and the birth name's spelling is put right.
    assert ben(base + "/api/people/rename", "POST", {"name": "Imogen", "new": "Imogen Elder"})[0] == 200
    assert ben(base + "/api/people/info", "POST",
               {"name": "Imogen Elder", "birth_name": "Imogen Vela"})[0] == 200
    assert _people(ben, base) == ["Gilbert", "Imogen Elder"]
    assert "Imogen" in ben(base + "/api/scenes/13%3A1/history")[2].decode()
    for path in ("/api/library", "/api/edits", "/api/people", "/api/scenes/13%3A1/history",
                 "/api/scenes/13%3A2/history"):
        body = walt(base + path)[2].decode()
        assert "Imogen" not in body and "Vela" not in body, path
    assert _people(walt, base) == ["Gilbert"] and _people(walt, base, "13%3A2") == ["Gilbert"]
    for name in ("Imogen", "Imogen Velat", "Imogen Vela", "Imogen Elder"):
        status, _, body = walt(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert", name]})
        assert status == 400 and "can't be used" in body.decode(), name
    # A name that is somebody else's now is theirs: Walt may name another Imogen.
    assert ben(base + f"/api/faces/{other}", "POST", {"name": "Imogen", "scene": "13:2"})[0] == 200
    assert "Imogen" in _people(walt, base, "13%3A2")


def test_a_document_keeps_a_hidden_person_when_another_admin_edits_it(lib, tmp_path):  # noqa: F811
    """An admin can be left out of a person as well ("Only me"): the People list of a
    document they edit keeps that person, like a video's. (A site with documents and
    search nicknames, which the shared fixture has none of.)"""
    store = Store(tmp_path / "site.db")
    for login in ("ben", "tabitha"):
        store.set_user(login, login.title(), "testpassword")
        store.update_user(login, is_admin=True)
    faces = FaceStore(tmp_path / "faces.db")
    doc = tmp_path / "docs" / "Letter.pdf"
    doc.parent.mkdir()
    doc.write_bytes(b"%PDF-1.4 a")
    item = store.add_item("document", "Letter", [{"path": str(doc), "mime": "application/pdf",
                                                  "bytes": 10, "sha256": "abc"}], "ben",
                          people=["Gilbert", "Imogen"])
    app = App(lib, store, faces=faces, items=Items(store, [doc.parent], tmp_path / "cache"),
              aliases={"Nonna": "Imogen", "Pop": "Gilbert", "Imogen": "Imogen Vesper"})
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        ben, tabitha = _login(base, "ben"), _login(base, "tabitha")
        assert ben(base + "/api/visibility", "POST",
                   {"items": [f"doc:{item}"], "level": "family"})[0] == 200
        assert ben(base + "/api/people/info", "POST", {"name": "Imogen", "born": "1916"})[0] == 200
        assert ben(base + "/api/person-visibility", "POST",
                   {"name": "Imogen", "level": "private"})[0] == 200
        row = lambda call: next(i for i in _get(call, base + "/api/items")["items"]  # noqa: E731
                                if i["id"] == item)
        assert row(tabitha)["people"] == ["Gilbert"] and row(ben)["people"] == ["Gilbert", "Imogen"]
        status, _, body = tabitha(base + f"/api/items/{item}", "PATCH", {"people": ["Walt", "Gilbert"]})
        assert status == 200 and json.loads(body)["item"]["people"] == ["Walt", "Gilbert"]
        assert row(ben)["people"] == ["Walt", "Imogen", "Gilbert"]
        # The search's nicknames (serve --aliases) that are hers, or stand for her, stay home too.
        assert _get(tabitha, base + "/api/library")["aliases"] == {"Pop": "Gilbert"}
        assert len(_get(ben, base + "/api/library")["aliases"]) == 3
        assert tabitha(base + f"/api/items/{item}", "PATCH", {"people": []})[0] == 200
        assert row(ben)["people"] == ["Imogen"] and row(tabitha)["people"] == []
    finally:
        httpd.shutdown()


def test_an_admin_left_out_is_sent_nothing_of_the_person_either(lib, tmp_path):  # noqa: F811
    """What only admins are sent (the photo review, the sharing list, the logins)
    leaves the person out too, for an admin the person is kept from. On a site with
    everything a site can have: faces, photos, documents, search nicknames."""
    store = Store(tmp_path / "site.db")
    for login in ("ben", "tabitha", "walt"):
        store.set_user(login, login.title(), "testpassword")
        store.update_user(login, is_admin=login != "walt")
    faces = FaceStore(tmp_path / "faces.db")
    root = tmp_path / "nas" / "icloud"
    pics = {}
    for name in ("both.jpg", "gilbert.jpg"):
        _jpeg(root / "2019" / name)
        pics[name] = str(root / "2019" / name)
    with faces.connect(write=True) as db:
        for n, path in enumerate(pics.values()):
            faces.media_id(db, path, kind="image", library="iCloud originals (NAS)",
                           taken_at=f"2019-0{n + 1}-01T10:00:00", width=64, height=48)
    for pic, name, box in (("both.jpg", "Josephine Quince", (0.2, 0.2, 0.4, 0.5)),
                           ("both.jpg", "Gilbert", (0.6, 0.2, 0.8, 0.5)),
                           ("gilbert.jpg", "Gilbert", (0.2, 0.2, 0.4, 0.5))):
        faces.add_face(pics[pic], box, "importer", name=name, drawn=False, source="apple", lock=True)
    # A video from a phone, with both of them in it (kept with the photos).
    clip = root / "2019" / "IMG_7.MOV"
    clip.write_bytes(b"a video")
    with faces.connect(write=True) as db:
        faces.media_id(db, str(clip), kind="video", library="iCloud originals (NAS)",
                       taken_at="2019-03-01T10:00:00", width=64, height=48)
    pics["IMG_7.MOV"] = str(clip)
    for name, box in (("Josephine Quince", (0.2, 0.2, 0.4, 0.5)), ("Gilbert", (0.6, 0.2, 0.8, 0.5))):
        faces.add_face(str(clip), box, "importer", name=name, frame_ms=1000, drawn=False,
                       source="apple", lock=True)
    with faces.connect() as db:
        ids = [faces.media_id(db, path, create=False) for path in pics.values()]
    doc = tmp_path / "docs" / "Letter.pdf"
    doc.parent.mkdir()
    doc.write_bytes(b"%PDF-1.4 a")
    item = store.add_item("document", "Letter", [{"path": str(doc), "mime": "application/pdf",
                                                  "bytes": 10, "sha256": "abc"}], "ben",
                          people=["Gilbert", "Josephine Quince"])
    # Suggested titles (serve --titles) that name her, by her number or her name.
    with faces.connect() as db:
        her = db.execute("SELECT id FROM person WHERE name = 'Josephine Quince'").fetchone()[0]
    (tmp_path / "titles.json").write_text(json.dumps({
        "scenes": {"13:1": {"title": "Josephine Quince's cake", "people": [her]}},
        "photos": {str(ids[0]): {"title": "Josephine and Gilbert", "people": [her]},
                   str(ids[-1]): {"title": "Josephine dancing", "family_title": "Jojo dancing",
                                  "people": ["Josephine Quince"]}}}))
    app = App(lib, store, faces=faces, faces_root=Path("/mac/out"),
              photos=Photos(faces, [root], tmp_path / "cache"),
              items=Items(store, [doc.parent], tmp_path / "icache"),
              aliases={"Jojo": "Josephine Quince", "Pop": "Gilbert"},
              titles=Titles(tmp_path / "titles.json"))
    still = app.still_paths(lib.get("13:1"))[1]
    found, _ = faces.add_face(still, (0.1, 0.1, 0.3, 0.4), "importer", drawn=False,
                              source="detected", lock=False)
    # What was said in the phone's video and told of a tape's names her too.
    (tmp_path / "text").mkdir()
    (tmp_path / "text" / "a.json").write_text(json.dumps({
        "transcription": [{"offsets": {"from": 0, "to": 2000}, "text": "Josephine, look at the cake"}],
        "homevideo": {"item": f"photo:{ids[-1]}", "seconds": 5, "model": "Jojo"}}))
    gathered = Gather(beside(store.path), photos=set(ids),
                      scenes={"13:1": {**lib.get("13:1"), "description": "Josephine Quince and a cake", "blank": False}})
    with connect(gathered.path, write=True) as db:
        gathered.speech(db, tmp_path)
        gathered.tapes_told(db)
        gathered.finish(db)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        ben, tabitha, walt = (_login(base, n) for n in ("ben", "tabitha", "walt"))
        keys = [f"photo:{i}" for i in ids] + [f"doc:{item}"]
        for path, body in (
                (f"/api/faces/{found}", {"name": "Josephine Quince", "scene": "13:1"}),
                ("/api/people/info", {"name": "Josephine Quince", "birth_name": "Josephine Hollis"}),
                ("/api/people/family", {"name": "Gilbert", "action": "parent", "other": "Josephine Quince"}),
                ("/api/photo-people", {"name": "Josephine Quince", "on": True}),
                ("/api/photo-people", {"name": "Gilbert", "on": True}),
                ("/api/photo-settings", {"family": True}),
                ("/api/visibility", {"items": keys, "level": "family"}),
                ("/api/person-visibility", {"name": "Josephine Quince", "level": "private"})):
            assert ben(base + path, "POST", body)[0] == 200, path
        words = ("Josephine", "Quince", "Hollis", "Jojo")
        leaks = lambda body: [w for w in words if w.lower() in body.decode().lower()]  # noqa: E731
        assert leaks(ben(base + "/api/photos")[2]) and leaks(ben(base + "/api/library")[2])
        assert leaks(ben(base + "/api/changes")[2])
        assert "Josephine dancing" in ben(base + "/api/items")[2].decode()
        import_words(store, SEEN)
        together = "/api/moments?q=dancing&with=Josephine%20Quince&with=Gilbert"
        assert leaks(ben(base + together)[2])
        assert all("They dance" in call(base + together)[2].decode() for call in (tabitha, walt))

        gets = ["/api/me", "/api/library", "/api/items", "/api/edits", "/api/people", "/api/family",
                "/api/photos", "/api/photos?show=all", "/api/photos?show=review",
                "/api/photos?show=shared", "/api/photos?show=private", "/api/photos?person=Gilbert",
                "/api/visibility", "/api/admin/users", "/api/questions", "/api/progress",
                "/api/recipes", "/api/media", "/api/places?q=Jos", "/api/person?name=Gilbert",
                "/api/person?loose=1", "/api/scenes/13%3A1/faces", "/api/scenes/13%3A1/history",
                "/api/changes", "/api/changes?login=ben", "/api/reports", "/api/collections",
                "/api/search?q=cake&q=beach", "/api/map", "/api/admin/understanding",
                together, "/api/moments?q=dancing&with=Jojo",
                *(f"/api/photo/{i}" for i in ids), f"/api/photo/{ids[-1]}/clip",
                f"/api/photo/{ids[-1]}/clip?plays=mov,hevc,big"]
        posts = [("/api/photo-people", {"name": "Gilbert", "on": True}),
                 ("/api/photo-settings", {"family": True}),
                 ("/api/visibility", {"items": keys, "level": "family"}),
                 (f"/api/photo/{ids[0]}/faces", {"box": [0.1, 0.6, 0.3, 0.9], "name": "Walt"}),
                 (f"/api/photo/{ids[-1]}/faces", {"box": [0.1, 0.6, 0.3, 0.9], "name": "Walt"}),
                 ("/api/scenes/13%3A1", {"title": "Cake"}),
                 ("/api/people/info", {"name": "Gilbert", "born": "1936"})]
        for call, who in ((tabitha, "tabitha"), (walt, "walt")):
            for path in gets:
                status, _, body = call(base + path)
                assert status in (200, 403, 404), (who, path, status)
                assert leaks(body) == [], (who, path)
            for path, body in posts:
                method = "PATCH" if path.startswith("/api/scenes/") and path.count("/") == 3 else "POST"
                status, _, answer = call(base + path, method, body)
                assert status in (200, 400, 403, 404), (who, path, status)
                assert leaks(answer) == [], (who, path)
        # (Tabitha is an admin: she was sent the admin's lists, only without the person.)
        assert _get(tabitha, base + "/api/photos")["share_people"] == ["Gilbert"]
        assert _get(ben, base + "/api/photos")["share_people"] == ["Gilbert", "Josephine Quince"]

        # What was read is only counted, and that it was is no secret.
        read = {r["reader"]: r["kinds"] for r in _get(tabitha, base + "/api/admin/understanding")["readers"]}
        assert read["speech"]["clip"]["read"] == 1 and "document" in read["described"]

        # Who may see a person is set by name, where a left-out login cannot name them:
        # the route for items takes no person, by her number either, and the list of
        # rules Tabitha is sent has none of hers.
        with faces.connect() as db:
            josephine = db.execute("SELECT id FROM person WHERE name = 'Josephine Quince'").fetchone()[0]
        assert f"person:{josephine}" in _get(ben, base + "/api/visibility")["rules"]
        assert not any(k.startswith("person:") for k in _get(tabitha, base + "/api/visibility")["rules"])
        for call in (tabitha, ben):
            for level in ("family", None, "logins"):
                status, _, answer = call(base + "/api/visibility", "POST", {
                    "items": [f"person:{josephine}"], "level": level, "logins": ["tabitha"]})
                assert status == 404 and leaks(answer) == [], (level, status, answer)
        # (... nor beside an item she may change: nothing of the request is done.)
        status, _, answer = tabitha(base + "/api/visibility", "POST", {
            "items": [keys[0], f"person:{josephine}"], "level": "private"})
        assert status == 404 and _get(ben, base + "/api/photos?show=private")["photos"] == []
        assert store.visibility()[f"person:{josephine}"]["level"] == "private"
        assert leaks(tabitha(base + "/api/people")[2]) == []
        assert leaks(walt(base + "/api/library")[2]) == []
    finally:
        httpd.shutdown()


def test_her_name_in_another_spelling_is_still_her_name(site, tmp_path):
    """The faces database also takes full-width letters and an accent typed as two
    marks for the same name, so the refusal reads names the way it does."""
    base, faces, found, ben = _setup(site, tmp_path)
    other = site[3]
    walt = _login(base, "walt")
    assert ben(base + "/api/people/info", "POST",
               {"name": "Imogen", "full_name": "Imogen Jos\u00e9e Ellsworth"})[0] == 200
    assert ben(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200

    def state():
        with faces.connect() as db:
            return ([tuple(r) for r in db.execute("SELECT id, name, merged_into FROM person ORDER BY id")],
                    [tuple(r) for r in db.execute("SELECT id, person_id FROM face ORDER BY id")],
                    {s["id"]: s["people"] for s in _get(ben, base + "/api/library")["scenes"]})
    before = state()
    wide = "\uff29\uff4d\uff4f\uff47\uff45\uff4e"  # Ｉｍｏｇｅｎ
    for name in (wide, wide.upper(), "Imogen Jose\u0301e Ellsworth", "\u2110mogen",
                 "IMOGEN JOSE\u0301E  ELLSWORTH"):
        for path, method, body in (
                (f"/api/faces/{other}", "POST", {"name": name, "scene": "13:2"}),
                ("/api/people/assign", "POST", {"ids": [other], "name": name}),
                ("/api/people/info", "POST", {"name": name, "born": "1930"}),
                ("/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": name}),
                ("/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert", name]})):
            status, _, answer = walt(base + path, method, body)
            assert status == 400 and "can't be used" in answer.decode(), (name, path, status, answer)
        assert walt(base + "/api/person?name=" + quote(name))[0] == 404, name
    assert state() == before
    # A list that already says her in such a spelling is sent without it as well.
    assert ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert", wide]})[0] == 200
    shown = {s["id"]: s["people"] for s in _get(walt, base + "/api/library")["scenes"]}
    assert shown["13:2"] == ["Gilbert"] and _people(walt, base) == ["Gilbert"]


def test_the_name_that_is_checked_is_the_name_that_is_used(site, tmp_path):
    """No handler cuts a name short or turns something else into one after the
    check: a name is text of at most 80 letters, for every login."""
    base, faces, found, ben = _setup(site, tmp_path)
    other = site[3]
    walt = _login(base, "walt")
    long = ("Zelda Marigold Hollis Quince of the " + "very " * 20)[:80].strip().ljust(80, "x")
    assert len(long) == 80
    assert ben(base + f"/api/faces/{other}", "POST", {"name": long, "scene": "13:2"})[0] == 200
    assert ben(base + "/api/person-visibility", "POST", {"name": long, "level": "private"})[0] == 200

    def state():
        with faces.connect() as db:
            return ([tuple(r) for r in db.execute("SELECT id, name, merged_into FROM person ORDER BY id")],
                    [tuple(r) for r in db.execute("SELECT id, person_id FROM face ORDER BY id")],
                    {s["id"]: s["people"] for s in _get(ben, base + "/api/library")["scenes"]})
    before = state()
    for name in (long + " and more", "  " + long + "x", long, 80, True, [long], {"name": "Gilbert"}):
        for path, method, body in (
                (f"/api/faces/{found}", "POST", {"name": name, "scene": "13:1"}),
                ("/api/people/assign", "POST", {"ids": [found], "name": name}),
                ("/api/faces/group", "POST", {"scene": "13:1", "name": name, "ids": [found]}),
                ("/api/people/info", "POST", {"name": name, "born": "1930"}),
                ("/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": name}),
                ("/api/people/family", "POST", {"name": "Gilbert", "action": "child", "other": "Greta",
                                                "with": name})):
            status, _, answer = walt(base + path, method, body)
            assert status == 400 and "Zelda" not in answer.decode(), (name, path, status, answer)
            if name != long:  # (the same answer whoever asks, hidden people or none)
                assert ben(base + path, method, body)[:1] == (400,), (name, path)
    for people in (["Gilbert", long + "y"], "Gilbert", ["Gilbert", 7]):
        assert walt(base + "/api/scenes/13%3A2", "PATCH", {"people": people})[0] == 400, people
    assert state() == before
    # A name of 80 letters is still a name, and a password is not one.
    assert ben(base + "/api/people/info", "POST", {"name": long, "born": "1930"})[0] == 200
    assert walt(base + "/api/password", "POST",
                {"current": "testpassword", "new": long + " and then some"})[0] == 200


def test_a_rename_of_typed_names_cannot_be_taken_back_onto_a_hidden_person(site, tmp_path):
    """A rename of a name only typed into People lists leaves no row in the faces
    database: its Undo is kept by the site, and is out of reach as well once either
    of its names is a person the asker may not see."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    for login in ("ben", "walt"):
        store.update_user(login, is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    people = lambda call: {s["id"]: s["people"]  # noqa: E731
                           for s in _get(call, base + "/api/library")["scenes"]}
    assert ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert", "Aunt Zee", "Old Tom"]})[0] == 200
    batches = []
    for old, new in (("Aunt Zee", "Zelda Quince"), ("Old Tom", "Tom Reed")):
        status, _, body = walt(base + "/api/people/rename", "POST", {"name": old, "new": new})
        assert status == 200, body
        batches.append(json.loads(body)["batch"])
    assert people(ben)["13:2"] == ["Gilbert", "Zelda Quince", "Tom Reed"]
    # Ben keeps Zelda Quince (the new name) and Old Tom (the name from before) from Walt.
    for name in ("Zelda Quince", "Old Tom"):
        assert ben(base + "/api/person-visibility", "POST", {"name": name, "level": "private"})[0] == 200
    assert people(walt)["13:2"] == ["Gilbert"]  # (Tom Reed is Old Tom: one person)
    for batch in batches:
        status, _, answer = walt(base + "/api/faces/undo", "POST", {"batch": batch, "scene": "13:2"})
        assert status == 404 and _leaks(answer.decode()) == [], (status, answer)
        assert b"Old Tom" not in answer and b"Aunt Zee" not in answer
    assert people(ben)["13:2"] == ["Gilbert", "Zelda Quince", "Tom Reed"]
    assert people(walt)["13:2"] == ["Gilbert"]
    # (Ben may see both: the Undo is still his to use.)
    assert ben(base + "/api/faces/undo", "POST", {"batch": batches[1], "scene": "13:2"})[0] == 200
    assert people(ben)["13:2"] == ["Gilbert", "Zelda Quince", "Old Tom"]


def test_a_typed_name_from_before_a_rename_is_still_hers(site, tmp_path):
    """Someone only typed into People lists has no row in the faces database, so a
    rename of her leaves no history there. The site keeps it (site.db
    ``name_changes``): the name from before and the name since are one person's."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    for login in ("ben", "walt"):
        store.update_user(login, is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    people = lambda call: {s["id"]: s["people"]  # noqa: E731
                           for s in _get(call, base + "/api/library")["scenes"]}
    history = lambda call: call(base + "/api/scenes/13%3A2/history")[2].decode()  # noqa: E731
    assert ben(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert", "Aunt Zee", "Old Tom"]})[0] == 200
    for old, new in (("Aunt Zee", "Zelda Quince"), ("Old Tom", "Tom Reed")):
        assert ben(base + "/api/people/rename", "POST", {"name": old, "new": new})[0] == 200
    # (In the site's database, so a restart keeps it.)
    assert sorted(Store(tmp_path / "site.db").name_changes()) == [
        ("Aunt Zee", "Zelda Quince"), ("Old Tom", "Tom Reed")]
    assert "Aunt Zee" in history(walt) and "Zelda Quince" in history(walt)
    # Ben keeps Zelda Quince from Walt: what was written when she was Aunt Zee goes too.
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Zelda Quince", "level": "private"})[0] == 200
    assert people(walt)["13:2"] == ["Gilbert", "Tom Reed"]
    for url in ("/api/library", "/api/scenes/13%3A2/history", "/api/people"):
        text = walt(base + url)[2].decode()
        assert "Aunt Zee" not in text and "Zelda" not in text, url
    assert "Aunt Zee" in history(ben) and "Zelda Quince" in history(ben)
    for name in ("Aunt Zee", "aunt  zee"):
        assert walt(base + "/api/person?name=" + quote(name))[0] == 404
        status, _, body = walt(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Gilbert", name]})
        assert status == 400 and b"can't be used here" in body
    # The other way round: Ben hides "Old Tom", and Tom Reed (his name since) goes.
    assert ben(base + "/api/person-visibility", "POST", {"name": "Old Tom", "level": "private"})[0] == 200
    assert people(walt)["13:2"] == ["Gilbert"]
    assert "Tom" not in history(walt)
    assert people(ben)["13:2"] == ["Gilbert", "Zelda Quince", "Tom Reed"]
    # A name that is somebody else's own now is left to that person.
    assert ben(base + f"/api/faces/{found}", "POST", {"name": "Aunt Zee", "scene": "13:1"})[0] == 200
    assert "Aunt Zee" in people(walt)["13:1"]
    assert "Zelda" not in history(walt)


def test_names_joined_by_renames_kept_elsewhere(tmp_path):
    faces = FaceStore(tmp_path / "faces.db")
    with faces.connect() as db:
        zelda = faces.person_id(db, "Zelda Quince", "ben")
        faces.person_id(db, "Bea", "ben")
    renames = [("Aunt Zee", "Zelda"), ("Zelda", "Zelda Quince"), ("Bea", "Zelda"),
               ("Carl", "Greta"), ("Zelda Quince", "Mrs Quince")]
    assert faces.names_of({zelda}) == {"Zelda Quince"}
    # Through any number of renames, either way; "Bea" is another person's own name.
    assert faces.names_of({zelda}, renames) == {"Zelda Quince", "Zelda", "Aunt Zee", "Mrs Quince"}



def test_a_hidden_persons_name_cannot_be_typed_into_someone_elses_details(site, tmp_path):
    """The names among a person's details (full name, its parts, maiden name,
    nickname, other names) are typed in like any other name."""
    base, faces, found, ben = _setup(site, tmp_path)
    walt = _login(base, "walt")
    info = lambda **fields: {"name": "Gilbert", **fields}  # noqa: E731
    assert ben(base + "/api/people/info", "POST", {"name": "Imogen", "birth_name": "Imogen Vesper"})[0] == 200
    assert walt(base + "/api/people/info", "POST", info(nickname="Gil", other_names="Dot"))[0] == 200
    assert ben(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200
    with faces.connect() as db:
        gilbert = faces.person_id(db, "Gilbert", "", create=False)
    before = faces.person_info(gilbert)
    for fields in ({"full_name": "Imogen"}, {"birth_name": "imogen  vesper"}, {"nickname": "IMOGEN"},
                   {"other_names": "Dot; Imogen"}, {"other_names": ["Dot", "Imogen Vesper"]},
                   {"given_name": "Imogen", "surname": "Vesper"},
                   {"given_name": "Imogen", "middle_name": "", "surname": ""},
                   {"born": "1950", "nickname": "Imogen"}):
        status, _, body = walt(base + "/api/people/info", "POST", info(**fields))
        assert status == 400 and b"can't be used here" in body, (fields, status, body)
        assert faces.person_info(gilbert) == before, fields
    # Other names are fine, and so is everything else on the form.
    assert walt(base + "/api/people/info", "POST",
                info(other_names="Dot; Rollo", born="1950", given_name="Gilbert", surname="Calloway"))[0] == 200
    assert faces.person_info(gilbert)["other_names"] == "Dot; Rollo"
    assert faces.person_info(gilbert)["full_name"] == "Gilbert Calloway"
    # Ben, who may see her, can write her name there. The form sends every box
    # each time, so a name already there is not Walt's typing: he can still save.
    assert ben(base + "/api/people/info", "POST", info(other_names="Dot; Rollo; Imogen Vesper"))[0] == 200
    assert walt(base + "/api/people/info", "POST",
                info(other_names="Dot; Rollo; Imogen Vesper; Ada", died="2001"))[0] == 200
    assert faces.person_info(gilbert)["other_names"] == "Dot; Rollo; Imogen Vesper; Ada"
    assert walt(base + "/api/people/info", "POST",
                info(other_names="Dot; Rollo; Imogen Vesper; Ada; Imogen"))[0] == 400
