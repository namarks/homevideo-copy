"""``homevideo faces scan``: look at every video about once a second, keep what was seen.

This is the slow part of following people through the family videos (hours
for the whole archive), so it does one thing and saves everything the later,
fast steps need, which can then be re-run and re-tuned without decoding any
video again:

* every face: frame, box, five landmarks, detection score, sharpness of the
  aligned crop, and its fingerprint (buffalo_l; also AdaFace with
  ``--adaface``, plus AdaFace's own quality number);
* every person (whole body) with ``--bodies``: frame, box, score and a
  clothing/build vector (OSNet), so someone seen only from behind can be
  linked to their face elsewhere in the same video;
* how much each frame's colours differ from the previous one, to find shots.

One ``<key>.npz`` (arrays, vectors as float16) and ``<key>.json`` (what was
read, with which models, how long it took) per video, written atomically. A
video whose file (size, mtime) and settings are unchanged is skipped, so the
scan can stop and resume at any point. ``--window 08:00-22:00`` keeps the NAS
quiet at night: outside the window no new video is started; the scan waits.

It reads the videos and writes only under ``--out``; the faces database is
not touched (``faces tracks`` and ``faces import-tracks`` do that later).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

SCAN_VERSION = 2
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".dv"}

_WORKER: dict = {}


# ---------------------------------------------------------------- inputs

def find_videos(inputs: list[str]) -> list[Path]:
    out: list[Path] = []
    for item in inputs:
        p = Path(item).expanduser()
        if p.is_dir():
            out += sorted(q for q in p.rglob("*") if q.suffix.lower() in VIDEO_EXTS
                          and not q.name.startswith("."))
        elif p.suffix.lower() == ".txt":
            out += [Path(line.strip()) for line in p.read_text().splitlines() if line.strip()]
        else:
            out.append(p)
    seen, unique = set(), []
    for p in out:
        if str(p) not in seen:
            seen.add(str(p))
            unique.append(p)
    return unique


def video_key(path: Path) -> str:
    """``<folder>__<stem>``, safe as a file name: family-scenes keeps one folder per tape."""
    raw = f"{path.parent.name}__{path.stem}"
    return re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("_")


def probe(path: str) -> dict:
    """Display width/height (even, sample aspect applied), duration, field order."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height,sample_aspect_ratio,field_order:format=duration",
         "-of", "json", path],
        check=True, capture_output=True, text=True, stdin=subprocess.DEVNULL).stdout
    data = json.loads(out)
    s = data["streams"][0]
    w, h = int(s["width"]), int(s["height"])
    sar = s.get("sample_aspect_ratio") or "1:1"
    try:
        num, den = (int(x) for x in sar.split(":"))
        ratio = num / den if num and den else 1.0
    except ValueError:
        ratio = 1.0
    return {"width": int(w * ratio) // 2 * 2, "height": h // 2 * 2,
            "coded": [w, h], "sar": sar, "field_order": s.get("field_order"),
            "duration": float(data.get("format", {}).get("duration") or 0)}


def frames(path: str, fps: float, info: dict | None = None):
    """(seconds, BGR frame) ``fps`` times a second from one ffmpeg, deinterlaced
    where the stream says it is interlaced (combing hurts moving faces).

    ``round=up`` makes frame ``i`` the one a player (and ``engine.video_frame``)
    shows at ``i / fps`` seconds; ffmpeg's default rounding is half a frame
    period later, which put boxes 0.5 s off at one frame a second."""
    import numpy as np

    info = info or probe(path)
    width, height = info["width"], info["height"]
    vf = (f"bwdif=mode=send_frame:deint=interlaced,fps=fps={fps}:round=up,"
          f"scale={width}:{height},setsar=1")
    proc = subprocess.Popen(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", path, "-an", "-sn", "-vf", vf,
         "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
        stdout=subprocess.PIPE, stdin=subprocess.DEVNULL)
    size = width * height * 3
    i = 0
    finished = False
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield i / fps, np.frombuffer(buf, np.uint8).reshape(height, width, 3)
            i += 1
        finished = True
    finally:
        proc.stdout.close()
        if not finished:
            proc.kill()  # the caller stopped early
        code = proc.wait()
    # Reached only when ffmpeg ran to the end: a decoder failure must not pass for a
    # complete scan (it would be skipped as done on every later run).
    if code != 0:
        raise RuntimeError(f"ffmpeg failed on {path} (exit {code}) after {i} frames")


# ---------------------------------------------------------------- per frame

def colour_hist(img):
    from .engine import _cv2

    cv2 = _cv2()
    small = cv2.resize(img, (64, 48), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_BGR2HSV)
    hist = cv2.calcHist([hsv], [0, 1], None, [16, 8], [0, 180, 0, 256])
    return cv2.normalize(hist, hist).flatten()


def hist_distance(a, b) -> float:
    from .engine import _cv2

    cv2 = _cv2()
    return float(cv2.compareHist(a, b, cv2.HISTCMP_BHATTACHARYYA))


def sharpness(crop) -> float:
    """Variance of the Laplacian of a grey aligned crop: low = blurred."""
    from .engine import _cv2

    cv2 = _cv2()
    grey = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(grey, cv2.CV_32F).var())


class Scanner:
    """The models, loaded once per worker process."""

    def __init__(self, models: Path, provider: str = "cpu", adaface: bool = False,
                 bodies: bool = False, threads: int = 0):
        from . import engine as eng
        from .engine import FaceEngine, Recognizer, find_model

        eng.THREADS = threads
        root = Path(models).expanduser()
        face_root = root / "buffalo_l" if (root / "buffalo_l").is_dir() else root
        self.faces = FaceEngine(face_root, provider)
        self.models = {"faces": "buffalo_l"}
        self.adaface = None
        if adaface:
            path = find_model(root / "adaface", ("adaface_ir101_webface12m.onnx",
                                                 "adaface_ir101_webface4m.onnx",
                                                 "adaface_ir50_ms1mv2.onnx", "model.onnx"))
            self.adaface = Recognizer(path, self.faces.providers, swap_rb=True)  # CVLFace export: RGB
            self.models["adaface"] = path.name
        self.bodies = None
        if bodies:
            from .bodies import BodyEngine

            self.bodies = BodyEngine(root, provider)
            self.models["bodies"] = "yolox+osnet"

    def scan(self, path: str, fps: float, threshold: float, body_threshold: float,
             progress=None) -> tuple[dict, dict]:
        import numpy as np

        from .engine import norm_crop

        info = probe(path)
        times, dists = [], []
        F = {k: [] for k in ("frame", "box", "kps", "score", "sharp", "vec", "vec2", "q2")}
        B = {k: [] for k in ("frame", "box", "score", "vec")}
        prev = None
        for n, (t, img) in enumerate(frames(path, fps, info)):
            h, w = img.shape[:2]
            hist = colour_hist(img)
            dists.append(1.0 if prev is None else hist_distance(prev, hist))
            prev = hist
            times.append(t)
            faces = self.faces.detector.detect(img, threshold)
            if faces:
                crops = [norm_crop(img, f.kps) for f in faces]
                vecs = self.faces.recognizer.embed_crops(crops)
                if self.adaface is not None:
                    vecs2 = self.adaface.embed_crops(crops)
                    norms2 = self.adaface.last_norms
                for i, (f, crop) in enumerate(zip(faces, crops)):
                    x1, y1, x2, y2 = f.box
                    F["frame"].append(n)
                    F["box"].append([x1 / w, y1 / h, x2 / w, y2 / h])
                    F["kps"].append((np.asarray(f.kps) / [w, h]).reshape(-1))
                    F["score"].append(f.score)
                    F["sharp"].append(sharpness(crop))
                    F["vec"].append(vecs[i])
                    if self.adaface is not None:
                        F["vec2"].append(vecs2[i])
                        F["q2"].append(norms2[i])
            if self.bodies is not None:
                for b, vec in self.bodies.analyze(img, body_threshold):
                    x1, y1, x2, y2 = b.box
                    B["frame"].append(n)
                    B["box"].append([x1 / w, y1 / h, x2 / w, y2 / h])
                    B["score"].append(b.score)
                    B["vec"].append(vec)
            if progress:
                progress(n)

        def arr(values, dtype, shape):
            if values:
                return np.asarray(values, dtype).reshape(shape)
            return np.zeros((0, *shape[1:]), dtype)

        arrays = {
            "times": np.asarray(times, np.float32),
            "hist_dist": np.asarray(dists, np.float32),
            "f_frame": arr(F["frame"], np.int32, (-1,)),
            "f_box": arr(F["box"], np.float32, (-1, 4)),
            "f_kps": arr(F["kps"], np.float32, (-1, 10)),
            "f_score": arr(F["score"], np.float32, (-1,)),
            "f_sharp": arr(F["sharp"], np.float32, (-1,)),
            "f_vec": arr(F["vec"], np.float16, (-1, 512)),
            "b_frame": arr(B["frame"], np.int32, (-1,)),
            "b_box": arr(B["box"], np.float32, (-1, 4)),
            "b_score": arr(B["score"], np.float32, (-1,)),
            "b_vec": arr(B["vec"], np.float16, (-1, 512)),
        }
        if self.adaface is not None:
            arrays["f_vec2"] = arr(F["vec2"], np.float16, (-1, 512))
            arrays["f_q2"] = arr(F["q2"], np.float32, (-1,))
        meta = {"frames": len(times), "faces": len(F["frame"]), "bodies": len(B["frame"]),
                "width": info["width"], "height": info["height"],
                "duration": info["duration"], "field_order": info["field_order"]}
        return arrays, meta


# ---------------------------------------------------------------- driver

def settings_of(fps, threshold, body_threshold, adaface, bodies) -> dict:
    return {"version": SCAN_VERSION, "fps": fps, "threshold": threshold,
            "body_threshold": body_threshold if bodies else None,
            "adaface": bool(adaface), "bodies": bool(bodies)}


def is_done(out_dir: Path, video: Path, settings: dict) -> bool:
    key = video_key(video)
    meta_file, npz = out_dir / f"{key}.json", out_dir / f"{key}.npz"
    if not (meta_file.exists() and npz.exists()):
        return False
    try:
        meta = json.loads(meta_file.read_text())
        st = video.stat()
    except (OSError, ValueError):
        return False
    return (meta.get("video") == str(video) and meta.get("settings") == settings
            and meta.get("size") == st.st_size
            and int(meta.get("mtime", -1)) == int(st.st_mtime))


def check_keys(videos: list[Path], out_dir: Path) -> None:
    """Two videos must never share a result file: refuse inputs whose keys collide
    with each other, or with a scan of a different video already in ``out_dir``."""
    seen: dict[str, Path] = {}
    clashes = []
    for v in videos:
        key = video_key(v)
        if key in seen and str(seen[key]) != str(v):
            clashes.append(f"{seen[key]} and {v} -> {key}")
            continue
        seen[key] = v
        meta_file = out_dir / f"{key}.json"
        if meta_file.exists():
            try:
                other = json.loads(meta_file.read_text()).get("video")
            except ValueError:
                other = None
            if other and other != str(v):
                clashes.append(f"{other} (already scanned) and {v} -> {key}")
    if clashes:
        raise SystemExit("these videos would share a scan file; rename or scan them "
                         "into separate --out folders:\n  " + "\n  ".join(clashes))


def _init_worker(models, provider, adaface, bodies, threads):
    _WORKER["scanner"] = Scanner(Path(models), provider, adaface, bodies, threads)


def _scan_one(video: str, out_dir: str, settings: dict) -> dict:
    import numpy as np

    scanner = _WORKER["scanner"]
    path, out = Path(video), Path(out_dir)
    key = video_key(path)
    started = time.time()
    st = path.stat()
    arrays, meta = scanner.scan(video, settings["fps"], settings["threshold"],
                                settings["body_threshold"] or 0.4)
    tmp = out / f".{key}.tmp.npz"
    np.savez_compressed(tmp, **arrays)
    os.replace(tmp, out / f"{key}.npz")
    meta.update({"video": str(path), "key": key, "size": st.st_size, "mtime": int(st.st_mtime),
                 "settings": settings, "models": scanner.models,
                 "seconds": round(time.time() - started, 1),
                 "scanned_at": dt.datetime.now().isoformat(timespec="seconds")})
    tmpj = out / f".{key}.tmp.json"
    tmpj.write_text(json.dumps(meta, indent=1))
    os.replace(tmpj, out / f"{key}.json")
    return meta


def parse_window(text: str | None):
    if not text:
        return None
    a, b = text.split("-")
    start = dt.time.fromisoformat(a.strip())
    end = dt.time.fromisoformat(b.strip())
    return start, end


def in_window(window, now: dt.datetime | None = None) -> bool:
    if window is None:
        return True
    now = now or dt.datetime.now()
    start, end = window
    t = now.time()
    return start <= t < end if start < end else (t >= start or t < end)


def wait_for_window(window, log) -> None:
    announced = False
    while not in_window(window):
        if not announced:
            log({"event": "quiet hours: waiting", "until": window[0].isoformat()})
            announced = True
        time.sleep(60)
    if announced:
        log({"event": "quiet hours over: resuming"})


def run(inputs: list[str], models: Path, out_dir: Path, fps: float = 1.0,
        threshold: float = 0.5, adaface: bool = False, bodies: bool = False,
        body_threshold: float = 0.4, jobs: int = 1, threads: int = 0,
        provider: str = "cpu", window: str | None = None, limit: int | None = None) -> int:
    from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait

    out = Path(out_dir).expanduser()
    out.mkdir(parents=True, exist_ok=True)
    settings = settings_of(fps, threshold, body_threshold, adaface, bodies)
    videos = find_videos(inputs)
    check_keys(videos, out)
    todo = [v for v in videos if not is_done(out, v, settings)]
    if limit:
        todo = todo[:limit]
    win = parse_window(window)
    status_file = out / "scan-status.json"
    stats = {"total": len(videos), "already_done": len(videos) - len(todo), "todo": len(todo),
             "done": 0, "failed": 0, "video_seconds": 0.0, "started": time.time()}

    def log(record: dict) -> None:
        record = {"at": dt.datetime.now().isoformat(timespec="seconds"), **record}
        print(json.dumps(record), flush=True)
        with open(out / "scan.log", "a") as fh:
            fh.write(json.dumps(record) + "\n")

    def write_status(current) -> None:
        elapsed = time.time() - stats["started"]
        rate = stats["video_seconds"] / elapsed if elapsed > 0 else 0
        left = stats["todo"] - stats["done"] - stats["failed"]
        status = {**stats, "running": sorted(current), "elapsed_s": round(elapsed),
                  "video_seconds_per_second": round(rate, 2), "videos_left": left,
                  "updated": dt.datetime.now().isoformat(timespec="seconds")}
        tmp = status_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(status, indent=1))
        os.replace(tmp, status_file)

    log({"event": "start", **{k: stats[k] for k in ("total", "already_done", "todo")},
         "settings": settings, "jobs": jobs, "threads": threads})
    if not todo:
        write_status([])
        return 0
    pending = list(todo)
    running: dict = {}
    with ProcessPoolExecutor(max_workers=jobs, initializer=_init_worker,
                             initargs=(str(models), provider, adaface, bodies, threads)) as pool:
        while pending or running:
            while pending and len(running) < jobs:
                wait_for_window(win, log)
                video = pending.pop(0)
                running[pool.submit(_scan_one, str(video), str(out), settings)] = video
            write_status([str(v) for v in running.values()])
            finished, _ = wait(list(running), return_when=FIRST_COMPLETED)
            for fut in finished:
                video = running.pop(fut)
                try:
                    meta = fut.result()
                    stats["done"] += 1
                    stats["video_seconds"] += meta["duration"]
                    log({"event": "done", "video": str(video), "frames": meta["frames"],
                         "faces": meta["faces"], "bodies": meta["bodies"],
                         "seconds": meta["seconds"]})
                except Exception as exc:  # noqa: BLE001 - one bad file must not stop the scan
                    stats["failed"] += 1
                    log({"event": "failed", "video": str(video), "error": repr(exc)[:500]})
    write_status([])
    log({"event": "finished", "done": stats["done"], "failed": stats["failed"]})
    return 0 if not stats["failed"] else 1


def load(out_dir: Path, key: str) -> tuple[dict, dict]:
    """(arrays as float32 numpy, meta) for one scanned video."""
    import numpy as np

    out = Path(out_dir)
    meta = json.loads((out / f"{key}.json").read_text())
    with np.load(out / f"{key}.npz") as z:
        arrays = {k: (z[k].astype(np.float32) if z[k].dtype == np.float16 else z[k])
                  for k in z.files}
    return arrays, meta


if __name__ == "__main__":  # pragma: no cover
    sys.exit(2)
