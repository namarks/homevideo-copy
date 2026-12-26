"""Videos from a phone or camera: a visible video under a photo root is in the
library with the photos, marked ``clip``, with a picture from one second in and a
playback copy any browser plays, both only for logins that may see it."""

import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import photos as photos_mod
from homevideo.site.photos import HLG_PLAIN, TONEMAP, hdr_steps, make_clip, make_cover, probe, read_places

STATIC = Path(__file__).parents[1] / "src/homevideo/site/static"
MP4 = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 64
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def _add_video(app, name="IMG_7.MOV", hidden=0) -> int:
    root = app.photos.roots[0]
    path = root / "2019" / name
    path.write_bytes(b"a video")
    with app.faces.connect(write=True) as db:
        mid = app.faces.media_id(db, str(path), kind="video", library="iCloud originals (NAS)",
                                 taken_at="2019-07-04T12:00:00", width=1920, height=1080)
        db.execute("UPDATE media SET hidden = ? WHERE id = ?", (hidden, mid))
    app.photos._cache = None
    return mid


def _copy(edge, src) -> bytes:
    """What the pretend ffmpeg writes: a copy that says how big it is and of what."""
    return MP4 + b"edge=%d;" % edge + str(src).encode()


PHONE = {"vcodec": "hevc", "acodec": "aac", "w": 1920, "h": 1080, "secs": 7.0,
         "transfer": "arib-std-b67"}


def _fakes(monkeypatch, made, ok=True, probes=PHONE):
    def cover(src, out, edge, at=1.0):
        made.append(("cover", Path(src).name, edge) if at == 1.0 else ("cover", Path(src).name, edge, at))
        out.write_bytes(b"\xff\xd8\xff\xd9")
        return True

    def clip(src, out, edge=photos_mod.CLIP_EDGE):
        made.append(("clip", Path(src).name) if edge == photos_mod.CLIP_EDGE
                    else ("clip", Path(src).name, edge))
        if ok:
            out.write_bytes(_copy(edge, src))
        return ok

    def said(path):
        """What ffprobe would say: the original is a phone's HEVC with HDR, a
        copy is H.264 of the size it was asked for."""
        data = Path(path).read_bytes() if Path(path).exists() else b""
        if data.startswith(MP4):
            edge = int(data[len(MP4) + 5:].split(b";")[0])
            return {"vcodec": "h264", "acodec": "aac", "w": edge, "h": edge * 9 // 16, "secs": 7.0,
                    "transfer": "bt709"}
        if not data or probes is None:
            return {}
        return dict(probes)
    monkeypatch.setattr(photos_mod, "make_cover", cover)
    monkeypatch.setattr(photos_mod, "make_clip", clip)
    monkeypatch.setattr(photos_mod, "probe", said)


def _state(call, base, mid, want, tries=100):
    for _ in range(tries):
        status, body = _get(call, f"{base}/api/photo/{mid}/clip")
        if status != 200 or body["state"] == want:
            break
        time.sleep(0.02)
    return status, ({"state": body["state"]} if status == 200 else body)


def test_a_phone_video_is_in_the_library_and_plays_for_who_may_see_it(site, monkeypatch):  # noqa: F811
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made)
    mid = _add_video(app)
    motion = _add_video(app, "josephine.MOV", hidden=1)  # a Live Photo's motion half

    cat = app.photos.catalog()
    assert cat[mid]["clip"] is True and "live" not in cat[mid]
    assert motion not in cat and cat[ids["josephine.jpg"]]["live"].endswith("josephine.MOV")
    assert "clip" not in cat[ids["josephine.jpg"]]

    ben, walt = _login(base, "ben"), _login(base, "walt")
    rows = {r["id"]: r for r in _get(ben, f"{base}/api/items")[1]["items"] if r["kind"] == "photo"}
    assert rows[mid]["clip"] is True and rows[mid]["key"] == f"photo:{mid}"
    assert "clip" not in rows[ids["josephine.jpg"]]
    info = _get(ben, f"{base}/api/photo/{mid}")[1]
    assert info["clip"] is True and info["file"] == "IMG_7.MOV" and info["bytes"] == 7
    listed = {p["id"]: p for p in _get(ben, f"{base}/api/photos?limit=50")[1]["photos"]}
    assert listed[mid]["clip"] is True

    # Its picture is a frame of the video, made once.
    status, body = _get(ben, f"{base}/media/photo/{mid}/thumb")
    assert status == 200 and body.startswith(b"\xff\xd8")
    _get(ben, f"{base}/media/photo/{mid}/thumb")
    assert [m for m in made if m[0] == "cover"] == [("cover", "IMG_7.MOV", photos_mod.PHOTO_SIZES["thumb"])]

    # The copy to play: asked for, made in the background, then served with ranges.
    url = f"{base}/media/photo/{mid}/clip"
    assert _state(ben, base, mid, "ready") == (200, {"state": "ready"})
    status, headers, body = ben(url, headers={"Range": "bytes=0-7"})
    assert status == 206 and body == MP4[:8] and headers["Content-Type"] == "video/mp4"
    assert _get(ben, url)[1].startswith(MP4)
    assert [m for m in made if m[0] == "clip"] == [("clip", "IMG_7.MOV")]  # made once
    assert _get(ben, f"{base}/api/photo/{mid}/clip")[1] == {
        "state": "ready", "version": "play", "src": f"/media/photo/{mid}/clip"}

    # A picture has no copy to play; nobody else sees an unshared video at all.
    assert _get(ben, f"{base}/api/photo/{ids['josephine.jpg']}/clip")[0] == 404
    assert _get(ben, f"{base}/media/photo/{ids['josephine.jpg']}/clip")[0] == 404
    for path in (f"/api/photo/{mid}/clip", f"/media/photo/{mid}/clip", f"/media/photo/{mid}/thumb",
                 f"/api/photo/{mid}"):
        assert _get(walt, base + path)[0] == 404
    assert all(r["id"] != mid for r in _get(walt, f"{base}/api/items")[1]["items"])

    app.store.set_setting("photos_family", "1")
    app.store.set_visibility(f"photo:{mid}", "family", [], "ben")
    assert _get(walt, url)[0] == 200
    assert [r["id"] for r in _get(walt, f"{base}/api/items")[1]["items"] if r.get("clip")] == [mid]


def test_a_copy_that_cannot_be_made_says_so_and_is_tried_again_later(site, monkeypatch):  # noqa: F811
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made, ok=False)
    mid = _add_video(app)
    ben = _login(base, "ben")
    assert _state(ben, base, mid, "failed") == (200, {"state": "failed"})
    assert _get(ben, f"{base}/media/photo/{mid}/clip")[0] == 404
    _get(ben, f"{base}/api/photo/{mid}/clip")
    assert len(made) == 1  # not hammered
    monkeypatch.setattr(app.photos, "FAILED_FOR", 0.0)
    _fakes(monkeypatch, made, ok=True)
    assert _state(ben, base, mid, "ready") == (200, {"state": "ready"})
    assert not list(app.photos.clip_path(app.photos.catalog()[mid]).parent.glob("*.part.mp4"))


def test_a_face_drawn_on_a_video_is_kept_on_its_frame(site, monkeypatch):  # noqa: F811
    base, app, ids = site
    _fakes(monkeypatch, [])
    mid = _add_video(app)
    ben = _login(base, "ben")
    status, _, body = ben(f"{base}/api/photo/{mid}/faces", "POST",
                          {"box": [0.1, 0.1, 0.3, 0.4], "name": "Josephine Calloway"})
    assert status == 200 and json.loads(body)["info"]["faces"][0]["name"] == "Josephine Calloway"
    with app.faces.connect() as db:
        row = db.execute("""SELECT f.frame_ms, m.kind FROM face f JOIN media m ON m.id = f.media_id
                            WHERE m.id = ? AND f.deleted_at IS NULL""", (mid,)).fetchone()
    assert (row["frame_ms"], row["kind"]) == (1000, "video")  # no face says where: one second in


def test_a_videos_picture_is_the_frame_its_faces_sit_on(site, monkeypatch):  # noqa: F811
    """Faces on a video carry the time they were found at. The picture is that
    frame, a face found elsewhere (or nobody knows where) has no box on it, and a
    box drawn on the picture is kept for the picture's own time."""
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made)
    mid = _add_video(app)
    path = app.photos.catalog()[mid]["path"]
    for name, ms, x, wide in (("Josephine Calloway", 2400, 0.1, 0.28), ("Walt Calloway", 2400, 0.4, 0.1),
                              ("Tabitha Finch", 5000, 0.7, 0.1), ("Some Friend", None, 0.8, 0.1)):
        app.faces.add_face(path, (x, 0.2, x + wide, 0.5), "importer", name=name, frame_ms=ms,
                           drawn=False, source="apple", lock=True, media_kind="video")
    app.photos._cache = None
    photo = app.photos.catalog()[mid]
    assert photo["cover_ms"] == 2400
    assert {f["name"]: f["off"] for f in photo["faces"]} == {
        "Josephine Calloway": False, "Walt Calloway": False, "Tabitha Finch": True, "Some Friend": True}
    assert "cover_ms" not in app.photos.catalog()[ids["josephine.jpg"]]

    ben = _login(base, "ben")
    status, headers, body = ben(f"{base}/media/photo/{mid}/large")
    assert status == 200 and made == [("cover", "IMG_7.MOV", photos_mod.PHOTO_SIZES["large"], 2.4)]
    # Everyone in it is named; only the faces on the picture's frame have a place on it.
    info = _get(ben, f"{base}/api/photo/{mid}")[1]
    assert {f["name"]: "box" in f for f in info["faces"]} == {
        "Josephine Calloway": True, "Walt Calloway": True, "Tabitha Finch": False, "Some Friend": False}
    # (Each answer says which frame the picture and its boxes are of.)
    item = next(r for r in _get(ben, f"{base}/api/items")[1]["items"] if r["id"] == mid)
    row = next(p for p in _get(ben, f"{base}/api/photos?limit=50")[1]["photos"] if p["id"] == mid)
    assert info["cover_ms"] == item["cover_ms"] == row["cover_ms"] == 2400
    assert "cover_ms" not in _get(ben, f"{base}/api/photo/{ids['josephine.jpg']}")[1]
    assert ben(f"{base}/media/photo/{mid}/large?t=2400")[0] == 200  # asked for by its time
    assert sorted(row["people"]) == ["Josephine Calloway", "Some Friend", "Tabitha Finch", "Walt Calloway"]
    assert sorted(f["name"] for f in row["faces"] if "box" in f) == ["Josephine Calloway", "Walt Calloway"]
    # (A person's own picture on the People page is never cut from the wrong frame.)
    people = {p["name"]: p for p in _get(ben, f"{base}/api/people")[1]["named"]}
    assert people["Some Friend"]["cover"]["photo"] != mid != people["Tabitha Finch"]["cover"]["photo"]
    # (... and one cut from this video says which frame its box is on, so the page
    # asks for that frame's picture: Josephine is clearest here.)
    # (Its small picture is small in the test, so the face is cut from the large one.)
    assert people["Josephine Calloway"]["cover"] == {"photo": mid, "box": [0.1, 0.2, 0.38, 0.5], "at": 2400,
                                                     "size": "large"}
    assert "at" not in people["Tabitha Finch"]["cover"]

    # A box drawn on the picture is a face at the picture's time.
    status, _, answer = ben(f"{base}/api/photo/{mid}/faces", "POST",
                            {"box": [0.1, 0.6, 0.3, 0.9], "name": "Phoebe Calloway"})
    assert status == 200
    with app.faces.connect() as db:
        assert db.execute("SELECT frame_ms FROM face WHERE id = ?",
                          (json.loads(answer)["face"],)).fetchone()[0] == 2400

    # The browser asks about a video's picture each time: the same one is a 304 ...
    tag = headers["ETag"]
    assert headers["Cache-Control"] == "private, no-cache"
    assert ben(f"{base}/media/photo/{mid}/large", headers={"If-None-Match": tag})[0] == 304
    # ... and when most of its faces turn out to sit elsewhere, it is another picture.
    for x in (0.2, 0.5, 0.6, 0.75):
        app.faces.add_face(path, (x, 0.6, x + 0.1, 0.9), "importer", frame_ms=5000, drawn=False,
                           source="detected", lock=False, media_kind="video")
    app.photos.refresh_faces([mid])
    assert app.photos.catalog()[mid]["cover_ms"] == 5000
    status, headers, _ = ben(f"{base}/media/photo/{mid}/large", headers={"If-None-Match": tag})
    assert status == 200 and headers["ETag"] != tag
    assert made[-1] == ("cover", "IMG_7.MOV", photos_mod.PHOTO_SIZES["large"], 5.0)
    info = _get(ben, f"{base}/api/photo/{mid}")[1]
    assert info["cover_ms"] == 5000
    assert next(r for r in _get(ben, f"{base}/api/items")[1]["items"] if r["id"] == mid)["cover_ms"] == 5000
    assert {f["name"]: "box" in f for f in info["faces"] if f["name"]} == {
        "Josephine Calloway": False, "Walt Calloway": False, "Tabitha Finch": True, "Some Friend": False,
        "Phoebe Calloway": False}
    # Asked for by a time, the picture is of that frame or there is none: the one
    # kept from when it was the picture, never today's under yesterday's time.
    status, headers, _ = ben(f"{base}/media/photo/{mid}/large?t=2400")
    assert status == 200 and headers["ETag"] == tag
    assert ben(f"{base}/media/photo/{mid}/large?t=5000")[1]["ETag"] != tag
    assert ben(f"{base}/media/photo/{mid}/large?t=777")[0] == 404
    assert ben(f"{base}/media/photo/{mid}/thumb?t=777")[0] == 404
    count = len(made)
    # A box belongs to the frame it was drawn on. Someone who was looking at the
    # 2,400 ms picture when the faces at 5,000 came in saves it for 2,400 (the
    # page sends the time with the box): it is not moved onto the new frame.
    status, _, answer = ben(f"{base}/api/photo/{mid}/faces", "POST",
                            {"box": [0.5, 0.1, 0.6, 0.3], "name": "Kate Calloway", "at": 2400})
    answer = json.loads(answer)
    assert status == 200 and answer["info"]["cover_ms"] == 5000
    assert "box" not in next(f for f in answer["info"]["faces"] if f["name"] == "Kate Calloway")
    with app.faces.connect() as db:
        assert db.execute("SELECT frame_ms FROM face WHERE id = ?", (answer["face"],)).fetchone()[0] == 2400
    for bad in (-1, 2400.5, "2400", True, None, 10**9):
        assert ben(f"{base}/api/photo/{mid}/faces", "POST",
                   {"box": [0.5, 0.1, 0.6, 0.3], "name": "Kate Calloway", "at": bad})[0] == 400, bad
    # (A photo has no frames: the time is not looked at.)
    assert ben(f"{base}/api/photo/{ids['josephine.jpg']}/faces", "POST",
               {"box": [0.5, 0.1, 0.6, 0.3], "name": "Kate Calloway", "at": "x"})[0] == 200
    assert len(made) == count
    # A photo's picture is kept by the browser as before.
    assert ben(f"{base}/media/photo/{ids['josephine.jpg']}/thumb")[1]["Cache-Control"] == "private, max-age=86400"


def test_a_videos_picture_is_never_the_one_immich_made(site, monkeypatch):  # noqa: F811
    """Immich kept no record of which frame its picture of a video is, so a box
    could not be placed on it: a video's picture is always the site's own frame."""
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made)
    mid = _add_video(app)
    theirs = app.photos.cache_dir / "immich.webp"
    theirs.parent.mkdir(parents=True, exist_ok=True)
    theirs.write_bytes(b"RIFF")
    monkeypatch.setattr(app.photos, "immich_thumbnail", lambda photo: theirs)
    monkeypatch.setattr(app.photos, "immich_file", lambda photo, kind="thumbnail": theirs)
    cat = app.photos.catalog()
    assert app.photos.picture(cat[ids["josephine.jpg"]], "thumb") == theirs  # (a photo may)
    for size in ("thumb", "large"):
        got = app.photos.picture(cat[mid], size)
        assert got != theirs and got.read_bytes() == b"\xff\xd8\xff\xd9"
    assert [m[0] for m in made] == ["cover", "cover"]


def test_prebuilding_makes_the_copies(site, monkeypatch):  # noqa: F811
    base, app, ids = site
    made, said = [], []
    _fakes(monkeypatch, made)
    mid = _add_video(app)
    # (It leaves room on the disk: with less free than asked for, nothing is started.)
    counts = app.photos.prebuild_clips(min_free=1e18, log=said.append)
    assert (counts["made"], counts["stopped"], made) == (0, "disk nearly full", [])
    counts = app.photos.prebuild_clips(min_free=0, window="00:00-00:01", log=said.append,
                                       clock=lambda: time.struct_time((2026, 12, 15, 12, 0, 0, 1, 349, 0)))
    assert (counts["made"], counts["stopped"], made) == (0, "outside 00:00-00:01", [])
    counts = app.photos.prebuild_clips(min_free=0, log=said.append)
    # (One video, two copies: the one any browser plays and, as the original is
    # bigger than that, the 1080p one.)
    assert (counts["todo"], counts["made"], counts["failed"]) == (1, 2, 0)
    assert made == [("clip", "IMG_7.MOV"), ("clip", "IMG_7.MOV", 1920)]
    assert app.photos.clip(app.photos.catalog()[mid])[0] == "ready"
    assert app.photos.prebuild_clips(min_free=0, log=said.append)["todo"] == 0  # nothing left to make
    # A copy made before versions were kept is written down, not made again.
    with app.faces.connect(write=True) as db:
        db.execute("DELETE FROM media_version")
    counts = app.photos.prebuild_clips(min_free=0, log=said.append)
    assert (counts["recorded"], counts["made"], counts["failed"]) == (2, 0, 0) and len(made) == 2
    assert set(app.faces.versions(mid)) == {"original", "play", "play-1080"}

    # Where a phone's video was taken is read from its own tags (ffprobe), not
    # as a picture's EXIF; this file is no video, so it stays to be read again.
    class Places:
        def nearest(self, lat, lon):
            return None
    counts = read_places(app.photos, app.store, Places(), log=said.append)
    assert counts["todo"] == 4 and counts["unreachable"] == 1 and mid not in app.store.photo_places()


def test_the_versions_of_a_video_are_linked_and_each_browser_gets_its_own(site, monkeypatch):  # noqa: F811
    """One video, kept in several formats: they are linked together, and each browser
    is sent the one it can play."""
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made)
    mid = _add_video(app)
    photo = app.photos.catalog()[mid]
    ben, walt = _login(base, "ben"), _login(base, "walt")
    # Before anyone looked at the file nothing is known of it: everyone gets the copy.
    assert _get(ben, f"{base}/api/photo/{mid}/clip?plays=mov,hevc,big")[1]["version"] == "play"
    assert _state(ben, base, mid, "ready") == (200, {"state": "ready"})
    # Making the copy wrote both down, linked by the video's id.
    rows = app.faces.versions(mid)
    assert set(rows) == {"original", "play"}
    assert rows["original"]["path"] == photo["path"] and rows["original"]["recipe"] is None
    assert (rows["original"]["vcodec"], rows["original"]["width"], rows["original"]["bytes"]) == ("hevc", 1920, 7)
    assert rows["play"]["path"] == str(app.photos.play_copy(photo))
    assert (rows["play"]["vcodec"], rows["play"]["width"], rows["play"]["recipe"]) == ("h264", 1280, "h264-1280-v2")
    assert app.faces.all_versions() == {mid: rows}
    # An admin sees what is kept (never where); the page needs no more to say it.
    assert _get(ben, f"{base}/api/photo/{mid}")[1]["versions"] == [
        {"kind": "original", "codec": "hevc", "sound": "aac", "w": 1920, "h": 1080, "secs": 7.0,
         "bytes": 7, "hdr": True},
        {"kind": "play", "codec": "h264", "sound": "aac", "w": 1280, "h": 720, "secs": 7.0,
         "bytes": len(_copy(1280, photo["path"])), "hdr": False}]

    # A browser that plays what the phone made gets the original itself ...
    count = len(made)
    assert _get(ben, f"{base}/api/photo/{mid}/clip?plays=mov,hevc")[1] == {
        "state": "ready", "version": "original", "src": f"/media/photo/{mid}/clip/original"}
    status, headers, body = ben(f"{base}/media/photo/{mid}/clip/original", headers={"Range": "bytes=0-3"})
    assert (status, body, headers["Content-Type"]) == (206, b"a vi", "video/quicktime")
    # ... one that lacks either does not (the file is a QuickTime one, in HEVC).
    for plays in ("hevc", "mov", "", "big", "nonsense,,"):
        assert _get(ben, f"{base}/api/photo/{mid}/clip?plays={plays}")[1]["version"] == "play", plays
    assert len(made) == count

    # The bigger copy is for large screens that can't take the original. It is
    # made ahead of time (never on a request), only where it shows more.
    assert _get(ben, f"{base}/media/photo/{mid}/clip/play-1080")[0] == 404
    said = []
    counts = app.photos.prebuild_clips(min_free=0, log=said.append)
    assert (counts["todo"], counts["made"], counts["failed"]) == (1, 1, 0)
    assert made[-1] == ("clip", "IMG_7.MOV", 1920)
    assert app.faces.versions(mid)["play-1080"]["width"] == 1920
    assert _get(ben, f"{base}/api/photo/{mid}/clip?plays=big")[1] == {
        "state": "ready", "version": "play-1080", "src": f"/media/photo/{mid}/clip/play-1080"}
    assert _get(ben, f"{base}/media/photo/{mid}/clip/play-1080")[1] == _copy(1920, photo["path"])
    assert _get(ben, f"{base}/api/photo/{mid}/clip?plays=mov,hevc,big")[1]["version"] == "original"
    assert _get(ben, f"{base}/api/photo/{mid}/clip")[1]["version"] == "play"
    assert app.photos.prebuild_clips(min_free=0, log=said.append)["todo"] == 0
    assert [v["kind"] for v in _get(ben, f"{base}/api/photo/{mid}")[1]["versions"]] == [
        "original", "play", "play-1080"]

    # No version of an unshared video reaches anyone else, and no other name is a version.
    for path in (f"/api/photo/{mid}/clip?plays=mov,hevc,big", f"/media/photo/{mid}/clip/original",
                 f"/media/photo/{mid}/clip/play-1080"):
        assert _get(walt, base + path)[0] == 404
    for path in (f"/media/photo/{mid}/clip/thumb", f"/media/photo/{mid}/clip/..%2Fx",
                 f"/media/photo/{mid}/clip/original/x", f"/media/photo/{ids['josephine.jpg']}/clip/original"):
        assert _get(ben, base + path)[0] == 404, path
    app.store.set_setting("photos_family", "1")
    app.store.set_visibility(f"photo:{mid}", "family", [], "ben")
    assert _get(walt, f"{base}/media/photo/{mid}/clip/original")[0] == 200
    assert "versions" not in _get(walt, f"{base}/api/photo/{mid}")[1]  # admins only


def test_a_row_in_the_database_alone_sends_no_other_file(site, monkeypatch, tmp_path):  # noqa: F811
    base, app, ids = site
    _fakes(monkeypatch, [], ok=False)
    mid = _add_video(app)
    secret = tmp_path / "secret.mp4"
    secret.write_bytes(b"not a copy of this video")
    app.faces.set_version(mid, "play", str(secret), vcodec="h264")
    app.faces.set_version(mid, "play-1080", str(secret), vcodec="h264")
    app.faces.set_version(mid, "original", str(secret), vcodec="hevc", acodec="aac")
    ben = _login(base, "ben")
    assert _get(ben, f"{base}/media/photo/{mid}/clip")[0] == 404
    assert _get(ben, f"{base}/media/photo/{mid}/clip/play-1080")[0] == 404
    # (The original is the catalog's own file, whatever a row claims.)
    assert _get(ben, f"{base}/api/photo/{mid}/clip?plays=mov,hevc")[1]["version"] == "play"
    assert _get(ben, f"{base}/media/photo/{mid}/clip/original")[1] == b"a video"
    with pytest.raises(ValueError):
        app.faces.set_version(mid, "play", str(secret), nonsense=1)


def test_copies_move_to_the_versions_folder_and_are_made_there(site, monkeypatch, tmp_path):  # noqa: F811
    """With a versions folder (on the NAS) the copies live there, at the
    original's own place and name; ones made earlier in the cache are moved over,
    whole, and the cache copy goes only after that."""
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made)
    mid, other = _add_video(app), _add_video(app, "IMG_8.MOV")
    photo = app.photos.catalog()[mid]
    ben = _login(base, "ben")
    assert _state(ben, base, mid, "ready") == (200, {"state": "ready"})
    old = app.photos.play_copy(photo)
    assert app.photos.cache_dir in old.parents

    home = tmp_path / "site-versions"
    monkeypatch.setattr(app.photos, "versions_root", home)
    assert app.photos.play_copy(photo) == old  # still found where it is
    assert _get(ben, f"{base}/media/photo/{mid}/clip")[0] == 200
    said = []
    counts = app.photos.prebuild_clips(min_free=0, log=said.append)
    # mid: moved, and its 1080p copy made; the other: both made.
    assert (counts["todo"], counts["moved"], counts["made"], counts["failed"]) == (2, 1, 3, 0)
    new = home / "play" / "2019" / "IMG_7.MOV.mp4"
    assert new.read_bytes() == _copy(1280, photo["path"]) and not old.exists()
    assert (home / "play-1080" / "2019" / "IMG_7.MOV.mp4").read_bytes() == _copy(1920, photo["path"])
    assert (home / "play" / "2019" / "IMG_8.MOV.mp4").exists()
    assert not list(home.rglob("*.part*")) and not list(app.photos.cache_dir.rglob("*.part*"))
    rows = app.faces.versions(mid)
    assert rows["play"]["path"] == str(new) and rows["play-1080"]["path"].startswith(str(home))
    assert app.faces.versions(other)["original"]["vcodec"] == "hevc"
    # The running site finds the copy in its new place (it remembered the old one).
    assert _get(ben, f"{base}/media/photo/{mid}/clip")[1] == _copy(1280, photo["path"])
    assert _get(ben, f"{base}/api/photo/{mid}/clip?plays=big")[1]["version"] == "play-1080"
    assert app.photos.prebuild_clips(min_free=0, log=said.append)["todo"] == 0
    # A copy that is whole in both places (a move cut short) is finished, not copied again.
    third = _add_video(app, "IMG_9.MOV")
    p3 = app.photos.catalog()[third]
    monkeypatch.setattr(app.photos, "versions_root", None)
    assert app.photos.clip(p3, wait=True)[0] == "ready"
    cached = app.photos.play_copy(p3)
    monkeypatch.setattr(app.photos, "versions_root", home)
    (home / "play" / "2019").mkdir(parents=True, exist_ok=True)
    shutil.copyfile(cached, home / "play" / "2019" / "IMG_9.MOV.mp4")
    app.photos._made.clear()
    counts = app.photos.prebuild_clips(min_free=0, log=said.append)
    assert counts["failed"] == 0 and app.faces.versions(third)["play"]["path"].startswith(str(home))
    # A file of the same size that is not this copy is not taken for it.
    fourth = _add_video(app, "IMG_10.MOV")
    p4 = app.photos.catalog()[fourth]
    monkeypatch.setattr(app.photos, "versions_root", None)
    assert app.photos.clip(p4, wait=True)[0] == "ready"
    cached = app.photos.play_copy(p4)
    monkeypatch.setattr(app.photos, "versions_root", home)
    (home / "play" / "2019" / "IMG_10.MOV.mp4").write_bytes(b"x" * cached.stat().st_size)
    app.photos._made.clear()
    assert app.photos._move_copy(p4) and (home / "play" / "2019" / "IMG_10.MOV.mp4").read_bytes() == _copy(1280, p4["path"])


def test_a_copy_left_in_hdr_colours_is_made_again_when_ffmpeg_can(site, monkeypatch, tmp_path):  # noqa: F811
    """A copy made by an ffmpeg that could not bring HDR to ordinary colours is
    plain H.264 that still says HDR. Once the ffmpeg here can, the prebuild makes
    it again, in its place, instead of moving or keeping the pale one; while it
    can't, the copy is kept and nothing is claimed about how it was made."""
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made)
    plain = photos_mod.probe

    def said(path):
        out = plain(path)
        if Path(path).exists() and b";pale" in Path(path).read_bytes():
            out["transfer"] = "arib-std-b67"
        return out
    monkeypatch.setattr(photos_mod, "probe", said)
    can = []
    monkeypatch.setattr(photos_mod, "hdr_steps", lambda ffmpeg, transfer: (
        ("steps", "colorspace") if can and transfer in photos_mod.HDR_TRANSFERS else None))
    mid, kept = _add_video(app), _add_video(app, "IMG_8.MOV")
    cat = app.photos.catalog()
    photo, other = cat[mid], cat[kept]
    pale = _copy(1280, photo["path"]) + b";pale"
    # One lying in the cache from before versions, one written down already.
    old = app.photos._cache_clip(photo, "play")
    old.parent.mkdir(parents=True, exist_ok=True)
    old.write_bytes(pale)
    there = app.photos._cache_clip(other, "play")
    there.parent.mkdir(parents=True, exist_ok=True)
    there.write_bytes(_copy(1280, other["path"]) + b";pale")
    assert app.photos.record_versions(other, there)
    assert app.faces.versions(kept)["play"]["transfer"] == "arib-std-b67"
    assert app.faces.versions(kept)["play"]["recipe"] is None

    home = tmp_path / "site-versions"
    monkeypatch.setattr(app.photos, "versions_root", home)
    # This ffmpeg can do no better: the copies move as they are.
    counts = app.photos.prebuild_clips(min_free=0, log=lambda m: None)
    assert (counts["remade"], counts["moved"], counts["failed"]) == (0, 2, 0)
    new = home / "play" / "2019" / "IMG_7.MOV.mp4"
    assert new.read_bytes() == pale and not old.exists()
    assert app.faces.versions(mid)["play"]["recipe"] is None
    assert app.photos.prebuild_clips(min_free=0, log=lambda m: None)["todo"] == 0

    # Now it can: both are made again where they are, and written down as made.
    can.append(True)
    said_log = []
    counts = app.photos.prebuild_clips(min_free=0, log=said_log.append)
    assert (counts["todo"], counts["remade"], counts["moved"], counts["failed"]) == (2, 2, 0, 0)
    assert "made again 2" in said_log[-1]
    assert new.read_bytes() == _copy(1280, photo["path"])
    for m in (mid, kept):
        row = app.faces.versions(m)["play"]
        assert (row["transfer"], row["recipe"]) == ("bt709", "h264-1280-v2")
        assert row["path"].startswith(str(home)) and Path(row["path"]).exists()
    assert not list(home.rglob("*.part*")) and not list((app.photos.cache_dir / "clip").rglob("*.mp4"))
    assert app.photos.prebuild_clips(min_free=0, log=lambda m: None)["todo"] == 0
    ben = _login(base, "ben")
    assert _get(ben, f"{base}/media/photo/{mid}/clip")[1] == _copy(1280, photo["path"])

    # A pale copy still in the cache is made again straight in its place, not moved first.
    third = _add_video(app, "IMG_9.MOV")
    p3 = app.photos.catalog()[third]
    lying = app.photos._cache_clip(p3, "play")
    lying.parent.mkdir(parents=True, exist_ok=True)
    lying.write_bytes(_copy(1280, p3["path"]) + b";pale")
    counts = app.photos.prebuild_clips(min_free=0, log=lambda m: None)
    assert (counts["remade"], counts["moved"], counts["failed"]) == (1, 0, 0)
    assert not lying.exists()
    assert (home / "play" / "2019" / "IMG_9.MOV.mp4").read_bytes() == _copy(1280, p3["path"])

    # Cut short between the file and the row, either way round, it is made again.
    fifth = _add_video(app, "IMG_11.MOV")
    p5 = app.photos.catalog()[fifth]
    spot = home / "play" / "2019" / "IMG_11.MOV.mp4"
    spot.write_bytes(_copy(1280, p5["path"]) + b";pale")
    assert app.photos.record_versions(p5, spot)
    put, note = photos_mod.put_file, app.photos.record_versions

    def cut(*a, **k):
        raise RuntimeError("the run was stopped here")
    monkeypatch.setattr(photos_mod, "put_file", cut)
    with pytest.raises(RuntimeError):
        app.photos.prebuild_clips(min_free=0, log=lambda m: None)
    # (Before the file: the old file, and the row still says what it is.)
    assert spot.read_bytes().endswith(b";pale")
    assert app.faces.versions(fifth)["play"]["transfer"] == "arib-std-b67"
    monkeypatch.setattr(photos_mod, "put_file", put)
    monkeypatch.setattr(app.photos, "record_versions", cut)
    with pytest.raises(RuntimeError):
        app.photos.prebuild_clips(min_free=0, log=lambda m: None)
    # (After the file, before the row: the new file; the row is behind, never ahead.)
    assert spot.read_bytes() == _copy(1280, p5["path"])
    assert app.faces.versions(fifth)["play"]["transfer"] == "arib-std-b67"
    monkeypatch.setattr(app.photos, "record_versions", note)
    with app.photos._lock:
        app.photos._clips.clear()
    counts = app.photos.prebuild_clips(min_free=0, log=lambda m: None)
    assert (counts["remade"], counts["failed"]) == (1, 0)
    row = app.faces.versions(fifth)["play"]
    assert (row["transfer"], row["recipe"], row["bytes"]) == ("bt709", "h264-1280-v2", spot.stat().st_size)
    assert app.photos.prebuild_clips(min_free=0, log=lambda m: None)["todo"] == 0

    # One that can't be made again stays as it was, file and row.
    fourth = _add_video(app, "IMG_10.MOV")
    p4 = app.photos.catalog()[fourth]
    place = home / "play" / "2019" / "IMG_10.MOV.mp4"
    place.write_bytes(_copy(1280, p4["path"]) + b";pale")
    assert app.photos.record_versions(p4, place)
    _fakes(monkeypatch, made, ok=False)
    monkeypatch.setattr(photos_mod, "probe", said)
    counts = app.photos.prebuild_clips(min_free=0, log=lambda m: None)
    assert (counts["remade"], counts["failed"]) == (0, 1)
    assert place.read_bytes().endswith(b";pale")
    assert app.faces.versions(fourth)["play"]["transfer"] == "arib-std-b67"


def test_two_videos_never_share_one_copy(site, monkeypatch, tmp_path):  # noqa: F811
    """Two photo folders with the same name holding the same file name: each
    video has its own copy, and sharing one never shows the other."""
    base, app, ids = site
    made = []
    _fakes(monkeypatch, made)
    home = tmp_path / "site-versions"
    monkeypatch.setattr(app.photos, "versions_root", home)
    mine = _add_video(app)  # <root>/2019/IMG_7.MOV
    twin_root = tmp_path / "other" / app.photos.roots[0].name
    (twin_root / "2019").mkdir(parents=True)
    (twin_root / "2019" / "IMG_7.MOV").write_bytes(b"another video")
    with app.faces.connect(write=True) as db:
        theirs = app.faces.media_id(db, str(twin_root / "2019" / "IMG_7.MOV"), kind="video",
                                    library="iCloud originals (NAS)", taken_at="2019-07-05T12:00:00")
    monkeypatch.setattr(app.photos, "roots", [*app.photos.roots, twin_root])
    app.photos._cache = None
    cat = app.photos.catalog()
    a, b = app.photos.clip_path(cat[mine]), app.photos.clip_path(cat[theirs])
    assert a != b and a.name == b.name == "IMG_7.MOV.mp4" and home in a.parents and home in b.parents
    assert app.photos.clip(cat[mine], wait=True)[0] == "ready"
    assert app.photos.play_copy(cat[theirs]) is None  # the first one's copy is not the second's
    assert app.photos.clip(cat[theirs], wait=True)[0] == "ready"
    assert app.photos.play_copy(cat[mine]).read_bytes() == _copy(1280, cat[mine]["path"])
    assert app.photos.play_copy(cat[theirs]).read_bytes() == _copy(1280, cat[theirs]["path"])
    # Shared with the family, the second video sends its own pictures only.
    app.store.set_setting("photos_family", "1")
    app.store.set_visibility(f"photo:{theirs}", "family", [], "ben")
    walt = _login(base, "walt")
    assert _get(walt, f"{base}/media/photo/{theirs}/clip")[1] == _copy(1280, cat[theirs]["path"])
    assert _get(walt, f"{base}/media/photo/{mine}/clip")[0] == 404

    # Photo folders changed since a copy was made: a place that is another
    # video's by the table is left to it, even where the names now meet.
    plain = home / "play" / "2021" / "IMG_1.MOV.mp4"
    plain.parent.mkdir(parents=True)
    plain.write_bytes(b"someone else's copy")
    app.faces.set_version(mine, "play-1080", str(plain), vcodec="h264")  # (any other claim)
    late = {"id": theirs, "path": str(app.photos.roots[0] / "2021" / "IMG_1.MOV"), "clip": True}
    monkeypatch.setattr(app.photos, "roots", app.photos.roots[:1])
    assert app.photos.clip_path(late) == plain.with_name(f"IMG_1.MOV.{theirs}.mp4")
    assert app.photos.play_copy(late) != plain


def test_a_database_from_before_versions_reads_as_none_kept(tmp_path):
    from homevideo.faces.store import FaceStore
    store = FaceStore(tmp_path / "faces.db")
    with store.connect(write=True) as db:
        mid = store.media_id(db, "/x/IMG_1.MOV", kind="video")
        db.execute("DROP TABLE media_version")
    old = FaceStore(tmp_path / "faces.db", read_only=True)  # (opens without upgrading)
    assert old.versions(mid) == {} and old.all_versions() == {}
    with pytest.raises(PermissionError):
        old.set_version(mid, "play", "/x/copy.mp4")
    store = FaceStore(tmp_path / "faces.db")  # the site's own open adds the table
    store.set_version(mid, "play", "/x/copy.mp4", vcodec="h264", width=1280)
    store.set_version(mid, "play", "/y/copy.mp4", vcodec="h264", width=1280)  # replaced, not doubled
    assert {k: v["path"] for k, v in store.versions(mid).items()} == {"play": "/y/copy.mp4"}
    store.drop_version(mid, "play")
    assert store.versions(mid) == {}


def test_a_bigger_copy_is_only_kept_where_it_shows_more():
    wants = photos_mod.Photos.wants_copy
    size = lambda w, h: {"width": w, "height": h}  # noqa: E731
    assert wants("play", {})
    assert not wants("play-1080", {})  # nobody knows yet
    assert not wants("play-1080", {"original": size(1920, 1080)})
    assert wants("play-1080", {"original": size(1920, 1080), "play": size(1280, 720)})
    assert wants("play-1080", {"original": size(2160, 3840), "play": size(720, 1280)})  # upright
    assert not wants("play-1080", {"original": size(1920, 1080), "play": size(1920, 1080)})  # repacked
    assert not wants("play-1080", {"original": size(1280, 720), "play": size(1280, 720)})
    assert not wants("play-1080", {"original": size(None, None), "play": size(1280, 720)})


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_page_counts_a_phone_video_as_a_video():
    script = """
const {typeOf, itemKind, sceneValues, itemRow, coverAt, playsOf} = await import(process.argv[1]);
const clip = itemRow({key: "photo:7", kind: "photo", id: 7, date: "2019-07-04T12:00:00", clip: true, cover_ms: 2400, people: []});
const pic = itemRow({key: "photo:8", kind: "photo", id: 8, date: "2019-07-04T12:00:00", people: []});
console.log(JSON.stringify({
  clip: [typeOf(clip), itemKind(clip), sceneValues(clip, "kinds")],
  pic: [typeOf(pic), itemKind(pic), sceneValues(pic, "kinds")],
  scene: typeOf({id: "13:1"}),
  at: [coverAt(clip), coverAt({...clip, cover_ms: 0}), coverAt(pic), coverAt({clip: true}), coverAt(null)],
  plays: [playsOf(true, true, 2560), playsOf(false, true, 932), playsOf("", "", 1200), playsOf(false, false, 0)],
}));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(STATIC / "js/search.js")],
                         capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {"clip": ["video", "photo", ["Videos"]],
                                      "pic": ["photo", "photo", ["Photos"]], "scene": "video",
                                      "at": ["?t=2400", "?t=0", "", "", ""],
                                      "plays": [["mov", "hevc", "big"], ["hevc"], ["big"], []]}


def _source(path: Path, codec: str, size="1920x1080", extra=()) -> None:
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    f"testsrc2=size={size}:rate=30:duration=2", "-f", "lavfi", "-i",
                    "sine=duration=2", "-shortest", "-pix_fmt", "yuv420p", "-c:v", codec, *extra,
                    "-c:a", "aac", str(path)], check=True)


@needs_ffmpeg
def test_make_clip_repacks_what_browsers_play_and_makes_the_rest_again(tmp_path):
    plain, phone = tmp_path / "old.mov", tmp_path / "IMG_1.MOV"
    _source(plain, "libx264")
    _source(phone, "mpeg4", size="2560x1440")
    assert probe(plain)["vcodec"] == "h264" and probe(plain)["acodec"] == "aac"
    assert make_clip(plain, tmp_path / "a.mp4") and make_clip(phone, tmp_path / "b.mp4")
    a, b = probe(tmp_path / "a.mp4"), probe(tmp_path / "b.mp4")
    assert (a["vcodec"], a["w"], a["h"]) == ("h264", 1920, 1080)  # repacked as it was
    assert (b["vcodec"], b["acodec"], b["w"], b["h"], b["pix_fmt"]) == ("h264", "aac", 1280, 720, "yuv420p")
    assert 1.5 < b["secs"] < 2.5
    # Playable from its first bytes: the index comes before the pictures.
    for out in ("a.mp4", "b.mp4"):
        head = (tmp_path / out).read_bytes()
        assert head.index(b"moov") < head.index(b"mdat")
    assert not make_clip(tmp_path / "missing.mov", tmp_path / "c.mp4")


@needs_ffmpeg
def test_make_cover_takes_a_frame_even_from_a_very_short_video(tmp_path):
    src = tmp_path / "IMG_2.MOV"
    _source(src, "mpeg4", size="640x480")
    assert make_cover(src, tmp_path / "c.jpg", 480) and (tmp_path / "c.jpg").read_bytes()[:2] == b"\xff\xd8"
    short = tmp_path / "short.mov"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=320x240:rate=10:duration=0.4", "-c:v", "mpeg4", str(short)],
                   check=True)
    assert make_cover(short, tmp_path / "s.jpg", 480) and (tmp_path / "s.jpg").stat().st_size > 0
    assert not make_cover(tmp_path / "missing.mov", tmp_path / "m.jpg", 480)


def _hlg(ffmpeg, out, codec):
    """A second of a test picture said to be HLG (a phone's HDR)."""
    how = (["-c:v", "libx265", "-x265-params",
            "log-level=error:colorprim=bt2020:transfer=arib-std-b67:colormatrix=bt2020nc",
            "-tag:v", "hvc1"] if codec == "libx265" else ["-c:v", "prores_ks", "-profile:v", "2"])
    fmt = "yuv420p10le" if codec == "libx265" else "yuv422p10le"
    subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc2=size=1280x720:rate=30:duration=1.5",
                    # HLG, said three ways: an ffmpeg takes the colours from the frames
                    # (newer), from the options (older), and x265 writes them in the video.
                    # (Soft colours, as a camera's are: there is room to bring them out.)
                    "-vf", f"hue=s=0.35,format={fmt},setparams=color_primaries=bt2020"
                           ":color_trc=arib-std-b67:colorspace=bt2020nc",
                    *how, "-color_primaries", "bt2020", "-color_trc", "arib-std-b67",
                    "-colorspace", "bt2020nc", str(out)], check=True)


def _colour(ffmpeg, picture) -> float:
    """How colourful a picture is: the mean distance between each pixel's
    strongest and weakest of red, green and blue."""
    raw = subprocess.run([ffmpeg, "-nostdin", "-v", "error", "-i", str(picture), "-vf", "scale=64:36",
                          "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    px = [raw[i:i + 3] for i in range(0, len(raw), 3)]
    return sum(max(p) - min(p) for p in px) / len(px)


@needs_ffmpeg
@pytest.mark.parametrize("way", ["zscale", "colorspace", "none"])
def test_an_hdr_video_comes_out_in_ordinary_colours(tmp_path, monkeypatch, way):
    """The copy and the picture of an HDR video, by each way an ffmpeg may have:
    zscale (the better one), the plain colour conversion every ffmpeg has (HLG
    only), or neither (left as it is, and the copy says so)."""
    ffmpeg = shutil.which("ffmpeg")
    encoders = subprocess.run([ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True).stdout
    codec = next((c for c in ("libx265", "prores_ks") if c in encoders), None)
    have = photos_mod._filter_names(ffmpeg)
    needs = {"zscale": {"zscale", "tonemap"}, "colorspace": {"colorspace", "eq"}, "none": set()}[way]
    if codec is None or not needs <= have:
        pytest.skip(f"needs an HDR-capable encoder and the filters {sorted(needs)}")
    # (An ffmpeg with less in it: the way under test is the best it has.)
    less = {"zscale": have, "colorspace": have - {"zscale"},
            "none": have - {"zscale", "colorspace"}}[way]
    monkeypatch.setitem(photos_mod._filters, ffmpeg, less)
    assert hdr_steps(ffmpeg, "arib-std-b67") == {"zscale": (TONEMAP, "zscale"),
                                                 "colorspace": (HLG_PLAIN, "colorspace"),
                                                 "none": None}[way]
    assert hdr_steps(ffmpeg, "bt709") is None and hdr_steps(ffmpeg, None) is None
    assert hdr_steps(None, "arib-std-b67") is None
    # (PQ has no plain way: it needs the light worked out.)
    assert (hdr_steps(ffmpeg, "smpte2084") is None) == (way != "zscale")

    src = tmp_path / "IMG_3.MOV"
    _hlg(ffmpeg, src, codec)
    assert probe(src)["transfer"] == "arib-std-b67"
    assert make_clip(src, tmp_path / "out.mp4")
    out = probe(tmp_path / "out.mp4")
    assert (out["vcodec"], out["pix_fmt"]) == ("h264", "yuv420p")
    assert (out["transfer"] == "bt709") == (way != "none")
    # A Live Photo's motion goes the same way.
    assert photos_mod.make_mp4(src, tmp_path / "live.mp4")
    assert (probe(tmp_path / "live.mp4")["transfer"] == "bt709") == (way != "none")

    # The picture: BT.2020 colours read as ordinary ones look pale, so the
    # converted picture is the more colourful one.
    assert make_cover(src, tmp_path / "cover.jpg", 480)
    monkeypatch.setitem(photos_mod._filters, ffmpeg, set())
    assert make_cover(src, tmp_path / "pale.jpg", 480)
    mapped, pale = _colour(ffmpeg, tmp_path / "cover.jpg"), _colour(ffmpeg, tmp_path / "pale.jpg")
    if way == "none":
        assert abs(mapped - pale) < 1
    else:
        assert mapped > pale * 1.08, (mapped, pale)
    # Steps this file can't take still leave a picture (as it is), not none.
    monkeypatch.setattr(photos_mod, "hdr_steps", lambda ffmpeg, transfer: ("nosuchfilter=1", "x"))
    assert make_cover(src, tmp_path / "anyway.jpg", 480) and (tmp_path / "anyway.jpg").stat().st_size


