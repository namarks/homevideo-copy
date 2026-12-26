"""Asking on the site for another start, end or a split of a video, and what becomes of what
the site keeps by video once the daily job has cut it (site/app/recuts.py)."""
import itertools
import json
from pathlib import Path

import pytest

from homevideo.faces.store import FaceStore
from homevideo.recut import plan
from homevideo.site.__main__ import main as site_main
from homevideo.site.app.recuts import padding, to_tape, to_video
from homevideo.site.server import App
from homevideo.site.store import Store
from test_clip_moves import _login, site  # noqa: F401  (fixture)
from test_site import lib  # noqa: F401  (fixture)

# Tape 13: video 1 is 10-30 s of it (clips 1-2), video 2 is 30-40 s (clip 3), and 3 has a
# problem, so the site doesn't show it.


def _ask(call, url, sid="1", **what):
    status, _, body = call(url + f"/api/scenes/13%3A{sid}/recut", "POST", what)
    return status, json.loads(body)


def _to_make(store, tmp_path):
    out = tmp_path / "moves.json"
    assert site_main(["export-clip-moves", "--db", store.path, "-o", str(out)]) == 0
    return json.loads(out.read_text())["moves"]


def _daily_job(url, lib, store, tmp_path, moves=None):  # noqa: F811
    """What the job does to clips.json (without the encoding). Answers why any was refused."""
    moves = _to_make(store, tmp_path) if moves is None else moves
    path = lib.out_root / "13" / "clips.json"
    m = json.loads(path.read_text())
    m["source"] = {"file": "13.mov", "fps": 29.97}
    whys = []
    for item in moves:
        doc = {"events": [{**e, "scene": e["event"]} for e in m["events"]]}
        status, p = plan(doc, m, item)
        whys.append(status)
        if status != "ok":
            continue
        m = p["manifest"]
        m["events"] = [{**e, "event": e["scene"]} for e in p["doc"]["events"]]
        old = {s["scene"]: s for s in m["scenes"]}
        m["scenes"] = [{**old.get(e["event"], {"scene": e["event"], "file": f"13_scene{e['event']:03d}.mp4",
                                               "people": [], "tags": []}),
                        "first_clip": e["first_clip"], "last_clip": e["last_clip"]} for e in m["events"]]
    path.write_text(json.dumps(m))
    lib.min_interval = 0
    return whys


def _library(call, url):
    data = json.loads(call(url + "/api/library")[2])
    return data["recuts"], {s["id"]: s for s in data["scenes"]}


def test_moments_go_to_the_tape_and_back():
    pieces = [[100.0, 10.0], [112.0, 20.0]]
    assert [to_tape(pieces, t) for t in (0, 9, 10, 15, 99)] == [100, 109, 112, 117, 132]
    assert [to_video(pieces, t) for t in (100.0, 111.0, 117.0, 132.0)] == [0, None, 15, None]


def test_a_joined_file_runs_a_little_longer_per_clip():
    pieces = [[0.0, 10.0], [10.0, 10.0], [20.0, 10.0]]
    pad = padding(pieces, 30.09)
    assert round(pad, 3) == 0.03 and padding(pieces, None) == padding(pieces, 99) == padding([], 5) == 0
    assert round(to_tape(pieces, 20.01, pad), 2) == 19.98 and round(to_tape(pieces, 20.07, pad), 2) == 20.01
    assert to_tape(pieces, 20.05, pad) < 20  # (sound after the clip's picture)
    assert round(to_video(pieces[2:], 20.01, pad), 2) == 0.01 and round(to_video(pieces, 25, pad), 2) == 25.06


def test_words_go_by_how_long_the_files_really_run(site, tmp_path, monkeypatch):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora = _login(url, "flora")
    runs = {"13_scene001.mp4": 20.8, "13_scene002.mp4": 10.0, "13_scene004.mp4": 10.4}
    monkeypatch.setattr("homevideo.site.app.recuts.probe", lambda path: {"secs": runs.get(Path(path).name)})
    assert _ask(flora, url, split=20)[0] == 200
    store.set_item_words("scene:13:1", "said", [(5.0, "a"), (10.2, "b"), (15.4, "c")])
    runs["13_scene001.mp4"] = 10.4
    assert _daily_job(url, lib, store, tmp_path) == ["ok"]
    assert _library(flora, url)[0] == []
    said = lambda n: [(w[1], w[2]) for w in store.item_words().get(f"scene:13:{n}", [])]
    assert said(1) == [(5.0, "a"), (10.0, "b")] and said(4) == [(5.0, "c")]


def test_an_end_waits_for_the_daily_job_and_can_be_taken_back(site, tmp_path):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora, ben, viewer = _login(url, "flora"), _login(url, "ben"), _login(url, "viewer")
    assert _ask(viewer, url, end=35)[0] == 403 and _ask(flora, url, "9", end=35)[0] == 404
    for wrong in ({}, {"end": 30.1}, {"end": "35"}, {"end": float("inf")}, {"end": True}, {"end": 39.5},
                  {"end": 10.5}, {"start": 5}, {"start": 15}, {"split": 10.5}, {"split": 45},
                  {"split": 20, "end": 35}, {"split": 20, "title": "x" * 300},
                  {"start": 32, "leave_start": True, "end": 36}, {"start": 29.5, "end": 36}):
        assert _ask(flora, url, **wrong)[0] == 400, wrong
    status, said = _ask(flora, url, end=35)
    assert status == 200
    (r,) = said["recuts"]
    assert said["asked"] == [r["id"]] and not r["held"]
    assert (r["kind"], r["scene"], r["other"], r["at"], r["username"]) == ("edge", 1, 2, 35.0, "flora")
    # The same end can't be asked for twice, from either side; nor a clip moved across it.
    assert "waiting" in _ask(flora, url, end=33)[1]["error"]
    assert "waiting" in _ask(flora, url, "2", start=33)[1]["error"]
    assert flora(url + "/api/scenes/13%3A1/move-clip", "POST", {"clip": 2, "to": "next"})[0] == 400
    undo = url + f"/api/recuts/{r['id']}/undo"
    assert viewer(undo, "POST")[0] == 403 and flora(url + "/api/recuts/99/undo", "POST")[0] == 404
    assert flora(url + "/api/recuts/x/undo", "POST")[0] == 404
    status, _, body = ben(undo, "POST")
    assert status == 200 and json.loads(body)["recuts"] == [] and flora(undo, "POST")[0] == 404
    # Asked again and made: it is over by itself, too late to undo.
    assert _ask(flora, url, end=35)[0] == 200
    store.set_item_words("scene:13:2", "said", [(1.0, "blow them out"), (8.0, "good night")])
    assert _daily_job(url, lib, store, tmp_path) == ["ok"]
    rid = store.recuts()[0]["id"]
    assert flora(url + f"/api/recuts/{rid}/undo", "POST")[0] == 409
    waiting, scenes = _library(flora, url)
    assert waiting == [] and scenes["13:1"]["duration"] == 25.0
    words = store.item_words()
    assert [(w[1], w[2]) for w in words["scene:13:1"]] == [(21.0, "blow them out")]
    assert [(w[1], w[2]) for w in words["scene:13:2"]] == [(3.02, "good night")]


def test_a_clip_move_and_a_new_end_do_not_wait_together(site):  # noqa: F811
    url, _, _ = site
    flora = _login(url, "flora")
    assert flora(url + "/api/scenes/13%3A1/move-clip", "POST", {"clip": 2, "to": "next"})[0] == 200
    status, said = _ask(flora, url, split=15)
    assert status == 400 and "clip of this tape" in said["error"]


def test_a_part_that_becomes_a_video_keeps_what_was_said_of_the_whole(site, tmp_path):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora, ben, viewer = _login(url, "flora"), _login(url, "ben"), _login(url, "viewer")
    assert flora(url + "/api/scenes/13%3A1", "PATCH", {
        "date": "1995-08", "area": "Pasadena", "people": ["Gilbert", "Cousin Bea"], "title": "Cake"})[0] == 200
    assert flora(url + "/api/scenes/13%3A1/comments", "POST", {"text": "Lovely"})[0] == 200
    status, said = _ask(flora, url, split=22.5)
    # (3 is a number the tape has used, though the site shows no such video.)
    assert status == 200 and [(r["other"], r["title"], r["side"]) for r in said["recuts"]] == [
        (4, "Cake, part 2", "after")]
    # Kept to some people before it is made: the new video is theirs only from the start.
    assert ben(url + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})[0] == 200
    assert _daily_job(url, lib, store, tmp_path) == ["ok"]
    assert viewer(url + "/api/scenes/13%3A4/faces")[0] == 404
    assert "13:4" not in _library(viewer, url)[1]
    waiting, scenes = _library(ben, url)
    two = scenes["13:4"]
    assert waiting == [] and store.recuts() == []
    assert two["title"] == "Cake, part 2" and two["area"] == "Pasadena" and two["people"] == ["Gilbert", "Cousin Bea"]
    assert two["date_label"] == scenes["13:1"]["date_label"] == "Aug 1995" and two["comments"] == []
    assert scenes["13:1"]["title"] == "Cake" and len(scenes["13:1"]["comments"]) == 1
    assert store.visibility()["scene:13:4"]["level"] == "private"
    # It is where it belongs on the tape, whatever its number.
    assert [v["id"] for v in json.loads(ben(url + "/api/tape/13")[2])["videos"]] == ["13:1", "13:4", "13:2"]


def test_a_name_taken_off_the_whole_is_not_back_on_its_part(site, tmp_path):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora = _login(url, "flora")
    assert _library(flora, url)[1]["13:1"]["people"] == ["Gilbert"]  # (the tape's own idea)
    assert flora(url + "/api/scenes/13%3A1", "PATCH", {"people": []})[0] == 200
    assert _ask(flora, url, split=22.5)[0] == 200
    assert _daily_job(url, lib, store, tmp_path) == ["ok"]
    path = lib.out_root / "13" / "clips.json"
    m = json.loads(path.read_text())
    next(s for s in m["scenes"] if s["scene"] == 4)["people"] = ["Gilbert"]
    path.write_text(json.dumps(m))
    scenes = _library(flora, url)[1]
    assert scenes["13:1"]["people"] == scenes["13:4"]["people"] == []


def test_a_split_taken_back_while_the_job_makes_it_keeps_the_rule(site, tmp_path):  # noqa: F811
    url, lib, store = site  # noqa: F811
    ben, viewer = _login(url, "ben"), _login(url, "viewer")
    assert ben(url + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})[0] == 200
    status, said = _ask(ben, url, split=22.5, title="Part 2")
    assert status == 200
    # The job has read what to do, then it is taken back, then the job is done.
    moves = _to_make(store, tmp_path)
    assert ben(url + f"/api/recuts/{moves[0]['id']}/undo", "POST")[0] == 200
    assert _library(ben, url)[0] == [] and _to_make(store, tmp_path) == []
    assert _daily_job(url, lib, store, tmp_path, moves) == ["ok"]
    assert viewer(url + "/api/scenes/13%3A4/faces")[0] == 404
    assert "13:4" not in _library(viewer, url)[1]
    waiting, scenes = _library(ben, url)
    assert waiting == [] and "13:4" in scenes
    # From now on by itself, as if it had not been taken back.
    assert ben(url + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "family"})[0] == 200
    assert "13:4" not in _library(viewer, url)[1] and "13:1" in _library(viewer, url)[1]


def test_a_start_nobody_wants_is_left_out(site, tmp_path):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora = _login(url, "flora")
    status, said = _ask(flora, url, start=12, leave_start=True, end=36)
    assert status == 200 and [(r["kind"], r["other"], r["blank"]) for r in said["recuts"]] == [
        ("split", 4, True), ("edge", 2, False)]
    assert _daily_job(url, lib, store, tmp_path) == ["ok", "ok"]
    waiting, scenes = _library(flora, url)
    assert waiting == [] and scenes["13:4"]["blank"] and round(scenes["13:1"]["duration"]) == 24
    # And it can be had back: it is the video before now.
    assert _ask(flora, url, start=10.5)[0] == 400  # (less than a second would be left of it)
    assert _ask(flora, url, start=11)[0] == 200


@pytest.mark.parametrize("what", [{"split": 11.0}, {"split": 29.0}, {"start": 29.0, "leave_start": True},
                                  {"end": 11.0, "leave_end": True}, {"end": 39.0}])
def test_the_least_that_may_be_left_is_made(site, tmp_path, what):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora = _login(url, "flora")
    assert _ask(flora, url, **what)[0] == 200
    assert _daily_job(url, lib, store, tmp_path) == ["ok"]
    assert _library(flora, url)[0] == []


def test_what_was_left_out_of_a_video_does_not_count_as_its_length(site):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora = _login(url, "flora")
    path = lib.out_root / "13" / "clips.json"
    m = json.loads(path.read_text())
    m["clips"][0]["keep"] = {"to": 0.4}  # (of 10-20 s only 0.4 s is in the video)
    m["scenes"][0]["left_out"] = [{"clip": 1, "to": 0.4}]
    path.write_text(json.dumps(m))
    lib.min_interval = 0
    _library(flora, url)
    assert lib.scenes["13:1"]["_on_tape"] == [[10.0, 0.4], [20.0, 10.0]]
    status, said = _ask(flora, url, split=20)
    assert status == 400 and "nothing in it" in said["error"]
    assert _ask(flora, url, split=21)[0] == 200


@pytest.mark.parametrize("trims", [{}, {1: {"to": 0.4}, 2: {"from": 3.0, "to": 6.0}}])
def test_whatever_is_taken_can_be_made_without_any_of_the_others(site, monkeypatch, trims):  # noqa: F811
    """Three videos (0-10, 10-20, 20-30 s) and their ends at every few seconds, two or three
    changes at a time: once asked for, any of them can be undone and the job makes the rest."""
    _, lib, store = site  # noqa: F811
    clips = [{"index": i, "file": f"14_clip{i:03d}.mp4", "start": 10.0 * (i - 1), "end": 10.0 * i,
              "duration": 10.0, "keyframes": [], **({"keep": trims[i]} if i in trims else {})}
             for i in (1, 2, 3)]
    events = [{"scene": i, "event": i, "title": f"Event {i}", "first_clip": i, "last_clip": i,
               "on_screen_date": None} for i in (1, 2, 3)]
    manifest = {"source": {"file": "14.mov", "fps": 29.97}, "clips": clips, "events": events,
                "scenes": [{"scene": i, "first_clip": i, "last_clip": i, "file": f"14_scene{i:03d}.mp4",
                            **({"left_out": [{"clip": i, **trims[i]}]} if i in trims else {}),
                            "people": [], "tags": []} for i in (1, 2, 3)]}
    (lib.out_root / "14").mkdir()
    (lib.out_root / "14" / "clips.json").write_text(json.dumps(manifest))
    lib.min_interval = 0
    lib.refresh()
    app = App(lib, store)
    monkeypatch.setattr("homevideo.site.app.recuts.probe", lambda path: {})
    asks = [(1, {"end": t}) for t in (5, 12, 15, 19, 22)] + [(2, {"end": t}) for t in (12, 15, 22, 28)] \
        + [(2, {"start": t, "leave_start": True}) for t in (12, 18)] \
        + [(2, {"end": 14, "leave_end": True}), (3, {"start": 25}), (3, {"start": 8}), (2, {"split": 15, "title": "x"})]
    taken = refused = 0
    for some in [*itertools.permutations(asks, 2), *itertools.permutations(asks[::2], 3)]:
        for r in store.recuts():
            store.undo_recut(r["id"], "ben", True)
        for n, what in some:
            try:
                app.recut(lib.scenes[f"14:{n}"], what, "ben")
                taken += 1
            except ValueError:
                refused += 1
        waiting = [r for r in store.recuts() if r["tape"] == "14"]
        for k in range(len(waiting) + 1):
            for left in itertools.combinations(waiting, k):
                doc, m = {"events": events}, manifest
                for item in left:
                    status, p = plan(doc, m, item)
                    assert status == "ok", (status, item["at"], some, len(left))
                    doc, m = p["doc"], p["manifest"]
    assert taken > 100 and refused > 100


def test_a_stray_moment_can_be_left_out(site, tmp_path):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora = _login(url, "flora")
    assert _ask(flora, url, start=10.3, leave_start=True)[0] == 200
    assert _daily_job(url, lib, store, tmp_path) == ["ok"]
    waiting, scenes = _library(flora, url)
    assert waiting == [] and scenes["13:4"]["blank"] and round(scenes["13:4"]["duration"], 1) == 0.3


def test_nothing_goes_to_a_video_other_people_see(site, tmp_path):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora, ben = _login(url, "flora"), _login(url, "ben")
    assert _ask(flora, url, end=25)[0] == 200
    rule = {"items": ["scene:13:1"], "level": "logins", "logins": ["flora"]}
    assert ben(url + "/api/visibility", "POST", rule)[0] == 200
    assert _library(flora, url)[0][0]["held"] is True
    assert _daily_job(url, lib, store, tmp_path) == []
    store.undo_recut(store.recuts()[0]["id"], "flora")
    status, said = _ask(flora, url, end=25)
    assert status == 400 and "same people" in said["error"]
    assert _ask(flora, url, end=25, leave_end=True)[0] == 200
    # A video this login may not see is not named, nor its waiting change shown.
    assert ben(url + "/api/visibility", "POST", {**rule, "level": "private"})[0] == 200
    assert _library(flora, url)[0] == [] and _ask(flora, url, "2", start=25)[0] == 400


def test_a_tape_that_is_away_for_a_moment_forgets_nothing(site):  # noqa: F811
    url, lib, store = site  # noqa: F811
    flora = _login(url, "flora")
    assert _ask(flora, url, end=35)[0] == 200
    path = lib.out_root / "13" / "clips.json"
    path.rename(path.with_suffix(".away"))
    lib.min_interval = 0
    assert "13:1" not in _library(flora, url)[1] and len(store.recuts()) == 1
    path.with_suffix(".away").rename(path)
    assert len(_library(flora, url)[0]) == 1


@pytest.mark.parametrize("settings, status", [({"mode": "copy", "compilation": True}, 400), ({}, 200)])
def test_only_what_was_cut_from_a_tape_can_be_cut_otherwise(site, settings, status):  # noqa: F811
    url, lib, _ = site  # noqa: F811
    path = lib.out_root / "13" / "clips.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "settings": settings}))
    assert _ask(_login(url, "flora"), url, end=35)[0] == status


def test_a_name_goes_with_its_face(lib, tmp_path):  # noqa: F811
    """Faces were moved along by the job; the People lists of both videos follow them."""
    store, faces = Store(tmp_path / "site.db"), FaceStore(tmp_path / "faces.db")
    store.set_user("flora", "Flora", "testpassword")
    app = App(lib, store, faces=faces, faces_root=Path("/mac/out"))
    one = lib.get("13:1")
    for still, name in zip(app.still_paths(one), ("Bea", "Carl")):
        with faces.connect() as db:
            faces.media_id(db, still, library="Tape keyframes")
        faces.add_face(still, (0.1, 0.1, 0.3, 0.4), "flora", name=name)
    app.sync_people("13:1", one, "flora", ["Bea", "Carl"])
    assert app.shown(one)["people"] == ["Gilbert", "Bea", "Carl"]
    store.set_item_words("scene:13:1", "said", [(1.0, "one"), (14.0, "two")])
    path = lib.out_root / "13" / "clips.json"
    before = path.read_text()
    app.recut(one, {"split": 20.0}, "flora")
    assert _daily_job(None, lib, store, tmp_path) == ["ok"]
    assert app.recuts() == []
    # (Gilbert was typed, or is the tape's own: on both.)
    assert app.shown(lib.get("13:1"))["people"] == ["Gilbert", "Bea"]
    assert app.shown(lib.get("13:4"))["people"] == ["Gilbert", "Carl"]
    said = lambda n: [w[:3] for w in store.item_words().get(f"scene:13:{n}", [])]
    assert said(1) == [("said", 1.0, "one")] and said(4) == [("said", 4.0, "two")]
    # Put back on the server (move-clips --undo): so are they.
    path.write_text(before)
    assert app.recuts() == [] and "13:4" not in lib.scenes
    assert app.shown(lib.get("13:1"))["people"] == ["Gilbert", "Bea", "Carl"]
    assert said(1) == [("said", 1.0, "one"), ("said", 14.0, "two")] and said(4) == []


def test_names_go_to_every_part_at_once(lib, tmp_path):  # noqa: F811
    store, faces = Store(tmp_path / "site.db"), FaceStore(tmp_path / "faces.db")
    store.set_user("flora", "Flora", "testpassword")
    app = App(lib, store, faces=faces, faces_root=Path("/mac/out"))
    one = lib.get("13:1")
    for still, name in zip(app.still_paths(one), ("Bea", "Carl")):  # (at 15 and 25 s)
        with faces.connect() as db:
            faces.media_id(db, still, library="Tape keyframes")
        faces.add_face(still, (0.1, 0.1, 0.3, 0.4), "flora", name=name)
    app.sync_people("13:1", one, "flora", ["Bea", "Carl"])
    app.recut(one, {"start": 18.0, "leave_start": True}, "flora")
    app.recut(one, {"split": 21.5}, "flora")
    assert _daily_job(None, lib, store, tmp_path) == ["ok", "ok"] and app.recuts() == []
    people = {n: app.shown(lib.get(f"13:{n}"))["people"] for n in (4, 1, 5)}
    assert people[4] == ["Bea"] and people[1] == ["Gilbert"] and people[5] == ["Gilbert", "Carl"]


def test_two_people_merged_for_now_are_both_kept_on_the_part(lib, tmp_path):  # noqa: F811
    store, faces = Store(tmp_path / "site.db"), FaceStore(tmp_path / "faces.db")
    store.set_user("flora", "Flora", "testpassword")
    app = App(lib, store, faces=faces, faces_root=Path("/mac/out"))
    one, still = lib.get("13:1"), app.still_paths(lib.get("13:2"))[0]
    with faces.connect() as db:
        faces.media_id(db, still, library="Tape keyframes")
    for x, name in ((0.1, "Bea"), (0.6, "Bob")):
        faces.add_face(still, (x, 0.1, x + 0.2, 0.4), "flora", name=name)
    app.add_edits(one, {"people": ["Bea", "Bob"]}, "flora")
    with faces.connect() as db:
        bea, bob = (db.execute("SELECT id FROM person WHERE name = ?", (n,)).fetchone()[0] for n in ("Bea", "Bob"))
    batch = faces.merge_people(bea, bob, "flora")
    assert app.shown(one)["people"] == ["Bob"]
    app.recut(one, {"split": 20.0}, "flora")
    assert _daily_job(None, lib, store, tmp_path) == ["ok"] and app.recuts() == []
    assert app.shown(lib.get("13:4"))["people"] == ["Bob"]
    faces.undo(batch, "flora")
    assert app.shown(lib.get("13:1"))["people"] == app.shown(lib.get("13:4"))["people"] == ["Bea", "Bob"]


def test_a_moment_that_was_left_out_is_no_place_to_cut(site):  # noqa: F811
    url, lib, store = site  # noqa: F811
    path = lib.out_root / "13" / "clips.json"
    m = json.loads(path.read_text())
    m["clips"][1]["keep"] = {"to": 7.0}  # 27-30 s: a stray piece at the end of video 1
    path.write_text(json.dumps(m))
    lib.min_interval = 0
    flora = _login(url, "flora")
    status, said = _ask(flora, url, end=28.5)
    assert status == 400 and "none of its videos" in said["error"] and store.recuts() == []
    assert _ask(flora, url, end=32)[0] == 200 and len(store.recuts()) == 1
