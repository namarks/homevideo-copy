"""The admins' Manage page: sharing many things at once, and how the server is doing."""

import json
import os
import threading
import time
from collections import namedtuple
from pathlib import Path
from types import SimpleNamespace

from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import status
from homevideo.site.store import Store


def _share(call, base, **body):
    code, _, out = call(f"{base}/api/visibility", "POST", body)
    return code, json.loads(out)


def test_many_at_once_and_back(site):  # noqa: F811
    base, app, ids = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    photos = [f"photo:{i}" for i in ids.values()]
    app.store.set_visibility(photos[0], "logins", ["flora"], "ben")
    before = app.store.visibility()
    code, out = _share(ben, base, items=[*photos, "scene:13:1"], level="logins", logins=["walt"])
    assert code == 200 and set(out["rules"]) == {*photos, "scene:13:1"}
    assert all(r == {"level": "logins", "logins": ["ben", "walt"]} for r in out["rules"].values())

    # Changed again since: that one stays as it is now.
    app.store.set_visibility(photos[1], "family", [], "ben")
    code, back = _share(ben, base, undo=out["undo"])
    assert code == 200 and set(back["rules"]) == {photos[0], photos[2], "scene:13:1"}
    now = app.store.visibility()
    assert {k: (r["level"], r["logins"]) for k, r in now.items()} == {
        photos[0]: ("logins", before[photos[0]]["logins"]), photos[1]: ("family", [])}
    assert _share(ben, base, undo=out["undo"])[1] == {"rules": {}}  # only once
    assert _share(walt, base, undo=out["undo"])[0] == 403
    assert _share(ben, base, undo="yesterday")[0] == 400


def test_one_that_is_not_there_changes_nothing(site):  # noqa: F811
    base, app, ids = site
    ben = _login(base, "ben")
    photo = f"photo:{ids['tabitha.jpg']}"
    assert _share(ben, base, items=[photo, "photo:99999"], level="family")[0] == 404
    assert _share(ben, base, items=[photo], level="logins", logins=["nobody"])[0] == 400
    assert app.store.visibility() == {}
    # What another admin keeps to themselves is not there either.
    app.store.set_visibility(photo, "private", [], "flora")
    assert _share(ben, base, items=[photo], level="family")[0] == 404
    assert app.store.visibility()[photo]["logins"] == ["flora"]


def test_undo_leaves_people_alone_and_belongs_to_whoever_did_it(tmp_path):
    store = Store(tmp_path / "site.db")
    for name in ("ben", "flora"):
        store.set_user(name, name.title(), "testpassword")
    at = store.set_visibility_of(["scene:1:1", "person:4"], "private", [], "ben")
    assert store.undo_visibility(at, "flora") == []
    assert store.undo_visibility(at, "ben") == ["scene:1:1"]
    assert list(store.visibility()) == ["person:4"]


def test_thousands_in_one_change(tmp_path):
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    items = [f"photo:{n}" for n in range(15_000)]
    at = store.set_visibility_of(items, "family", [], "ben")
    assert len(store.visibility()) == 15_000
    assert store.undo_visibility(at, "ben") == items and store.visibility() == {}


def test_admins_hear_who_else_there_is(site):  # noqa: F811
    base, app, _ = site
    out = _get(_login(base, "ben"), f"{base}/api/library")[1]["sharing"]
    assert out["photos_family"] is False
    assert [u["username"] for u in out["logins"]] == ["ben", "flora", "walt"]
    assert "sharing" not in _get(_login(base, "walt"), f"{base}/api/library")[1]


def test_server_status(site, tmp_path):  # noqa: F811
    base, app, _ = site
    ben = _login(base, "ben")
    assert _login(base, "walt")(f"{base}/api/admin/status")[0] == 403
    out = _get(ben, f"{base}/api/admin/status")[1]
    assert [d["own"] for d in out["disks"]] == [True] and out["disks"][0]["total"] > 0
    assert out["backup"] is None and out["jobs"] == [] and out["busy"]["streams"] == []
    assert out["storage"] == "Storage" and out["away"] == []

    backups = tmp_path / "backups"
    backups.mkdir()
    (backups / "latest.json").write_text(json.dumps({
        "at": time.strftime("%Y%m%d-%H%M%S"), "copies": [{"bytes": 5}, {"bytes": 7}]}))
    (tmp_path / "server.json").write_text(json.dumps({
        "storage": "NAS", "backup": str(backups), "jobs": [{"name": "Gone", "log": str(tmp_path / "no.log")}]}))
    out = _get(ben, f"{base}/api/admin/status")[1]
    assert out["storage"] == "NAS" and out["backup"]["bytes"] == 12 and not out["backup"]["late"]
    assert out["jobs"] == [{"name": "Gone", "state": "unknown", "started": None, "ended": None}]
    (backups / "latest.json").write_text("[]")
    assert _get(ben, f"{base}/api/admin/status")[1]["backup"] == {"away": True}
    app.photos.roots = [tmp_path / "unplugged"]
    assert _get(ben, f"{base}/api/admin/status")[1]["away"] == ["photos"]
    app.library.media_root = tmp_path / "unplugged"
    assert _get(ben, f"{base}/api/admin/status")[1]["away"] == ["videos", "photos"]
    (tmp_path / "server.json").write_text("not json")
    assert _get(ben, f"{base}/api/admin/status")[1]["jobs"] == []


def test_shares_of_one_volume_are_one_disk():
    def m(disk, total, used):
        return {"disk": disk, "total": total, "used": used, "free": total - used}
    own = m(1, 500, 480)
    found = [("photos", m(2, 8_000_000, 1_400_000)), ("movies", m(3, 4_000_000, 150_000)),
             ("backups", m(4, 8_000_000, 1_400_100)), ("photos", m(2, 8_000_000, 1_400_000)), ("tapes", m(1, 500, 480))]
    assert [(d["holds"], d["own"], d["free"]) for d in status.disks(found, own)] == [
        (["photos", "backups"], False, 6_600_000), (["movies"], False, 3_850_000), ([], True, 20)]


def test_a_jobs_log_says_how_it_went(tmp_path):
    log, now = tmp_path / "photos.log", time.time()

    def stamp(ago):
        return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - ago))

    def state(*lines, ago=60, **job):
        log.write_text("\n".join(lines) + "\n")
        os.utime(log, (now - ago, now - ago))
        return status.job_state({"name": "New photos", "log": str(log), **job}, now)["state"]
    old = f"{stamp(90000)} ---- daily photos start", f"{stamp(89000)} ---- daily photos done: copy rc=0, add rc=2"
    start = f"{stamp(300)} ---- daily photos start"
    assert state(*old) == "failed"
    assert state(*old, start, "copying...") == "running"
    assert state(*old, start, ago=20000) == "stopped"
    assert state(*old, start, f"{stamp(100)} ---- daily photos done: copy rc=0 (5 copied), add rc=0") == "ok"
    assert state(start, "ERROR: no answer", f"{stamp(100)} ---- daily photos done (rc 0)") == "failed"
    assert state(start, "nothing new", nothing="nothing new") == "ok"
    late = f"{stamp(90000)} ---- daily photos start", f"{stamp(89000)} ---- daily photos done (rc 0)"
    assert state(*late, hours=24) == "late" and state(*late, hours=26) == "ok"
    assert state("something else") == "unknown"


def test_a_disk_that_never_answers_holds_nobody_up():
    stuck, asked = threading.Event(), []

    def hang():
        asked.append(1)
        stuck.wait(20)
        return "late answer"
    asking = status.Asking(wait=0.2)
    before = time.monotonic()
    for _ in range(2):
        assert asking({"slow": hang, "fine": lambda: 3}) == {"slow": status.NO_ANSWER, "fine": 3}
    assert time.monotonic() - before < 5 and asked == [1]  # (not asked again meanwhile)
    stuck.set()
    assert asking({"slow": hang})["slow"] == "late answer"


def test_disk_space_of_a_measured_folder(tmp_path, monkeypatch):
    use = namedtuple("usage", "total used free")
    monkeypatch.setattr(status.shutil, "disk_usage", lambda p: use(10, 4, 6))
    assert status.measure(tmp_path) == {"disk": os.stat(tmp_path).st_dev, "total": 10, "used": 4, "free": 6}


def test_where_the_tapes_are(site, tmp_path):  # noqa: F811
    library = site[1].library
    library.media_root = None
    for n, scene in enumerate(library.scenes.values()):
        scene["_video"] = tmp_path / "disk" / f"tape{n % 2}" / "clip.mp4" if n else None
    assert library.folders() == [tmp_path / "disk"]
    library.media_root = tmp_path / "copy"
    assert library.folders() == [tmp_path / "copy"]


def test_a_title_that_takes_too_long_holds_nobody_up(site):  # noqa: F811
    base, app, _ = site
    stuck = threading.Event()

    class Media:
        own, streams = SimpleNamespace(root=Path(app.store.path).parent), SimpleNamespace(root=Path(app.store.path).parent, making=lambda: ["e2"])
        downloads = SimpleNamespace(root=None, busy=lambda: (["x1-0123abcd"], 2))

        def item(self, item_id):
            if item_id.startswith("x"):
                stuck.wait(20)  # (an extra is looked up in its movie's folder)
            return {"e2": {"title": "The Ferry", "series": "s1"}, "s1": {"title": "Harbour"}}.get(item_id)
    app.media, app._asking = Media(), status.Asking(wait=0.3)
    before = time.monotonic()
    app.set_viewer({"username": "ben", "is_admin": 1})
    busy = app.server_status()["busy"]
    assert time.monotonic() - before < 5
    stuck.set()
    assert busy["streams"] == ["Harbour: The Ferry"]
    assert busy["copies"] == [] and busy["copies_waiting"] == 0
    busy = app.server_status()["busy"]
    assert busy["copies"] == ["something"] and busy["copies_waiting"] == 2  # (it answers now)
