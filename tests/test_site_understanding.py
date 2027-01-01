"""One record of what every tool read out of the library (homevideo.site.understanding)."""

import json
import sqlite3
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site import understanding
from homevideo.site.__main__ import main
from homevideo.site.items import Items
from homevideo.site.move_paths import move_paths
from homevideo.site.store import Store
from homevideo.site.understanding import Gather, beside, connect, pages


def scene(tape="13", n=1, pieces=((100.0, 10.0), (200.0, 5.0)), **more):
    return {"tape": tape, "scene": n, "title": "Beach day", "description": "Children dig a hole.", "blank": False,
            "setting": "outdoor", "location": "a beach", "occasions": [], "activities": ["Digging"],
            "date": "1994-07-04", "date_precision": "day", "date_source": "dv-timestamp",
            "_on_tape": [list(p) for p in pieces], **more}


def heard(folder: Path, item="scene:13:1", lines=((1, 3, "Look at the waves"), (11, 13, "Who is hungry then")),
          seconds=15.0, name="a"):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps({
        "transcription": [{"offsets": {"from": a * 1000, "to": b * 1000}, "text": t} for a, b, t in lines],
        "homevideo": {"item": item, "seconds": seconds, "model": "tiny", "file": [1, 2]}}))


def findings(path, reader, item="scene:13:1"):
    with connect(path) as db:
        return [dict(r) for r in db.execute(
            "SELECT f.* FROM finding f JOIN reading r ON r.id = f.reading"
            " WHERE r.reader = ? AND r.item = ? ORDER BY f.n", (reader, item))]


def reading(path, reader, item="scene:13:1"):
    with connect(path) as db:
        row = db.execute("SELECT * FROM reading WHERE reader = ? AND item = ?", (reader, item)).fetchone()
        return row and dict(row)


def run(path, step, *args, **library):
    g = Gather(path, **{"scenes": {"13:1": scene()}, **library})
    with connect(path, write=True) as db:
        getattr(g, step)(db, *args)
        g.finish(db)
    return g.written


def test_speech_keeps_its_place_on_the_tape(tmp_path):
    db, work = tmp_path / "understanding.db", tmp_path / "work"
    heard(work / "text")
    (work / "text" / "a.part.json").write_text("{")
    assert run(db, "speech", work) == {"new or changed": 1, "unchanged": 0, "gone": 0}
    said = findings(db, "speech")
    assert [(f["value"], f["from_s"], f["tape_from"]) for f in said] == [
        ("Look at the waves", 1.0, 101.0), ("Who is hungry then", 11.0, 201.0)]
    row = reading(db, "speech")
    assert (row["state"], row["model"], row["ran"], row["raw"]) == ("done", "tiny", "home", None)
    assert row["source"].endswith("a.json")
    # Again: nothing is written. The tape cut another way: placed anew, or, now that the
    # video is another length than the one listened to, nowhere.
    assert run(db, "speech", work)["unchanged"] == 1
    assert run(db, "speech", work, scenes={"13:1": scene(pieces=[(300, 15)])})["new or changed"] == 1
    assert findings(db, "speech")[1]["tape_from"] == 311.0
    run(db, "speech", work, scenes={"13:1": scene(pieces=[(300, 9)])})
    assert findings(db, "speech")[1]["tape_from"] is None and len(findings(db, "speech")) == 2


def test_nothing_said_is_an_answer_too(tmp_path):
    db, text = tmp_path / "understanding.db", tmp_path / "text"
    heard(text, lines=[(0, 2, "[Music]")])
    (text / "b.none").write_text(json.dumps({"item": "photo:4", "why": "no sound", "file": None}))
    run(db, "speech", tmp_path, photos={4})
    assert reading(db, "speech")["state"] == reading(db, "speech", "photo:4")["state"] == "nothing"


def test_looking_keeps_the_whole_answer(tmp_path):
    db, seen = tmp_path / "understanding.db", tmp_path / "seen"
    seen.mkdir()
    moment = {"text": "A child runs.", "actions": ["running"], "people": ["a child in red"], "place": "lawn",
              "where": "outdoors", "things": [], "occasion": "", "writing": "", "words": ["chasing", "grandma"],
              "sure": "high", "model": "big", "prompt": 2}
    data = {"item": "scene:13:1", "cuts": [0, 10], "moments": {"1": {"at": 0, "end": 10, **moment}}}
    (seen / "a.json").write_text(json.dumps(data))
    run(db, "looking", tmp_path)
    assert reading(db, "looking")["state"] == "part"
    data["moments"]["2"] = {"at": 10, "end": 15, "text": "", "failed": "no answer"}
    (seen / "a.json").write_text(json.dumps(data))
    run(db, "looking", tmp_path)
    row = reading(db, "looking")
    assert (row["state"], row["ran"], row["model"]) == ("part", "cloud", "big") and json.loads(row["raw"]) == data
    assert [(f["kind"], f["value"]) for f in findings(db, "looking")] == [
        ("moment", "A child runs."), ("place", "lawn"), ("setting", "outdoors"), ("action", "running"),
        ("look", "a child in red"), ("word", "chasing")]
    assert findings(db, "looking")[0]["tape_from"] == 100.0
    data["moments"]["2"] = {"at": 10, "end": 15, **moment}
    (seen / "a.json").write_text(json.dumps(data))
    run(db, "looking", tmp_path)
    assert reading(db, "looking")["state"] == "done"
    # The video changed and its pictures were made again: these answers are of the old one.
    sheet = tmp_path / "sheets" / "a" / "moments.json"
    sheet.parent.mkdir(parents=True)
    sheet.write_text(json.dumps({"item": "scene:13:1", "cuts": [0, 9], "moments": []}))
    run(db, "looking", tmp_path)
    assert reading(db, "looking")["state"] == "part" and findings(db, "looking") == []


def test_what_the_tapes_say(tmp_path):
    db = tmp_path / "understanding.db"
    untold = scene(n=2, title="Tape 13 scene 2", description="", setting="", location="", activities=[],
                   date="1994", date_source=None)
    scenes = {"13:1": scene(), "13:2": untold, "13:3": scene(n=3, blank=True)}
    assert run(db, "tapes_told", scenes=scenes)["new or changed"] == 4
    assert run(db, "tapes_told", scenes=scenes) == {"new or changed": 0, "unchanged": 4, "gone": 0}
    with connect(db) as c:
        assert [tuple(r) for r in c.execute("SELECT * FROM description")] == [
            ("scene:13:1", "sheets", "Beach day", "Children dig a hole.")]
    assert reading(db, "sheets", "scene:13:2")["state"] == "nothing"
    assert reading(db, "dates", "scene:13:2")["state"] == "nothing"  # (an estimate is not a reading)
    assert [(f["value"], f["sure"]) for f in findings(db, "dates")] == [("1994-07-04", "dv-timestamp")]
    scenes["13:1"] = scene(date_source="on-screen-inherited")  # (nor is a guess)
    run(db, "tapes_told", scenes=scenes)
    assert reading(db, "dates")["state"] == "nothing" and findings(db, "dates") == []
    got = understanding.coverage(db)
    assert got["at"] and got["readers"]["described"] == {"scene:13:1": "done"}


def test_what_is_gone_goes_but_not_what_is_only_away(tmp_path):
    db, work = tmp_path / "understanding.db", tmp_path / "work"
    scenes = {"13:1": scene(), "13:2": scene(n=2), "14:1": scene("14")}
    run(db, "tapes_told", scenes=scenes)
    heard(work, "photo:5")
    run(db, "speech", work, scenes=scenes, photos={5})
    # Tape 14's folder is away and nobody said which photos there are: both stay.
    del scenes["14:1"], scenes["13:2"]
    assert run(db, "tapes_told", scenes=scenes)["gone"] == 1
    assert reading(db, "dates", "scene:14:1") and reading(db, "speech", "photo:5")
    # The photo is deleted: its words go, and the file the tool kept doesn't bring them back.
    assert run(db, "speech", work, scenes=scenes, photos={6})["gone"] == 1
    assert reading(db, "speech", "photo:5") is None and findings(db, "speech", "photo:5") == []
    run(db, "speech", work, scenes=scenes, photos={6})
    assert reading(db, "speech", "photo:5") is None


def test_the_last_photo_gone_is_known(tmp_path):
    db, work = tmp_path / "understanding.db", tmp_path / "work"
    heard(work, "photo:5")
    run(db, "speech", work, photos={5})
    assert run(db, "speech", work, photos=None)["gone"] == 0
    assert run(db, "speech", work, photos=set())["gone"] == 1


def test_deleted_for_good_while_it_is_gathered(tmp_path):
    db, work = tmp_path / "understanding.db", tmp_path / "work"
    heard(work, "photo:5")
    run(db, "speech", work, photos={5})
    late = Gather(db, scenes={}, photos={5})  # (it read the library's list before)
    understanding.forget(db, ["photo:5"])
    with connect(db, write=True) as c:
        late.speech(c, work)
        late.finish(c)
    assert reading(db, "speech", "photo:5") is None and late.written["new or changed"] == 0


def test_the_answers_folder_moves(tmp_path):
    db, work = tmp_path / "understanding.db", tmp_path / "work"
    Store(tmp_path / "site.db")
    heard(work)
    run(db, "speech", work)
    work.rename(tmp_path / "elsewhere")
    counts = move_paths([(str(work), str(tmp_path / "elsewhere"))], site_db=tmp_path / "site.db")
    assert counts["understanding.reading.source"] == 1
    assert Path(reading(db, "speech")["source"]).is_file()
    assert run(db, "speech", tmp_path / "elsewhere")["unchanged"] == 1


def test_photo_sorting(tmp_path):
    db, classes = tmp_path / "understanding.db", tmp_path / "classes.json"
    said = {"_meta": {}, "1": {"cat": "Essential", "why": "", "group": 1, "best": True},
            "2": {"cat": "Duplicates", "why": "like another", "group": 1, "best": False}, "9": {"cat": "Other"}}
    classes.write_text(json.dumps(said))
    assert run(db, "sorting", classes, photos={1, 2})["new or changed"] == 2
    assert [(f["kind"], f["value"], f["sure"]) for f in findings(db, "sorting", "photo:2")] == [
        ("sort", "Duplicates", "like another"), ("same as", "photo:1", None)]
    del said["2"]
    classes.write_text(json.dumps(said))
    run(db, "sorting", classes, photos={1, 2})
    assert reading(db, "sorting", "photo:2") is None and reading(db, "sorting", "photo:1")
    run(db, "sorting", classes, photos=None)  # nobody said which photos there are
    assert reading(db, "sorting", "photo:1")
    classes.write_text("{")  # half written: what there was stays
    run(db, "sorting", classes, photos={1, 2})
    assert reading(db, "sorting", "photo:1")


def test_faces(site, tmp_path):  # noqa: F811
    """How many, never whose; and what somebody added only once it was looked at."""
    _, app, ids = site
    record, photo = tmp_path / "understanding.db", lambda mid: f"photo:{mid}"
    with app.faces.connect(write=True) as db:
        old = db.execute("SELECT media_id, COUNT(*) FROM face WHERE deleted_at IS NULL AND media_id IN"
                         " (SELECT id FROM media WHERE hidden = 0) GROUP BY media_id").fetchone()
        new = {n: app.faces.media_id(db, f"/new/{n}.jpg", kind="image", library="Added by walt")
               for n in ("waits", "none", "fails", "trying", "left")}
        db.executemany("INSERT INTO face_look (media_id, owner, tries, at, done, error) VALUES (?, 'walt', ?, 5, ?, ?)",
                       [(new["none"], 1, 1, None), (new["fails"], 1, 0, "can't read it"), (new["trying"], 1, 0, None),
                        (new["left"], 0, 1, None)])  # (left alone: from an iCloud)

    def go():
        with app.faces.connect() as db:
            rows = understanding.faces_found(db)
        return run(record, "faces", rows, photos={*ids.values(), old[0], *new.values()})
    go()
    got = understanding.coverage(record)["readers"]["faces"]
    assert {n: got.get(photo(m)) for n, m in new.items()} == {
        "waits": None, "none": "nothing", "fails": "failed", "trying": None, "left": None}
    assert got[photo(old[0])] == "done"
    assert [(f["kind"], f["value"]) for f in findings(record, "faces", photo(old[0]))] == [("faces", str(old[1]))]
    assert go()["new or changed"] == 0
    with app.faces.connect(write=True) as db:
        db.execute("DELETE FROM face_look WHERE media_id = ?", (new["fails"],))
        db.execute("UPDATE face_look SET done = 1 WHERE media_id = ?", (new["trying"],))
    go()
    got = understanding.coverage(record)["readers"]["faces"]
    assert (got.get(photo(new["fails"])), got[photo(new["trying"])]) == (None, "nothing")


def test_document_text_by_page(tmp_path):
    assert pages("Before\n[page 1]\none\n[p. 2] two\n") == [(None, "Before"), (1, "one"), (2, "two")]
    assert pages("all of it") == [(None, "all of it")] and pages(" \n") == []
    papers = tmp_path / "papers"
    papers.mkdir()
    (papers / "letter.txt").write_text("[page 1]\nDear Gilbert\n[page 2]\nYours\n")
    (papers / "scan.jpg").write_bytes(b"not really a picture")
    store = Store(tmp_path / "site.db")
    for name, mime in (("letter.txt", "text/plain"), ("scan.jpg", "image/jpeg")):
        store.add_item("document", name, [{"path": str(papers / name), "mime": mime, "bytes": 5, "sha256": name}],
                       "ben")
    docs = {d["files"][0]["path"].rsplit("/", 1)[1]: d for d in store.items()}
    db, items = tmp_path / "understanding.db", Items(store, [papers], tmp_path / "cache")
    run(db, "text", items, docs=store.items())
    letter, scan = docs["letter.txt"]["key"], docs["scan.jpg"]["key"]
    assert [(f["page"], f["file"], f["value"]) for f in findings(db, "text", letter)] == [
        (1, 0, "Dear Gilbert"), (2, 0, "Yours")]
    assert reading(db, "text", scan)["state"] == "nothing"
    # Its disk is away: not read, and not called empty.
    (papers / "letter.txt").unlink()
    away = tmp_path / "away.db"
    run(away, "text", Items(store, [papers], tmp_path / "other"), docs=store.items())
    assert reading(away, "text", letter) is None


def test_reading_it_never_makes_it(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        understanding.coverage(tmp_path / "understanding.db")
    understanding.forget(tmp_path / "understanding.db", ["photo:1"])
    assert not list(tmp_path.iterdir())


def test_a_newer_record_is_left_alone(tmp_path):
    path = tmp_path / "understanding.db"
    with connect(path, write=True) as db:
        db.execute("PRAGMA user_version = 99")
    with pytest.raises(ValueError, match="newer"), connect(path, write=True):
        pass


def test_manage_counts_only_what_this_admin_sees(site):  # noqa: F811
    base, app, ids = site
    ben, address = _login(base, "ben"), f"{base}/api/admin/understanding"
    assert _login(base, "walt")(address)[0] == 403
    assert _get(ben, address)[1] == {"at": None, "readers": []}
    app.photos.catalog()

    app.library.scenes["13:1"]["blank"], app.library.scenes["13:2"]["blank"] = False, False
    scenes = [sid for sid, s in app.library.scenes.items() if not s["blank"]]
    assert scenes[:2] == ["13:1", "13:2"]
    record = beside(app.store.path)
    text = record.parent / "text"
    heard(text, f"scene:{scenes[0]}")
    heard(text, f"scene:{scenes[1]}", lines=[], name="b")
    run(record, "speech", text, scenes=app.library.scenes, photos=set(ids.values()))
    out = _get(ben, address)[1]
    rows = {r["reader"]: r["kinds"] for r in out["readers"]}
    assert rows["speech"] == {"tape": {"total": len(scenes), "read": 2, "nothing": 1, "failed": 0}}
    assert rows["sorting"] == {"photo": {"total": 3, "read": 0, "nothing": 0, "failed": 0}}
    assert "text" not in rows and out["at"] and "warming" not in out
    # What another admin keeps to themselves is not even a number.
    app.store.set_visibility(f"scene:{scenes[0]}", "private", [], "flora")
    app.store.set_visibility(f"photo:{ids['tabitha.jpg']}", "private", [], "flora")
    rows = {r["reader"]: r["kinds"] for r in _get(ben, address)[1]["readers"]}
    assert (rows["speech"]["tape"]["total"], rows["speech"]["tape"]["read"]) == (len(scenes) - 1, 1)
    assert rows["sorting"]["photo"]["total"] == 2


def test_gather_command_and_backup(site, tmp_path, capsys):  # noqa: F811
    _, app, ids = site
    db = Path(app.store.path)
    config, work, classes = tmp_path / "site.json", tmp_path / "work", tmp_path / "classes.json"
    heard(work / "text", f"photo:{ids['tabitha.jpg']}")
    classes.write_text(json.dumps({str(i): {"cat": "Essential"} for i in ids.values()}))
    config.write_text(json.dumps({"out_root": str(app.library.out_root), "db": str(db),
                                  "faces": str(app.faces.path), "photo-classes": str(classes)}))
    before = db.read_bytes()
    assert main(["gather", "--config", str(config), "--speech", str(work)]) == 0
    assert db.read_bytes() == before
    got = understanding.coverage(beside(db))["readers"]
    assert got["speech"] == {f"photo:{ids['tabitha.jpg']}": "done"} and len(got["sorting"]) == 3
    assert set(got["faces"]) >= {f"photo:{i}" for i in ids.values()}
    assert got["dates"]
    capsys.readouterr()
    assert main(["gather", "--config", str(config), "--speech", str(work)]) == 0
    assert "new or changed: 0" in capsys.readouterr().out
    assert main(["gather", "--config", str(config), "--speech", str(tmp_path / "nowhere")]) == 2

    dest = tmp_path / "backups"
    dest.mkdir()
    assert main(["backup", "--db", str(db), "--dest", str(dest)]) == 0
    assert len(list(dest.glob("understanding-*.db"))) == 1
