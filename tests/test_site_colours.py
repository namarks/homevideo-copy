"""The colour a photo's place has before its picture is there (homevideo.site.colours)."""

from PIL import Image

from homevideo.site.colours import Colours, colour_of


class FakePhotos:
    def __init__(self, folder, ids):
        self.folder, self.ids = folder, ids

    def catalog(self):
        return {i: {"id": i} for i in self.ids}

    def cached(self, photo, size):
        return self.folder / f"{photo['id']}-{size}.jpg"


def test_a_photo_has_the_colour_of_its_thumbnail(tmp_path):
    Image.new("RGB", (400, 300), (255, 136, 0)).save(tmp_path / "x.png")
    assert colour_of(tmp_path / "x.png") == "f80"
    (tmp_path / "bad.jpg").write_bytes(b"not a picture")
    assert colour_of(tmp_path / "bad.jpg") is None


def test_colours_are_worked_out_once_and_kept(tmp_path):
    for i, rgb in ((1, (0, 0, 0)), (2, (255, 255, 255))):
        Image.new("RGB", (40, 30), rgb).save(tmp_path / f"{i}-thumb.jpg")
    photos = FakePhotos(tmp_path, [1, 2, 3])  # (the third has no thumbnail yet)
    colours = Colours(tmp_path / "cache" / "colours.txt")
    assert colours.fill(photos, rest=0) == 2
    assert [colours.get(i) for i in (1, 2, 3)] == ["000", "fff", None]
    again = Colours(tmp_path / "cache" / "colours.txt")
    assert [again.get(i) for i in (1, 2, 3)] == ["000", "fff", None]
    assert again.fill(photos, rest=0) == 0


def test_a_torn_line_is_passed_over(tmp_path):
    (tmp_path / "colours.txt").write_text("1 abc\n2 a\nnonsense\n3 123\n")
    colours = Colours(tmp_path / "colours.txt")
    assert [colours.get(i) for i in (1, 2, 3)] == ["abc", None, "123"]


def test_a_photo_that_is_gone_leaves_no_line(tmp_path):
    colours = Colours(tmp_path / "colours.txt")
    colours.note({1: "abc", 2: "123"})
    colours.forget(1)
    assert colours.get(1) is None and (tmp_path / "colours.txt").read_text() == "2 123\n"
    colours.forget(2)
    assert not list(tmp_path.iterdir())
