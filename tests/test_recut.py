"""Cutting a tape's videos somewhere else (homevideo.recut, made by ``move-clips``)."""
import copy
import hashlib
import json
import shutil
import sqlite3
import subprocess

import pytest

from conftest import needs_ffmpeg
from homevideo import recut
from homevideo.cli import main
from homevideo.faces.cluster import keyframe_times_on_scenes
from homevideo.faces.store import FaceStore
from homevideo.recut import face_rules, halve, plan
from homevideo.scenes import plan_tape
from homevideo.site.library import Library

FPS = 30000 / 1001


# ---- working it out ---------------------------------------------------------------

def _tape():
    """Four clips of 10 s; videos 1 (clips 1-2), 2 (clip 3) and 5 (clip 4)."""
    clips = [{"index": i, "file": f"06_clip{i:03d}.mp4", "start": 10.0 * (i - 1), "end": 10.0 * i,
              "duration": 10.0, "keyframes": [f"keyframes/{i}.jpg"]} for i in range(1, 5)]
    events = [{"first_clip": a, "last_clip": b, "scene": n, "title": f"Event {n}",
               "on_screen_date": None} for n, a, b in ((1, 1, 2), (2, 3, 3), (5, 4, 4))]
    return {"events": events}, {
        "source": {"file": "06.mov", "fps": FPS}, "clips": clips,
        "events": [{"event": e["scene"], **e} for e in events],
        "scenes": [{"scene": e["scene"], "first_clip": e["first_clip"], "last_clip": e["last_clip"],
                    "file": f"06_scene{e['scene']:03d}.mp4"} for e in events],
        "reviewed_dates": {"1": {"date": "1990", "clips": [1, 2]}, "5": {"date": "1991", "clips": [4, 4]},
                           "2": {"date": "1992", "clips": [1, 1]}}}


def _edge(at, scene=1, other=2, **more):
    return {"kind": "edge", "tape": "06", "scene": scene, "other": other, "at": at, **more}


def _split(at, scene=1, other=9, **more):
    return {"kind": "split", "tape": "06", "scene": scene, "other": other, "at": at, **more}


def _spans(planned):
    return [(e["scene"], e["first_clip"], e["last_clip"]) for e in planned["doc"]["events"]]


def test_an_edge_inside_a_clip_cuts_it_in_two_and_everything_after_moves_up():
    doc, manifest = _tape()
    before = copy.deepcopy((doc, manifest))
    status, p = plan(doc, manifest, _edge(24.0))  # 4 s of the next video come to this one
    assert status == "ok" and (doc, manifest) == before  # (nothing given is changed)
    assert _spans(p) == [(1, 1, 3), (2, 4, 4), (5, 5, 5)]
    clips = p["manifest"]["clips"]
    assert [c["index"] for c in clips] == [1, 2, 3, 4, 5]
    a, b = clips[2], clips[3]
    assert a["start"] == 20.0 and a["end"] == b["start"] and b["end"] == 30.0
    assert abs(a["end"] - 24.0) < 0.05 and a["file"] != b["file"]
    # Just between two frames, so that each is in one half for certain.
    assert abs((a["end"] * FPS) % 1 - 0.5) < 0.05
    # The still was taken 5 s into the clip: it is the second half's, where it is now.
    assert a["keyframes"] == [] and b["keyframes"] == ["keyframes/3.jpg"]
    assert abs(b["keyframe_times"][0] - (25.0 - b["start"])) < 0.002
    assert p["manifest"]["replaced_clip_files"] == ["06_clip003.mp4"]
    # The videos as they are until joined again still say what is in them; reviewed dates
    # go with their events (one that no longer fitted before is left as it was).
    assert [(s["first_clip"], s["last_clip"]) for s in p["manifest"]["scenes"]] == [(1, 2), (3, 4), (5, 5)]
    assert {k: v["clips"] for k, v in p["manifest"]["reviewed_dates"].items()} == {
        "1": [1, 3], "5": [5, 5], "2": [1, 1]}


def test_a_cut_where_the_clips_meet_encodes_nothing():
    doc, manifest = _tape()
    status, p = plan(doc, manifest, _edge(10.04))
    assert status == "ok" and p["cut"] is None and _spans(p) == [(1, 1, 1), (2, 2, 3), (5, 4, 4)]
    assert plan(doc, manifest, _edge(19.95))[0] == "done"


@pytest.mark.parametrize("at", [1.0, 19.0, 9.05, 2.3])
def test_a_second_stays_enough_once_the_cut_is_on_a_frame(at):
    doc, manifest = _tape()
    assert plan(doc, manifest, _split(at))[0] == "ok"
    assert plan(doc, manifest, _split(at, side="before"))[0] == "ok"


def test_a_part_becomes_a_video_of_its_own():
    doc, manifest = _tape()
    status, p = plan(doc, manifest, _split(10.0, title="The party"))
    assert status == "ok" and _spans(p) == [(1, 1, 1), (9, 2, 2), (2, 3, 3), (5, 4, 4)]
    assert p["doc"]["events"][1]["title"] == "The party"
    assert p["manifest"]["reviewed_dates"]["9"] == {"date": "1990", "clips": [2, 2]}
    status, p = plan(doc, manifest, _split(10.0, side="before", blank=True))
    assert _spans(p) == [(9, 1, 1), (1, 2, 2), (2, 3, 3), (5, 4, 4)]
    assert p["doc"]["events"][0]["title"] == "Blank or noise"
    assert "9" not in p["manifest"]["reviewed_dates"]
    assert plan(p["doc"], p["manifest"], _split(12.0))[0] == "done"


@pytest.mark.parametrize("item, why", [
    (_edge(5.0, scene=2, other=1), "not next to each other"), (_edge(5.0, scene=1, other=5), "not next"),
    (_edge(35.0), "not in the video"), (_edge(29.6), "nothing in it"), (_edge(0.4), "nothing in it"),
    (_edge(15.0, scene=3), "gone"), (_edge(15.0, other=3), "gone"), (_split(19.6), "nothing in it"),
    (_split(25.0), "not in the video")])
def test_a_change_that_no_longer_fits_is_refused(item, why):
    status, planned = plan(*_tape(), item)
    assert why in status and planned is None


def test_nothing_is_cut_in_what_never_was_a_tape():
    doc, manifest = _tape()
    manifest["settings"] = {"mode": "copy", "compilation": True}
    assert "not cut from a tape" in plan(doc, manifest, _edge(24.0))[0]


def test_what_is_left_out_of_a_clip_stays_left_out():
    clip = {**_tape()[1]["clips"][0], "keep": {"from": 1.0, "to": 9.0},
            "recorded_at": "1996-09-14T10:20:30", "recorded_at_source": "dv-timestamp"}
    a, b = halve(clip, 4.0, "06")
    assert a["keep"] == {"from": 1.0} and b["keep"] == {"to": 5.0}
    assert a["recorded_at"] == "1996-09-14T10:20:30" and b["recorded_at"] == "1996-09-14T10:20:34"
    with pytest.raises(recut.Refused):
        halve(clip, 0.5, "06")


def test_a_later_number_is_put_in_time_after_the_video_it_follows():
    doc, manifest = _tape()
    _, p = plan(doc, manifest, _split(10.0))
    events = [{"event": e["scene"], **e} for e in p["doc"]["events"]]
    scenes = plan_tape({**p["manifest"], "events": events})
    assert [(s["scene"], s.get("order")) for s in scenes] == [(1, None), (9, 1), (2, None), (5, None)]


def test_times_on_the_old_videos_become_times_on_the_new_ones():
    doc, manifest = _tape()
    old = {e["scene"]: e for e in doc["events"]}
    status, p = plan(doc, manifest, _edge(24.0))
    new = {e["scene"]: e for e in p["doc"]["events"]}
    pick = lambda d: {n: d[n] for n in (1, 2)}
    at = round(p["halves"][0]["end"] * 1000) - 20000
    rules, ends = face_rules((manifest["clips"], pick(old)), (p["manifest"]["clips"], pick(new)),
                             {1: 20.0, 2: 10.0})
    assert rules == [(2, 0, at, 1, 20000), (2, at, None, 2, -at)] and ends == {1: 20000 + at, 2: 10000 - at}
    # A joined file is a little longer per clip than its picture: later parts lie later in it.
    rules, ends = face_rules((manifest["clips"], pick(old)), (p["manifest"]["clips"], pick(new)),
                             {1: 20.06, 2: 10.03})
    assert rules[0] == (2, 0, at, 1, 20060) and abs(ends[1] - 20090 - at) <= 1


# ---- making it, on a real (made-up) tape ----------------------------------------------

def _frames(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-count_frames", "-select_streams", "v",
                          "-show_entries", "stream=nb_read_frames", "-of", "csv=p=0", str(path)],
                         capture_output=True, text=True, check=True)
    assert out.stderr == ""  # (a badly joined file complains as it is decoded)
    return int(out.stdout.strip().strip(","))


@pytest.fixture(scope="module")
def cut_tape(dv_tape, tmp_path_factory):
    """The tape in three 4-second clips, in videos 1 (clips 1-2) and 2 (clip 3)."""
    root = tmp_path_factory.mktemp("cut")
    out = root / "out"
    assert main(["batch", str(dv_tape.parent), "-o", str(out), "--preset", "ultrafast",
                 "--crf", "30"]) == 0
    events = [{"first_clip": 1, "last_clip": 2, "title": "Red and green", "scene": 1},
              {"first_clip": 3, "last_clip": 3, "title": "Blue", "scene": 2}]
    (out / "tape01" / "events.json").write_text(json.dumps({"events": events}))
    assert main(["events", str(out / "tape01")]) == 0
    assert main(["scenes", str(out), "--dest", str(root / "scenes")]) == 0
    return root


@pytest.fixture
def made(cut_tape, tmp_path):
    root = tmp_path / "copy"
    shutil.copytree(cut_tape, root)
    path = root / "out" / "tape01" / "clips.json"
    m = json.loads(path.read_text().replace(str(cut_tape), str(root)))
    path.write_text(json.dumps(m))
    return root


def _move(root, items, *more):
    (root / "moves.json").write_text(json.dumps({"moves": items}))
    record = root / "record.json"
    assert main(["move-clips", str(root / "out"), "--moves", str(root / "moves.json"),
                 "--record", str(record), *more]) == 0
    return json.loads(record.read_text())


def _item(kind, at, other, **more):
    return {"id": 1, "kind": kind, "tape": "tape01", "scene": 1, "other": other, "at": at,
            "username": "flora", **more}


def _videos(root):
    lib = Library(root / "out")
    lib.refresh()
    return {s["scene"]: s for s in lib.scenes.values()}


@needs_ffmpeg
def test_a_video_ends_later_and_can_be_put_back(made, dv_tape):
    tape = made / "out" / "tape01"
    sums = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in (dv_tape, *tape.glob("*_clip*.mp4"))}
    old = _videos(made)
    was = {n: _frames(s["_video"]) for n, s in old.items()}
    untouched = (tape / "clips.json").read_text(), (tape / "events.json").read_text()
    faces = made / "faces.db"
    FaceStore(faces)
    db = sqlite3.connect(faces)
    with db:
        ids = {n: db.execute("INSERT INTO media (path, kind, width) VALUES (?, 'video', 640)",
                             (str(s["_video"]),)).lastrowid for n, s in old.items()}
        for ms in (500, 3000):
            db.execute("INSERT INTO face (media_id, frame_ms, x1, y1, x2, y2, source)"
                       " VALUES (?, ?, 0.1, 0.1, 0.2, 0.2, 'engine')", (ids[2], ms))
    where = lambda: db.execute("SELECT media_id, frame_ms FROM face ORDER BY id").fetchall()

    rec = _move(made, [_item("edge", 10.0, 2)], "--faces", str(faces))
    assert len(rec["moves"]) == 1 and rec["skipped"] == []
    assert main(["scenes", str(made / "out"), "--dest", str(made / "scenes")]) == 0
    now = _videos(made)
    counts = {n: _frames(s["_video"]) for n, s in now.items()}
    assert sum(counts.values()) == sum(was.values())  # not a frame lost or shown twice
    assert abs(counts[1] / FPS - 10.0) < 0.05
    assert abs(now[1]["_on_tape"][-1][0] + now[1]["_on_tape"][-1][1] - 10.0) < 0.05
    assert len(now[1]["frames"]) == 3 and all((tape / f).exists() for f in now[1]["_frames"])
    (one, first), (two, second) = where()
    assert (one, two) == (ids[1], ids[2]) and abs(first - 8500) < 90 and abs(second - 1000) < 40
    # The stills' times, as the face search has them, are the site's.
    times = keyframe_times_on_scenes(made / "out", [str(now[1]["_video"])])[str(now[1]["_video"])]
    assert [round(t, 1) for _, t in times] == [round(t, 1) for t, _ in now[1]["frames"]]
    # The tape and every clip file are what they were.
    assert {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in sums} == sums
    # Running the same moves again finds nothing left to do.
    again = _move(made, [_item("edge", 10.0, 2)], "--faces", str(faces))
    assert len(again["moves"]) == 1 and again["skipped"][0]["why"] == "done"

    assert main(["move-clips", str(made / "out"), "--undo", str(made / "record.json")]) == 0
    assert where() == [(ids[2], 500), (ids[2], 3000)]
    assert main(["scenes", str(made / "out"), "--dest", str(made / "scenes")]) == 0
    m = json.loads((tape / "clips.json").read_text())
    assert m["clips"] == json.loads(untouched[0])["clips"]
    assert json.loads((tape / "events.json").read_text()) == json.loads(untouched[1])
    assert {n: _frames(s["_video"]) for n, s in _videos(made).items()} == was


@needs_ffmpeg
def test_a_start_is_left_out_and_the_rest_is_split(made):
    faces = made / "faces.db"
    FaceStore(faces)
    db = sqlite3.connect(faces)
    with db:
        video = str(_videos(made)[1]["_video"])
        mid = db.execute("INSERT INTO media (path, kind, width) VALUES (?, 'video', 640)", (video,)).lastrowid
        track = db.execute("INSERT INTO track (media_id, scan_key, video_person, start_ms, end_ms, run,"
                           " created_at) VALUES (?, 'k', 1, 5000, 7000, 'r', 0)", (mid,)).lastrowid
        db.executemany("INSERT INTO track_point (track_id, t_ms) VALUES (?, ?)",
                       [(track, 5000), (track, 5500), (track, 7000)])
    rec = _move(made, [_item("split", 1.5, 3, side="before", blank=True),
                       {**_item("split", 6.0, 4, title="More green"), "id": 2}], "--faces", str(faces))
    assert len(rec["moves"]) == 2
    assert main(["scenes", str(made / "out"), "--dest", str(made / "scenes")]) == 0
    now = _videos(made)
    assert [(n, s["title"], s["blank"]) for n, s in now.items()] == [
        (3, "Blank or noise", True), (1, "Red and green", False), (4, "More green", False), (2, "Blue", False)]
    assert [round(s["duration"], 1) for s in now.values()] == [1.5, 4.5, 2.0, 4.0]
    assert sum(_frames(s["_video"]) for s in now.values()) == 360
    # Someone on screen across the cut is on both videos, from the moment each has.
    rows = db.execute("SELECT m.path, m.width, t.start_ms, t.end_ms FROM track t JOIN media m"
                      " ON m.id = t.media_id ORDER BY t.id").fetchall()
    assert [r[0] for r in rows] == [str(now[1]["_video"]), str(now[4]["_video"])]
    assert rows[1][1] == 640 and abs(rows[0][2] - 3500) < 60 and abs(rows[0][3] - 4000) < 60
    assert abs(rows[1][2] - 1000) < 60


@pytest.mark.parametrize("at", [10.0, 15.0])  # where two clips meet, and inside one
def test_what_was_written_down_since_outlives_an_undo(tmp_path, monkeypatch, at):
    monkeypatch.setattr("homevideo.clipmoves.cut_halves", lambda tape_dir, planned: None)
    doc, manifest = _tape()
    tape = tmp_path / "out" / "06"
    tape.mkdir(parents=True)
    (tape / "events.json").write_text(json.dumps(doc))
    path = tape / "clips.json"
    path.write_text(json.dumps(manifest))
    assert main(["events", str(tape)]) == 0
    manifest = json.loads(path.read_text())
    rec = _move(tmp_path, [{**_split(at, title="Part 2"), "id": 1}])
    assert len(rec["moves"]) == 1
    m = json.loads(path.read_text())
    last = m["clips"][-1]
    last["people"], last["keep"] = ["Gilbert"], {"to": 9.0}
    m["reviewed_dates"]["5"] = {"date": "1999", "clips": [last["index"]] * 2}
    del m["reviewed_dates"]["2"]
    path.write_text(json.dumps(m))
    assert main(["move-clips", str(tmp_path / "out"), "--undo", str(tmp_path / "record.json")]) == 0
    m = json.loads(path.read_text())
    assert m["clips"][:3] == manifest["clips"][:3]
    assert m["clips"][3] == {**manifest["clips"][3], "people": ["Gilbert"], "keep": {"to": 9.0}}
    assert m["reviewed_dates"] == {"1": manifest["reviewed_dates"]["1"], "5": {"date": "1999", "clips": [4, 4]}}
    assert [(s["scene"], s["first_clip"], s["last_clip"]) for s in m["scenes"]] == [(1, 1, 2), (2, 3, 3), (5, 4, 4)]


@needs_ffmpeg
def test_a_stray_moment_at_the_end_is_left_out(made):
    was = sum(_frames(s["_video"]) for s in _videos(made).values())
    rec = _move(made, [_item("split", 7.7, 3, side="after", blank=True)])
    assert len(rec["moves"]) == 1 and rec["skipped"] == []
    assert main(["scenes", str(made / "out"), "--dest", str(made / "scenes")]) == 0
    now = _videos(made)
    assert [(n, round(s["duration"], 1), s["blank"]) for n, s in now.items()] == [
        (1, 7.7, False), (3, 0.3, True), (2, 4.0, False)]
    assert sum(_frames(s["_video"]) for s in now.values()) == was


@needs_ffmpeg
def test_a_cut_that_would_not_join_up_changes_nothing(made, monkeypatch):
    tape = made / "out" / "tape01"
    before = sorted(p.name for p in tape.iterdir()), (tape / "clips.json").read_text()
    monkeypatch.setattr(recut, "made_with", lambda clip: {"crf": 30, "preset": "medium"})
    rec = _move(made, [_item("edge", 10.0, 2)])
    assert rec["moves"] == [] and "can't be joined" in rec["skipped"][0]["why"]
    assert (sorted(p.name for p in tape.iterdir()), (tape / "clips.json").read_text()) == before


@needs_ffmpeg
def test_the_settings_a_clip_was_made_with_are_read_from_it(made):
    assert recut.made_with(made / "out" / "tape01" / "tape01_clip001.mp4") == {
        "crf": 30, "preset": "ultrafast"}


def test_a_dry_run_plans_and_writes_nothing(tmp_path):
    doc, manifest = _tape()
    tape = tmp_path / "out" / "06"
    tape.mkdir(parents=True)
    (tape / "events.json").write_text(json.dumps(doc))
    (tape / "clips.json").write_text(json.dumps(manifest))
    before = {p.name: p.read_text() for p in tape.iterdir()}
    from homevideo.clipmoves import apply_moves
    rec = apply_moves(tmp_path / "out", [{**_split(5.0), "id": 1}, {**_edge(25.0, scene=9, other=2), "id": 2}],
                      dry_run=True)
    assert len(rec["moves"]) == 2 and rec["skipped"] == []
    assert {p.name: p.read_text() for p in tape.iterdir()} == before
