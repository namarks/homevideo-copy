"""Build faces.db from an Immich snapshot, keeping every name and hand merge.

What happens to Immich's data:

- One person per name: every named person on every login with the same name
  (case-insensitive) becomes one person. The admin's unnamed face
  groups come over as unnamed people; the other logins' unnamed groups are
  copies of the same tape scenes and are dropped.
- One media row per file: the same file in several logins' libraries is one
  media row. The admin's faces come first; another login's face that overlaps
  one already there (IoU >= 0.5) only adds a name if that face had none.
- Where each name came from: faces named in Apple Photos (Immich "exif" faces)
  are ``apple`` and locked; faces listed in a hand-merge undo record are
  ``human`` and locked; other named faces are ``immich`` (Immich's
  recognition), unlocked; faces on nobody are ``detected``.
- Left out: faces on trashed assets, faces hidden in Immich, and the
  whole-frame regions ``homevideo scenes --face-regions`` wrote into tape
  scene sidecars (they carry the catalog's names, not real face boxes).
- Boxes become fractions of the picture Immich measured them on (upright
  preview for model faces on photos, the original for Apple faces, the encoded
  frame for videos).

Then it checks: per name, the faces on the admin's login equal the faces
imported for that name from it, and every face in a hand-merge record is on
the person the record says it was merged into.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict
from pathlib import Path

from .store import FaceStore, name_key

TRUE = {"t", "true", "1", "True"}
SCENE_LIBRARY_HINTS = ("family-scenes",)


def _ro(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def parse_maps(maps: list[str] | None) -> list[tuple[str, str]]:
    out = []
    for item in maps or []:
        if "=" not in item:
            raise ValueError(f"--map wants IMMICH_PREFIX=LOCAL_PATH, got {item!r}")
        prefix, local = item.split("=", 1)
        out.append((prefix.rstrip("/"), str(Path(local).expanduser()).rstrip("/")))
    return sorted(out, key=lambda pair: -len(pair[0]))


def map_path(path: str, maps: list[tuple[str, str]]) -> str:
    for prefix, local in maps:
        if path == prefix or path.startswith(prefix + "/"):
            return local + path[len(prefix):]
    return path


def hand_records(paths: list[Path]) -> dict[str, tuple[str | None, str | None]]:
    """Face ids a person placed by hand -> (name merged into, the group's own Immich person id).

    The name is None when unknown. A group without ``merge_into`` may have been renamed
    in place rather than merged, so its faces can also rightly stay on its own person.

    Reads the merge undo records (``persons`` -> groups with ``faces`` and a
    ``target...`` entry or ``merge_into``) and stray-merge records (a list of
    persons with ``faceIds``). A target's own faces are not counted: they are
    the state before the merge, partly Immich's guesses.
    """
    found: dict[str, tuple[str | None, str | None]] = {}
    for path in paths:
        data = json.loads(Path(path).read_text())
        if isinstance(data, dict) and isinstance(data.get("persons"), dict):
            persons = data["persons"]
            target = next((p.get("name") for key, p in persons.items()
                           if key.startswith("target") and isinstance(p, dict)), None)
            for key, entry in persons.items():
                if key.startswith("target") or not isinstance(entry, dict):
                    continue
                name = entry.get("merge_into") or target
                own = None if entry.get("merge_into") else entry.get("person_id")
                for face in entry.get("faces") or []:
                    if isinstance(face, dict) and face.get("face_id"):
                        found[face["face_id"]] = (name, own)
        elif isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict):
                    for face_id in entry.get("faceIds") or []:
                        if isinstance(face_id, str):
                            found.setdefault(face_id, (None, None))
    return found


def _box(face) -> tuple[float, float, float, float] | None:
    w, h = int(face["imageWidth"] or 0), int(face["imageHeight"] or 0)
    if w <= 0 or h <= 0:
        return None
    x1, y1 = int(face["boundingBoxX1"]) / w, int(face["boundingBoxY1"]) / h
    x2, y2 = int(face["boundingBoxX2"]) / w, int(face["boundingBoxY2"]) / h
    x1, y1, x2, y2 = (min(1.0, max(0.0, v)) for v in (x1, y1, x2, y2))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _iou(a, b) -> float:
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def parse_aliases(values: list[str] | None) -> dict[str, str]:
    """``OLD=NEW`` pairs: a hand record naming OLD counts as NEW (a name folded away later)."""
    out = {}
    for value in values or []:
        old, sep, new = value.partition("=")
        if not sep or not old.strip() or not new.strip():
            raise ValueError(f"bad --alias {value!r}; expected OLD=NEW")
        out[name_key(old)] = " ".join(new.split())
    return out


def run_import(snapshot: Path, faces_db: Path, records: list[Path] | None = None,
               maps: list[str] | None = None, replace: bool = False,
               aliases: list[str] | None = None) -> dict:
    faces_db = faces_db.expanduser()
    if faces_db.exists():
        if not replace:
            raise RuntimeError(f"{faces_db} exists; pass --replace to rebuild it from the snapshot")
        check = sqlite3.connect(faces_db)
        try:
            _refuse_if_edited(check, faces_db)
        finally:
            check.close()
    path_maps = parse_maps(maps)
    alias = parse_aliases(aliases)
    hand = hand_records(records or [])
    src = _ro(snapshot)

    users = {r["id"]: r for r in src.execute('SELECT * FROM "user"')}
    admins = [u for u in users.values() if u["isAdmin"] in TRUE and not u["deletedAt"]]
    if len(admins) != 1:
        raise RuntimeError(f"expected one admin login in the snapshot, found {len(admins)}")
    admin = admins[0]["id"]
    libraries = {r["id"]: r["name"] for r in src.execute("SELECT id, name FROM library")}
    assets = {r["id"]: r for r in src.execute("SELECT * FROM asset") if not r["deletedAt"]}
    persons = {(r["ownerId"], r["personGroupId"]): r for r in src.execute("SELECT * FROM person")}
    vectors = {r["faceId"]: r["embedding"] for r in src.execute("SELECT * FROM face_search")}

    report: dict = {"snapshot": str(snapshot), "faces_db": str(faces_db),
                    "skipped": defaultdict(int), "per_name": {}, "hand_records": {}}

    # Admin first, then the other logins, so the admin's faces win on shared files.
    faces = [r for r in src.execute("SELECT * FROM asset_face") if not r["deletedAt"]]
    faces.sort(key=lambda r: (r["ownerId"] != admin, r["ownerId"], r["assetId"], r["id"]))

    # Build next to the target and swap it in only once the import succeeded, so a bad
    # snapshot or a failed check never leaves the old database deleted or half-replaced.
    building = faces_db.with_name(faces_db.name + ".building")
    _remove_db(building)
    store = FaceStore(building)
    now = time.time()
    expected_by_name: dict[str, int] = defaultdict(int)
    imported_by_name: dict[str, int] = defaultdict(int)
    with store.connect() as db:
        person_ids: dict[tuple[str, str], int | None] = {}
        name_case: dict[str, int] = {}

        def person_for(owner: str, group: str | None) -> int | None:
            if not group:
                return None
            key = (owner, group)
            if key in person_ids:
                return person_ids[key]
            row = persons.get(key)
            name = " ".join(((row["name"] or "") if row else "").split())
            pid = None
            if name:
                folded = name_key(name)
                pid = name_case.get(folded)
                if pid is None:
                    pid = db.execute("""INSERT INTO person (name, name_key, hidden, birth_date,
                                        created_at, created_by, immich_ids)
                                        VALUES (?, ?, ?, ?, ?, 'import', ?)""",
                                     (name, folded, int(row["isHidden"] in TRUE), row["birthDate"],
                                      now,
                                      json.dumps([f"{owner}:{group}"]))).lastrowid
                    name_case[folded] = pid
                else:
                    ids = json.loads(db.execute("SELECT immich_ids FROM person WHERE id = ?",
                                                (pid,)).fetchone()[0] or "[]")
                    ids.append(f"{owner}:{group}")
                    db.execute("UPDATE person SET immich_ids = ? WHERE id = ?",
                               (json.dumps(ids), pid))
            elif owner == admin and row is not None:
                pid = db.execute("""INSERT INTO person (name, hidden, created_at, created_by,
                                    immich_ids) VALUES ('', ?, ?, 'import', ?)""",
                                 (int(row["isHidden"] in TRUE), now,
                                  json.dumps([f"{owner}:{group}"]))).lastrowid
            person_ids[key] = pid
            return pid

        media_ids: dict[str, int] = {}
        def media_for(asset) -> int:
            """One media row per file; every Immich asset id for that file is kept on it."""
            original = asset["originalPath"]
            media = media_ids.get(original)
            if media is None:
                media = db.execute("""
                    INSERT INTO media (path, immich_path, kind, library, width, height, taken_at,
                                       checksum, hidden, immich_asset_ids)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (map_path(original, path_maps), original,
                     "video" if asset["type"] == "VIDEO" else "image",
                     libraries.get(asset["libraryId"]), asset["width"], asset["height"],
                     asset["localDateTime"], asset["checksum"],
                     int(asset["visibility"] == "hidden"),
                     json.dumps([asset["id"]]))).lastrowid
                media_ids[original] = media
            else:
                ids = json.loads(db.execute("SELECT immich_asset_ids FROM media WHERE id = ?",
                                            (media,)).fetchone()[0])
                if asset["id"] not in ids:
                    ids.append(asset["id"])
                    db.execute("UPDATE media SET immich_asset_ids = ? WHERE id = ?",
                               (json.dumps(ids), media))
            return media

        # Every file Immich knows (not trashed), with or without faces, so a still whose
        # faces were all removed still shows up (with no people) for `people --faces-db`.
        # (``assets`` already leaves out trashed ones.)
        for asset in sorted(assets.values(), key=lambda a: (a["ownerId"] != admin, a["id"])):
            media_for(asset)

        media_faces: dict[int, list[tuple[int, tuple, int | None]]] = defaultdict(list)
        face_ids: dict[str, int] = {}
        for face in faces:
            asset = assets.get(face["assetId"])
            if asset is None:
                report["skipped"]["on trashed or missing asset"] += 1
                continue
            if face["isVisible"] not in TRUE:
                report["skipped"]["hidden in Immich"] += 1
                continue
            original = asset["originalPath"]
            is_exif = face["sourceType"] == "exif"
            if is_exif and any(h in original for h in SCENE_LIBRARY_HINTS):
                report["skipped"]["whole-frame scene sidecar regions"] += 1
                continue
            owner = face["ownerId"]
            group = persons.get((owner, face["personGroupId"]))
            name = " ".join(((group["name"] or "") if group else "").split())
            if owner == admin and name:
                # Counted before the box check: a named face we cannot keep fails the import.
                expected_by_name[name_key(name)] += 1
            box = _box(face)
            if box is None:
                report["skipped"]["no usable box"] += 1
                continue

            media = media_for(asset)

            person = person_for(owner, face["personGroupId"])
            if owner != admin:
                twin = next((fid for fid, other_box, _ in media_faces[media]
                             if _iou(box, other_box) >= 0.5), None)
                if twin is not None:
                    # Same face seen by another login: it maps onto the face already kept.
                    face_ids[face["id"]] = twin
                    if is_exif:
                        twin_source, twin_locked = "apple", 1
                    elif face["id"] in hand:
                        twin_source, twin_locked = "human", 1
                    else:
                        twin_source, twin_locked = "immich", 0
                    row = db.execute("""SELECT f.person_id, f.locked, p.name FROM face f
                                        LEFT JOIN person p ON p.id = f.person_id
                                        WHERE f.id = ?""", (twin,)).fetchone()
                    if name and not row["name"]:
                        db.execute("""UPDATE face SET person_id = ?, source = ?,
                                      locked = ? WHERE id = ?""",
                                   (person, twin_source, twin_locked, twin))
                        report["skipped"]["other login's copy, name added"] += 1
                        continue
                    if (twin_locked and not row["locked"] and person is not None
                        and row["person_id"] == person):
                        # Another login placed (or Apple named) this same face as the same
                        # person by hand: keep that decision locked.
                        db.execute("UPDATE face SET source = ?, locked = 1 WHERE id = ?",
                                   (twin_source, twin))
                        report["skipped"]["other login's copy, lock added"] += 1
                        continue
                    report["skipped"]["other login's copy of a face"] += 1
                    continue

            if is_exif:
                source, locked = "apple", 1
            elif face["id"] in hand:
                source, locked = "human", 1
            elif person is not None:
                source, locked = "immich", 0
            else:
                source, locked = "detected", 0
            vector = vectors.get(face["id"])
            fid = db.execute("""
                INSERT INTO face (media_id, frame_ms, x1, y1, x2, y2, score, embedding, model,
                                  person_id, source, locked, assigned_by, assigned_at, drawn,
                                  immich_face_id)
                VALUES (?, NULL, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, 'import', ?, 0, ?)""",
                (media, *box, vector, "buffalo_l (immich)" if vector else None, person,
                 source, locked, now, face["id"])).lastrowid
            media_faces[media].append((fid, box, person))
            face_ids[face["id"]] = fid
            if owner == admin and name:
                imported_by_name[name_key(name)] += 1

        # Cover faces for named people: the admin's choice in Immich, when it came over.
        for (owner, group), row in persons.items():
            pid = person_ids.get((owner, group))
            if pid and row["faceAssetId"] in face_ids and owner == admin:
                db.execute("UPDATE person SET cover_face_id = ? WHERE id = ? AND "
                           "cover_face_id IS NULL", (face_ids[row["faceAssetId"]], pid))

        # Hand records: every merged face must sit on the person it was merged into
        # (or, for a group renamed in place, still on that group's own person).
        moved, missing, ok = [], 0, 0
        for immich_id, (expected, own) in hand.items():
            fid = face_ids.get(immich_id)
            if fid is None:
                missing += 1
                continue
            if expected is None:
                ok += 1
                continue
            expected = alias.get(name_key(expected), expected)
            row = db.execute("""SELECT p.name, p.immich_ids FROM face f
                                LEFT JOIN person p ON p.id = f.person_id
                                WHERE f.id = ?""", (fid,)).fetchone()
            ids = json.loads(row["immich_ids"] or "[]") if row["immich_ids"] else []
            if name_key(row["name"]) == name_key(expected):
                ok += 1
            elif own and row["name"] and any(i.split(":", 1)[-1] == own for i in ids):
                ok += 1
            else:
                moved.append({"immich_face_id": immich_id, "expected": expected,
                              "now": row["name"] or None})
        report["hand_records"] = {"faces": len(hand), "on_expected_person": ok,
                                  "left_out": missing, "elsewhere": moved[:50],
                                  "elsewhere_count": len(moved)}
        db.execute("INSERT OR REPLACE INTO meta VALUES ('imported_from', ?)", (str(snapshot),))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('imported_at', ?)",
                   (time.strftime("%Y-%m-%dT%H:%M:%S%z"),))
        db.execute("INSERT OR REPLACE INTO meta VALUES ('path_maps', ?)", (json.dumps(path_maps),))
    src.close()

    mismatched = {}
    for name in sorted(set(expected_by_name) | set(imported_by_name)):
        exp, got = expected_by_name.get(name, 0), imported_by_name.get(name, 0)
        report["per_name"][name] = {"immich_admin": exp, "imported": got}
        if exp != got:
            mismatched[name] = {"immich_admin": exp, "imported": got}
    report["per_name_mismatches"] = mismatched
    report["skipped"] = dict(report["skipped"])
    report["stats"] = store.stats()
    if mismatched:
        report["kept_at"] = str(building)
        return report
    _install(building, faces_db)
    return report


EDIT_TABLES = ("face_history", "person_history", "rejection_history", "rejection")


def _refuse_if_edited(conn: sqlite3.Connection, faces_db: Path) -> None:
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    edits = sum(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in EDIT_TABLES if table in have)
    if edits:
        raise RuntimeError(f"{faces_db} holds {edits} name changes made since the import; "
                           "refusing to overwrite them")


def _install(building: Path, faces_db: Path) -> None:
    """Put the freshly built database in place.

    A new file is just renamed in. An existing one may be open by the site, so it is
    not swapped on disk (a writer could land in the orphaned file): its contents are
    replaced in one write transaction, after re-checking under that lock that nobody
    has made an edit since the import started.
    """
    checkpoint = sqlite3.connect(building)
    try:
        checkpoint.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        checkpoint.execute("PRAGMA journal_mode=DELETE")
    finally:
        checkpoint.close()
    if not faces_db.exists():
        building.replace(faces_db)
        return
    FaceStore(faces_db)  # same schema (and migrations) as the new file
    db = sqlite3.connect(faces_db, timeout=60, isolation_level=None)
    try:
        db.execute("ATTACH DATABASE ? AS fresh", (str(building),))
        db.execute("BEGIN IMMEDIATE")
        try:
            _refuse_if_edited(db, faces_db)
            tables = [r[0] for r in db.execute(
                "SELECT name FROM fresh.sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%'")]
            for table in tables:
                cols = ", ".join(f'"{r[1]}"' for r in
                                 db.execute(f'PRAGMA fresh.table_info("{table}")'))
                db.execute(f'DELETE FROM main."{table}"')
                db.execute(f'INSERT INTO main."{table}" ({cols}) '
                           f'SELECT {cols} FROM fresh."{table}"')
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
        db.execute("DETACH DATABASE fresh")
    finally:
        db.close()
    _remove_db(building)


def _remove_db(path: Path) -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(str(path) + suffix).unlink(missing_ok=True)


def run(snapshot: Path, faces_db: Path, records: list[Path] | None, maps: list[str] | None,
        replace: bool, report_file: Path | None, aliases: list[str] | None = None) -> int:
    try:
        report = run_import(snapshot.expanduser(), faces_db, records, maps, replace, aliases)
    except (RuntimeError, ValueError, OSError, sqlite3.Error) as exc:
        print(f"error: {exc}")
        return 1
    out = report_file or faces_db.expanduser().with_suffix(".import-report.json")
    out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    stats = report["stats"]
    print(f"faces.db: {stats['faces']:,} faces on {stats['media']:,} files; "
          f"{stats['faces_named']:,} named, {stats['faces_locked']:,} locked, "
          f"{stats['faces_with_fingerprint']:,} with a fingerprint")
    print(f"people: {stats['people_named']} named, {stats['people_unnamed']:,} unnamed groups")
    print(f"by source: {stats['by_source']}")
    for reason, count in sorted(report["skipped"].items()):
        print(f"left out: {count:,} {reason}")
    hand = report["hand_records"]
    print(f"hand records: {hand['on_expected_person']:,} of {hand['faces']:,} faces on the "
          f"expected person; {hand['elsewhere_count']} elsewhere; "
          f"{hand['left_out']} left out of faces.db (trashed, hidden or another login's copy)")
    if report["per_name_mismatches"]:
        print(f"PER-NAME MISMATCH: {report['per_name_mismatches']}")
        print(f"nothing replaced; the new database is at {report['kept_at']}")
    else:
        print(f"per-name counts match Immich for all {len(report['per_name'])} names")
    print(f"report: {out}")
    return 1 if report["per_name_mismatches"] else 0
