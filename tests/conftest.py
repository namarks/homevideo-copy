import shutil
import subprocess
from pathlib import Path

import pytest

needs_ffmpeg = pytest.mark.skipif(
    shutil.which("ffmpeg") is None, reason="ffmpeg not installed"
)


def _make_tape(path: Path, codec_args: list[str], fmt_size: str) -> Path:
    """Three 4-second solid-color 'scenes' plus a tone, concatenated."""
    ffmpeg = shutil.which("ffmpeg")
    colors = ["red", "green", "blue"]
    inputs: list[str] = []
    for c in colors:
        inputs += ["-f", "lavfi", "-i", f"color=c={c}:s={fmt_size}:r=30000/1001:d=4"]
    inputs += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=12"]
    filt = "[0:v][1:v][2:v]concat=n=3:v=1:a=0,noise=alls=8:allf=t[v]"
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *inputs,
         "-filter_complex", filt, "-map", "[v]", "-map", "3:a",
         "-metadata", "creation_time=1994-07-04T12:00:00Z",
         "-metadata", "date=1994-07-04",  # AVI keeps only this (ICRD)
         *codec_args, str(path)],
        check=True,
    )
    return path


@pytest.fixture(scope="session")
def dv_tape(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("tapes") / "tape01.mov"
    return _make_tape(
        path,
        ["-c:v", "dvvideo", "-pix_fmt", "yuv411p", "-c:a", "pcm_s16le", "-ar", "48000"],
        "720x480",
    )


@pytest.fixture(scope="session")
def h264_tape(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("tapes") / "tape02.mp4"
    return _make_tape(
        path,
        ["-c:v", "libx264", "-g", "300", "-pix_fmt", "yuv420p", "-c:a", "aac"],
        "320x240",
    )


@pytest.fixture(autouse=True)
def _fresh_face_versions(monkeypatch):
    """Tests write faces.db directly and look right away: no reuse of the
    faces version in the site (App.faces_version), and no older faces build
    answering while a new one is made (App.STALE_OK), unless a test asks for it."""
    from homevideo.site.server import App
    monkeypatch.setattr(App, "VERSION_TTL", 0.0)
    monkeypatch.setattr(App, "STALE_OK", False)
