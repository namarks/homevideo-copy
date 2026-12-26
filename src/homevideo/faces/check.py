"""``homevideo faces check``: our native engine vs what Immich stored, on a sample.

For a sample of pictures Immich ran face detection on, it reads the same
preview image Immich used (from Immich's upload folder, read-only), runs our
engine, and for each face Immich found:

- detection: did we find a face there too (box overlap >= 0.5)?
- fingerprint: cosine similarity between our 512 numbers and Immich's. Above
  ~0.99 means the same model and preprocessing; then Immich's stored
  fingerprints can be used as they are and new faces are comparable to them.

It also times the engine per picture for each provider (CPU, Core ML), and
checks which way Apple Photos' face boxes lie on photos taken sideways, so
the importer's boxes are known to sit on the faces.
"""

from __future__ import annotations

import json
import random
import sqlite3
import statistics
import time
from collections import defaultdict
from pathlib import Path

from .importer import TRUE, _box

ROTATED = {"5", "6", "7", "8", "Rotate 90 CW", "Rotate 270 CW", "Rotate 90", "Rotate 270"}


def _ro(path: Path) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return db


def _col(row_keys, *names):
    for name in names:
        if name in row_keys:
            return name
    raise KeyError(f"none of {names} in asset_file columns {list(row_keys)}")


def previews(src: sqlite3.Connection) -> dict[str, str]:
    rows = src.execute("SELECT * FROM asset_file").fetchall()
    if not rows:
        return {}
    keys = rows[0].keys()
    asset_col, type_col, path_col = (_col(keys, "assetId"), _col(keys, "type"),
                                     _col(keys, "path"))
    return {r[asset_col]: r[path_col] for r in rows if r[type_col] == "preview"}


def to_host(path: str, upload_root: Path, container_root: str) -> Path:
    container_root = container_root.rstrip("/")
    if path.startswith(container_root + "/"):
        return upload_root.expanduser() / path[len(container_root) + 1:]
    return Path(path)


def rotations(box):
    x1, y1, x2, y2 = box
    return {"as stored": box, "turned right": (1 - y2, x1, 1 - y1, x2),
            "turned left": (y1, 1 - x2, y2, 1 - x1)}


def pick_sample(src, size: int, seed: int) -> list[str]:
    libraries = {r["id"]: r["name"] for r in src.execute("SELECT id, name FROM library")}
    rows = src.execute("""
        SELECT a.id, a."libraryId" FROM asset a
        WHERE a."deletedAt" IS NULL AND EXISTS (
            SELECT 1 FROM asset_face f JOIN face_search s ON s."faceId" = f.id
            WHERE f."assetId" = a.id AND f."sourceType" = 'machine-learning'
              AND f."deletedAt" IS NULL)""").fetchall()
    by_lib = defaultdict(list)
    for row in rows:
        by_lib[libraries.get(row["libraryId"], "?")].append(row["id"])
    rng = random.Random(seed)
    per = max(1, size // max(1, len(by_lib)))
    out = []
    for name in sorted(by_lib):
        ids = sorted(by_lib[name])
        rng.shuffle(ids)
        out.extend(ids[:per])
    return out[:size]


def run(snapshot: Path, models: Path, upload_root: Path, container_root: str = "/data",
        sample: int = 300, providers: list[str] | None = None, seed: int = 1,
        report_file: Path | None = None) -> int:
    import numpy as np

    from .engine import FaceEngine, iou, load_image
    from .store import unpack

    src = _ro(snapshot.expanduser())
    preview_of = previews(src)
    asset_ids = pick_sample(src, sample, seed)
    faces_by_asset = defaultdict(list)
    marks = ",".join("?" for _ in asset_ids)
    for row in src.execute(f"""SELECT f.*, s.embedding FROM asset_face f
                               LEFT JOIN face_search s ON s."faceId" = f.id
                               WHERE f."assetId" IN ({marks}) AND f."deletedAt" IS NULL
                               AND f."sourceType" = 'machine-learning'""", asset_ids):
        faces_by_asset[row["assetId"]].append(row)
    apple_rows = src.execute("""
        SELECT f.*, e.orientation FROM asset_face f JOIN asset_exif e ON e."assetId" = f."assetId"
        JOIN asset a ON a.id = f."assetId"
        WHERE f."sourceType" = 'exif' AND f."deletedAt" IS NULL AND a."deletedAt" IS NULL
        AND a.type = 'IMAGE'""").fetchall()
    rotated_apple = [r for r in apple_rows if (r["orientation"] or "") in ROTATED]
    upright_apple = [r for r in apple_rows if (r["orientation"] or "") not in ROTATED]
    rng = random.Random(seed)
    rng.shuffle(rotated_apple)
    rng.shuffle(upright_apple)

    report: dict = {"snapshot": str(snapshot), "sample_assets": len(asset_ids), "runs": []}
    for provider in providers or ["auto"]:
        engine = FaceEngine(models, provider)
        cosines, matched, immich_faces, ours_total, missing_files = [], 0, 0, 0, 0
        took = []
        for asset_id in asset_ids:
            path = preview_of.get(asset_id)
            host = to_host(path, upload_root, container_root) if path else None
            if host is None or not host.exists():
                missing_files += 1
                continue
            img = load_image(host)
            h, w = img.shape[:2]
            start = time.perf_counter()
            found = engine.analyze(img, threshold=0.7)
            took.append(time.perf_counter() - start)
            ours_total += len(found)
            ours = [((f.box[0] / w, f.box[1] / h, f.box[2] / w, f.box[3] / h), v)
                    for f, v in found]
            for face in faces_by_asset[asset_id]:
                box = _box(face)
                if box is None or face["embedding"] is None:
                    continue
                immich_faces += 1
                best = max(ours, key=lambda o: iou(o[0], box), default=None)
                if best is None or iou(best[0], box) < 0.5:
                    continue
                matched += 1
                theirs = np.asarray(unpack(face["embedding"]), dtype=np.float32)
                theirs /= max(float(np.linalg.norm(theirs)), 1e-12)
                cosines.append(float(np.dot(best[1], theirs)))
        cos_sorted = sorted(cosines)
        run_report = {
            "provider": provider, "active_providers": engine.active_providers(),
            "pictures": len(took), "missing_preview_files": missing_files,
            "seconds_per_picture_median": statistics.median(took) if took else None,
            "seconds_total": sum(took),
            "immich_faces": immich_faces, "found_by_us": matched,
            "our_faces_total": ours_total,
            "cosine": {
                "median": statistics.median(cos_sorted) if cos_sorted else None,
                "p05": cos_sorted[int(0.05 * (len(cos_sorted) - 1))] if cos_sorted else None,
                "min": cos_sorted[0] if cos_sorted else None,
                "share_at_least_0.99": (sum(c >= 0.99 for c in cosines) / len(cosines))
                if cosines else None,
                "share_at_least_0.90": (sum(c >= 0.90 for c in cosines) / len(cosines))
                if cosines else None,
            },
        }
        report["runs"].append(run_report)
        print(json.dumps(run_report, indent=2))

    # Apple boxes on photos taken sideways: which way round do they sit?
    engine = FaceEngine(models, (providers or ["auto"])[0])
    for label, rows in (("rotated", rotated_apple), ("upright", upright_apple)):
        votes, tried = defaultdict(int), 0
        for face in rows:
            if tried >= 60:
                break
            path = preview_of.get(face["assetId"])
            host = to_host(path, upload_root, container_root) if path else None
            box = _box(face)
            if host is None or not host.exists() or box is None:
                continue
            img = load_image(host)
            h, w = img.shape[:2]
            dets = [(f.box[0] / w, f.box[1] / h, f.box[2] / w, f.box[3] / h)
                    for f in engine.detector.detect(img, 0.5)]
            if not dets:
                continue
            tried += 1
            scores = {name: max(iou(d, b) for d in dets) for name, b in rotations(box).items()}
            best = max(scores, key=scores.get)
            votes[best if scores[best] >= 0.3 else "no face there"] += 1
        report[f"apple_boxes_{label}"] = {"checked": tried, "best_fit": dict(votes)}
        print(f"Apple boxes on {label} photos: {dict(votes)} (of {tried})")
    src.close()
    out = report_file or snapshot.expanduser().with_suffix(".check-report.json")
    out.write_text(json.dumps(report, indent=2) + "\n")
    print(f"report: {out}")
    return 0
