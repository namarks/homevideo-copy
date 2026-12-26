"""Sorting new photos into the site's photo classes (no Immich, fake CLIP)."""

import json

import pytest

np = pytest.importorskip("numpy")
Image = pytest.importorskip("PIL.Image")

from homevideo.faces import sort_photos  # noqa: E402
from homevideo.faces.store import FaceStore  # noqa: E402


def _unit(*head):
    v = np.zeros(512, np.float32)
    v[:len(head)] = head
    return v / np.linalg.norm(v)


class FakeClip:
    """The picture's top-left corner (red channel) picks its vector (nearest key, as
    JPEG moves the value a little)."""

    def __init__(self, vectors):
        self.vectors = vectors

    def embed(self, pictures):
        out = []
        for p in pictures:
            red = p.getpixel((4, 4))[0]
            out.append(self.vectors[min(self.vectors, key=lambda k: abs(k * 5 - red))])
        return np.stack(out)


def _classifier():
    """Weights so that dimension k of the vector votes for class k."""
    w = np.zeros((512, 6), np.float32)
    for k in range(6):
        w[k, k] = 20.0
    return w, np.zeros(6, np.float32)


@pytest.fixture
def setup(tmp_path):
    db = tmp_path / "faces.db"
    store = FaceStore(db)
    pics = tmp_path / "pics"
    pics.mkdir()

    def add(name, key, taken, size=(400, 300), colour=(0, 128, 128), noise=True,
            library="iCloud originals (NAS)"):
        path = pics / name
        im = Image.new("RGB", size, colour)
        if noise:
            rng = np.random.default_rng(key)
            arr = rng.integers(0, 255, (size[1] // 25, size[0] // 25, 3), dtype=np.uint8)
            im = Image.fromarray(arr).resize(size, Image.NEAREST)
        im.paste((key * 5, 0, 0), (0, 0, 16, 16))
        im.save(path, "PNG" if name.lower().endswith(".png") else "JPEG", quality=95)
        with store.connect(write=True) as conn:
            return store.media_id(conn, str(path), kind="image", library=library,
                                  width=size[0], height=size[1], taken_at=taken, hidden=0)

    w, b = _classifier()
    state_path = tmp_path / "state.npz"
    classes_path = tmp_path / "photo-classes.json"
    return {"store": store, "db": db, "add": add, "pics": pics, "w": w, "b": b,
            "state": state_path, "classes": classes_path}


def _write_state(setup, ids, vectors):
    sort_photos.State(ids, vectors, setup["w"], setup["b"]).save(setup["state"])


def _run(setup, vectors, **kw):
    return sort_photos.run(setup["db"], setup["classes"], setup["state"], None,
                           clip=FakeClip(vectors), exiftool="/nonexistent-exiftool", log=lambda m: None,
                           **kw)


def test_new_photos_sorted_and_merged(setup):
    add = setup["add"]
    old = add("old.jpg", 1, "2026-12-01 10:00:00+00")
    setup["classes"].write_text(json.dumps({"_meta": {"made": "x"},
                                            str(old): {"cat": "Essential", "why": "", "group": None,
                                                       "best": True}}))
    _write_state(setup, [old], [_unit(1, 0.1)])
    photo = add("IMG_1.JPG", 10, "2026-12-10 09:00:00+00")
    doc = add("IMG_2.JPG", 11, "2026-12-10 11:00:00+00")
    thing = add("IMG_3.JPG", 12, "2026-12-10 13:00:00+00")
    food = add("IMG_4.JPG", 13, "2026-12-10 15:00:00+00")
    shot = add("IMG_5.PNG", 14, "2026-12-10 17:00:00+00")
    vectors = {10: _unit(1), 11: _unit(0, 1), 12: _unit(0, 0, 0, 1), 13: _unit(0, 0, 0, 0, 1),
               14: _unit(1)}
    assert _run(setup, vectors) == 0
    out = json.loads(setup["classes"].read_text())
    assert out[str(old)]["cat"] == "Essential"
    assert out[str(photo)]["cat"] == "Essential"
    assert out[str(doc)]["cat"] == "Documents & receipts"
    assert out[str(thing)]["cat"] == "Other"
    assert out[str(food)]["cat"] == "Essential"
    assert out[str(shot)] == {"cat": "Screenshots", "group": None, "best": True,
                              "why": "Saved from a screen, not taken with a camera"}
    assert out["_meta"]["made"] == "x" and out["_meta"]["sorted_by_sort_photos"] == 5
    state = sort_photos.State.load(setup["state"])
    assert sorted(state.ids.tolist()) == sorted([old, photo, doc, thing, food, shot])
    # a second run finds nothing new and changes nothing
    before = setup["classes"].read_text()
    assert _run(setup, vectors) == 0
    assert setup["classes"].read_text() == before
    assert list(setup["classes"].parent.glob("photo-classes.json.bak-*"))


def test_repeats_keep_old_photo_and_group_new_ones(setup):
    add = setup["add"]
    old = add("old.jpg", 1, "2026-12-10 09:00:00+00")
    setup["classes"].write_text(json.dumps({str(old): {"cat": "Essential", "why": "",
                                                       "group": None, "best": True}}))
    _write_state(setup, [old], [_unit(1, 0.05)])
    near_old = add("IMG_10.JPG", 20, "2026-12-10 09:00:30+00")
    a = add("IMG_11.JPG", 21, "2026-12-10 12:00:00+00")
    b = add("IMG_12.JPG", 22, "2026-12-10 12:00:20+00", size=(800, 600))
    far = add("IMG_13.JPG", 23, "2026-12-10 12:30:00+00")
    vectors = {20: _unit(1, 0.06), 21: _unit(1, 0, 0.3), 22: _unit(1, 0, 0.31),
               23: _unit(1, 0, 0.32)}
    _run(setup, vectors)
    out = json.loads(setup["classes"].read_text())
    assert out[str(old)]["cat"] == "Essential" and out[str(old)]["best"]
    assert out[str(old)]["group"] == old
    assert out[str(near_old)] == {"cat": "Duplicates", "group": old, "best": False,
                                  "why": "Similar shot; old.jpg is kept"}
    # the bigger of the two new repeats is kept
    assert out[str(b)]["cat"] == "Essential" and out[str(b)]["best"] and out[str(b)]["group"] == b
    assert out[str(a)]["cat"] == "Duplicates" and out[str(a)]["group"] == b
    assert out[str(far)]["cat"] == "Essential" and out[str(far)]["group"] is None


def test_raw_copy_and_dark_and_dry_run(setup):
    add = setup["add"]
    setup["classes"].write_text("{}")
    _write_state(setup, [], np.zeros((0, 512)))
    jpg = add("P100.JPG", 30, "2026-12-10 09:00:00+00")
    raw = add("P100.RW2", 31, "2026-12-10 09:00:00+00")
    dark = add("IMG_20.JPG", 32, "2026-12-10 20:00:00+00", colour=(3, 3, 3), noise=False)
    vectors = {30: _unit(1), 31: _unit(1), 32: _unit(1, 0, 0, 0, 0, 0, 0.5), 3: _unit(1)}
    clip = FakeClip(vectors)
    # RAW files can't be opened here: the run uses rules only for it
    lines = []
    sort_photos.run(setup["db"], setup["classes"], setup["state"], None, clip=clip,
                    exiftool="/nonexistent-exiftool", dry_run=True, log=lines.append)
    assert json.loads(setup["classes"].read_text()) == {}
    decided = {json.loads(x)["id"]: json.loads(x) for x in lines if '"id"' in x}
    assert decided[raw]["cat"] == "Duplicates" and "P100.JPG" in decided[raw]["why"]
    assert decided[jpg]["cat"] == "Essential"
    assert decided[dark]["cat"] == "Other" and decided[dark]["why"] == "Blank or very dark"
    # written for real: the RAW copy and its picture share one group
    sort_photos.run(setup["db"], setup["classes"], setup["state"], None, clip=clip,
                    exiftool="/nonexistent-exiftool", log=lambda m: None)
    out = json.loads(setup["classes"].read_text())
    assert out[str(jpg)]["group"] == jpg and out[str(jpg)]["best"]
    assert out[str(raw)]["group"] == jpg and not out[str(raw)]["best"]
    assert out[str(raw)]["why"] == "RAW copy of P100.JPG (that one is kept)"


def test_raw_copy_follows_its_picture_into_a_repeat_group(setup):
    add = setup["add"]
    setup["classes"].write_text("{}")
    _write_state(setup, [], np.zeros((0, 512)))
    big = add("P200.JPG", 33, "2026-12-10 09:00:00+00", size=(800, 600))
    small = add("P201.JPG", 34, "2026-12-10 09:00:10+00")
    raw = add("P201.RW2", 35, "2026-12-10 09:00:10+00")
    _run(setup, {33: _unit(1), 34: _unit(1, 0.01), 35: _unit(1)})
    out = json.loads(setup["classes"].read_text())
    assert out[str(small)]["group"] == big and not out[str(small)]["best"]
    assert out[str(raw)]["group"] == big
    assert out[str(raw)]["why"] == "RAW copy of P201.JPG"


def test_faces_db_is_only_read(setup, monkeypatch):
    setup["classes"].write_text("{}")
    _write_state(setup, [], np.zeros((0, 512)))
    seen = []
    from homevideo.faces import store as store_mod

    class Spy(store_mod.FaceStore):
        def __init__(self, path, read_only=False):
            seen.append(read_only)
            super().__init__(path, read_only=read_only)

    monkeypatch.setattr(store_mod, "FaceStore", Spy)
    _run(setup, {})
    assert seen == [True]


def test_faces_keep_a_photo(setup):
    add = setup["add"]
    setup["classes"].write_text("{}")
    _write_state(setup, [], np.zeros((0, 512)))
    mid = add("IMG_40.JPG", 40, "2026-12-10 09:00:00+00")
    path = str(setup["pics"] / "IMG_40.JPG")
    setup["store"].add_face(path, (0.1, 0.1, 0.5, 0.5), "t", name="Ben Calloway", drawn=False)
    _run(setup, {40: _unit(0, 0, 0, 1)})  # thing-like, but Ben is on it
    out = json.loads(setup["classes"].read_text())
    assert out[str(mid)]["cat"] == "Essential"


def test_screenshot_rules():
    assert sort_photos.screenshot_reason({"path": "a.jpg", "screenshot": True}) == "apple"
    assert sort_photos.screenshot_reason({"path": "a.jpg", "make": None, "w": 1179, "h": 2556})
    assert not sort_photos.screenshot_reason({"path": "a.jpg", "make": "Apple", "w": 1179,
                                              "h": 2556})
    assert sort_photos.classify({"path": "a.png", "make": None}, None)[0] == "Screenshots"


def test_old_dates_group_and_undated_never_do(setup):
    add = setup["add"]
    setup["classes"].write_text("{}")
    _write_state(setup, [], np.zeros((0, 512)))
    a = add("S1.JPG", 41, "1965-07-04 12:00:00+00")
    b = add("S2.JPG", 42, "1965-07-04 12:00:01+00", size=(800, 600))
    c = add("S3.JPG", 43, None)
    d = add("S4.JPG", 44, None)
    v = _unit(1, 0.2)
    _run(setup, {41: v, 42: v, 43: v, 44: v})
    out = json.loads(setup["classes"].read_text())
    assert out[str(a)]["group"] == b and out[str(a)]["cat"] == "Duplicates"
    assert out[str(c)]["group"] is None and out[str(d)]["group"] is None


def test_nothing_is_read_outside_the_window(setup, monkeypatch):
    add = setup["add"]
    setup["classes"].write_text("{}")
    _write_state(setup, [], np.zeros((0, 512)))
    add("W1.JPG", 45, "2026-12-10 09:00:00+00")
    monkeypatch.setattr(sort_photos, "_in_window", lambda window: False)
    called = []
    monkeypatch.setattr(sort_photos, "camera_tags", lambda *a, **k: called.append(1) or {})
    monkeypatch.setattr(sort_photos, "load_picture", lambda *a, **k: called.append(2))
    _run(setup, {45: _unit(1)}, window="08:00-09:00")
    assert called == []
    assert setup["classes"].read_text() == "{}"
    assert not list(setup["classes"].parent.glob("photo-classes.json.bak-*"))


def test_photos_without_a_library_are_sorted_and_tapes_are_not(setup):
    add = setup["add"]
    setup["classes"].write_text("{}")
    _write_state(setup, [], np.zeros((0, 512)))
    loose = add("L1.JPG", 46, "2026-12-10 09:00:00+00", library=None)
    tape = add("T1.JPG", 47, "2026-12-10 10:00:00+00", library="Tape keyframes")
    _run(setup, {46: _unit(1), 47: _unit(1)})
    out = json.loads(setup["classes"].read_text())
    assert str(loose) in out and str(tape) not in out
