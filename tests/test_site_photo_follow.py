"""The photos somebody is in, shared with their login by themselves."""

import json
import threading
import time

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site.photos import PhotoClasses


@pytest.fixture
def follow(site, tmp_path):  # noqa: F811
    base, app, ids = site
    ben = _login(base, "ben")

    def call(**body):
        code, _, out = ben(f"{base}/api/photo-follow", "POST", body)
        return code, json.loads(out)
    return app, {k: f"photo:{i}" for k, i in ids.items()}, call, ben, base


def _face(app, name):
    """The id of the face on the photo of this file name."""
    with app.faces.connect() as db:
        return db.execute("SELECT f.id, f.media_id FROM face f JOIN media m ON m.id = f.media_id"
                          " WHERE m.path LIKE ? ORDER BY f.id", (f"%/{name}",)).fetchone()


def _logins(app):
    return {k: r["logins"] for k, r in app.store.visibility().items() if r["level"] == "logins"}


def test_a_confirmed_face_shares_a_photo_and_a_guess_does_not(follow):
    app, keys, call, ben, base = follow
    assert call(login="flora", name="Josephine Calloway", dry=True) == (200, {"photos": 1})
    assert app.store.visibility() == {} and app.store.photo_follows() == {}
    code, out = call(login="flora", name="Josephine Calloway")
    assert code == 200 and list(out["rules"]) == [keys["josephine.jpg"]]
    assert _logins(app) == {keys["josephine.jpg"]: ["ben", "flora"]}
    assert [u.get("follows") for u in out["sharing"]["logins"]] == [None, "Josephine Calloway", None]

    # Somebody confirms the guess: shared at once, with nobody asking for it.
    face, media = _face(app, "guess.jpg")
    rule = {"level": "logins", "logins": ["ben", "flora"]}
    code, _, out = ben(f"{base}/api/photo/{media}/faces", "POST", {"face": face, "name": "Josephine Calloway"})
    assert code == 200 and json.loads(out)["rules"] == {keys["guess.jpg"]: rule}
    assert set(_logins(app)) == {keys["josephine.jpg"], keys["guess.jpg"]}
    ben(f"{base}/api/photo-settings", "POST", {"family": True})
    assert {i["key"] for i in _get(_login(base, "flora"), f"{base}/api/items")[1]["items"]} == set(_logins(app))
    assert _get(_login(base, "walt"), f"{base}/api/items")[1]["items"] == []

    # It was not them after all: no longer shared.
    app.faces.reject([face], "ben")
    app.photos.refresh_faces([media])
    assert set(_logins(app)) == {keys["josephine.jpg"]}

    # Stopping takes back what the site shared, and nothing else.
    app.store.set_visibility(keys["tabitha.jpg"], "logins", ["flora"], "ben")
    assert call(login="flora", name=None)[1]["rules"] == {keys["josephine.jpg"]: None}
    assert set(_logins(app)) == {keys["tabitha.jpg"]}


@pytest.mark.parametrize("level, logins", [("private", []), (None, []), ("logins", ["walt"]), ("family", [])])
def test_what_an_admin_said_of_a_photo_stands(follow, level, logins):
    app, keys, call, *_ = follow
    photo = keys["josephine.jpg"]
    app.store.set_visibility(photo, level, logins, "ben")
    said = app.store.visibility()
    assert "rules" not in call(login="flora", name="Josephine Calloway")[1]
    assert app.store.visibility() == said
    # Also when it was said after the site had shared it.
    call(login="flora", name=None)
    with app.store._db() as db:
        db.execute("DELETE FROM visibility")
        db.execute("DELETE FROM visibility_history")
    app.store._visibility = None
    call(login="flora", name="Josephine Calloway")
    assert set(_logins(app)) == {photo}
    app.store.set_visibility(photo, level, logins, "ben")
    said = app.store.visibility()
    app.follow_photos()
    call(login="flora", name=None)
    assert app.store.visibility() == said


def test_made_private_while_the_site_was_at_it(follow, monkeypatch):
    app, keys, call, *_ = follow
    app.photos.catalog()
    asked, real = [], app.store._followed_changes

    def changes(db, work):
        out = real(db, work)
        if not asked:  # (between the look and the writing)
            app.store.set_visibility(keys["josephine.jpg"], "private", [], "ben")
        asked.append(out)
        return out
    monkeypatch.setattr(app.store, "_followed_changes", changes)
    assert "rules" not in call(login="flora", name="Josephine Calloway")[1]
    assert asked == [{keys["josephine.jpg"]: ["ben", "flora"]}, {}]
    assert app.store.visibility()[keys["josephine.jpg"]]["level"] == "private"


def test_stopped_while_the_site_was_at_it(follow, monkeypatch):
    app, keys, call, *_ = follow
    app.photos.catalog()
    app.store.set_photo_follow("flora", app.people_index()["ids"]["josephine calloway"], "ben")
    began, go_on, real = threading.Event(), threading.Event(), app.store.share_followed

    def slow(*args):
        monkeypatch.setattr(app.store, "share_followed", real)
        began.set()
        go_on.wait(5)
        return real(*args)
    monkeypatch.setattr(app.store, "share_followed", slow)
    site = threading.Thread(target=app.photos.tell)
    site.start()
    assert began.wait(5)
    stop = threading.Thread(target=call, kwargs={"login": "flora", "name": None})
    stop.start()
    while app.store.photo_follows():  # (stopped, with the site still at it)
        time.sleep(0.01)
    go_on.set()
    site.join(5)
    stop.join(5)
    assert _logins(app) == {}


def test_repeats_and_clutter_stay_out(follow, tmp_path):
    app, keys, call, *_ = follow
    face, media = _face(app, "guess.jpg")
    app.faces.assign([face], "Josephine Calloway", "ben")
    app.photos.refresh_faces([media])
    best, repeat = (int(keys[k][6:]) for k in ("josephine.jpg", "guess.jpg"))
    file = tmp_path / "classes.json"

    def filed(**cats):
        file.write_text(json.dumps({str(m): c for m, c in cats.values()}))
        app.photos.classes = PhotoClasses(file)
        app.follow_photos()
        return set(_logins(app))
    pair = {"a": (best, {"cat": "Essential", "group": best, "best": True}),
            "b": (repeat, {"cat": "Duplicates", "group": best, "best": False})}
    filed(**pair)
    call(login="flora", name="Josephine Calloway")
    assert set(_logins(app)) == {keys["josephine.jpg"]}
    assert filed(a=(best, {"cat": "Screenshots"}), b=(repeat, {"cat": "Essential"})) == {keys["guess.jpg"]}
    assert filed(a=(best, {"cat": "Documents & receipts"})) == set()  # (the other: not sorted yet)
    # The best one is kept private: its repeats are not shared in its place.
    app.store.set_visibility(keys["josephine.jpg"], "private", [], "ben")
    best_out = {**pair, "a": (best, {"cat": "Screenshots", "group": best, "best": True})}
    assert filed(**best_out) == set() and filed(**pair) == set()


def test_a_repeat_made_private_and_put_back(follow, tmp_path):
    app, keys, call, ben, base = follow
    face, media = _face(app, "guess.jpg")
    app.faces.assign([face], "Josephine Calloway", "ben")
    app.photos.refresh_faces([media])
    best, repeat = keys["josephine.jpg"], keys["guess.jpg"]
    file = tmp_path / "classes.json"
    file.write_text(json.dumps({k[6:]: {"cat": "Essential", "group": int(best[6:]), "best": k == best}
                                for k in (best, repeat)}))
    app.photos.classes = PhotoClasses(file)
    call(login="flora", name="Josephine Calloway")
    shared = {best: ["ben", "flora"]}
    assert _logins(app) == shared

    def said(**body):
        code, _, out = ben(f"{base}/api/visibility", "POST", body)
        assert code == 200
        return json.loads(out)
    for item, level in ((repeat, "private"), (best, "private"), (best, "family"), (repeat, "logins")):
        out = said(items=[item], level=level, logins=[])
        assert _logins(app).get(best) is None and set(out["rules"]) == {item, best}
        # As it was before, which the site still sees to by itself.
        assert set(said(undo=out["undo"])["rules"]) == {item, best}
        assert _logins(app) == shared
    app.faces.reject([_face(app, "josephine.jpg")[0]], "ben")
    app.photos.refresh_faces([int(best[6:])])
    assert _logins(app) == {repeat: ["ben", "flora"]}


def test_the_admins_of_now_see_them(follow):
    app, keys, call, ben, base = follow
    call(login="flora", name="Josephine Calloway")
    for admin, logins in ((True, ["ben", "flora", "walt"]), (False, ["ben", "flora"])):
        assert ben(f"{base}/api/admin/users/walt", "PATCH", {"is_admin": admin})[0] == 200
        assert _logins(app) == {keys["josephine.jpg"]: logins}


def test_a_failed_look_is_made_again(follow, monkeypatch):
    app, keys, call, *_ = follow
    app.photos.catalog()
    done = threading.Event()
    monkeypatch.setattr(app.photos, "changed", lambda: 1 / 0)
    assert app.photos.tell() == {}
    monkeypatch.setattr(app.photos, "changed", lambda: done.set() or {})
    monkeypatch.setattr(type(app.photos), "REBUILD_EVERY", 0.0)
    app.photos.catalog()
    assert done.wait(2)


def test_another_look_was_first_to_see_a_change(follow, monkeypatch):
    app, keys, call, ben, base = follow
    call(login="flora", name="Josephine Calloway")
    real = app.store.set_visibility_of

    def put(*args):
        at = real(*args)
        other = threading.Thread(target=app.photos.tell)  # (the once-a-minute one)
        other.start()
        other.join(5)
        return at
    monkeypatch.setattr(app.store, "set_visibility_of", put)
    face, media = _face(app, "guess.jpg")
    app.faces.assign([face], "Josephine Calloway", "ben")
    with app.faces.connect() as db:
        app.photos.catalog()[media]["faces"][0]["locked"] = bool(
            db.execute("SELECT locked FROM face WHERE id = ?", (face,)).fetchone()[0])
        app.photos.catalog()[media]["faces"][0]["person_id"] = db.execute(
            "SELECT person_id FROM face WHERE id = ?", (face,)).fetchone()[0]
    code, _, out = ben(f"{base}/api/visibility", "POST", {"items": [keys["tabitha.jpg"]], "level": "private"})
    assert code == 200 and set(json.loads(out)["rules"]) == {keys["tabitha.jpg"], keys["guess.jpg"]}
    # And it is not said again.
    assert "rules" not in json.loads(ben(f"{base}/api/photo-settings", "POST", {"family": True})[2])


def test_sorted_after_its_face_was_confirmed(follow, tmp_path, monkeypatch):
    app, keys, call, ben, base = follow
    best, other = (int(keys[k][6:]) for k in ("josephine.jpg", "tabitha.jpg"))
    file = tmp_path / "classes.json"
    file.write_text(json.dumps({str(other): {"cat": "Essential"}}))
    app.photos.classes = PhotoClasses(file)
    assert "rules" not in call(login="flora", name="Josephine Calloway")[1]  # not sorted yet
    monkeypatch.setattr(PhotoClasses, "CHECK_EVERY", 0.0)
    monkeypatch.setattr(type(app.photos), "REBUILD_EVERY", 0.0)

    def looked_at():
        """What is shared after somebody used the site, with the faces as they were."""
        done, real = threading.Event(), app.follow_photos
        monkeypatch.setattr(app.photos, "changed", lambda: (real(), done.set()))
        app.photos.catalog()
        return done.wait(2), set(_logins(app))
    assert looked_at()[1] == set()
    file.write_text(json.dumps({str(m): {"cat": "Essential"} for m in (best, other)}))
    assert looked_at() == (True, {keys["josephine.jpg"]})
    for _ in range(50):  # (told, and noted a moment later)
        if app.photos._told_of == app.photos.classes.stamp():
            break
        time.sleep(0.02)
    told = []  # nothing is new: no other pass
    monkeypatch.setattr(app.photos, "changed", lambda: told.append(1))
    app.photos.catalog()
    time.sleep(0.1)
    assert told == []

    # An admin files it elsewhere, and back.
    monkeypatch.setattr(app.photos, "changed", app.follow_photos)
    file.write_text(json.dumps({str(best): {"cat": "Screenshots", "why": "a phone screen"}}))
    app.follow_photos()
    assert _logins(app) == {}
    for highlight, shared in ((True, {keys["josephine.jpg"]}), (None, set())):
        code, _, out = ben(f"{base}/api/photo-class", "POST", {"ids": [best], "highlight": highlight})
        assert code == 200
        rule = json.loads(out)["rules"][keys["josephine.jpg"]]
        assert (rule["logins"] if rule else None) == (["ben", "flora"] if shared else None)
        assert set(_logins(app)) == shared


def test_somebodys_own_photo_and_the_other_admins(follow):
    app, keys, call, *_ = follow
    app.store.set_owner([keys["josephine.jpg"]], "walt")
    assert "rules" not in call(login="flora", name="Josephine Calloway")[1]
    app.store.update_user("walt", is_admin=True)
    call(login="flora", name="Tabitha Finch")
    assert _logins(app) == {keys["tabitha.jpg"]: ["ben", "flora", "walt"]}
    assert call(login="walt", name="Tabitha Finch")[0] == 400
    assert call(login="nobody", name="Tabitha Finch")[0] == 400
    assert call(login="flora", name="Nobody Known")[0] == 404
    assert call(name="Tabitha Finch")[0] == 400


def test_only_admins_and_a_rename_or_merge_goes_along(follow):
    app, keys, call, ben, base = follow
    assert _login(base, "flora")(f"{base}/api/photo-follow", "POST", {"login": "flora", "name": "Tabitha Finch"})[0] == 403
    call(login="flora", name="Tabitha Finch")
    ben(f"{base}/api/people/rename", "POST", {"name": "Tabitha Finch", "new": "Josephine Calloway"})
    app.follow_photos()
    assert set(_logins(app)) == {keys["josephine.jpg"], keys["tabitha.jpg"]}
    logins = _get(ben, f"{base}/api/visibility")[1]["logins"]
    assert logins[1]["follows"] == "Josephine Calloway"
