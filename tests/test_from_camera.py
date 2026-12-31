"""camera/ (Go: photos from a camera to the site, by themselves) sends to the real site, and what
the site does with a camera's own kinds of files."""

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_added import _add, _jpeg, _post, _seen, adding  # noqa: F401  (fixture)
from test_site_visibility import _login, site  # noqa: F401  (fixture)

from homevideo.site import added as added_mod

CAMERA = Path(__file__).resolve().parents[1] / "camera"
RAW = b"II*\x00" + b"nothing here can open this" * 500


def test_a_raw_is_kept_but_not_shown_twice(adding, monkeypatch):
    app, base, root = adding
    call = _login(base, "ben")
    others = root / "ben" / "Other files"

    def send(name, data, **more):
        code, out = _post(call, f"{base}/api/add", {"name": name, "size": len(data), "level": "private", **more})
        assert code == 200, out
        assert _post(call, f"{base}/api/add/{out['id']}?at=0", raw=data)[0] == 200
        code, said = _post(call, f"{base}/api/add/{out['id']}/finish")
        # (Nothing here opens it: that may pass, so whoever sent it says when it is only to be kept.)
        return (code, said) if code != 415 else _post(call, f"{base}/api/add/{out['id']}/finish", {"aside": True})
    # Beside its JPEG: only kept, and once, also when the answer got lost and it is sent again.
    monkeypatch.setattr(added_mod.pictures, "make_jpeg", lambda *a: pytest.fail("nobody has to open it"))
    for _ in range(2):
        assert send("DSC00001.ARW", RAW, aside=True) == (200, {"aside": True})
    assert [p.name for p in others.iterdir()] == ["DSC00001.ARW"]
    assert (others / "DSC00001.ARW").read_bytes() == RAW
    monkeypatch.undo()
    # Alone, and nothing here opens it: kept too. A picture that can't be opened is still refused.
    assert send("DSC00002.ARW", RAW + b"2") == (200, {"aside": True})
    assert send("DSC00002.HIF", RAW, aside=True)[0] == 415
    before = set(_seen(call, base))
    # Alone, and this computer can open it: a photo like any other.
    monkeypatch.setattr(added_mod.pictures, "make_jpeg", lambda src, out, edge: out.write_bytes(_jpeg()) > 0)
    code, out = send("DSC00003.ARW", RAW + b"3")
    assert code == 200 and set(_seen(call, base)) - before == {out["key"]}
    assert not any((root / added_mod.SENDING).glob("*/data")) or send("x.ARW", RAW)[0] == 200
    # The Add page doesn't offer them.
    assert not any(added_mod.RAW_EXT & set(kinds) for kinds in app.added.said()["kinds"].values())
    assert _post(call, f"{base}/api/add", {"name": "x.exe", "size": 5, "level": "private"})[0] == 415


@pytest.mark.skipif(not shutil.which("go"), reason="needs Go")
def test_camera_program_sends_to_the_site(adding, tmp_path, monkeypatch):
    app, base, root = adding
    monkeypatch.setattr(added_mod, "PIECE", 1000)  # (many pieces)
    call = _login(base, "ben")
    before = set(_seen(call, base))
    assert app.store.keeper() == "ben"  # (so nobody else sees them)
    # (One of them was begun on the Add page, for everyone, and never finished: it is private now.)
    picture = _jpeg("green", (900, 700))
    code, half = _post(call, f"{base}/api/add", {"name": "DSC00001.JPG", "size": len(picture), "level": "family",
                                                 "head": hashlib.sha256(picture).hexdigest()})
    assert code == 200 and _post(call, f"{base}/api/add/{half['id']}?at=0", raw=picture[:1000])[0] == 200
    files = {"DSC00001.JPG": _jpeg("green", (900, 700)), "beside.ARW": RAW, "alone.ARW": RAW + b"4"}
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    run = subprocess.run(["go", "test", "-count=1", "-run", "TestRealSite", "-v", "."], cwd=CAMERA, text=True,
                         capture_output=True, env={**os.environ, "FROM_CAMERA_SITE": base, "FROM_CAMERA_LOGIN": "ben",
                                                   "FROM_CAMERA_KEEPER": "",
                                                   "FROM_CAMERA_PASSWORD": "testpassword",
                                                   "FROM_CAMERA_FILES": os.pathsep.join(str(tmp_path / n) for n in files)})
    assert run.returncode == 0 and "SKIP" not in run.stdout, run.stdout + run.stderr
    new = set(_seen(call, base)) - before
    assert len(new) == 1
    assert app.store.visibility().get(new.pop(), {}).get("level", "private") == "private"
    assert (root / "ben" / "Other files" / "beside.ARW").read_bytes() == RAW
    assert (root / "ben" / "Other files" / "alone.ARW").read_bytes() == files["alone.ARW"]
    assert next(root.glob("ben/Photos and videos/*/DSC00001.JPG")).read_bytes() == files["DSC00001.JPG"]


def test_who_else_sees_it_is_said_at_sign_in(adding):
    app, base, _ = adding
    keeper = app.store.keeper()
    assert keeper != "walt" and app.can_add(app.store.get_user("walt"))
    for name in (keeper, "walt"):
        said = _post(_login(base, name), f"{base}/api/login", {"username": name, "password": "testpassword"})[1]
        assert said["keeper"] == (None if name == keeper else next(
            u["display_name"] for u in app.store.users() if u["username"] == keeper))
