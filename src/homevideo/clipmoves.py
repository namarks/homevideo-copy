"""Move a clip to the neighbouring event: ``homevideo move-clips OUT --moves FILE``.

Someone watching a video on the family site can say its first clip belongs to
the video before, or its last clip to the video after (the site keeps these as
"clip moves"; ``python -m homevideo.site export-clip-moves`` writes them out).
This step makes them real, before the scene videos are joined again:

1. the tape's ``events.json`` gets the new edges (one event's ``last_clip``
   and its neighbour's ``first_clip``), and ``homevideo events`` folds it into
   ``clips.json`` again;
2. with ``--faces``, faces (and face tracks) found on the two scene videos are
   moved with their clip: a face in the moved clip goes to the other video, at
   its new time, and the faces after it in the shrunken video move up.

Then ``homevideo scenes`` joins the two changed videos again (it redoes only
scenes whose clips changed). Only an edge clip moves and only next door, so no
event (and no scene number) appears or disappears.

A reviewed date estimate (``homevideo estimates``) stays with its scene: its
remembered clip range is updated too.

Everything changed is written to a record (``--record``, JSON) so ``--undo
RECORD`` can put the events and faces back (run ``homevideo scenes`` after).
A move that no longer fits (the clip is already there, or the edges changed)
is skipped and reported, never forced.

The same file of moves can hold changes that are no whole clip: a video that starts or ends
somewhere else, or becomes two (``recut``). They are made here too, after the clip moves,
with the same record, faces and undo.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from .events import scene_numbers
from .recut import Refused, cut_halves, face_rules, is_recut
from .recut import plan as plan_recut


def _number(event: dict, index: int) -> int:
    """An event's scene number, the way ``homevideo events`` numbers it."""
    return event.get("scene", index + 1)


def _tape_dirs(out_root: Path) -> dict[str, Path]:
    dirs = {}
    for manifest in sorted(Path(out_root).glob("*/clips.json")):
        try:
            source = json.loads(manifest.read_text()).get("source") or {}
        except (OSError, ValueError):
            continue
        dirs[Path(source.get("file") or manifest.parent.name).stem] = manifest.parent
        dirs.setdefault(manifest.parent.name, manifest.parent)
    return dirs


def _duration(path: Path | None) -> float | None:
    if path is None or not Path(path).exists() or not shutil.which("ffprobe"):
        return None
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration",
                              "-of", "csv=p=0", str(path)], capture_output=True, text=True,
                             timeout=60, stdin=subprocess.DEVNULL).stdout.strip()
        return float(out)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def _scene_videos(tape_dir: Path, media_root: Path | None) -> dict[int, dict]:
    """scene number -> {"video": path, "length": seconds} from clips.json, the way
    the family site finds them (so the paths match the faces database)."""
    from .site.library import Library

    lib = Library(tape_dir.parent, media_root)
    manifest = json.loads((tape_dir / "clips.json").read_text())
    out = {}
    for scene in lib._tape_scenes(tape_dir, manifest):
        video = scene.get("_video")
        length = _duration(video)
        out[scene["scene"]] = {"video": str(video) if video else None,
                               "length": length if length is not None else scene["duration"]}
    return out


def _clip_length(tape_dir: Path, clip: int) -> float:
    """How long the clip runs inside its scene video: all of it, or the part
    ``keep`` says to use when a stray fragment is left out (see ``trim``)."""
    from .site.library import used_part

    clips = json.loads((tape_dir / "clips.json").read_text())["clips"]
    start, stop = used_part(clips[clip - 1])
    return stop - start


def plan_move(doc: dict, move: dict) -> tuple[str, tuple[int, int] | None]:
    """("ok" | "done" | reason, (index of the event losing the clip, index of the
    one gaining it)) for one move against a tape's events.json."""
    events = doc["events"]
    by_number = {n: i for i, n in enumerate(scene_numbers(events))}
    clip = int(move["clip"])
    src, dst = by_number.get(int(move["from_scene"])), by_number.get(int(move["to_scene"]))
    if src is None or dst is None:
        return "one of the two events is gone", None
    a, b = events[src], events[dst]
    if b["first_clip"] <= clip <= b["last_clip"]:
        return "done", None
    if not a["first_clip"] <= clip <= a["last_clip"]:
        return "the clip is no longer in that event", None
    if a["first_clip"] == a["last_clip"]:
        return "it is that event's only clip", None
    if dst == src - 1 and clip == a["first_clip"] and b["last_clip"] == clip - 1:
        return "ok", (src, dst)
    if dst == src + 1 and clip == a["last_clip"] and b["first_clip"] == clip + 1:
        return "ok", (src, dst)
    return "the clip is not at the edge next to that event any more", None


def _shift_faces(db, record: list, src_video: str | None, dst_video: str | None,
                 to: str, clip_ms: int, src_ms: int, dst_ms: int) -> None:
    """Move the faces and tracks of one clip from the video losing it to the one
    gaining it, and close the gap it leaves. Times in milliseconds."""
    def media(path):
        if not path:
            return None
        row = db.execute("SELECT id FROM media WHERE path = ?", (path,)).fetchone()
        return row[0] if row else None

    src, dst = media(src_video), media(dst_video)
    if src is None and dst is None:
        return
    if dst is None and dst_video:
        dst = db.execute("INSERT INTO media (path, kind) VALUES (?, 'video')",
                         (dst_video,)).lastrowid
        record.append({"media_created": dst})
    # (media, start, end) -> (new media, shift) for the parts that change
    if to == "prev":  # the first clip_ms of src go to the end of dst
        rules = [(src, 0, clip_ms, dst, dst_ms), (src, clip_ms, None, src, -clip_ms)]
    else:  # the last clip_ms of src go to the start of dst
        cut = src_ms - clip_ms
        rules = [(src, cut, None, dst, -cut), (dst, 0, None, dst, clip_ms)]
    # A track running across the boundary is split there first, so each part
    # (with its points and the faces linked to it) goes with its own footage.
    boundary = clip_ms if to == "prev" else src_ms - clip_ms
    if src is not None:
        _split_tracks(db, record, src, boundary)
    _apply_rules(db, record, rules)


def _apply_rules(db, record: list, rules: list[tuple]) -> None:
    """Move faces and tracks: (media, from ms, to ms or None, new media, shift) each."""
    # Gather every change first, then write: a face moved into a
    # video must not be shifted again by that video's own rule.
    face_changes, track_changes = [], []
    for media_id, start, end, new_media, shift in rules:
        if media_id is None or new_media is None:
            continue
        rows = db.execute("SELECT id, frame_ms FROM face WHERE media_id = ? AND frame_ms IS NOT NULL"
                          " AND frame_ms >= ?" + (" AND frame_ms < ?" if end is not None else ""),
                          (media_id, start, end) if end is not None else (media_id, start)).fetchall()
        face_changes += [(r[0], media_id, r[1], new_media, max(0, r[1] + shift)) for r in rows]
        rows = db.execute("SELECT id, start_ms, end_ms FROM track WHERE media_id = ? AND start_ms >= ?"
                          + (" AND start_ms < ?" if end is not None else ""),
                          (media_id, start, end) if end is not None else (media_id, start)).fetchall()
        track_changes += [(r[0], media_id, r[1], r[2], new_media, shift) for r in rows]
    for fid, old_media, old_ms, new_media, new_ms in face_changes:
        db.execute("UPDATE face SET media_id = ?, frame_ms = ? WHERE id = ?", (new_media, new_ms, fid))
        record.append({"face": fid, "old": [old_media, old_ms], "new": [new_media, new_ms]})
    for tid, old_media, start_ms, end_ms, new_media, shift in track_changes:
        db.execute("UPDATE track SET media_id = ?, start_ms = ?, end_ms = ? WHERE id = ?",
                   (new_media, max(0, start_ms + shift), max(0, end_ms + shift), tid))
        points = db.execute("SELECT rowid, t_ms FROM track_point WHERE track_id = ?",
                            (tid,)).fetchall()
        db.execute("UPDATE track_point SET t_ms = MAX(0, t_ms + ?) WHERE track_id = ?", (shift, tid))
        record.append({"track": tid, "old": [old_media, start_ms, end_ms],
                       "new": [new_media, shift]})
        record.append({"points": [list(p) for p in points], "track_of": tid})


def _recut_faces(db, record: list, rules: list[tuple], videos: dict[int, str | None]) -> None:
    """The same for a video cut somewhere else (``recut.face_rules``; ``videos``: scene
    number -> its file). A new video gets a media row like the one it was part of."""
    ids: dict[int, int | None] = {}
    for scene, path in videos.items():
        row = db.execute("SELECT id FROM media WHERE path = ?", (path,)).fetchone() if path else None
        ids[scene] = row[0] if row else None
    for scene, start, end, new, _ in rules:
        if ids.get(scene) is None or not videos.get(new):
            continue
        if ids.get(new) is None:
            like = [c[1] for c in db.execute("PRAGMA table_info(media)")
                    if c[1] in ("kind", "library", "width", "height", "hidden")]
            cols = ", ".join(like)
            ids[new] = db.execute(f"INSERT INTO media (path, {cols}) SELECT ?, {cols} FROM media"
                                  " WHERE id = ?", (videos[new], ids[scene])).lastrowid
            record.append({"media_created": ids[new]})
        for boundary in (start, end):
            if boundary:
                _split_tracks(db, record, ids[scene], boundary)
    _apply_rules(db, record, [(ids.get(scene), start, end, ids.get(new), shift)
                              for scene, start, end, new, shift in rules])


def _split_tracks(db, record: list, media_id: int, boundary: int) -> None:
    """Cut each track of ``media_id`` that has points on both sides of
    ``boundary`` (ms) in two: points and linked faces from the boundary on go
    to a new track, a copy of the old one. Recorded as {"split": ...}."""
    columns = [r[1] for r in db.execute("PRAGMA table_info(track)") if r[1] != "id"]
    face_cols = {r[1] for r in db.execute("PRAGMA table_info(face)")}
    rows = db.execute("SELECT id, start_ms, end_ms FROM track WHERE media_id = ? AND start_ms < ?"
                      " AND end_ms >= ?", (media_id, boundary, boundary)).fetchall()
    for tid, start_ms, end_ms in rows:
        before = db.execute("SELECT MAX(t_ms) FROM track_point WHERE track_id = ? AND t_ms < ?",
                            (tid, boundary)).fetchone()[0]
        after = db.execute("SELECT MIN(t_ms), MAX(t_ms) FROM track_point WHERE track_id = ?"
                           " AND t_ms >= ?", (tid, boundary)).fetchone()
        if before is None or after[0] is None:
            continue  # all its points on one side: it moves by its start as a whole
        counts = (db.execute("SELECT face_frames, body_frames FROM track WHERE id = ?",
                             (tid,)).fetchone() if "face_frames" in columns else None)
        cols = ", ".join(columns)
        new = db.execute(f"INSERT INTO track ({cols}) SELECT {cols} FROM track WHERE id = ?",
                         (tid,)).lastrowid
        db.execute("UPDATE track_point SET track_id = ? WHERE track_id = ? AND t_ms >= ?",
                   (new, tid, boundary))
        faces = []
        if "track_id" in face_cols:
            faces = [r[0] for r in db.execute(
                "SELECT id FROM face WHERE track_id = ? AND frame_ms >= ?", (tid, boundary))]
            db.executemany("UPDATE face SET track_id = ? WHERE id = ?", [(new, f) for f in faces])
        db.execute("UPDATE track SET end_ms = ? WHERE id = ?", (before, tid))
        db.execute("UPDATE track SET start_ms = ?, end_ms = ? WHERE id = ?", (after[0], after[1], new))
        for t in (tid, new):
            if "face_frames" in columns and "body_frames" in columns:
                db.execute("""UPDATE track SET
                    face_frames = (SELECT COUNT(*) FROM track_point WHERE track_id = ? AND fx1 IS NOT NULL),
                    body_frames = (SELECT COUNT(*) FROM track_point WHERE track_id = ? AND fx1 IS NULL
                                   AND bx1 IS NOT NULL) WHERE id = ?""", (t, t, t))
        record.append({"split": tid, "new_track": new, "boundary": boundary,
                       "old_span": [start_ms, end_ms], "faces": faces,
                       "old_counts": list(counts) if counts else None})


def _unsplit(db, change: dict) -> None:
    tid, new = change["split"], change["new_track"]
    db.execute("UPDATE track_point SET track_id = ? WHERE track_id = ?", (tid, new))
    db.executemany("UPDATE face SET track_id = ? WHERE id = ?", [(tid, f) for f in change["faces"]])
    db.execute("DELETE FROM track WHERE id = ?", (new,))
    start_ms, end_ms = change["old_span"]
    db.execute("UPDATE track SET start_ms = ?, end_ms = ? WHERE id = ?", (start_ms, end_ms, tid))
    if change.get("old_counts"):
        db.execute("UPDATE track SET face_frames = ?, body_frames = ? WHERE id = ?",
                   (*change["old_counts"], tid))


def apply_moves(out_root: Path, moves: list[dict], faces_db: Path | None = None,
                media_root: Path | None = None, dry_run: bool = False,
                record_path: Path | None = None) -> dict:
    """Make the moves. Returns the record ({"moves": [...], "skipped": [...]}),
    also written to ``record_path`` after every move, so a run that stops half
    way can still be undone."""
    from .events import apply_events

    dirs = _tape_dirs(out_root)
    record = {"made_at": time.time(), "moves": [], "skipped": [], "dry_run": dry_run,
              "faces_db": str(Path(faces_db).resolve()) if faces_db else None}
    if record_path and not dry_run and Path(record_path).exists():
        # Running the same batch again (or finishing one that stopped): keep the
        # moves already recorded, or undo would lose them.
        old = json.loads(Path(record_path).read_text() or "{}")
        if old.get("undone_at"):
            raise ValueError(f"{record_path} was undone; give a new --record file")
        if old.get("dry_run"):
            raise ValueError(f"{record_path} is a dry-run record; give a new --record file")
        if old.get("moves") and old.get("faces_db") != record["faces_db"]:
            raise ValueError(f"{record_path} was made with faces database "
                             f"{old.get('faces_db')}; give the same --faces or a new --record")
        record["made_at"] = old.get("made_at", record["made_at"])
        record["moves"] = list(old.get("moves") or [])
        record["lengths"] = dict(old.get("lengths") or {})
        record["earlier"] = len(record["moves"])
        record["runs"] = list(old.get("runs") or [old.get("made_at")]) + [time.time()]
    # Video lengths (ms) as they will be once joined again: two moves (in one run,
    # or a run that picks up a record) can touch the same video, and the files
    # are only joined afterwards. The record keeps them with the file each was
    # measured on; a file joined again since then is measured afresh.
    record.setdefault("lengths", {})
    lengths: dict[str, int] = {
        video: kept["ms"] for video, kept in record["lengths"].items()
        if kept.get("file") and kept["file"] == _file_id(video)}

    def save():
        if record_path and not dry_run:
            tmp = Path(str(record_path) + ".part")
            tmp.write_text(json.dumps(record, indent=2) + "\n")
            tmp.replace(record_path)
    if record_path and not dry_run:
        # The record is what makes this undoable: make sure it can be written
        # before anything changes (a missing folder, no permission…).
        save()
    previews: dict[Path, dict] = {}
    manifests: dict[Path, dict] = {}  # (a dry run's, as ``previews``)

    def recut(move: dict, tape_dir: Path) -> None:
        """One change that is no whole clip (``recut``)."""
        path = tape_dir / "events.json"
        doc = previews[path] if dry_run and path in previews else json.loads(path.read_text())
        manifest = manifests[path] if dry_run and path in manifests else json.loads(
            (tape_dir / "clips.json").read_text())
        status, planned = plan_recut(doc, manifest, move)
        if status == "ok" and not dry_run:
            try:
                cut_halves(tape_dir, planned)
            except Refused as why:
                status = str(why)
        if status != "ok":
            record["skipped"].append({**move, "why": status})
            return
        new_doc, new_manifest = planned["doc"], planned["manifest"]
        entry = {**move, "events_json": str(path), "faces": [],
                 "before": {"events": doc["events"], "clips": manifest["clips"],
                            "reviewed_dates": manifest.get("reviewed_dates"),
                            "replaced_clip_files": manifest.get("replaced_clip_files")},
                 "after": {"events": new_doc["events"],
                           "reviewed_dates": new_manifest.get("reviewed_dates"),
                           "files": [c["file"] for c in new_manifest["clips"]]}}
        previews[path], manifests[path] = new_doc, new_manifest
        if dry_run:
            record["moves"].append(entry)
            return
        if faces_db:
            numbers = planned["scenes"]
            old = {n: e for n, e in zip(scene_numbers(doc["events"]), doc["events"]) if n in numbers}
            new = {e["scene"]: e for e in new_doc["events"] if e["scene"] in numbers}
            known = _scene_videos(tape_dir, media_root)
            videos = {n: (known.get(n) or {}).get("video") for n in old}
            beside = next((v for v in videos.values() if v), None)
            stem = Path(manifest["source"]["file"]).stem
            for n in new:
                if n not in videos:
                    videos[n] = str(Path(beside).with_name(
                        f"{stem}_scene{n:03d}{Path(beside).suffix}")) if beside else None
            for n in old:
                video = videos[n]
                if video and video not in lengths:
                    lengths[video] = round((known[n].get("length") or 0) * 1000)
            rules, ends = face_rules(
                (manifest["clips"], old), (new_manifest["clips"], new),
                {n: lengths.get(videos[n], 0) / 1000 for n in old})
            for n, ms in ends.items():
                if videos[n]:
                    lengths[videos[n]] = ms
                    record["lengths"][videos[n]] = {"file": _file_id(videos[n]), "ms": ms}
            _in_faces(faces_db, lambda db: _recut_faces(db, entry["faces"], rules, videos),
                      lambda: _note(entry))
        else:
            _note(entry)
        from .batch import save_manifest
        save_manifest(tape_dir, new_manifest)
        _save_events(path, new_doc)
        apply_events(tape_dir)

    def _note(entry: dict) -> None:
        # Written down before it counts: if the record can't be saved, whatever is being
        # changed is put back and nothing has moved.
        record["moves"].append(entry)
        try:
            save()
        except BaseException:
            record["moves"].pop()
            raise

    for move in sorted(moves, key=lambda m: (is_recut(m), m.get("id") or 0)):
        tape_dir = dirs.get(str(move["tape"]))
        if tape_dir is None or not (tape_dir / "events.json").exists():
            record["skipped"].append({**move, "why": "no events.json for that tape"})
            continue
        if is_recut(move):
            recut(move, tape_dir)
            continue
        path = tape_dir / "events.json"
        # A dry run writes nothing, so it keeps each tape's moved edges in memory
        # and later moves see them, as they would for real.
        doc = previews[path] if dry_run and path in previews else json.loads(path.read_text())
        previews[path] = doc
        status, plan = plan_move(doc, move)
        if status != "ok":
            record["skipped"].append({**move, "why": status})
            continue
        src, dst = plan
        to = "prev" if dst < src else "next"
        a, b = doc["events"][src], doc["events"][dst]
        before = {"src": dict(a), "dst": dict(b)}
        clip = int(move["clip"])
        videos = _scene_videos(tape_dir, media_root) if faces_db else {}
        clip_s = _clip_length(tape_dir, clip)
        entry = {**move, "to": to, "events_json": str(path), "src_index": src, "dst_index": dst,
                 "before": before, "faces": []}
        if to == "prev":
            a["first_clip"], b["last_clip"] = clip + 1, clip
        else:
            a["last_clip"], b["first_clip"] = clip - 1, clip
        entry["after"] = {"src": dict(a), "dst": dict(b)}
        if faces_db and not dry_run:
            sv = videos.get(int(move["from_scene"])) or {}
            dv = videos.get(int(move["to_scene"])) or {}
            for v in (sv, dv):
                if v.get("video") and v["video"] not in lengths:
                    lengths[v["video"]] = round((v.get("length") or 0) * 1000)
                    record["lengths"][v["video"]] = {"file": _file_id(v["video"])}
            clip_ms = round(clip_s * 1000)
            src_ms = lengths.get(sv.get("video"), 0)
            dst_ms = lengths.get(dv.get("video"), 0)
            _in_faces(faces_db, lambda db: _shift_faces(
                db, entry["faces"], sv.get("video"), dv.get("video"), to, clip_ms, src_ms, dst_ms),
                      lambda: _note(entry))
            if sv.get("video"):
                lengths[sv["video"]] = max(0, src_ms - clip_ms)
            if dv.get("video"):
                lengths[dv["video"]] = dst_ms + clip_ms
            for v in (sv, dv):
                if v.get("video"):
                    record["lengths"].setdefault(v["video"], {"file": _file_id(v["video"])})
                    record["lengths"][v["video"]]["ms"] = lengths[v["video"]]
        if not (record["moves"] and record["moves"][-1] is entry):
            record["moves"].append(entry)  # no faces moved: record it before the edges
            save()
        if not dry_run:
            _save_events(path, doc)
            apply_events(tape_dir)
            entry["reviewed"] = _carry_reviewed(tape_dir, [
                (str(_number(a, src)), before["src"], entry["after"]["src"]),
                (str(_number(b, dst)), before["dst"], entry["after"]["dst"])])
            save()
    save()
    return record


def _save_events(path: Path, doc: dict) -> None:
    tmp = path.with_suffix(".json.part")
    tmp.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    tmp.replace(path)


def _in_faces(faces_db: Path, change, note) -> None:
    """Change the faces database and note it down, both or neither."""
    import sqlite3
    db = sqlite3.connect(str(faces_db), timeout=30)
    try:
        db.isolation_level = None
        db.execute("BEGIN IMMEDIATE")
        try:
            change(db)
            note()
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise
    finally:
        db.close()


def _file_id(path: str) -> list | None:
    """Which file a video is (changes when ``homevideo scenes`` joins it again)."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size]


def _span(event: dict) -> list[int]:
    return [event["first_clip"], event["last_clip"]]


def _carry_reviewed(tape_dir: Path, changes: list[tuple[str, dict, dict]]) -> list:
    """Keep a reviewed date estimate (``homevideo estimates``) on its scene when
    the scene gains or loses a clip: the entry remembers the clips it was made
    for and would otherwise quietly stop applying. Returns what changed."""
    from .batch import save_manifest

    manifest = json.loads((tape_dir / "clips.json").read_text())
    reviewed = manifest.get("reviewed_dates") or {}
    done = []
    for key, old, new in changes:
        entry = reviewed.get(key)
        if entry and entry.get("clips") == _span(old):
            entry["clips"] = _span(new)
            done.append([key, _span(old), _span(new)])
    if done:
        save_manifest(tape_dir, manifest)
    return done


def _uncarry_reviewed(tape_dir: Path, done: list) -> None:
    from .batch import save_manifest

    manifest = json.loads((tape_dir / "clips.json").read_text())
    reviewed = manifest.get("reviewed_dates") or {}
    changed = False
    for key, old, new in done:
        entry = reviewed.get(key)
        if entry and entry.get("clips") == new:
            entry["clips"] = old
            changed = True
    if changed:
        save_manifest(tape_dir, manifest)


def undo_moves(record: dict, faces_db: Path | None = None) -> int:
    """Put back what a record says was changed (newest first). Returns moves undone."""
    from .events import apply_events

    if record.get("undone_at"):
        raise RuntimeError("this record was already undone")
    moved_faces = any(e.get("faces") for e in record.get("moves") or [])
    if faces_db and record.get("faces_db") and moved_faces \
            and str(Path(faces_db).resolve()) != record["faces_db"]:
        raise RuntimeError(f"this record moved faces in {record['faces_db']}, not {faces_db}")
    faces_db = faces_db or record.get("faces_db")
    if not faces_db and moved_faces:
        raise RuntimeError("this record moved faces: give --faces DB to put them back too")
    # Check the whole batch first, newest first, on copies: one move whose events
    # changed since must stop the undo before anything is put back.
    docs: dict[str, dict] = {}
    files: dict[str, list] = {}
    for entry in reversed(record.get("moves") or []):
        path = Path(entry["events_json"])
        doc = docs.setdefault(entry["events_json"], json.loads(path.read_text()))
        if is_recut(entry):
            have = files.setdefault(entry["events_json"], [
                c["file"] for c in json.loads((path.parent / "clips.json").read_text())["clips"]])
            if doc["events"] != entry["after"]["events"] or have != entry["after"]["files"]:
                raise RuntimeError(f"{path}: the tape's events or clips changed since the cut at "
                                   f"{entry.get('at')} s; nothing undone")
            doc["events"] = copy.deepcopy(entry["before"]["events"])
            files[entry["events_json"]] = [c["file"] for c in entry["before"]["clips"]]
            continue
        src, dst = doc["events"][entry["src_index"]], doc["events"][entry["dst_index"]]
        if (src["first_clip"], src["last_clip"], dst["first_clip"], dst["last_clip"]) != (
                entry["after"]["src"]["first_clip"], entry["after"]["src"]["last_clip"],
                entry["after"]["dst"]["first_clip"], entry["after"]["dst"]["last_clip"]):
            raise RuntimeError(f"{entry['events_json']}: events changed since the move "
                               f"(clip {entry.get('clip')}); nothing undone")
        for key in ("first_clip", "last_clip"):
            src[key] = entry["before"]["src"][key]
            dst[key] = entry["before"]["dst"][key]
    undone = 0
    for entry in reversed(record.get("moves") or []):
        path = Path(entry["events_json"])
        doc = json.loads(path.read_text())
        if is_recut(entry):
            doc["events"] = entry["before"]["events"]
        else:
            src, dst = doc["events"][entry["src_index"]], doc["events"][entry["dst_index"]]
            if (src["first_clip"], src["last_clip"], dst["first_clip"], dst["last_clip"]) != (
                    entry["after"]["src"]["first_clip"], entry["after"]["src"]["last_clip"],
                    entry["after"]["dst"]["first_clip"], entry["after"]["dst"]["last_clip"]):
                raise RuntimeError(f"{path}: events changed since the move; not undoing it")
            for key in ("first_clip", "last_clip"):
                src[key] = entry["before"]["src"][key]
                dst[key] = entry["before"]["dst"][key]
        if faces_db and entry.get("faces"):
            import sqlite3
            db = sqlite3.connect(str(faces_db), timeout=30)
            db.isolation_level = None
            try:
                db.execute("BEGIN IMMEDIATE")
                for change in reversed(entry["faces"]):
                    if "face" in change:
                        db.execute("UPDATE face SET media_id = ?, frame_ms = ? WHERE id = ?",
                                   (*change["old"], change["face"]))
                    elif "split" in change:
                        _unsplit(db, change)
                    elif "points" in change:
                        db.executemany("UPDATE track_point SET t_ms = ? WHERE rowid = ?",
                                       [(t, rowid) for rowid, t in change["points"]])
                    elif "track" in change:
                        media, start, end = change["old"]
                        db.execute("UPDATE track SET media_id = ?, start_ms = ?, end_ms = ?"
                                   " WHERE id = ?", (media, start, end, change["track"]))
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise
            finally:
                db.close()
        if is_recut(entry):
            _put_clips_back(path.parent, entry)
        _save_events(path, doc)
        apply_events(path.parent)
        _uncarry_reviewed(path.parent, entry.get("reviewed") or [])
        undone += 1
    return undone


def _put_clips_back(tape_dir: Path, entry: dict) -> None:
    """The tape's clips as they were before a cut (its videos are joined again after). What
    was written down since about any other clip, or as a date for a video, stays. The
    halves' files stay too, listed like the clip they replaced was."""
    from .batch import save_manifest

    manifest = json.loads((tape_dir / "clips.json").read_text())
    was, now = entry["before"], manifest["clips"]
    since = {c["file"]: c for c in now}
    clips = [{**since.get(c["file"], c), "index": n} for n, c in enumerate(was["clips"], start=1)]
    places = {c["file"]: n for n, c in enumerate(clips, start=1)}
    whole = next((n for c, n in zip(clips, places.values()) if c["file"] not in since), 0)
    back = [places.get(c["file"], whole) for c in now]  # (which clip each is now, from 1)
    for scene in manifest.get("scenes") or []:
        if scene.get("first_clip"):
            scene["first_clip"], scene["last_clip"] = (back[scene["first_clip"] - 1],
                                                       back[scene["last_clip"] - 1])
    manifest["clips"] = clips
    then, made = was.get("reviewed_dates") or {}, entry["after"].get("reviewed_dates") or {}
    reviewed = dict(then)
    runs = {str(n): [e["first_clip"], e["last_clip"]]
            for n, e in zip(scene_numbers(was["events"]), was["events"])}
    for number, date in (manifest.get("reviewed_dates") or {}).items():
        if date != made.get(number) and number in runs:  # (given since, for the same footage)
            run = [back[n - 1] for n in date.get("clips") or [] if n <= len(back)]
            if run == runs[number]:
                reviewed[number] = {**date, "clips": run}
    for number in set(made) - set(manifest.get("reviewed_dates") or {}):
        reviewed.pop(number, None)  # (taken away since)
    unused = [c["file"] for c in now if c["file"] not in places]
    for key, value in (("reviewed_dates", reviewed), ("replaced_clip_files", [
            *(was.get("replaced_clip_files") or []), *unused])):
        if value:
            manifest[key] = value
        else:
            manifest.pop(key, None)
    save_manifest(tape_dir, manifest)
