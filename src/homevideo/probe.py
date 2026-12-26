"""Read stream and container metadata from a video with ffprobe."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

# Codecs where every frame is a keyframe, so a stream copy can cut on any frame.
INTRA_ONLY_CODECS = {
    "dvvideo",
    "mjpeg",
    "ffv1",
    "huffyuv",
    "ffvhuff",
    "prores",
    "rawvideo",
    "v210",
    "dnxhd",
    "utvideo",
}


@dataclass
class ProbeResult:
    path: Path
    duration: float
    video_codec: str | None
    fps: float | None
    width: int | None
    height: int | None
    has_audio: bool
    creation_time: str | None
    timecode: str | None
    tags: dict[str, str] = field(default_factory=dict)
    # Channel count of each audio stream, in stream order.
    audio_channels: list[int] = field(default_factory=list)

    @property
    def intra_only(self) -> bool:
        return self.video_codec in INTRA_ONLY_CODECS


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if path is None:
        raise RuntimeError(f"{name} not found on PATH; install ffmpeg first")
    return path


def _parse_rate(rate: str | None) -> float | None:
    if not rate or rate in ("0/0", "0"):
        return None
    try:
        return float(Fraction(rate))
    except (ValueError, ZeroDivisionError):
        return None


def probe(path: Path) -> ProbeResult:
    ffprobe = require_tool("ffprobe")
    out = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    data = json.loads(out)
    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    has_audio = any(s.get("codec_type") == "audio" for s in streams)

    # Merge tags from container and video stream; container wins.
    tags: dict[str, str] = {}
    if video:
        tags.update({k.lower(): v for k, v in (video.get("tags") or {}).items()})
    tags.update({k.lower(): v for k, v in (fmt.get("tags") or {}).items()})

    duration = float(fmt.get("duration") or (video or {}).get("duration") or 0.0)

    return ProbeResult(
        path=path,
        duration=duration,
        video_codec=(video or {}).get("codec_name"),
        fps=_parse_rate((video or {}).get("avg_frame_rate"))
        or _parse_rate((video or {}).get("r_frame_rate")),
        width=(video or {}).get("width"),
        height=(video or {}).get("height"),
        has_audio=has_audio,
        creation_time=tags.get("creation_time") or tags.get("date"),
        timecode=tags.get("timecode"),
        tags=tags,
        audio_channels=[
            int(s.get("channels") or 0) for s in streams if s.get("codec_type") == "audio"
        ],
    )
