"""HEIC and other pictures Pillow cannot open alone, on any machine."""

import pytest

from homevideo import pictures
from homevideo.site import photos

heif = pytest.importorskip("pillow_heif")


@pytest.fixture
def heic(tmp_path):
    from PIL import Image

    heif.register_heif_opener()
    path = tmp_path / "IMG_0001.HEIC"
    Image.new("RGB", (640, 480), (200, 40, 40)).save(path, format="HEIF")
    return path


def test_site_makes_a_jpeg_of_a_heic_without_sips(heic, tmp_path):
    from PIL import Image

    if pictures._sips():
        pytest.skip("this machine has sips (a Mac): the Pillow path is for the others")
    out = tmp_path / "thumb.jpg"
    assert photos.make_jpeg(heic, out, 320)
    with Image.open(out) as im:
        assert im.format == "JPEG" and max(im.size) == 320
        r, g, b = im.getpixel((10, 10))
        assert r > 150 and g < 90


def test_face_engine_and_photo_sort_read_heic(heic):
    np = pytest.importorskip("numpy")
    from homevideo.faces.engine import load_image
    from homevideo.faces.sort_photos import load_picture

    img = load_image(heic)
    assert img.shape == (480, 640, 3) and img.dtype == np.uint8
    assert img[5, 5, 2] > 150  # BGR: red last
    assert load_picture(heic, edge=200).size == (200, 150)


def test_without_a_reader_the_error_says_what_to_install(heic, monkeypatch):
    pytest.importorskip("numpy")
    from PIL import Image

    from homevideo.faces.engine import load_image

    monkeypatch.setattr(pictures, "register_heif", lambda: False)
    monkeypatch.setattr(pictures, "_sips", lambda: None)
    monkeypatch.setattr(pictures, "convert_to_jpeg", lambda *a, **k: False)
    monkeypatch.setattr(Image, "open", _refuse)
    with pytest.raises(OSError, match="pillow-heif"):
        load_image(heic)


def _refuse(*a, **k):
    raise OSError("cannot identify image file")
