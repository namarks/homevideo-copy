"""A daily copy of someone's iCloud photos: signing in without this server ever seeing the
password, what is kept of it and how it goes away again, and photos that arrive once, whole
and theirs alone. (The program that talks to Apple: test_site_icloud_helper.py.)"""

import json
import shutil
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
from conftest import needs_ffmpeg
from test_site import _client, lib  # noqa: F401  (fixture)
from test_site_added import _add, _jpeg, _movie, _post, _seen, adding  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import added as added_mod
from homevideo.site import icloud as icloud_mod
from homevideo.site.icloud import ICloud, hours, masked

SITE = Path(icloud_mod.__file__).parent
A, PROOF = "B" * 344, "C" * 43 + "="


@pytest.fixture
def cloud(adding, tmp_path, monkeypatch):  # noqa: F811
    app, base, root = adding
    keep = tmp_path / "signins"
    helper = tmp_path / "helper.py"
    shutil.copy(Path(__file__).with_name("icloud_pretend_helper.py"), helper)
    monkeypatch.setattr(icloud_mod, "HELPER", helper)
    monkeypatch.setattr(icloud_mod, "OWN_FREE", 1)  # (whatever the machine that runs this has)
    app.icloud = ICloud(keep, Path(sys.executable), app.added, {"walt"}, (0, 24))

    def plan(*photos, **more):
        (tmp_path / "pretend.json").write_text(json.dumps({"photos": photos, **more}))
    plan()
    return app, base, root, plan


def _sign_in(call, base, code="123456"):
    url = f"{base}/api/icloud"
    said = _post(call, f"{url}/start", {"apple_id": " walt@example.com ", "a": A})[1]
    if said["need"] == "a":
        said = _post(call, f"{url}/{said['id']}", {"a": A})[1]
    said = _post(call, f"{url}/{said['id']}", {"m1": PROOF, "m2": PROOF})[1]
    return _post(call, f"{url}/{said['id']}", {"code": code}) if "need" in said else (0, said)


def _photo(folder, number, name, data, half=None, **more):
    (folder / f"file{number}").write_bytes(data)
    if half:
        (folder / f"half{number}").write_bytes(half)
    return {"id": str(number), "name": name, "file": f"file{number}", **({"half": f"half{number}"} if half else {}), **more}


def test_nobody_sees_it_who_may_not_have_it(cloud):
    app, base, _, _ = cloud
    walt, flora = _login(base, "walt"), _login(base, "flora")
    for url in ("/icloud", "/api/icloud"):
        assert walt(base + url)[0] == 200 and flora(base + url)[0] == 404 and _client()(base + url)[0] == 401
    assert _post(flora, f"{base}/api/icloud/start", {"apple_id": "a@example.com", "a": A})[0] == 404
    assert _get(walt, f"{base}/api/library")[1]["icloud"] == {"can": True, "stopped": []}
    assert _get(flora, f"{base}/api/library")[1]["icloud"]["can"] is False
    app.icloud = None  # (as it is until somebody turns it on)
    assert walt(f"{base}/icloud")[0] == 404 and walt(f"{base}/api/icloud")[0] == 404
    assert _post(walt, f"{base}/api/icloud/start", {})[0] == 404
    assert "icloud" not in _get(walt, f"{base}/api/library")[1]


def test_the_page_can_talk_to_nobody_else(cloud):
    _, base, _, _ = cloud
    _, headers, body = _login(base, "walt")(f"{base}/icloud")
    rules = headers["Content-Security-Policy"]
    assert "default-src 'none'" in rules and "connect-src 'self'" in rules and "form-action 'none'" in rules
    assert "frame-ancestors 'none'" in rules and "unsafe" not in rules and headers["Cache-Control"] == "no-store"
    assert b"<form" not in body and b"http" not in body
    # Never without those rules.
    assert _login(base, "walt")(f"{base}/static/icloud.html")[0] == 404
    # The password is read in one place, and only ever handed to srp.js.
    script = (SITE / "static" / "icloud.js").read_text()
    assert script.count('$("secret").value;') == 1 and "prove(name, password, me" in script
    for word in ("localStorage", "sessionStorage", "innerHTML", "console."):
        assert word not in script + (SITE / "static" / "srp.js").read_text()


def test_signing_in_and_disconnecting(cloud, tmp_path, capfd):
    app, base, _, plan = cloud
    plan(again=True)
    walt = _login(base, "walt")
    assert _post(walt, f"{base}/api/icloud/start", {"apple_id": "walt", "a": A})[0] == 400
    code, said = _sign_in(walt, base, "111111")
    assert code == 200 and said["wrong"]
    assert _post(walt, f"{base}/api/icloud/{said['id']}", {"code": "12"})[0] == 400
    assert _post(walt, f"{base}/api/icloud/{'0' * 32}", {"code": "123456"})[0] == 410
    assert _post(walt, f"{base}/api/icloud/{said['id']}", {"code": "123 456".replace(" ", "")})[1] == {"done": True, "photos": 0}
    me = _get(walt, f"{base}/api/icloud")[1]
    assert me["state"] == "waiting" and me["account"] == "w•••@example.com" and "apple_id" not in me
    # What is kept is for this computer's user only, and outside the family's files.
    kept = [p for p in app.icloud.root.rglob("*")]
    assert {p.name for p in kept if p.is_file()} == {"state.json", "session"}
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o700 for p in [app.icloud.root, *kept] if p.is_dir())
    assert stat.S_IMODE(next(p for p in kept if p.name == "state.json").stat().st_mode) == 0o600
    # Signing out: at Apple, and here whatever Apple says.
    plan(out=False)
    assert _post(walt, f"{base}/api/icloud/disconnect", {})[1] == {"told": False}
    assert [p.name for p in app.icloud.root.rglob("*") if p.is_file()] == ["state.json"]
    assert "example.com" not in next(app.icloud.root.rglob("state.json")).read_text()
    assert _get(walt, f"{base}/api/icloud")[1]["state"] == "off"
    said = "".join(capfd.readouterr())
    assert "example" not in said and "123456" not in said


def test_a_sign_in_that_fails_leaves_the_old_one(cloud):
    app, base, _, plan = cloud
    walt = _login(base, "walt")
    assert _sign_in(walt, base)[1]["done"]
    plan(refuse="wrong")
    said = _post(walt, f"{base}/api/icloud/start", {"apple_id": "walt@example.com", "a": A})[1]
    code, out = _post(walt, f"{base}/api/icloud/{said['id']}", {"m1": PROOF, "m2": PROOF})
    assert code == 422 and "isn't right" in out["error"]
    assert app.icloud.connected("walt") and not list(app.icloud.root.glob("*/new-*"))
    # Called off halfway: nothing of it is left.
    said = _post(walt, f"{base}/api/icloud/start", {"apple_id": "walt@example.com", "a": A})[1]
    assert _post(walt, f"{base}/api/icloud/cancel", {})[0] == 200
    assert not list(app.icloud.root.glob("*/new-*")) and not app.icloud._signing
    # Apple locks an account that is tried too often.
    codes = [_post(walt, f"{base}/api/icloud/start", {"apple_id": "walt@example.com", "a": A})[0] for _ in range(6)]
    assert codes[-1] == 429
    app.icloud.cancel("walt")


@needs_ffmpeg
def test_photos_arrive_once_and_are_theirs_alone(cloud, tmp_path, monkeypatch):
    app, base, root, plan = cloud
    walt, flora = _login(base, "walt"), _login(base, "flora")
    by_hand = _add(walt, base, "sent before.jpg", _jpeg("green"))[1]["key"]
    movie = _movie(tmp_path)
    photos = [_photo(tmp_path, 1, "IMG_1.jpg", _jpeg("red"), half=movie),
              _photo(tmp_path, 2, "IMG_2.jpg", _jpeg("green")),
              _photo(tmp_path, 3, "IMG_3.DNG", b"a camera's own file"),
              _photo(tmp_path, 4, "IMG_1.mov", movie),
              _photo(tmp_path, 5, "IMG_5.jpg", _jpeg("blue"), lost=True),
              _photo(tmp_path, 6, "IMG_6.jpg", b"no picture at all")]
    monkeypatch.setattr(icloud_mod, "LOOKS", 1)
    plan(*photos)
    _sign_in(walt, base)
    assert app.icloud.due() == "walt"
    app.icloud.copy("walt")
    here = _seen(walt, base)
    assert len(here) == 3 and by_hand in here  # (the one sent before is not here twice)
    assert not set(here) & set(_seen(flora, base))
    owners = app.store.owners()
    assert all(owners[k] == "walt" for k in here)
    names = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    year = "walt/Photos and videos/2019"
    assert {f"{year}/IMG_1.jpg", f"{year}/IMG_1_HEVC.MOV", f"{year}/IMG_1.mov",
            "walt/Other files/IMG_3.DNG", "walt/Other files/IMG_6.jpg"} <= names
    assert not [p for p in (root / ".sending").iterdir()]
    # The moving half is no video of its own, but moves the picture.
    still = next(k for k in here if app.photos.catalog()[int(k[6:])]["path"].endswith("IMG_1.jpg"))
    assert app.photos._build()[int(still[6:])]["live"].endswith("IMG_1_HEVC.MOV")
    me = _get(walt, f"{base}/api/icloud")[1]
    assert (me["state"], me["whole"], me["kept"], me["aside"], me["missing"]) == ("on", True, 5, 2, 1)
    assert app.icloud.due() is None  # (until tomorrow)
    assert sorted(app.icloud.photos_brought("walt")) == sorted(int(k[6:]) for k in here)
    assert app.icloud.photos_brought("flora") == []
    # Again: only what is missing is asked for.
    (tmp_path / "heard").unlink()
    app.icloud.copy("walt")
    heard = [json.loads(x) for x in (tmp_path / "heard").read_text().splitlines()]
    assert [h["get"] for h in heard if "get" in h] == ["photo"] and len(_seen(walt, base)) == 3
    # Deleted here, it stays gone, moving half and all.
    for do in ("delete", "erase"):
        assert _post(walt, f"{base}/api/deleted", {"items": [still], "do": do})[0] == 200
    assert not (root / year / "IMG_1_HEVC.MOV").exists() and (root / year / "IMG_1.mov").exists()
    app.icloud.copy("walt")
    assert still not in _seen(walt, base) and len(_seen(walt, base)) == 2


@needs_ffmpeg
def test_a_moving_half_is_never_another_pictures(cloud, tmp_path):
    app, base, root, plan = cloud
    walt, movie = _login(base, "walt"), _movie(tmp_path)
    _add(walt, base, "IMG_1.jpg", _jpeg("green"))
    folder = next(root.rglob("IMG_1.jpg")).parent
    plan(_photo(tmp_path, 1, "IMG_1.jpeg", _jpeg("red"), half=movie))
    _sign_in(walt, base)
    app.icloud.copy("walt")
    new = [p for p in root.rglob("*") if p.is_file() and p.parent != folder or p.suffix == ".jpeg"]
    assert new
    lives = [p for p in app.photos._build().values() if p.get("live")]
    assert [Path(p["path"]).suffix for p in lives] == [".jpeg"]


def test_a_sign_in_that_ran_out_is_said(cloud):
    app, base, _, plan = cloud
    app.store.update_user("flora", can_edit=True)
    walt, ben = _login(base, "walt"), _login(base, "ben")
    _sign_in(walt, base)
    plan(failed="apple")  # (Apple having a bad day is not that)
    app.icloud.copy("walt")
    assert _get(walt, f"{base}/api/icloud")[1]["state"] == "waiting" and app.icloud.due() is None
    plan(failed="expired")
    app.icloud.copy("walt")
    assert _get(walt, f"{base}/api/icloud")[1]["state"] == "expired" and app.icloud.due() is None
    stopped = _get(walt, f"{base}/api/library")[1]["icloud"]["stopped"]
    assert [(s["you"], s["state"]) for s in stopped] == [(True, "expired")]
    # Who looks after the server hears it too; nobody else does.
    assert app.store.keeper() == "ben"
    assert [(s["you"], s["state"]) for s in _get(ben, f"{base}/api/library")[1]["icloud"]["stopped"]] == [(False, "expired")]
    assert _get(_login(base, "flora"), f"{base}/api/library")[1]["icloud"]["stopped"] == []
    plan()
    assert _sign_in(walt, base)[1]["done"]
    assert _get(walt, f"{base}/api/icloud")[1]["state"] == "waiting" and app.icloud.due() == "walt"


@needs_ffmpeg
def test_disconnecting_does_not_wait_for_a_copy(cloud, tmp_path):
    app, base, _, plan = cloud
    walt = _login(base, "walt")
    plan(_photo(tmp_path, 1, "IMG_1.jpg", _jpeg(), slow=30))
    _sign_in(walt, base)
    copying = threading.Thread(target=app.icloud.copy, args=("walt",))
    copying.start()
    while not (app.icloud._at_work and "get" in (tmp_path / "heard").read_text()):
        time.sleep(0.05)
    start = time.monotonic()
    plan()
    assert _post(walt, f"{base}/api/icloud/disconnect", {})[1] == {"told": True}
    copying.join(5)
    assert time.monotonic() - start < 10 and not copying.is_alive()
    assert not app.icloud.connected("walt") and _get(walt, f"{base}/api/icloud")[1]["state"] == "off"


def test_a_login_that_is_turned_off_leaves_no_sign_in(cloud):
    app, base, _, _ = cloud
    _sign_in(_login(base, "walt"), base)
    app.store.update_user("walt", disabled=True)
    assert app.icloud.due() is None
    app.icloud.leave_out()
    assert not app.icloud.connected("walt")
    # Nor does one that may not have it any more, and couldn't disconnect it.
    app.store.update_user("walt", disabled=False)
    _sign_in(_login(base, "walt"), base)
    app.icloud.logins = set()
    app.icloud.leave_out()
    assert not list(app.icloud.root.rglob("session"))


@needs_ffmpeg
def test_nobody_waits_for_somebody_elses_copy(cloud, tmp_path):
    app, base, _, plan = cloud
    app.store.update_user("flora", can_edit=True)
    app.icloud.logins = {"walt", "flora"}
    walt, flora = _login(base, "walt"), _login(base, "flora")
    plan(_photo(tmp_path, 1, "IMG_1.jpg", _jpeg(), slow=6))
    _sign_in(walt, base)
    copying = threading.Thread(target=app.icloud.copy, args=("walt",))
    copying.start()
    while not app.icloud._at_work:
        time.sleep(0.05)
    assert _sign_in(flora, base)[1]["done"] and app.icloud.connected("flora")
    assert _post(flora, f"{base}/api/icloud/disconnect", {})[0] == 200 and copying.is_alive()
    copying.join(20)
    assert len(_seen(walt, base)) == 1


def test_two_starts_at_once_leave_one(cloud):
    app, base, _, _ = cloud
    walt = _login(base, "walt")
    going = [threading.Thread(target=_post, args=(walt, f"{base}/api/icloud/start",
                                                  {"apple_id": "walt@example.com", "a": A})) for _ in range(5)]
    for t in going:
        t.start()
    for t in going:
        t.join(20)
    assert len(app.icloud._signing) == 1 and len(list(app.icloud.root.glob("*/new-*"))) == 1
    app.icloud.cancel("walt")
    assert not list(app.icloud.root.glob("*/new-*"))


def test_a_sign_in_nobody_could_end_is_not_left(cloud, monkeypatch):
    app, base, _, _ = cloud
    walt = _login(base, "walt")

    def full(*args, **kw):
        raise OSError("no room")
    note = app.icloud._note
    monkeypatch.setattr(app.icloud, "_note", full)
    assert _sign_in(walt, base)[0] == 503
    assert not [p for p in app.icloud.root.rglob("*") if p.is_file()]
    monkeypatch.setattr(app.icloud, "_note", note)
    (app.icloud._folder("walt") / "session").mkdir()  # (as if the site had stopped just then)
    app.icloud._clean()
    assert not list(app.icloud.root.rglob("session"))


@needs_ffmpeg
def test_what_goes_wrong_is_tried_again(cloud, tmp_path, monkeypatch):
    app, base, root, plan = cloud
    walt = _login(base, "walt")
    plan({"id": "0", "odd": True}, _photo(tmp_path, 1, "IMG_1.jpg", _jpeg()))
    _sign_in(walt, base)
    # A converter that fails for a moment doesn't put a good photo aside.
    make = added_mod.pictures.make_jpeg
    monkeypatch.setattr(added_mod.pictures, "make_jpeg", lambda *a: False)
    app.icloud.copy("walt")
    assert _seen(walt, base) == {} and not (root / "walt" / "Other files").exists()
    monkeypatch.setattr(added_mod.pictures, "make_jpeg", make)
    app.icloud.copy("walt")
    me = _get(walt, f"{base}/api/icloud")[1]
    assert len(_seen(walt, base)) == 1 and (me["kept"], me["missing"], me["whole"]) == (1, 1, True)
    # One that goes wrong every time holds up none that come after it.
    plan(_photo(tmp_path, 2, "IMG_2.jpg", _jpeg("blue")), _photo(tmp_path, 3, "IMG_3.jpg", _jpeg("green")))
    put = app.added._put
    monkeypatch.setattr(app.added, "_put", lambda folder, about: put(folder, about)
                        if about["name"] != "IMG_2.jpg" else (_ for _ in ()).throw(FileNotFoundError()))
    app.icloud.copy("walt")
    assert len(_seen(walt, base)) == 2 and not [p for p in (root / ".sending").iterdir()]
    # Whatever happens, it waits before the next try, and nobody else's turn is lost.
    monkeypatch.setattr(app.icloud, "_one", lambda *a: 1 / 0)
    app.icloud._note("walt", whole=False)
    app.icloud.copy("walt")
    assert app.icloud.due() is None


@needs_ffmpeg
@pytest.mark.parametrize("part", ["photo", "motion"])
def test_a_file_damaged_on_the_disk_is_not_kept(cloud, tmp_path, part):
    app, base, root, plan = cloud
    walt = _login(base, "walt")
    plan(_photo(tmp_path, 1, "IMG_1.jpg", _jpeg(), half=_movie(tmp_path), damaged=part))
    _sign_in(walt, base)
    app.icloud.copy("walt")
    assert _seen(walt, base) == {} and not [p for p in root.rglob("*") if p.is_file()]
    assert _get(walt, f"{base}/api/icloud")[1]["missing"] == 1


@needs_ffmpeg
@pytest.mark.parametrize("short", ["own", "storage"])
def test_copying_stops_when_a_disk_runs_low(cloud, tmp_path, monkeypatch, short):
    app, base, root, plan = cloud
    walt, ben = _login(base, "walt"), _login(base, "ben")
    plan(*(_photo(tmp_path, n, f"IMG_{n}.jpg", _jpeg(c)) for n, c in ((1, "red"), (2, "blue"), (3, "green"))))
    _sign_in(walt, base)
    if short == "own":  # (enough for one more)
        left = iter([icloud_mod.OWN_FREE])
        monkeypatch.setattr(app.icloud, "own_room", lambda: next(left, icloud_mod.OWN_FREE - 1))
    else:
        app.added.min_free = 1 << 60
    app.icloud.copy("walt")
    assert len(_seen(walt, base)) == (short == "own")
    assert not [p for p in root.rglob("*") if p.is_file() and ".sending" in p.parts]
    me = _get(walt, f"{base}/api/icloud")[1]
    assert (me["state"], me["full"], me["missing"]) == ("stuck", True, 0) and app.icloud.due() is None
    assert _get(ben, f"{base}/api/library")[1]["icloud"]["stopped"][0]["full"] is True
    # Room again: it goes on where it was.
    monkeypatch.setattr(app.icloud, "own_room", lambda: icloud_mod.OWN_FREE)
    app.added.min_free = 0
    app.icloud.copy("walt")
    me = _get(walt, f"{base}/api/icloud")[1]
    assert len(_seen(walt, base)) == 3 and (me["state"], me["full"]) == ("on", False)


def test_what_is_free_here(cloud):
    assert 0 < cloud[0].icloud.own_room() <= shutil.disk_usage(cloud[0].icloud.root).total


@needs_ffmpeg
def test_cut_off_between_the_two_halves(cloud, tmp_path, monkeypatch):
    app, base, root, plan = cloud
    walt = _login(base, "walt")
    plan(_photo(tmp_path, 1, "IMG_1.jpg", _jpeg(), half=_movie(tmp_path)))
    _sign_in(walt, base)
    rename = Path.rename

    def cut(self, to):
        if self.name == "data" and Path(to).name == "IMG_1.jpg":
            raise OSError("gone")
        return rename(self, to)
    monkeypatch.setattr(Path, "rename", cut)
    app.icloud.copy("walt")
    assert _seen(walt, base) == {}
    # What is added meanwhile gets neither the name nor the half, and takes nothing's place.
    _add(walt, base, "IMG_1.jpeg", _jpeg("blue"), "family")
    monkeypatch.setattr(Path, "rename", rename)
    app.icloud.copy("walt")
    found = {Path(p["path"]).name: bool(p.get("live")) for p in app.photos._build().values() if "family" in p["path"]}
    assert sorted(found.values()) == [False, True] and not found[next(n for n in found if n.endswith("jpeg"))]
    assert len([p for p in root.rglob("*") if p.is_file()]) == 3


@needs_ffmpeg
def test_a_shared_still_does_not_start_to_move(cloud, tmp_path):
    app, base, root, plan = cloud
    walt = _login(base, "walt")
    _add(walt, base, "shared.jpg", _jpeg("green"), "family")
    _add(walt, base, "own.jpg", _jpeg("blue"))
    movie = _movie(tmp_path)
    plan(_photo(tmp_path, 1, "IMG_1.jpg", _jpeg("green"), half=movie),
         _photo(tmp_path, 2, "IMG_2.jpg", _jpeg("blue"), half=movie))
    _sign_in(walt, base)
    app.icloud.copy("walt")
    lives = [Path(p["path"]).name for p in app.photos._build().values() if p.get("live")]
    assert lives == ["own.jpg"]
    assert (root / "walt" / "Other files" / "IMG_1_HEVC.MOV").exists()


@needs_ffmpeg
def test_names_that_look_like_a_moving_half(cloud, tmp_path):
    app, base, _, plan = cloud
    walt, movie = _login(base, "walt"), _movie(tmp_path)
    plan(_photo(tmp_path, 1, "IMG_1.jpg", _jpeg("red"), half=movie),
         _photo(tmp_path, 2, "IMG_1_HEVC.jpg", _jpeg("blue")),
         _photo(tmp_path, 3, "IMG_1_hevc.png", b"not a picture", half=movie),
         _photo(tmp_path, 4, "../../IMG_9_HEVC.jpg", _jpeg("green"), half=movie))
    _sign_in(walt, base)
    app.icloud.copy("walt")
    found = {Path(p["path"]).name: Path(p["live"]).name if p.get("live") else None
             for p in app.photos._build().values() if "family" in p["path"]}
    assert found == {"IMG_1.jpg": "IMG_1_HEVC.MOV", "IMG_1_HEVC (2).jpg": None,
                     "-..-IMG_9_HEVC.jpg": "-..-IMG_9_HEVC.MOV"}


@needs_ffmpeg
def test_turning_a_login_off_stops_its_copy(cloud, tmp_path):
    app, base, _, plan = cloud
    _sign_in(_login(base, "walt"), base)
    plan(_photo(tmp_path, 1, "IMG_1.jpg", _jpeg(), slow=30))
    copying = threading.Thread(target=app.icloud.copy, args=("walt",))
    copying.start()
    while not app.icloud._at_work:
        time.sleep(0.05)
    app.store.update_user("walt", disabled=True)
    app.icloud.leave_out()
    copying.join(10)
    assert not copying.is_alive() and not list(app.icloud.root.rglob("session"))


def test_never_on_the_familys_storage(cloud, tmp_path):
    app, _, root, _ = cloud
    with pytest.raises(ValueError):
        ICloud(root / "signins", Path(sys.executable), app.added, {"walt"})


def test_words():
    assert masked("walt@example.com") == "w•••@example.com"
    assert hours("9-21") == (9, 21)
    for bad in ("21-9", "x", "9-25"):
        with pytest.raises(ValueError):
            hours(bad)


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_the_browsers_proof():
    """srp.js against numbers worked out by the library that the server uses (made-up
    password, fixed random numbers): what Apple checks is exactly this."""
    known = json.loads((Path(__file__).with_name("icloud_proofs.json")).read_text())
    code = f"""import {{ begin, prove, sent }} from "{(SITE / 'static' / 'srp.js').as_uri()}";
      for (const k of {json.dumps(known)}) {{
        const me = begin(Uint8Array.from(k.random.match(/../g), h => parseInt(h, 16)));
        console.log(JSON.stringify({{ a: sent(me), ...await prove(k.name, k.password, me, k.question) }}));
      }}"""
    out = subprocess.run(["node", "--input-type=module", "-e", code], capture_output=True, text=True, check=True)
    assert [json.loads(x) for x in out.stdout.splitlines()] == [k["answer"] for k in known]
