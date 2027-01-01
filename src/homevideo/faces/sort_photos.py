"""Sort new photos into the site's photo classes without Immich.

The site hides clutter from the photo view (``serve --photo-classes FILE``): repeats,
screenshots, documents and receipts, photos of things. The first sort used Immich's
CLIP vectors. ``homevideo faces sort-photos`` sorts the photos added since then with
the same CLIP model (ViT-B-32, OpenAI weights, as ONNX) and the same rules, and
merges them into the classes file. Photos already in the file keep their category.

Run it after ``faces add-photos``. It reads faces.db (never writes it) and needs a
state file made by the first sort (``--state``): the CLIP vector of every sorted photo
(to find repeats across days) and the small classifier that turns a vector into
photo / document / screen / thing / food / pet. New vectors are added to the state.

Rules, in order (as the first sort):

1. Screenshots: marked "Screenshot" by the iPhone; or no camera make and a PNG, or
   exactly an iPhone/iPad screen size; or no camera make and screen-like (> 0.6).
2. A RAW file (.RW2 ...) with a JPEG/HEIC of the same name in its folder: Duplicates.
3. Documents & receipts: document-like > 0.6 unless a named person's face is large,
   or > 0.8 with only small faces.
4. Other: almost black or blank (no faces); thing-like > 0.7 without a real face.
5. Everything else is Essential (food and pets included; "unsure" stays Essential).
6. Repeats: photos next to each other in time with CLIP cosine >= 0.95 within
   120 s, or >= 0.93 within 5 s, form a group; the best one stays, the rest are
   Duplicates. A new photo next to an old one joins the old one's group, and an old
   photo that is shown is never pushed out by a new one.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

from ..tools import find_tool

CATS = ("Essential", "Duplicates", "Screenshots", "Documents & receipts", "Other")
CLASSES = ("photo", "doc", "screen", "thing", "food", "pet")  # classifier outputs
RAW_EXT = {".rw2", ".cr2", ".cr3", ".nef", ".arw", ".dng", ".orf", ".raf"}
SCREEN = {(1179, 2556), (828, 1792), (1284, 2778), (1206, 2622), (1170, 2532), (750, 1334),
          (1125, 2436), (640, 1136), (1242, 2688), (1080, 1920), (1290, 2796), (1320, 2868),
          (1242, 2208), (1536, 2048), (1640, 2360), (2048, 2732), (1668, 2388), (1620, 2160)}
MEAN = (0.48145466, 0.4578275, 0.40821073)
STD = (0.26862954, 0.26130258, 0.27577711)
EDGE = 1440  # pictures are read at this size, like Immich's preview


# ---------------------------------------------------------------- reading pictures

def load_picture(path: str | Path, edge: int = EDGE):
    """The picture upright as RGB, at most ``edge`` px on its long side. HEIC through
    pillow-heif when installed; otherwise HEIC and RAW go through ``sips`` on a Mac,
    else ffmpeg, as the face engine does (``homevideo.pictures``)."""
    from PIL import Image, ImageOps

    from ..pictures import convert_to_jpeg, missing_reader_hint, register_heif

    def fit(im):
        im = ImageOps.exif_transpose(im).convert("RGB")
        im.thumbnail((edge, edge), Image.BICUBIC)
        return im

    register_heif()
    try:
        with Image.open(path) as im:
            return fit(im)
    except Exception as exc:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "pic.jpg"
            if not convert_to_jpeg(path, out, edge=edge):
                hint = missing_reader_hint(path)
                raise OSError(f"cannot read {Path(path).name}"
                              + (f" ({hint})" if hint else "")) from exc
            with Image.open(out) as im:
                return fit(im)


def clip_input(im):
    """CLIP's own preparation: shortest side to 224 (bicubic), centre 224 x 224,
    normalised. Returns a float32 array 3 x 224 x 224."""
    import numpy as np
    from PIL import Image

    w, h = im.size
    s = 224 / min(w, h)
    im = im.resize((max(224, round(w * s)), max(224, round(h * s))), Image.BICUBIC)
    w, h = im.size
    left, top = (w - 224) // 2, (h - 224) // 2
    im = im.crop((left, top, left + 224, top + 224))
    a = (np.asarray(im, np.float32) / 255.0 - np.array(MEAN, np.float32)) / np.array(STD, np.float32)
    return a.transpose(2, 0, 1)


class Clip:
    """CLIP ViT-B-32 picture half (``visual.onnx``, input ``pixel_values``)."""

    def __init__(self, model: Path, threads: int = 2):
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = threads
        self.session = ort.InferenceSession(str(model), opts, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name

    def embed(self, pictures) -> "np.ndarray":
        import numpy as np

        x = np.stack([clip_input(p) for p in pictures]).astype(np.float32)
        out = self.session.run(None, {self.input: x})[0]
        return out / np.linalg.norm(out, axis=1, keepdims=True)


def brightness(im) -> tuple[float, float]:
    from PIL import ImageStat

    small = im.convert("L")
    small.thumbnail((64, 64))
    st = ImageStat.Stat(small)
    return st.mean[0], st.stddev[0]


def sharpness(im) -> float:
    """Edge strength on a thumbnail (as the first sort measured it)."""
    from PIL import ImageFilter, ImageStat

    small = im.convert("L")
    small.thumbnail((250, 250))
    return ImageStat.Stat(small.filter(ImageFilter.FIND_EDGES)).var[0] ** 0.5


def camera_tags(paths: list[str], exiftool: str | None = None) -> dict[str, dict]:
    """path -> {"make", "screenshot"} from exiftool (batches of 200)."""
    tool = exiftool or find_tool("exiftool")
    out: dict[str, dict] = {}
    if not tool:
        return out
    for i in range(0, len(paths), 200):
        chunk = paths[i:i + 200]
        try:
            run = subprocess.run([tool, "-json", "-q", "-q", "-Make", "-ImageDescription",
                                  "-Description", "-UserComment", *chunk],
                                 capture_output=True, text=True, stdin=subprocess.DEVNULL)
        except OSError:
            return out
        try:
            rows = json.loads(run.stdout or "[]")
        except ValueError:
            rows = []
        for row in rows:
            marks = [str(row.get(t) or "").strip() for t in
                     ("ImageDescription", "Description", "UserComment")]
            make = str(row.get("Make") or "").strip() or None
            out[row.get("SourceFile")] = {"make": make,
                                          "screenshot": "Screenshot" in marks or make == "Screenshot"}
    return out


# ---------------------------------------------------------------- state

class State:
    """CLIP vectors of sorted photos plus the classifier (one .npz file)."""

    def __init__(self, ids, vectors, weights, bias):
        import numpy as np

        self.ids = np.asarray(ids, np.int64)
        self.vectors = np.asarray(vectors, np.float16)
        self.weights = np.asarray(weights, np.float32)
        self.bias = np.asarray(bias, np.float32)
        self.row = {int(m): i for i, m in enumerate(self.ids)}

    @classmethod
    def load(cls, path: Path) -> "State":
        import numpy as np

        with np.load(path) as z:
            return cls(z["ids"], z["vectors"], z["weights"], z["bias"])

    def save(self, path: Path) -> None:
        import numpy as np

        path = Path(path)
        tmp = path.with_name(path.name + ".part.npz")
        np.savez(tmp, ids=self.ids, vectors=self.vectors, weights=self.weights, bias=self.bias)
        tmp.replace(path)

    def vector(self, mid: int):
        i = self.row.get(int(mid))
        return None if i is None else self.vectors[i].astype("float32")

    def add(self, mid: int, vec) -> None:
        import numpy as np

        if int(mid) in self.row:
            self.vectors[self.row[int(mid)]] = vec
            return
        self.row[int(mid)] = len(self.ids)
        self.ids = np.append(self.ids, np.int64(mid))
        self.vectors = np.vstack([self.vectors, np.asarray(vec, np.float16)[None, :]])

    def probabilities(self, vec):
        import numpy as np

        z = np.asarray(vec, np.float32) @ self.weights + self.bias
        z = z - z.max()
        p = np.exp(z)
        return p / p.sum()


# ---------------------------------------------------------------- rules

def screenshot_reason(photo: dict) -> str:
    w, h = photo.get("w") or 0, photo.get("h") or 0
    dims = (min(w, h), max(w, h))
    if photo.get("screenshot"):
        return "apple"
    if photo.get("make") is None and str(photo["path"]).lower().endswith(".png"):
        return "screen"
    if photo.get("make") is None and dims in SCREEN:
        return "screen"
    return ""


def classify(photo: dict, probs) -> tuple[str, str]:
    """(category, why) for one photo, before repeats are looked at."""
    shot = screenshot_reason(photo)
    if shot == "apple":
        return "Screenshots", "Marked a screenshot by the iPhone"
    if shot:
        return "Screenshots", "Saved from a screen, not taken with a camera"
    if probs is None:
        return "Essential", ""
    c = max(range(len(probs)), key=lambda k: probs[k])
    named, faces, maxface = photo.get("named", 0), photo.get("faces", 0), photo.get("maxface", 0.0)
    keepface = named > 0 or (faces > 0 and maxface > 0.01)
    p = [float(x) for x in probs]
    if c == 2 and p[2] > 0.6 and photo.get("make") is None and not keepface:
        return "Screenshots", "Saved from a screen, not taken with a camera"
    if c == 1 and ((p[1] > 0.6 and not (named > 0 and maxface > 0.02))
                   or (p[1] > 0.8 and maxface < 0.03)):
        return "Documents & receipts", "Looks like a document, card or receipt"
    mean, sd = photo.get("bright", (-1.0, -1.0))
    if mean >= 0 and (mean < 14 or sd < 6) and faces == 0:
        return "Other", "Blank or very dark"
    if c == 3 and p[3] > 0.7 and not keepface:
        return "Other", "Looks like a photo of a thing (product, furniture, label)"
    return "Essential", ""


def quality(photo: dict) -> float:
    return (3 * photo.get("named", 0) + min(photo.get("faces", 0), 6)
            + math.log1p(photo.get("sharp", 0.0))
            + 0.3 * math.log1p((photo.get("w") or 0) * (photo.get("h") or 0) / 1e6)
            + (0.5 if Path(photo["path"]).suffix.lower() not in RAW_EXT else 0))


def _seconds(taken: str | None) -> float | None:
    """Seconds from 1970 of a stored wall-clock time (earlier dates are negative);
    None when there is no usable date."""
    if not taken:
        return None
    try:
        when = dt.datetime.fromisoformat(taken.replace("+00", "").split(".")[0])
    except ValueError:
        return None
    return (when.replace(tzinfo=None) - dt.datetime(1970, 1, 1)).total_seconds()


def similar(cos: float, gap: float) -> bool:
    return (cos >= 0.95 and gap <= 120) or (cos >= 0.93 and gap <= 5)


# ---------------------------------------------------------------- the run

def _new_photos(db, known: set[int]) -> list[dict]:
    rows = db.execute("""SELECT id, path, taken_at, width, height FROM media
                         WHERE kind = 'image' AND hidden = 0
                           AND (library IS NULL OR library NOT LIKE 'Tape%')
                         ORDER BY taken_at, path""").fetchall()
    return [{"id": r[0], "path": r[1], "taken_at": r[2], "w": r[3], "h": r[4]}
            for r in rows if r[0] not in known]


def _faces(db, ids: list[int]) -> dict[int, dict]:
    out: dict[int, dict] = {}
    for i in range(0, len(ids), 500):
        chunk = ids[i:i + 500]
        for mid, name, hidden, x1, y1, x2, y2 in db.execute(
                f"""SELECT f.media_id, p.name, p.hidden, f.x1, f.y1, f.x2, f.y2
                    FROM face f LEFT JOIN person p ON p.id = f.person_id
                    WHERE f.deleted_at IS NULL AND f.kind = 'face'
                      AND f.media_id IN ({','.join('?' * len(chunk))})""", chunk):
            d = out.setdefault(mid, {"faces": 0, "named": 0, "maxface": 0.0})
            d["faces"] += 1
            if name and not hidden:
                d["named"] += 1
            d["maxface"] = max(d["maxface"], abs((x2 - x1) * (y2 - y1)))
    return out


def _in_window(window: str | None) -> bool:
    if not window:
        return True
    from .scan import in_window, parse_window

    return in_window(parse_window(window))


def write_classes(path: Path, data: dict, keep: int = 3) -> None:
    """Write the classes file in one step (the site may read it at any moment), after
    a dated copy of the old one (the newest ``keep`` copies are kept)."""
    path = Path(path)
    if path.exists():
        stamp = time.strftime("%Y%m%d-%H%M%S")
        backup = path.with_name(f"{path.name}.bak-{stamp}")
        shutil.copy2(path, backup)
        old = sorted(path.parent.glob(f"{path.name}.bak-*"))
        for extra in old[:-keep]:
            extra.unlink(missing_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=path.name, suffix=".part")
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh)
    os.chmod(name, 0o644)
    os.replace(name, path)


def run(db_path: Path, classes_path: Path, state_path: Path, model: Path | None, *,
        limit: int | None = None, window: str | None = None, dry_run: bool = False,
        clip=None, exiftool: str | None = None, log=print) -> int:
    """Sort the photos in faces.db that the classes file doesn't have yet."""
    from .store import FaceStore

    classes = json.loads(Path(classes_path).read_text())
    known = {int(k) for k in classes if k.isdigit()}
    state = State.load(state_path)
    store = FaceStore(db_path, read_only=True)  # never changes faces.db
    with store.connect() as db:
        photos = _new_photos(db, known)
        if limit:
            photos = photos[:limit]
        faces = _faces(db, [p["id"] for p in photos])
        old_rows = db.execute("""SELECT id, path, taken_at FROM media WHERE kind = 'image'
                                 AND hidden = 0""").fetchall()
    log(json.dumps({"event": "new photos", "count": len(photos)}))
    if not photos:
        return 0
    if clip is None:
        if model is None:
            raise SystemExit("--model (CLIP visual.onnx) is needed")
        clip = Clip(model)
    done: list[dict] = []
    errors = 0
    tags: dict[str, dict] = {}
    for n, photo in enumerate(photos):
        if not _in_window(window):  # checked before any NAS read, the tags too
            log(json.dumps({"event": "outside the time window: stopping", "done": len(done)}))
            break
        if n % 200 == 0:  # camera tags for the next 200, read as needed
            tags = camera_tags([p["path"] for p in photos[n:n + 200]], exiftool)
        photo.update(faces.get(photo["id"], {"faces": 0, "named": 0, "maxface": 0.0}))
        photo.update(tags.get(photo["path"], {"make": None, "screenshot": False}))
        vec = None
        try:
            im = load_picture(photo["path"])
            if not photo.get("w") or not photo.get("h"):
                photo["w"], photo["h"] = im.size
            photo["bright"] = brightness(im)
            photo["sharp"] = sharpness(im)
            vec = clip.embed([im])[0]
        except Exception as exc:  # unreadable: rules only, stays visible
            errors += 1
            log(json.dumps({"event": "not read", "path": photo["path"], "error": str(exc)[:200]}))
        photo["vec"] = vec
        cat, why = classify(photo, None if vec is None else state.probabilities(vec))
        photo["cat"], photo["why"] = cat, why
        photo["group"], photo["best"] = None, True
        done.append(photo)

    if not done:
        return 0
    # RAW files with a picture of the same name beside them
    by_stem: dict[tuple[str, str], list[dict]] = {}
    for p in done:
        by_stem.setdefault((os.path.dirname(p["path"]), Path(p["path"]).stem.upper()), []).append(p)
    old_by_stem: dict[tuple[str, str], int] = {}
    for mid, path, _ in old_rows:
        if Path(path).suffix.lower() not in RAW_EXT:
            old_by_stem.setdefault((os.path.dirname(path), Path(path).stem.upper()), mid)
    for p in done:
        if Path(p["path"]).suffix.lower() not in RAW_EXT:
            continue
        key = (os.path.dirname(p["path"]), Path(p["path"]).stem.upper())
        sib = next((q for q in by_stem.get(key, []) if Path(q["path"]).suffix.lower() not in RAW_EXT),
                   None)
        sib_id = sib["id"] if sib else old_by_stem.get(key)
        if sib_id is not None and sib_id != p["id"]:
            sib_path = sib["path"] if sib else next(r[1] for r in old_rows if r[0] == sib_id)
            p.update(cat="Duplicates", best=False, group=sib_id, raw=sib_id,
                     sib_name=os.path.basename(sib_path))

    _repeats(done, old_rows, classes, state, log)
    _raw_groups(done, classes)

    for p in done:
        if p["vec"] is not None:
            state.add(p["id"], p["vec"])
    counts: dict[str, int] = {}
    for p in done:
        counts[p["cat"]] = counts.get(p["cat"], 0) + 1
    log(json.dumps({"event": "sorted", "count": len(done), "not_read": errors, **counts}))
    if dry_run:
        for p in done:
            log(json.dumps({"id": p["id"], "path": p["path"], "cat": p["cat"], "why": p["why"]}))
        return 0
    for p in done:
        classes[str(p["id"])] = {"cat": p["cat"], "why": p["why"], "group": p["group"],
                                 "best": p["best"]}
    meta = classes.setdefault("_meta", {})
    meta["updated"] = time.strftime("%Y-%m-%d %H:%M")
    meta["sorted_by_sort_photos"] = meta.get("sorted_by_sort_photos", 0) + len(done)
    state.save(state_path)
    write_classes(classes_path, classes)
    return 0


def _raw_groups(done: list[dict], classes: dict) -> None:
    """A RAW copy shares its picture's group (after repeats are decided), so the site
    shows them together; a picture with no group yet heads one of its own."""
    new = {p["id"]: p for p in done}
    for p in done:
        sib_id = p.get("raw")
        if sib_id is None:
            continue
        sib = new.get(sib_id) or classes.get(str(sib_id))
        if sib is None:
            kept = True
        else:
            if sib.get("group") is None:
                sib["group"] = sib_id
            p["group"] = sib["group"]
            kept = bool(sib.get("best", True))
        p["why"] = f"RAW copy of {p['sib_name']}" + (" (that one is kept)" if kept else "")


def _repeats(done: list[dict], old_rows, classes: dict, state: State, log) -> None:
    """Group new photos with their neighbours in time (see rule 6)."""
    new = {p["id"]: p for p in done if p["vec"] is not None and not p.get("raw")
           and _seconds(p["taken_at"]) is not None}  # undated photos are never repeats
    if not new:
        return
    times = sorted(_seconds(p["taken_at"]) for p in new.values())
    lo, hi = times[0] - 120, times[-1] + 120
    old = []
    for mid, path, taken in old_rows:
        if mid in new:
            continue
        t = _seconds(taken)
        entry = classes.get(str(mid))
        if t is not None and lo <= t <= hi and entry and not str(entry.get("why", "")).startswith("RAW copy"):
            vec = state.vector(mid)
            if vec is not None:
                old.append({"id": mid, "path": path, "taken_at": taken, "vec": vec,
                            "cat": entry["cat"], "old": True, "entry": entry})
    seq = sorted(list(new.values()) + old, key=lambda p: (_seconds(p["taken_at"]), p["path"]))
    chains, cur = [], [seq[0]]
    for a, b in zip(seq, seq[1:]):
        ta, tb = _seconds(a["taken_at"]), _seconds(b["taken_at"])
        cos = float(a["vec"] @ b["vec"])
        same_side = (a["cat"] == "Essential" or (a.get("old") and a["cat"] == "Duplicates")) == \
                    (b["cat"] == "Essential" or (b.get("old") and b["cat"] == "Duplicates"))
        if similar(cos, tb - ta) and same_side:
            cur.append(b)
        else:
            chains.append(cur)
            cur = [b]
    chains.append(cur)
    for chain in chains:
        fresh = [p for p in chain if not p.get("old")]
        if len(chain) < 2 or not fresh:
            continue
        olds = [p for p in chain if p.get("old")]
        if olds:
            # Join the old photos' group; the photo kept there stays kept.
            group = next((p["entry"].get("group") for p in olds if p["entry"].get("group")), None)
            if group is None:
                shown = [p for p in olds if p["entry"].get("best", True)]
                group = (shown or olds)[0]["id"]
                if not any(p["entry"].get("group") for p in olds):
                    for p in olds:  # an old photo that had no group becomes its head
                        p["entry"]["group"] = group
            best_name = os.path.basename(next((r[1] for r in old_rows if r[0] == group), "another"))
            for p in fresh:
                p["group"], p["best"] = group, False
                if p["cat"] == "Essential":
                    p["cat"], p["why"] = "Duplicates", f"Similar shot; {best_name} is kept"
            continue
        best = max(fresh, key=quality)
        for p in fresh:
            p["group"] = best["id"]
            if p is best:
                continue
            p["best"] = False
            if p["cat"] == "Essential":
                p["cat"], p["why"] = "Duplicates", f"Similar shot; {os.path.basename(best['path'])} is kept"
