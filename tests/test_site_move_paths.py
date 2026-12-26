"""Moving the site's folders: stored paths follow and cached files keep their work."""

import json
import sqlite3
from pathlib import Path

import pytest

from homevideo.faces.store import FaceStore
from homevideo.site.__main__ import main
from homevideo.site.items import Items
from homevideo.site.move_paths import move_paths, moved, parse_moves
from homevideo.site.photos import Photos
from homevideo.site.store import Store

OLD, NEW = "/Users/x/first-try/photos", "/Users/x/library/photos"
TAPES_OLD, TAPES_NEW = "/Users/x/first-try/tapes-output", "/Users/x/library/tapes"


def test_parse_and_match_whole_path_parts():
    moves = parse_moves([f"{OLD}/={NEW}", f"{TAPES_OLD}={TAPES_NEW}"])
    assert moves[0] == (OLD, NEW)
    assert moved(f"{OLD}/a/b.jpg", moves) == f"{NEW}/a/b.jpg"
    assert moved(OLD, moves) == NEW
    assert moved(f"{OLD}x/b.jpg", moves) is None  # not inside it
    assert moved("/elsewhere/b.jpg", moves) is None
    for bad in (["no-equals"], ["rel=/abs"], [f"{OLD}={OLD}"], ["/a=/b", "/a/c=/d"],
                ["/a/c=/d", "/a=/b"], ["/x=/s", "/y=/s/t"], ["/x=/s", "/y=/s"],
                ["/x=/s", "/x=/t"], ["/z=/b", "/b=/c"], ["/a=/a/b"], ["/a/b=/a"],
                ["/z=/b/c", "/b=/d"]):
        with pytest.raises(ValueError):
            parse_moves(bad)


def _library(tmp_path):
    faces = FaceStore(tmp_path / "faces.db")
    with faces.connect(write=True) as db:
        ids = {
            "pic": faces.media_id(db, f"{OLD}/icloud-originals/2024/IMG_1.HEIC", kind="image"),
            "motion": faces.media_id(db, f"{OLD}/icloud-originals/2024/IMG_1.MOV", kind="video",
                                     hidden=1),
            "video": faces.media_id(db, f"{OLD}/icloud-originals/2024/IMG_2.MOV", kind="video"),
            "still": faces.media_id(db, f"{TAPES_OLD}/03/keyframes/03_clip001_1.jpg",
                                    kind="image"),
            "stays": faces.media_id(db, "/Volumes/other/x.jpg", kind="image"),
        }
    faces.set_version(ids["video"], "play",
                      f"{OLD}/site-versions/play/icloud-originals/2024/IMG_2.MOV.mp4")
    with faces.connect(write=True) as db:
        db.execute("INSERT INTO meta (key, value) VALUES (?, ?)",
                   (f"add_photos:7:{ids['video']}", f"{OLD}/icloud-originals/2024/IMG_2.MOV"))
        db.execute("INSERT INTO meta (key, value) VALUES ('addXphotos:other', ?)", (OLD,))
    store = Store(tmp_path / "site.db")
    with sqlite3.connect(tmp_path / "site.db") as db:
        db.execute("INSERT INTO item (id, kind, title, username, created_at) "
                   "VALUES (1, 'document', 'Letter', 'ben', 0)")
        db.execute("INSERT INTO item_file (item_id, n, path, mime, sha256) VALUES "
                   "(1, 0, ?, 'application/pdf', 'abc')", (f"{OLD}/Family documents/l.pdf",))
    return faces, store, ids


def _cache_files(tmp_path, faces, roots):
    """Every cached file the site would have made, as {what: path}."""
    cache = tmp_path / "cache"
    photos = Photos(faces, [Path(r) for r in roots], cache)
    cat = photos._build()
    out = {}
    for mid, photo in cat.items():
        for size in ("thumb", "large"):
            out[f"{mid}:{size}"] = photos.cached(photo, size)
        if photo.get("clip"):
            for kind in ("play", "play-1080"):
                out[f"{mid}:{kind}"] = photos._cache_clip(photo, kind)
        if photo.get("live"):
            out[f"{mid}:live"] = photos.live_cached(photo["live"])
    items = Items(None, [], cache)
    with sqlite3.connect(tmp_path / "site.db") as db:
        for path, sha in db.execute("SELECT path, sha256 FROM item_file"):
            f = {"path": path, "sha256": sha}
            out[f"doc:{Path(path).name}:thumb"] = items.picture_cached(f, "thumb")
            out[f"doc:{Path(path).name}:text"] = items.text_cached(f)
            out[f"doc:{Path(path).name}:pages"] = items.pages_cached(f)  # (a folder, on the site)
    return out


def test_move_renames_cache_rewrites_paths_and_goes_back(tmp_path):
    faces, store, ids = _library(tmp_path)
    before = _cache_files(tmp_path, faces, [OLD, TAPES_OLD])
    assert f"{ids['pic']}:live" in before and f"{ids['video']}:play" in before
    for what, path in before.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(what)
    clips = tmp_path / "clips.json"
    clips.write_text(json.dumps({"source": {"path": "/Volumes/v/03.mov"},
                                 "scenes_dir": f"{TAPES_OLD}/03", "n": 3}))
    moves = [(OLD, NEW), (TAPES_OLD, TAPES_NEW)]
    common = dict(faces_db=tmp_path / "faces.db", site_db=tmp_path / "site.db",
                  cache_dir=tmp_path / "cache", json_files=[clips])

    dry = move_paths(moves, **common, dry_run=True)
    assert dry["cache_renamed"] == len(before) and dry["faces.media.path"] == 4
    assert all(p.exists() for p in before.values())  # a dry run changes nothing
    with faces.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM media WHERE path LIKE ?",
                          (f"{OLD}%",)).fetchone()[0] == 3

    counts = move_paths(moves, **common)
    assert counts["cache_renamed"] == len(before)
    assert counts["faces.media.path"] == 4 and counts["faces.media_version.path"] == 1
    assert counts["site.item_file.path"] == 1 and counts["json_paths"] == 1
    assert counts["faces.meta.value"] == 1
    with faces.connect() as db:
        meta = dict(db.execute("SELECT key, value FROM meta WHERE key LIKE 'add%'").fetchall())
    assert meta[f"add_photos:7:{ids['video']}"] == f"{NEW}/icloud-originals/2024/IMG_2.MOV"
    assert meta["addXphotos:other"] == OLD  # only add-photos rows
    with faces.connect() as db:
        paths = {r[0]: r[1] for r in db.execute("SELECT id, path FROM media")}
    assert paths[ids["pic"]] == f"{NEW}/icloud-originals/2024/IMG_1.HEIC"
    assert paths[ids["still"]] == f"{TAPES_NEW}/03/keyframes/03_clip001_1.jpg"
    assert paths[ids["stays"]] == "/Volumes/other/x.jpg"
    assert faces.versions(ids["video"])["play"]["path"].startswith(f"{NEW}/site-versions/")
    assert json.loads(clips.read_text())["scenes_dir"] == f"{TAPES_NEW}/03"
    assert json.loads(clips.read_text())["source"]["path"] == "/Volumes/v/03.mov"

    # Every cached file now sits where the new paths look for it, with its old contents.
    after = _cache_files(tmp_path, faces, [NEW, TAPES_NEW])
    assert after.keys() == before.keys()
    for what, path in after.items():
        assert path.read_text() == what
        assert not before[what].exists()

    # Turned round, it all goes back.
    move_paths([(NEW, OLD), (TAPES_NEW, TAPES_OLD)], **common)
    assert _cache_files(tmp_path, faces, [OLD, TAPES_OLD]) == before
    assert all(p.read_text() == what for what, p in before.items())
    with faces.connect() as db:
        assert db.execute("SELECT path FROM media WHERE id = ?",
                          (ids["pic"],)).fetchone()[0].startswith(OLD)


def test_a_clash_changes_nothing(tmp_path):
    faces, store, ids = _library(tmp_path)
    with faces.connect(write=True) as db:
        faces.media_id(db, f"{NEW}/icloud-originals/2024/IMG_1.HEIC", kind="image")
    cached = _cache_files(tmp_path, faces, [OLD])
    for what, path in cached.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(what)
    with pytest.raises(ValueError, match="already under a new place"):
        move_paths([(OLD, NEW)], faces_db=tmp_path / "faces.db", site_db=tmp_path / "site.db",
                   cache_dir=tmp_path / "cache")
    assert all(p.exists() for p in cached.values())
    with sqlite3.connect(tmp_path / "site.db") as db:
        assert db.execute("SELECT path FROM item_file").fetchone()[0].startswith(OLD)


def test_command_line(tmp_path, capsys):
    _library(tmp_path)
    args = ["move-paths", "--move", f"{OLD}={NEW}", "--faces", str(tmp_path / "faces.db"),
            "--db", str(tmp_path / "site.db"), "--photo-cache", str(tmp_path / "cache")]
    assert main(args + ["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "faces.media.path: 3" in out and "dry run" in out
    assert main(args) == 0
    assert "site.item_file.path: 1" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        main(["move-paths", "--move", f"{OLD}={NEW}"])  # nothing named to change


def test_a_version_kept_in_the_cache_follows_its_file(tmp_path):
    """A playback copy kept in the cache is renamed; its version row says the new name,
    also when the cache folder itself moved."""
    faces, store, ids = _library(tmp_path)
    old_cache, new_cache = tmp_path / "old-cache", tmp_path / "cache"
    photos = Photos(faces, [Path(OLD)], old_cache)
    video = photos._build()[ids["video"]]
    copy = photos._cache_clip(video, "play-1080")
    copy.parent.mkdir(parents=True)
    copy.write_text("1080p copy")
    faces.set_version(ids["video"], "play-1080", str(copy))
    old_cache.rename(new_cache)  # the folder moved first
    move_paths([(OLD, NEW), (str(old_cache), str(new_cache))], faces_db=tmp_path / "faces.db",
               cache_dir=new_cache)
    row = faces.versions(ids["video"])["play-1080"]["path"]
    assert Path(row).read_text() == "1080p copy"
    assert row == str(Photos(faces, [Path(NEW)], new_cache)._cache_clip(
        dict(video, path=f"{NEW}/icloud-originals/2024/IMG_2.MOV"), "play-1080"))


def test_every_picture_a_video_had_moves_and_still_goes_with_it(tmp_path):
    faces = FaceStore(tmp_path / "faces.db")
    with faces.connect(write=True) as db:
        mid = faces.media_id(db, f"{OLD}/2024/IMG_1.MOV", kind="video")
    photos = Photos(faces, [Path(OLD)], tmp_path / "cache")
    for ms in (0, 500, Photos.COVER_MS):
        photo = {**photos.catalog()[mid], "cover_ms": ms}
        for size in ("thumb", "large"):
            path = photos.cached(photo, size)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"jpeg")
    noted = photos._covers(photo)
    noted.parent.mkdir(parents=True)
    noted.write_text(f"0\n500\n{Photos.COVER_MS}\n")
    move_paths([(OLD, NEW)], faces_db=tmp_path / "faces.db", cache_dir=tmp_path / "cache")
    after = Photos(faces, [Path(NEW)], tmp_path / "cache")
    assert after.cached({**after.catalog()[mid], "cover_ms": 500}, "large").exists()
    after.forget(mid)
    assert not [p for p in (tmp_path / "cache").rglob("*") if p.is_file()]


def test_a_missing_database_is_refused_not_made(tmp_path):
    with pytest.raises(ValueError, match="no faces database"):
        move_paths([(OLD, NEW)], faces_db=tmp_path / "typo.db", dry_run=True)
    assert not (tmp_path / "typo.db").exists()
    assert main(["move-paths", "--move", f"{OLD}={NEW}", "--db", str(tmp_path / "nope.db")]) == 1
    assert not (tmp_path / "nope.db").exists()


def test_a_destination_that_already_holds_rows_is_refused(tmp_path):
    """Moving /old onto a /new that already has other files would make the reverse
    move carry those along too."""
    faces, store, ids = _library(tmp_path)
    with faces.connect(write=True) as db:
        faces.media_id(db, f"{NEW}/elsewhere/b.jpg", kind="image")
    with pytest.raises(ValueError, match="could not be undone"):
        move_paths([(OLD, NEW)], faces_db=tmp_path / "faces.db", dry_run=True)
    with faces.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM media WHERE path LIKE ?",
                          (f"{OLD}/%",)).fetchone()[0] == 3


def test_a_json_file_already_naming_a_new_place_is_refused(tmp_path):
    clips = tmp_path / "clips.json"
    clips.write_text(json.dumps({"clips_dir": f"{OLD}/clips", "scenes_dir": f"{NEW}/scenes"}))
    with pytest.raises(ValueError, match="could not be undone"):
        move_paths([(OLD, NEW)], json_files=[clips])
    assert json.loads(clips.read_text())["clips_dir"] == f"{OLD}/clips"
