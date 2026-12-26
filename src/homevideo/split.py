"""Cut a source video into clip files with ffmpeg."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from .probe import ProbeResult, require_tool

# How to write each clip.
#   copy:     stream copy, no quality loss. Frame-exact for intra-only codecs
#             such as DV; on long-GOP codecs (MPEG-2, H.264) cuts snap to keyframes.
#   reencode: H.264/AAC in MP4, frame-exact on any input.
#   auto:     copy for intra-only codecs, reencode otherwise.
MODES = ("auto", "copy", "reencode")


def resolve_mode(mode: str, info: ProbeResult) -> str:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if mode == "auto":
        return "copy" if info.intra_only else "reencode"
    return mode


def clip_extension(mode: str, source: Path) -> str:
    if mode == "reencode":
        return ".mp4"
    # Keep the source container for stream copies. Raw .dv streams carry no
    # container metadata, so wrap them in .mov instead.
    ext = source.suffix.lower()
    return ".mov" if ext in (".dv", ".dif") else ext


def build_ffmpeg_cmd(
    source: Path,
    dest: Path,
    start: float,
    end: float,
    mode: str,
    metadata: dict[str, str] | None = None,
    crf: int = 18,
    preset: str = "medium",
    join_mono_pair: bool = False,
) -> list[str]:
    """ffmpeg command for one clip.

    ``join_mono_pair``: the source has exactly two mono audio tracks (how some
    capture tools store a tape's left and right channels). When re-encoding,
    join them into one stereo track so every player plays both.
    """
    ffmpeg = require_tool("ffmpeg")
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-y"]
    # -ss before -i seeks fast; with -c copy it lands on the nearest keyframe,
    # which is every frame for DV.
    cmd += ["-ss", f"{start:.6f}", "-i", str(source), "-t", f"{end - start:.6f}"]
    if mode == "reencode" and join_mono_pair:
        cmd += ["-filter_complex", "[0:a:0][0:a:1]join=inputs=2:channel_layout=stereo[a]"]
        cmd += ["-map", "0:v:0", "-map", "[a]", "-map_metadata", "0"]
    else:
        cmd += ["-map", "0:v:0", "-map", "0:a?", "-map_metadata", "0"]
    if mode == "copy":
        cmd += ["-c", "copy"]
    else:
        cmd += [
            "-c:v",
            "libx264",
            "-crf",
            str(crf),
            "-preset",
            preset,
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "192k",
            "-movflags",
            "+faststart",
        ]
        # Interlaced tape sources should be deinterlaced when re-encoding.
        cmd += ["-vf", "bwdif=mode=send_frame:deint=interlaced"]
    for key, value in (metadata or {}).items():
        cmd += ["-metadata", f"{key}={value}"]
    cmd.append(str(dest))
    return cmd


def cut_clip(
    source: Path,
    dest: Path,
    start: float,
    end: float,
    mode: str,
    metadata: dict[str, str] | None = None,
    crf: int = 18,
    preset: str = "medium",
    join_mono_pair: bool = False,
    work_dir: Path | None = None,
) -> None:
    """Cut one clip to ``dest``.

    ffmpeg writes under a temporary name and the file is renamed when it is
    complete, so an interrupted run never leaves a half-written file that looks
    finished. With ``work_dir`` (a local folder) the clip is encoded there and
    then copied over, which suits a network share as the destination.
    """
    part_name = dest.stem + ".part" + dest.suffix
    local = (work_dir or dest.parent) / part_name
    cmd = build_ffmpeg_cmd(source, local, start, end, mode, metadata, crf, preset, join_mono_pair)
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        local.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg failed on {dest.name}: {result.stderr.strip()}")
    if work_dir is None:
        os.replace(local, dest)
        return
    remote_part = dest.with_name(part_name)
    try:
        shutil.copyfile(local, remote_part)
        os.replace(remote_part, dest)
    except OSError:
        remote_part.unlink(missing_ok=True)
        raise
    finally:
        local.unlink(missing_ok=True)
