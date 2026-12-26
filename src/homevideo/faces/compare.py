"""``homevideo faces compare-models``: is AdaFace better than buffalo_l on our tapes?

Takes named faces from the faces database on tape footage (keyframe stills and
scene video frames by default), finds each face again on its picture (the
stored box, landmarks from the detector), fingerprints the same aligned crop
with both models and measures, for each model:

* **verification**: pairs of faces from *different tapes*, same name vs
  different names. Reported as the share of same-person pairs accepted when
  only 1% (and 0.1%) of different-person pairs are (TAR@FAR), and the ROC AUC;
* **identification**: each face against everyone else's faces from other
  tapes (top-5 mean per name); how often the right name comes first.

Names Immich gave (``immich``) were chosen by buffalo_l itself, which flatters
it, so results are also given for locked names only (``apple``/``human``).
Reads pictures and the database; writes only the report.
"""

from __future__ import annotations

import json
import random
from collections import defaultdict
from pathlib import Path

import numpy as np

from .cluster import TAPE_LIKE


def _tar_at_far(same: np.ndarray, diff: np.ndarray, far: float) -> float:
    if not len(same) or not len(diff):
        return float("nan")
    thr = float(np.quantile(diff, 1.0 - far))
    return float((same > thr).mean())


def _auc(same: np.ndarray, diff: np.ndarray) -> float:
    if not len(same) or not len(diff):
        return float("nan")
    scores = np.concatenate([same, diff])
    ranks = scores.argsort().argsort() + 1
    r_same = ranks[:len(same)].sum()
    return float((r_same - len(same) * (len(same) + 1) / 2) / (len(same) * len(diff)))


def _unit(m):
    m = np.asarray(m, np.float32)
    return m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)


def metrics(vecs: np.ndarray, names: list[str], tapes: list[str], k: int = 5) -> dict:
    vecs = vecs / np.maximum(np.linalg.norm(vecs, axis=1, keepdims=True), 1e-12)
    sims = vecs @ vecs.T
    n = len(names)
    names_a, tapes_a = np.asarray(names), np.asarray(tapes)
    iu = np.triu_indices(n, 1)
    cross = tapes_a[iu[0]] != tapes_a[iu[1]]
    same = (names_a[iu[0]] == names_a[iu[1]]) & cross
    diff = (names_a[iu[0]] != names_a[iu[1]]) & cross
    s, d = sims[iu][same], sims[iu][diff]
    right = total = 0
    for i in range(n):
        ok = tapes_a != tapes_a[i]
        if not (ok & (names_a == names_a[i])).any():
            continue
        best, best_name = -2.0, None
        for name in set(names_a[ok].tolist()):
            vals = np.sort(sims[i][ok & (names_a == name)])[-k:]
            if vals.mean() > best:
                best, best_name = float(vals.mean()), name
        total += 1
        right += best_name == names_a[i]
    return {"faces": n, "same_pairs": int(same.sum()), "diff_pairs": int(diff.sum()),
            "tar_at_far_1pct": round(_tar_at_far(s, d, 0.01), 3),
            "tar_at_far_0.1pct": round(_tar_at_far(s, d, 0.001), 3),
            "auc": round(_auc(s, d), 4),
            "same_mean": round(float(s.mean()), 3) if len(s) else None,
            "diff_mean": round(float(d.mean()), 3) if len(d) else None,
            "rank1": round(right / total, 3) if total else None, "rank1_faces": total}


def collect(db_path: Path, media_like: list[str], max_per_person: int, seed: int = 1):
    from .cluster import tape_of
    from .store import FaceStore

    store = FaceStore(db_path, read_only=True)
    clauses = " OR ".join("m.path LIKE ?" for _ in media_like)
    with store.connect() as db:
        rows = db.execute(
            f"""SELECT f.id, m.path, m.kind, f.frame_ms, f.x1, f.y1, f.x2, f.y2, f.source,
                       f.locked, COALESCE(t.name, p.name) AS name
                FROM face f JOIN media m ON m.id = f.media_id
                JOIN person p ON p.id = f.person_id LEFT JOIN person t ON t.id = p.merged_into
                WHERE f.deleted_at IS NULL AND p.name <> '' AND ({clauses})
                AND (m.kind = 'image' OR f.frame_ms IS NOT NULL)""",
            media_like).fetchall()
    by_name = defaultdict(list)
    for r in rows:
        by_name[r["name"]].append(dict(r))
    rng = random.Random(seed)
    picked = []
    for name, faces in by_name.items():
        locked = [f for f in faces if f["locked"]]
        other = [f for f in faces if not f["locked"]]
        rng.shuffle(locked)
        rng.shuffle(other)
        picked += (locked + other)[:max_per_person]
    for f in picked:
        f["tape"] = tape_of(f["path"])
    return picked


def run(db_path: Path, models: Path, out: Path, media_like: list[str] | None = None,
        max_per_person: int = 60, provider: str = "cpu") -> int:
    from .engine import FaceEngine, Recognizer, find_model, load_image, norm_crop, video_frame

    root = Path(models).expanduser()
    engine = FaceEngine(root / "buffalo_l" if (root / "buffalo_l").is_dir() else root, provider)
    ada = Recognizer(find_model(root / "adaface", ("adaface_ir101_webface12m.onnx",
                                                   "model.onnx")), engine.providers, swap_rb=True)
    faces = collect(db_path, media_like or list(TAPE_LIKE),
                    max_per_person)
    rows, v1, v2, q2 = [], [], [], []
    cache: dict = {}
    for f in faces:
        key = (f["path"], f["frame_ms"])
        try:
            if key not in cache:
                cache.clear()
                cache[key] = (video_frame(f["path"], f["frame_ms"] / 1000) if f["kind"] == "video"
                              else load_image(f["path"]))
            img = cache[key]
        except Exception:  # noqa: BLE001 - a missing picture is skipped
            continue
        h, w = img.shape[:2]
        box = (f["x1"] * w, f["y1"] * h, f["x2"] * w, f["y2"] * h)
        found = engine.embed_box(img, box)
        if found is None:
            continue
        face, vec = found
        crop = norm_crop(img, face.kps)
        rows.append({"id": f["id"], "name": f["name"], "tape": f["tape"],
                     "locked": f["locked"], "px": round(box[3] - box[1])})
        v1.append(vec)
        v2.append(ada.embed_crops([crop])[0])
        q2.append(float(ada.last_norms[0]))
    names = [r["name"] for r in rows]
    tapes = [r["tape"] for r in rows]
    v1, v2 = np.asarray(v1), np.asarray(v2)
    report = {"faces": len(rows), "people": len(set(names))}
    subsets = {"all": list(range(len(rows))),
               "locked": [i for i, r in enumerate(rows) if r["locked"]],
               "small (<40 px)": [i for i, r in enumerate(rows) if r["px"] < 40]}
    for label, idx in subsets.items():
        if len(idx) < 10:
            continue
        report[label] = {
            "buffalo_l": metrics(v1[idx], [names[i] for i in idx], [tapes[i] for i in idx]),
            "adaface": metrics(v2[idx], [names[i] for i in idx], [tapes[i] for i in idx]),
            # Side by side (each unit length): the cosine is then the mean of the two
            # models' cosines; adding the vectors would mix unrelated coordinates.
            "both (mean)": metrics(np.hstack([_unit(v1[idx]), _unit(v2[idx])]),
                                   [names[i] for i in idx], [tapes[i] for i in idx])}
    Path(out).expanduser().write_text(json.dumps({"report": report, "faces": rows}, indent=1))
    print(json.dumps(report, indent=1))
    return 0
