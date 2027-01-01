"""Find faces and fingerprint them with InsightFace's buffalo_l models, natively.

buffalo_l is the face model Immich uses: SCRFD (``det_10g.onnx``) finds faces
and five landmarks, ArcFace (``w600k_r50.onnx``) turns each face, aligned on its
landmarks, into 512 numbers. Two faces of the same person have fingerprints
pointing the same way (cosine similarity near 1).

The pre- and post-processing below follows InsightFace's own Python package
(MIT licensed): letterbox to 640x640, (x - 127.5) / 128 for the detector, the
five-point similarity transform to the 112x112 ArcFace template, and
(x - 127.5) / 127.5 for the fingerprint. Immich runs the same steps, so our
fingerprints can be compared with the ones Immich stored (``faces check``).

onnxruntime's macOS wheel ships the Core ML provider, which runs the models on
the Apple GPU / Neural Engine; ``provider="auto"`` uses it when present and
falls back to the CPU.
"""

from __future__ import annotations

import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

# ArcFace's 112x112 landmark template: eyes, nose tip, mouth corners.
ARCFACE_DST = np.array([[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366],
                        [41.5493, 92.3655], [70.7299, 92.2041]], dtype=np.float32)

DETECTION_FILES = ("det_10g.onnx", "detection/model.onnx")
RECOGNITION_FILES = ("w600k_r50.onnx", "recognition/model.onnx")


@dataclass
class Face:
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels of the image given
    score: float
    kps: np.ndarray  # (5, 2) landmarks in pixels


def _cv2():
    import cv2  # opencv-python-headless is a base dependency of homevideo

    return cv2


# ---------------------------------------------------------------- geometry

def umeyama(src: np.ndarray, dst: np.ndarray) -> np.ndarray:
    """Similarity transform (rotation, uniform scale, shift) taking src onto dst.

    The least-squares solution of Umeyama (1991), as scikit-image's
    SimilarityTransform.estimate computes it. Returns a 3x3 matrix.
    """
    src = np.asarray(src, dtype=np.float64)
    dst = np.asarray(dst, dtype=np.float64)
    num, dim = src.shape
    src_mean, dst_mean = src.mean(0), dst.mean(0)
    src_d, dst_d = src - src_mean, dst - dst_mean
    a = dst_d.T @ src_d / num
    d = np.ones((dim,))
    if np.linalg.det(a) < 0:
        d[dim - 1] = -1
    t = np.eye(dim + 1)
    u, s, v = np.linalg.svd(a)
    rank = np.linalg.matrix_rank(a)
    if rank == 0:
        return np.full((dim + 1, dim + 1), np.nan)
    if rank == dim - 1:
        if np.linalg.det(u) * np.linalg.det(v) > 0:
            t[:dim, :dim] = u @ v
        else:
            keep = d[dim - 1]
            d[dim - 1] = -1
            t[:dim, :dim] = u @ np.diag(d) @ v
            d[dim - 1] = keep
    else:
        t[:dim, :dim] = u @ np.diag(d) @ v
    scale = 1.0 / src_d.var(0).sum() * (s @ d)
    t[:dim, dim] = dst_mean - scale * (t[:dim, :dim] @ src_mean.T)
    t[:dim, :dim] *= scale
    return t


def align_matrix(kps: np.ndarray, size: int = 112) -> np.ndarray:
    """2x3 matrix that maps a face's five landmarks onto the ArcFace template."""
    dst = ARCFACE_DST * (size / 112.0)
    return umeyama(np.asarray(kps, dtype=np.float32), dst)[0:2, :]


def norm_crop(img: np.ndarray, kps: np.ndarray, size: int = 112) -> np.ndarray:
    cv2 = _cv2()
    return cv2.warpAffine(img, align_matrix(kps, size), (size, size), borderValue=0.0)


def distance2bbox(points: np.ndarray, distance: np.ndarray) -> np.ndarray:
    x1 = points[:, 0] - distance[:, 0]
    y1 = points[:, 1] - distance[:, 1]
    x2 = points[:, 0] + distance[:, 2]
    y2 = points[:, 1] + distance[:, 3]
    return np.stack([x1, y1, x2, y2], axis=-1)


def distance2kps(points: np.ndarray, distance: np.ndarray) -> np.ndarray:
    out = []
    for i in range(0, distance.shape[1], 2):
        out.append(points[:, i % 2] + distance[:, i])
        out.append(points[:, i % 2 + 1] + distance[:, i + 1])
    return np.stack(out, axis=-1)


def nms(dets: np.ndarray, thresh: float = 0.4) -> list[int]:
    """Greedy non-maximum suppression over rows (x1, y1, x2, y2, score), best first."""
    x1, y1, x2, y2, scores = (dets[:, i] for i in range(5))
    areas = (x2 - x1 + 1) * (y2 - y1 + 1)
    order = scores.argsort()[::-1]
    keep = []
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        xx1 = np.maximum(x1[i], x1[order[1:]])
        yy1 = np.maximum(y1[i], y1[order[1:]])
        xx2 = np.minimum(x2[i], x2[order[1:]])
        yy2 = np.minimum(y2[i], y2[order[1:]])
        w = np.maximum(0.0, xx2 - xx1 + 1)
        h = np.maximum(0.0, yy2 - yy1 + 1)
        inter = w * h
        ovr = inter / (areas[i] + areas[order[1:]] - inter)
        order = order[np.where(ovr <= thresh)[0] + 1]
    return keep


def iou(a, b) -> float:
    ix1, iy1 = max(a[0], b[0]), max(a[1], b[1])
    ix2, iy2 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def normalize(vectors: np.ndarray) -> np.ndarray:
    vectors = np.asarray(vectors, dtype=np.float32)
    norms = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.maximum(norms, 1e-12)


# ---------------------------------------------------------------- images

def load_image(path: Path | str) -> np.ndarray:
    """Read a picture as BGR uint8, turned upright by its EXIF orientation.

    JPEG/PNG/TIFF go through Pillow, and HEIC too when ``pillow-heif`` is installed
    (``homevideo[heic]``). Anything Pillow still cannot open (most RAW, HEIC without
    the plugin) is converted into a temporary JPEG with ``sips`` on a Mac, else ffmpeg
    (``homevideo.pictures``). A RAW file is converted first: of many, Pillow opens
    only the thumbnail they begin with.
    """
    from PIL import Image, ImageOps

    from ..pictures import RAW_SUFFIXES, convert_to_jpeg, missing_reader_hint, register_heif

    register_heif()
    path = Path(path)

    def opened(path):
        with Image.open(path) as im:
            return np.asarray(ImageOps.exif_transpose(im).convert("RGB"))

    def converted(path):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "frame.jpg"
            if not convert_to_jpeg(path, out):
                hint = missing_reader_hint(path)
                raise OSError(f"cannot read {path.name}" + (f" ({hint})" if hint else ""))
            return opened(out)

    first, then = (converted, opened) if path.suffix.lower() in RAW_SUFFIXES else (opened, converted)
    try:
        rgb = first(path)
    except Exception:
        rgb = then(path)
    return np.ascontiguousarray(rgb[:, :, ::-1])


def video_frame(path: Path | str, seconds: float) -> np.ndarray:
    """One frame of a video, at ``seconds``, as BGR uint8 (ffmpeg, display aspect applied)."""
    cv2 = _cv2()
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0.0, seconds):.3f}", "-i", str(path),
           "-frames:v", "1", "-vf", "scale=trunc(iw*sar/2)*2:ih,setsar=1",
           "-f", "image2pipe", "-vcodec", "png", "-"]
    # stdin from /dev/null: ffmpeg grabs a terminal on stdin, which stops a background job.
    data = subprocess.run(cmd, check=True, capture_output=True,
                          stdin=subprocess.DEVNULL, timeout=240).stdout
    img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"no frame at {seconds:.2f} s in {path}")
    return img


# ---------------------------------------------------------------- models

def find_model(root: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        if (root / name).exists():
            return root / name
    raise FileNotFoundError(f"none of {', '.join(names)} under {root}")


def providers_for(choice: str) -> list[str]:
    import onnxruntime as ort

    available = ort.get_available_providers()
    if choice == "cpu":
        return ["CPUExecutionProvider"]
    if choice == "coreml":
        if "CoreMLExecutionProvider" not in available:
            raise RuntimeError(f"Core ML provider not available (have: {', '.join(available)})")
        return ["CoreMLExecutionProvider", "CPUExecutionProvider"]
    if "CoreMLExecutionProvider" in available:
        return ["CoreMLExecutionProvider", "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


THREADS = 0  # onnxruntime intra-op threads per model; 0 = its default (all cores)


def _session(path: Path, providers: list[str]):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.log_severity_level = 3
    if THREADS:
        options.intra_op_num_threads = THREADS
        options.inter_op_num_threads = 1
    return ort.InferenceSession(str(path), sess_options=options, providers=providers)


class Detector:
    """SCRFD face detector (buffalo_l's det_10g)."""

    def __init__(self, path: Path, providers: list[str], input_size=(640, 640)):
        self.session = _session(path, providers)
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = inp.shape
        if isinstance(shape[2], int) and isinstance(shape[3], int):
            input_size = (shape[3], shape[2])
        self.input_size = input_size
        self.output_names = [o.name for o in self.session.get_outputs()]
        n = len(self.output_names)
        self.use_kps = n in (9, 15)
        self.fmc = 3 if n in (6, 9) else 5
        self.strides = [8, 16, 32] if self.fmc == 3 else [8, 16, 32, 64, 128]
        self.num_anchors = 2 if self.fmc == 3 else 1
        self._centers: dict = {}

    def _forward(self, img: np.ndarray, threshold: float):
        cv2 = _cv2()
        blob = cv2.dnn.blobFromImage(img, 1.0 / 128.0, self.input_size,
                                     (127.5, 127.5, 127.5), swapRB=True)
        outs = self.session.run(self.output_names, {self.input_name: blob})
        height, width = blob.shape[2], blob.shape[3]
        scores_l, boxes_l, kps_l = [], [], []
        for idx, stride in enumerate(self.strides):
            scores = outs[idx]
            boxes = outs[idx + self.fmc]
            kps = outs[idx + self.fmc * 2] if self.use_kps else None
            if scores.ndim == 3:  # batched export: (1, N, k)
                scores, boxes = scores[0], boxes[0]
                kps = kps[0] if kps is not None else None
            scores = scores.reshape(-1)
            boxes = boxes * stride
            fh, fw = height // stride, width // stride
            key = (fh, fw, stride)
            centers = self._centers.get(key)
            if centers is None:
                centers = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32)
                centers = (centers * stride).reshape((-1, 2))
                if self.num_anchors > 1:
                    centers = np.stack([centers] * self.num_anchors, axis=1).reshape((-1, 2))
                self._centers[key] = centers
            pos = np.where(scores >= threshold)[0]
            scores_l.append(scores[pos])
            boxes_l.append(distance2bbox(centers, boxes)[pos])
            if kps is not None:
                kps_l.append(distance2kps(centers, kps * stride).reshape((-1, 5, 2))[pos])
        return scores_l, boxes_l, kps_l

    def detect(self, img: np.ndarray, threshold: float = 0.7, nms_thresh: float = 0.4
               ) -> list[Face]:
        cv2 = _cv2()
        in_w, in_h = self.input_size
        im_ratio = img.shape[0] / img.shape[1]
        if im_ratio > in_h / in_w:
            new_h = in_h
            new_w = int(new_h / im_ratio)
        else:
            new_w = in_w
            new_h = int(new_w * im_ratio)
        scale = new_h / img.shape[0]
        canvas = np.zeros((in_h, in_w, 3), dtype=np.uint8)
        canvas[:new_h, :new_w, :] = cv2.resize(img, (new_w, new_h))
        scores_l, boxes_l, kps_l = self._forward(canvas, threshold)
        scores = np.concatenate(scores_l) if scores_l else np.zeros(0)
        if scores.size == 0:
            return []
        boxes = np.vstack(boxes_l) / scale
        kps = np.vstack(kps_l) / scale if kps_l else np.zeros((len(scores), 5, 2))
        order = scores.argsort()[::-1]
        dets = np.hstack([boxes, scores[:, None]])[order]
        kps = kps[order]
        keep = nms(dets, nms_thresh)
        return [Face(box=tuple(float(v) for v in dets[i, :4]), score=float(dets[i, 4]),
                     kps=kps[i]) for i in keep]


class Recognizer:
    """ArcFace fingerprint (buffalo_l's w600k_r50): 512 numbers per aligned face."""

    def __init__(self, path: Path, providers: list[str], swap_rb: bool = True):
        self.session = _session(path, providers)
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.fixed_batch = inp.shape[0] if isinstance(inp.shape[0], int) else None
        self.output_name = self.session.get_outputs()[0].name
        self.swap_rb = swap_rb  # True: feed RGB (ArcFace, CVLFace AdaFace exports)
        self.last_norms = np.zeros(0, dtype=np.float32)

    def embed_crops(self, crops: list[np.ndarray]) -> np.ndarray:
        """Unit fingerprints of aligned 112x112 BGR crops. ``last_norms`` keeps the
        raw lengths: for AdaFace the length is a measure of face quality."""
        cv2 = _cv2()
        if not crops:
            self.last_norms = np.zeros(0, dtype=np.float32)
            return np.zeros((0, 512), dtype=np.float32)
        step = self.fixed_batch or 32
        out = []
        for start in range(0, len(crops), step):
            chunk = crops[start:start + step]
            pad = (self.fixed_batch - len(chunk)) if self.fixed_batch else 0
            blob = cv2.dnn.blobFromImages(chunk + chunk[:1] * pad, 1.0 / 127.5, (112, 112),
                                          (127.5, 127.5, 127.5), swapRB=self.swap_rb)
            feats = self.session.run([self.output_name], {self.input_name: blob})[0]
            out.append(feats[:len(chunk)].reshape(len(chunk), -1))
        feats = np.vstack(out).astype(np.float32)
        self.last_norms = np.linalg.norm(feats, axis=-1)
        return normalize(feats)


class FaceEngine:
    """Detector + recognizer, loaded from a folder holding buffalo_l's files.

    The folder may use InsightFace's layout (det_10g.onnx, w600k_r50.onnx) or
    Immich's (detection/model.onnx, recognition/model.onnx).
    """

    MODEL = "buffalo_l"

    def __init__(self, models: Path | str, provider: str = "auto"):
        root = Path(models).expanduser()
        self.providers = providers_for(provider)
        self.detector = Detector(find_model(root, DETECTION_FILES), self.providers)
        self.recognizer = Recognizer(find_model(root, RECOGNITION_FILES), self.providers)

    def active_providers(self) -> list[str]:
        return self.detector.session.get_providers()

    def analyze(self, img: np.ndarray, threshold: float = 0.7
                ) -> list[tuple[Face, np.ndarray]]:
        faces = self.detector.detect(img, threshold)
        vectors = self.recognizer.embed_crops([norm_crop(img, f.kps) for f in faces])
        return list(zip(faces, vectors))

    def embed_box(self, img: np.ndarray, box, threshold: float = 0.3
                  ) -> tuple[Face, np.ndarray] | None:
        """Fingerprint a face someone drew a box around (the detector may have missed it).

        Looks for a face inside the box, widened by half on each side, with a low
        detection threshold, and uses the detection that overlaps the box most.
        Returns None when no face can be found there: the box is still worth
        keeping as a name on that spot, it just can't teach the matcher.
        """
        h, w = img.shape[:2]
        x1, y1, x2, y2 = box
        bw, bh = x2 - x1, y2 - y1
        cx1, cy1 = int(max(0, x1 - bw / 2)), int(max(0, y1 - bh / 2))
        cx2, cy2 = int(min(w, x2 + bw / 2)), int(min(h, y2 + bh / 2))
        if cx2 - cx1 < 8 or cy2 - cy1 < 8:
            return None
        crop = img[cy1:cy2, cx1:cx2]
        # Small faces: blow the crop up so the detector sees them at a usable size.
        factor = max(1.0, 160.0 / max(1, min(crop.shape[:2])))
        if factor > 1.0:
            crop = _cv2().resize(crop, None, fx=factor, fy=factor,
                                 interpolation=_cv2().INTER_CUBIC)
        best, best_iou = None, 0.0
        for face in self.detector.detect(crop, threshold):
            fx1, fy1, fx2, fy2 = face.box
            moved = Face(box=(fx1 / factor + cx1, fy1 / factor + cy1,
                              fx2 / factor + cx1, fy2 / factor + cy1),
                         score=face.score, kps=face.kps / factor + np.array([cx1, cy1]))
            overlap = iou(moved.box, box)
            if overlap > best_iou:
                best, best_iou = moved, overlap
        if best is None or best_iou < 0.2:
            return None
        vector = self.recognizer.embed_crops([norm_crop(img, best.kps)])[0]
        return best, vector
