"""``homevideo faces locate-video``: put Immich's video faces on the frame they came from.

Immich looked for faces in a video only on its thumbnail, a frame it picks a
little way in (keyframes only, after the first scene change), and kept no
record of which frame that was. Imported, those faces have ``frame_ms`` NULL,
so the site drew their boxes on the video's first frame, where the person has
usually moved. Every such face does carry its fingerprint, though, taken from
that very picture. So for each video this reads the keyframes of its first
minutes (cheap: no decoding between keyframes), runs our engine on them, and
gives each face the time and box of the detection whose fingerprint matches
best (cosine >= ``--min-match``; the same picture gives about 0.95 or more).
When no keyframe matches it tries frames sampled every half second, then
gives up and leaves the face as it was.

Only geometry changes (``frame_ms`` and the box): names, locks and history
stay. Every change is written to a JSON record first (``--record``), with the
old values, so ``--undo RECORD`` puts them back.
"""

from __future__ import annotations

import json
import subprocess
import time
from collections import defaultdict
from pathlib import Path

from .store import FaceStore, unpack


def keyframe_times(path: str, seconds: float) -> list[float]:
    """Times of the video's keyframes in its first ``seconds``."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
         "-read_intervals", f"%+{seconds:.0f}", "-show_entries", "frame=pts_time,best_effort_timestamp_time",
         "-of", "json", path], check=True, capture_output=True, text=True,
        stdin=subprocess.DEVNULL).stdout
    times = []
    for frame in json.loads(out).get("frames", []):
        t = frame.get("pts_time") or frame.get("best_effort_timestamp_time")
        if t not in (None, "N/A"):
            times.append(float(t))
    return sorted(set(round(t, 3) for t in times if t <= seconds))


def pending(store: FaceStore, media: str | None = None) -> dict[str, list[dict]]:
    """Video faces with no frame time and a fingerprint, by video path."""
    sql = """SELECT f.id, f.x1, f.y1, f.x2, f.y2, f.embedding, m.path FROM face f
             JOIN media m ON m.id = f.media_id
             WHERE m.kind = 'video' AND f.frame_ms IS NULL AND f.deleted_at IS NULL
               AND f.embedding IS NOT NULL"""
    args: tuple = ()
    if media:
        sql += " AND m.path LIKE ?"
        args = (media,)
    out: dict[str, list[dict]] = defaultdict(list)
    with store.connect() as db:
        for row in db.execute(sql + " ORDER BY m.path, f.id", args):
            out[row["path"]].append({"id": row["id"], "box": [row["x1"], row["y1"], row["x2"], row["y2"]],
                                     "vector": unpack(row["embedding"])})
    return dict(out)


def _cos(a, b) -> float:
    import numpy as np

    a, b = np.asarray(a, dtype=np.float32), np.asarray(b, dtype=np.float32)
    na, nb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
    return float(a @ b) / (na * nb) if na and nb else 0.0


def match_video(engine, path: str, faces: list[dict], seconds: float, min_match: float,
                frame_at=None) -> dict[int, dict]:
    """For each face, the best matching detection: {"t", "box", "score"}."""
    from .engine import video_frame

    frame_at = frame_at or video_frame
    best: dict[int, dict] = {}

    def scan(times, wanted):
        for t in times:
            try:
                img = frame_at(path, t)
            except Exception:  # noqa: BLE001  (a bad frame: try the next)
                continue
            h, w = img.shape[:2]
            for det, vector in engine.analyze(img, threshold=0.5):
                x1, y1, x2, y2 = det.box
                box = [max(0.0, x1 / w), max(0.0, y1 / h), min(1.0, x2 / w), min(1.0, y2 / h)]
                for f in wanted:
                    score = _cos(f["vector"], vector)
                    if score >= min_match and score > best.get(f["id"], {}).get("score", 0):
                        best[f["id"]] = {"t": t, "box": box, "score": round(score, 4)}
            if all(best.get(f["id"], {}).get("score", 0) >= 0.9 for f in wanted):
                return  # every face found on its own picture: stop early

    scan(keyframe_times(path, seconds), faces)
    missing = [f for f in faces if f["id"] not in best]
    if missing:
        scan([i / 2 for i in range(int(seconds * 2) + 1)], missing)
    return best


def run(db_path: Path, models: Path, record: Path, seconds: float = 120.0,
        min_match: float = 0.6, media: str | None = None, limit: int | None = None,
        dry_run: bool = False, provider: str = "auto", undo: Path | None = None) -> int:
    store = FaceStore(db_path)
    if undo:
        changes = json.loads(Path(undo).read_text())["changes"]
        with store.connect(write=True) as db:
            for c in changes:
                x1, y1, x2, y2 = c["old_box"]
                # Only faces still where this run put them.
                db.execute("""UPDATE face SET frame_ms = ?, x1 = ?, y1 = ?, x2 = ?, y2 = ?
                              WHERE id = ? AND frame_ms IS ?""",
                           (c["old_frame_ms"], x1, y1, x2, y2, c["face"], c["frame_ms"]))
        print(f"put back {len(changes)} faces from {undo}", flush=True)
        return 0

    from .engine import FaceEngine

    engine = FaceEngine(models, provider)
    todo = pending(store, media)
    videos = sorted(todo)[:limit] if limit else sorted(todo)
    total = sum(len(todo[v]) for v in videos)
    print(f"{total} video faces without a frame time on {len(videos)} videos", flush=True)
    changes, missed, started = [], [], time.time()
    record = Path(record)
    for n, path in enumerate(videos, 1):
        faces = todo[path]
        if not Path(path).exists():
            missed += [{"face": f["id"], "video": path, "why": "video not found"} for f in faces]
            continue
        found = match_video(engine, path, faces, seconds, min_match)
        for f in faces:
            hit = found.get(f["id"])
            if hit is None:
                missed.append({"face": f["id"], "video": path, "why": "no matching face"})
                continue
            changes.append({"face": f["id"], "video": path, "old_frame_ms": None,
                            "old_box": f["box"], "frame_ms": int(round(hit["t"] * 1000)),
                            "box": [round(v, 5) for v in hit["box"]], "match": hit["score"]})
        if n % 10 == 0 or n == len(videos):
            rate = (time.time() - started) / n
            print(f"{n}/{len(videos)} videos, {len(changes)} placed, {len(missed)} not, "
                  f"{rate:.1f} s/video", flush=True)
        # Keep the record current, so a stop halfway loses nothing and can be undone.
        record.write_text(json.dumps({"db": str(db_path), "dry_run": dry_run,
                                      "changes": changes, "missed": missed}, indent=1))
    if not dry_run:
        with store.connect(write=True) as db:
            for c in changes:
                x1, y1, x2, y2 = c["box"]
                db.execute("""UPDATE face SET frame_ms = ?, x1 = ?, y1 = ?, x2 = ?, y2 = ?
                              WHERE id = ? AND frame_ms IS NULL""",
                           (c["frame_ms"], x1, y1, x2, y2, c["face"]))
    scores = sorted(c["match"] for c in changes)
    median = scores[len(scores) // 2] if scores else None
    print(json.dumps({"placed": len(changes), "not_placed": len(missed), "median_match": median,
                      "dry_run": dry_run, "record": str(record)}), flush=True)
    return 0
