"""Help label answers that change no video: "nobody to name" and skips, kept on the server."""

import json

from test_site import _client, lib, server  # noqa: F401  (fixtures)


def _login(server, name):  # noqa: F811
    call = _client()
    call(server + "/api/login", "POST", {"username": name, "password": "testpassword"})
    return call


def test_nobody_is_shared_and_skips_are_per_login(server, tmp_path):  # noqa: F811
    from homevideo.site.store import Store
    Store(tmp_path / "site.db").set_user("walt", "Walt", "testpassword")
    ben, walt = _login(server, "ben"), _login(server, "walt")
    marks = lambda call: json.loads(call(server + "/api/library")[2])["label"]
    assert marks(ben) == {"nobody": [], "skipped": []}

    status, _, body = ben(server + "/api/label-marks", "POST",
                          {"kind": "nobody", "scenes": ["13:2"]})
    assert status == 200 and json.loads(body) == {"nobody": ["13:2"], "skipped": []}
    ben(server + "/api/label-marks", "POST", {"kind": "skip", "scenes": ["13:1", "gone:9"]})
    assert marks(ben) == {"nobody": ["13:2"], "skipped": ["13:1"]}
    # Walt sees the shared answer, not Ben's skips.
    assert marks(walt) == {"nobody": ["13:2"], "skipped": []}
    # Anyone who can edit may take the shared answer back.
    walt(server + "/api/label-marks", "POST", {"kind": "nobody", "scenes": ["13:2"],
                                               "on": False})
    assert marks(ben)["nobody"] == []
    walt(server + "/api/label-marks", "POST", {"kind": "skip", "scenes": ["13:2"]})
    _, _, body = ben(server + "/api/label-marks", "POST", {"kind": "skip", "clear": True})
    assert json.loads(body)["skipped"] == [] and marks(walt)["skipped"] == ["13:2"]


def test_label_marks_are_checked(server):  # noqa: F811
    ben = _login(server, "ben")
    post = lambda body: ben(server + "/api/label-marks", "POST", body)[0]
    assert post({"kind": "seen", "scenes": ["13:1"]}) == 400
    assert post({"kind": "nobody", "scenes": "13:1"}) == 400
    assert post({"kind": "nobody", "scenes": []}) == 400
    assert post({"kind": "nobody", "clear": True}) == 400
    viewer = _login(server, "viewer")
    assert viewer(server + "/api/label-marks", "POST",
                  {"kind": "skip", "scenes": ["13:1"]})[0] == 403


def test_marks_on_a_video_a_login_may_not_see_stay_out(server):  # noqa: F811
    ben, viewer = _login(server, "ben"), _login(server, "viewer")
    ben(server + "/api/label-marks", "POST", {"kind": "nobody", "scenes": ["13:1", "13:2"]})
    ben(server + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})
    assert json.loads(viewer(server + "/api/library")[2])["label"]["nobody"] == ["13:2"]
