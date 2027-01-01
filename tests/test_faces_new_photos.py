"""New photos without Immich: media rows, Live Photo halves, dates, faces and names."""

import json

import pytest

np = pytest.importorskip("numpy")

from homevideo.faces import new_photos  # noqa: E402
from homevideo.faces.engine import Face  # noqa: E402
from homevideo.faces.store import FaceStore  # noqa: E402


def _vec(*head):
    v = np.zeros(512, np.float32)
    v[:len(head)] = head
    return v


def _known(store, tmp_path, name, vectors, locked=True):
    """A known photo per vector, each with one face of ``name`` ('' = unnamed group)."""
    ids = []
    for i, v in enumerate(vectors):
        path = tmp_path / "old" / f"{name or 'group'}{i}.jpg"
        fid, _ = store.add_face(str(path), (0.1, 0.1, 0.2, 0.2), "import",
                                name=name or None, drawn=False, lock=locked,
                                source="apple" if locked else "immich")
        store.set_embedding(fid, v, "buffalo_l")
        ids.append(fid)
    if not name:  # an unnamed look-alike group, as Immich made them
        with store.connect(write=True) as db:
            group = db.execute("INSERT INTO person (name, created_at) VALUES ('', 0)").lastrowid
            db.execute(f"UPDATE face SET person_id = ? WHERE id IN ({','.join('?' * len(ids))})",
                       (group, *ids))
    return ids


class FakeEngine:
    """The picture's first pixel says which faces it shows."""

    def __init__(self, faces):
        self.faces = faces

    def analyze(self, img, threshold=0.7):
        key = int(img[0, 0, 0])
        return [(Face(box=box, score=0.9, kps=np.zeros((5, 2))), v)
                for box, v in self.faces.get(key, [])]


@pytest.fixture
def library(tmp_path, monkeypatch):
    root = tmp_path / "icloud" / "2026" / "12"
    root.mkdir(parents=True)
    for name in ("IMG_1.HEIC", "IMG_1_HEVC.MOV", "IMG_2.JPG", "IMG_2.JPG.xmp", "IMG_3.JPG",
                 "CLIP_4.MOV", ".hidden.jpg"):
        (root / name).write_bytes(b"x")
    (tmp_path / "icloud" / "@eaDir").mkdir()
    (tmp_path / "icloud" / "@eaDir" / "thumb.jpg").write_bytes(b"x")
    pixel = {"IMG_1.HEIC": 1, "IMG_2.JPG": 2, "IMG_3.JPG": 3}

    def load_image(path):
        return np.full((100, 200, 3), pixel.get(path.rsplit("/", 1)[-1], 0), np.uint8)

    monkeypatch.setattr("homevideo.faces.engine.load_image", load_image)
    monkeypatch.setattr("homevideo.faces.engine.video_frame",
                        lambda path, t: np.full((50, 100, 3), 4, np.uint8))
    monkeypatch.setattr(new_photos, "dates_taken",
                        lambda paths: {p: "2026-12-01 10:00:00+00" for p in paths})
    return tmp_path / "icloud"


def test_finds_new_files_and_live_halves(tmp_path, library):
    store = FaceStore(tmp_path / "faces.db")
    store.add_face(str(library / "2026" / "12" / "IMG_3.JPG"), (0.1, 0.1, 0.2, 0.2), "import",
                   drawn=False, lock=False, source="detected")
    found = {f["path"].rsplit("/", 1)[-1]: f
             for f in new_photos.find_new(store, [(library, "iCloud")])}
    assert sorted(found) == ["CLIP_4.MOV", "IMG_1.HEIC", "IMG_1_HEVC.MOV", "IMG_2.JPG"]
    assert found["IMG_1_HEVC.MOV"]["hidden"] == 1 and found["IMG_1_HEVC.MOV"]["kind"] == "video"
    assert found["CLIP_4.MOV"]["hidden"] == 0
    assert found["IMG_2.JPG"]["library"] == "iCloud"


def test_iso_dates():
    assert new_photos._iso("2019:05:06 12:30:45") == "2019-05-06 12:30:45+00"
    assert new_photos._iso("2019:05:06 12:30:45.123-07:00") == "2019-05-06 12:30:45+00"
    assert new_photos._iso("0000:00:00 00:00:00") is None
    assert new_photos._iso("1904:01:01 00:00:00Z") is new_photos._iso("1903:12:31 16:00:00-08:00") is None
    assert new_photos._iso("not a date") is None


def test_run_names_groups_and_undo(tmp_path, library, monkeypatch):
    db = tmp_path / "faces.db"
    store = FaceStore(db)
    _known(store, tmp_path, "Josephine Calloway", [_vec(1, 0.1), _vec(1, 0.0), _vec(1, -0.1)])
    _known(store, tmp_path, "", [_vec(0, 1, 0.1), _vec(0, 1, 0), _vec(0, 1, -0.1)],
           locked=False)
    faces = {
        1: [((10, 10, 50, 50), _vec(1, 0.05))],  # Josephine
        2: [((20, 20, 60, 60), _vec(0, 1, 0.05)),  # the unnamed group
            ((100, 10, 150, 60), _vec(0, 0, 1))],  # nobody known
        4: [((10, 5, 30, 25), _vec(1, 0))],  # video frame: Josephine
    }
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine(faces))
    before = store.version()
    record = tmp_path / "rec.json"

    assert new_photos.run(db, tmp_path, [f"{library}=iCloud"], record, dry_run=True,
                          log=lambda *_: None) == 0
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM media").fetchone()[0] == 6
    assert new_photos.run(db, tmp_path, [f"{library}=iCloud"], record,
                          log=lambda *_: None) == 0
    assert store.version() != before
    data = json.loads(record.read_text())
    assert data["faces"] == 4 and data["named"] == {"Josephine Calloway": 2} and data["grouped"] == 1
    with store.connect() as c:
        rows = {r["path"].rsplit("/", 1)[-1]: r for r in c.execute(
            "SELECT * FROM media WHERE library = 'iCloud'")}
        assert sorted(rows) == ["CLIP_4.MOV", "IMG_1.HEIC", "IMG_1_HEVC.MOV", "IMG_2.JPG",
                                "IMG_3.JPG"]  # a photo with no face is added too
        assert rows["IMG_1_HEVC.MOV"]["hidden"] == 1
        assert rows["IMG_1.HEIC"]["width"] == 200 and rows["IMG_1.HEIC"]["height"] == 100
        assert rows["IMG_2.JPG"]["taken_at"] == "2026-12-01 10:00:00+00"
        img1 = c.execute("""SELECT f.*, p.name FROM face f JOIN person p ON p.id = f.person_id
                            WHERE media_id = ?""", (rows["IMG_1.HEIC"]["id"],)).fetchone()
        assert img1["name"] == "Josephine Calloway" and img1["source"] == "engine"
        assert not img1["locked"]
        assert img1["x1"] == pytest.approx(0.05) and img1["y2"] == pytest.approx(0.5)
        img2 = c.execute("""SELECT person_id, source FROM face WHERE media_id = ?
                            ORDER BY x1""", (rows["IMG_2.JPG"]["id"],)).fetchall()
        assert img2[0]["person_id"] is not None and img2[0]["source"] == "detected"
        assert img2[1]["person_id"] is None
        video = c.execute("SELECT frame_ms FROM face WHERE media_id = ?",
                          (rows["CLIP_4.MOV"]["id"],)).fetchone()
        assert video["frame_ms"] == 1000

    # The same record can't be reused (it holds this run's undo).
    with pytest.raises(SystemExit):
        new_photos.run(db, tmp_path, [f"{library}=iCloud"], record, log=lambda *_: None)
    assert json.loads(record.read_text())["batch"] == data["batch"]

    # A second run finds nothing new.
    assert new_photos.run(db, tmp_path, [f"{library}=iCloud"], tmp_path / "rec2.json",
                          log=lambda *_: None) == 0
    assert json.loads((tmp_path / "rec2.json").read_text())["media"] == []

    # Someone names the stranger on the site: undo keeps that face and its photo.
    stranger = img2[1]
    with store.connect() as c:
        fid = c.execute("SELECT id FROM face WHERE media_id = ? AND person_id IS NULL",
                        (rows["IMG_2.JPG"]["id"],)).fetchone()[0]
    store.assign([fid], "Jo Miller", "ben")
    assert stranger is not None
    new_photos.undo(db, record, log=lambda *_: None)
    with store.connect() as c:
        left = [r[0].rsplit("/", 1)[-1] for r in c.execute(
            "SELECT path FROM media WHERE library = 'iCloud' AND hidden = 0")]
        assert left == ["IMG_2.JPG"]
        # Hidden, not deleted, so no later photo can get their ids.
        assert c.execute("SELECT COUNT(*) FROM media WHERE library = 'iCloud'").fetchone()[0] == 5
        assert c.execute("SELECT COUNT(*) FROM face WHERE media_id = ?",
                         (rows["IMG_2.JPG"]["id"],)).fetchone()[0] == 1


def test_missing_root_is_an_error(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    with pytest.raises(FileNotFoundError):
        new_photos.find_new(store, [(tmp_path / "not-mounted", "x")])


def test_matcher_needs_agreement(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    _known(store, tmp_path, "A", [_vec(1, 0), _vec(1, 0.1)])  # only 2 faces
    m = new_photos.Matcher(store)
    person, cos = m.match(_vec(1, 0.05))
    assert person is None and cos > 0.9
    m.add(m.people[0], _vec(1, -0.1))
    assert m.match(_vec(1, 0.05))[0] == int(m.people[0])


def test_failed_file_is_retried_and_undo_is_once(tmp_path, library, monkeypatch):
    db = tmp_path / "faces.db"
    store = FaceStore(db)
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine({}))
    real = engine_mod.load_image

    def flaky(path):
        if path.endswith("IMG_2.JPG"):
            raise OSError("NAS hiccup")
        return real(path)

    monkeypatch.setattr("homevideo.faces.engine.load_image", flaky)
    rec = tmp_path / "rec.json"
    new_photos.run(db, tmp_path, [f"{library}=iCloud"], rec, log=lambda *_: None)
    data = json.loads(rec.read_text())
    assert [e["path"] for e in data["errors"]] == [str(library / "2026" / "12" / "IMG_2.JPG")]
    with store.connect() as c:
        assert not c.execute("SELECT 1 FROM media WHERE path LIKE '%IMG_2.JPG'").fetchone()

    monkeypatch.setattr("homevideo.faces.engine.load_image", real)
    rec2 = tmp_path / "rec2.json"
    new_photos.run(db, tmp_path, [f"{library}=iCloud"], rec2, log=lambda *_: None)
    assert [e["path"].rsplit("/", 1)[-1] for e in json.loads(rec2.read_text())["media"]] \
        == ["IMG_2.JPG"]

    # Undo the first run, then a new photo takes over a freed id: undoing again is refused
    # and could not touch it anyway (the path must match).
    before_undo = store.version()
    new_photos.undo(db, rec, log=lambda *_: None)
    assert store.version() != before_undo  # faceless photos hidden: caches rebuild
    other = tmp_path / "other.jpg"
    store.add_face(str(other), (0.1, 0.1, 0.2, 0.2), "ben")
    with store.connect() as c:
        other_id = c.execute("SELECT id FROM media WHERE path = ?", (str(other),)).fetchone()[0]
    with pytest.raises(SystemExit):
        new_photos.undo(db, rec, log=lambda *_: None)
    with store.connect() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM media ORDER BY id")]
        assert len(ids) == len(set(ids))
        assert c.execute("SELECT hidden FROM media WHERE path = ?", (str(other),)).fetchone()[0] == 0
        assert c.execute("SELECT hidden FROM media WHERE path LIKE '%IMG_2.JPG'").fetchone()[0] == 0
        first_run = [e["id"] for e in json.loads(rec.read_text())["media"]]
        assert other_id not in first_run


def test_undo_refuses_another_database(tmp_path, library, monkeypatch):
    import shutil

    db = tmp_path / "faces.db"
    FaceStore(db)
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine({}))
    rec = tmp_path / "rec.json"
    new_photos.run(db, tmp_path, [f"{library}=iCloud"], rec, log=lambda *_: None)
    copy = tmp_path / "copy.db"
    shutil.copy(db, copy)
    with pytest.raises(SystemExit):
        new_photos.undo(copy, rec, log=lambda *_: None)
    assert "undone_at" not in json.loads(rec.read_text())
    new_photos.undo(db, rec, log=lambda *_: None)


def test_relative_root_is_stored_absolute(tmp_path, monkeypatch):
    (tmp_path / "photos").mkdir()
    (tmp_path / "photos" / "a.jpg").write_bytes(b"x")
    monkeypatch.chdir(tmp_path)
    [(root, library)] = new_photos.parse_roots(["photos=Lib"])
    assert root == tmp_path / "photos" and library == "Lib"
    store = FaceStore(tmp_path / "faces.db")
    [found] = new_photos.find_new(store, [(root, library)])
    assert found["path"] == str(tmp_path / "photos" / "a.jpg")


def test_interrupted_run_can_be_undone(tmp_path, library, monkeypatch):
    db = tmp_path / "faces.db"
    store = FaceStore(db)
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine({}))
    real = engine_mod.load_image
    calls = []

    def dies_on_second(path):
        calls.append(path)
        if len(calls) == 2:
            raise KeyboardInterrupt  # the Mac stops the job mid-run
        return real(path)

    monkeypatch.setattr("homevideo.faces.engine.load_image", dies_on_second)
    rec = tmp_path / "rec.json"
    with pytest.raises(KeyboardInterrupt):
        new_photos.run(db, tmp_path, [f"{library}=iCloud"], rec, log=lambda *_: None)
    data = json.loads(rec.read_text())
    assert data["batch"] and data["media"] == []  # record never got the row
    with store.connect() as c:
        visible = c.execute("SELECT COUNT(*) FROM media WHERE hidden = 0").fetchone()[0]
    assert visible >= 1
    new_photos.undo(db, rec, log=lambda *_: None)
    with store.connect() as c:
        assert c.execute("SELECT COUNT(*) FROM media WHERE hidden = 0").fetchone()[0] == 0


def test_dates_sort_with_imported_rows(tmp_path, monkeypatch):
    """New rows use the import's format, so a day's photos sort by time together."""
    imported = "2026-12-08 19:39:48+00"
    new = new_photos._iso("2026:12:08 20:00:00")
    older = new_photos._iso("2026:12:08 09:00:00")
    assert sorted([imported, new, older], reverse=True) == [new, imported, older]


def test_folder_state_lists_only_changed_folders(tmp_path, library, monkeypatch):
    import os as _os

    db = tmp_path / "faces.db"
    FaceStore(db)
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine({}))
    old_dir = library / "2019" / "05"
    old_dir.mkdir(parents=True)
    (old_dir / "OLD.JPG").write_bytes(b"x")
    state = tmp_path / "folders.json"
    roots = [f"{library}=iCloud"]
    new_photos.run(db, tmp_path, roots, tmp_path / "r1.json", folder_state=state,
                   log=lambda *_: None)
    assert len(json.loads((tmp_path / "r1.json").read_text())["media"]) == 6

    listed = []
    real_scandir = _os.scandir

    def counting(path):
        listed.append(str(path))
        return real_scandir(path)

    monkeypatch.setattr(new_photos.os, "scandir", counting)
    # Nothing changed: no folder is listed, nothing is new.
    new_photos.run(db, tmp_path, roots, tmp_path / "r2.json", folder_state=state,
                   log=lambda *_: None)
    assert listed == [] and json.loads((tmp_path / "r2.json").read_text())["media"] == []

    # A new photo in one month: only that folder is listed, and it's found.
    new_file = library / "2026" / "12" / "IMG_9.JPG"
    new_file.write_bytes(b"x")
    month = library / "2026" / "12"
    st = _os.stat(month)
    _os.utime(month, ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))
    new_photos.run(db, tmp_path, roots, tmp_path / "r3.json", folder_state=state,
                   log=lambda *_: None)
    assert listed == [str(month)]
    assert [m["path"] for m in json.loads((tmp_path / "r3.json").read_text())["media"]] \
        == [str(new_file)]


def test_folder_with_failed_file_is_listed_again(tmp_path, library, monkeypatch):
    db = tmp_path / "faces.db"
    FaceStore(db)
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine({}))
    real = engine_mod.load_image

    def flaky(path):
        if path.endswith("IMG_2.JPG"):
            raise OSError("NAS hiccup")
        return real(path)

    monkeypatch.setattr("homevideo.faces.engine.load_image", flaky)
    state = tmp_path / "folders.json"
    roots = [f"{library}=iCloud"]
    new_photos.run(db, tmp_path, roots, tmp_path / "r1.json", folder_state=state,
                   log=lambda *_: None)
    assert str(library / "2026" / "12") not in json.loads(state.read_text())["folders"]
    monkeypatch.setattr("homevideo.faces.engine.load_image", real)
    new_photos.run(db, tmp_path, roots, tmp_path / "r2.json", folder_state=state,
                   log=lambda *_: None)
    assert [m["path"].rsplit("/", 1)[-1]
            for m in json.loads((tmp_path / "r2.json").read_text())["media"]] == ["IMG_2.JPG"]


def test_folder_with_files_left_by_limit_is_listed_again(tmp_path, library, monkeypatch):
    db = tmp_path / "faces.db"
    FaceStore(db)
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine({}))
    state = tmp_path / "folders.json"
    roots = [f"{library}=iCloud"]
    new_photos.run(db, tmp_path, roots, tmp_path / "r1.json", folder_state=state,
                   limit=1, log=lambda *_: None)
    first = json.loads((tmp_path / "r1.json").read_text())["media"]
    assert len(first) == 1
    new_photos.run(db, tmp_path, roots, tmp_path / "r2.json", folder_state=state,
                   log=lambda *_: None)
    second = json.loads((tmp_path / "r2.json").read_text())["media"]
    assert len(first) + len(second) == 5
    # Everything is in now: an uncached scan finds nothing left.
    new_photos.run(db, tmp_path, roots, tmp_path / "r3.json", log=lambda *_: None)
    assert json.loads((tmp_path / "r3.json").read_text())["media"] == []


def test_folder_state_is_not_trusted_for_another_or_restored_database(tmp_path, library,
                                                                      monkeypatch):
    import shutil

    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine({}))
    state = tmp_path / "folders.json"
    roots = [f"{library}=iCloud"]
    db1, db2 = tmp_path / "one.db", tmp_path / "two.db"
    FaceStore(db1)
    shutil.copy(db1, tmp_path / "empty-backup.db")
    FaceStore(db2)
    new_photos.run(db1, tmp_path, roots, tmp_path / "r1.json", folder_state=state,
                   log=lambda *_: None)
    assert len(json.loads((tmp_path / "r1.json").read_text())["media"]) == 5
    # Another database with the same state file: everything is listed and found.
    new_photos.run(db2, tmp_path, roots, tmp_path / "r2.json", folder_state=state,
                   log=lambda *_: None)
    assert len(json.loads((tmp_path / "r2.json").read_text())["media"]) == 5
    assert json.loads(state.read_text())["key"]["db"] == str(db2.resolve())
    # db2 put back from a backup made before its run (same path, fewer photos): the
    # state is not trusted and everything is found again.
    shutil.copy(tmp_path / "empty-backup.db", db2)
    new_photos.run(db2, tmp_path, roots, tmp_path / "r3.json", folder_state=state,
                   log=lambda *_: None)
    assert len(json.loads((tmp_path / "r3.json").read_text())["media"]) == 5
    # And with nothing changed since, the state is trusted again.
    new_photos.run(db2, tmp_path, roots, tmp_path / "r4.json", folder_state=state,
                   log=lambda *_: None)
    assert json.loads((tmp_path / "r4.json").read_text())["media"] == []


def test_a_raw_file_is_converted_before_its_thumbnail_is_taken(tmp_path, monkeypatch):
    """Pillow opens many a RAW file as the small picture it begins with."""
    image = pytest.importorskip("PIL.Image")
    from homevideo import pictures
    from homevideo.faces.engine import load_image
    raw, jpeg = tmp_path / "DSC1.ARW", tmp_path / "DSC1.JPG"
    for path in (raw, jpeg):
        image.new("RGB", (16, 12), "red").save(path, "TIFF" if path is raw else "JPEG")
    made = []

    def convert(src, out, *args):
        made.append(src.name)
        image.new("RGB", (64, 48), "red").save(out, "JPEG")
        return True
    monkeypatch.setattr(pictures, "convert_to_jpeg", convert)
    assert load_image(raw).shape == (48, 64, 3) and load_image(jpeg).shape == (12, 16, 3) and made == ["DSC1.ARW"]
    monkeypatch.setattr(pictures, "convert_to_jpeg", lambda *args: False)
    assert load_image(raw).shape == (12, 16, 3)  # (nothing here can: better than none)
