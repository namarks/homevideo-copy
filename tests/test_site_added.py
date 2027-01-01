"""What anyone in the family adds from the website: theirs alone from the first moment,
seen by whom they chose, and never lost or doubled on the way."""

import hashlib
import io
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from conftest import needs_ffmpeg
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import added as added_mod
from homevideo.site import photos as photos_mod
from homevideo.site.added import Added, file_name, jpeg_size, kind_of
from homevideo.site.understanding import beside, connect, coverage


def _jpeg(color="red", size=(64, 48)) -> bytes:
    image = pytest.importorskip("PIL.Image")
    out = io.BytesIO()
    image.new("RGB", size, color).save(out, "JPEG")
    return out.getvalue()


def _movie(folder) -> bytes:
    out = folder / "movie-made-for-a-test.mov"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc=s=160x120:d=1:r=10", "-pix_fmt", "yuv420p", str(out)], check=True)
    return out.read_bytes()


@pytest.fixture
def adding(site, tmp_path):  # noqa: F811
    base, app, ids = site
    root = tmp_path / "family"
    root.mkdir()
    app.photos.roots.append(root.resolve())
    if app.items is None:
        from homevideo.site.items import Items
        app.items = Items(app.store, [], tmp_path / "cache")
    app.items.roots.append(root.resolve())
    app.added = Added(root, app.store, app.faces, app.photos, min_free=0, items=app.items)
    # (Each test says itself when a video's copy is made: test_a_video_that_just_came…)
    app.photos.make_ready = lambda media_id: None
    app.photos.catalog()
    return app, base, root


def _post(call, url, body=None, raw=None, method="POST"):
    code, _, out = call(url, method, raw if raw is not None else (body if body is not None else {}))
    return code, json.loads(out)


def _add(call, base, name, data, level="private", logins=(), piece=1 << 20):
    head = hashlib.sha256(data[:1 << 20]).hexdigest()
    code, out = _post(call, f"{base}/api/add", {"name": name, "size": len(data), "head": head,
                                                "level": level, "logins": list(logins)})
    if out.get("look"):
        code, out = _post(call, f"{base}/api/add", {"name": name, "size": len(data), "head": head, "level": level,
                                                    "logins": list(logins), "sha256": hashlib.sha256(data).hexdigest()})
    if code != 200 or "key" in out:
        return code, out
    at = out["have"]
    while at < len(data):
        code, got = _post(call, f"{base}/api/add/{out['id']}?at={at}", raw=data[at:at + piece])
        assert code == 200, got
        at = got["have"]
    return _post(call, f"{base}/api/add/{out['id']}/finish")


def _seen(call, base):
    return {i["key"]: i for i in _get(call, f"{base}/api/items")[1]["items"]}


def test_names():
    assert file_name("../../etc/pass wd.pdf") == "-..-etc-pass wd.pdf"
    assert file_name("  .hidden\x00.jpg") == "hidden.jpg"
    assert file_name("") == file_name(None) == file_name("..") == ""
    assert len(file_name("é" * 400 + ".jpg").encode()) < 200
    assert [kind_of(n) for n in ("a.HEIC", "a.mov", "a.PDF", "a.html", "a.svg", "a")] == \
        ["image", "video", "document", None, None, None]


@needs_ffmpeg
def test_a_photo_is_theirs_from_the_first_moment(adding, monkeypatch):
    app, base, root = adding
    app.store.add_user("vera", "Vera", is_admin=True)
    app.store.set_user("vera", "Vera", "testpassword")
    app.store.update_user("vera", is_admin=True)
    walt = _login(base, "walt")
    # What anyone could be sent at each step until it is done.
    looks = []
    take_in, set_added = app.photos.take_in, app.store.set_added

    def before(*args, **kw):
        app.photos._cache = None
        app.set_viewer(app.store.get_user("vera"))
        looks.append(len([p for p in app.visible_photos() if str(root) in p["path"]]))
        return set_added(*args, **kw)
    monkeypatch.setattr(app.store, "set_added", before)
    code, out = _add(walt, base, "IMG_1.jpg", _jpeg())
    assert code == 200 and out["again"] is False and looks == [0]
    key = out["key"]
    assert _seen(walt, base)[key]["owner"] == {"login": "walt", "name": "Walt", "level": "private"}
    assert (_seen(walt, base)[key]["w"], _seen(walt, base)[key]["h"]) == (64, 48)
    assert key in _seen(_login(base, "ben"), base)  # the keeper
    assert key not in _seen(_login(base, "vera"), base)  # another admin
    assert key not in _seen(_login(base, "flora"), base)
    assert [p.name for p in (root / "walt" / "Photos and videos").rglob("*.jpg")] == ["IMG_1.jpg"]
    assert not list((root / ".sending").iterdir())
    assert take_in(int(key[6:])) is None  # (twice does nothing)

    # The same again is the one there is; another's copy is their own.
    assert _add(walt, base, "copy.jpg", _jpeg())[1] == {"key": key}
    other = _add(_login(base, "ben"), base, "IMG_1.jpg", _jpeg())[1]
    assert other["key"] != key and other["again"] is False


@needs_ffmpeg
def test_seen_by_whom_they_chose_and_not_overwritten(adding):
    app, base, root = adding
    walt, flora = _login(base, "walt"), _login(base, "flora")
    some = _add(walt, base, "a.jpg", _jpeg("blue"), "logins", ["flora"])[1]["key"]
    every = _add(walt, base, "a.jpg", _jpeg("green"), "family")[1]["key"]
    assert _seen(flora, base).keys() >= {some, every}
    assert _seen(walt, base)[some]["visibility"]["logins"] == ["flora", "walt"]
    assert sorted(p.name for p in root.rglob("a*.jpg")) == ["a (2).jpg", "a.jpg"]
    assert flora(f"{base}/media/photo/{some[6:]}/thumb")[0] == 200
    assert _add(walt, base, "b.jpg", _jpeg("black"), "logins", ["nobody"])[0] == 400
    assert _add(walt, base, "b.jpg", _jpeg("black"), None)[0] == 400


def test_documents(adding):
    app, base, root = adding
    walt = _login(base, "walt")
    code, out = _add(walt, base, "Lease 2019.pdf", b"%PDF-1.4 made up")
    row = _seen(walt, base)[out["key"]]
    assert (row["title"], row["date"], row["kind"], row["owner"]["level"]) == ("Lease 2019", "2019", "document", "private")
    assert out["key"] not in _seen(_login(base, "flora"), base)
    code, headers, data = walt(f"{base}/media/item/{out['key'][4:]}/file/0")
    assert code == 200 and data == b"%PDF-1.4 made up"
    assert _add(walt, base, "Letter.docx", b"PK\x03\x04 made up")[0] == 200
    # What isn't what it says it is, or could act as this site, is not kept.
    assert _add(walt, base, "x.pdf", b"<html>")[0] == 415
    assert _add(walt, base, "x.txt", b"a\0b")[0] == 415
    assert _add(walt, base, "x.html", b"<html>")[0] == 415
    assert sorted(p.name for p in root.rglob("*") if p.is_file() and ".sending" not in p.parts) == \
        ["Lease 2019.pdf", "Letter.docx"]


@needs_ffmpeg
def test_a_picture_must_open(adding):
    app, base, root = adding
    walt = _login(base, "walt")
    before = _seen(walt, base).keys()
    code, out = _add(walt, base, "x.jpg", b"not a picture at all")
    assert code == 415 and "can't be opened" in out["error"]
    assert _seen(walt, base).keys() == before and not (root / "walt").exists()


def test_carried_on_after_a_cut(adding, monkeypatch):
    app, base, root = adding
    walt, ben = _login(base, "walt"), _login(base, "ben")
    data = b"%PDF" + bytes(range(256)) * 40
    said = {"name": "Long.pdf", "size": len(data), "head": hashlib.sha256(data[:1 << 20]).hexdigest(), "level": "private"}
    sent = _post(walt, f"{base}/api/add", said)[1]["id"]
    url = f"{base}/api/add/{sent}"
    assert _post(walt, f"{url}?at=0", raw=data[:5000]) == (200, {"have": 5000})
    # Cut off halfway through writing the next piece; its answer never came.
    with open(root / ".sending" / sent / "data", "ab") as f:
        f.write(b"rubbish")
    assert _post(walt, f"{url}?at=0", raw=data[:5000])[1]["have"] == 5000  # 409: go on there
    assert _post(walt, f"{url}/finish")[0] == 409
    # Nobody else can touch it.
    assert _post(ben, f"{url}?at=5000", raw=data[5000:])[0] == 410
    assert _post(ben, url, method="DELETE")[0] == 410
    # Chosen again, with another answer to who sees it: the same half file, the new answer.
    again = _post(walt, f"{base}/api/add", {**said, "level": "family"})[1]
    assert (again["id"], again["have"]) == (sent, 5000)
    assert _post(walt, f"{url}?at=5000", raw=data[5000:])[0] == 200
    # In its place, but the site stopped before the library knew: asked again, it goes on.
    whole = app.store.set_added
    monkeypatch.setattr(app.store, "set_added", lambda *a, **k: (_ for _ in ()).throw(OSError("gone")))
    assert _post(walt, f"{url}/finish", {"level": "family"})[0] == 503
    monkeypatch.setattr(app.store, "set_added", whole)
    code, out = _post(walt, f"{url}/finish")
    assert code == 200 and _seen(_login(base, "flora"), base)[out["key"]]["owner"]["level"] == "family"
    assert _post(walt, f"{url}/finish")[1]["key"] == out["key"]  # the answer got lost
    assert (root / "walt" / "Documents" / "Long.pdf").read_bytes() == data


def test_another_version_of_a_file_is_another_file(adding):
    app, base, root = adding
    walt = _login(base, "walt")
    # (Alike for the first MB, and just as long.)
    one, two = b"a" * (3 << 20), b"a" * (2 << 20) + b"b" * (1 << 20)
    first = _add(walt, base, "Book.txt", one)[1]["key"]
    assert _add(walt, base, "Book.txt", two)[1]["key"] != first
    assert _add(walt, base, "Book.txt", one)[1] == {"key": first}
    assert (root / "walt" / "Documents" / "Book (2).txt").read_bytes() == two
    # Too large to compare beforehand: sent, and known once it is here.
    said = {"name": "Book.txt", "size": len(one), "head": hashlib.sha256(one[:1 << 20]).hexdigest(), "level": "private"}
    assert _post(walt, f"{base}/api/add", said)[1] == {"look": True}
    sent = _post(walt, f"{base}/api/add", {**said, "sha256": ""})[1]["id"]
    url = f"{base}/api/add/{sent}"
    assert _post(walt, f"{url}?at=0", raw=one)[0] == 200
    assert _post(walt, f"{url}/finish")[1] == {"key": first, "again": True}
    # Half of one version is no beginning for another: they can compare, and start over.
    three = b"a" * (2 << 20) + b"c" * (1 << 20)
    half = _post(walt, f"{base}/api/add", {**said, "sha256": ""})[1]["id"]
    _post(walt, f"{base}/api/add/{half}?at=0", raw=two[:2500000])
    got = _post(walt, f"{base}/api/add", {**said, "sha256": ""})[1]
    assert (got["id"], got["sums"]) == (half, [[2500000, hashlib.sha256(two[:2500000]).hexdigest()]])
    other = _post(walt, f"{base}/api/add", {**said, "sha256": "", "not": [half], "level": "family"})[1]
    assert other["id"] != half and (other["have"], other["sums"]) == (0, [])
    # (Both on their way at the same time, and neither gets a piece or the readers of the other.)
    pieces = lambda *p: hashlib.sha256("\n".join(hashlib.sha256(x).hexdigest() for x in p).encode()).hexdigest()  # noqa: E731
    assert _post(walt, f"{base}/api/add/{other['id']}?at=0", raw=three)[0] == 200
    assert _post(walt, f"{base}/api/add/{half}?at=2500000", raw=two[2500000:])[0] == 200
    assert _post(walt, f"{base}/api/add/{half}/finish", {"pieces": pieces(three)})[0] == 409
    assert _post(walt, f"{base}/api/add/{half}/finish", {"pieces": pieces(two[:2500000], two[2500000:])})[1]["again"]
    key = _post(walt, f"{base}/api/add/{other['id']}/finish", {"pieces": pieces(three)})[1]["key"]
    assert walt(f"{base}/media/item/{key[4:]}/file/0")[2] == three
    # Who may see it is what was last said for this file, not for one that begins the same.
    four = b"a" * (2 << 20) + b"d" * (1 << 20)
    half = _post(walt, f"{base}/api/add", {**said, "sha256": ""})[1]["id"]
    assert _post(walt, f"{base}/api/add", {**said, "sha256": "", "level": "family"})[1]["id"] == half
    assert app.added._about(root / ".sending" / half)["level"] == "private"
    _post(walt, f"{base}/api/add/{half}?at=0", raw=four)
    key = _post(walt, f"{base}/api/add/{half}/finish", {"pieces": pieces(four), "level": "family"})[1]["key"]
    assert app.store.visibility()[key]["level"] == "family"


@needs_ffmpeg
def test_a_photo_whose_last_step_was_cut_off_still_shows(adding, monkeypatch):
    app, base, root = adding
    walt = _login(base, "walt")
    whole = app.faces.connect

    def cut(*args, **kw):  # (recorded as theirs, and then the site stops)
        if app.store._db().execute("SELECT 1 FROM added").fetchone():
            raise OSError("gone")
        return whole(*args, **kw)
    for name, again in (("a.jpg", False), ("b.jpg", True)):
        app.store._db().execute("DELETE FROM added")
        app.store._db().commit()
        picture = _jpeg("blue" if again else "red")
        monkeypatch.setattr(app.faces, "connect", cut)
        assert _add(walt, base, name, picture)[0] == 503
        monkeypatch.setattr(app.faces, "connect", whole)
        key = app.store.added_key("walt", len(picture), head=hashlib.sha256(picture).hexdigest())
        assert key and key not in _seen(walt, base)
        # The next start of the site puts it right, or choosing it again.
        if again:
            assert _add(walt, base, name, picture) == (200, {"key": key})
        else:
            app.added.catch_up()
        assert key in _seen(walt, base) and not list((root / ".sending").iterdir())


def test_the_site_stops_around_the_move(adding, monkeypatch):
    """Whatever the step it stops at, the file is found again without being sent again."""
    app, base, root = adding
    walt = _login(base, "walt")
    move, files = Path.rename, {}

    class Stopped(BaseException):
        """No clean-up runs when a process is gone."""
    for name, when in (("before.txt", "before"), ("after.txt", "after")):
        def stop(self, to, when=when):
            if self.name == "data" and ".sending" not in str(to):
                if when == "after":
                    move(self, to)
                raise Stopped
            return move(self, to)
        text = files[name] = f"the text of {name}".encode()
        sent = app.added.start("walt", {"name": name, "size": len(text), "level": "private",
                                        "head": hashlib.sha256(text).hexdigest()})["id"]
        app.added.add_piece("walt", sent, 0, text, None)
        monkeypatch.setattr(Path, "rename", stop)
        with pytest.raises(Stopped):
            app.added.finish("walt", sent)
        monkeypatch.setattr(Path, "rename", move)
    # (Someone took the noted name in the meantime: theirs is not written over.)
    folder = root / "walt" / "Documents"
    (folder / "before.txt").write_bytes(b"another")
    app.added.catch_up()
    assert {p.name: p.read_bytes() for p in folder.iterdir()} == {
        "before.txt": b"another", "before (2).txt": files["before.txt"], "after.txt": files["after.txt"]}
    assert not list((root / ".sending").iterdir())
    for name, text in files.items():
        assert _add(walt, base, name, text)[1]["key"] in _seen(walt, base)


def test_stopped_while_a_picture_was_looked_at(adding):
    app, base, root = adding
    data = b"\xff\xd8 no picture"
    about = {"name": "c.jpg", "size": len(data), "level": "private", "head": hashlib.sha256(data).hexdigest()}
    sent = app.added.start("walt", about)["id"]
    app.added.add_piece("walt", sent, 0, data, None)
    folder = root / ".sending" / sent
    (folder / "data").rename(folder / "look.jpg")
    assert app.added.start("walt", about)["have"] == len(data) and (folder / "data").exists()


def test_a_new_version_beside_one_that_waits_for_the_library(adding):
    app, base, root = adding
    head = hashlib.sha256(b"a" * (1 << 20)).hexdigest()
    one, two = b"a" * (1 << 20) + b"1", b"a" * (1 << 20) + b"2"
    about = {"name": "Long.txt", "size": len(one), "head": head, "level": "private"}
    first = app.added.start("walt", about)["id"]
    app.added.add_piece("walt", first, 0, one, None)
    folder = root / ".sending" / first
    app.added._put(folder, {**app.added._about(folder), "kind": "document",
                            "sha256": hashlib.sha256(one).hexdigest()})
    assert app.added.start("walt", about)["id"] == first
    second = app.added.start("walt", {**about, "not": [first]})
    assert second["id"] != first and second["have"] == 0
    app.added.add_piece("walt", second["id"], 0, two, None)
    app.added.finish("walt", second["id"])
    app.added.catch_up()
    assert {p.read_bytes() for p in (root / "walt" / "Documents").iterdir()} == {one, two}


def test_one_file_under_two_names_at_once(adding, monkeypatch):
    app, base, root = adding
    text, put, both = b"the very same", app.added._put, threading.Barrier(2)

    def slowly(*args):
        time.sleep(.3)
        return put(*args)
    monkeypatch.setattr(app.added, "_put", slowly)

    def send(name):
        sent = app.added.start("walt", {"name": name, "size": len(text), "level": "private",
                                        "head": hashlib.sha256(text).hexdigest()})["id"]
        app.added.add_piece("walt", sent, 0, text, None)
        both.wait(10)
        return app.added.finish("walt", sent)
    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(send, ("one.txt", "two.txt"))
    assert one["key"] == two["key"] and {one["again"], two["again"]} == {True, False}
    assert len(list((root / "walt" / "Documents").iterdir())) == 1
    assert not list((root / ".sending").iterdir()) and not list(app.added._locks)


def test_added_while_another_admin_was_being_answered(adding):
    """A request reads the rules first and the things after: what was added in between
    is not taken for something that is nobody's."""
    app, base, root = adding
    app.store.set_user("vera", "Vera", "testpassword")
    app.store.update_user("vera", is_admin=True)
    walt, vera = _login(base, "walt"), app.store.get_user("vera")
    seen = lambda: {i["key"] for i in app.visible_items()}  # noqa: E731
    app.set_viewer(vera)
    acc, before = app.access(), seen()
    key = _add(walt, base, "Diary.txt", b"mine")[1]["key"]
    app._req.access = acc  # (the same request, still going)
    assert seen() == before and not acc.can_see(key) and not acc.may_share(key)
    open_one = f"doc:{app.store.add_item('document', 'Old', [{'path': 'x', 'mime': 'text/plain'}], 'ben')}"
    assert acc.can_see(open_one)  # (nobody's: an admin's to see)
    # Also between its being written and the memory of the rules being thrown away.
    with app.store._visibility_changes():
        app.set_viewer(vera)
        acc = app.access()
        app.store._db().execute("INSERT INTO owners (item, username, created_at) VALUES (?, 'walt', 0)", (open_one,))
        app.store._db().commit()
        assert not acc.can_see(open_one)
    assert not acc.can_see(open_one)


def test_damage_on_the_disk_is_noticed(adding):
    app, base, root = adding
    walt = _login(base, "walt")
    sent = _post(walt, f"{base}/api/add", {"name": "a.txt", "size": 5, "level": "private"})[1]["id"]
    _post(walt, f"{base}/api/add/{sent}?at=0", raw=b"hello")
    (root / ".sending" / sent / "data").write_bytes(b"hellO")
    code, out = _post(walt, f"{base}/api/add/{sent}/finish")
    assert code == 409 and out["have"] == 0


def test_who_may_add_and_when_the_storage_is_away(adding, monkeypatch):
    app, base, root = adding
    walt = _login(base, "walt")
    assert _get(walt, f"{base}/api/library")[1]["adding"]["backed_up"] is False
    assert {u["username"] for u in _get(walt, f"{base}/api/library")[1]["circle"]["logins"]} >= {"walt", "ben"}
    said = {"name": "a.txt", "size": 5, "level": "private"}
    # Tried out with one login first: nobody else is offered it, or can.
    monkeypatch.setattr(app.added, "logins", {"ben"})
    assert "adding" not in _get(walt, f"{base}/api/library")[1]
    assert _post(walt, f"{base}/api/add", said)[0] == 404
    assert "adding" in _get(_login(base, "ben"), f"{base}/api/library")[1]
    monkeypatch.setattr(app.added, "logins", None)
    monkeypatch.setattr(app.added, "min_free", 1 << 60)
    assert _post(walt, f"{base}/api/add", said)[0] == 507
    root.rename(root.with_name("away"))
    assert _post(walt, f"{base}/api/add", said)[0] == 503 and not root.exists()
    app.store.update_user("walt", can_edit=False)
    assert _post(walt, f"{base}/api/add", said)[0] == 404
    assert "adding" not in _get(walt, f"{base}/api/library")[1]
    app.added = None
    assert _post(_login(base, "ben"), f"{base}/api/add", said)[0] == 404


def test_half_files_nobody_came_back_for_go(adding):
    import os
    app, base, root = adding
    said = {"name": "a.txt", "size": 5, "level": "private"}
    old = root / ".sending" / app.added.start("walt", said)["id"]
    new = root / ".sending" / app.added.start("walt", said)["id"]
    for f in [*old.iterdir(), old]:
        os.utime(f, (1e9, 1e9))
    app.added._swept = 0.0
    app.added.start("walt", said)
    assert not old.exists() and new.exists()


def test_jpeg_size(tmp_path):
    (tmp_path / "a.jpg").write_bytes(_jpeg(size=(320, 200)))
    assert jpeg_size(tmp_path / "a.jpg") == (320, 200)
    (tmp_path / "b.jpg").write_bytes(b"nothing")
    assert jpeg_size(tmp_path / "b.jpg") is None
    assert added_mod.PIECE <= added_mod.PIECE_MAX


def _deleted(call, base, do=None, *keys):
    if do is None:
        return _get(call, f"{base}/api/deleted")[1]["items"]
    code, out = _post(call, f"{base}/api/deleted", {"do": do, "items": list(keys)})
    return out["items"] if code == 200 else code


@needs_ffmpeg
def test_deleted_put_back_and_gone_for_good(adding):
    app, base, root = adding
    walt, ben, flora = (_login(base, u) for u in ("walt", "ben", "flora"))
    red, words = _jpeg(), b"the first words"
    photo = _add(walt, base, "Lake.jpg", red, level="family")[1]["key"]
    doc = _add(walt, base, "Letter.txt", words, level="family")[1]["key"]
    mid = photo[6:]
    album = app.store.add_album("Summer", "", "ben")
    app.store.change_album_items(album, [photo, doc], [], "ben")
    assert walt(f"{base}/media/photo/{mid}/thumb")[0] == walt(f"{base}/media/photo/{mid}/large")[0] == 200
    pictures = lambda: [p for p in app.photos.cache_dir.rglob("*.jpg")]  # noqa: E731
    assert pictures()
    # Only its owner deletes it, and nothing that wasn't added here can be.
    app.store.add_item("document", "Deed", [{"path": str(root / "x.pdf"), "mime": "application/pdf"}], "ben")
    outside = app.store.add_item("document", "Will", [{"path": "/elsewhere/w.pdf", "mime": "application/pdf"}], "walt")
    app.store.set_owner([f"doc:{outside}"], "walt")
    assert [_deleted(who, base, "delete", key) for who, key in
            ((ben, photo), (flora, photo), (walt, f"doc:{outside}"), (walt, "photo:1"), (walt, "scene:1"), (walt, "doc:x"))] \
        == [403] * 6
    assert _post(walt, f"{base}/api/deleted", {"do": "delete", "items": []})[0] == 400
    assert _post(walt, f"{base}/api/deleted", {"do": "burn", "items": [photo]})[0] == 400
    # Deleted: gone for everyone, by every way to it, and still on the disk.
    assert {d["key"] for d in _deleted(walt, base, "delete", photo, doc)} == {photo, doc}
    for who in (walt, ben, flora):
        assert not {photo, doc} & set(_seen(who, base))
        for path in (f"media/photo/{mid}/thumb", f"media/photo/{mid}/large", f"api/photos/{mid}", f"media/item/{doc[4:]}/file/0"):
            assert who(f"{base}/{path}")[0] == 404, path
    assert all(not a["items"] for a in _get(ben, f"{base}/api/collections")[1]["albums"])
    assert _post(walt, f"{base}/api/visibility", {"items": [photo], "level": "family"})[0] in (403, 404)
    assert (root / "walt" / "Documents" / "Letter.txt").exists()
    first = _deleted(walt, base)[0]
    assert {d["name"]: d["kind"] for d in _deleted(walt, base)} == {"Lake.jpg": "image", "Letter.txt": "document"}
    assert round(first["until"] - first["at"]) == 30 * 86400
    assert _deleted(ben, base) == [] and ben(f"{base}/media/deleted/{photo}")[0] == 404
    assert walt(f"{base}/media/deleted/{photo}")[0] == 200 and walt(f"{base}/media/deleted/{doc}")[0] == 404
    # Put back: as it was, for whoever saw it. Not by anyone else.
    assert _deleted(ben, base, "back", photo) == 410 and _deleted(ben, base, "erase", photo) == 410
    assert [d["key"] for d in _deleted(walt, base, "back", photo)] == [doc]
    assert photo in _seen(flora, base) and flora(f"{base}/media/photo/{mid}/thumb")[0] == 200
    assert _deleted(walt, base, "back", photo) == 410 and _deleted(walt, base, "erase", photo) == 410
    # The same file added again while the first is deleted is a new one.
    twice = _add(walt, base, "Letter.txt", words)[1]["key"]
    assert twice != doc and twice in _seen(walt, base)
    assert _deleted(walt, base, "erase", doc) == []
    assert [p.name for p in (root / "walt" / "Documents").iterdir()] == ["Letter (2).txt"]
    # For good: the file and the pictures of it; neither its name nor its number is used again.
    _deleted(walt, base, "delete", photo)
    root.rename(root.with_name("away"))
    assert _deleted(walt, base, "erase", photo) == 503 and len(_deleted(walt, base)) == 1
    root.with_name("away").rename(root)
    record = beside(app.store.path)
    with connect(record, write=True) as db:
        db.executemany("INSERT INTO description VALUES (?, 'x', 'A lake', '')", [(photo,), ("scene:1:1",)])
    assert _deleted(walt, base, "erase", photo) == [] and not pictures()
    assert list(coverage(record)["readers"]["described"]) == ["scene:1:1"]
    assert not [p for p in root.rglob("*.jpg")]
    app.photos._build()
    assert photo not in _seen(walt, base) and _deleted(walt, base, "back", photo) == 410
    again = _add(walt, base, "Lake.jpg", _jpeg("blue"))[1]["key"]
    assert again != photo and again in _seen(walt, base) and photo not in _seen(ben, base)


def test_deleted_for_thirty_days(adding, monkeypatch):
    app, base, root = adding
    walt = _login(base, "walt")
    old, new = (_add(walt, base, f"{n}.txt", n.encode())[1]["key"] for n in ("old", "new"))
    _deleted(walt, base, "delete", old, new)
    with app.store._db() as db:
        db.execute("UPDATE deleted SET created_at = created_at - 30.5 * 86400 WHERE item = ?", (old,))
    app.store._deleted = None
    app.added.expire()
    assert [d["key"] for d in _deleted(walt, base)] == [new]
    assert [p.name for p in (root / "walt" / "Documents").iterdir()] == ["new.txt"]
    # No adding on this site, or not for this login: no deleting either.
    app.store.update_user("walt", can_edit=False)
    assert walt(f"{base}/api/deleted")[0] == _deleted(walt, base, "back", new) == 404


@needs_ffmpeg
def test_deleted_for_good_right_after_a_start(adding):
    """Before the list of photos is made: its pictures go all the same."""
    app, base, root = adding
    walt = _login(base, "walt")
    key = _add(walt, base, "Lake.jpg", _jpeg())[1]["key"]
    old = walt(f"{base}/media/photo/{key[6:]}/thumb")[2]
    _deleted(walt, base, "delete", key)
    with app.store._db() as db:
        db.execute("UPDATE deleted SET created_at = 1")
    app.store._deleted = app.photos._cache = None
    app.photos._made.clear()
    app.added.expire()
    assert not list(app.photos.cache_dir.rglob("*.jpg")) and not list(root.rglob("*.jpg"))
    new = _add(walt, base, "Lake.jpg", _jpeg("blue"))[1]["key"]
    assert [p.name for p in root.rglob("*.jpg")] == ["Lake (2).jpg"]
    status, _, picture = walt(f"{base}/media/photo/{new[6:]}/thumb")
    assert status == 200 and picture != old


@needs_ffmpeg
def test_deleted_for_good_while_something_is_made_of_it(adding, monkeypatch, tmp_path):
    """A copy, a picture or a document's words that is ready only after its file was
    deleted for good doesn't stay, nor what is written down about it."""
    from homevideo.site import items, photos
    app, base, root = adding
    walt = _login(base, "walt")
    versions = app.photos.versions_root = tmp_path / "versions"
    versions.mkdir()
    video, photo, doc = (_add(walt, base, name, data)[1]["key"] for name, data in (
        ("Swim.mov", _movie(tmp_path)), ("Lake.jpg", _jpeg()), ("Letter.txt", b"words")))
    of_video, of_photo = (dict(app.photos.catalog()[int(k[6:])]) for k in (video, photo))
    letter = app.added._item(doc)

    def erased(key, real):
        def make(*args, **kw):
            made = real(*args, **kw)
            _deleted(walt, base, "delete", key)
            assert _deleted(walt, base, "erase", key) == []
            return made
        return make
    monkeypatch.setattr(photos, "make_clip", erased(video, photos.make_clip))
    assert app.photos.clip(of_video, wait=True) == ("failed", None)
    monkeypatch.setattr(photos, "make_jpeg", erased(photo, photos.make_jpeg))
    assert app.photos.picture(of_photo, "large") is None
    monkeypatch.setattr(items, "tidy_text", erased(doc, items.tidy_text))
    assert app.items.text(letter, letter["files"][0]["n"]) is None
    clip = {**of_video, "id": 10 ** 6}  # (and nothing asked for later brings it back)
    assert app.photos.picture(clip, "thumb") is None
    left = [p for d in (root, versions, app.photos.cache_dir) for p in d.rglob("*") if p.is_file()]
    assert left == [] and app.faces.versions(int(video[6:])) == {}


@needs_ffmpeg
def test_deleted_for_good_waits_for_the_copies_folder(adding, tmp_path):
    app, base, root = adding
    walt = _login(base, "walt")
    versions = app.photos.versions_root = tmp_path / "versions"
    versions.mkdir()
    key = _add(walt, base, "Swim.mov", _movie(tmp_path))[1]["key"]
    assert app.photos.clip(app.photos.catalog()[int(key[6:])], wait=True)[0] == "ready"
    _deleted(walt, base, "delete", key)
    versions.rename(tmp_path / "away")
    assert _deleted(walt, base, "erase", key) == 503 and len(_deleted(walt, base)) == 1
    assert list(root.rglob("Swim.mov"))  # nothing is half gone: it can still be put back
    (tmp_path / "away").rename(versions)
    assert _deleted(walt, base, "erase", key) == []
    assert not [p for d in (root, versions) for p in d.rglob("*") if p.is_file()]


@needs_ffmpeg
@pytest.mark.parametrize("cut", [False, True])
def test_what_has_lost_its_file_is_not_put_back(adding, cut):
    app, base, root = adding
    walt = _login(base, "walt")
    key = _add(walt, base, "Lake.jpg", _jpeg())[1]["key"]
    _deleted(walt, base, "delete", key)
    next(root.rglob("Lake.jpg")).unlink()
    if cut:  # (stopped a moment later still)
        with app.faces.connect(write=True) as db:
            db.execute("UPDATE media SET hidden = 1, path = ? WHERE id = ?", (f"deleted/{key[6:]}", int(key[6:])))
    assert _deleted(walt, base, "back", key) == 410 and _deleted(walt, base, "erase", key) == []


@needs_ffmpeg
def test_every_picture_a_video_had_goes_and_its_name_is_kept_free(adding, tmp_path, monkeypatch):
    app, base, root = adding
    walt = _login(base, "walt")
    key = _add(walt, base, "Swim.mov", _movie(tmp_path))[1]["key"]
    of_video = dict(app.photos.catalog()[int(key[6:])])
    for ms in (900, 0, 500):  # as its faces were found elsewhere
        app.photos._made.clear()
        assert app.photos.picture({**of_video, "cover_ms": ms}, "thumb")
    _deleted(walt, base, "delete", key)
    # Someone adds a video of that name between the file going and its row.
    real, new = app.photos.forget, []

    def forget(media_id):
        new.append(_add(walt, base, "Swim.mov", _movie(tmp_path) + b"\0" * 8)[1]["key"])
        real(media_id)
    monkeypatch.setattr(app.photos, "forget", forget)
    assert _deleted(walt, base, "erase", key) == []
    assert not [p for p in app.photos.cache_dir.rglob("*") if p.is_file()]
    assert new[0] != key and new[0] in _seen(walt, base)
    assert [p.name for p in root.rglob("*.mov")] == ["Swim (2).mov"]
    assert walt(f"{base}/media/photo/{new[0][6:]}/thumb")[0] == 200


def test_nothing_is_deleted_through_a_link(adding, tmp_path):
    app, base, root = adding
    walt = _login(base, "walt")
    one, two = (_add(walt, base, name, name.encode())[1]["key"] for name in ("One.txt", "Two.txt"))
    _deleted(walt, base, "delete", one)
    papers, elsewhere = root / "walt" / "Documents", tmp_path / "elsewhere"
    papers.rename(elsewhere)
    papers.symlink_to(elsewhere)
    assert _deleted(walt, base, "delete", two) == 403
    assert _deleted(walt, base, "erase", one) == 409 and len(_deleted(walt, base)) == 1
    assert sorted(p.name for p in elsewhere.iterdir()) == ["One.txt", "Two.txt"]


@needs_ffmpeg
def test_it_is_said_whether_a_file_knows_when_it_is_from(adding, monkeypatch):
    app, base, root = adding
    walt = _login(base, "walt")
    # (An old print goes by its file's date, so it is in the library, but it is asked about.)
    assert _add(walt, base, "Scan.jpg", _jpeg())[1]["dated"] is False
    assert _add(walt, base, "Letter.txt", b"Dear all")[1]["dated"] is False
    assert _add(walt, base, "Letter 1958-02-11.txt", b"Dear all,")[1]["dated"] is True
    # (Asked again, when the answer got lost on its way: the same answer.)
    sent = {r["name"]: r["id"] for r in app.store._db().execute("SELECT name, id FROM added")}
    said = {name: _post(walt, f"{base}/api/add/{i}/finish") for name, i in sent.items()}
    assert {name: (code, out["dated"]) for name, (code, out) in said.items()} == {
        "Scan.jpg": (200, False), "Letter.txt": (200, False), "Letter 1958-02-11.txt": (200, True)}
    real = added_mod.dates_taken
    monkeypatch.setattr(added_mod, "dates_taken", lambda paths, **how: dict.fromkeys(paths, "2019-05-06T10:00:00")
                        if how.get("guess") is False else real(paths, **how))
    assert _add(walt, base, "Phone.jpg", _jpeg() + b"0")[1]["dated"] is True


@needs_ffmpeg
def test_a_video_that_just_came_is_made_ready_to_play(adding, tmp_path, monkeypatch):
    """Whoever it is shared with can play it at once, not only after the night's job. One
    that this server fetched itself (a whole library at a time) waits for that, and so does
    any while this computer's disk is short of room."""
    app, base, _ = adding
    del app.photos.make_ready
    monkeypatch.setattr(photos_mod, "SCREEN_FREE", 0)
    walt, movie = _login(base, "walt"), _movie(tmp_path)
    code, out = _add(walt, base, "IMG_9.mov", movie, level="family")
    assert code == 200
    photo = app.photos.catalog()[int(out["key"][6:])]
    until = time.time() + 30
    while app.photos.play_copy(photo) is None and time.time() < until:
        time.sleep(0.05)
    assert app.photos.play_copy(photo) is not None
    asked = []
    app.photos.clip = lambda photo, **kw: asked.append(photo["id"])

    def fetch(path, _):
        data = movie + b"2"
        path.write_bytes(data)
        return {"size": len(data), "head": hashlib.sha256(data).hexdigest(),
                "pieces": [[len(data), hashlib.sha256(data).hexdigest()]]}
    assert "key" in app.added.bring("walt", "IMG_10.mov", len(movie) + 1, None, fetch) and asked == []
    monkeypatch.setattr(photos_mod, "SCREEN_FREE", 1 << 60)
    assert _add(walt, base, "IMG_11.mov", movie + b"3")[0] == 200 and asked == []
    monkeypatch.setattr(photos_mod, "SCREEN_FREE", 0)
    assert _add(walt, base, "IMG_12.mov", movie + b"4")[0] == 200 and len(asked) == 1
