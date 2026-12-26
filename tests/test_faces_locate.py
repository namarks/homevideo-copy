"""Putting Immich's video faces (no frame time) on the frame their fingerprint came from."""

import json

import pytest

np = pytest.importorskip("numpy")

from homevideo.faces import locate  # noqa: E402
from homevideo.faces.engine import Face  # noqa: E402
from homevideo.faces.store import FaceStore  # noqa: E402


def _vec(*head):
    return list(head) + [0.0] * (512 - len(head))


class FakeEngine:
    """Frame t shows the faces listed for t: (box in pixels of 100x50, vector)."""

    def __init__(self, frames):
        self.frames = frames

    def analyze(self, img, threshold=0.5):
        t = float(img[0, 0, 0])
        return [(Face(box=box, score=0.9, kps=np.zeros((5, 2))), np.asarray(v, np.float32))
                for box, v in self.frames.get(t, [])]


def test_locate_video_faces_and_undo(tmp_path, monkeypatch):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"")
    store = FaceStore(tmp_path / "faces.db")
    near, _ = store.add_face(str(video), (0.4, 0.1, 0.5, 0.3), "import", drawn=False,
                             media_kind="video", source="immich", lock=False)
    far, _ = store.add_face(str(video), (0.1, 0.1, 0.2, 0.3), "import", drawn=False,
                            media_kind="video", source="immich", lock=False)
    lost, _ = store.add_face(str(video), (0.7, 0.1, 0.8, 0.3), "import", drawn=False,
                             media_kind="video", source="immich", lock=False)
    with store.connect() as db:  # imported faces carry no frame time
        db.execute("UPDATE face SET frame_ms = NULL")
    store.set_embedding(near, _vec(1.0, 0.0), "buffalo_l")
    store.set_embedding(far, _vec(0.0, 1.0), "buffalo_l")
    store.set_embedding(lost, _vec(0.0, 0.0, 1.0), "buffalo_l")
    frames = {
        2.0: [((40, 5, 60, 20), _vec(0.98, 0.1))],  # keyframe: the first face
        4.0: [((10, 10, 30, 30), _vec(0.3, 0.2))],  # not close enough to anyone
        6.5: [((20, 10, 40, 40), _vec(0.05, 1.0))],  # between keyframes: the second
    }
    monkeypatch.setattr(locate, "keyframe_times", lambda path, seconds: [0.0, 2.0, 4.0])
    monkeypatch.setattr("homevideo.faces.engine.video_frame",
                        lambda path, t: np.full((50, 100, 3), t, np.float32))
    import homevideo.faces.engine as engine_mod
    monkeypatch.setattr(engine_mod, "FaceEngine", lambda models, provider: FakeEngine(frames))

    record = tmp_path / "record.json"
    assert locate.run(tmp_path / "faces.db", tmp_path, record, seconds=8, dry_run=True) == 0
    assert store.face(near)["frame_ms"] is None  # dry run: nothing changed
    assert locate.run(tmp_path / "faces.db", tmp_path, record, seconds=8) == 0
    data = json.loads(record.read_text())
    assert {c["face"]: c["frame_ms"] for c in data["changes"]} == {near: 2000, far: 6500}
    assert [m["face"] for m in data["missed"]] == [lost]
    f = store.face(near)
    assert f["frame_ms"] == 2000 and f["box"] == [0.4, 0.1, 0.6, 0.4]
    assert store.face(lost)["frame_ms"] is None
    # Undo puts the old boxes back.
    assert locate.run(tmp_path / "faces.db", None, record, undo=record) == 0
    f = store.face(near)
    assert f["frame_ms"] is None and f["box"] == [0.4, 0.1, 0.5, 0.3]
