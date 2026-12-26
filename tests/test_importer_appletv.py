"""Which sound an imported movie ends up with, and how its file is laid out."""
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

from homevideo.importer import appletv


def info(*audio):
    streams = [{"index": 0, "codec_type": "video", "codec_name": "h264", "profile": "High", "pix_fmt": "yuv420p"}]
    for n, (codec, profile, ch, lang) in enumerate(audio, 1):
        streams.append({"index": n, "codec_type": "audio", "codec_name": codec, "profile": profile, "channels": ch, "tags": {"language": lang}})
    return {"streams": streams, "format": {"duration": "10"}}


def plan(*audio, same=True):
    """``same``: whether soundtracks that may be the same sound are."""
    about = info(*audio)
    return [(i, how) for i, how, *_ in appletv.plan(about, appletv.perhaps_twice(about) if same else ())["audio"]]


class Sound(unittest.TestCase):
    def test_a_commentary_never_stands_in_for_the_soundtrack(self):
        self.assertEqual(plan(("dts", "DTS-HD MA", 1, "eng"), ("dts", "DTS", 1, "eng"), ("ac3", None, 1, "fra"), ("ac3", None, 1, "eng")),
                         [(1, "aac"), (3, "aac"), (4, "aac")])

    def test_a_surround_copy_does(self):
        self.assertEqual(plan(("truehd", None, 8, "eng"), ("ac3", None, 6, "eng"), ("ac3", None, 2, "eng")), [(2, "eac3"), (3, "aac")])
        self.assertEqual(plan(("dts", "DTS-HD MA", 6, "eng"), ("ac3", None, 2, "eng")), [(1, "eac3"), (2, "aac")])

    def test_but_only_with_the_same_sound(self):
        self.assertEqual(plan(("truehd", None, 8, "eng"), ("ac3", None, 6, "eng"), same=False), [(1, "eac3"), (2, "eac3")])
        self.assertEqual(plan(("dts", "DTS-HD MA", 6, "eng"), ("dts", "DTS", 2, "eng"), same=False), [(1, "eac3"), (2, "aac")])

    def test_two_dts_tracks_that_are_not_one_inside_the_other_stay(self):
        self.assertEqual(plan(("dts", "DTS", 2, "eng"), ("dts", "DTS", 2, "eng")), [(1, "aac"), (2, "aac")])


class Layout(unittest.TestCase):
    def test_sound_and_picture_are_stored_in_blocks(self):
        with tempfile.TemporaryDirectory() as t:
            src, out = Path(t) / "a.mkv", Path(t) / "b.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=24:duration=10", "-f", "lavfi", "-i", "sine=duration=10",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "ac3", src], check=True)
            subprocess.run(appletv.ffmpeg_args(src, appletv.plan(appletv.probe(src)), out), check=True)
            self.assertTrue(appletv.moov_first(out))
            b, at, chunks = out.read_bytes(), 0, []
            while (at := b.find(b"stco", at + 1)) > 0:
                chunks.append(struct.unpack(">I", b[at + 8:at + 12])[0])
            self.assertEqual(len(chunks), 2)
            self.assertLess(max(chunks), 30)  # (a scrap per frame: 240 and more)
