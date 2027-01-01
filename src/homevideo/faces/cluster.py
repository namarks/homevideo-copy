"""``homevideo faces cluster``: group the people found in each video across all videos,
and decide who they are, asking a person only where the evidence is weak.

Inputs: the ``faces tracks`` folder (``people-vectors.npz`` + ``*.tracks.json``)
and the faces database, read only. For every person found in a video:

1. **On the video already.** A named face in the database on the same video
   file, at that time and place (frame_ms + box), or with a fingerprint that
   matches (cosine >= ``ON_VIDEO``) when its time is unknown. Names a person
   chose (``human``, ``apple``) beat Immich's.
2. **Same group.** People are clustered across videos (average linkage on
   their fingerprints, cosine >= ``cluster_cos``). When the named members of a
   group agree on a name, the rest of the group gets it.
3. **Looks like.** Otherwise the person is compared with every named face in
   the database (photos too); a person's score is the mean of their
   ``KNN`` closest faces. A clear winner (score >= ``auto_cos`` and ahead of the
   runner-up by ``margin``) is taken; so is one >= ``SAME_VIDEO_COS`` whose name
   is already on this video, on someone never on screen at the same time
   (``same-video``). A weaker one (>= ``suggest_cos``) is only a suggestion and
   goes on the review list, biggest first (seconds on screen).

``--eval`` measures steps 2 and 3 against step 1: it hides each person's own
on-video evidence (and gallery faces from the same tape, which are stills of
the same footage) and reports how often the guess is right, per threshold.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

ON_VIDEO = 0.55  # an untimed named face on the same video matches this person
NAME_IOU = 0.3  # a timed named face sits on this person's box
KNN = 5
KID_AGE = 13  # below this age (at the video's date) faces change fast...
KID_WINDOW = 3.0  # ...so compare with that person's faces within this many years
MIN_NEAR = 3  # (when there are at least this many; otherwise all of them)
AUTO_COS = 0.55
SUGGEST_COS = 0.40
MARGIN = 0.08
CLUSTER_COS = 0.50
GROUP_QUALITY = 0.30  # a person's clearest face must be this good to join a group across
                        # videos: blurred, dark or side-on faces look alike *because* they are
                        # poor, and grouped together they make big groups of strangers
SAME_VIDEO_COS = 0.40  # enough when that name is already on the same video, at another time


def _unit_rows(m):
    m = np.asarray(m, np.float32)
    return m / np.maximum(np.linalg.norm(m, axis=1, keepdims=True), 1e-12)


def _iou(a, b) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def tape_of(path: str) -> str:
    """Tape folder of a scene video or keyframe: the folder above the file
    (``.../<tape>/keyframes/x.jpg`` -> ``<tape>``)."""
    p = Path(path)
    return p.parent.parent.name if p.parent.name == "keyframes" else p.parent.name


# ---------------------------------------------------------------- database reads

# Tape footage in faces.db, by shape rather than by where the tape folders
# live: keyframe stills (OUT/<tape>/keyframes/) and scene videos
# (.../family-scenes/<tape>/), as _is_still and _is_scene tell them.
TAPE_LIKE = ("%/keyframes/%", "%/family-scenes/%")
TAPE_MIN_FACES = 10


def tape_people(db_path: Path, like=TAPE_LIKE, min_faces: int = TAPE_MIN_FACES) -> set[str]:
    """People who are on the tapes: a name a person gave on tape footage (locked), or
    at least ``min_faces`` named tape faces. Someone known only from recent photos
    (a small child of today) can't be on a 1990s tape, however alike small faces look."""
    from .store import FaceStore

    clauses = " OR ".join("m.path LIKE ?" for _ in like)
    with FaceStore(db_path, read_only=True).connect() as db:
        rows = db.execute(
            f"""SELECT COALESCE(t.name, p.name) AS name, SUM(f.locked) AS locked, COUNT(*) AS n
                FROM face f JOIN person p ON p.id = f.person_id
                LEFT JOIN person t ON t.id = p.merged_into
                JOIN media m ON m.id = f.media_id
                WHERE f.deleted_at IS NULL AND p.name <> '' AND ({clauses})
                GROUP BY 1""", tuple(like)).fetchall()
    return {r["name"] for r in rows if r["locked"] or r["n"] >= min_faces}


def media_years(db_path: Path) -> dict[str, float]:
    """Path -> decimal year it was taken. Keyframe stills (whose file dates are the
    day they were cut) and undated scenes (placed before 1950) take the median
    year of their tape's dated scenes."""
    from .store import FaceStore

    years, by_tape = {}, defaultdict(list)
    with FaceStore(db_path, read_only=True).connect() as db:
        rows = db.execute("SELECT path, taken_at FROM media").fetchall()
    for r in rows:
        p, t = r["path"], r["taken_at"] or ""
        try:
            y = int(t[:4]) + (int(t[5:7]) - 0.5) / 12
        except ValueError:
            y = None
        if _is_still(p) or (y is not None and y < 1950):
            y = None  # a still's file date is the day it was cut
        if y is not None:
            years[p] = y
            if _is_scene(p):
                by_tape[tape_of(p)].append(y)
    median = {t: float(np.median(v)) for t, v in by_tape.items()}
    for r in rows:
        p = r["path"]
        if p not in years and (_is_scene(p) or _is_still(p)) and tape_of(p) in median:
            years[p] = median[tape_of(p)]
    return years


def _is_scene(path: str) -> bool:
    return "/family-scenes/" in path


def _is_still(path: str) -> bool:
    return "/keyframes/" in path


def birth_years(db_path: Path, extra: dict | None = None) -> dict[str, tuple[float, bool]]:
    """Name -> (birth year, approximate) from the family details in faces.db (when that
    version of the database is there), overridden by ``extra`` {name: year}."""
    import sqlite3

    from .store import FaceStore

    out: dict[str, tuple[float, bool]] = {}
    store = FaceStore(db_path, read_only=True)
    if hasattr(store, "birth_years"):
        try:
            got = store.birth_years()
            with store.connect() as db:
                for pid, info in got.items():
                    row = db.execute("SELECT name FROM person WHERE id = ?", (pid,)).fetchone()
                    born = str(info.get("born") or "")
                    if row and row[0] and born[:4].isdigit():
                        y = int(born[:4]) + ((int(born[5:7]) - 0.5) / 12 if len(born) >= 7
                                             else 0.5)
                        out[row[0]] = (y, bool(info.get("approx")))
        except sqlite3.OperationalError:
            pass  # no family tables in this database yet
    for name, y in (extra or {}).items():
        out[name] = (float(y), False)
    return out


def pet_names(db_path: Path) -> set[str]:
    """Names of people marked as pets in the family details (when that version of the
    database is there). The face models look for human faces, so a pet's name on a
    video face is a wrong guess, and must not spread to the people grouped with it."""
    import sqlite3

    from .store import FaceStore

    try:
        with FaceStore(db_path, read_only=True).connect() as db:
            rows = db.execute(
                """SELECT DISTINCT COALESCE(t.name, p.name) FROM person_info i
                   JOIN person p ON p.id = i.person_id
                   LEFT JOIN person t ON t.id = p.merged_into
                   WHERE i.kind = 'pet' AND p.name <> ''""").fetchall()
    except sqlite3.OperationalError:
        return set()  # no family tables in this database yet
    return {r[0] for r in rows if r[0]}


def gallery(db_path: Path, only: set[str] | None = None) -> dict:
    """Every named face with a fingerprint: matrix, person name, media path, lock
    (``only``: just these people)."""
    from .store import FaceStore, nobodys, unpack

    store = FaceStore(db_path, read_only=True)
    names, paths, vecs, locked = [], [], [], []
    with store.connect() as db:
        rows = db.execute(
            f"""SELECT COALESCE(t.name, p.name) AS name, m.path, f.embedding, f.locked
               FROM face f JOIN person p ON p.id = f.person_id
               LEFT JOIN person t ON t.id = p.merged_into
               JOIN media m ON m.id = f.media_id
               WHERE f.deleted_at IS NULL AND f.embedding IS NOT NULL AND p.name <> ''
               {nobodys(db)}""")
        for r in rows:
            if only is not None and r["name"] not in only:
                continue
            names.append(r["name"])
            paths.append(r["path"])
            vecs.append(unpack(r["embedding"]))
            locked.append(int(r["locked"] or 0))
    years = media_years(db_path)
    return {"names": np.asarray(names), "paths": paths,
            "years": np.asarray([years.get(p, np.nan) for p in paths], np.float64),
            "tapes": np.asarray([tape_of(p) for p in paths]),
            "vec": _unit_rows(vecs) if vecs else np.zeros((0, 512), np.float32),
            "locked": np.asarray(locked)}


def _without(gal: dict, names: set[str]) -> dict:
    keep = ~np.isin(gal["names"], list(names))
    return {k: ([p for p, ok in zip(v, keep) if ok] if isinstance(v, list) else v[keep])
            for k, v in gal.items()}


def faces_on_videos(db_path: Path, videos: list[str],
                    keyframes: dict[str, list[tuple[str, float]]] | None = None
                    ) -> dict[str, list[dict]]:
    """Named faces already on each of these video files, and on the keyframe stills
    of their clips (``keyframes``: video -> [(still path, seconds into the video)])."""
    from .store import FaceStore, unpack

    store = FaceStore(db_path, read_only=True)
    out: dict[str, list[dict]] = defaultdict(list)
    sql = """SELECT f.id, f.frame_ms, f.x1, f.y1, f.x2, f.y2, f.embedding, f.source,
                    f.locked, COALESCE(t.name, p.name) AS name
             FROM face f JOIN media m ON m.id = f.media_id
             JOIN person p ON p.id = f.person_id
             LEFT JOIN person t ON t.id = p.merged_into
             WHERE m.path = ? AND f.deleted_at IS NULL AND p.name <> ''"""
    with store.connect() as db:
        for v in videos:
            for still, at in (keyframes or {}).get(v, []):
                for r in db.execute(sql, (still,)):
                    out[v].append({"id": r["id"], "frame_ms": int(at * 1000),
                                   "box": [r["x1"], r["y1"], r["x2"], r["y2"]],
                                   "vec": unpack(r["embedding"]) if r["embedding"] else None,
                                   "source": r["source"], "locked": int(r["locked"] or 0),
                                   "name": r["name"], "still": still})
            for r in db.execute(
                    """SELECT f.id, f.frame_ms, f.x1, f.y1, f.x2, f.y2, f.embedding, f.source,
                              f.locked, COALESCE(t.name, p.name) AS name
                       FROM face f JOIN media m ON m.id = f.media_id
                       JOIN person p ON p.id = f.person_id
                       LEFT JOIN person t ON t.id = p.merged_into
                       WHERE m.path = ? AND f.deleted_at IS NULL AND p.name <> ''""", (v,)):
                out[v].append({"id": r["id"], "frame_ms": r["frame_ms"],
                               "box": [r["x1"], r["y1"], r["x2"], r["y2"]],
                               "vec": unpack(r["embedding"]) if r["embedding"] else None,
                               "source": r["source"], "locked": int(r["locked"] or 0),
                               "name": r["name"]})
    return out


def keyframe_times_on_scenes(out_root: Path, scene_paths: list[str],
                             db_root: str | None = None) -> dict[str, list[tuple[str, float]]]:
    """Scene video -> [(keyframe path as the database knows it, seconds into the scene)].

    The batch's keyframes are stills of the clips a scene video is joined from
    (``stills.keyframe_times`` inside each clip), so a face named on one of them
    is a face on the scene video at a known time. Clip parts a trim left out of
    the scene shift later times back (approximately; matching allows 0.6 s).
    """
    from ..recut import still_times

    out_root = Path(out_root).expanduser()
    db_root = (db_root or str(out_root)).rstrip("/")
    manifests: dict[str, dict] = {}
    out: dict[str, list[tuple[str, float]]] = {}
    for scene_path in scene_paths:
        tape = Path(scene_path).parent.name
        if tape not in manifests:
            f = out_root / tape / "clips.json"
            manifests[tape] = json.loads(f.read_text()) if f.exists() else {}
        m = manifests[tape]
        rec = next((s for s in m.get("scenes", []) if s.get("file") == Path(scene_path).name),
                   None)
        if not rec or not rec.get("source"):
            continue
        # ``left_out`` (despite its name) lists the part of each trimmed clip that IS
        # joined: {"clip", "from"?, "to"?} in seconds into that clip.
        keep = {lo["clip"]: lo for lo in rec.get("left_out", []) if "clip" in lo}
        rows, offset = [], 0.0
        for clip in sorted(m.get("clips", []), key=lambda c: c["index"]):
            if not rec["first_clip"] <= clip["index"] <= rec["last_clip"]:
                continue
            length = float(clip["end"]) - float(clip["start"])
            part = keep.get(clip["index"], {})
            lo = float(part["from"]) if part.get("from") is not None else 0.0
            hi = float(part["to"]) if part.get("to") is not None else length
            for kf, into in zip(clip.get("keyframes") or [], still_times(clip)):
                if lo <= into <= hi:
                    rows.append((f"{db_root}/{tape}/{kf}", round(offset + into - lo, 3)))
            offset += max(0.0, hi - lo)
        out[scene_path] = rows
    return out


# ---------------------------------------------------------------- evidence

def on_video_names(result: dict, vecs: dict, known: list[dict]) -> dict[int, dict]:
    """person number -> {name, faces, locked} from named faces on this video."""
    votes: dict[int, Counter] = defaultdict(Counter)
    ids: dict[int, list] = defaultdict(list)
    locks: dict[int, int] = defaultdict(int)
    for f in known:
        best, best_s = None, 0.0
        if f["frame_ms"] is not None:
            t = f["frame_ms"] / 1000
            for tr in result["tracks"]:
                for p in tr["points"]:
                    if "face" in p and abs(p["t"] - t) <= 0.6:
                        s = _iou(p["face"], f["box"])
                        if s >= NAME_IOU and s > best_s:
                            best, best_s = tr["person"], s
        if best is None and f["vec"] is not None:
            fv = np.asarray(f["vec"], np.float32)
            fv = fv / max(float(np.linalg.norm(fv)), 1e-12)
            for person, v in vecs.items():
                s = float(v @ fv)
                if s >= ON_VIDEO and s > best_s:
                    best, best_s = person, s
        if best is not None:
            weight = 3 if f["locked"] else 1
            votes[best][f["name"]] += weight
            ids[best].append(f["id"])
            locks[best] = max(locks[best], f["locked"])
    out = {}
    for person, c in votes.items():
        name, n = c.most_common(1)[0]
        if n * 3 >= 2 * sum(c.values()):  # two thirds agree
            out[person] = {"name": name, "faces": ids[person], "locked": locks[person]}
    return out


def knn_scores(vecs: np.ndarray, gal: dict, exclude_tapes=None, k: int = KNN,
               target_years=None, births: dict | None = None):
    """For each row: [(score, name), ...] best first. ``exclude_tapes`` (one per row,
    or None) leaves out gallery faces from that tape.

    With ``target_years`` (one per row, NaN when unknown) and ``births`` {name:
    (year, approximate)}: a person not yet born on that date is left out, and a
    child (under KID_AGE) is compared with their faces from within KID_WINDOW years
    of that age when there are enough of them."""
    names = gal["names"]
    uniq = sorted(set(names.tolist()))
    idx = {n: np.where(names == n)[0] for n in uniq}
    sims = vecs @ gal["vec"].T if len(gal["vec"]) else np.zeros((len(vecs), 0))
    gyears = gal.get("years")
    births = births or {}
    out = []
    for r in range(len(vecs)):
        row = sims[r]
        if exclude_tapes is not None and exclude_tapes[r]:
            row = np.where(gal["tapes"] == exclude_tapes[r], -1.0, row)
        y = np.nan if target_years is None else float(target_years[r])
        scored = []
        for n in uniq:
            sel = idx[n]
            if not np.isnan(y) and n in births:
                born, approx = births[n]
                if y < born - (2.0 if approx else 0.5):
                    continue  # not born yet (``run`` applies the same rule to groups)
                if y - born < KID_AGE and gyears is not None:
                    near = sel[np.abs(gyears[sel] - y) <= KID_WINDOW]
                    near = near[row[near] > -1.0]
                    if len(near) >= MIN_NEAR:
                        sel = near
            s = row[sel]
            s = s[s > -1.0]
            if len(s):
                top = np.sort(s)[-k:]
                scored.append((float(top.mean()), n))
        scored.sort(reverse=True)
        out.append(scored)
    return out


def cluster(vecs: np.ndarray, threshold: float = CLUSTER_COS, videos=None) -> np.ndarray:
    """Average-linkage groups (scipy); two people from the same video never share one.

    The dendrogram is cut at the threshold, then any group holding two people of
    one video is split back into its two branches until none does (a pairwise
    penalty alone gets averaged away once a group grows)."""
    n = len(vecs)
    if n == 0:
        return np.zeros(0, int)
    if n == 1:
        return np.zeros(1, int)
    from scipy.cluster.hierarchy import linkage, to_tree
    from scipy.spatial.distance import pdist

    dist = np.clip(pdist(vecs, "cosine"), 0.0, 2.0)
    vid = None if videos is None else np.asarray(videos)
    if vid is not None:
        same = (vid[:, None] == vid[None, :])
        iu = np.triu_indices(n, 1)
        dist = np.where(same[iu], 2.0, dist)
    root = to_tree(linkage(dist, "average"))
    cut = 1.0 - threshold
    labels = np.zeros(n, int)
    stack, nxt = [root], 0
    while stack:
        node = stack.pop()
        if not node.is_leaf():
            members = node.pre_order()
            clash = vid is not None and len(set(vid[members].tolist())) < len(members)
            if node.dist > cut or clash:
                stack.extend((node.get_right(), node.get_left()))
                continue
        labels[node.pre_order()] = nxt
        nxt += 1
    return labels


def person_quality(keys: list[str], results: dict) -> np.ndarray:
    """Quality of each person's clearest face (the best of their tracks)."""
    best = {}
    for v, r in results.items():
        for p in r["people"]:
            best[f"{v}#{p['person']}"] = max(
                (r["tracks"][i].get("quality", 0.0) for i in p["tracks"]), default=0.0)
    return np.asarray([best.get(k, 0.0) for k in keys], np.float64)


def quality_groups(vecs: np.ndarray, threshold: float, videos, quality: np.ndarray,
                   min_quality: float = GROUP_QUALITY) -> np.ndarray:
    """``cluster`` over the people whose clearest face is good enough; everyone else is
    a group of their own (still named when their own video or a close match says who)."""
    good = np.nonzero(quality >= min_quality)[0]
    labels = np.full(len(vecs), -1, int)
    if len(good):
        labels[good] = cluster(vecs[good], threshold, [videos[i] for i in good])
    nxt = int(labels.max()) + 1 if len(labels) else 0
    for i in np.nonzero(labels < 0)[0]:
        labels[i] = nxt
        nxt += 1
    return labels


def decide(scored, auto_cos=AUTO_COS, suggest_cos=SUGGEST_COS, margin=MARGIN):
    if not scored:
        return None, "unknown", 0.0
    best, name = scored[0]
    second = scored[1][0] if len(scored) > 1 else -1.0
    if best >= auto_cos and best - second >= margin:
        return name, "looks-like", best
    if best >= suggest_cos:
        return name, "suggest", best
    return None, "unknown", best


# ---------------------------------------------------------------- run

def load_tracks(tracks_dir: Path) -> tuple[list[str], np.ndarray, dict]:
    z = np.load(tracks_dir / "people-vectors.npz")
    keys = [str(k) for k in z["keys"]]
    vecs = _unit_rows(z["vec"])
    results = {}
    for f in tracks_dir.glob("*.tracks.json"):
        if f.name.startswith("."):
            continue  # e.g. macOS "._" sidecars in a copied folder
        r = json.loads(f.read_text())
        results[f.name[:-len(".tracks.json")]] = r
    return keys, vecs, results


def run(tracks_dir: Path, db_path: Path, out: Path, cluster_cos: float = CLUSTER_COS,
        auto_cos: float = AUTO_COS, suggest_cos: float = SUGGEST_COS, margin: float = MARGIN,
        evaluate: bool = False, out_root: Path | None = None, db_out_root: str | None = None,
        video_map: dict[str, str] | None = None, tapes_only: bool = True,
        births: dict | None = None) -> int:
    tracks_dir = Path(tracks_dir).expanduser()
    keys, vecs, results = load_tracks(tracks_dir)
    video_of = [k.split("#")[0] for k in keys]
    person_of = [int(k.split("#")[1]) for k in keys]
    video_map = video_map or {}
    paths = {v: results[v]["video"] for v in set(video_of)}
    for v, p in paths.items():  # where the database knows a video by another path
        for old, new in video_map.items():
            if p.startswith(old):
                paths[v] = new + p[len(old):]
    stills = keyframe_times_on_scenes(out_root, sorted(set(paths.values())), db_out_root) \
        if out_root else None
    known = faces_on_videos(db_path, sorted(set(paths.values())), stills)
    pets = pet_names(db_path)
    known = {v: [f for f in fs if f["name"] not in pets] for v, fs in known.items()}
    gal = gallery(db_path, (tape_people(db_path) - pets) if tapes_only else None)
    if pets and not tapes_only:
        gal = _without(gal, pets)

    onv: dict[str, dict] = {}
    for v in set(video_of):
        rows = {person_of[i]: vecs[i] for i in range(len(keys)) if video_of[i] == v}
        for person, info in on_video_names(results[v], rows, known.get(paths[v], [])).items():
            onv[f"{v}#{person}"] = info
    groups = quality_groups(vecs, cluster_cos, video_of, person_quality(keys, results))
    group_names: dict[int, Counter] = defaultdict(Counter)
    for i, k in enumerate(keys):
        if k in onv:
            group_names[groups[i]][onv[k]["name"]] += 1

    def group_vote(g, skip=None):
        c = Counter(group_names[g])
        if skip:
            c[skip] -= 1
            c = +c
        if not c:
            return None
        name, n = c.most_common(1)[0]
        return name if n * 3 >= 2 * sum(c.values()) else None

    tapes = [tape_of(paths[v]) for v in video_of]
    years = media_years(db_path)
    target_years = [years.get(paths[v], np.nan) for v in video_of]
    born = birth_years(db_path, births)

    def alive(name, year) -> bool:
        """False when ``name`` was not yet born on that date (same rule as knn_scores)."""
        if name not in born or year is None or np.isnan(year):
            return True
        b, approx = born[name]
        return year >= b - (2.0 if approx else 0.5)
    scored = knn_scores(vecs, gal, tapes if evaluate else None,
                        target_years=target_years, births=born)
    seconds = {f"{v}#{p['person']}": p["seconds"] for v, r in results.items()
               for p in r["people"]}

    if evaluate:
        return _evaluate(keys, groups, onv, scored, group_vote, out)

    # Who is already named on each video, and when each person there is on screen.
    # Times are tagged by what shows: two faces, or two bodies, at one moment are two
    # people (a face of one and a body of the other may be one person, unpaired).
    on_screen = {}
    for v, r in results.items():
        for t in r["tracks"]:
            seen = on_screen.setdefault(f"{v}#{t['person']}", set())
            for p in t["points"]:
                tt = round(p["t"], 1)
                if "face" in p:
                    seen.add(("f", tt))
                if "body" in p:
                    seen.add(("b", tt))
    named_here: dict[str, dict[str, set]] = defaultdict(dict)
    for k, info in onv.items():
        named_here[k.split("#")[0]].setdefault(info["name"], set()).update(on_screen.get(k, ()))

    names, queue = {}, []
    for i, k in enumerate(keys):
        entry = {"group": int(groups[i]), "seconds": seconds.get(k, 0.0)}
        if k in onv:
            entry.update(name=onv[k]["name"], how="on-video", faces=onv[k]["faces"],
                         locked=onv[k]["locked"])
        elif group_vote(groups[i]) and alive(group_vote(groups[i]), target_years[i]):
            entry.update(name=group_vote(groups[i]), how="group")
        else:
            name, how, score = decide(scored[i], auto_cos, suggest_cos, margin)
            here = named_here.get(video_of[i], {})
            if how == "suggest" and name in here and score >= SAME_VIDEO_COS and \
                    (len(scored[i]) < 2 or score - scored[i][1][0] >= margin) and \
                    len({tt for _, tt in here[name] & on_screen.get(k, set())}) <= 1:
                how = "same-video"
            entry.update(name=name, how=how, score=round(score, 3),
                         top=[[n, round(s, 3)] for s, n in scored[i][:3]])
            if how in ("suggest", "unknown"):
                queue.append(k)
        entry["label"] = entry["name"] if entry.get("name") and entry["how"] != "suggest" \
            else (f"{entry['name']}?" if entry.get("name") else None)
        names[k] = entry
    # People seen only without a usable face (a back, a far-off figure) have no
    # fingerprint to group or compare: each is its own group, queued for a person.
    next_group = int(groups.max()) + 1 if len(groups) else 0
    for v, r in sorted(results.items()):
        for p in r["people"]:
            k = f"{v}#{p['person']}"
            if k in names:
                continue
            names[k] = {"group": next_group, "seconds": p.get("seconds", 0.0),
                        "how": "unknown", "faceless": True, "label": None}
            next_group += 1
            queue.append(k)
    queue.sort(key=lambda k: -names[k]["seconds"])
    summary = Counter(e["how"] for e in names.values())
    report = {"people": len(names), "groups": int(len(set(groups.tolist()))),
              "faceless": sum(1 for e in names.values() if e.get("faceless")), **summary,
              "review": len(queue)}
    out = Path(out).expanduser()
    out.write_text(json.dumps({"summary": report, "names": names, "review": queue}, indent=1))
    print(json.dumps(report))
    return 0


def _evaluate(keys, groups, onv, scored, group_vote, out) -> int:
    rows = []
    for i, k in enumerate(keys):
        if k not in onv:
            continue
        truth = onv[k]["name"]
        g = group_vote(groups[i], skip=truth)
        top = scored[i][:2]
        rows.append({"key": k, "truth": truth, "group": g,
                     "best": top[0][1] if top else None,
                     "best_s": top[0][0] if top else 0.0,
                     "second_s": top[1][0] if len(top) > 1 else -1.0})
    table = []
    for auto in (0.35, 0.40, 0.45, 0.50, 0.55, 0.60, 0.65):
        for margin in (0.0, 0.04, 0.08, 0.12):
            taken = [r for r in rows if r["best_s"] >= auto and r["best_s"] - r["second_s"] >= margin]
            right = sum(1 for r in taken if r["best"] == r["truth"])
            table.append({"auto": auto, "margin": margin, "taken": len(taken),
                          "right": right, "precision": round(right / len(taken), 3) if taken else None,
                          "coverage": round(len(taken) / len(rows), 3) if rows else None})
    grp = [r for r in rows if r["group"]]
    report = {"labelled_people": len(rows),
              "group_named": len(grp),
              "group_right": sum(1 for r in grp if r["group"] == r["truth"]),
              "looks_like": table}
    Path(out).expanduser().write_text(json.dumps({"report": report, "rows": rows}, indent=1))
    print(json.dumps(report, indent=1))
    return 0
