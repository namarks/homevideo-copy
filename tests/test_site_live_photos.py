"""Live Photos on the site: the motion half (a hidden video next to the picture)
plays from the photo, only for logins that may see the photo."""

import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import photos as photos_mod
from homevideo.site.photos import live_halves, live_key, make_mp4


def test_live_key_pairs_picture_and_motion():
    assert live_key("/a/IMG_1.HEIC") == live_key("/a/IMG_1_HEVC.MOV") == live_key("/a/img_1.mov")
    assert live_key("/a/IMG_1.HEIC") != live_key("/b/IMG_1.MOV")  # another folder
    halves = live_halves(["/a/IMG_1_HEVC.MOV", "/a/IMG_1.MOV", "/a/IMG_2.MOV"])
    assert halves[live_key("/a/IMG_1.JPG")] == "/a/IMG_1.MOV"  # plain .MOV first
    assert live_key("/a/IMG_3.JPG") not in halves


def _add_motion(app, still: str) -> str:
    clip = str(Path(still).with_name(Path(still).stem + "_HEVC.MOV"))
    Path(clip).write_bytes(b"motion")
    with app.faces.connect(write=True) as db:
        mid = app.faces.media_id(db, clip, kind="video", library="iCloud originals (NAS)")
        db.execute("UPDATE media SET hidden = 1 WHERE id = ?", (mid,))
    app.photos._cache = None  # rebuild the catalog
    return clip


def test_live_photo_plays_through_its_photo(site, monkeypatch):  # noqa: F811
    base, app, ids = site
    still = app.photos.catalog()[ids["josephine.jpg"]]["path"]
    clip = _add_motion(app, still)
    made = []

    def fake_mp4(src, out, edge=1440):
        made.append(src)
        out.write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64)
        return True
    monkeypatch.setattr(photos_mod, "make_mp4", fake_mp4)

    cat = app.photos.catalog()
    assert cat[ids["josephine.jpg"]]["live"] == clip
    assert "live" not in cat[ids["tabitha.jpg"]]
    assert all(p["path"] != clip for p in cat.values())  # the motion is no photo or video

    ben, walt = _login(base, "ben"), _login(base, "walt")
    status, items = _get(ben, f"{base}/api/items")
    rows = {r["id"]: r for r in items["items"] if r["kind"] == "photo"}
    assert rows[ids["josephine.jpg"]]["live"] is True and "live" not in rows[ids["tabitha.jpg"]]
    assert _get(ben, f"{base}/api/photo/{ids['josephine.jpg']}")[1]["live"] is True

    # (A motion kept from before it was made as it is now is not used again.)
    key = hashlib.sha256(f"{clip}|live".encode()).hexdigest()
    before = app.photos.cache_dir / "live" / key[:2] / f"{key}.mp4"
    before.parent.mkdir(parents=True, exist_ok=True)
    before.write_bytes(b"made the old way")
    url = f"{base}/media/photo/{ids['josephine.jpg']}/live"
    status, body = _get(ben, url)
    assert status == 200 and body.startswith(b"\x00\x00\x00\x18ftyp")
    _get(ben, url)
    assert made == [Path(clip)]  # made once, then kept
    assert _get(walt, url)[0] == 404  # the photo isn't shared with Walt
    assert _get(ben, f"{base}/media/photo/{ids['tabitha.jpg']}/live")[0] == 404  # no motion

    # Shared with the family: the motion goes with it.
    app.store.set_setting("photos_family", "1")
    app.store.set_visibility(f"photo:{ids['josephine.jpg']}", "family", [], "ben")
    assert _get(walt, url)[0] == 200


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_make_mp4_converts_a_quicktime_clip(tmp_path):
    src, out = tmp_path / "IMG_1.MOV", tmp_path / "out.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=1920x1440:rate=30:duration=1", "-f", "lavfi", "-i",
                    "sine=duration=1", "-shortest", "-c:v", "mpeg4", "-c:a", "aac",
                    str(src)], check=True)
    assert make_mp4(src, out)
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,width,height",
                            "-of", "csv=p=0", str(out)], capture_output=True, text=True,
                           check=True).stdout
    assert "h264,1440,1080" in probe and "aac" in probe
