"""``homevideo faces import-tracks``: put tracks and their names into the faces database.

For each video in a ``faces tracks`` folder (skipped when that video already
has tracks):

* one ``track`` row per track (video, shot, person number within the video,
  start/end, counts) and its points in ``track_point`` (time; face box and/or
  body box, 0-1; face quality);
* faces already on the video at a tracked time and place (Immich's, ones
  people drew) get ``face.track_id``; their names are never changed;
* a track with no such face gets one new face row, its clearest moment
  (``kind`` ``face``, or ``body`` for someone never seen facing the camera),
  with the track's fingerprint, ``source`` ``engine``, unlocked, so a person
  can correct it like any other face;
* names from ``faces cluster``: taken (``on-video``, ``group``,
  ``looks-like``, ``same-video``) -> the new faces of that person go on that name; otherwise
  they go on an unnamed look-alike group, one per cross-video cluster, like
  Immich's groups. Suggestions only go in ``track.suggest``.

The database is copied first (``<db>.pre-tracks-<time>``, SQLite backup API).
Every change is one history batch, listed in ``--record``; ``--undo RECORD``
removes the run's tracks and the faces it added, except faces a person has
named since (those are kept, just unlinked).
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path

import numpy as np

from .labels import AmbiguousName
from .store import FaceStore, pack

LINK_IOU = 0.3


def _iou(a, b) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def backup(db_path: Path) -> Path:
    db_path = Path(db_path).expanduser()
    dest = db_path.with_name(f"{db_path.name}.pre-tracks-{time.strftime('%Y%m%d-%H%M%S')}")
    src = sqlite3.connect(str(db_path))
    dst = sqlite3.connect(str(dest))
    with dst:
        src.backup(dst)
    src.close()
    dst.close()
    return dest


def run(tracks_dir: Path, names_file: Path | None, db_path: Path, record: Path,
        dry_run: bool = False, user: str = "engine",
        video_map: dict[str, str] | None = None) -> int:
    tracks_dir = Path(tracks_dir).expanduser()
    names = json.loads(Path(names_file).read_text())["names"] if names_file else {}
    tv = np.load(tracks_dir / "track-vectors.npz") if (tracks_dir / "track-vectors.npz").exists() \
        else None
    track_vec = {str(k): v for k, v in zip(tv["keys"], tv["vec"])} if tv is not None else {}
    results = {f.name[:-len(".tracks.json")]: json.loads(f.read_text())
               for f in sorted(tracks_dir.glob("*.tracks.json")) if not f.name.startswith(".")}
    for res in results.values():  # where the database knows a video by another path
        for old, new in (video_map or {}).items():
            if res["video"].startswith(old):
                res["video"] = new + res["video"][len(old):]
    store = FaceStore(db_path)
    saved = None if dry_run else backup(db_path)
    batch = uuid.uuid4().hex
    rec = {"batch": batch, "backup": str(saved) if saved else None, "dry_run": dry_run,
           "tracks": [], "faces_added": [], "faces_linked": [], "groups": {}, "skipped": []}
    now = time.time()
    with store.connect(write=True) as db:
        groups: dict[int, int] = {}
        for key, res in results.items():
            media = store.media_id(db, res["video"], kind="video", create=False)
            if media is not None and db.execute("SELECT 1 FROM track WHERE media_id = ? LIMIT 1",
                                                (media,)).fetchone():
                rec["skipped"].append(key)
                continue
            if media is None:
                media = store.media_id(db, res["video"], kind="video", library="family-scenes")
            existing = [dict(r) for r in db.execute(
                """SELECT id, frame_ms, x1, y1, x2, y2, person_id, track_id FROM face
                   WHERE media_id = ? AND deleted_at IS NULL AND frame_ms IS NOT NULL""",
                (media,))]
            for tr in res["tracks"]:
                info = names.get(f"{key}#{tr['person']}", {})
                tid = db.execute(
                    """INSERT INTO track (media_id, scan_key, video_person, shot, start_ms, end_ms,
                       face_frames, body_frames, quality, suggest, suggest_score, run, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (media, key, tr["person"], tr["shot"], int(tr["start"] * 1000),
                     int(tr["end"] * 1000), tr["faces"], tr["body_only"], tr["quality"],
                     info.get("name") if info.get("how") == "suggest" else None,
                     info.get("score") if info.get("how") == "suggest" else None,
                     batch, now)).lastrowid
                rec["tracks"].append(tid)
                db.executemany(
                    """INSERT INTO track_point (track_id, t_ms, fx1, fy1, fx2, fy2,
                       bx1, by1, bx2, by2, q) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    [(tid, int(p["t"] * 1000), *(p.get("face") or [None] * 4),
                      *(p.get("body") or [None] * 4), p.get("q")) for p in tr["points"]])
                linked = []
                for f in existing:
                    if f["track_id"] is not None:
                        continue
                    for p in tr["points"]:
                        if "face" in p and abs(p["t"] * 1000 - f["frame_ms"]) <= 600 and \
                                _iou(p["face"], (f["x1"], f["y1"], f["x2"], f["y2"])) >= LINK_IOU:
                            f["track_id"] = tid
                            linked.append(f["id"])
                            break
                for fid in linked:
                    db.execute("UPDATE face SET track_id = ? WHERE id = ?", (tid, fid))
                rec["faces_linked"] += linked
                if linked:
                    continue
                rep = tr["rep"]
                person = None
                how = info.get("how")
                if info.get("name") and how in ("on-video", "group", "looks-like", "same-video"):
                    try:
                        person = store.person_id(db, info["name"], user)
                    except AmbiguousName:  # several people of that name: nobody's guess
                        rec.setdefault("ambiguous", []).append(info["name"])
                elif "group" in info:
                    g = int(info["group"])
                    if g not in groups:
                        groups[g] = db.execute(
                            "INSERT INTO person (name, name_key, created_at, created_by) "
                            "VALUES ('', '', ?, ?)", (now, user)).lastrowid
                    person = groups[g]
                vec = track_vec.get(f"{key}#{tr['id']}") if rep["kind"] == "face" else None
                x1, y1, x2, y2 = rep["box"]
                fid = db.execute(
                    """INSERT INTO face (media_id, frame_ms, x1, y1, x2, y2, score, embedding,
                       model, person_id, source, locked, assigned_by, assigned_at, drawn,
                       track_id, kind)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'engine', 0, ?, ?, 0, ?, ?)""",
                    (media, int(rep["t"] * 1000), x1, y1, x2, y2, rep.get("quality"),
                     pack(vec) if vec is not None else None,
                     "buffalo_l-track" if vec is not None else None, person, user, now, tid,
                     rep["kind"])).lastrowid
                db.execute(
                    """INSERT INTO face_history (batch, face_id, old_person_id, new_person_id,
                       old_source, new_source, old_locked, new_locked, username, reason,
                       created_at) VALUES (?, ?, NULL, ?, NULL, 'engine', NULL, 0, ?, ?, ?)""",
                    (batch, fid, person, user, f"track {how or 'unnamed'}", now))
                rec["faces_added"].append(fid)
        rec["groups"] = {str(k): v for k, v in groups.items()}
        if dry_run:
            db.rollback()
    Path(record).expanduser().write_text(json.dumps(rec, indent=1))
    print(json.dumps({"batch": batch, "dry_run": dry_run, "backup": rec["backup"],
                      "videos": len(results) - len(rec["skipped"]), "skipped": len(rec["skipped"]),
                      "tracks": len(rec["tracks"]), "faces_added": len(rec["faces_added"]),
                      "faces_linked": len(rec["faces_linked"]), "new_groups": len(groups)}))
    return 0


def _named_now(db, person_id: int) -> bool:
    """Whether this person, or whoever it was merged into, has a name now."""
    seen = set()
    while person_id is not None and person_id not in seen:
        seen.add(person_id)
        row = db.execute("SELECT name, merged_into FROM person WHERE id = ?",
                         (person_id,)).fetchone()
        if row is None:
            return False
        if row["name"]:
            return True
        person_id = row["merged_into"]
    return False


def undo(db_path: Path, record: Path) -> int:
    rec = json.loads(Path(record).expanduser().read_text())
    store = FaceStore(db_path)
    backup(db_path)
    kept = removed = 0
    with store.connect(write=True) as db:
        # Only rows this run still owns: ids freed by an earlier undo may since have
        # been reused by another import.
        owned = [r[0] for r in db.execute("SELECT id FROM track WHERE run = ?", (rec["batch"],))]
        own_set = set(owned)
        groups = set(rec.get("groups", {}).values())
        for fid in rec["faces_added"]:
            row = db.execute("SELECT source, locked, track_id, person_id FROM face WHERE id = ?",
                             (fid,)).fetchone()
            if row is None or row["track_id"] not in own_set:
                continue
            touched = db.execute(
                "SELECT 1 FROM face_history WHERE face_id = ? AND batch <> ? AND undone_at IS NULL",
                (fid, rec["batch"])).fetchone()
            # A group this run made unnamed may since have been named (renamed or merged
            # into someone): its faces are a person's work now, not the engine's.
            if not touched and row["person_id"] in groups and _named_now(db, row["person_id"]):
                touched = True
            if touched or row["locked"]:
                db.execute("UPDATE face SET track_id = NULL WHERE id = ?", (fid,))
                kept += 1
            else:
                db.execute("DELETE FROM rejection WHERE face_id = ?", (fid,))
                db.execute("DELETE FROM face_history WHERE face_id = ?", (fid,))
                db.execute("DELETE FROM face WHERE id = ?", (fid,))
                removed += 1
        if owned:
            marks = ",".join("?" * len(owned))
            db.execute(f"UPDATE face SET track_id = NULL WHERE track_id IN ({marks})", owned)
            db.execute(f"DELETE FROM track_point WHERE track_id IN ({marks})", owned)
            db.execute(f"DELETE FROM track WHERE id IN ({marks})", owned)
        for pid in rec.get("groups", {}).values():
            if db.execute("SELECT 1 FROM face WHERE person_id = ? LIMIT 1", (pid,)).fetchone():
                continue
            # Someone's later edit (a merge, a rename) still points at this group: keep
            # it as an empty row so undoing that edit can put the faces back.
            if db.execute(
                    """SELECT 1 FROM face_history WHERE batch <> ?
                       AND (old_person_id = ? OR new_person_id = ?) LIMIT 1""",
                    (rec["batch"], pid, pid)).fetchone() or db.execute(
                    """SELECT 1 FROM person_history
                       WHERE person_id = ? OR old_merged_into = ? OR new_merged_into = ?
                       LIMIT 1""", (pid, pid, pid)).fetchone():
                continue
            db.execute("DELETE FROM person WHERE id = ? AND name = '' AND merged_into IS NULL",
                       (pid,))
    print(json.dumps({"faces_removed": removed, "faces_kept": kept,
                      "tracks_removed": len(owned)}))
    return 0
