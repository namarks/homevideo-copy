"""Faces in what somebody added: looked for by a program beside the site, one at a time,
each with a name suggested where it is known, and nothing of it told to anyone who may not
see the photo (homevideo.site.newfaces, homevideo.faces.look)."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import needs_ffmpeg
from test_site import lib  # noqa: F401  (fixture)
from test_site_added import _add, _deleted, _jpeg, _movie, _post, _seen, adding  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

np = pytest.importorskip("numpy")
pytest.importorskip("PIL.Image")

from homevideo.faces import new_photos  # noqa: E402
from homevideo.faces.store import FaceStore  # noqa: E402
from homevideo.site import newfaces  # noqa: E402
from homevideo.site.newfaces import NewFaces, Trouble  # noqa: E402

pytestmark = needs_ffmpeg

# The real program, but for the models: a picture's colour says who is on it.
PROGRAM = f"""import os, sys, time
sys.path.insert(0, {str(Path(newfaces.__file__).parents[2])!r})
import numpy as np
from homevideo.faces import look

def vec(*head):
    v = np.zeros(512, np.float32)
    v[:len(head)] = head
    return v

WHO = {{"red": [vec(1, .05)], "blue": [vec(0, 1, .05)], "green": [vec(0, 0, 1)], "black": [],
       "yellow": [vec(1, .05), vec(1, .2)], "magenta": [vec(1, .05), vec(0, 0, 0, 1)]}}
COLOURS = {{"red": (255, 0, 0), "blue": (0, 0, 255), "green": (0, 128, 0), "black": (0, 0, 0),
           "yellow": (255, 255, 0), "magenta": (255, 0, 255), "white": (255, 255, 255)}}

class Engine:
    def __init__(self, models, provider):
        if models.name == "none":
            raise FileNotFoundError("none of det_10g.onnx under it")

    def analyze(self, img, threshold):
        rgb = img.reshape(-1, 3).mean(0)[::-1]
        colour = min(COLOURS, key=lambda c: abs(rgb - COLOURS[c]).sum())
        if colour == "white":
            os._exit(3)
        h, w = img.shape[:2]
        return [(look.engine_mod.Face(box=(w * (.1 + .4 * i), h * .1, w * (.3 + .4 * i), h * .5), score=.9,
                                      kps=None), v) for i, v in enumerate(WHO[colour])]

look.engine_mod.FaceEngine = Engine
look.engine_mod._cv2 = lambda: None
sys.exit(look.main())
"""


def _vec(*head):
    v = np.zeros(512, np.float32)
    v[:len(head)] = head
    return v


def _known(faces, tmp_path, name, *vectors, group=None, folder="old"):
    """Photos that are nobody's own (outside what the site shows), each with a face of
    ``name``, or in the unnamed group ``group``."""
    for i, v in enumerate(vectors):
        fid, _ = faces.add_face(str(tmp_path / folder / f"{name or group}{i}.jpg"), (.1, .1, .3, .5), "importer",
                                name=name, drawn=False, lock=bool(name), source="apple" if name else "detected")
        faces.set_embedding(fid, v, "buffalo_l")
        if group is not None:
            with faces.connect(write=True) as db:
                db.execute("UPDATE face SET person_id = ? WHERE id = ?", (group, fid))


RED = (_vec(1, .1), _vec(1, 0), _vec(1, -.1))
BLUE = (_vec(0, 1, .1), _vec(0, 1), _vec(0, 1, -.1))


@pytest.fixture
def looking(adding, tmp_path):  # noqa: F811
    app, base, root = adding
    program = tmp_path / "program.py"
    program.write_text(PROGRAM)
    made = []

    def make(models="models", **kw):
        made.append(NewFaces(app.faces, app.store, app.photos, tmp_path / models, program=program, **kw))
        app.added.new_faces, made[-1].scene_files = made[-1], app.scene_files
        return made[-1]
    yield app, base, root, make
    for one in made:
        one._stop()


def _faces(app, key):
    with app.faces.connect() as db:
        return [dict(r) for r in db.execute(
            """SELECT f.*, p.name FROM face f LEFT JOIN person p ON p.id = f.person_id
               WHERE f.media_id = ? AND f.deleted_at IS NULL ORDER BY f.x1""", (int(key[6:]),))]


def _look(app, key):
    with app.faces.connect() as db:
        row = db.execute("SELECT * FROM face_look WHERE media_id = ?", (int(key[6:]),)).fetchone()
    return row and dict(row)


def test_a_new_photo_gets_a_name_to_confirm(looking, tmp_path):
    app, base, _, make = looking
    _known(app.faces, tmp_path, "Josephine Calloway", *RED)
    with app.faces.connect(write=True) as db:
        group = db.execute("INSERT INTO person (name, created_at) VALUES ('', 0)").lastrowid
    _known(app.faces, tmp_path, None, *BLUE, group=group)
    ben = _login(base, "ben")
    before = _add(ben, base, "before.jpg", _jpeg("red"))[1]["key"]  # (came before it was switched on)
    one = make()
    red, blue, green, black, twice = (_add(ben, base, f"{c}.jpg", _jpeg(c))[1]["key"]
                                      for c in ("magenta", "blue", "green", "black", "yellow"))
    assert one._wake.is_set() and one.waiting() == dict.fromkeys(
        [int(k[6:]) for k in (twice, black, green, blue, red, before)], False)
    status = _get(ben, base + "/api/admin/status")[1]
    assert status["busy"]["faces"] == {"waiting": 6, "failed": 0, "trouble": None}

    one.look_at_all(linger=0)
    assert one.waiting() == {} and _get(ben, base + "/api/admin/status")[1]["busy"]["faces"]["waiting"] == 0
    # Suggested, not said: a guess nobody confirmed, seen at once.
    found = _faces(app, red)
    assert [(f["name"], f["source"], f["locked"], f["model"]) for f in found] == [
        ("Josephine Calloway", "engine", 0, "buffalo_l"), (None, "detected", 0, "buffalo_l")]
    assert [round(v, 2) for v in (found[0][c] for c in ("x1", "y1", "x2", "y2"))] == [.1, .1, .3, .5]
    info = _get(ben, f"{base}/api/photo/{red[6:]}")[1]
    assert [(f["name"], f["guess"]) for f in info["faces"]] == [("Josephine Calloway", True), (None, True)]
    assert _seen(ben, base)[red]["people"] == ["Josephine Calloway"]
    assert [f["name"] for f in _faces(app, before)] == ["Josephine Calloway"]
    assert [f["person_id"] for f in _faces(app, blue)] == [group]  # one of the look-alikes
    assert [(f["name"], f["person_id"]) for f in _faces(app, green)] == [(None, None)]
    assert _faces(app, black) == [] and _look(app, black)["done"] == 1
    # Nobody is on a photo twice: the one most like them.
    assert [f["name"] for f in _faces(app, twice)] == ["Josephine Calloway", None]
    assert _get(ben, base + "/api/person?name=Josephine%20Calloway")[1]["cover"]

    # Looked at once: never again, also by another site on the same database.
    again = make()
    again._start = lambda: pytest.fail("started for nothing")
    again.look_at_all(linger=0)

    # "Yes, it is": theirs to confirm, and shared with nobody because of it.
    app.store.set_photo_follow("flora", found[0]["person_id"], "ben")  # (the library's photos of them, not Ben's own)
    code, out = _post(ben, f"{base}/api/photo/{red[6:]}/faces", {"face": found[0]["id"], "name": "Josephine Calloway"})
    assert code == 200 and out["info"]["faces"][0]["guess"] is False
    assert red not in _seen(_login(base, "flora"), base)


def test_nobody_hears_of_a_photo_they_may_not_see(looking, tmp_path):
    """Walt's own photos: nothing of their faces reaches Vera, an admin too, who looks after
    the site no less but is not its keeper; nor do they say who is on anyone else's."""
    app, base, root, make = looking
    app.store.set_user("vera", "Vera", "testpassword")
    app.store.update_user("vera", is_admin=True)
    with app.faces.connect(write=True) as db:
        group = db.execute("INSERT INTO person (name, created_at) VALUES ('', 0)").lastrowid
    _known(app.faces, tmp_path, None, *BLUE, group=group)
    walt, vera, ben = (_login(base, n) for n in ("walt", "vera", "ben"))
    one = make()
    mine = [_add(walt, base, f"g{n}.jpg", _jpeg("green", (64 + n, 48)))[1]["key"] for n in range(3)]
    grouped = _add(walt, base, "b.jpg", _jpeg("blue"))[1]["key"]
    def told(call):
        return {url: _get(call, base + url)[1] for url in (
            "/api/people", "/api/items", "/api/photos", f"/api/person?group={group}", "/api/changes")} | {
            "busy": (_get(call, base + "/api/admin/status")[1] or {"busy": {"faces": None}})["busy"]["faces"]}
    was = told(vera)
    assert was["busy"]["waiting"] == 0  # (not even that there are any)
    assert told(ben)["busy"]["waiting"] == 4
    one.look_at_all(linger=0)
    # Walt says who it is, and now has a face the next ones can be known by.
    for key in mine:
        face = _faces(app, key)[0]
        assert face["name"] is None
        app.faces.assign(face["id"], "Secret Friend", "walt")
    app.photos._cache = None
    app.photos.catalog()
    for url, now in told(vera).items():
        assert now == was[url], url
    assert "Secret Friend" not in json.dumps(_get(vera, base + "/api/people")[1])
    assert _get(vera, base + "/api/person?name=Secret%20Friend")[0] == 404
    assert _get(vera, f"{base}/api/photo/{grouped[6:]}")[0] == 404
    assert _get(vera, f"{base}/api/person?group={group}")[1]["total"] == 0
    assert _get(ben, f"{base}/api/person?group={group}")[1]["on_photos"] == 1  # the keeper
    # Walt is no admin: a guess is not shown to him either, as on any photo.
    assert group not in {g["group"] for g in _get(walt, base + "/api/people")[1]["unknown"]}

    one._stop()  # (it reads who is who again when it starts, and every few minutes)

    # The same face on Walt's next photo is a guess; on Vera's and Ben's it is nobody.
    theirs = {who: _add(call, base, "next.jpg", _jpeg("green", (70, 50)))[1]["key"]
              for who, call in (("walt", walt), ("vera", vera), ("ben", ben))}
    shared = _add(vera, base, "all.jpg", _jpeg("green", (72, 50)), "family")[1]["key"]
    one.look_at_all(linger=0)
    assert [f["name"] for f in _faces(app, theirs["walt"])] == ["Secret Friend"]
    for key in (theirs["vera"], theirs["ben"], shared):
        assert [f["name"] for f in _faces(app, key)] == [None], key

    # Shared, his photo still doesn't tell whom the computer knows from the private ones: only
    # he (were he an admin) and the keeper are asked. Once it is confirmed, it is on the photo.
    for name in (theirs["walt"], _add(walt, base, "party.jpg", _jpeg("green", (74, 50)), "family")[1]["key"]):
        one.look_at_all(linger=0)
        app.store.set_visibility_of([name], "family", [], "walt")
        face = _faces(app, name)[0]
        assert face["name"] == "Secret Friend"
        photo = f"{base}/api/photo/{name[6:]}"
        assert _get(vera, photo)[1]["faces"] == [] and _seen(vera, base)[name]["people"] == []
        assert _post(vera, f"{photo}/faces", {"face": face["id"], "name": "Somebody"})[0] == 404
        assert "Secret Friend" not in json.dumps([_get(vera, base + url)[1] for url in ("/api/people", "/api/photos")])
        assert _get(vera, base + "/api/person?name=Secret%20Friend")[0] == 404
        assert [(f["name"], f["guess"]) for f in _get(ben, photo)[1]["faces"]] == [("Secret Friend", True)]
    assert _post(ben, f"{photo}/faces", {"face": face["id"], "name": "Secret Friend"})[0] == 200
    assert [f["name"] for f in _get(vera, photo)[1]["faces"]] == ["Secret Friend"]
    # And now that she is told of them at all, their page still leaves out the photo that is a guess.
    def on_page(call):
        return {p["id"] for p in _get(call, base + "/api/person?name=Secret%20Friend")[1]["photos"]}
    guessed = int(theirs["walt"][6:])
    assert on_page(vera) == {int(name[6:])} and guessed in on_page(ben)

    assert new_photos.Matcher(app.faces).match(_vec(0, 0, 1))[0] is None
    assert new_photos.Matcher(app.faces, added=True).match(_vec(0, 0, 1))[0] is not None
    from homevideo.faces.cluster import gallery
    from homevideo.faces.group import _unplaced
    assert "Secret Friend" not in set(gallery(Path(app.faces.path))["names"]) and _unplaced(app.faces) == []


def test_what_is_kept_back_helps_nobody(looking, tmp_path):
    """A name known only from what whoever is shown the guess may not see, or from what was deleted."""
    app, base, _, make = looking
    app.store.set_user("vera", "Vera", "testpassword")
    app.store.update_user("vera", is_admin=True)
    _known(app.faces, tmp_path, "Cara Quiet", *RED)
    with app.faces.connect() as db:
        keys = [f"photo:{r['id']}" for r in db.execute("SELECT id FROM media WHERE path LIKE '%Cara Quiet%'")]
    for i, path in enumerate(app.scene_files("13:1")[:1] + app.scene_files("13:2")[:2]):  # (a tape's stills)
        fid, _ = app.faces.add_face(path, (.6, .1, .8, .5), "importer", name="Tape Quiet", drawn=False, lock=True)
        app.faces.set_embedding(fid, BLUE[i], "buffalo_l")
    calls = {n: _login(base, n) for n in ("ben", "vera", "walt")}
    one, size = make(), [60]

    def named(who):
        size[0] += 1
        both = [_add(calls[who], base, "a.jpg", _jpeg(c, (size[0], 48)))[1]["key"] for c in ("red", "blue")]
        one.look_at_all(linger=0)
        return [_faces(app, key)[0]["name"] for key in both]
    scenes = ["scene:13:1", "scene:13:2"]
    assert named("vera") == named("walt") == named("ben") == ["Cara Quiet", "Tape Quiet"]
    for level, logins in (("private", []), ("logins", ["walt"])):
        app.store.set_visibility_of([*keys, *scenes], level, logins, "ben")
        assert named("vera") == [None, None], level
        # Of Walt's photos only Ben, the keeper, is shown a guess: and that is who may see them.
        assert named("ben") == named("walt") == ["Cara Quiet", "Tape Quiet"], level
    app.store.set_visibility_of([*keys, *scenes], "private", [], "vera")
    assert named("ben") == named("walt") == named("vera") == [None, None]  # (Ben would be shown Vera's too)

    walt = calls["walt"]
    for n in range(3):
        key = _add(walt, base, f"g{n}.jpg", _jpeg("green", (64 + n, 48)))[1]["key"]
        one.look_at_all(linger=0)
        one._stop()
        app.faces.assign(_faces(app, key)[0]["id"], "Gone Girl", "walt")
        assert isinstance(_deleted(walt, base, "delete", key), list)
    last = _add(walt, base, "last.jpg", _jpeg("green"))[1]["key"]
    one.look_at_all(linger=0)
    assert [f["name"] for f in _faces(app, last)] == [None]


def test_it_begins_once_it_can_know_what_is_kept_back(looking, tmp_path, monkeypatch):
    """Not before the site has told it which faces are on which video; and where the
    videos can't be read, nobody is named and no photo's try is used up."""
    from homevideo.site import __main__ as command
    app, base, root, make = looking
    began = []

    def keep_looking(self):
        began.append(self.scene_files)

    def thread(target, daemon):
        return SimpleNamespace(start=lambda: target() if target.__name__ == "keep_looking" else None)
    monkeypatch.setattr(NewFaces, "keep_looking", keep_looking)
    monkeypatch.setattr(command, "serve", lambda app, host, port: None)
    monkeypatch.setattr(command, "threading", SimpleNamespace(Thread=thread))
    for name in ("videos", "new"):
        (tmp_path / name).mkdir()
    assert command.main(["serve", str(tmp_path / "videos"), "--db", str(tmp_path / "site2.db"), "--faces",
                         str(tmp_path / "faces2.db"), "--family-root", str(tmp_path / "new"),
                         "--face-models", str(tmp_path), "--map-tiles", "off"]) == 0
    assert began and began[0] is not None

    app.store.set_user("vera", "Vera", "testpassword")
    app.store.update_user("vera", is_admin=True)
    app.store.set_visibility_of(["scene:13:1"], "private", [], "vera")
    key = _add(_login(base, "walt"), base, "g.jpg", _jpeg("green"))[1]["key"]
    one = make()
    scenes, app.library.scenes = app.library.scenes, {}
    monkeypatch.setattr(app.library, "refresh", lambda: False)
    with pytest.raises(Trouble, match="videos"):
        one.look_at_all(linger=0)
    assert _faces(app, key) == [] and _look(app, key) is None
    app.library.scenes = scenes
    one.look_at_all(linger=0)
    assert len(_faces(app, key)) == 1


def test_deleted_for_good_takes_the_faces_along(looking, tmp_path):
    app, base, _, make = looking
    _known(app.faces, tmp_path, "Josephine Calloway", *RED)
    walt = _login(base, "walt")
    one = make()
    key, late = (_add(walt, base, f"{n}.jpg", _jpeg("red", (64 + i, 48)))[1]["key"] for i, n in enumerate("ab"))
    one._start()
    item = next(i for i in one._waiting() if f"photo:{i['id']}" == key)
    one._look(item)
    face = _faces(app, key)[0]
    app.faces.assign(face["id"], "Josephine Calloway", "walt")
    app.faces.assign(face["id"], "Secret Friend", "walt")
    with app.faces.connect(write=True) as db:
        secret, other = (app.faces.person_id(db, n, "walt") for n in ("Secret Friend", "Other Secret"))
    app.faces.merge_people(secret, other, "walt")
    app.faces.assign(face["id"], "Josephine Calloway", "walt")
    person = _faces(app, key)[0]["person_id"]
    app.faces.set_portrait(person, face["id"], "walt")
    app.faces.reject(face["id"], "walt")
    app.faces.assign(face["id"], "Josephine Calloway", "walt")
    assert isinstance(_deleted(walt, base, "delete", key), list)
    assert len(_faces(app, key)) == 1  # (put back, it has them still)
    app.added.erase("walt", [key])
    with app.faces.connect() as db:
        left = dict(db.execute("SELECT * FROM face WHERE id = ?", (face["id"],)).fetchone())
        assert left["embedding"] is None and left["person_id"] is None and left["deleted_at"] and left["x2"] == 0
        said = db.execute("SELECT * FROM face_history WHERE face_id = ?", (face["id"],)).fetchall()
        assert said and all(h["undone_at"] and h["old_person_id"] is h["new_person_id"] is None for h in said)
        for table in ("rejection", "rejection_history", "person_portrait"):
            assert not db.execute(f"SELECT 1 FROM {table} WHERE face_id = ?", (face["id"],)).fetchone(), table
        assert not db.execute("SELECT 1 FROM face_look WHERE media_id = ?", (int(key[6:]),)).fetchone()
    assert app.faces.portraits() == {}
    # What was done to them is told to nobody, nor can it be taken back.
    assert "Secret" not in json.dumps(_get(_login(base, "ben"), base + "/api/changes")[1])
    for batch in {h["batch"] for h in said}:
        app.faces.undo(batch, "ben")
    assert _faces(app, key) == []

    # Deleted while it was being looked at: nothing is written down.
    item = next(i for i in one._waiting() if f"photo:{i['id']}" == late)
    ask = one._ask

    def meanwhile(asked):
        said = ask(asked)
        assert said["faces"]
        assert isinstance(_deleted(walt, base, "delete", late), list)
        app.added.erase("walt", [late])
        return said
    one._ask = meanwhile
    one._look(item)
    assert _faces(app, late) == [] and one.waiting() == {}


def test_what_somebody_drew_stays_theirs(looking, tmp_path):
    app, base, _, make = looking
    _known(app.faces, tmp_path, "Josephine Calloway", *RED)
    ben = _login(base, "ben")
    drawn, wrong = (_add(ben, base, f"{n}.jpg", _jpeg("magenta", (64 + n, 48)))[1]["key"] for n in range(2))
    code, out = _post(ben, f"{base}/api/photo/{drawn[6:]}/faces", {"box": [.05, .05, .35, .6], "name": "Kate Calloway"})
    assert code == 200, out
    # Somebody else's box is Josephine already: the computer doesn't put them there twice.
    assert _post(ben, f"{base}/api/photo/{wrong[6:]}/faces",
                 {"box": [.7, .6, .95, .95], "name": "Josephine Calloway"})[0] == 200
    make().look_at_all(linger=0)
    kate, other = _faces(app, drawn)
    assert (kate["name"], kate["locked"], kate["drawn"]) == ("Kate Calloway", 1, 1) and kate["embedding"]
    assert other["name"] is None and len(_faces(app, drawn)) == 2
    assert [(f["name"], f["locked"]) for f in _faces(app, wrong)] == [
        (None, 0), (None, 0), ("Josephine Calloway", 1)]


def test_a_picture_that_ends_the_program_is_given_up(looking, monkeypatch, capsys):
    app, base, _, make = looking
    ben = _login(base, "ben")
    bad, good = (_add(ben, base, f"{c}.jpg", _jpeg(c))[1]["key"] for c in ("white", "green"))
    one = make()
    one.look_at_all(linger=0)
    assert len(_faces(app, good)) == 1 and _look(app, bad)["tries"] == 1  # (the next one is not held up)
    assert "ended" in _look(app, bad)["error"] and "ended" in capsys.readouterr().out
    assert one.waiting() == {int(bad[6:]): False} and one._next() is None  # not at once
    monkeypatch.setattr(newfaces, "AGAIN", 0.0)
    one.look_at_all(linger=0)
    assert _look(app, bad)["tries"] == newfaces.TRIES and one.waiting() == {int(bad[6:]): True}
    assert _get(ben, base + "/api/admin/status")[1]["busy"]["faces"] == {"waiting": 0, "failed": 1, "trouble": None}


def test_without_its_models_or_the_storage_no_photo_is_to_blame(looking, tmp_path, monkeypatch):
    app, base, root, make = looking
    ben = _login(base, "ben")
    key = _add(ben, base, "a.jpg", _jpeg("green"))[1]["key"]
    with pytest.raises(Trouble, match="doesn't start"):
        make("none").look_at_all(linger=0)
    with pytest.raises(Trouble, match="can't be started"):
        make(python=str(tmp_path / "no-python")).look_at_all(linger=0)
    assert _look(app, key) is None
    one = make()
    root.rename(tmp_path / "away")
    with pytest.raises(Trouble, match="storage"):
        one.look_at_all(linger=0)
    (tmp_path / "away").rename(root)
    assert _look(app, key) is None

    # As the site runs it: said on the Manage page, tried again, and then done.
    naps = []
    broken = make("none")

    def nap(secs):
        naps.append((secs, _get(ben, base + "/api/admin/status")[1]["busy"]["faces"]))
        broken.command = one.command
    broken._nap = nap
    monkeypatch.setattr(newfaces, "LINGER", 0)

    class Enough(Exception):
        pass

    def enough(wait=None):
        if naps:
            raise Enough
        return False
    real = broken.look_at_all
    broken.look_at_all = lambda: real(0)
    broken._wake.wait = enough
    with pytest.raises(Enough):
        broken.keep_looking()
    assert naps[0][0] == newfaces.REST and "doesn't start" in naps[0][1]["trouble"] and naps[0][1]["waiting"] == 1
    assert broken.trouble is None and len(_faces(app, key)) == 1


def test_one_look_for_a_raw_and_its_jpeg_and_a_frame_for_a_video(looking, tmp_path, monkeypatch):
    from homevideo.site import photos as pictures
    app, base, _, make = looking
    ben = _login(base, "ben")
    real = pictures.make_jpeg
    monkeypatch.setattr(pictures, "make_jpeg", lambda src, out, edge: real(src, out, edge) if src.suffix != ".arw"
                        else bool(out.write_bytes(_jpeg("green"))))
    monkeypatch.setattr("homevideo.site.added.dates_taken", lambda paths, **kw: {p: "2026-05-06 10:00:00+00" for p in paths})
    jpeg = _add(ben, base, "DSC1.JPG", _jpeg("green"))[1]["key"]
    raw = _add(ben, base, "DSC1.arw", b"II*\0 a raw file")[1]["key"]
    clip = _add(ben, base, "C1.mov", _movie(tmp_path))[1]["key"]
    one = make()
    asked = []
    one._ask = lambda what: asked.append(what["path"].rsplit("/", 1)[-1]) or {"faces": []}
    one.look_at_all(linger=0)
    assert asked == ["C1.mov", "DSC1.JPG"] and one.waiting() == {} and _look(app, raw)["tries"] == 0
    one._keep({"id": int(clip[6:]), "path": app.photos.catalog()[int(clip[6:])]["path"], "kind": "video"},
              [{"box": [.1, .1, .3, .5], "score": .9, "embedding": "AAAA", "person": None}])
    assert [f["frame_ms"] for f in _faces(app, clip)] == [new_photos.FRAME_MS] == [app.photos.COVER_MS]
    assert _look(app, jpeg)["done"] == 1


def test_what_came_from_an_icloud_is_left_alone(looking, tmp_path):
    app, base, _, make = looking
    data = _jpeg("green")
    head = hashlib.sha256(data).hexdigest()

    def fetch(path, _):
        path.write_bytes(data)
        return {"size": len(data), "head": head, "pieces": [[len(data), head]]}
    before = app.added.bring("walt", "IMG_1.jpg", len(data), None, fetch)["key"]
    with app.faces.connect(write=True) as db:
        db.execute("DELETE FROM face_look")  # (as it was before such photos were noted)
    here = [int(before[6:]), 99999]

    def brought(owner):
        if owner == "walt" and here is None:
            raise OSError("no such thing")
        return here if owner == "walt" else []
    one = make(icloud=SimpleNamespace(photos_brought=brought))
    data = _jpeg("green", (80, 60))
    head = hashlib.sha256(data).hexdigest()
    after = app.added.bring("walt", "IMG_2.jpg", len(data), None, fetch)["key"]
    assert _look(app, after)["done"] == 1 and one._wake.is_set() is False
    # When it can't be read what came that way, his photos wait, and nobody else's do.
    here, was = None, here
    bens = _add(_login(base, "ben"), base, "b.jpg", _jpeg("green"))[1]["key"]
    one._wake.wait = lambda wait: (_ for _ in ()).throw(KeyboardInterrupt) if wait == newfaces.LOOK else False
    with pytest.raises(KeyboardInterrupt):
        one.keep_looking()
    assert one.waiting() == {int(before[6:]): False} and len(_faces(app, bens)) == 1
    here = was
    with pytest.raises(KeyboardInterrupt):
        one.keep_looking()
    assert one.waiting() == {} and _look(app, before)["done"] == 1 and _faces(app, before) == []
    assert one._held == set()


def test_cut_off_by_a_restart(looking, capsys):
    """A photo the site stopped at is looked at at once the next time, and once only; one that
    was given up gets another try."""
    app, base, _, make = looking
    ben = _login(base, "ben")
    key, old = (_add(ben, base, f"{n}.jpg", _jpeg("green", (60 + n, 48)))[1]["key"] for n in range(2))
    with app.faces.connect(write=True) as db:
        db.execute("INSERT INTO face_look VALUES (?, 'ben', ?, 0, 0, 'no answer')", (int(old[6:]), newfaces.TRIES))

    def stopped(asked):
        raise KeyboardInterrupt
    for n in (1, 2):
        one = make()
        one._ask = stopped
        one._first()
        assert one._next()["id"] == int((key if n == 1 else old)[6:])
        if n == 1:
            with pytest.raises(KeyboardInterrupt):
                one.look_at_all(linger=0)
            one = make()
            one._first()
            assert one._next()["id"] == int(key[6:])
            one._ask = stopped
            with pytest.raises(KeyboardInterrupt):
                one.look_at_all(linger=0)
    one = make()
    one._first()
    one._first()
    one.look_at_all(linger=0)
    assert len(_faces(app, old)) == 1 and one.waiting() == {int(key[6:]): False}


def test_a_box_around_two_people(looking, tmp_path):
    """Nobody can say which of the two it names, so neither teaches what that one looks like."""
    app, base, _, make = looking
    ben = _login(base, "ben")
    key = _add(ben, base, "two.jpg", _jpeg("magenta"))[1]["key"]
    assert _post(ben, f"{base}/api/photo/{key[6:]}/faces", {"box": [.08, .08, .72, .52], "name": "Kate Calloway"})[0] == 200
    make().look_at_all(linger=0)
    found = _faces(app, key)
    assert sorted((f["name"] or "", f["embedding"] is not None) for f in found) == [("", True), ("Kate Calloway", False)]


def test_a_library_that_was_never_added_to(tmp_path):
    """A database as it was before there was such a thing, opened read only."""
    store = FaceStore(tmp_path / "faces.db")
    with store.connect() as db:
        db.execute("DROP TABLE face_look")
    from homevideo.faces.cluster import gallery
    assert len(gallery(tmp_path / "faces.db")["names"]) == 0
    FaceStore(tmp_path / "faces.db")
    assert len(gallery(tmp_path / "faces.db")["names"]) == 0
