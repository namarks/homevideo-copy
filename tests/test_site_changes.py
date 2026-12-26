"""Recent changes (who changed what, with Undo) and "Report a problem"."""
from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

from test_site import lib  # noqa: F401  (fixture)
from test_site_faces import _login, site  # noqa: F401  (fixture)
from test_site_visibility import _jpeg

from homevideo.faces.store import FaceStore
from homevideo.site.photos import Photos
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store


def _changes(call, base, query=""):
    status, _, body = call(base + "/api/changes" + query)
    assert status == 200
    return json.loads(body)


def test_recent_changes_list_what_each_login_did_and_undo_it(site, tmp_path):  # noqa: F811
    base, faces, found, other = site
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt, viewer = _login(base, "ben"), _login(base, "walt"), _login(base, "viewer")
    # Walt names a face, edits a video's details, and adds to the tree.
    assert walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    assert walt(base + "/api/scenes/13%3A2", "PATCH",
                {"title": "Sledding", "date": "1994-01-17"})[0] == 200
    assert walt(base + "/api/people/family", "POST",
                {"name": "Imogen", "action": "child", "other": "Greta"})[0] == 200
    # Ben renames someone.
    assert ben(base + "/api/people/rename", "POST", {"name": "Imogen", "new": "Imogen Elder"})[0] == 200

    mine = _changes(walt, base)
    assert "logins" not in mine and {c["user"] for c in mine["changes"]} == {"walt"}
    said = [c["what"] for c in mine["changes"]]
    assert said == ["Changed the family tree: Imogen Elder and Greta",
                    "Changed the title and date of “Sledding”",
                    "Named 1 face Imogen Elder"]  # (the name she goes by now)
    named = mine["changes"][2]
    assert named["scene"] == "13:1" and named["person"] == "Imogen Elder" and named["by"] == "Walt"
    assert mine["changes"][0]["tree"] == "Imogen Elder"
    # (Naming a face also put her on the video's People: that is not a second change.)

    everyone = _changes(ben, base)
    assert [u["username"] for u in everyone["logins"]] == ["ben", "viewer", "walt"]
    assert everyone["changes"][0]["what"] == "Renamed Imogen to Imogen Elder"
    assert len(everyone["changes"]) == 4
    assert [c["user"] for c in _changes(ben, base, "?login=walt")["changes"]] == ["walt"] * 3
    assert len(_changes(ben, base, "?limit=2")["changes"]) == 2
    assert _changes(ben, base, "?limit=2")["more"] is True
    older = _changes(ben, base, f"?before={everyone['changes'][1]['at']}")["changes"]
    assert [c["what"] for c in older] == said[1:]
    # A view-only login has no changes page; Walt cannot ask for Ben's.
    assert viewer(base + "/api/changes")[0] == 403
    assert {c["user"] for c in _changes(walt, base, "?login=ben")["changes"]} == {"walt"}

    # Undo the video edit: the title and date go back to the catalog's.
    edit = mine["changes"][1]
    assert edit["undo"] == {"edits": edit["undo"]["edits"]} and len(edit["undo"]["edits"]) >= 2
    before = json.loads(walt(base + "/api/library")[2])
    assert next(s for s in before["scenes"] if s["id"] == "13:2")["title"] == "Sledding"
    # ... but not by another editor who isn't an admin, and not with made-up ids.
    assert viewer(base + "/api/changes/undo", "POST", edit["undo"])[0] == 403
    assert walt(base + "/api/changes/undo", "POST", {"edits": [99999]})[0] == 409
    status, _, body = walt(base + "/api/changes/undo", "POST", edit["undo"])
    assert status == 200
    back = json.loads(body)["scenes"][0]
    assert back["id"] == "13:2" and back["title"] != "Sledding"
    after = _changes(walt, base)["changes"]
    assert len(after) == 3 and after[1]["undone"] is True and after[1]["undo"] is None
    assert walt(base + "/api/changes/undo", "POST", edit["undo"])[0] == 409  # once only

    # A field changed again since: that one first.
    assert walt(base + "/api/scenes/13%3A2", "PATCH", {"title": "One"})[0] == 200
    first = _changes(walt, base)["changes"][0]
    store = Store(tmp_path / "site.db")
    with store._db() as db:  # two minutes later, a second change
        db.execute("UPDATE edits SET created_at = created_at - 300 WHERE id = ?",
                   (first["undo"]["edits"][0],))
    assert walt(base + "/api/scenes/13%3A2", "PATCH", {"title": "Two"})[0] == 200
    listed = _changes(walt, base)["changes"]
    two = listed[0]
    one = next(c for c in listed[1:] if c["undo"] and "edits" in c["undo"])
    assert two["what"] == "Changed the title of \u201cTwo\u201d" and one["at"] < two["at"] - 200
    status, _, body = walt(base + "/api/changes/undo", "POST", one["undo"])
    assert status == 409 and "changed again" in json.loads(body)["error"]
    # An admin may undo someone else's; then the older one can go too.
    assert ben(base + "/api/changes/undo", "POST", two["undo"])[0] == 200
    assert ben(base + "/api/changes/undo", "POST", one["undo"])[0] == 200
    titles = json.loads(walt(base + "/api/library")[2])
    assert next(s for s in titles["scenes"] if s["id"] == "13:2")["title"] == back["title"]

    # The face change is undone through the usual face Undo, and then says so.
    assert walt(base + "/api/faces/undo", "POST", {"batch": named["undo"]["batch"], "scene": "13:1"})[0] in (200, 409)


def test_changes_about_hidden_people_and_videos_stay_out(site, tmp_path):  # noqa: F811
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    store.update_user("ben", is_admin=True)
    store.update_user("walt", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    assert walt(base + "/api/scenes/13%3A2", "PATCH", {"title": "Sledding"})[0] == 200
    assert len(_changes(ben, base)["changes"]) == 2
    # Walt keeps Imogen, and the sledding video, to himself.
    assert walt(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200
    assert walt(base + "/api/visibility", "POST", {"items": ["scene:13:2"], "level": "private"})[0] == 200
    assert _changes(ben, base)["changes"] == []
    assert len(_changes(walt, base)["changes"]) == 2
    # Nor can Ben take the sledding title back by its number: to him it is no edit.
    title = store._db().execute("SELECT id FROM edits WHERE field = 'title'").fetchone()[0]
    unknown = ben(base + "/api/changes/undo", "POST", {"edits": [99999]})
    answer = ben(base + "/api/changes/undo", "POST", {"edits": [title]})
    assert (answer[0], answer[2]) == (unknown[0], unknown[2]) and answer[0] == 409
    assert store.scene_edits("13:2")["title"] == "Sledding"


def test_an_edit_about_a_hidden_person_is_neither_listed_nor_undone(site, tmp_path):  # noqa: F811
    """A change to a People list that put on (or took off) someone the asker may
    not see: not in their Recent changes, and its number takes nothing back."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    for login in ("ben", "walt"):
        store.update_user(login, is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    people = lambda call: {s["id"]: s["people"]  # noqa: E731
                           for s in json.loads(call(base + "/api/library")[2])["scenes"]}
    before = people(ben)
    # Walt puts Zelda on two videos, and gives one of them a title in the same go.
    assert walt(base + "/api/scenes/13%3A1", "PATCH",
                {"people": before["13:1"] + ["Zelda Quince"]})[0] == 200
    assert walt(base + "/api/scenes/13%3A2", "PATCH",
                {"title": "Sledding", "people": before["13:2"] + ["Zelda Quince"]})[0] == 200
    assert len(_changes(walt, base)["changes"]) == 2
    # Ben keeps Zelda to himself.
    assert ben(base + "/api/person-visibility", "POST",
               {"name": "Zelda Quince", "level": "private"})[0] == 200
    rows = {(r["scene_id"], r["field"]): r["id"] for r in store._db().execute("SELECT * FROM edits")}
    listed = _changes(walt, base)["changes"]
    assert [(c["scene"], c["what"]) for c in listed] == [("13:2", "Changed the title of \u201cSledding\u201d")]
    assert listed[0]["undo"] == {"edits": [rows["13:2", "title"]]}
    assert "Zelda" not in json.dumps(listed)
    unknown = walt(base + "/api/changes/undo", "POST", {"edits": [99999]})
    for ids in ([rows["13:1", "people"]], [rows["13:2", "people"]],
                [rows["13:2", "title"], rows["13:2", "people"]]):
        answer = walt(base + "/api/changes/undo", "POST", {"edits": ids})
        assert (answer[0], answer[2]) == (unknown[0], unknown[2]) and answer[0] == 409, (ids, answer)
    assert people(ben) == {**before, "13:1": before["13:1"] + ["Zelda Quince"],
                           "13:2": before["13:2"] + ["Zelda Quince"]}
    assert store.scene_edits("13:2")["title"] == "Sledding"
    # What Walt is shown he can take back; Zelda stays where she is.
    status, _, body = walt(base + "/api/changes/undo", "POST", listed[0]["undo"])
    assert status == 200 and "Zelda" not in body.decode()
    assert "title" not in store.scene_edits("13:2")
    assert people(ben)["13:2"] == before["13:2"] + ["Zelda Quince"]
    after = _changes(walt, base)["changes"]
    assert len(after) == 1 and after[0]["undone"] is True and after[0]["undo"] is None
    # Ben sees all of it, and can take Zelda off again.
    mine = _changes(ben, base)["changes"]
    assert sorted(c["scene"] for c in mine) == ["13:1", "13:2"]
    one = next(c for c in mine if c["scene"] == "13:1")
    assert ben(base + "/api/changes/undo", "POST", one["undo"])[0] == 200
    assert people(ben)["13:1"] == before["13:1"]


def test_report_a_problem(site, tmp_path):  # noqa: F811
    base = site[0]
    Store(tmp_path / "site.db").update_user("ben", is_admin=True)
    ben, walt, viewer = _login(base, "ben"), _login(base, "walt"), _login(base, "viewer")
    assert viewer(base + "/api/reports", "POST", {"text": "  "})[0] == 400
    status, _, body = viewer(base + "/api/reports", "POST",
                             {"text": "The video will not play", "address": "scene=13%3A1"},
                             headers={"User-Agent": "Phone"})
    assert status == 200 and json.loads(body)["id"] == 1
    assert walt(base + "/api/reports", "POST", {"text": "Wrong year on the picnic"})[0] == 200
    # Only admins read them.
    assert walt(base + "/api/reports")[0] == 403 and viewer(base + "/api/reports")[0] == 403
    data = json.loads(ben(base + "/api/reports")[2])
    assert data["open"] == 2
    assert [(r["username"], r["display_name"], r["text"], r["address"], r["agent"])
            for r in data["reports"]] == [
        ("walt", "Walt", "Wrong year on the picnic", "", data["reports"][0]["agent"]),
        ("viewer", "Viewer", "The video will not play", "scene=13%3A1", "Phone")]
    assert walt(base + "/api/reports/1", "POST", {"done": True})[0] == 403
    assert ben(base + "/api/reports/9", "POST", {"done": True})[0] == 404
    assert json.loads(ben(base + "/api/reports/1", "POST", {"done": True})[2]) == {"open": 1}
    data = json.loads(ben(base + "/api/reports")[2])
    assert [r["id"] for r in data["reports"]] == [2, 1] and data["reports"][1]["done_by"] == "ben"
    assert json.loads(ben(base + "/api/reports/1", "POST", {"done": False})[2]) == {"open": 2}


def test_a_change_on_a_photo_is_listed_only_for_who_may_see_the_photo(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    for login in ("ben", "walt"):
        store.set_user(login, login.title(), "testpassword")
        store.update_user(login, is_admin=True)
    faces = FaceStore(tmp_path / "faces.db")
    root = tmp_path / "nas" / "icloud"
    _jpeg(root / "2019" / "beach.jpg")
    pic = str(root / "2019" / "beach.jpg")
    with faces.connect(write=True) as db:
        media = faces.media_id(db, pic, kind="image", library="iCloud originals (NAS)",
                               taken_at="2019-01-01T10:00:00", width=64, height=48)
    face, _ = faces.add_face(pic, (0.2, 0.2, 0.4, 0.5), "importer", drawn=False,
                             source="detected", lock=False)
    # (A face on a picture that is no video's still and no photo of the site's.)
    stray, _ = faces.add_face("/elsewhere/scan.jpg", (0.2, 0.2, 0.4, 0.5), "importer",
                              drawn=False, source="detected", lock=False)
    app = App(lib, store, faces=faces, faces_root=Path("/mac/out"),
              photos=Photos(faces, [root], tmp_path / "cache"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{httpd.server_address[1]}"
        ben, walt = _login(base, "ben"), _login(base, "walt")
        assert walt(base + f"/api/photo/{media}/faces", "POST", {"face": face, "name": "Gilbert"})[0] == 200
        faces.assign(stray, "Gilbert", "walt")
        # The photo is both admins' to see; the stray picture is nobody's.
        for call in (ben, walt):
            assert [c["what"] for c in _changes(call, base)["changes"]] == ["Named 1 face Gilbert"]
        # Walt keeps the photo to himself: his change on it is his alone to read.
        assert walt(base + "/api/visibility", "POST",
                    {"items": [f"photo:{media}"], "level": "private"})[0] == 200
        assert _changes(ben, base)["changes"] == []
        assert len(_changes(walt, base)["changes"]) == 1
    finally:
        httpd.shutdown()


def test_a_report_does_not_say_where_it_was_written_to_an_admin_who_may_not_go_there(site, tmp_path):  # noqa: F811
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    for login in ("ben", "walt"):
        store.update_user(login, is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    imogen = next(p["id"] for p in faces.people() if p["name"] == "Imogen")
    # (An address says who a person's page is of by id too, whatever name it was
    # written with: "pid".)
    everything = ["person=Imogen", "lib=1&q=imogen%20at+the+lake", "scene=13%3A2", "lib=1&people=Gilbert",
                  f"person=Someone+else&pid={imogen}", "person=Gilbert&pid=99999"]
    for address in everything:
        assert walt(base + "/api/reports", "POST", {"text": "It will not play", "address": address})[0] == 200
    seen = lambda call: [r["address"] for r in reversed(json.loads(call(base + "/api/reports")[2])["reports"])]  # noqa: E731
    assert seen(ben) == everything
    assert walt(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200
    assert walt(base + "/api/visibility", "POST", {"items": ["scene:13:2"], "level": "private"})[0] == 200
    assert seen(ben) == ["", "", "", "lib=1&people=Gilbert", "", "person=Gilbert&pid=99999"]
    assert seen(walt) == everything
    told = json.loads(ben(base + "/api/reports")[2])
    assert told["open"] == 6 and {r["text"] for r in told["reports"]} == {"It will not play"}
    # An address is whatever the page (or anyone) sent: one that makes no sense
    # is no reason not to show the reports ("²" is a digit, and no number).
    odd = ["person=Gilbert&pid=\u00b2", "person=Gilbert&pid=\u0663", "pid=" + "9" * 400, "item=photo:\u00b2"]
    for address in odd:
        assert walt(base + "/api/reports", "POST", {"text": "Odd", "address": address})[0] == 200
    status, _, body = ben(base + "/api/reports")
    assert status == 200 and [r["address"] for r in json.loads(body)["reports"][:4]] == odd[::-1]
    # (The same for an item named by such a number anywhere a key is taken.)
    for key in ("photo:\u00b2", "doc:\u0663"):
        assert ben(base + "/api/favorites", "POST", {"item": key, "on": True})[0] == 404



def _pages(call, base, limit=1, query=""):
    """Every page of Recent changes, each asked for with the ``next`` of the one above."""
    pages, before = [], ""
    while True:
        page = _changes(call, base, f"?limit={limit}{query}{before}")
        pages.append(page["changes"])
        assert ("next" in page) == page["more"]
        if not page["more"]:
            return pages
        before = "&before=" + page["next"]
        assert len(pages) < 50


def test_older_changes_are_reached_past_ones_the_login_may_not_see(site, tmp_path):  # noqa: F811
    """The newest changes are about a video and a person Ben may not see. The
    older ones he may see are still listed: what is passed over is not counted."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    for login in ("ben", "walt"):
        store.update_user(login, is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    # Oldest first: a title Ben may see, then three changes to a video he may not.
    store.add_edits("13:1", {"title": "Birthday"}, "walt")
    for n, title in enumerate(("One", "Two", "Three")):
        store.add_edits("13:2", {"title": title}, "walt")
    with store._db() as db:
        for row, at in ((1, 500.0), (2, 1000.0), (3, 2000.0), (4, 3000.0)):
            db.execute("UPDATE edits SET created_at = ? WHERE id = ?", (at, row))
    assert [c["scene"] for c in _changes(ben, base, "?limit=2")["changes"]] == ["13:2", "13:2"]
    assert walt(base + "/api/visibility", "POST", {"items": ["scene:13:2"], "level": "private"})[0] == 200
    page = _changes(ben, base, "?limit=2")
    assert [c["what"] for c in page["changes"]] == ["Changed the title of “Birthday”"]
    assert page["more"] is False and "next" not in page
    assert [len(p) for p in _pages(walt, base, 2)] == [2, 2]

    # The same with people: Greta is named, then three changes are about Imogen.
    assert walt(base + f"/api/faces/{other}", "POST", {"name": "Greta", "scene": "13:2"})[0] == 200
    assert walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    for child in ("Ann", "Bea"):
        assert walt(base + "/api/people/family", "POST",
                    {"name": "Imogen", "action": "child", "other": child})[0] == 200
    assert walt(base + "/api/visibility", "POST", {"items": ["scene:13:2"], "level": None})[0] == 200
    assert len(_changes(ben, base, "?limit=2&login=walt")["changes"]) == 2
    assert walt(base + "/api/person-visibility", "POST", {"name": "Imogen", "level": "private"})[0] == 200
    page = _changes(ben, base, "?limit=2")
    assert [c["what"] for c in page["changes"]][0] == "Named 1 face Greta"
    assert "Imogen" not in json.dumps(page) and len(page["changes"]) == 2
    everything = [c["what"] for p in _pages(ben, base) for c in p]
    assert everything == ["Named 1 face Greta", "Changed the title of “Three”",
                          "Changed the title of “Three”", "Changed the title of “Three”",
                          "Changed the title of “Birthday”"]


def test_a_page_of_changes_ends_between_changes_and_loses_none(site, tmp_path):  # noqa: F811
    """Pages one change long: changes made at the very same moment are each listed
    once, and a change made of several edits is never cut in two by a page's end."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    store.update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    for scene, field, value, at in (
            ("13:1", "title", "Birthday", 1000.0),  # one change with the date below,
            ("13:2", "title", "Sledding", 1010.0),  # around a change to another video
            ("13:1", "date", "1994-01-17", 1020.0),
            ("13:1", "description", "Cake", 5000.0),  # two videos at one moment
            ("13:2", "description", "Snow", 5000.0)):
        store.add_edits(scene, {field: value}, "walt")
        with store._db() as db:
            db.execute("UPDATE edits SET created_at = ? WHERE id = (SELECT MAX(id) FROM edits)", (at,))
    # Two faces named in the same moment, too.
    assert walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    assert walt(base + f"/api/faces/{other}", "POST", {"name": "Greta", "scene": "13:2"})[0] == 200
    with faces.connect() as db:
        db.execute("UPDATE face_history SET created_at = 7000.0")
        db.execute("UPDATE person_history SET created_at = 7000.0")
    with store._db() as db:  # (the People lists those two namings wrote)
        db.execute("UPDATE edits SET created_at = 7000.5 + id / 100.0 WHERE field = 'people'")
    whole = _changes(ben, base)["changes"]
    said = [c["what"] for c in whole]
    assert sorted(said[:2]) == ["Named 1 face Greta", "Named 1 face Imogen"]
    # (Written at one moment on two videos, the descriptions are one answer for both.)
    assert said[2:] == ["Changed the description of 2 videos on tape 13",
                        "Changed the title and date of “Birthday”",
                        "Changed the title of “Sledding”"]
    assert len(whole[2]["undo"]["edits"]) == 2 and len(whole[3]["undo"]["edits"]) == 2
    for limit in (1, 2, 3, 4):
        pages = _pages(ben, base, limit)
        assert [c for p in pages for c in p] == whole, limit
        assert all(len(p) == limit for p in pages[:-1])
    assert _pages(walt, base, 1) == _pages(ben, base, 1)
    # A time alone still means "older than this"; anything else is refused.
    older = _changes(ben, base, "?before=1020.0")["changes"]
    assert [c["what"] for c in older] == ["Changed the title of “Sledding”"]
    for bad in ("abc", "1020.0:x:1", "1020.0:e:one", "nan", "1020.0:f:"):
        assert ben(base + "/api/changes?before=" + bad)[0] == 400, bad


def test_undo_never_takes_back_someone_elses_edit_made_in_between(site, tmp_path):  # noqa: F811
    """Walt titles a video, Ben corrects it, Walt changes it again a minute
    later. Walt's two edits are two changes: taking the last one back leaves
    Ben's title, and the two cannot be taken back as one over Ben's head."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    store.update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    for call, title in ((walt, "Sleding"), (ben, "Sledding"), (walt, "Sledding, 1994")):
        assert call(base + "/api/scenes/13%3A2", "PATCH", {"title": title})[0] == 200
    first, theirs, last = [r["id"] for r in store._db().execute("SELECT id FROM edits ORDER BY id")]
    mine = _changes(walt, base)["changes"]
    assert [c["undo"] for c in mine] == [{"edits": [last]}, {"edits": [first]}]
    assert [c["user"] for c in _changes(ben, base)["changes"]] == ["walt", "ben", "walt"]
    # Both of Walt's at once, by their numbers: refused, whoever asks.
    for call in (walt, ben):
        status, _, body = call(base + "/api/changes/undo", "POST", {"edits": [first, last]})
        assert status == 409 and "in between" in json.loads(body)["error"]
    assert store.scene_edits("13:2")["title"] == "Sledding, 1994"
    # The oldest alone is not the latest: refused too. The newest goes back to Ben's.
    assert walt(base + "/api/changes/undo", "POST", {"edits": [first]})[0] == 409
    assert walt(base + "/api/changes/undo", "POST", mine[0]["undo"])[0] == 200
    assert store.scene_edits("13:2")["title"] == "Sledding"
    # Then Ben's can go, and then Walt's first.
    assert ben(base + "/api/changes/undo", "POST", {"edits": [theirs]})[0] == 200
    assert store.scene_edits("13:2")["title"] == "Sleding"
    assert walt(base + "/api/changes/undo", "POST", {"edits": [first]})[0] == 200
    assert "title" not in store.scene_edits("13:2")
    # Edits of one login with nobody's in between are still one change.
    assert walt(base + "/api/scenes/13%3A1", "PATCH", {"title": "Party"})[0] == 200
    assert walt(base + "/api/scenes/13%3A1", "PATCH", {"date": "1994-01-17"})[0] == 200
    newest = _changes(walt, base)["changes"][0]
    assert newest["what"] == "Changed the title and date of “Party”"


def test_a_people_edit_is_left_out_only_when_it_followed_a_face_change(site, tmp_path):  # noqa: F811
    """Naming a face puts the name on the video's People: one change, listed once.
    People typed by hand right after another change are a change of their own."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    store.update_user("ben", is_admin=True)
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    said = lambda: [c["what"] for c in _changes(walt, base)["changes"]]  # noqa: E731
    assert said() == ["Named 1 face Imogen"]
    # Her birth year, and at once Greta typed onto the other video's People.
    assert walt(base + "/api/people/info", "POST", {"name": "Imogen", "born": "1916"})[0] == 200
    assert walt(base + "/api/scenes/13%3A2", "PATCH", {"people": ["Greta"]})[0] == 200
    listed = _changes(walt, base)["changes"]
    assert [c["what"] for c in listed] == [
        f"Changed the people of “{listed[0]['title']}”",
        "Changed the birth date of Imogen", "Named 1 face Imogen"]
    assert walt(base + "/api/changes/undo", "POST", listed[0]["undo"])[0] == 200
    # The edit that followed the naming cannot be taken back by its number, only
    # with the naming itself; then nothing new is listed for the People it put back.
    follow = store._db().execute("SELECT edit_id FROM edit_follows").fetchall()
    assert len(follow) == 1
    answer = walt(base + "/api/changes/undo", "POST", {"edits": [follow[0][0]]})
    assert answer[0] == 409 and json.loads(answer[2])["error"] == "nothing to undo"
    named = listed[2]
    assert walt(base + "/api/faces/undo", "POST", {"batch": named["undo"]["batch"], "scene": "13:1"})[0] == 200
    people = {s["id"]: s["people"] for s in json.loads(ben(base + "/api/library")[2])["scenes"]}
    assert "Imogen" not in people["13:1"]
    assert len(store._db().execute("SELECT edit_id FROM edit_follows").fetchall()) == 2
    assert len(_changes(walt, base)["changes"]) == 3
    # Edits from before they said what they followed: told by the time, and only
    # by a change to faces or names (not by the birth year).
    with store._db() as db:
        db.execute("DELETE FROM edit_follows")
        db.execute("UPDATE settings SET value = (SELECT MAX(id) FROM edits) WHERE key = 'edit_follows_from'")
        db.execute("UPDATE edits SET created_at = created_at - 1000 WHERE scene_id = '13:2'")
    with faces.connect() as db:
        db.execute("UPDATE edit_history SET created_at = created_at - 1000")
    assert len(_changes(walt, base)["changes"]) == 3


def test_a_face_change_is_listed_when_any_of_its_pictures_may_be_seen(site, tmp_path):  # noqa: F811
    """One naming over many pictures, only the last of which is on a family video."""
    base, faces, found, other = site
    walt = _login(base, "walt")
    strays = [faces.add_face(f"/elsewhere/scan{n}.jpg", (0.2, 0.2, 0.4, 0.5), "importer",
                             drawn=False, source="detected", lock=False)[0] for n in range(6)]
    faces.assign(strays + [found], "Imogen", "walt")
    page = _changes(walt, base, "?limit=1")
    assert [c["what"] for c in page["changes"]] == ["Named 7 faces Imogen"]
    assert page["changes"][0]["scene"] == "13:1" and page["more"] is False
    faces.assign(strays, "Greta", "walt")  # (none of these is his to see)
    assert [c["what"] for c in _changes(walt, base)["changes"]] == ["Named 7 faces Imogen"]


def test_undoing_a_people_edit_gives_back_what_the_faces_had_given(site, tmp_path):  # noqa: F811
    """Imogen is on a video's People because a face there is hers. Walt takes her
    off by hand, then takes that back: she is there for her face again, and leaves
    with it."""
    base, faces, found, other = site
    store = Store(tmp_path / "site.db")
    walt = _login(base, "walt")
    people = lambda: next(s["people"] for s in json.loads(walt(base + "/api/library")[2])["scenes"]  # noqa: E731
                          if s["id"] == "13:1")
    before = people()
    status, _, body = walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})
    assert status == 200 and people() == before + ["Imogen"]
    naming = json.loads(body)["batch"]
    assert store.face_names("13:1") == {"imogen"}
    assert walt(base + "/api/scenes/13%3A1", "PATCH", {"people": before, "title": "Party"})[0] == 200
    assert store.face_names("13:1") == set() and people() == before
    removal = _changes(walt, base)["changes"][0]
    assert removal["what"] == "Changed the people and title of “Party”"
    assert walt(base + "/api/changes/undo", "POST", removal["undo"])[0] == 200
    assert people() == before + ["Imogen"] and store.face_names("13:1") == {"imogen"}
    assert walt(base + "/api/faces/undo", "POST", {"batch": naming, "scene": "13:1"})[0] == 200
    assert people() == before and store.face_names("13:1") == set()

    # Taken off by hand, and the face is no longer hers when that is taken back:
    # she is back as typed, with no face to follow.
    assert walt(base + f"/api/faces/{found}", "POST", {"name": "Imogen", "scene": "13:1"})[0] == 200
    assert store.face_names("13:1") == {"imogen"}
    assert walt(base + "/api/scenes/13%3A1", "PATCH", {"people": before})[0] == 200
    assert walt(base + f"/api/faces/{found}", "POST", {"scene": "13:1"})[0] == 200  # "not Imogen"
    assert people() == before
    removal = next(c for c in _changes(walt, base)["changes"] if c["undo"] and "edits" in c["undo"])
    assert walt(base + "/api/changes/undo", "POST", removal["undo"])[0] == 200
    assert people() == before + ["Imogen"] and store.face_names("13:1") == set()
