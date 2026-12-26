"""The original group_video (slow, pure Python), kept to check the fast one gives the same people."""
from __future__ import annotations

import numpy as np
from homevideo.faces.tracks import (DEBUG, OVERLAP_OK, JOIN_FACE, FRAGMENT_FRAMES, ABSORB_FACE, ABSORB_MARGIN, CLOTHES_JOIN, CLOTHES_MARGIN, CLOTHES_FACE_MIN, CLOTHES_BOTH, ATTACH_BODY, ATTACH_MARGIN, BODY_SURE, _cos, _unit)


def group_video_reference(tracks: list[Track], sums: list[dict]) -> list[int]:
    """Person number (within the video) for each track."""
    DEBUG.clear()
    n = len(tracks)
    group = list(range(n))
    members = {i: [i] for i in range(n)}

    def frames_of(g, what="frames"):
        out = set()
        for i in members[g]:
            out |= sums[i][what]
        return out

    def clash(x: set, y: set) -> bool:
        return len(x & y) > OVERLAP_OK

    def apart(ga, gb) -> bool:
        """Two faces, or two bodies, on screen at once: two people. (A face in one
        track and a body in the other at the same moment may be one person whose
        face and body didn't pair.)"""
        both = ((frames_of(ga, "face_frames") & frames_of(gb, "face_frames"))
                | (frames_of(ga, "body_frames") & frames_of(gb, "body_frames")))
        return len(both) > OVERLAP_OK

    # 1. Faces: average-linkage merging, best pair first, never two people in one frame.
    faced = [i for i in range(n) if sums[i]["vec"] is not None]
    while True:
        best = None
        gs = sorted({group[i] for i in faced})
        for x in range(len(gs)):
            for y in range(x + 1, len(gs)):
                ga, gb = gs[x], gs[y]
                sims = [_cos(sums[i]["vec"], sums[j]["vec"]) for i in members[ga]
                        if sums[i]["vec"] is not None for j in members[gb]
                        if sums[j]["vec"] is not None]
                s = float(np.mean(sims))
                if s >= JOIN_FACE and (best is None or s > best[0]):
                    if not apart(ga, gb):
                        best = (s, ga, gb)
        if best is None:
            break
        _, ga, gb = best
        for i in members.pop(gb):
            group[i] = ga
            members[ga].append(i)

    # 1b. Brief fragments (a glance, a turn of the head) join the bigger person they
    # look most like, at a lower bar, when that person is clearly the best match.
    def face_vec(g):
        vs = [sums[i]["vec"] for i in members[g] if sums[i]["vec"] is not None]
        return _unit(np.sum(vs, 0)) if vs else None

    big = {g for g in {group[i] for i in faced}
           if len(frames_of(g, "face_frames")) > FRAGMENT_FRAMES}
    for g in sorted({group[i] for i in faced} - big):
        gv = face_vec(g)
        scored = sorted(((_cos(gv, face_vec(b)), b) for b in big
                         if not apart(g, b)),
                        reverse=True)
        if scored and scored[0][0] >= ABSORB_FACE and (
                len(scored) == 1 or scored[0][0] - scored[1][0] >= ABSORB_MARGIN):
            target = scored[0][1]
            for i in members.pop(g):
                group[i] = target
                members[target].append(i)

    # Clothes are compared track to track (closest pair): one pose matches the same
    # pose better than an average of all of them does.
    def clothes(g, vec) -> float | None:
        vs = [sums[i]["body"] for i in members[g] if sums[i]["body"] is not None]
        return max(_cos(v, vec) for v in vs) if vs else None

    def clothes_groups(ga, gb) -> float | None:
        vs = [sums[i]["body"] for i in members[gb] if sums[i]["body"] is not None]
        scores = [clothes(ga, v) for v in vs]
        scores = [x for x in scores if x is not None]
        return max(scores) if scores else None

    # 1c. People seen with a face whose faces disagree only mildly (a profile, a
    # blur) but whose clothes are the same are one person.
    while True:
        gs = sorted({group[i] for i in faced})
        best = None
        for ga in gs:
            scored = []
            for gb in gs:
                if gb == ga:
                    continue
                c = clothes_groups(ga, gb)
                if c is None:
                    continue
                scored.append((c, gb))
            scored.sort(reverse=True)
            if not scored or scored[0][0] < CLOTHES_JOIN:
                continue
            if len(scored) > 1 and scored[0][0] - scored[1][0] < CLOTHES_MARGIN:
                continue
            c, gb = scored[0]
            fsim = _cos(face_vec(ga), face_vec(gb))
            if fsim < CLOTHES_FACE_MIN or c + fsim < CLOTHES_BOTH:
                continue
            if clash(frames_of(ga), frames_of(gb)):
                continue
            if best is None or c > best[0]:
                best = (c, ga, gb)
        if best is None:
            break
        c, ga, gb = best
        DEBUG.append(("clothes", c, _cos(face_vec(ga), face_vec(gb)), sorted(members[ga]),
                      sorted(members[gb])))
        for i in members.pop(gb):
            group[i] = ga
            members[ga].append(i)

    # 2. Faceless tracks join the person whose clothes match clearly best.

    faceless = [i for i in range(n) if sums[i]["vec"] is None and sums[i]["body"] is not None]
    for i in sorted(faceless, key=lambda i: -len(tracks[i].frames)):
        scored = []
        for g in {group[j] for j in faced}:
            c = clothes(g, sums[i]["body"])
            if c is None or clash(frames_of(g), sums[i]["frames"]):
                continue
            scored.append((c, g))
        scored.sort(reverse=True)
        if scored and scored[0][0] >= ATTACH_BODY and (
                len(scored) == 1 or scored[0][0] - scored[1][0] >= ATTACH_MARGIN):
            g = scored[0][1]
            members[group[i]].remove(i)
            del members[group[i]]
            group[i] = g
            members[g].append(i)
    # 3. Faceless tracks that matched nobody: join each other on very close clothes.
    rest = [i for i in faceless if members.get(group[i]) == [i]]
    for x, i in enumerate(rest):
        for j in rest[:x]:
            if group[j] == j and _cos(sums[i]["body"], sums[j]["body"]) >= BODY_SURE \
                    and not clash(frames_of(group[j]), sums[i]["frames"]):
                members[group[i]].remove(i)
                del members[group[i]]
                group[i] = group[j]
                members[group[j]].append(i)
                break
    # Renumber 0.. by first appearance.
    order, seen = {}, []
    for i in sorted(range(n), key=lambda i: tracks[i].frames[0]):
        if group[i] not in order:
            order[group[i]] = len(order)
    return [order[group[i]] for i in range(n)]


