"""Following people through a video: scan helpers, tracks, people per video, clustering."""

import datetime as dt
import json
import subprocess

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

from homevideo.faces import cluster, scan, tracks  # noqa: E402


def _vec(*head, n=512):
    v = np.asarray(list(head) + [0.0] * (n - len(head)), np.float32)
    return v / np.linalg.norm(v)


A, B, C = _vec(1.0), _vec(0.0, 1.0), _vec(0.0, 0.0, 1.0)
RED, BLUE = _vec(0, 0, 0, 1.0), _vec(0, 0, 0, 0, 1.0)


def _kps(box):
    x1, y1, x2, y2 = box
    w, h = x2 - x1, y2 - y1
    pts = [(x1 + .3 * w, y1 + .4 * h), (x1 + .7 * w, y1 + .4 * h), (x1 + .5 * w, y1 + .6 * h),
           (x1 + .35 * w, y1 + .8 * h), (x1 + .65 * w, y1 + .8 * h)]
    return np.asarray(pts, np.float32).reshape(-1)


def _arrays(n_frames, faces, bodies=(), cuts=()):
    """faces/bodies: lists of (frame, box 0-1, vector)."""
    dist = np.zeros(n_frames, np.float32)
    dist[0] = 1.0
    for c in cuts:
        dist[c] = 0.9
    return {
        "times": np.arange(n_frames, dtype=np.float32),
        "hist_dist": dist,
        "f_frame": np.asarray([f for f, _, _ in faces], np.int32),
        "f_box": np.asarray([b for _, b, _ in faces], np.float32).reshape(-1, 4),
        "f_kps": np.asarray([_kps(b) for _, b, _ in faces], np.float32).reshape(-1, 10),
        "f_score": np.full(len(faces), 0.9, np.float32),
        "f_sharp": np.full(len(faces), 200.0, np.float32),
        "f_vec": np.asarray([v for _, _, v in faces], np.float32).reshape(-1, 512),
        "b_frame": np.asarray([f for f, _, _ in bodies], np.int32),
        "b_box": np.asarray([b for _, b, _ in bodies], np.float32).reshape(-1, 4),
        "b_score": np.full(len(bodies), 0.8, np.float32),
        "b_vec": np.asarray([v for _, _, v in bodies], np.float32).reshape(-1, 512),
    }


META = {"height": 480, "settings": {"fps": 1.0}, "video": "/v/06/06_scene001.mp4",
        "key": "06__06_scene001"}


def test_shots_start_where_colours_jump():
    assert tracks.shots_of([1.0, 0.1, 0.2, 0.9, 0.1, 0.5]) == [0, 0, 0, 1, 1, 2]


def test_face_sits_on_the_body_whose_head_it_is():
    faces = [(0.42, 0.10, 0.52, 0.22), (0.05, 0.75, 0.1, 0.85)]  # second: at hip height
    bodies = [(0.0, 0.3, 0.3, 1.0), (0.35, 0.05, 0.6, 0.95)]
    assert tracks.pair_faces_bodies(faces, bodies) == {0: 1}


def test_tracks_follow_faces_and_split_at_cuts():
    left, right = (0.1, 0.1, 0.2, 0.25), (0.6, 0.1, 0.7, 0.25)
    faces = [(0, left, A), (0, right, B), (1, left, A), (1, (0.62, 0.1, 0.72, 0.25), B),
             (2, (0.65, 0.1, 0.75, 0.25), A), (2, left, B),  # they swap places: fingerprints win
             (3, left, A), (4, left, A)]
    a = _arrays(5, faces, cuts=[3])
    found, shot_of = tracks.build_tracks(a, 480)
    assert shot_of == [0, 0, 0, 1, 1]
    spans = sorted((t.frames, [int(np.argmax(a["f_vec"][f])) for f in t.faces]) for t in found)
    assert spans == [([0, 1, 2], [0, 0, 0]), ([0, 1, 2], [1, 1, 1]), ([3, 4], [0, 0])]


def test_turned_away_person_keeps_their_track_by_clothes():
    head, body = (0.42, 0.10, 0.52, 0.22), (0.35, 0.05, 0.6, 0.95)
    faces = [(0, head, A), (1, head, A)]  # then turns away
    bodies = [(0, body, RED), (1, body, RED), (2, (0.37, 0.05, 0.62, 0.95), RED),
              (3, (0.40, 0.05, 0.65, 0.95), RED)]
    found, _ = tracks.build_tracks(_arrays(4, faces, bodies), 480)
    assert len(found) == 1
    assert found[0].frames == [0, 1, 2, 3] and found[0].faces[2:] == [-1, -1]


def test_people_join_across_shots_and_faceless_tracks_join_by_clothes():
    head, body = (0.42, 0.10, 0.52, 0.22), (0.35, 0.05, 0.6, 0.95)
    other_head, other_body = (0.05, 0.10, 0.12, 0.2), (0.0, 0.05, 0.2, 0.9)
    faces = [(0, head, A), (1, head, A), (0, other_head, B), (1, other_head, B),
             (3, head, A), (4, head, A)]  # A again after a cut
    bodies = [(0, body, RED), (1, body, RED), (0, other_body, BLUE), (1, other_body, BLUE),
              (6, body, RED), (7, body, RED), (8, body, RED)]  # shot 3: A's back only
    a = _arrays(9, faces, bodies, cuts=[3, 6])
    res = tracks.analyse(a, META)
    people = {p["person"]: p for p in res["people"]}
    assert len(people) == 2
    a_person = next(t["person"] for t in res["tracks"] if t["shot"] == 1)
    back = next(t for t in res["tracks"] if t["shot"] == 2)
    assert back["person"] == a_person and back["faces"] == 0 and back["body_only"] == 3
    assert people[a_person]["seconds"] == 7.0
    json.dumps(tracks.to_json(res))  # serialisable without vectors


def test_two_people_on_screen_together_are_never_one_person():
    faces = [(0, (0.1, 0.1, 0.2, 0.25), A), (0, (0.6, 0.1, 0.7, 0.25), _vec(0.9, 0.3)),
             (1, (0.1, 0.1, 0.2, 0.25), A), (1, (0.6, 0.1, 0.7, 0.25), _vec(0.9, 0.3))]
    res = tracks.analyse(_arrays(2, faces), META)
    assert len(res["people"]) == 2


def test_quality_prefers_big_sharp_frontal_faces():
    box = (0.1, 0.1, 0.25, 0.3)
    good = tracks.face_quality(box, _kps(box), 0.9, 200, 480)
    small = tracks.face_quality((0.1, 0.1, 0.12, 0.12), _kps((0.1, 0.1, 0.12, 0.12)), 0.9, 200,
                                480)
    k = _kps(box).reshape(5, 2)
    k[2, 0] = k[1, 0]  # nose under one eye: turned sideways
    side = tracks.face_quality(box, k, 0.9, 200, 480)
    blurry = tracks.face_quality(box, _kps(box), 0.9, 10, 480)
    assert good > side and good > small and good > blurry


# ---------------------------------------------------------------- scan helpers

def test_window_and_keys():
    w = scan.parse_window("08:00-22:00")
    assert scan.in_window(w, dt.datetime(2026, 12, 13, 9, 0))
    assert not scan.in_window(w, dt.datetime(2026, 12, 13, 23, 0))
    night = scan.parse_window("22:00-06:00")
    assert scan.in_window(night, dt.datetime(2026, 12, 13, 23, 0))
    assert scan.video_key(__import__("pathlib").Path("/x/VHS 2/VHS 2_scene064.mp4")) == \
        "VHS_2__VHS_2_scene064"


def test_scan_writes_and_skips_done_videos(tmp_path):
    video = tmp_path / "t1" / "t1_scene001.mp4"
    video.parent.mkdir()
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
                    "testsrc=size=160x120:rate=10:duration=3", "-pix_fmt", "yuv420p",
                    str(video)], check=True, stdin=subprocess.DEVNULL)
    got = [t for t, _ in scan.frames(str(video), 1.0)]
    assert got == [0.0, 1.0, 2.0]

    class Fake:
        models = {"faces": "fake"}

        def scan(self, path, fps, threshold, body_threshold, progress=None):
            a = _arrays(3, [(1, (0.1, 0.1, 0.3, 0.4), A)])
            return a, {"frames": 3, "faces": 1, "bodies": 0, "width": 160, "height": 120,
                       "duration": 3.0, "field_order": None}

    scan._WORKER["scanner"] = Fake()
    settings = scan.settings_of(1.0, 0.5, 0.4, False, False)
    out = tmp_path / "scan"
    out.mkdir()
    assert not scan.is_done(out, video, settings)
    meta = scan._scan_one(str(video), str(out), settings)
    assert meta["key"] == "t1__t1_scene001"
    assert scan.is_done(out, video, settings)
    assert not scan.is_done(out, video, {**settings, "fps": 2.0})
    a, m = scan.load(out, meta["key"])
    assert a["f_vec"].dtype == np.float32 and a["f_vec"].shape == (1, 512)
    assert m["video"] == str(video)


def test_yolox_decode_places_boxes_on_the_grid():
    from homevideo.faces.bodies import decode

    out = decode(np.zeros((1, (80 // 8) ** 2 + (80 // 16) ** 2 + (80 // 32) ** 2, 6), np.float32),
                 (80, 80))
    assert out.shape[1] == 100 + 25 + 4
    assert out[0, 1, 0] == 8.0 and out[0, 1, 2] == 8.0  # second cell of stride 8: x=8, w=8


# ---------------------------------------------------------------- naming

def test_on_video_names_and_decisions():
    result = {"tracks": [
        {"person": 0, "points": [{"t": 1.0, "face": [0.1, 0.1, 0.2, 0.3]}]},
        {"person": 1, "points": [{"t": 1.0, "face": [0.6, 0.1, 0.7, 0.3]}]}]}
    vecs = {0: A, 1: B}
    known = [{"id": 7, "frame_ms": 1100, "box": [0.11, 0.1, 0.21, 0.3], "vec": None,
              "locked": 1, "name": "Gilbert"},
             {"id": 8, "frame_ms": None, "box": [0, 0, 1, 1], "vec": B.tolist(), "locked": 0,
              "name": "Imogen"}]
    got = cluster.on_video_names(result, vecs, known)
    assert got[0]["name"] == "Gilbert" and got[1]["name"] == "Imogen"

    gal = {"names": np.asarray(["Gilbert", "Gilbert", "Imogen"]),
           "vec": np.stack([A, _vec(0.95, 0.3), B]), "tapes": np.asarray(["06", "07", "06"])}
    scored = cluster.knn_scores(np.stack([_vec(1.0, 0.1)]), gal, k=2)[0]
    assert scored[0][1] == "Gilbert"
    assert cluster.decide(scored)[1] == "looks-like"
    assert cluster.decide([(0.45, "Gilbert"), (0.43, "Imogen")])[1] == "suggest"
    assert cluster.decide([(0.2, "Gilbert")])[1] == "unknown"
    # Leaving out the same tape leaves only the other Gilbert face.
    hidden = cluster.knn_scores(np.stack([A]), gal, ["06"], k=2)[0]
    assert [n for _, n in hidden] == ["Gilbert"]


def test_cluster_keeps_people_of_one_video_apart():
    pytest.importorskip("scipy")
    vecs = np.stack([A, _vec(1.0, 0.05), _vec(0.98, 0.1), B])
    groups = cluster.cluster(vecs, 0.5, ["v1", "v1", "v2", "v3"])
    assert groups[0] != groups[1]
    assert groups[2] in (groups[0], groups[1]) and groups[3] not in (groups[0], groups[1])
    assert cluster.tape_of("/o/06/keyframes/06_clip001_1.jpg") == "06"
    assert cluster.tape_of("/v/VHS 2/VHS 2_scene064.mp4") == "VHS 2"


def test_read_only_store_changes_nothing(tmp_path):
    import sqlite3

    from homevideo.faces.store import FaceStore

    db = tmp_path / "faces.db"
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    con.commit()
    con.close()
    before = db.read_bytes()
    store = FaceStore(db, read_only=True)
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM meta").fetchone()[0] == 0
    with pytest.raises(PermissionError):
        with store.connect(write=True):
            pass
    assert db.read_bytes() == before
    with pytest.raises(FileNotFoundError):
        FaceStore(tmp_path / "missing.db", read_only=True)


def test_tiny_faces_without_a_body_are_dropped_not_fatal():
    tiny = (0.5, 0.5, 0.52, 0.52)  # about 10 px high on a 480-line frame
    big = (0.1, 0.1, 0.3, 0.4)
    faces = [(i, tiny, B) for i in range(4)] + [(i, big, A) for i in range(4)]
    res = tracks.analyse(_arrays(4, faces), META)
    assert len(res["tracks"]) == 1 and res["tracks"][0]["faces"] == 4


def test_cluster_never_merges_one_videos_people_however_big_the_group():
    pytest.importorskip("scipy")
    vecs = np.stack([A] * 10)
    videos = ["v1", "v1"] + [f"v{i}" for i in range(2, 10)]
    groups = cluster.cluster(vecs, 0.5, videos)
    assert groups[0] != groups[1]
    assert len(set(groups[2:])) <= 2  # the rest still group with one of them


def test_tracks_for_one_key_keep_other_videos_vectors(tmp_path):
    scan_dir, out = tmp_path / "scan", tmp_path / "tracks"
    scan_dir.mkdir()
    for key, v in (("06__06_scene001", A), ("06__06_scene002", B)):
        a = _arrays(3, [(i, (0.1, 0.1, 0.3, 0.4), v) for i in range(3)])
        np.savez_compressed(scan_dir / f"{key}.npz", **a)
        (scan_dir / f"{key}.json").write_text(json.dumps({**META, "key": key}))
    tracks.run(scan_dir, out)
    tracks.run(scan_dir, out, keys=["06__06_scene002"])
    z = np.load(out / "people-vectors.npz")
    assert sorted(str(k).split("#")[0] for k in z["keys"]) == ["06__06_scene001",
                                                               "06__06_scene002"]
    t = np.load(out / "track-vectors.npz")
    assert len(t["keys"]) == 2


def test_two_bodies_at_once_keep_tracks_apart_even_when_faces_take_turns():
    def summ(frames, faced, vec, body):
        return {"vec": vec, "vec2": None, "body": body, "quality": 0.5,
                "rep": {"t": 0.0, "box": [0, 0, 1, 1], "kind": "face", "quality": 0.5},
                "frames": set(frames), "face_frames": set(faced), "body_frames": set(frames),
                "best": [0]}
    ts = [tracks.Track(shot=0, frames=[0, 1, 2, 3], faces=[0, 1, -1, -1], bodies=[0, 1, 2, 3]),
          tracks.Track(shot=0, frames=[0, 1, 2, 3], faces=[-1, -1, 2, 3], bodies=[4, 5, 6, 7])]
    sums = [summ(range(4), [0, 1], A, RED), summ(range(4), [2, 3], _vec(0.95, 0.3), BLUE)]
    groups = tracks.group_video(ts, sums)
    assert groups[0] != groups[1]


def test_vector_archives_are_rewritten_even_when_empty(tmp_path):
    scan_dir, out = tmp_path / "scan", tmp_path / "tracks"
    scan_dir.mkdir()
    key = "06__06_scene001"
    a = _arrays(3, [(i, (0.1, 0.1, 0.3, 0.4), A) for i in range(3)])
    np.savez_compressed(scan_dir / f"{key}.npz", **a)
    (scan_dir / f"{key}.json").write_text(json.dumps({**META, "key": key}))
    tracks.run(scan_dir, out)
    assert len(np.load(out / "people-vectors.npz")["keys"]) == 1
    np.savez_compressed(scan_dir / f"{key}.npz", **_arrays(3, []))
    tracks.run(scan_dir, out)
    for f in ("people-vectors.npz", "track-vectors.npz"):
        z = np.load(out / f)
        assert len(z["keys"]) == 0 and z["vec"].shape == (0, 512)


def test_age_aware_naming_rules_out_the_unborn_and_compares_kids_at_their_age():
    kid_then, kid_later = _vec(1.0, 0.3), _vec(0.3, 1.0)
    gal = {"names": np.asarray(["Kid"] * 6 + ["Grandpa"] * 3),
           "vec": np.stack([kid_then] * 3 + [kid_later] * 3 + [A] * 3),
           "tapes": np.asarray(["t1"] * 9),
           "years": np.asarray([1993.0] * 3 + [2005.0] * 3 + [1990.0] * 3)}
    births = {"Kid": (1990.0, False)}
    probe = np.stack([_vec(1.0, 0.25)])
    plain = cluster.knn_scores(probe, gal)[0]
    aged = cluster.knn_scores(probe, gal, target_years=[1993.5], births=births)[0]
    assert dict((n, s) for s, n in aged)["Kid"] > dict((n, s) for s, n in plain)["Kid"]
    before = cluster.knn_scores(probe, gal, target_years=[1985.0], births=births)[0]
    assert "Kid" not in [n for _, n in before]


def test_keyframes_land_at_scene_times_after_trims(tmp_path):
    (tmp_path / "t1").mkdir()
    clips = [{"index": i, "start": s, "end": s + 10.0, "keyframes": [f"keyframes/k{i}.jpg"]}
             for i, s in ((1, 100.0), (2, 200.0), (3, 300.0))]
    scenes = [{"file": "t1_scene001.mp4", "first_clip": 1, "last_clip": 3,
               "source": {"start": 102.0, "end": 304.0},
               "left_out": [{"clip": 1, "from": 2.0, "to": 8.0}, {"clip": 3, "to": 4.0}]}]
    (tmp_path / "t1" / "clips.json").write_text(json.dumps({"clips": clips, "scenes": scenes}))
    got = cluster.keyframe_times_on_scenes(tmp_path, ["/v/t1/t1_scene001.mp4"], "/db")
    assert got["/v/t1/t1_scene001.mp4"] == [("/db/t1/keyframes/k1.jpg", 3.0),
                                            ("/db/t1/keyframes/k2.jpg", 11.0)]


def test_a_failed_decode_is_an_error_not_a_short_scan(tmp_path):
    with pytest.raises(RuntimeError):
        list(scan.frames(str(tmp_path / "missing.mp4"), 1.0, {"width": 16, "height": 16}))


def test_videos_that_would_share_a_scan_file_are_refused(tmp_path):
    a, b = tmp_path / "a" / "tape" / "s.mp4", tmp_path / "b" / "tape" / "s.mp4"
    with pytest.raises(SystemExit):
        scan.check_keys([a, b], tmp_path)
    (tmp_path / "tape__s.json").write_text(json.dumps({"video": str(a)}))
    scan.check_keys([a], tmp_path)
    with pytest.raises(SystemExit):
        scan.check_keys([b], tmp_path)


def test_track_spans_say_when_named_people_are_on_screen(tmp_path):
    import time as _time

    from homevideo.faces.store import FaceStore

    s = FaceStore(tmp_path / "faces.db")
    video = str(tmp_path / "13_scene001.mp4")
    walt, _ = s.add_face(video, (0.1, 0.1, 0.3, 0.3), "t", name="Walt", frame_ms=4000)
    nobody, _ = s.add_face(video, (0.5, 0.5, 0.7, 0.7), "t", frame_ms=9000)
    with s.connect(write=True) as db:
        media = db.execute("SELECT media_id FROM face WHERE id = ?", (walt,)).fetchone()[0]
        for fid, (a, b) in ((walt, (3000, 12000)), (nobody, (8000, 9500))):
            tid = db.execute("""INSERT INTO track (media_id, scan_key, video_person, start_ms,
                                end_ms, run, created_at) VALUES (?, 'k', 1, ?, ?, 'r', ?)""",
                             (media, a, b, _time.time())).lastrowid
            db.execute("UPDATE face SET track_id = ? WHERE id = ?", (tid, fid))
    assert s.track_spans(video) == [{"name": "Walt", "start_ms": 3000, "end_ms": 12000}]
    assert s.track_spans("/elsewhere.mp4") == []
    # Every face's own track, named or not (the page asks who an unnamed one is
    # while it is on screen).
    assert s.face_spans(video) == {walt: (3000, 12000), nobody: (8000, 9500)}
    assert s.face_spans("/elsewhere.mp4") == {}


@pytest.mark.parametrize("seed", range(12))
def test_fast_grouping_matches_the_original(seed):
    """group_video keeps its similarities in matrices; it must pick the same people as
    the original that recomputed every pair on every join (kept in faces_group_reference)."""
    from faces_group_reference import group_video_reference

    rng = np.random.default_rng(seed)
    n_people, n = 6, 60
    faces = rng.normal(size=(n_people, 512))
    clothes = rng.normal(size=(n_people, 512))
    tracks_, sums = [], []
    for i in range(n):
        p = int(rng.integers(n_people))
        start = int(rng.integers(0, 200))
        frames = list(range(start, start + int(rng.integers(1, 12))))
        face_mask = rng.random(len(frames)) < (0.0 if i % 7 == 0 else 0.8)
        body_mask = rng.random(len(frames)) < 0.7
        if not face_mask.any() and not body_mask.any():
            body_mask[0] = True
        vec = (tracks._unit(faces[p] + rng.normal(scale=1.1, size=512))
               if face_mask.any() else None)
        body = (tracks._unit(clothes[p] + rng.normal(scale=0.5, size=512))
                if body_mask.any() else None)
        tracks_.append(tracks.Track(shot=0, frames=frames))
        sums.append({"vec": vec, "body": body, "frames": set(frames),
                     "face_frames": {f for f, m in zip(frames, face_mask) if m},
                     "body_frames": {f for f, m in zip(frames, body_mask) if m}})
    fast = tracks.group_video(tracks_, sums)
    fast_debug = list(tracks.DEBUG)
    assert fast == group_video_reference(tracks_, sums)
    assert len(fast_debug) == len(tracks.DEBUG)


def test_pets_never_name_people_on_videos(tmp_path):
    from homevideo.faces.store import FaceStore

    s = FaceStore(tmp_path / "faces.db")
    s.add_face("/v/06/06_scene001.mp4", (0.1, 0.1, 0.3, 0.3), "t", name="Pepper")
    s.add_face("/v/06/06_scene001.mp4", (0.5, 0.1, 0.7, 0.3), "t", name="Walt")
    assert cluster.pet_names(tmp_path / "faces.db") == set()
    with s.connect(write=True) as db:
        pid = db.execute("SELECT id FROM person WHERE name = 'Pepper'").fetchone()[0]
        db.execute("INSERT INTO person_info (person_id, kind) VALUES (?, 'pet')", (pid,))
    assert cluster.pet_names(tmp_path / "faces.db") == {"Pepper"}


def test_group_rows_put_the_most_seen_unnamed_groups_first():
    from homevideo.faces import review

    rep = {"t": 1.0, "box": [0.1, 0.1, 0.2, 0.2], "kind": "face"}
    results = {v: {"video": f"/v/{v}.mp4", "people": [{"person": 0, "rep": rep},
                                                      {"person": 1, "rep": rep}]}
               for v in ("06__06_scene001", "07__07_scene002")}
    names = {
        "06__06_scene001#0": {"group": 1, "seconds": 30, "name": None, "how": "unknown",
                              "top": [["Gilbert", 0.3]]},
        "07__07_scene002#0": {"group": 1, "seconds": 40, "name": "Gilbert", "how": "suggest",
                              "top": [["Gilbert", 0.45]]},
        "06__06_scene001#1": {"group": 2, "seconds": 90, "name": "Walt", "how": "group"},
        "07__07_scene002#1": {"group": 3, "seconds": 5, "how": "unknown", "faceless": True},
    }
    rows = review.group_rows(results, names, 10)
    assert [g["group"] for g in rows] == [1]
    assert rows[0]["seconds"] == 70 and rows[0]["tapes"] == ["06", "07"]
    assert [g["group"] for g in review.group_rows(results, names, 10, named=True)] == [2, 1]


def test_poor_faces_stay_out_of_groups_across_videos():
    """Blurred faces of different people look alike; only clear faces form groups."""
    pytest.importorskip("scipy")
    a, b = _vec(1.0, 0.1), _vec(1.0, 0.12)
    vecs = np.stack([a, b, a, b])
    videos = ["v1", "v2", "v3", "v4"]
    labels = cluster.quality_groups(vecs, 0.5, videos, np.asarray([0.6, 0.7, 0.1, 0.05]))
    assert labels[0] == labels[1]
    assert len({labels[0], labels[2], labels[3]}) == 3
    results = {"v1": {"people": [{"person": 0, "tracks": [0, 1]}],
                      "tracks": [{"quality": 0.2}, {"quality": 0.5}]}}
    assert cluster.person_quality(["v1#0", "v9#0"], results).tolist() == [0.5, 0.0]
    assert cluster.quality_groups(np.zeros((0, 512)), 0.5, [], np.zeros(0)).tolist() == []
