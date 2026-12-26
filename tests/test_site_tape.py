"""The whole tape a video comes from: what the site sends of it (GET /api/tape/<tape>) and
where a moment of the tape is in its videos (static/js/tapetime.js, run with Node)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from homevideo.site.library import used_part
from test_site import _client, lib, server  # noqa: F401  (fixtures)

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js"


def _run(body):
    if shutil.which("node") is None:
        pytest.skip("node not installed")
    res = subprocess.run(["node", "--input-type=module", "-e",
                          'const t = await import(process.argv[1] + "/tapetime.js");' + body, str(JS)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _signed_in(server, who):
    call = _client()
    assert call(server + "/api/login", "POST", {"username": who, "password": "testpassword"})[0] == 200
    return call


def test_a_tape_is_its_videos_in_order_and_only_those_a_login_may_see(server):
    ben, viewer = _signed_in(server, "ben"), _signed_in(server, "viewer")
    status, _, body = ben(server + "/api/tape/13")
    assert status == 200 and json.loads(body) == {"tape": "13", "cut": True, "videos": [
        {"id": "13:1", "clips": [[10.0, 10.0], [20.0, 10.0]]}, {"id": "13:2", "clips": [[30.0, 10.0]]}]}
    assert ben(server + "/api/tape/nope")[0] == 404
    assert _client()(server + "/api/tape/13")[0] == 401
    # A video kept from someone leaves no word of itself, and a tape of only such videos is none.
    assert ben(server + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})[0] == 200
    assert [v["id"] for v in json.loads(viewer(server + "/api/tape/13")[2])["videos"]] == ["13:2"]
    assert ben(server + "/api/visibility", "POST", {"items": ["scene:13:2"], "level": "private"})[0] == 200
    assert viewer(server + "/api/tape/13")[0] == 404


def test_the_part_of_a_clip_its_video_has():
    assert used_part({"start": 5, "end": 15}) == (0.0, 15 - 5)
    assert used_part({"duration": 10.0, "keep": {"from": 1.5}}) == (1.5, 10.0)
    assert used_part({"duration": 10.0, "keep": {"to": 8}}) == (0.0, 8.0)


def test_a_moment_of_the_tape_is_found_in_the_video_and_back():
    out = _run("""
    // Three clips, the second starting 2 s late (a fragment left out); the file 0.09 s longer.
    const p = t.piecesOf([[100, 10], [112, 20], [132, 5]], 35.09);
    const moments = [100, 105, 112, 131.9, 132, 136.9];
    console.log(JSON.stringify({
      video: moments.map(m => +t.toVideo(p, m).toFixed(2)),
      back: moments.map(m => +t.toTape(p, t.toVideo(p, m)).toFixed(2)),
      gap: +t.toTape(p, t.toVideo(p, 111)).toFixed(2),
      before: t.toVideo(p, 3), after: +t.toVideo(p, 999).toFixed(2), late: t.toTape(p, 50)}));
    """)
    assert out["video"] == [0, 5, 10.03, 29.93, 30.06, 34.96]
    assert out["back"] == [100, 105, 112, 131.9, 132, 136.9]
    assert out["gap"] == 110 and out["before"] == 0 and out["after"] == 35.06 and out["late"] == 137


def test_which_video_has_a_moment_of_the_tape():
    out = _run("""
    const videos = [{ clips: [[0, 10], [10, 5]] }, { clips: [[15, 10]] }, { clips: [[40, 10]] }];
    console.log(JSON.stringify([0, 14.9, 15, 24.995, 30, 40, 49, 50, 99].map(at => t.videoAt(videos, at))));
    """)
    # (24.995 is the very end of the second: the next one starts there. 25 to 40 has no video.)
    assert out == [0, 0, 1, 2, 2, 2, 2, -1, -1]


def test_a_file_much_shorter_than_its_clips_is_squeezed_alike():
    out = _run("""
    const p = t.piecesOf([[0, 10], [10, 10]], 10);
    console.log(JSON.stringify([t.toVideo(p, 5), t.toVideo(p, 15), t.toTape(p, 7.5)]));
    """)
    assert out == [2.5, 7.5, 15]
