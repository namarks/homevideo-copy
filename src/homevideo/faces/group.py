"""``homevideo faces group``: put faces nobody has placed into look-alike groups.

A faces database that did not start from Immich has no groups: ``faces add-photos``
finds faces and names those that look like someone already known, but on a new
database nobody is known yet, so every face stays on its own. This step does what
Immich's clustering did, so the site's People page can ask "Who is this?" once per
person instead of once per face:

1. Faces still without a person (not deleted, not locked, with a fingerprint, and not on
   what somebody added as their own: ``store.nobodys``) are
   first matched to the people already there, the way ``add-photos`` names a face:
   at least ``min_faces`` of the 20 nearest placed faces of one person within cosine
   ``min_cos``, more than any other person. A named match is an unlocked ``engine``
   guess; a match to an unnamed group joins it (``detected``).
2. The rest are clustered (average linkage on cosine distance, cut at ``min_cos``),
   ``chunk`` faces at a time so memory stays small (each face is clustered once, in
   one chunk; a chunk that makes no group does not stop the run); two faces on one
   picture never share a group. Each cluster of at least ``min_faces`` faces becomes a new unnamed
   person (``name`` ''), and the faces left over are matched against the new groups
   before the next chunk is clustered.

Everything is one ``face_history`` batch (reason "group"), written to ``--record``
before anything is committed. ``--undo`` puts back every face nobody has changed
since (faces in a group someone has named or set aside since stay) and removes the groups it
made once they are empty and nothing else points at them. A person merged away
while the run planned is replaced by whom they were merged into. Running it again
only looks at faces still without a person.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections import Counter
from pathlib import Path

from .store import nobodys

USER = "engine"
CHUNK = 6000


def _save(record: Path, data: dict) -> None:
    """Write the record whole or not at all: it is a run's only way back."""
    part = record.with_name(record.name + ".part")
    with open(part, "w") as fh:
        fh.write(json.dumps(data, indent=1))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(part, record)


def _unplaced(store) -> list[tuple[int, int, bytes]]:
    with store.connect() as db:
        return [(r[0], r[1], r[2]) for r in db.execute(
            f"""SELECT f.id, f.media_id, f.embedding FROM face f
               WHERE f.person_id IS NULL AND f.deleted_at IS NULL AND f.locked = 0
                 AND f.embedding IS NOT NULL AND length(f.embedding) = 2048
                 AND COALESCE(f.kind, 'face') = 'face' {nobodys(db)}
               ORDER BY f.id""")]


def plan(store, min_cos: float = 0.5, min_faces: int = 3, chunk: int = CHUNK,
         log=print) -> dict:
    """What a run would do, without writing: {"existing": {face: person},
    "groups": [[face, ...], ...]}."""
    import numpy as np

    from .cluster import cluster
    from .new_photos import Matcher

    rows = _unplaced(store)
    ids = np.array([r[0] for r in rows], dtype=np.int64)
    media = np.array([r[1] for r in rows], dtype=np.int64)
    vecs = (np.vstack([np.frombuffer(r[2], dtype=np.float32) for r in rows])
            if rows else np.zeros((0, 512), dtype=np.float32))
    vecs = vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12)
    out = {"existing": {}, "groups": []}
    left = np.ones(len(ids), dtype=bool)

    # 1. people already there (never twice on one picture)
    known = Matcher(store, min_cos=min_cos, min_faces=min_faces)
    with store.connect() as db:
        on_media = {(r[0], r[1]) for r in db.execute(
            """SELECT media_id, person_id FROM face
               WHERE person_id IS NOT NULL AND deleted_at IS NULL""")}
    if len(known.people):
        for i in range(len(ids)):
            person, _ = known.match(vecs[i])
            if person is not None and (int(media[i]), person) not in on_media:
                on_media.add((int(media[i]), person))
                out["existing"][int(ids[i])] = person
                left[i] = False
    log(json.dumps({"event": "matched to people already there",
                    "faces": len(out["existing"]), "left": int(left.sum())}))

    # 2. new groups, a chunk at a time; each new group is then a person to match
    pool_vecs, pool_group, group_media = [], [], []
    todo = np.flatnonzero(left)  # each face is clustered in one chunk, in order
    for start in range(0, len(todo), chunk):
        idx = todo[start:start + chunk]
        idx = idx[left[idx]]  # (some may have joined a group already)
        if not len(idx):
            continue
        labels = cluster(vecs[idx], threshold=min_cos, videos=media[idx])
        made = 0
        for label, n in Counter(labels.tolist()).items():
            if n < min_faces:
                continue
            members = idx[labels == label]
            g = len(out["groups"])
            out["groups"].append([int(x) for x in ids[members]])
            left[members] = False
            pool_vecs.append(vecs[members])
            pool_group += [g] * len(members)
            group_media.append(set(media[members].tolist()))
            made += 1
        # faces not grouped yet (this chunk's and earlier ones') may join a group made now
        if made:
            pool = np.vstack(pool_vecs)
            groups = np.array(pool_group)
            for i in np.flatnonzero(left):
                g = _vote(pool, groups, vecs[i], min_cos, min_faces)
                if g is not None and int(media[i]) not in group_media[g]:
                    out["groups"][g].append(int(ids[i]))
                    group_media[g].add(int(media[i]))
                    left[i] = False
        log(json.dumps({"event": "chunk", "looked_at": len(idx), "new_groups": made,
                        "left": int(left.sum())}))
    out["single"] = int(left.sum())
    return out


def _vote(pool, groups, v, min_cos: float, min_faces: int, k: int = 20):
    """The group most of the ``k`` nearest pooled faces (cosine >= min_cos) are in,
    if at least ``min_faces`` and more than any other group; else None."""
    import numpy as np

    sims = pool @ v
    k = min(k, len(sims))
    top = np.argpartition(-sims, k - 1)[:k]
    votes = Counter(int(groups[i]) for i in top if sims[i] >= min_cos)
    if not votes:
        return None
    (g, n), *rest = votes.most_common(2) + [(None, 0)]
    if n >= min_faces and n > (rest[0][1] if rest else 0):
        return g
    return None


def run(db_path: Path, record: Path, *, min_cos: float = 0.5, min_faces: int = 3,
        chunk: int = CHUNK, dry_run: bool = False, log=print) -> int:
    from .store import FaceStore

    record = Path(record).expanduser()
    if record.exists():  # a real run's record is its only way back
        old = json.loads(record.read_text() or "{}")
        if not old.get("dry_run"):
            raise SystemExit(f"{record} already holds a run (needed for its --undo): "
                             "give each run its own record")
    store = FaceStore(db_path)
    result = plan(store, min_cos=min_cos, min_faces=min_faces, chunk=chunk, log=log)
    report = {"db": str(Path(db_path).expanduser().resolve()), "batch": None,
              "dry_run": dry_run, "min_cos": min_cos, "min_faces": min_faces,
              "existing": len(result["existing"]),
              "groups": [len(g) for g in result["groups"]], "single": result["single"],
              "group_ids": []}
    if dry_run:
        _save(record, report)
        log(json.dumps({"event": "dry run", "to_people_already_there": report["existing"],
                        "new_groups": len(result["groups"]),
                        "faces_in_new_groups": sum(report["groups"]),
                        "left_single": result["single"]}))
        return 0
    batch = uuid.uuid4().hex
    report["batch"] = batch
    _save(record, report)  # the batch is on disk first
    now = time.time()
    with store.connect(write=True) as db:

        def place(face_id: int, person: int) -> bool:
            person = FaceStore._survivor(db, person)  # merged meanwhile: the survivor
            named = db.execute("SELECT name FROM person WHERE id = ?", (person,)).fetchone()
            source = "engine" if named and named["name"] else "detected"
            row = db.execute("""SELECT person_id, source, locked, media_id FROM face
                                WHERE id = ? AND deleted_at IS NULL""", (face_id,)).fetchone()
            if row is None or row["person_id"] is not None or row["locked"]:
                return False  # placed meanwhile (someone on the site)
            if db.execute("""SELECT 1 FROM face WHERE media_id = ? AND person_id = ?
                             AND id <> ? AND deleted_at IS NULL LIMIT 1""",
                          (row["media_id"], person, face_id)).fetchone():
                return False  # that person is on this picture already
            db.execute("""UPDATE face SET person_id = ?, source = ?, assigned_by = ?,
                          assigned_at = ? WHERE id = ?""", (person, source, USER, now, face_id))
            db.execute("""INSERT INTO face_history (batch, face_id, old_person_id,
                              new_person_id, old_source, new_source, old_locked, new_locked,
                              username, reason, created_at)
                          VALUES (?, ?, NULL, ?, ?, ?, 0, 0, ?, 'group', ?)""",
                       (batch, face_id, person, row["source"], source, USER, now))
            return True

        for face_id, person in result["existing"].items():
            place(face_id, person)
        for members in result["groups"]:
            pid = db.execute("INSERT INTO person (name, name_key, created_at, created_by) "
                             "VALUES ('', '', ?, ?)", (now, USER)).lastrowid
            report["group_ids"].append(pid)
            for face_id in members:
                place(face_id, pid)
    report["finished"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save(record, report)
    log(json.dumps({"event": "done", "batch": batch,
                    "to_people_already_there": report["existing"],
                    "new_groups": len(report["group_ids"]),
                    "faces_in_new_groups": sum(report["groups"]),
                    "left_single": result["single"]}))
    return 0


def _decided_since(db, person_id: int, since: float) -> bool:
    """Whether anyone renamed, hid or merged this person (or whom it was merged
    into) after ``since``."""
    seen = set()
    while person_id is not None and person_id not in seen:
        seen.add(person_id)
        if db.execute("""SELECT 1 FROM person_history WHERE person_id = ?
                         AND created_at >= ? AND undone_at IS NULL LIMIT 1""",
                      (person_id, since)).fetchone():
            return True
        row = db.execute("SELECT merged_into FROM person WHERE id = ?",
                         (person_id,)).fetchone()
        person_id = row["merged_into"] if row else None
    return False


def undo(db_path: Path, record: Path, log=print) -> int:
    from .store import FaceStore
    from .track_import import _named_now

    record = Path(record).expanduser()
    rec = json.loads(record.read_text())
    if rec.get("dry_run") or not rec.get("batch"):
        raise SystemExit("that record is a dry run: nothing to undo")
    if rec.get("undone_at"):
        raise SystemExit("that run was undone already")
    if rec["db"] != str(Path(db_path).expanduser().resolve()):
        raise SystemExit(f"that record belongs to {rec['db']}")
    store = FaceStore(db_path)
    batch, put_back, kept, removed = rec["batch"], 0, 0, 0
    with store.connect(write=True) as db:
        for row in db.execute("""SELECT * FROM face_history WHERE batch = ?
                                 AND undone_at IS NULL ORDER BY id DESC""", (batch,)).fetchall():
            later = db.execute("""SELECT 1 FROM face_history WHERE face_id = ? AND id > ?
                                  AND undone_at IS NULL""", (row["face_id"], row["id"])).fetchone()
            # A group nobody had named may since have been named, merged into someone
            # or set aside as not family: its faces are a person's decision now.
            if later or (row["new_source"] == "detected"
                         and (_named_now(db, row["new_person_id"])
                              or _decided_since(db, row["new_person_id"],
                                                row["created_at"]))):
                kept += 1  # someone changed it since: theirs now
                continue
            db.execute("""UPDATE face SET person_id = NULL, source = ? WHERE id = ?
                          AND person_id IS ?""",
                       (row["old_source"] or "detected", row["face_id"], row["new_person_id"]))
            db.execute("UPDATE face_history SET undone_at = ? WHERE id = ?",
                       (time.time(), row["id"]))
            put_back += 1
        for pid in rec.get("group_ids", []):
            if db.execute("SELECT 1 FROM face WHERE person_id = ? LIMIT 1", (pid,)).fetchone():
                continue
            if db.execute("""SELECT 1 FROM face_history WHERE batch <> ?
                             AND (old_person_id = ? OR new_person_id = ?) LIMIT 1""",
                          (batch, pid, pid)).fetchone() or db.execute(
                    """SELECT 1 FROM person_history
                       WHERE person_id = ? OR old_merged_into = ? OR new_merged_into = ?
                       LIMIT 1""", (pid, pid, pid)).fetchone():
                continue
            removed += db.execute("DELETE FROM person WHERE id = ? AND name = '' "
                                  "AND merged_into IS NULL", (pid,)).rowcount
    rec["undone_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save(record, rec)
    log(json.dumps({"faces_put_back": put_back, "faces_kept": kept, "groups_removed": removed}))
    return 0
