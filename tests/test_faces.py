import json
import sqlite3

import pytest

from homevideo.cli import main
from homevideo.faces import immich_export
from homevideo.faces.importer import hand_records, map_path, parse_maps, run_import
from homevideo.faces.store import FaceStore, pack, unpack

ADMIN, WALT = "u-ben", "u-walt"
LIB_PHOTOS, LIB_KF, LIB_SCENES, LIB_SCENES_W = "l1", "l2", "l3", "l4"


# ------------------------------------------------------------------ store

def test_drawn_box_creates_a_new_person_and_undo_removes_it(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    face_id, batch = store.add_face("/v/34/34_scene001.mp4", (0.1, 0.2, 0.3, 0.5), "ben",
                                    name="Cousin Pete", frame_ms=12_500)
    faces = store.faces_for_media(["/v/34/34_scene001.mp4", "/missing.jpg"])
    assert faces["/missing.jpg"] == []
    [face] = faces["/v/34/34_scene001.mp4"]
    assert face["name"] == "Cousin Pete" and face["frame_ms"] == 12_500
    assert face["drawn"] == 1 and face["locked"] == 1 and face["source"] == "human"
    assert face["box"] == pytest.approx([0.1, 0.2, 0.3, 0.5])
    assert [p["name"] for p in store.people()] == ["Cousin Pete"]
    assert store.undo(batch, "ben") == 1
    assert store.faces_for_media(["/v/34/34_scene001.mp4"])["/v/34/34_scene001.mp4"] == []


def test_boxes_must_be_fractions_with_size(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    with pytest.raises(ValueError):
        store.add_face("/a.jpg", (0.5, 0.5, 0.4, 0.9), "ben")


def test_assign_reject_merge_rename_and_undo(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    a, _ = store.add_face("/a.jpg", (0, 0, 0.5, 0.5), "ben", source="detected", lock=False,
                          drawn=False)
    b, _ = store.add_face("/b.jpg", (0, 0, 0.5, 0.5), "ben", source="detected", lock=False,
                          drawn=False)
    tap = store.assign([a, b], "gilbert", "walt")
    assert store.face(a)["name"] == "gilbert" and store.face(a)["assigned_by"] == "walt"
    # Same name in another case is the same person.
    store.assign(b, "GILBERT", "flora")
    assert len(store.people()) == 1

    no = store.reject(b, "ben")
    assert store.face(b)["name"] is None
    with store.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM rejection").fetchone()[0] == 1
    store.undo(no, "ben")
    assert store.face(b)["name"] == "gilbert"

    # A later change blocks undoing an earlier one on the same face.
    with pytest.raises(RuntimeError):
        store.undo(tap, "ben")

    pete = store.add_face("/c.jpg", (0, 0, 1, 1), "ben", name="Pete")[0]
    people = {p["name"]: p["id"] for p in store.people()}
    merge = store.rename_person(people["Pete"], "Gilbert", "ben")  # existing name -> merge
    assert store.face(pete)["name"] == "gilbert"
    assert [p["name"] for p in store.people() if p["faces"]] == ["gilbert"]
    # The merged-away name now means the person it was merged into.
    later = store.add_face("/d.jpg", (0, 0, 1, 1), "ben", name="Pete")[0]
    assert store.face(later)["name"] == "gilbert"
    store.assign(later, None, "ben")
    store.undo(merge, "ben")
    assert store.face(pete)["name"] == "Pete"
    assert store.add_face("/e.jpg", (0, 0, 1, 1), "ben", name="pete")[0]
    assert {p["name"] for p in store.people() if p["faces"]} >= {"Pete", "gilbert"}


def test_fingerprints_round_trip():
    vec = [0.5, -0.25, 1.0]
    assert unpack(pack(vec)) == pytest.approx(vec)
    assert len(pack([0.0] * 512)) == 2048


# ------------------------------------------------------------------ snapshot

def _csv(rows):
    import csv
    import io

    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue()


def vec(*head):
    values = list(head) + [0.0] * (512 - len(head))
    return "[" + ",".join(str(v) for v in values) + "]"


def psql_output():
    tables = {
        "user": [["id", "name", "isAdmin", "deletedAt"],
                 [ADMIN, "Ben", "t", ""], [WALT, "Walt Calloway", "f", ""]],
        "library": [["id", "name", "ownerId", "importPaths", "exclusionPatterns", "deletedAt"],
                    [LIB_PHOTOS, "iCloud originals", ADMIN, "{/mnt/icloud-originals}", "{}", ""],
                    [LIB_KF, "Tape keyframes", ADMIN, "{/mnt/tape-keyframes}", "{}", ""],
                    [LIB_SCENES, "Tape scenes", ADMIN, "{/mnt/family-scenes}", "{}", ""],
                    [LIB_SCENES_W, "Tape scenes", WALT, "{/mnt/family-scenes}", "{}", ""]],
        "asset": [["id", "ownerId", "libraryId", "type", "originalPath", "originalFileName",
                   "width", "height", "visibility", "deletedAt", "isOffline",
                   "livePhotoVideoId", "localDateTime", "fileCreatedAt", "checksum",
                   "duplicateId", "status"],
                  ["a1", ADMIN, LIB_PHOTOS, "IMAGE", "/mnt/icloud-originals/2014/07/a.jpg",
                   "a.jpg", "1000", "800", "timeline", "", "f", "", "2014-07-04", "", "ab", "",
                   "active"],
                  ["a2", ADMIN, LIB_KF, "IMAGE", "/mnt/tape-keyframes/03/keyframes/03_clip001_1.jpg",
                   "x.jpg", "640", "480", "archive", "", "f", "", "1995-01-01", "", "cd", "",
                   "active"],
                  ["a3", ADMIN, LIB_SCENES, "VIDEO", "/mnt/family-scenes/03/03_scene001.mp4",
                   "s.mp4", "640", "480", "timeline", "", "f", "", "1995-01-01", "", "ef", "",
                   "active"],
                  ["a4", WALT, LIB_SCENES_W, "VIDEO", "/mnt/family-scenes/03/03_scene001.mp4",
                   "s.mp4", "640", "480", "timeline", "", "f", "", "1995-01-01", "", "ef", "",
                   "active"],
                  ["a5", ADMIN, LIB_PHOTOS, "IMAGE", "/mnt/icloud-originals/old.jpg", "o.jpg",
                   "10", "10", "timeline", "2026-12-01", "f", "", "2010-01-01", "", "gh", "",
                   "trashed"]],
        "asset_exif": [["assetId", "exifImageWidth", "exifImageHeight", "orientation",
                        "dateTimeOriginal", "timeZone", "latitude", "longitude", "city",
                        "state", "country", "description", "make", "model", "livePhotoCID"],
                       ["a1", "1000", "800", "1", "", "", "", "", "", "", "",
                        "line one\nline two, with comma", "", "", ""]],
        "asset_file": [["id", "assetId", "type", "path"],
                       ["f1", "a1", "preview", "/data/thumbs/x/a1_preview.jpeg"]],
        "person": [["ownerId", "personGroupId", "name", "isHidden", "birthDate", "faceAssetId",
                    "isFavorite", "createdAt", "updatedAt"],
                   [ADMIN, "g-ben", "Ben Calloway", "f", "", "fa1", "f", "", ""],
                   [ADMIN, "g-buster1", "Buster", "f", "", "", "f", "", ""],
                   [ADMIN, "g-buster2", "buster", "f", "", "", "f", "", ""],
                   [ADMIN, "g-unnamed", "", "f", "", "", "f", "", ""],
                   [WALT, "g-w-gilbert", "Gilbert", "f", "", "", "f", "", ""],
                   [WALT, "g-w-un", "", "f", "", "", "f", "", ""]],
        "asset_face": [["id", "assetId", "personGroupId", "ownerId", "sourceType", "imageWidth",
                        "imageHeight", "boundingBoxX1", "boundingBoxY1", "boundingBoxX2",
                        "boundingBoxY2", "isVisible", "deletedAt", "updatedAt"],
                       # Apple-named face on a photo
                       ["fa1", "a1", "g-ben", ADMIN, "exif", "1000", "800", "100", "80",
                        "300", "320", "t", "", ""],
                       # model faces: two Buster persons, one unnamed group, one on nobody
                       ["fm1", "a1", "g-buster1", ADMIN, "machine-learning", "1000", "800",
                        "500", "80", "700", "320", "t", "", ""],
                       ["fm2", "a2", "g-buster2", ADMIN, "machine-learning", "640", "480",
                        "10", "10", "110", "110", "t", "", ""],
                       ["fm3", "a2", "g-unnamed", ADMIN, "machine-learning", "640", "480",
                        "300", "10", "400", "110", "t", "", ""],
                       ["fm4", "a2", "", ADMIN, "machine-learning", "640", "480",
                        "500", "300", "600", "400", "t", "", ""],
                       # hand-merged face (in the undo record)
                       ["fm5", "a2", "g-ben", ADMIN, "machine-learning", "640", "480",
                        "200", "200", "260", "260", "t", "", ""],
                       # scene: admin's face unnamed, Walt's copy of it named Gilbert
                       ["fm6", "a3", "g-unnamed", ADMIN, "machine-learning", "704", "480",
                        "275", "74", "294", "98", "t", "", ""],
                       ["fw1", "a4", "g-w-gilbert", WALT, "machine-learning", "704", "480",
                        "276", "75", "294", "98", "t", "", ""],
                       # Walt's unnamed copy elsewhere on the scene: a new face, no person
                       ["fw2", "a4", "g-w-un", WALT, "machine-learning", "704", "480",
                        "10", "10", "60", "60", "t", "", ""],
                       # whole-frame sidecar region on the scene: left out
                       ["fx1", "a3", "g-ben", ADMIN, "exif", "640", "480", "0", "0", "640",
                        "480", "t", "", ""],
                       # on the trashed asset: left out
                       ["ft1", "a5", "g-ben", ADMIN, "machine-learning", "10", "10", "1", "1",
                        "5", "5", "t", "", ""]],
        "face_search": [["faceId", "embedding"], ["fm1", vec(1.0)], ["fm2", vec(0.0, 1.0)],
                        ["fm5", vec(0.6, 0.8)]],
        "tag": [["id", "value"], ["t1", "People/Gilbert"]],
        "tag_asset": [["assetId", "tagId"], ["a3", "t1"]],
        "ml_config": [["value"], ['{"facialRecognition": {"modelName": "buffalo_l"}}']],
        "server": [["postgres", "taken_at"], ["16.4", "2026-12-13"]],
    }
    out = ["BEGIN\n"]
    for name in immich_export.QUERIES:
        out.append(f"{immich_export.MARK} {name}\n")
        out.extend(_csv(tables[name]).splitlines(keepends=True))
        out.append(f"COPY {len(tables[name]) - 1}\n")
    out.append(f"{immich_export.MARK} end\n")
    out.append("ROLLBACK\n")
    return out


@pytest.fixture
def snapshot(tmp_path):
    path = tmp_path / "snap.db"
    counts = immich_export.snapshot_from_lines(psql_output(), path)
    assert counts["asset_face"] == 11 and counts["face_search"] == 3
    return path


def test_snapshot_keeps_multiline_text_and_packs_fingerprints(snapshot):
    db = sqlite3.connect(snapshot)
    desc = db.execute("SELECT description FROM asset_exif").fetchone()[0]
    assert desc == "line one\nline two, with comma"
    blob = db.execute("SELECT embedding FROM face_search WHERE faceId='fm1'").fetchone()[0]
    assert len(blob) == 2048 and unpack(blob)[0] == 1.0
    # psql's "COPY n" status lines never end up as rows
    assert db.execute("SELECT COUNT(*) FROM tag").fetchone()[0] == 1


def test_snapshot_keeps_a_single_null_value(tmp_path):
    lines = psql_output()
    start = lines.index(f"{immich_export.MARK} ml_config\n")
    lines[start + 2] = "\n"  # no ML settings override: value is NULL
    path = tmp_path / "null.db"
    immich_export.snapshot_from_lines(lines, path)
    rows = sqlite3.connect(path).execute("SELECT value FROM ml_config").fetchall()
    assert rows == [(None,)]


def test_snapshot_refuses_truncated_output(tmp_path):
    lines = psql_output()
    cut = lines[:lines.index(f"{immich_export.MARK} face_search\n") + 2]
    with pytest.raises(RuntimeError):
        immich_export.snapshot_from_lines(cut, tmp_path / "bad.db")
    assert not (tmp_path / "bad.db").exists()


def test_script_is_one_read_only_transaction():
    script = immich_export.build_script()
    assert "REPEATABLE READ READ ONLY" in script and script.rstrip().endswith("ROLLBACK;")
    import re

    for verb in ("INSERT", "UPDATE", "DELETE", "DROP", "ALTER", "TRUNCATE"):
        assert not re.search(rf"\b{verb}\b", script.upper())
    cmd = immich_export.psql_command("immich_postgres", "postgres", "immich")
    assert "PGOPTIONS=-c default_transaction_read_only=on" in cmd


# ------------------------------------------------------------------ import

def write_hand_record(tmp_path):
    record = {"created_at": "2026-12-10", "persons": {
        "group5": {"person_id": "x", "name": "", "faces": [{"face_id": "fm5", "asset_id": "a2"}],
                   "merge_into": "Ben Calloway"},
        "target_Ben_Calloway": {"person_id": "g-ben", "name": "Ben Calloway",
                                "faces": [{"face_id": "fa1", "asset_id": "a1"}]}}}
    path = tmp_path / "merge-backup-round9.json"
    path.write_text(json.dumps(record))
    return path


def test_import_folds_names_locks_hand_work_and_checks_counts(tmp_path, snapshot):
    record = write_hand_record(tmp_path)
    report = run_import(snapshot, tmp_path / "faces.db", [record],
                        ["/mnt/tape-keyframes=/out"])
    assert report["per_name_mismatches"] == {}
    assert report["hand_records"]["on_expected_person"] == 1
    assert report["skipped"]["whole-frame scene sidecar regions"] == 1
    assert report["skipped"]["on trashed or missing asset"] == 1
    assert report["skipped"]["other login's copy, name added"] == 1

    store = FaceStore(tmp_path / "faces.db")
    names = {p["name"]: p for p in store.people()}
    assert set(names) == {"Ben Calloway", "Buster", "Gilbert"}  # Buster + buster are one person
    assert names["Buster"]["faces"] == 2
    assert names["Ben Calloway"]["locked_faces"] == 2  # Apple face + hand merge

    with store.connect() as db:
        rows = {r["immich_face_id"]: r for r in db.execute("SELECT * FROM face")}
        media = {r["id"]: r for r in db.execute("SELECT * FROM media")}
    assert rows["fa1"]["source"] == "apple" and rows["fa1"]["locked"] == 1
    assert rows["fm5"]["source"] == "human" and rows["fm5"]["locked"] == 1
    assert rows["fm1"]["source"] == "immich" and rows["fm1"]["locked"] == 0
    assert rows["fm4"]["source"] == "detected" and rows["fm4"]["person_id"] is None
    assert rows["fm1"]["embedding"] is not None and rows["fm4"]["embedding"] is None
    assert (rows["fa1"]["x1"], rows["fa1"]["y2"]) == pytest.approx((0.1, 0.4))
    # Walt's named copy of the admin's unnamed scene face names it; his other face is added.
    scene_faces = [r for r in rows.values() if media[r["media_id"]]["library"] == "Tape scenes"]
    assert len(scene_faces) == 2
    assert media[rows["fm2"]["media_id"]]["path"] == "/out/03/keyframes/03_clip001_1.jpg"
    assert sum(1 for m in media.values() if m["library"] == "Tape scenes") == 1
    # Ben's unnamed group came over; Walt's did not.
    assert store.stats()["people_unnamed"] == 1


def test_hand_record_check_accepts_renamed_groups_and_aliases(tmp_path, snapshot):
    record = tmp_path / "merge-backup-round2.json"
    record.write_text(json.dumps({"persons": {
        # renamed in place (no merge_into): its face may stay on its own person
        "group4": {"person_id": "g-buster1", "faces": [{"face_id": "fm1"}]},
        # merged into a name that was folded into Ben Calloway later
        "group7": {"person_id": "g-old", "faces": [{"face_id": "fm5"}], "merge_into": "Dad"},
        # renamed in place, but its face now sits on someone else: flagged
        "group9": {"person_id": "g-other", "faces": [{"face_id": "fm2"}]},
        "target_Ben_Calloway": {"person_id": "g-ben", "name": "Ben Calloway", "faces": []}}}))
    report = run_import(snapshot, tmp_path / "a.db", [record])
    assert report["hand_records"]["on_expected_person"] == 1
    assert {m["immich_face_id"] for m in report["hand_records"]["elsewhere"]} == {"fm5", "fm2"}
    report = run_import(snapshot, tmp_path / "b.db", [record], aliases=["dad = Ben Calloway"])
    assert report["hand_records"]["on_expected_person"] == 2
    assert [m["immich_face_id"] for m in report["hand_records"]["elsewhere"]] == ["fm2"]
    with pytest.raises(ValueError):
        run_import(snapshot, tmp_path / "c.db", [record], aliases=["Dad"])


def test_import_refuses_to_overwrite_site_edits(tmp_path, snapshot):
    db = tmp_path / "faces.db"
    run_import(snapshot, db)
    with pytest.raises(RuntimeError):
        run_import(snapshot, db)
    run_import(snapshot, db, replace=True)  # no edits yet: fine
    store = FaceStore(db)
    face = store.people()[0]
    with store.connect() as conn:
        fid = conn.execute("SELECT id FROM face WHERE person_id = ?", (face["id"],)).fetchone()[0]
    store.assign(fid, "Someone Else", "ben")
    with pytest.raises(RuntimeError, match="name changes"):
        run_import(snapshot, db, replace=True)


def test_hand_merge_on_another_logins_copy_stays_locked(tmp_path, snapshot):
    record = tmp_path / "walt-merge.json"
    record.write_text(json.dumps({"persons": {
        "group1": {"faces": [{"face_id": "fw1"}], "merge_into": "Gilbert"},
        "target": {"name": "Gilbert", "faces": []}}}))
    report = run_import(snapshot, tmp_path / "faces.db", [record])
    assert report["hand_records"]["on_expected_person"] == 1
    store = FaceStore(tmp_path / "faces.db")
    with store.connect() as db:
        row = db.execute("SELECT source, locked FROM face WHERE immich_face_id = 'fm6'").fetchone()
    assert tuple(row) == ("human", 1)


def test_replace_refuses_when_only_people_were_renamed(tmp_path, snapshot):
    db = tmp_path / "faces.db"
    run_import(snapshot, db)
    store = FaceStore(db)
    store.rename_person(store.people()[0]["id"], "Renamed Person", "ben")
    with pytest.raises(RuntimeError, match="name changes"):
        run_import(snapshot, db, replace=True)


def test_undo_of_an_older_rename_is_refused(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    store.add_face("/a.jpg", (0, 0, 1, 1), "ben", name="Pete")
    pid = store.people()[0]["id"]
    first = store.rename_person(pid, "Daniel", "ben")
    store.rename_person(pid, "Uncle Pete", "ben")
    with pytest.raises(RuntimeError):
        store.undo(first, "ben")
    assert store.people()[0]["name"] == "Uncle Pete"


def test_failed_replace_keeps_the_old_database(tmp_path, snapshot):
    db = tmp_path / "faces.db"
    run_import(snapshot, db)
    before = FaceStore(db).stats()["faces"]
    with pytest.raises(Exception):
        run_import(tmp_path / "missing-snapshot.db", db, replace=True)
    assert db.exists() and FaceStore(db).stats()["faces"] == before


def test_hand_records_read_both_shapes(tmp_path):
    merge = write_hand_record(tmp_path)
    stray = tmp_path / "stray.json"
    stray.write_text(json.dumps([{"name": "Walt Calloway", "faceIds": ["w1", "w2"]}]))
    found = hand_records([merge, stray])
    assert found == {"fm5": ("Ben Calloway", None), "w1": (None, None), "w2": (None, None)}


def test_path_maps_use_the_longest_prefix():
    maps = parse_maps(["/mnt=/a", "/mnt/tape-keyframes=/b"])
    assert map_path("/mnt/tape-keyframes/03/x.jpg", maps) == "/b/03/x.jpg"
    assert map_path("/mnt/other/x.jpg", maps) == "/a/other/x.jpg"
    assert map_path("/elsewhere/x.jpg", maps) == "/elsewhere/x.jpg"


def test_people_reads_names_from_the_faces_db(tmp_path, snapshot):
    record = write_hand_record(tmp_path)
    db = tmp_path / "faces.db"
    run_import(snapshot, db, [record])
    dump = tmp_path / "found.json"
    assert main(["people", str(tmp_path), "--faces-db", str(db), "--dry-run",
                 "--dump", str(dump)]) == 0
    found = json.loads(dump.read_text())
    assert found["03:1"] == {"names": ["Ben Calloway", "Buster"],
                             "unnamed_faces": 1}


def test_cli_stats_and_import(tmp_path, snapshot, capsys):
    db = tmp_path / "faces.db"
    assert main(["faces", "import", str(snapshot), "--db", str(db)]) == 0
    assert "per-name counts match" in capsys.readouterr().out
    assert main(["faces", "stats", "--db", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["people_named"] == 3


# ------------------------------------------------------------------ engine geometry

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")


def test_alignment_recovers_a_known_similarity():
    from homevideo.faces.engine import ARCFACE_DST, align_matrix

    angle, scale, shift = 0.3, 2.5, np.array([40.0, -12.0])
    rot = np.array([[np.cos(angle), -np.sin(angle)], [np.sin(angle), np.cos(angle)]])
    # landmarks = template mapped by the inverse transform; aligning must undo it
    src = (ARCFACE_DST - shift) @ np.linalg.inv(rot * scale).T
    m = align_matrix(src)
    back = src @ m[:, :2].T + m[:, 2]
    assert np.allclose(back, ARCFACE_DST, atol=1e-3)
    assert np.allclose(align_matrix(ARCFACE_DST), [[1, 0, 0], [0, 1, 0]], atol=1e-6)


def test_nms_and_box_decoding():
    from homevideo.faces.engine import distance2bbox, distance2kps, iou, nms

    dets = np.array([[0, 0, 10, 10, 0.9], [1, 1, 11, 11, 0.8], [50, 50, 60, 60, 0.7]])
    assert nms(dets) == [0, 2]
    pts = np.array([[100.0, 50.0]])
    assert distance2bbox(pts, np.array([[10.0, 5.0, 20.0, 15.0]])).tolist() == [[90, 45, 120, 65]]
    assert distance2kps(pts, np.array([[1.0, 2.0] * 5])).tolist() == [[101, 52] * 5]
    assert iou((0, 0, 2, 2), (1, 1, 3, 3)) == pytest.approx(1 / 7)


def test_names_match_with_unicode_case_folding(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    store.add_face("/a.jpg", (0, 0, 0.5, 0.5), "ben", name="José")
    store.add_face("/b.jpg", (0, 0, 0.5, 0.5), "ben", name="JOSÉ")
    store.add_face("/c.jpg", (0, 0, 0.5, 0.5), "ben", name="José")  # decomposed é
    people = store.people()
    assert [p["name"] for p in people] == ["José"] and people[0]["faces"] == 3


def test_old_database_gets_name_keys(tmp_path):
    import sqlite3

    path = tmp_path / "faces.db"
    store = FaceStore(path)
    store.add_face("/a.jpg", (0, 0, 0.5, 0.5), "ben", name="Ärno")
    db = sqlite3.connect(path)  # simulate a file made before name_key
    db.execute("DROP INDEX person_name_key")
    db.execute("ALTER TABLE person DROP COLUMN name_key")
    db.commit()
    db.close()
    store = FaceStore(path)
    store.add_face("/b.jpg", (0, 0, 0.5, 0.5), "ben", name="ÄRNO")
    assert [(p["name"], p["faces"]) for p in store.people()] == [("Ärno", 2)]


def test_merge_into_a_merged_away_person_goes_to_the_survivor(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    store.add_face("/a.jpg", (0, 0, 0.5, 0.5), "ben", name="Pete")
    store.add_face("/b.jpg", (0, 0, 0.5, 0.5), "ben", name="Gilbert")
    ids = {p["name"]: p["id"] for p in store.people()}
    store.merge_people(ids["Pete"], ids["Gilbert"], "ben")
    with pytest.raises(ValueError):  # would make a redirect cycle
        store.merge_people(ids["Gilbert"], ids["Pete"], "ben")
    store.add_face("/c.jpg", (0, 0, 0.5, 0.5), "ben", name="Cousin")
    cousin = {p["name"]: p["id"] for p in store.people()}["Cousin"]
    store.merge_people(cousin, ids["Pete"], "ben")  # Pete means Gilbert now
    assert [(p["name"], p["faces"]) for p in store.people() if not p["hidden"]] == [("Gilbert", 3)]
    assert store.people_on_media("/a.jpg")


def test_stills_without_faces_are_imported_so_people_clears_them(tmp_path, snapshot):
    from homevideo.people import faces_db_assets

    db = sqlite3.connect(snapshot)
    cols = [r[1] for r in db.execute("PRAGMA table_info(asset)")]
    row = dict(zip(cols, db.execute("SELECT * FROM asset WHERE id = 'a2'").fetchone()))
    row.update(id="a6", originalPath="/mnt/tape-keyframes/07/keyframes/07_clip001_1.jpg",
               checksum="zz")
    db.execute(f"INSERT INTO asset ({', '.join(cols)}) VALUES ({', '.join('?' for _ in cols)})",
               [row[c] for c in cols])
    db.commit()
    db.close()
    run_import(snapshot, tmp_path / "faces.db", maps=["/mnt/tape-keyframes=/out"])
    stills = {a["originalPath"]: a["people"]
              for a in faces_db_assets(tmp_path / "faces.db", "Tape keyframes")}
    assert stills["/mnt/tape-keyframes/07/keyframes/07_clip001_1.jpg"] == []
    assert len(stills) == 2


def test_hand_record_on_a_named_twin_locks_it_when_the_person_agrees(tmp_path, snapshot):
    db = sqlite3.connect(snapshot)
    fcols = [r[1] for r in db.execute("PRAGMA table_info(asset_face)")]
    pcols = [r[1] for r in db.execute("PRAGMA table_info(person)")]
    base_face = dict(zip(fcols, db.execute("SELECT * FROM asset_face WHERE id = 'fm1'").fetchone()))
    base_person = dict(zip(pcols, db.execute(
        "SELECT * FROM person WHERE personGroupId = 'g-w-gilbert'").fetchone()))
    walt = base_person["ownerId"]
    for pg, name in (("g-w-buster", "Buster"),):
        db.execute(f"INSERT INTO person ({', '.join(pcols)}) VALUES "
                   f"({', '.join('?' for _ in pcols)})",
                   [{**base_person, "personGroupId": pg, "name": name}[c] for c in pcols])
    # Walt's copies of the admin's Buster face (fm1, unlocked): one hand-placed as Buster,
    # one hand-placed as Gilbert (disagrees with the admin's name).
    for fid, pg in (("fw3", "g-w-buster"), ("fw4", "g-w-gilbert")):
        db.execute(f"INSERT INTO asset_face ({', '.join(fcols)}) VALUES "
                   f"({', '.join('?' for _ in fcols)})",
                   [{**base_face, "id": fid, "ownerId": walt, "personGroupId": pg}[c]
                    for c in fcols])
    db.commit()
    db.close()
    record = tmp_path / "walt-hand.json"
    record.write_text(json.dumps({"persons": {
        "g1": {"faces": [{"face_id": "fw3"}], "merge_into": "Buster"},
        "g2": {"faces": [{"face_id": "fw4"}], "merge_into": "Gilbert"},
        "target": {"name": "x", "faces": []}}}))
    report = run_import(snapshot, tmp_path / "faces.db", [record])
    hand = report["hand_records"]
    assert hand["left_out"] == 0 and hand["on_expected_person"] == 1
    assert [m["immich_face_id"] for m in hand["elsewhere"]] == ["fw4"]
    with FaceStore(tmp_path / "faces.db").connect() as conn:
        row = conn.execute("SELECT source, locked FROM face WHERE immich_face_id = 'fm1'").fetchone()
    assert tuple(row) == ("human", 1)


def test_undo_puts_rejections_back(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    fid, _ = store.add_face("/a.jpg", (0, 0, 0.5, 0.5), "ben", name="Pete")
    pete = store.people()[0]["id"]

    def rejected():
        with store.connect() as db:
            return [tuple(r) for r in db.execute("SELECT face_id, person_id FROM rejection")]

    batch = store.reject(fid, "ben")
    assert rejected() == [(fid, pete)]
    store.undo(batch, "ben")
    assert rejected() == [] and store.face(fid)["name"] == "Pete"

    store.reject(fid, "ben")
    again = store.assign(fid, "Pete", "walt")  # assigning back clears the rejection
    assert rejected() == []
    store.undo(again, "walt")  # ...and undo restores it
    assert rejected() == [(fid, pete)] and store.face(fid)["name"] is None


def test_edits_take_the_write_lock_before_reading(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    with store.connect(write=True) as db:
        assert db.in_transaction
        other = sqlite3.connect(store.path, timeout=0)
        with pytest.raises(sqlite3.OperationalError):
            other.execute("BEGIN IMMEDIATE")
        other.close()


def test_rejections_count_as_edits_for_replace(tmp_path, snapshot):
    db = tmp_path / "faces.db"
    run_import(snapshot, db)
    store = FaceStore(db)
    with store.connect() as conn:
        fid = conn.execute("SELECT id FROM face WHERE person_id IS NOT NULL").fetchone()[0]
    store.reject(fid, "ben")
    with pytest.raises(RuntimeError, match="name changes"):
        run_import(snapshot, db, replace=True)


def test_undo_restores_to_the_survivor_of_a_later_merge(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    fid, _ = store.add_face("/a.jpg", (0, 0, 0.5, 0.5), "ben", name="Pete")
    store.add_face("/b.jpg", (0, 0, 0.5, 0.5), "ben", name="Pete")
    store.add_face("/c.jpg", (0, 0, 0.5, 0.5), "ben", name="Gilbert")
    moved = store.assign(fid, "Cousin", "ben")
    ids = {p["name"]: p["id"] for p in store.people()}
    store.merge_people(ids["Pete"], ids["Gilbert"], "ben")
    store.undo(moved, "ben")
    assert store.face(fid)["name"] == "Gilbert"
    assert [p["name"] for p in store.people_on_media("/a.jpg")["/a.jpg"]] == ["Gilbert"]


def test_replace_rechecks_for_edits_made_during_the_import(tmp_path, snapshot, monkeypatch):
    from homevideo.faces import importer

    db = tmp_path / "faces.db"
    run_import(snapshot, db)
    store = FaceStore(db)
    real_install = importer._install

    def edit_then_install(building, target):
        person = store.people()[0]
        store.rename_person(person["id"], "Renamed Meanwhile", "ben")
        return real_install(building, target)

    monkeypatch.setattr(importer, "_install", edit_then_install)
    with pytest.raises(RuntimeError, match="name changes"):
        run_import(snapshot, db, replace=True)
    assert "Renamed Meanwhile" in {p["name"] for p in store.people()}


def test_replace_rewrites_the_file_in_place(tmp_path, snapshot):
    db = tmp_path / "faces.db"
    run_import(snapshot, db)
    inode = db.stat().st_ino
    before = FaceStore(db).stats()
    run_import(snapshot, db, replace=True)
    assert db.stat().st_ino == inode  # open connections keep working
    assert FaceStore(db).stats()["faces"] == before["faces"]
    assert not (tmp_path / "faces.db.building").exists()


def test_a_named_face_without_a_usable_box_fails_the_count_check(tmp_path, snapshot):
    db = sqlite3.connect(snapshot)
    db.execute("UPDATE asset_face SET imageWidth = '0' WHERE id = 'fm5'")
    db.commit()
    db.close()
    report = run_import(snapshot, tmp_path / "faces.db")
    assert report["per_name_mismatches"]["ben calloway"] == {"immich_admin": 2, "imported": 1}
    assert not (tmp_path / "faces.db").exists() and report["kept_at"]


def test_removed_box_comes_back_on_the_merged_person(tmp_path):
    from homevideo.faces.store import FaceStore
    store = FaceStore(tmp_path / "faces.db")
    face, _ = store.add_face("/p/a.jpg", (0.1, 0.1, 0.3, 0.3), "ben", name="Jed")
    other, _ = store.add_face("/p/b.jpg", (0.1, 0.1, 0.3, 0.3), "ben", name="Jed Pruitt")
    batch = store.remove_face(face, "ben")
    assert store.faces_for_media(["/p/a.jpg"])["/p/a.jpg"] == []
    jed = store.face(other)["person_id"]
    with store.connect() as db:
        old = db.execute("SELECT person_id FROM face WHERE id = ?", (face,)).fetchone()[0]
    store.merge_people(old, jed, "ben")
    assert store.undo(batch, "ben") == 1
    back = store.faces_for_media(["/p/a.jpg"])["/p/a.jpg"]
    assert [(f["id"], f["name"], f["person_id"]) for f in back] == [(face, "Jed Pruitt", jed)]


def test_merging_two_records_of_a_person_keeps_guesses_as_guesses(tmp_path):
    """Gilbert and Gilbert Ellsworth are one person: the faces a person named are locked on
    him, the machine's unchecked guesses stay guesses (and nobody "named" them)."""
    store = FaceStore(tmp_path / "faces.db")
    named = store.add_face("/a.jpg", (0, 0, .5, .5), "ben", name="Gilbert")[0]
    guess = store.add_face("/b.jpg", (0, 0, .5, .5), "scan", name="Gilbert", drawn=False,
                           source="engine", lock=False)[0]
    store.add_face("/c.jpg", (0, 0, .5, .5), "ben", name="Gilbert Ellsworth")
    ids = {p["name"]: p["id"] for p in store.people()}
    batch = store.merge_people(ids["Gilbert"], ids["Gilbert Ellsworth"], "ben")
    assert store.face(named)["name"] == store.face(guess)["name"] == "Gilbert Ellsworth"
    assert (store.face(named)["source"], store.face(named)["locked"]) == ("human", 1)
    assert (store.face(guess)["source"], store.face(guess)["locked"]) == ("engine", 0)
    last = store.last_assignments([named, guess])
    assert last[named]["username"] == "ben" and last[guess]["username"] == "scan"
    store.undo(batch, "ben")
    assert store.face(guess)["name"] == "Gilbert" and store.face(guess)["source"] == "engine"
