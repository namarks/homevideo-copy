"""``homevideo faces tracks``: turn a scan into people, video by video.

Works on what ``faces scan`` saved (no video is decoded again), in three steps:

1. **Shots.** A frame whose colours jump from the previous one (Bhattacharyya
   distance of HSV histograms above ``cut``) starts a new shot.
2. **Tracks.** Within a shot, each frame's faces are paired with the body they
   sit on (head at the top of a person box), and these observations are linked
   frame to frame: by face fingerprint when both have a face, by clothing
   (body vector) and position when the face is missing (turned away, too small,
   blurred). One track = one person's continuous appearance in one shot.
3. **People in the video.** Tracks of the same video are joined across shots:
   by face fingerprint (average of the track's clearest faces), never when two
   tracks are on screen at the same time. A track with no usable face (back
   turned all along) joins the person whose clothes match clearly best; within
   one video people keep their clothes, so this is only done within a video.

Each person in the video gets one fingerprint (the clearest faces, weighted by
quality), which is what ``faces cluster`` compares across videos, and what a
name is matched against. Nothing here writes to the faces database.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

# Linking within a shot
FACE_LINK = 0.40  # same face on two frames: fingerprints at least this close...
FACE_CONFLICT = 0.25  # ...and never when they are this far apart, whatever the boxes say
BODY_LINK = 0.72  # clothes this close (plus the box overlapping, or BODY_SURE) link
BODY_SURE = 0.82
BODY_IOU = 0.3  # a body-only link needs the box to stay put this much
LINK_IOU = 0.15
MAX_GAP = 3  # frames a person may go missing inside a shot
CUT = 0.45  # histogram distance that starts a new shot
# Joining tracks within a video
JOIN_FACE = 0.45  # tracks whose fingerprints are this close are the same person
ATTACH_BODY = 0.75  # a faceless track joins the person whose clothes match this well...
ATTACH_MARGIN = 0.05  # ...and clearly better than anyone else's (closest track of each)
MIN_FACE_PX = 14  # faces smaller than this (pixels high) don't count as a usable face
BODY_ALONE = 0.55  # a body with no face must be detected at least this surely to count
BODY_ONLY_FRAMES = 3  # a track that never shows a face needs this many frames...
BODY_ONLY_SCORE = 0.6  # ...and this mean detection score (lamps, chairs and doors look like people)
OVERLAP_OK = 1  # frames two tracks may share and still be one person (detector slips)
JUNK_QUALITY = 0.12  # a track whose best face is worse than this is a smudge, not a person
FRAGMENT_FRAMES = 3  # a person seen this briefly...
ABSORB_FACE = 0.33  # ...joins a bigger person this close (and clearly closer than others)
ABSORB_MARGIN = 0.08
CLOTHES_JOIN = 0.85  # two people of a video whose clothes match this well (closest tracks)...
CLOTHES_FACE_MIN = 0.15  # ...and whose faces don't say otherwise are one person (profile views)
CLOTHES_MARGIN = 0.05
CLOTHES_BOTH = 1.10  # clothes + face similarity together must reach this
TOP_FACES = 5  # faces averaged into a fingerprint


DEBUG: list = []  # merge decisions of the last group_video call, for tuning


def _unit(v):
    v = np.asarray(v, np.float32)
    n = float(np.linalg.norm(v))
    return v / n if n else v


def _cos(a, b) -> float:
    return float(np.dot(_unit(a), _unit(b)))


def iou(a, b) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


# ---------------------------------------------------------------- quality

def face_quality(box, kps, score, sharp, height_px: int) -> float:
    """0-1: big, sharp, confidently detected, facing the camera."""
    face_h = (box[3] - box[1]) * height_px
    size = min(1.0, max(0.0, (face_h - 8) / 52))  # 60 px high or more = 1
    crisp = min(1.0, float(sharp) / 150.0)
    k = np.asarray(kps, np.float32).reshape(5, 2)
    eye_mid = (k[0] + k[1]) / 2
    eye_dist = float(np.linalg.norm(k[1] - k[0])) or 1e-6
    yaw = abs(float(k[2][0] - eye_mid[0])) / eye_dist  # nose off the eye line's middle
    frontal = max(0.0, 1.0 - yaw * 1.5)
    return float(score) * (0.25 + 0.75 * size) * (0.4 + 0.6 * crisp) * (0.3 + 0.7 * frontal)


# ---------------------------------------------------------------- data

@dataclass
class Track:
    shot: int
    frames: list = field(default_factory=list)  # frame numbers
    faces: list = field(default_factory=list)  # face row per frame, or -1
    bodies: list = field(default_factory=list)  # body row per frame, or -1
    face_sum: np.ndarray | None = None
    body_ema: np.ndarray | None = None
    last_face_box: tuple | None = None
    last_body_box: tuple | None = None

    @property
    def last(self) -> int:
        return self.frames[-1]


def shots_of(hist_dist, cut: float = CUT) -> list[int]:
    """Shot number of every frame."""
    shot, out = -1, []
    for i, d in enumerate(hist_dist):
        if i == 0 or d > cut:
            shot += 1
        out.append(shot)
    return out


def pair_faces_bodies(f_boxes, b_boxes) -> dict[int, int]:
    """face index -> body index for faces that sit as the head of a body box."""
    pairs = []
    for fi, f in enumerate(f_boxes):
        fcx, fcy = (f[0] + f[2]) / 2, (f[1] + f[3]) / 2
        fw = f[2] - f[0]
        for bi, b in enumerate(b_boxes):
            bw, bh = b[2] - b[0], b[3] - b[1]
            if bw <= 0 or bh <= 0 or fw > 0.95 * bw:
                continue
            # A head sits in the top third of a whole body; in a close-up (big face, the
            # "body" is head and shoulders) it can reach down to the middle.
            reach = 0.5 if fw < 0.3 * bw else 0.8
            if not (b[0] <= fcx <= b[2]) or not (b[1] - 0.1 * bh <= fcy <= b[1] + reach * bh):
                continue
            hx, hy = (b[0] + b[2]) / 2, b[1] + 0.12 * bh
            dist = abs(fcx - hx) / bw + abs(fcy - hy) / bh
            pairs.append((dist, fi, bi))
    used_f, used_b, out = set(), set(), {}
    for _, fi, bi in sorted(pairs):
        if fi in used_f or bi in used_b:
            continue
        used_f.add(fi)
        used_b.add(bi)
        out[fi] = bi
    return out


def build_tracks(a: dict, height_px: int, cut: float = CUT, min_face_score: float = 0.5
                 ) -> tuple[list[Track], list[int]]:
    """Tracks within shots from one video's scan arrays."""
    n_frames = len(a["times"])
    shot_of = shots_of(a["hist_dist"], cut)
    f_by_frame: dict[int, list[int]] = {}
    for i, fr in enumerate(a["f_frame"]):
        if a["f_score"][i] >= min_face_score:
            f_by_frame.setdefault(int(fr), []).append(i)
    b_by_frame: dict[int, list[int]] = {}
    for i, fr in enumerate(a["b_frame"]):
        b_by_frame.setdefault(int(fr), []).append(i)
    f_vec, b_vec = a["f_vec"], a["b_vec"]
    f_box, b_box = a["f_box"], a["b_box"]
    q = face_qualities(a, height_px)

    tracks: list[Track] = []
    active: list[Track] = []
    for n in range(n_frames):
        if n == 0 or shot_of[n] != shot_of[n - 1]:
            active = []
        active = [t for t in active if n - t.last <= MAX_GAP + 1]
        fs, bs = f_by_frame.get(n, []), b_by_frame.get(n, [])
        pairing = pair_faces_bodies([f_box[i] for i in fs], [b_box[i] for i in bs])
        obs = [(fs[fi], bs[pairing[fi]] if fi in pairing else -1) for fi in range(len(fs))]
        paired_b = {bs[bi] for bi in pairing.values()}
        obs += [(-1, b) for b in bs if b not in paired_b and a["b_score"][b] >= BODY_ALONE]
        cands = []
        for oi, (fi, bi) in enumerate(obs):
            for ti, t in enumerate(active):
                s = _link_score(t, fi, bi, f_vec, b_vec, f_box, b_box, n)
                if s is not None:
                    cands.append((s, oi, ti))
        used_o, used_t = set(), set()
        for _, oi, ti in sorted(cands, reverse=True):
            if oi in used_o or ti in used_t:
                continue
            used_o.add(oi)
            used_t.add(ti)
            _extend(active[ti], n, *obs[oi], f_vec, b_vec, f_box, b_box, q)
        for oi, (fi, bi) in enumerate(obs):
            if oi not in used_o:
                t = Track(shot=shot_of[n])
                _extend(t, n, fi, bi, f_vec, b_vec, f_box, b_box, q)
                tracks.append(t)
                active.append(t)
    return tracks, shot_of


def face_qualities(a: dict, height_px: int) -> np.ndarray:
    return np.asarray([face_quality(a["f_box"][i], a["f_kps"][i], a["f_score"][i],
                                    a["f_sharp"][i], height_px)
                       for i in range(len(a["f_frame"]))], np.float32)


def _link_score(t: Track, fi, bi, f_vec, b_vec, f_box, b_box, n: int | None = None):
    fs = _cos(t.face_sum, f_vec[fi]) if (fi >= 0 and t.face_sum is not None) else None
    bs = _cos(t.body_ema, b_vec[bi]) if (bi >= 0 and t.body_ema is not None) else None
    ib = iou(t.last_body_box, b_box[bi]) if (bi >= 0 and t.last_body_box is not None) else 0.0
    if_ = iou(t.last_face_box, f_box[fi]) if (fi >= 0 and t.last_face_box is not None) else 0.0
    if fs is not None:
        if fs >= FACE_LINK:
            return 2.0 + fs + 0.5 * max(ib, if_)
        if fs < FACE_CONFLICT:
            return None
        if if_ >= LINK_IOU * 2 or (bs is not None and bs >= BODY_LINK and ib >= LINK_IOU):
            return 1.0 + fs + max(ib, if_)
        return None
    if bs is not None:
        # Clothes alone, no face to check: only from the very previous frame and only
        # where the body still is, or a neighbour in similar clothes gets pulled in.
        if (n is None or n - t.last <= 1) and ((bs >= BODY_LINK and ib >= BODY_IOU)
                                               or (bs >= 0.6 and ib >= 0.5)):
            return 1.0 + bs + ib
        return None
    # A face with no body now, on a track that so far was only a body (or the reverse):
    # the face must sit where that body's head was.
    if fi >= 0 and t.last_body_box is not None and t.last_face_box is None:
        b = t.last_body_box
        f = f_box[fi]
        cx, cy = (f[0] + f[2]) / 2, (f[1] + f[3]) / 2
        bh = b[3] - b[1]
        if b[0] <= cx <= b[2] and b[1] - 0.1 * bh <= cy <= b[1] + 0.5 * bh:
            return 0.5
    if bi >= 0 and t.last_face_box is not None and t.last_body_box is None:
        if pair_faces_bodies([t.last_face_box], [b_box[bi]]):
            return 0.5
    return None


def _extend(t: Track, n, fi, bi, f_vec, b_vec, f_box, b_box, q) -> None:
    t.frames.append(n)
    t.faces.append(int(fi))
    t.bodies.append(int(bi))
    if fi >= 0:
        w = 0.2 + float(q[fi])
        v = _unit(f_vec[fi]) * w
        t.face_sum = v if t.face_sum is None else t.face_sum + v
        t.last_face_box = tuple(float(x) for x in f_box[fi])
    if bi >= 0:
        v = _unit(b_vec[bi])
        t.body_ema = v if t.body_ema is None else _unit(0.6 * t.body_ema + 0.4 * v)
        t.last_body_box = tuple(float(x) for x in b_box[bi])


# ---------------------------------------------------------------- per track summary

def summarize(t: Track, a: dict, q: np.ndarray, height_px: int) -> dict:
    """Fingerprint from the clearest faces, the best frame, and the body vector."""
    face_rows = [f for f in t.faces if f >= 0
                 and (a["f_box"][f][3] - a["f_box"][f][1]) * height_px >= MIN_FACE_PX]
    best = sorted(face_rows, key=lambda f: -q[f])[:TOP_FACES]
    vec = None
    if best:
        w = np.asarray([0.05 + q[f] for f in best], np.float32)
        vec = _unit((a["f_vec"][best] * w[:, None]).sum(0))
    vec2 = None
    if best and "f_vec2" in a:
        vec2 = _unit((a["f_vec2"][best] * w[:, None]).sum(0))
    body_rows = [b for b in t.bodies if b >= 0]
    body = _unit(a["b_vec"][body_rows].mean(0)) if body_rows else None
    times = a["times"]
    if best:
        f = best[0]
        rep = {"t": float(times[a["f_frame"][f]]), "box": [float(x) for x in a["f_box"][f]],
               "kind": "face", "quality": round(float(q[f]), 3)}
    elif body_rows:
        bi = max(body_rows, key=lambda b: (a["b_box"][b][3] - a["b_box"][b][1])
                 * a["b_score"][b])
        rep = {"t": float(times[a["b_frame"][bi]]), "box": [float(x) for x in a["b_box"][bi]],
               "kind": "body", "quality": 0.0}
    else:  # only faces too small to fingerprint (analyse normally drops these)
        f = max((f for f in t.faces if f >= 0), key=lambda f: q[f])
        rep = {"t": float(times[a["f_frame"][f]]), "box": [float(x) for x in a["f_box"][f]],
               "kind": "face", "quality": round(float(q[f]), 3)}
    return {"vec": vec, "vec2": vec2, "body": body, "best": best, "rep": rep,
            "quality": float(max((q[f] for f in face_rows), default=0.0)),
            "frames": set(t.frames),
            "face_frames": {n for n, f in zip(t.frames, t.faces) if f >= 0},
            "body_frames": {n for n, b in zip(t.frames, t.bodies) if b >= 0}}


# ---------------------------------------------------------------- people in a video

def group_video(tracks: list[Track], sums: list[dict]) -> list[int]:
    """Person number (within the video) for each track.

    Same decisions as joining best pair first with every similarity recomputed each
    time, but kept in matrices that are updated on each join, so a long video with a
    thousand tracks takes seconds rather than hours.
    """
    DEBUG.clear()
    n = len(tracks)
    group = list(range(n))
    members = {i: [i] for i in range(n)}
    # Frames of each group, kept up to date as groups join.
    g_frames = {i: set(sums[i]["frames"]) for i in range(n)}
    g_face = {i: set(sums[i]["face_frames"]) for i in range(n)}
    g_body = {i: set(sums[i]["body_frames"]) for i in range(n)}

    def join(ga, gb):
        """Group gb joins group ga."""
        for i in members.pop(gb):
            group[i] = ga
            members[ga].append(i)
        g_frames[ga] |= g_frames.pop(gb)
        g_face[ga] |= g_face.pop(gb)
        g_body[ga] |= g_body.pop(gb)

    def clash(x: set, y: set) -> bool:
        return len(x & y) > OVERLAP_OK

    def apart(ga, gb) -> bool:
        """Two faces, or two bodies, on screen at once: two people. (A face in one
        track and a body in the other at the same moment may be one person whose
        face and body didn't pair.)"""
        both = (g_face[ga] & g_face[gb]) | (g_body[ga] & g_body[gb])
        return len(both) > OVERLAP_OK

    faced = [i for i in range(n) if sums[i]["vec"] is not None]
    m = len(faced)
    pos = {i: k for k, i in enumerate(faced)}
    # Face fingerprints summed per group (a group's face is their unit average).
    g_vsum = {i: np.asarray(sums[i]["vec"], np.float64) for i in faced}

    def face_vec(g):
        return _unit(g_vsum[g])

    # 1. Faces: average-linkage merging, best pair first, never two people in one frame.
    # ssum[x, y] = sum of track-to-track similarities between groups x and y; avg is
    # their average, -inf where the pair can't join (same group, gone, or apart). Rows
    # are positions in `faced`; a group sits at its lowest track's row.
    if m:
        u = np.stack([_unit(sums[i]["vec"]) for i in faced]).astype(np.float64)
        ssum = u @ u.T
    else:
        ssum = np.zeros((0, 0))
    size = np.ones(m)
    alive = np.ones(m, bool)
    known_apart = np.zeros((m, m), bool)  # once apart, always apart (frames only grow)
    avg = ssum.copy()
    np.fill_diagonal(avg, -np.inf)
    rowmax = avg.max(1) if m else np.zeros(0)
    rowarg = avg.argmax(1) if m else np.zeros(0, int)

    def refresh(z):
        rowmax[z] = avg[z].max()
        rowarg[z] = int(avg[z].argmax())

    while m:
        x = int(rowmax.argmax())
        if not rowmax[x] >= JOIN_FACE:
            break
        x, y = sorted((x, int(rowarg[x])))
        if apart(faced[x], faced[y]):
            known_apart[x, y] = known_apart[y, x] = True
            avg[x, y] = avg[y, x] = -np.inf
            refresh(x)
            refresh(y)
            continue
        join(faced[x], faced[y])
        g_vsum[faced[x]] = g_vsum[faced[x]] + g_vsum.pop(faced[y])
        ssum[x, :] += ssum[y, :]
        ssum[:, x] += ssum[:, y]
        size[x] += size[y]
        alive[y] = False
        known_apart[x, :] |= known_apart[y, :]
        known_apart[:, x] |= known_apart[:, y]
        row = ssum[x] / (size[x] * size)
        row[~alive | known_apart[x]] = -np.inf
        row[x] = -np.inf
        avg[x, :] = row
        avg[:, x] = row
        avg[y, :] = -np.inf
        avg[:, y] = -np.inf
        rowmax[y], rowarg[y] = -np.inf, y
        refresh(x)
        for z in np.nonzero(alive)[0].tolist():
            if z == x:
                continue
            if rowarg[z] in (x, y):
                refresh(z)
            elif avg[z, x] > rowmax[z] or (avg[z, x] == rowmax[z] and x < rowarg[z]):
                rowmax[z], rowarg[z] = avg[z, x], x

    # 1b. Brief fragments (a glance, a turn of the head) join the bigger person they
    # look most like, at a lower bar, when that person is clearly the best match.
    heads = sorted({group[i] for i in faced})
    big = [g for g in heads if len(g_face[g]) > FRAGMENT_FRAMES]
    big_set = set(big)
    for g in [g for g in heads if g not in big_set]:
        gv = face_vec(g)
        ranked = sorted(((_cos(gv, face_vec(b)), b) for b in big), reverse=True)
        scored = []
        for s, b in ranked:
            if not apart(g, b):
                scored.append((s, b))
                if len(scored) == 2:
                    break
        if scored and scored[0][0] >= ABSORB_FACE and (
                len(scored) == 1 or scored[0][0] - scored[1][0] >= ABSORB_MARGIN):
            target = scored[0][1]
            g_vsum[target] = g_vsum[target] + g_vsum.pop(g)
            join(target, g)

    # Clothes are compared track to track (closest pair): one pose matches the same
    # pose better than an average of all of them does.
    has_body = [i for i in range(n) if sums[i]["body"] is not None]
    bpos = {i: k for k, i in enumerate(has_body)}
    bu = (np.stack([_unit(sums[i]["body"]) for i in has_body]).astype(np.float32)
          if has_body else np.zeros((0, 1), np.float32))

    # 1c. People seen with a face whose faces disagree only mildly (a profile, a
    # blur) but whose clothes are the same are one person.
    # cmax[x, y] = closest clothes between groups x and y (-inf: one has no body).
    heads = sorted({group[i] for i in faced})
    hpos = {g: k for k, g in enumerate(heads)}
    h = len(heads)
    cmax = np.full((h, h), -np.inf, np.float32)
    rows = [[bpos[i] for i in members[g] if i in bpos] for g in heads]
    for x, rx in enumerate(rows):
        if not rx:
            continue
        sim = bu[rx] @ bu.T  # this group's bodies against all
        for y, ry in enumerate(rows):
            if ry and y != x:
                cmax[x, y] = sim[:, ry].max()
    h_alive = np.ones(h, bool)
    while h:
        c = np.where(h_alive[:, None] & h_alive[None, :], cmax, -np.inf)
        np.fill_diagonal(c, -np.inf)
        part = -np.sort(-c, axis=1)[:, :2] if h > 1 else np.full((h, 2), -np.inf)
        top1 = part[:, 0]
        top2 = part[:, 1] if h > 1 else np.full(h, -np.inf)
        with np.errstate(invalid="ignore"):  # -inf - -inf: no clothes at all
            good = h_alive & (top1 >= CLOTHES_JOIN) & (top1 - top2 >= CLOTHES_MARGIN)
        best = None
        for x in sorted(np.nonzero(good)[0].tolist(), key=lambda x: (-float(top1[x]), x)):
            ga = heads[x]
            # the single best match of x (a tie at the top fails the margin above)
            y = int(np.argmax(c[x]))
            gb = heads[y]
            fsim = _cos(face_vec(ga), face_vec(gb))
            if fsim < CLOTHES_FACE_MIN or float(top1[x]) + fsim < CLOTHES_BOTH:
                continue
            if clash(g_frames[ga], g_frames[gb]):
                continue
            best = (float(top1[x]), x, y)
            break
        if best is None:
            break
        cc, x, y = best
        ga, gb = heads[x], heads[y]
        DEBUG.append(("clothes", cc, _cos(face_vec(ga), face_vec(gb)), sorted(members[ga]),
                      sorted(members[gb])))
        g_vsum[ga] = g_vsum[ga] + g_vsum.pop(gb)
        join(ga, gb)
        cmax[x, :] = np.maximum(cmax[x, :], cmax[y, :])
        cmax[:, x] = np.maximum(cmax[:, x], cmax[:, y])
        h_alive[y] = False

    # 2. Faceless tracks join the person whose clothes match clearly best.
    faceless = [i for i in range(n) if sums[i]["vec"] is None and sums[i]["body"] is not None]
    g_brows = {g: [bpos[i] for i in members[g] if i in bpos] for g in {group[j] for j in faced}}
    for i in sorted(faceless, key=lambda i: -len(tracks[i].frames)):
        sim = bu @ bu[bpos[i]]
        ranked = sorted(((float(sim[r].max()), g) for g, r in g_brows.items() if r),
                        reverse=True)
        scored = []
        for s, g in ranked:
            if not clash(g_frames[g], sums[i]["frames"]):
                scored.append((s, g))
                if len(scored) == 2:
                    break
        if scored and scored[0][0] >= ATTACH_BODY and (
                len(scored) == 1 or scored[0][0] - scored[1][0] >= ATTACH_MARGIN):
            g = scored[0][1]
            join(g, group[i])
            g_brows[g].append(bpos[i])
    # 3. Faceless tracks that matched nobody: join each other on very close clothes.
    rest = [i for i in faceless if members.get(group[i]) == [i]]
    if rest:
        rb = bu[[bpos[i] for i in rest]]
    for x, i in enumerate(rest):
        if not x:
            continue
        sim = rb[:x] @ rb[x]
        for k, j in enumerate(rest[:x]):
            if group[j] == j and float(sim[k]) >= BODY_SURE \
                    and not clash(g_frames[j], sums[i]["frames"]):
                join(j, group[i])
                break
    # Renumber 0.. by first appearance.
    order = {}
    for i in sorted(range(n), key=lambda i: tracks[i].frames[0]):
        if group[i] not in order:
            order[group[i]] = len(order)
    return [order[group[i]] for i in range(n)]


def analyse(a: dict, meta: dict, cut: float = CUT, min_frames: int = 2) -> dict:
    """Shots, tracks and people for one scanned video (JSON-ready, vectors kept apart)."""
    height = int(meta.get("height") or 480)
    tracks, shot_of = build_tracks(a, height, cut)
    q = face_qualities(a, height)
    keep = []
    for t in tracks:
        has_face = any(f >= 0 for f in t.faces)
        if not has_face:
            scores = [a["b_score"][b] for b in t.bodies if b >= 0]
            if len(t.frames) >= BODY_ONLY_FRAMES and np.mean(scores) >= BODY_ONLY_SCORE:
                keep.append(t)
            continue
        n_bodies = sum(1 for b in t.bodies if b >= 0)
        usable = any(f >= 0 and (a["f_box"][f][3] - a["f_box"][f][1]) * height >= MIN_FACE_PX
                     for f in t.faces)
        if not usable and not n_bodies:
            continue  # faces too small to fingerprint and no body: nothing to name it by
        best_q = max(q[f] for f in t.faces if f >= 0)
        if best_q < JUNK_QUALITY and sum(1 for b in t.bodies if b >= 0) < BODY_ONLY_FRAMES:
            continue
        if len(t.frames) >= min_frames or best_q >= 0.35:
            keep.append(t)
    tracks = keep
    sums = [summarize(t, a, q, height) for t in tracks]
    groups = group_video(tracks, sums) if tracks else []
    times = a["times"]
    out_tracks = []
    for i, (t, s) in enumerate(zip(tracks, sums)):
        pts = []
        for n, fi, bi in zip(t.frames, t.faces, t.bodies):
            p = {"t": round(float(times[n]), 3)}
            if fi >= 0:
                p["face"] = [round(float(x), 4) for x in a["f_box"][fi]]
                p["q"] = round(float(q[fi]), 3)
            if bi >= 0:
                p["body"] = [round(float(x), 4) for x in a["b_box"][bi]]
            pts.append(p)
        out_tracks.append({"id": i, "shot": t.shot, "person": groups[i],
                           "start": pts[0]["t"], "end": pts[-1]["t"],
                           "faces": sum(1 for f in t.faces if f >= 0),
                           "body_only": sum(1 for f in t.faces if f < 0),
                           "quality": round(s["quality"], 3), "rep": s["rep"], "points": pts,
                           "vec": s["vec"]})
    people = []
    for g in sorted(set(groups)):
        idx = [i for i in range(len(tracks)) if groups[i] == g]
        faced = [i for i in idx if sums[i]["vec"] is not None]
        vec = vec2 = None
        if faced:
            w = np.asarray([0.05 + sums[i]["quality"] for i in faced], np.float32)
            vec = _unit(sum(sums[i]["vec"] * wi for i, wi in zip(faced, w)))
            if sums[faced[0]]["vec2"] is not None:
                vec2 = _unit(sum(sums[i]["vec2"] * wi for i, wi in zip(faced, w)))
        rep_i = max(idx, key=lambda i: (sums[i]["rep"]["kind"] == "face",
                                        sums[i]["rep"]["quality"], len(tracks[i].frames)))
        seconds = len(set().union(*(sums[i]["frames"] for i in idx))) / max(
            1e-6, float(meta.get("settings", {}).get("fps") or 1.0))
        people.append({"person": g, "tracks": idx, "seconds": round(seconds, 1),
                       "face_tracks": len(faced), "rep": sums[rep_i]["rep"],
                       "vec": vec, "vec2": vec2})
    return {"video": meta.get("video"), "key": meta.get("key"),
            "shots": int(max(shot_of) + 1) if shot_of else 0,
            "tracks": out_tracks, "people": people}


def to_json(result: dict) -> dict:
    """``analyse`` output without the vectors."""
    return {**result,
            "tracks": [{k: v for k, v in t.items() if k != "vec"} for t in result["tracks"]],
            "people": [{k: v for k, v in p.items() if k not in ("vec", "vec2")}
                       for p in result["people"]]}


# ---------------------------------------------------------------- CLI

def run(scan_dir: Path, out_dir: Path, keys: list[str] | None = None, cut: float = CUT,
        min_frames: int = 2) -> int:
    from .scan import load

    scan_dir, out_dir = Path(scan_dir).expanduser(), Path(out_dir).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    explicit = bool(keys)
    keys = keys or sorted(p.stem for p in scan_dir.glob("*.npz") if not p.name.startswith("."))
    vectors, track_vectors = {}, {}
    for key in keys:
        a, meta = load(scan_dir, key)
        res = analyse(a, meta, cut, min_frames)
        (out_dir / f"{key}.tracks.json").write_text(json.dumps(to_json(res), indent=1))
        for t in res["tracks"]:
            if t["vec"] is not None:
                track_vectors[f"{key}#{t['id']}"] = t["vec"]
        for p in res["people"]:
            if p["vec"] is not None:
                vectors[f"{key}#{p['person']}"] = (p["vec"], p["vec2"])
        print(json.dumps({"video": key, "shots": res["shots"], "tracks": len(res["tracks"]),
                          "people": len(res["people"]),
                          "faceless_people": sum(1 for p in res["people"] if p["vec"] is None)}),
              flush=True)
    if explicit:
        # --key: keep the other videos' vectors already in the archives.
        done = set(keys)
        for fname, store in (("track-vectors.npz", track_vectors), ("people-vectors.npz", vectors)):
            path = out_dir / fname
            if not path.exists():
                continue
            z = np.load(path)
            v2 = z["vec2"] if "vec2" in z.files else None
            for i, k in enumerate(str(k) for k in z["keys"]):
                if k.split("#", 1)[0] in done or k in store:
                    continue
                if store is track_vectors:
                    store[k] = z["vec"][i]
                else:
                    store[k] = (z["vec"][i], None if v2 is None else v2[i])
    # Always rewrite both archives (empty when nothing is left) so no stale people remain.
    tk = sorted(track_vectors)
    np.savez_compressed(out_dir / "track-vectors.npz", keys=np.asarray(tk, dtype=str),
                        vec=(np.stack([track_vectors[k] for k in tk]) if tk
                             else np.zeros((0, 512))).astype(np.float32))
    names = sorted(vectors)
    extra = {}
    if names and all(vectors[k][1] is not None for k in names):
        extra["vec2"] = np.stack([vectors[k][1] for k in names]).astype(np.float32)
    np.savez_compressed(out_dir / "people-vectors.npz", keys=np.asarray(names, dtype=str),
                        vec=(np.stack([vectors[k][0] for k in names]) if names
                             else np.zeros((0, 512))).astype(np.float32), **extra)
    return 0
