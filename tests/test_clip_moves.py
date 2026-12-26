import json
import sqlite3
import threading
from http.server import ThreadingHTTPServer

import pytest

from homevideo.cli import main
from homevideo.clipmoves import apply_moves, plan_move, undo_moves
from homevideo.faces.store import FaceStore
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store

from test_site import _client, lib  # noqa: F401  (fixture)


# ---- the site: asking for a move ---------------------------------------------

@pytest.fixture
def site(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.set_user("flora", "Flora", "testpassword")
    store.set_user("viewer", "Viewer", "testpassword", can_edit=False)
    store.update_user("ben", is_admin=True)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(App(lib, store)))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", lib, store
    httpd.shutdown()


def _login(url, who):
    call = _client()
    assert call(url + "/api/login", "POST", {"username": who, "password": "testpassword"})[0] == 200
    return call


def test_site_keeps_clip_moves_until_they_happen(site):
    url, lib, store = site  # tape 13: scene 1 = clips 1-2, scene 2 = clip 3
    flora, ben, viewer = _login(url, "flora"), _login(url, "ben"), _login(url, "viewer")
    move = url + "/api/scenes/13%3A1/move-clip"
    assert viewer(move, "POST", {"clip": 2, "to": "next"})[0] == 403
    assert flora(move, "POST", {"clip": 1, "to": "next"})[0] == 400  # not the last clip
    assert flora(move, "POST", {"clip": 1, "to": "prev"})[0] == 400  # nothing before
    assert flora(url + "/api/scenes/13%3A2/move-clip", "POST",
                 {"clip": 3, "to": "prev"})[0] == 400  # its only clip
    status, _, body = flora(move, "POST", {"clip": 2, "to": "next"})
    assert status == 200
    waiting = json.loads(body)["clip_moves"]
    assert [(m["tape"], m["clip"], m["from_scene"], m["to_scene"], m["username"])
            for m in waiting] == [("13", 2, 1, 2, "flora")]
    assert json.loads(flora(url + "/api/library")[2])["clip_moves"] == waiting
    assert flora(move, "POST", {"clip": 2, "to": "next"})[0] == 400  # already waiting
    mid = waiting[0]["id"]
    assert viewer(url + f"/api/clip-moves/{mid}/undo", "POST")[0] == 403
    assert flora(url + "/api/clip-moves/99/undo", "POST")[0] == 404
    status, _, body = ben(url + f"/api/clip-moves/{mid}/undo", "POST")  # an admin may
    assert status == 200 and json.loads(body)["clip_moves"] == []
    assert flora(url + f"/api/clip-moves/{mid}/undo", "POST")[0] == 404

    # Asked again, then the daily job moves it: the scenes now say clip 2 is in scene 2.
    assert flora(move, "POST", {"clip": 2, "to": "next"})[0] == 200
    path = lib.out_root / "13" / "clips.json"
    manifest = json.loads(path.read_text())
    manifest["scenes"][0]["last_clip"] = 1
    manifest["scenes"][1]["first_clip"] = 2
    path.write_text(json.dumps(manifest))
    lib.min_interval = 0
    # The page still shows Undo, but the clip has moved: too late.
    mid = store.clip_moves()[0]["id"]
    assert flora(url + f"/api/clip-moves/{mid}/undo", "POST")[0] == 409
    assert json.loads(flora(url + "/api/library")[2])["clip_moves"] == []
    assert [m["applied_at"] is not None for m in store.clip_moves(pending=False)] == [False, True]
    assert store.clip_moves() == []


# ---- move-clips: making them -------------------------------------------------

def _tape(tmp_path):
    """Tape 06: three videos of three 10-second clips each."""
    out, media = tmp_path / "out", tmp_path / "media"
    tape = out / "06"
    tape.mkdir(parents=True)
    (media / "06").mkdir(parents=True)
    clips = [{"index": i, "file": f"06_clip{i:03d}.mp4", "start": 10.0 * (i - 1),
              "end": 10.0 * i, "duration": 10.0} for i in range(1, 10)]
    events = [{"first_clip": f, "last_clip": f + 2, "title": f"Event {n}", "scene": n * 10}
              for n, f in ((1, 1), (2, 4), (3, 7))]
    scenes = [{"scene": n * 10, "file": f"06_scene{n * 10:03d}.mp4", "first_clip": f,
               "last_clip": f + 2} for n, f in ((1, 1), (2, 4), (3, 7))]
    (tape / "events.json").write_text(json.dumps({"tape": "06", "events": events}))
    (tape / "clips.json").write_text(json.dumps({
        "source": {"file": "06.mov"}, "clips": clips, "scenes": scenes,
        "scenes_dir": str(media / "06"),
        "reviewed_dates": {"20": {"between": ["1990-01-01", "1990-12-31"], "basis": "x",
                                  "clips": [4, 6]}},
        "events": [{"event": e["scene"], **e} for e in events]}))
    for s in scenes:
        (media / "06" / s["file"]).write_bytes(b"not really a video")
    return out, media


def _faces(tmp_path, media):
    path = tmp_path / "faces.db"
    FaceStore(path)
    db = sqlite3.connect(path)
    with db:
        ids = {}
        for n in (10, 20, 30):
            ids[n] = db.execute("INSERT INTO media (path, kind) VALUES (?, 'video')",
                                (str(media / "06" / f"06_scene{n:03d}.mp4"),)).lastrowid
        for media_id, ms in ((ids[10], 2000), (ids[20], 5000), (ids[20], 15000),
                             (ids[20], 25000), (ids[30], 3000)):
            db.execute("INSERT INTO face (media_id, frame_ms, x1, y1, x2, y2, source)"
                       " VALUES (?, ?, 0.1, 0.1, 0.2, 0.2, 'engine')", (media_id, ms))
        track = db.execute("INSERT INTO track (media_id, scan_key, video_person, start_ms, end_ms,"
                           " run, created_at) VALUES (?, 'k', 1, 1000, 8000, 'r', 0)",
                           (ids[20],)).lastrowid
        db.executemany("INSERT INTO track_point (track_id, t_ms) VALUES (?, ?)",
                       [(track, 1000), (track, 4000)])
        # one running across the end of clip 4 (10 s), with a face linked at 11 s
        across = db.execute("INSERT INTO track (media_id, scan_key, video_person, start_ms,"
                            " end_ms, face_frames, run, created_at) VALUES (?, 'k', 2, 8000,"
                            " 11000, 7, 'r', 0)", (ids[20],)).lastrowid
        db.executemany("INSERT INTO track_point (track_id, t_ms, fx1) VALUES (?, ?, 0.1)",
                       [(across, 8000), (across, 11000)])
        db.execute("INSERT INTO face (media_id, frame_ms, x1, y1, x2, y2, source, track_id)"
                   " VALUES (?, 11000, 0.1, 0.1, 0.2, 0.2, 'engine', ?)", (ids[20], across))
    return path, ids, db


def _where(db):
    return ([tuple(r) for r in db.execute("SELECT id, media_id, frame_ms FROM face ORDER BY id")],
            [tuple(r) for r in db.execute("SELECT id, media_id, start_ms, end_ms, face_frames"
                                          " FROM track ORDER BY id")],
            [tuple(r) for r in db.execute("SELECT track_id, t_ms FROM track_point ORDER BY rowid")],
            [tuple(r) for r in db.execute("SELECT id, track_id FROM face WHERE track_id IS NOT NULL")])


def test_plan_move_only_moves_edge_clips_next_door():
    doc = {"events": [{"first_clip": 1, "last_clip": 3, "scene": 10},
                      {"first_clip": 4, "last_clip": 4, "scene": 20},
                      {"first_clip": 5, "last_clip": 6, "scene": 30}]}
    move = lambda clip, a, b: plan_move(doc, {"clip": clip, "from_scene": a, "to_scene": b})[0]
    assert move(3, 10, 20) == "ok"
    assert move(5, 30, 20) == "ok"
    assert move(4, 20, 10) == "it is that event's only clip"
    assert move(2, 10, 20) == "the clip is no longer in that event" or move(2, 10, 20) != "ok"
    assert move(1, 10, 20) != "ok"
    assert move(6, 30, 20) != "ok"  # not at the edge facing scene 20
    assert move(4, 10, 20) == "done"  # already there
    assert move(3, 10, 99) == "one of the two events is gone"


def test_move_clips_moves_events_faces_and_tracks_and_undoes(tmp_path):
    out, media = _tape(tmp_path)
    faces, ids, db = _faces(tmp_path, media)
    before = _where(db)
    moves = tmp_path / "moves.json"
    moves.write_text(json.dumps({"moves": [
        # the first clip of scene 20 goes back to scene 10, then its last on to scene 30
        {"id": 1, "tape": "06", "clip": 4, "from_scene": 20, "to_scene": 10, "username": "flora"},
        {"id": 2, "tape": "06", "clip": 6, "from_scene": 20, "to_scene": 30, "username": "flora"},
        {"id": 3, "tape": "06", "clip": 5, "from_scene": 20, "to_scene": 30, "username": "flora"},
    ]}))
    record = tmp_path / "record.json"
    assert main(["move-clips", str(out), "--moves", str(moves), "--faces", str(faces),
                 "--record", str(record)]) == 0
    doc = json.loads((out / "06" / "events.json").read_text())
    assert [(e["first_clip"], e["last_clip"], e["scene"]) for e in doc["events"]] == [
        (1, 4, 10), (5, 5, 20), (6, 9, 30)]
    assert doc["events"][0]["title"] == "Event 1"
    manifest = json.loads((out / "06" / "clips.json").read_text())
    # scene numbers stay what they were (events.json "scene")
    assert [c["event"] for c in manifest["clips"]] == [10, 10, 10, 10, 20, 30, 30, 30, 30]
    assert manifest["reviewed_dates"]["20"]["clips"] == [5, 5]  # stays with its scene
    rec = json.loads(record.read_text())
    assert [m["id"] for m in rec["moves"]] == [1, 2]
    assert rec["skipped"][0]["why"] == "it is that event's only clip"
    faces_now, tracks, points, linked = _where(db)
    assert faces_now == [(1, ids[10], 2000),  # scene 10, untouched
                         (2, ids[10], 35000),  # in clip 4: to the end of scene 10
                         (3, ids[20], 5000),  # clip 5 moves up to the start of scene 20
                         (4, ids[30], 5000),  # in clip 6: to the start of scene 30
                         (5, ids[30], 13000),  # scene 30 makes room for it
                         (6, ids[20], 1000)]  # linked to the part of track 2 after 10 s
    # Track 2 crossed the end of clip 4: cut there, each part with its footage.
    assert tracks == [(1, ids[10], 31000, 38000, 0),
                      (2, ids[10], 38000, 38000, 1),
                      (3, ids[20], 1000, 1000, 1)]
    assert points == [(1, 31000), (1, 34000), (2, 38000), (3, 1000)]
    assert linked == [(6, 3)]

    assert main(["move-clips", str(out), "--undo", str(record), "--dry-run"]) == 2  # no preview
    # The record remembers the faces database, so a plain --undo puts faces back too.
    assert json.loads(record.read_text())["faces_db"] == str(faces.resolve())
    assert main(["move-clips", str(out), "--undo", str(record)]) == 0
    assert _where(db) == before
    doc = json.loads((out / "06" / "events.json").read_text())
    assert [(e["first_clip"], e["last_clip"]) for e in doc["events"]] == [(1, 3), (4, 6), (7, 9)]
    manifest = json.loads((out / "06" / "clips.json").read_text())
    assert manifest["reviewed_dates"]["20"]["clips"] == [4, 6]


def test_move_clips_dry_run_changes_nothing(tmp_path, capsys):
    out, media = _tape(tmp_path)
    faces, _, db = _faces(tmp_path, media)
    before = ((out / "06" / "events.json").read_text(), _where(db))
    moves = tmp_path / "moves.json"
    moves.write_text(json.dumps({"moves": [
        {"id": 1, "tape": "06", "clip": 3, "from_scene": 10, "to_scene": 20}]}))
    assert main(["move-clips", str(out), "--moves", str(moves), "--faces", str(faces),
                 "--dry-run"]) == 0
    assert "clip 3: scene 10 -> 20" in capsys.readouterr().out
    assert ((out / "06" / "events.json").read_text(), _where(db)) == before


def test_undo_refuses_when_events_changed_since(tmp_path):
    out, media = _tape(tmp_path)
    record = apply_moves(out, [{"id": 1, "tape": "06", "clip": 3, "from_scene": 10,
                                "to_scene": 20}])
    path = out / "06" / "events.json"
    doc = json.loads(path.read_text())
    doc["events"][0]["last_clip"], doc["events"][1]["first_clip"] = 1, 2
    path.write_text(json.dumps(doc))
    with pytest.raises(RuntimeError):
        undo_moves(record)


def test_undo_needs_the_faces_database_when_faces_moved(tmp_path):
    out, media = _tape(tmp_path)
    faces, _, _ = _faces(tmp_path, media)
    record = apply_moves(out, [{"id": 1, "tape": "06", "clip": 4, "from_scene": 20,
                                "to_scene": 10}], faces)
    assert record["moves"][0]["faces"]
    record["faces_db"] = None
    before = (out / "06" / "events.json").read_text()
    with pytest.raises(RuntimeError):
        undo_moves(record)
    assert (out / "06" / "events.json").read_text() == before  # nothing half done


def test_running_a_batch_again_keeps_the_moves_already_recorded(tmp_path, capsys):
    out, media = _tape(tmp_path)
    faces, ids, db = _faces(tmp_path, media)
    before = _where(db)
    record, moves = tmp_path / "record.json", tmp_path / "moves.json"
    first = {"id": 1, "tape": "06", "clip": 4, "from_scene": 20, "to_scene": 10}
    moves.write_text(json.dumps({"moves": [first]}))
    args = ["move-clips", str(out), "--moves", str(moves), "--faces", str(faces),
            "--record", str(record)]
    assert main(args) == 0
    # The same batch again, now with one more: the first is done, the second is new.
    moves.write_text(json.dumps({"moves": [
        first, {"id": 2, "tape": "06", "clip": 6, "from_scene": 20, "to_scene": 30}]}))
    capsys.readouterr()
    assert main(args) == 0
    said = capsys.readouterr().out
    assert "1 moves already in" in said and "clip 6: scene 20 -> 30" in said
    assert "clip 4: scene" not in said and "clip 4 skipped: done" in said
    assert [m["id"] for m in json.loads(record.read_text())["moves"]] == [1, 2]
    # The videos weren't joined again in between: the second run went by the
    # lengths the first one left (scene 20 is 10 s shorter, scene 10 10 s longer),
    # so faces land exactly where one run with both moves puts them.
    assert _where(db)[0] == [(1, ids[10], 2000), (2, ids[10], 35000), (3, ids[20], 5000),
                             (4, ids[30], 5000), (5, ids[30], 13000), (6, ids[20], 1000)]
    # Another faces database with the same record is refused before anything changes.
    (tmp_path / "x").mkdir()
    other, _, _ = _faces(tmp_path / "x", media)
    assert main(["move-clips", str(out), "--moves", str(moves), "--faces", str(other),
                 "--record", str(record)]) == 2
    # Undo with another faces database is refused before anything changes.
    assert main(["move-clips", str(out), "--undo", str(record), "--faces", str(other)]) == 2
    # Undo puts back both.
    assert main(["move-clips", str(out), "--undo", str(record)]) == 0
    assert _where(db) == before
    # The record is retired: no second undo, no running the batch on it again.
    assert json.loads(record.read_text())["undone_at"]
    assert main(["move-clips", str(out), "--undo", str(record)]) == 2
    assert main(args) == 2
    assert _where(db) == before
    doc = json.loads((out / "06" / "events.json").read_text())
    assert [(e["first_clip"], e["last_clip"]) for e in doc["events"]] == [(1, 3), (4, 6), (7, 9)]


def test_dry_run_sees_earlier_moves_of_the_batch(tmp_path):
    out, _ = _tape(tmp_path)
    before = (out / "06" / "events.json").read_text()
    # Clip 4 goes back to scene 10; then clip 5 is scene 20's first clip and can follow.
    batch = [{"id": 1, "tape": "06", "clip": 4, "from_scene": 20, "to_scene": 10},
             {"id": 2, "tape": "06", "clip": 5, "from_scene": 20, "to_scene": 10}]
    preview = apply_moves(out, batch, dry_run=True)
    assert [m["id"] for m in preview["moves"]] == [1, 2] and preview["skipped"] == []
    assert (out / "06" / "events.json").read_text() == before
    real = apply_moves(out, batch)
    assert [m["id"] for m in real["moves"]] == [1, 2]


def test_undo_checks_the_whole_batch_before_putting_anything_back(tmp_path):
    out, _ = _tape(tmp_path)
    record = apply_moves(out, [
        {"id": 1, "tape": "06", "clip": 4, "from_scene": 20, "to_scene": 10},
        {"id": 2, "tape": "06", "clip": 6, "from_scene": 20, "to_scene": 30}])
    path = out / "06" / "events.json"
    doc = json.loads(path.read_text())
    doc["events"][0]["last_clip"] = 3  # someone changed the first move's edge
    path.write_text(json.dumps(doc))
    changed = path.read_text()
    with pytest.raises(RuntimeError):
        undo_moves(record)
    assert path.read_text() == changed  # the newer move wasn't put back either


def test_nothing_moves_when_the_record_cannot_be_written(tmp_path):
    out, media = _tape(tmp_path)
    faces, _, db = _faces(tmp_path, media)
    before = ((out / "06" / "events.json").read_text(), _where(db))
    moves = tmp_path / "moves.json"
    moves.write_text(json.dumps({"moves": [
        {"id": 1, "tape": "06", "clip": 4, "from_scene": 20, "to_scene": 10}]}))
    assert main(["move-clips", str(out), "--moves", str(moves), "--faces", str(faces),
                 "--record", str(tmp_path / "no-such-folder" / "record.json")]) == 2
    assert ((out / "06" / "events.json").read_text(), _where(db)) == before


def test_clip_moves_stay_within_videos_a_login_may_see(site):
    url, lib, store = site  # tape 13: scene 1 = clips 1-2, scene 2 = clip 3
    flora, ben = _login(url, "flora"), _login(url, "ben")
    store.set_visibility("scene:13:2", "private", [], "ben")
    move = url + "/api/scenes/13%3A1/move-clip"
    # Flora can't move a clip into a video she may not see (to her there's none after).
    assert flora(move, "POST", {"clip": 2, "to": "next"})[0] == 400
    assert flora(url + "/api/scenes/13%3A2/move-clip", "POST", {"clip": 3, "to": "prev"})[0] == 404
    assert ben(move, "POST", {"clip": 2, "to": "next"})[0] == 200
    mid = store.clip_moves()[0]["id"]
    # Ben's move into his private video is not listed for Flora, and she can't undo it.
    assert json.loads(flora(url + "/api/library")[2])["clip_moves"] == []
    assert flora(url + f"/api/clip-moves/{mid}/undo", "POST")[0] == 404
    assert len(json.loads(ben(url + "/api/library")[2])["clip_moves"]) == 1
    assert flora(url + "/media/vframe/13%3A2/0")[0] == 404
