"""Who is on the tapes: found by the shape of tape paths (keyframe stills,
family-scenes videos), wherever the tape folders were moved to."""

import pytest

pytest.importorskip("numpy")

from homevideo.faces.cluster import tape_people  # noqa: E402
from homevideo.faces.store import FaceStore  # noqa: E402


def test_tape_people_wherever_the_tapes_live(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    box = (0.1, 0.1, 0.3, 0.3)
    # A name someone gave on a keyframe still, in a tape folder of any name.
    store.add_face("/srv/home-server/tapes/07/keyframes/07-0001.jpg", box, "ben", name="Ann Smith")
    # Many named faces on a scene video, none given by hand.
    for i in range(10):
        store.add_face("/nas/family-scenes/07/07-01.mp4", box, "ben", name="Bob Smith",
                       frame_ms=i * 1000, source="auto", lock=False)
    # Only on phone photos: not on the tapes, however many.
    for i in range(12):
        store.add_face(f"/photos/2023/IMG_{i}.jpg", box, "ben", name="Baby Smith")
    # Too few unlocked tape faces to count.
    store.add_face("/nas/family-scenes/08/08-01.mp4", box, "ben", name="Cy Smith",
                   frame_ms=0, source="auto", lock=False)
    assert tape_people(tmp_path / "faces.db") == {"Ann Smith", "Bob Smith"}
