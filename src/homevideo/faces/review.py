"""Contact sheets for checking tracks by eye: one row per person found in a video.

Each row shows a few moments spread over that person's time on screen: face
crops with a grey frame, moments where only the body was seen (turned away,
too far) with an orange frame. The label says who it is (a name, a
suggestion, or "Who?"), how long they are on screen and in how many shots.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np

ORANGE = (0, 140, 255)
GREY = (150, 150, 150)


def _crop(img, box, pad: float, size: int):
    from .engine import _cv2

    cv2 = _cv2()
    h, w = img.shape[:2]
    x1, y1, x2, y2 = box
    p = pad * max(x2 - x1, y2 - y1)
    c = img[int(max(0, y1 - p) * h):int(min(1, y2 + p) * h),
            int(max(0, x1 - p) * w):int(min(1, x2 + p) * w)]
    if c.size == 0:
        return np.full((size, size, 3), 200, np.uint8)
    s = size / max(c.shape[:2])
    c = cv2.resize(c, (max(1, int(c.shape[1] * s)), max(1, int(c.shape[0] * s))))
    tile = np.full((size, size, 3), 235, np.uint8)
    oy, ox = (size - c.shape[0]) // 2, (size - c.shape[1]) // 2
    tile[oy:oy + c.shape[0], ox:ox + c.shape[1]] = c
    return tile


def moments(person: dict, tracks: list[dict], per_row: int) -> list[dict]:
    """Points to show: the representative first, then spread over the person's time,
    including body-only moments when there are any."""
    pts = []
    for ti in person["tracks"]:
        for p in tracks[ti]["points"]:
            pts.append({**p, "track": ti})
    pts.sort(key=lambda p: p["t"])
    faces = [p for p in pts if "face" in p]
    bodies = [p for p in pts if "face" not in p and "body" in p]
    n_body = min(len(bodies), max(1, per_row // 3)) if bodies else 0
    n_face = min(len(faces), per_row - n_body)

    def spread(items, k):
        if k <= 0:
            return []
        if len(items) <= k:
            return items
        step = (len(items) - 1) / (k - 1) if k > 1 else 0
        return [items[round(i * step)] for i in range(k)]

    chosen = spread(faces, n_face) + spread(bodies, n_body)
    return sorted(chosen, key=lambda p: p["t"])


def sheet(video: str, result: dict, out: Path, names: dict | None = None,
          per_row: int = 8, size: int = 96, frame_reader=None) -> None:
    from .engine import _cv2, video_frame

    cv2 = _cv2()
    names = names or {}
    read = frame_reader or (lambda t: video_frame(video, t))
    cache: dict = {}
    people = [p for p in result["people"]]
    label_w, pad = 300, 6
    rows = max(1, len(people))
    img = np.full((44 + rows * (size + pad), label_w + per_row * (size + pad), 3), 250, np.uint8)
    title = f"{Path(video).name}: {len(people)} people, {len(result['tracks'])} tracks, " \
            f"{result['shots']} shots"
    cv2.putText(img, title[:100], (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (30, 30, 30), 1,
                cv2.LINE_AA)
    for r, person in enumerate(people):
        y = 44 + r * (size + pad)
        who = names.get(person["person"])
        label = who or "Who?"
        shots = len({result["tracks"][i]["shot"] for i in person["tracks"]})
        lines = [f"P{person['person'] + 1}  {label}",
                 f"{person['seconds']:.0f} s on screen, {shots} shot(s)",
                 "no clear face" if not person["face_tracks"] else
                 f"{person['face_tracks']} face track(s)"]
        colour = (20, 120, 20) if who and not who.endswith("?") else \
            (20, 20, 160) if who else (90, 90, 90)
        for i, line in enumerate(lines):
            cv2.putText(img, line[:38], (8, y + 24 + i * 24), cv2.FONT_HERSHEY_SIMPLEX,
                        0.55 if i == 0 else 0.48, colour if i == 0 else (70, 70, 70), 1,
                        cv2.LINE_AA)
        for c, p in enumerate(moments(person, result["tracks"], per_row)):
            if p["t"] not in cache:
                try:
                    cache[p["t"]] = read(p["t"])
                except Exception:  # noqa: BLE001 - a missing frame leaves a blank tile
                    cache[p["t"]] = None
            frame = cache[p["t"]]
            box, colour = (p["face"], GREY) if "face" in p else (p["body"], ORANGE)
            tile = _crop(frame, box, 0.25 if "face" in p else 0.05, size) \
                if frame is not None else np.full((size, size, 3), 200, np.uint8)
            cv2.rectangle(tile, (0, 0), (size - 1, size - 1), colour, 3)
            mm = f"{int(p['t'] // 60)}:{int(p['t'] % 60):02d}"
            cv2.putText(tile, mm, (4, size - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (255, 255, 255),
                        2, cv2.LINE_AA)
            cv2.putText(tile, mm, (4, size - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (0, 0, 0), 1,
                        cv2.LINE_AA)
            x = label_w + c * (size + pad)
            img[y:y + size, x:x + size] = tile
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 85])


def run(tracks_dir: Path, out_dir: Path, keys: list[str] | None = None,
        names_file: Path | None = None) -> int:
    tracks_dir, out_dir = Path(tracks_dir).expanduser(), Path(out_dir).expanduser()
    names_all = json.loads(Path(names_file).read_text())["names"] if names_file else {}
    files = sorted(f for f in tracks_dir.glob("*.tracks.json") if not f.name.startswith("."))
    for f in files:
        key = f.name[:-len(".tracks.json")]
        if keys and key not in keys:
            continue
        result = json.loads(f.read_text())
        names = {int(k.split("#")[1]): v["label"] for k, v in names_all.items()
                 if k.split("#")[0] == key and v.get("label")}
        sheet(result["video"], result, out_dir / f"{key}.jpg", names)
        print(json.dumps({"video": key, "sheet": str(out_dir / f"{key}.jpg")}), flush=True)
    return 0


# ---------------------------------------------------------------- one row per group

def group_rows(results: dict[str, dict], names: dict, top: int, named: bool = False
               ) -> list[dict]:
    """The groups (same person across videos) with the most screen time, biggest first.

    ``results``: video key -> tracks result; ``names``: ``faces cluster`` names. Only
    groups nobody is sure of (no name, or just a suggestion) unless ``named``."""
    groups: dict[int, dict] = {}
    for k, e in names.items():
        if e.get("faceless"):
            continue
        sure = e.get("name") and e.get("how") != "suggest"
        if sure and not named:
            continue
        v, person = k.split("#")
        if v not in results:
            continue
        g = groups.setdefault(e["group"], {"group": e["group"], "seconds": 0.0, "people": [],
                                           "names": {}, "guesses": {}})
        g["seconds"] += float(e.get("seconds") or 0)
        g["people"].append((float(e.get("seconds") or 0), v, int(person)))
        if sure:
            g["names"][e["name"]] = g["names"].get(e["name"], 0) + 1
        elif e.get("top"):
            n, s = e["top"][0]
            g["guesses"].setdefault(n, []).append(s)
    rows = sorted(groups.values(), key=lambda g: -g["seconds"])[:top]
    for g in rows:
        g["people"].sort(reverse=True)
        g["videos"] = sorted({v for _, v, _ in g["people"]})
        g["tapes"] = sorted({v.split("__")[0] for v in g["videos"]})
    return rows


def group_sheet(rows: list[dict], results: dict[str, dict], out: Path, title: str,
                per_row: int = 8, size: int = 96, frame_reader=None) -> None:
    """One row per group: the clearest face of each video the group is in (one tile
    per video, longest on screen first)."""
    from .engine import _cv2, video_frame

    cv2 = _cv2()
    read = frame_reader or video_frame
    label_w, pad = 330, 6
    img = np.full((44 + max(1, len(rows)) * (size + pad), label_w + per_row * (size + pad), 3),
                  250, np.uint8)
    cv2.putText(img, title[:110], (8, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (30, 30, 30), 1,
                cv2.LINE_AA)
    for r, g in enumerate(rows):
        y = 44 + r * (size + pad)
        if g["names"]:
            label = " / ".join(sorted(g["names"], key=lambda n: -g["names"][n]))
        else:
            label = "Who?"
        guess = ""
        if g["guesses"]:
            n = max(g["guesses"], key=lambda n: (len(g["guesses"][n]), max(g["guesses"][n])))
            guess = f"looks most like {n} ({max(g['guesses'][n]):.2f})"
        tapes = ", ".join(g["tapes"][:6]) + (" ..." if len(g["tapes"]) > 6 else "")
        lines = [f"G{g['group']}  {label}",
                 f"{g['seconds'] / 60:.0f} min in {len(g['videos'])} video(s)",
                 f"tapes {tapes}", guess]
        for i, line in enumerate(lines):
            cv2.putText(img, line[:42], (8, y + 20 + i * 20), cv2.FONT_HERSHEY_SIMPLEX,
                        0.55 if i == 0 else 0.44, (30, 30, 30) if i == 0 else (80, 80, 80), 1,
                        cv2.LINE_AA)
        seen, c = set(), 0
        for _, v, person in g["people"]:
            if v in seen or c >= per_row:
                continue
            seen.add(v)
            res = results[v]
            rep = next(p["rep"] for p in res["people"] if p["person"] == person)
            try:
                frame = read(res["video"], rep["t"])
            except Exception:  # noqa: BLE001 - a missing frame leaves a blank tile
                frame = None
            tile = _crop(frame, rep["box"], 0.25 if rep["kind"] == "face" else 0.05, size) \
                if frame is not None else np.full((size, size, 3), 200, np.uint8)
            cv2.rectangle(tile, (0, 0), (size - 1, size - 1), GREY, 3)
            tag = v.split("__")[-1].replace("_scene", " s")
            cv2.putText(tile, tag, (4, size - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.36,
                        (255, 255, 255), 2, cv2.LINE_AA)
            cv2.putText(tile, tag, (4, size - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.36, (0, 0, 0), 1,
                        cv2.LINE_AA)
            x = label_w + c * (size + pad)
            img[y:y + size, x:x + size] = tile
            c += 1
    out.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 85])


def run_groups(tracks_dir: Path, out_dir: Path, names_file: Path, top: int = 60,
               per_page: int = 20, named: bool = False) -> int:
    """Sheets of the biggest groups, ``per_page`` rows each, plus groups.json listing
    each row's videos (so a name given to a row can be applied to all of them)."""
    tracks_dir, out_dir = Path(tracks_dir).expanduser(), Path(out_dir).expanduser()
    names = json.loads(Path(names_file).expanduser().read_text())["names"]
    results = {f.name[:-len(".tracks.json")]: json.loads(f.read_text())
               for f in sorted(tracks_dir.glob("*.tracks.json")) if not f.name.startswith(".")}
    rows = group_rows(results, names, top, named)
    out_dir.mkdir(parents=True, exist_ok=True)
    pages = [rows[i:i + per_page] for i in range(0, len(rows), per_page)]
    for n, page in enumerate(pages, 1):
        out = out_dir / f"groups-{n:02d}.jpg"
        group_sheet(page, results, out,
                    f"People seen in several videos, by screen time (page {n} of {len(pages)})")
        print(json.dumps({"sheet": str(out), "groups": [g["group"] for g in page]}), flush=True)
    listing = [{"group": g["group"], "seconds": round(g["seconds"], 1), "names": g["names"],
                "people": [f"{v}#{p}" for _, v, p in g["people"]]} for g in rows]
    (out_dir / "groups.json").write_text(json.dumps(listing, indent=1))
    return 0
