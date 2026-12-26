"""A person's picture: the face chosen for them on the site (any editor, with
Undo), else the clearest face the site finds, a confirmed photo face before a
small still from a tape."""

import json

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def _people(call, base):
    return {p["name"]: p for p in _get(call, base + "/api/people")[1]["named"]}


def _add_photo(app, path, size=(4000, 3000), taken="2024-05-01T10:00:00"):
    with app.faces.connect(write=True) as db:
        return app.faces.media_id(db, path, kind="image", library="iCloud originals (NAS)",
                                  taken_at=taken, width=size[0], height=size[1])


def _photo_of_walt(app, ids, box=(0.3, 0.2, 0.5, 0.5), lock=True):
    """A big confirmed face of Walt on a photo (the picture is josephine.jpg's file,
    known to the faces database as a 4000 x 3000 photo)."""
    path = app.photos.catalog()[ids["josephine.jpg"]]["path"]
    with app.faces.connect(write=True) as db:
        db.execute("UPDATE media SET width = 4000, height = 3000 WHERE path = ?", (path,))
    face, _ = app.faces.add_face(path, box, "importer", name="Walt Calloway", drawn=False,
                                 source="apple" if lock else "immich", lock=lock)
    app.photos._cache = None
    app.photos.catalog()  # built again now, with the new face and size
    return face


def test_store_keeps_a_chosen_face_and_undo_takes_it_back(tmp_path):
    from homevideo.faces.store import FaceStore
    faces = FaceStore(tmp_path / "faces.db")
    a, _ = faces.add_face("/p/a.jpg", (0.1, 0.1, 0.3, 0.4), "x", name="Ann", drawn=False)
    b, _ = faces.add_face("/p/b.jpg", (0.1, 0.1, 0.3, 0.4), "x", name="Ann", drawn=False)
    bob, _ = faces.add_face("/p/c.jpg", (0.1, 0.1, 0.3, 0.4), "x", name="Bob", drawn=False)
    ann = faces.face(a)["person_id"]
    assert faces.portraits() == {}
    first = faces.set_portrait(ann, a, "ben")
    assert faces.portraits() == {ann: a}
    assert faces.set_portrait(ann, a, "ben") is None  # already theirs
    with pytest.raises(ValueError):
        faces.set_portrait(ann, bob, "ben")  # someone else's face
    with faces.connect(write=True) as db:
        db.execute("UPDATE face SET kind = 'body' WHERE id = ?", (b,))
    with pytest.raises(ValueError):
        faces.set_portrait(ann, b, "ben")  # a body is no picture
    with faces.connect(write=True) as db:
        db.execute("UPDATE face SET kind = 'face' WHERE id = ?", (b,))
    second = faces.set_portrait(ann, b, "walt")
    assert faces.portraits() == {ann: b}
    said = {c["batch"]: c["what"] for c in faces.changes()}
    assert said[second] == "Chose a new picture for Ann"
    faces.undo(second, "walt")
    assert faces.portraits() == {ann: a}
    # Cleared: the site picks again; undo brings the choice back.
    cleared = faces.set_portrait(ann, None, "ben")
    assert faces.portraits() == {} and faces.set_portrait(ann, None, "ben") is None
    assert {c["batch"]: c["what"] for c in faces.changes()}[cleared] == \
        "Let the site pick Ann's picture again"
    faces.undo(cleared, "ben")
    assert faces.portraits() == {ann: a}
    # The face moved to someone else: no longer their picture.
    faces.assign([a], "Bob", "ben")
    assert faces.portraits() == {}
    faces.undo(first, "ben")  # (older batches still undo on their own)
    assert faces.portraits() == {}


def test_a_merged_away_persons_choice_carries_over(tmp_path):
    from homevideo.faces.store import FaceStore
    faces = FaceStore(tmp_path / "faces.db")
    a, _ = faces.add_face("/p/a.jpg", (0.1, 0.1, 0.3, 0.4), "x", name="Gilbert", drawn=False)
    b, _ = faces.add_face("/p/b.jpg", (0.1, 0.1, 0.3, 0.4), "x", name="Gilbert E", drawn=False)
    gilbert, full = faces.face(a)["person_id"], faces.face(b)["person_id"]
    faces.set_portrait(gilbert, a, "ben")
    faces.rename_person(gilbert, "Gilbert E", "ben")  # merged into Gilbert E
    assert faces.portraits() == {full: a}
    # Letting the site choose again clears the choice they inherited too (one Undo).
    cleared = faces.set_portrait(full, None, "ben")
    assert cleared and faces.portraits() == {}
    assert {c["batch"]: c["what"] for c in faces.changes()}[cleared] == \
        "Let the site pick Gilbert E's picture again"
    faces.undo(cleared, "ben")
    assert faces.portraits() == {full: a}
    # A choice of their own replaces the inherited one (and clearing it then
    # brings nothing back).
    own = faces.set_portrait(full, b, "ben")
    assert faces.portraits() == {full: b}
    assert {c["batch"]: c["what"] for c in faces.changes()}[own] == "Chose a new picture for Gilbert E"
    faces.set_portrait(full, None, "ben")
    assert faces.portraits() == {}


def test_a_clear_photo_face_beats_a_tape_still(site):  # noqa: F811
    base, app, ids = site
    ben = _login(base, "ben")
    assert "scene" in _people(ben, base)["Walt Calloway"]["cover"]  # only tape stills so far
    # A small face on a photo (40 px across) stays behind the tape still.
    _photo_of_walt(app, ids, box=(0.3, 0.2, 0.31, 0.25))
    assert "scene" in _people(ben, base)["Walt Calloway"]["cover"]
    # An unconfirmed guess doesn't win either.
    _photo_of_walt(app, ids, lock=False)
    assert "scene" in _people(ben, base)["Walt Calloway"]["cover"]
    face = _photo_of_walt(app, ids)
    cover = _people(ben, base)["Walt Calloway"]["cover"]
    # (96 px across on the 480 px small picture: cut from the large one.)
    assert cover == {"photo": ids["josephine.jpg"], "box": [0.3, 0.2, 0.5, 0.5], "size": "large"}
    # The same on his page.
    page = _get(ben, base + "/api/person?name=Walt%20Calloway")[1]
    assert page["cover"] == cover and "cover_chosen" not in page
    # Flora may not see that photo (photos aren't shared): his tape still for her.
    flora = _login(base, "flora")
    assert "scene" in _people(flora, base)["Walt Calloway"]["cover"]
    assert face


def test_an_editor_chooses_someones_picture(site):  # noqa: F811
    base, app, ids = site
    ben, walt, flora = (_login(base, n) for n in ("ben", "walt", "flora"))
    photo_face = _photo_of_walt(app, ids)
    pics = _get(ben, base + "/api/person/pictures?name=Walt%20Calloway")[1]
    assert pics["name"] == "Walt Calloway" and pics["chosen"] is None
    on = [p["on"] for p in pics["pictures"]]
    assert on[0] == "photo" and on.count("video") == 2  # the photo first, then the tapes
    assert pics["pictures"][0]["face"] == photo_face
    still = next(p for p in pics["pictures"] if p["on"] == "video")
    assert _get(ben, base + "/api/person/pictures?name=Nobody")[0] == 404
    # Flora may not see the photo: only the tape faces for her.
    assert {p["on"] for p in _get(flora, base + "/api/person/pictures?name=Walt%20Calloway")[1]["pictures"]} \
        == {"video"}
    # Walt (an editor) picks the still from the tape.
    status, _, body = walt(base + "/api/people/picture", "POST",
                           {"name": "Walt Calloway", "face": still["face"]})
    assert status == 200
    answer = json.loads(body)
    assert answer["cover"] == still["cover"] and answer["batch"]
    for who in (ben, flora, walt):
        assert _people(who, base)["Walt Calloway"]["cover"] == still["cover"]
    page = _get(ben, base + "/api/person?name=Walt%20Calloway")[1]
    assert page["cover"] == still["cover"] and page["cover_chosen"] is True
    assert _get(ben, base + "/api/person/pictures?name=Walt%20Calloway")[1]["chosen"] == still["face"]
    # Ben picks the photo: Flora, who may not see it, keeps the site's own pick.
    status, _, body = ben(base + "/api/people/picture", "POST",
                          {"name": "Walt Calloway", "face": photo_face})
    assert status == 200
    assert _people(ben, base)["Walt Calloway"]["cover"]["photo"] == ids["josephine.jpg"]
    assert "scene" in _people(flora, base)["Walt Calloway"]["cover"]
    assert _get(flora, base + "/api/person/pictures?name=Walt%20Calloway")[1]["chosen"] is None
    # Flora can't choose a face she can't see, nor someone else's face, nor a non-number.
    assert flora(base + "/api/people/picture", "POST",
                 {"name": "Walt Calloway", "face": photo_face})[0] == 404
    tabitha = next(f["id"] for f in app.photos.catalog()[ids["tabitha.jpg"]]["faces"])
    assert ben(base + "/api/people/picture", "POST",
               {"name": "Walt Calloway", "face": tabitha})[0] == 404
    assert ben(base + "/api/people/picture", "POST",
               {"name": "Walt Calloway", "face": "1"})[0] == 400
    assert ben(base + "/api/people/picture", "POST", {"name": "Nobody", "face": None})[0] == 404
    # Undo (from the message) puts Walt's choice back.
    assert ben(base + "/api/faces/undo", "POST", {"batch": json.loads(body)["batch"]})[0] == 200
    assert _people(ben, base)["Walt Calloway"]["cover"] == still["cover"]
    # Back to the site's own pick.
    status, _, body = ben(base + "/api/people/picture", "POST", {"name": "Walt Calloway", "face": None})
    assert status == 200 and json.loads(body)["cover"]["photo"] == ids["josephine.jpg"]
    # Recent changes says it.
    said = [c["what"] for c in _get(ben, base + "/api/changes")[1]["changes"]]
    assert "Chose a new picture for Walt Calloway" in said
    assert "Let the site pick Walt Calloway's picture again" in said


def test_viewers_cannot_choose(site):  # noqa: F811
    base, app, ids = site
    app.store.update_user("flora", can_edit=False)
    flora = _login(base, "flora")
    face = _get(flora, base + "/api/person/pictures?name=Walt%20Calloway")[1]["pictures"][0]["face"]
    assert flora(base + "/api/people/picture", "POST", {"name": "Walt Calloway", "face": face})[0] == 403


def test_a_body_is_never_the_picture(site):  # noqa: F811
    base, app, ids = site
    ben = _login(base, "ben")
    still = app.still_paths(app.library.get("13:1"))[0]
    body, _ = app.faces.add_face(still, (0.0, 0.0, 1.0, 1.0), "importer", name="Walt Calloway",
                                 drawn=False, source="engine", lock=False)
    with app.faces.connect(write=True) as db:
        db.execute("UPDATE face SET kind = 'body' WHERE id = ?", (body,))
    app.face_changed()
    cover = _people(ben, base)["Walt Calloway"]["cover"]
    assert cover["box"] == [0.1, 0.1, 0.3, 0.4]  # the face, not the much bigger body
    pics = _get(ben, base + "/api/person/pictures?name=Walt%20Calloway")[1]["pictures"]
    assert body not in [p["face"] for p in pics]
    assert ben(base + "/api/people/picture", "POST",
               {"name": "Walt Calloway", "face": body})[0] == 404


def test_a_face_big_enough_on_the_small_picture_is_cut_from_it(site):  # noqa: F811
    _, app, _ = site
    photo = {"id": 9, "w": 4000, "h": 3000}
    assert app._photo_face_cover(photo, {"box": [0.3, 0.0, 0.7, 0.6]}) == \
        {"photo": 9, "box": [0.3, 0.0, 0.7, 0.6]}
    assert app._photo_face_cover(photo, {"box": [0.3, 0.2, 0.4, 0.3]})["size"] == "large"
    # A phone video's picture is of one frame: its time goes with the box.
    clip = {"id": 9, "w": 1920, "h": 1080, "clip": True, "cover_ms": 1000}
    assert app._photo_face_cover(clip, {"box": [0.3, 0.0, 0.7, 0.6]})["at"] == 1000
