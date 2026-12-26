"""Grouping faces nobody has placed (a faces database that never saw Immich)."""

import json

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("scipy")

from homevideo.cli import main  # noqa: E402
from homevideo.faces import group  # noqa: E402
from homevideo.faces.store import FaceStore  # noqa: E402

RNG = np.random.default_rng(7)
BASES = {k: RNG.normal(size=512).astype(np.float32) for k in "ABCDK"}


def _like(who, noise=0.25):
    v = BASES[who] / np.linalg.norm(BASES[who])
    return (v + RNG.normal(scale=noise / np.sqrt(512), size=512)).astype(np.float32)


def _face(store, path, vector, *, name=None, locked=False, box=(0.1, 0.1, 0.3, 0.3)):
    fid, _ = store.add_face(str(path), box, "engine", name=name, drawn=False, lock=locked,
                            source="apple" if locked else "detected")
    store.set_embedding(fid, vector, "buffalo_l")
    return fid


@pytest.fixture
def faces(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    ids = {}
    for who, n in (("A", 6), ("B", 5), ("C", 3), ("D", 2)):  # D: too few for a group
        ids[who] = [_face(store, tmp_path / f"{who}{i}.jpg", _like(who)) for i in range(n)]
    ids["lone"] = [_face(store, tmp_path / "lone.jpg", RNG.normal(size=512).astype(np.float32))]
    return store, ids


def _person_of(store, fid):
    with store.connect() as db:
        return db.execute("SELECT person_id, source, locked FROM face WHERE id = ?",
                          (fid,)).fetchone()


def test_look_alike_faces_become_unnamed_groups(faces, tmp_path):
    store, ids = faces
    record = tmp_path / "group.json"
    assert group.run(store.path, record, log=lambda _: None) == 0
    rec = json.loads(record.read_text())
    assert sorted(rec["groups"]) == [3, 5, 6] and rec["single"] == 3
    for who in "ABC":
        people = {_person_of(store, f)["person_id"] for f in ids[who]}
        assert len(people) == 1 and None not in people
        row = _person_of(store, ids[who][0])
        assert (row["source"], row["locked"]) == ("detected", 0)
    assert len({_person_of(store, ids[w][0])["person_id"] for w in "ABC"}) == 3
    for fid in ids["D"] + ids["lone"]:
        assert _person_of(store, fid)["person_id"] is None
    # the site lists them as unnamed groups, ready for "Who is this?"
    unnamed = [p for p in store.people(include_unnamed=True) if not p["name"]]
    assert sorted(p["faces"] for p in unnamed) == [3, 5, 6]
    assert len(store.unnamed_group(_person_of(store, ids["A"][0])["person_id"])) == 6
    # a second run finds nothing new to group
    again = tmp_path / "again.json"
    group.run(store.path, again, log=lambda _: None)
    assert json.loads(again.read_text())["groups"] == []


def test_two_faces_on_one_picture_are_never_one_person(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    pic = tmp_path / "party.jpg"
    for i in range(3):  # three photos of A, and a picture with A twice (a mirror)
        _face(store, tmp_path / f"a{i}.jpg", _like("A", 0.1))
    twins = [_face(store, pic, _like("A", 0.1), box=(0.1, 0.1, 0.2, 0.2)),
             _face(store, pic, _like("A", 0.1), box=(0.5, 0.1, 0.6, 0.2))]
    group.run(store.path, tmp_path / "r.json", log=lambda _: None)
    people = [_person_of(store, f)["person_id"] for f in twins]
    assert people[0] != people[1]


def test_a_person_named_on_the_picture_meanwhile_is_not_given_twice(tmp_path, monkeypatch):
    store = FaceStore(tmp_path / "faces.db")
    for i in range(3):
        _face(store, tmp_path / f"k{i}.jpg", _like("K"), name="Kate", locked=True)
    pic = tmp_path / "party.jpg"
    guess = _face(store, pic, _like("K"), box=(0.1, 0.1, 0.2, 0.2))
    other = _face(store, pic, RNG.normal(size=512).astype(np.float32), box=(0.5, 0.1, 0.6, 0.2))
    real_plan = group.plan

    def plan_then_someone_names(*a, **kw):
        result = real_plan(*a, **kw)
        store.assign([other], "Kate", "ben")  # on the site, while the run plans
        return result

    monkeypatch.setattr(group, "plan", plan_then_someone_names)
    group.run(store.path, tmp_path / "r.json", log=lambda _: None)
    kate = _person_of(store, other)["person_id"]
    assert _person_of(store, guess)["person_id"] != kate


def test_a_person_merged_meanwhile_gets_the_faces_on_the_survivor(tmp_path, monkeypatch):
    store = FaceStore(tmp_path / "faces.db")
    kate = [_face(store, tmp_path / f"k{i}.jpg", _like("K"), name="Kate", locked=True)
            for i in range(3)]
    kay = _face(store, tmp_path / "kay.jpg", _like("C"), name="Kay", locked=True)
    new = _face(store, tmp_path / "new.jpg", _like("K"))
    kate_id, kay_id = (_person_of(store, f)["person_id"] for f in (kate[0], kay))
    real_plan = group.plan

    def plan_then_someone_merges(*a, **kw):
        result = real_plan(*a, **kw)
        store.merge_people(kate_id, kay_id, "ben")  # on the site, while the run plans
        return result

    monkeypatch.setattr(group, "plan", plan_then_someone_merges)
    group.run(store.path, tmp_path / "r.json", log=lambda _: None)
    assert _person_of(store, new)["person_id"] == kay_id


def test_undo_keeps_a_group_someone_named_since(faces, tmp_path):
    store, ids = faces
    record = tmp_path / "group.json"
    group.run(store.path, record, log=lambda _: None)
    a_group = _person_of(store, ids["A"][0])["person_id"]
    store.rename_person(a_group, "Ann", "ben")
    group.undo(store.path, record, log=lambda _: None)
    assert {_person_of(store, f)["person_id"] for f in ids["A"]} == {a_group}
    assert _person_of(store, ids["B"][0])["person_id"] is None


def test_undo_keeps_a_group_someone_set_aside_since(faces, tmp_path):
    store, ids = faces
    record = tmp_path / "group.json"
    group.run(store.path, record, log=lambda _: None)
    a_group = _person_of(store, ids["A"][0])["person_id"]
    store.set_hidden([a_group], True, "ben")  # "Not family"
    group.undo(store.path, record, log=lambda _: None)
    assert {_person_of(store, f)["person_id"] for f in ids["A"]} == {a_group}
    assert _person_of(store, ids["B"][0])["person_id"] is None


def test_faces_like_a_known_person_join_them_as_a_guess(faces, tmp_path):
    store, ids = faces
    kate = [_face(store, tmp_path / f"k{i}.jpg", _like("K"), name="Kate", locked=True)
            for i in range(3)]
    new = [_face(store, tmp_path / f"new{i}.jpg", _like("K")) for i in range(2)]
    group.run(store.path, tmp_path / "r.json", log=lambda _: None)
    kate_id = _person_of(store, kate[0])["person_id"]
    for fid in new:
        row = _person_of(store, fid)
        assert (row["person_id"], row["source"], row["locked"]) == (kate_id, "engine", 0)


def test_small_chunks_still_gather_each_person_in_one_group(faces, tmp_path):
    store, ids = faces
    group.run(store.path, tmp_path / "r.json", chunk=4, log=lambda _: None)
    for who in "AB":
        assert len({_person_of(store, f)["person_id"] for f in ids[who]}) == 1


def test_a_chunk_with_no_group_does_not_stop_the_run(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    for i in range(4):  # strangers first: the first chunk makes no group
        _face(store, tmp_path / f"s{i}.jpg", RNG.normal(size=512).astype(np.float32))
    later = [_face(store, tmp_path / f"b{i}.jpg", _like("B")) for i in range(4)]
    group.run(store.path, tmp_path / "r.json", chunk=4, log=lambda _: None)
    people = {_person_of(store, f)["person_id"] for f in later}
    assert len(people) == 1 and None not in people


def test_a_dry_run_never_overwrites_a_real_runs_record(faces, tmp_path):
    store, ids = faces
    record = tmp_path / "group.json"
    group.run(store.path, record, log=lambda _: None)
    with pytest.raises(SystemExit):
        group.run(store.path, record, dry_run=True, log=lambda _: None)
    assert json.loads(record.read_text())["batch"]
    assert group.undo(store.path, record, log=lambda _: None) == 0


def test_a_failed_record_update_keeps_the_batch_for_undo(faces, tmp_path, monkeypatch):
    import builtins
    import io

    store, ids = faces
    record = tmp_path / "group.json"
    real_open = io.open

    class DiskFull:
        def __init__(self, fh):
            self.fh = fh

        def write(self, data):
            if '"finished"' in data:  # the disk fills on the final update
                self.fh.close()
                raise OSError("no space left on device")
            return self.fh.write(data)

        def __getattr__(self, name):
            return getattr(self.fh, name)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self.fh.close()

    def opener(file, mode="r", *a, **kw):
        fh = real_open(file, mode, *a, **kw)
        return DiskFull(fh) if "w" in mode and str(file).startswith(str(tmp_path / "group")) else fh

    monkeypatch.setattr(io, "open", opener)
    monkeypatch.setattr(builtins, "open", opener)
    with pytest.raises(OSError):
        group.run(store.path, record, log=lambda _: None)
    monkeypatch.undo()
    assert json.loads(record.read_text())["batch"]
    assert group.undo(store.path, record, log=lambda _: None) == 0
    assert all(_person_of(store, f)["person_id"] is None for f in ids["A"])


def test_dry_run_changes_nothing(faces, tmp_path):
    store, ids = faces
    before = store.version()
    assert main(["faces", "group", "--db", str(store.path), "--record",
                 str(tmp_path / "dry.json"), "--dry-run"]) == 0
    assert store.version() == before
    assert json.loads((tmp_path / "dry.json").read_text())["dry_run"] is True
    with pytest.raises(SystemExit):
        group.undo(store.path, tmp_path / "dry.json")


def test_undo_puts_faces_back_and_keeps_what_people_did_since(faces, tmp_path):
    store, ids = faces
    record = tmp_path / "group.json"
    assert main(["faces", "group", "--db", str(store.path), "--record", str(record)]) == 0
    with pytest.raises(SystemExit):  # one record, one run
        group.run(store.path, record, log=lambda _: None)
    store.assign([ids["A"][0]], "Ann", "ben")  # someone names a face meanwhile
    b_group = _person_of(store, ids["B"][0])["person_id"]
    assert main(["faces", "group", "--db", str(store.path), "--record", str(record),
                 "--undo"]) == 0
    assert _person_of(store, ids["A"][0])["source"] == "human"  # theirs now: kept
    for fid in ids["A"][1:] + ids["B"] + ids["C"]:
        assert _person_of(store, fid)["person_id"] is None
    with store.connect() as db:
        assert db.execute("SELECT 1 FROM person WHERE id = ?", (b_group,)).fetchone() is None
    with pytest.raises(SystemExit):
        group.undo(store.path, record)
