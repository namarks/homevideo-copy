"""Find people (whole bodies) and fingerprint their clothes, for faces that turn away.

A face fingerprint only works while the face is visible. Within one video,
though, people keep the same clothes, so a body seen with a face can lend that
face's name to the same body later seen from behind. Two models do this:

* **YOLOX** (Megvii, Apache-2.0) finds people. The released ONNX files take a
  640x640 letterboxed BGR picture, 0-255, padded with 114, and give raw grid
  predictions that :func:`decode` turns into boxes (the official demo's
  ``demo_postprocess``). COCO class 0 is "person".
* **OSNet** (Zhou et al., MIT), trained for person re-identification, turns a
  256x128 crop of a body into a vector. Same clothes and build -> vectors that
  point the same way. It is only trusted within one video (same day, same
  clothes), never across videos.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .engine import _cv2, _session, nms, normalize, providers_for

YOLOX_FILES = ("yolox_s.onnx", "yolox_tiny.onnx", "yolox_m.onnx", "yolox_nano.onnx")
REID_FILES = ("osnet_x1_0_msmt17.onnx", "osnet_ain_x1_0_msmt17.onnx", "osnet.onnx",
              "model.onnx")
MEAN = np.array([0.485, 0.456, 0.406], np.float32)
STD = np.array([0.229, 0.224, 0.225], np.float32)


@dataclass
class Body:
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels
    score: float


def _first(root: Path, names) -> Path:
    for name in names:
        if (root / name).exists():
            return root / name
    found = sorted(root.glob("*.onnx"))
    if found:
        return found[0]
    raise FileNotFoundError(f"no ONNX model under {root}")


def decode(outputs: np.ndarray, size: tuple[int, int], strides=(8, 16, 32)) -> np.ndarray:
    """YOLOX raw output (N, 5 + classes) -> boxes as centre x, y, w, h in input pixels."""
    grids, expanded = [], []
    h, w = size
    for stride in strides:
        hs, ws = h // stride, w // stride
        xv, yv = np.meshgrid(np.arange(ws), np.arange(hs))
        grid = np.stack((xv, yv), 2).reshape(1, -1, 2)
        grids.append(grid)
        expanded.append(np.full((*grid.shape[:2], 1), stride))
    grids = np.concatenate(grids, 1)
    expanded = np.concatenate(expanded, 1)
    out = outputs.copy()
    out[..., :2] = (out[..., :2] + grids) * expanded
    out[..., 2:4] = np.exp(out[..., 2:4]) * expanded
    return out


class PersonDetector:
    def __init__(self, path: Path, providers: list[str]):
        self.session = _session(path, providers)
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        shape = inp.shape
        self.size = (shape[2], shape[3]) if isinstance(shape[2], int) else (640, 640)

    def detect(self, img: np.ndarray, threshold: float = 0.4, nms_thresh: float = 0.45
               ) -> list[Body]:
        cv2 = _cv2()
        ih, iw = self.size
        r = min(ih / img.shape[0], iw / img.shape[1])
        resized = cv2.resize(img, (int(img.shape[1] * r), int(img.shape[0] * r)),
                             interpolation=cv2.INTER_LINEAR)
        canvas = np.full((ih, iw, 3), 114, np.uint8)
        canvas[:resized.shape[0], :resized.shape[1]] = resized
        blob = canvas.transpose(2, 0, 1)[None].astype(np.float32)
        raw = self.session.run(None, {self.input_name: blob})[0][0]
        pred = decode(raw[None], self.size)[0]
        scores = pred[:, 4] * pred[:, 5]  # objectness x "person"
        keep = scores >= threshold
        if not keep.any():
            return []
        pred, scores = pred[keep], scores[keep]
        cx, cy, bw, bh = pred[:, 0], pred[:, 1], pred[:, 2], pred[:, 3]
        boxes = np.stack([cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2], 1) / r
        boxes[:, [0, 2]] = boxes[:, [0, 2]].clip(0, img.shape[1])
        boxes[:, [1, 3]] = boxes[:, [1, 3]].clip(0, img.shape[0])
        order = scores.argsort()[::-1]
        dets = np.hstack([boxes, scores[:, None]])[order]
        return [Body(box=tuple(float(v) for v in dets[i, :4]), score=float(dets[i, 4]))
                for i in nms(dets, nms_thresh)]


class BodyEmbedder:
    """OSNet re-ID: 256x128 RGB crops, ImageNet mean/std -> unit vectors."""

    def __init__(self, path: Path, providers: list[str]):
        self.session = _session(path, providers)
        inp = self.session.get_inputs()[0]
        self.input_name = inp.name
        self.fixed_batch = inp.shape[0] if isinstance(inp.shape[0], int) else None
        shape = inp.shape
        self.size = (shape[2], shape[3]) if isinstance(shape[2], int) else (256, 128)

    def embed(self, img: np.ndarray, boxes) -> np.ndarray:
        cv2 = _cv2()
        if not len(boxes):
            return np.zeros((0, 512), np.float32)
        h, w = self.size
        crops = []
        for x1, y1, x2, y2 in boxes:
            crop = img[int(max(0, y1)):int(max(y1 + 1, y2)), int(max(0, x1)):int(max(x1 + 1, x2))]
            if crop.size == 0:
                crop = np.zeros((h, w, 3), np.uint8)
            crop = cv2.resize(crop, (w, h), interpolation=cv2.INTER_LINEAR)
            crops.append(((crop[:, :, ::-1].astype(np.float32) / 255.0) - MEAN) / STD)
        batch = np.stack(crops).transpose(0, 3, 1, 2).astype(np.float32)
        step = self.fixed_batch or 16
        out = []
        for start in range(0, len(batch), step):
            chunk = batch[start:start + step]
            n = len(chunk)
            if self.fixed_batch and n < step:
                chunk = np.concatenate([chunk, np.repeat(chunk[:1], step - n, 0)])
            out.append(self.session.run(None, {self.input_name: chunk})[0][:n].reshape(n, -1))
        return normalize(np.vstack(out))


class BodyEngine:
    """Person detector + re-ID, loaded from ``models/yolox`` and ``models/osnet``."""

    def __init__(self, models: Path | str, provider: str = "cpu"):
        root = Path(models).expanduser()
        providers = providers_for(provider)
        self.detector = PersonDetector(_first(root / "yolox", YOLOX_FILES), providers)
        self.embedder = BodyEmbedder(_first(root / "osnet", REID_FILES), providers)

    def analyze(self, img: np.ndarray, threshold: float = 0.4
                ) -> list[tuple[Body, np.ndarray]]:
        bodies = [b for b in self.detector.detect(img, threshold)
                  if b.box[2] - b.box[0] >= 12 and b.box[3] - b.box[1] >= 24]
        vectors = self.embedder.embed(img, [b.box for b in bodies])
        return list(zip(bodies, vectors))
