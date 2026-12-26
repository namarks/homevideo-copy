import csv
import json

from conftest import needs_ffmpeg
from homevideo.cli import main, seconds_to_timecode
from homevideo.detect import Scene, merge_short_scenes
from homevideo.probe import probe


def test_timecode_format():
    assert seconds_to_timecode(0) == "00:00:00.000"
    assert seconds_to_timecode(3725.5) == "01:02:05.500"


def test_merge_short_scenes():
    scenes = [Scene(0, 5), Scene(5, 5.5), Scene(5.5, 10)]
    assert merge_short_scenes(scenes, 2) == [Scene(0, 5.5), Scene(5.5, 10)]


def test_short_scene_joins_side_with_weaker_cut():
    # Short scene at 5-6.5 s: strong cut before it, weak cut after it, so it is
    # the start of the next recording and joins that one.
    scenes = [Scene(0, 5), Scene(5, 6.5, cut_score=80.0), Scene(6.5, 12, cut_score=30.0)]
    assert merge_short_scenes(scenes, 2) == [Scene(0, 5), Scene(5, 12, cut_score=80.0)]
    # Reverse the scores and it joins the recording before it.
    scenes = [Scene(0, 5), Scene(5, 6.5, cut_score=30.0), Scene(6.5, 12, cut_score=80.0)]
    assert merge_short_scenes(scenes, 2) == [Scene(0, 6.5), Scene(6.5, 12, cut_score=80.0)]


def test_merge_short_first_scene():
    scenes = [Scene(0, 1), Scene(1, 10)]
    assert merge_short_scenes(scenes, 2) == [Scene(0, 10)]


@needs_ffmpeg
def test_dv_tape_is_stream_copied(dv_tape, tmp_path):
    assert main(["split", str(dv_tape), "-o", str(tmp_path)]) == 0
    out = tmp_path / dv_tape.stem
    manifest = json.loads((out / "clips.json").read_text())

    assert manifest["settings"]["mode"] == "copy"
    assert manifest["source"]["video_codec"] == "dvvideo"
    assert manifest["source"]["creation_time"].startswith("1994-07-04")
    clips = manifest["clips"]
    assert len(clips) == 3
    for clip in clips:
        assert abs(clip["duration"] - 4.0) < 0.2
        path = out / clip["file"]
        assert path.exists()
        info = probe(path)
        assert info.video_codec == "dvvideo"  # not re-encoded
        assert info.has_audio
        assert abs(info.duration - clip["duration"]) < 0.2

    rows = list(csv.DictReader((out / "clips.csv").open()))
    assert [r["file"] for r in rows] == [c["file"] for c in clips]


@needs_ffmpeg
def test_long_gop_tape_is_reencoded(h264_tape, tmp_path):
    assert main(["split", str(h264_tape), "-o", str(tmp_path)]) == 0
    out = tmp_path / h264_tape.stem
    manifest = json.loads((out / "clips.json").read_text())
    assert manifest["settings"]["mode"] == "reencode"
    assert len(manifest["clips"]) == 3
    for clip in manifest["clips"]:
        assert clip["file"].endswith(".mp4")
        assert abs(probe(out / clip["file"]).duration - 4.0) < 0.2


@needs_ffmpeg
def test_dry_run_writes_only_sidecars(dv_tape, tmp_path):
    assert main(["split", str(dv_tape), "-o", str(tmp_path), "--dry-run"]) == 0
    out = tmp_path / dv_tape.stem
    assert sorted(p.name for p in out.iterdir()) == ["clips.csv", "clips.json"]
    clips = json.loads((out / "clips.json").read_text())["clips"]
    assert len(clips) == 3 and all(c["file"] is None for c in clips)


def test_same_stem_inputs_are_rejected(tmp_path):
    from homevideo.cli import find_stem_collisions

    a, b, c = tmp_path / "a" / "tape.mov", tmp_path / "b" / "tape.mov", tmp_path / "x.mov"
    assert find_stem_collisions([a, b, c]) == {a.resolve(), b.resolve()}
    assert find_stem_collisions([a, a]) == set()


@needs_ffmpeg
def test_output_folder_owned_by_other_tape_is_refused(dv_tape, tmp_path):
    import shutil

    assert main(["split", str(dv_tape), "-o", str(tmp_path), "--dry-run"]) == 0
    other = tmp_path / "elsewhere" / dv_tape.name
    other.parent.mkdir()
    shutil.copy(dv_tape, other)
    assert main(["split", str(other), "-o", str(tmp_path), "--dry-run"]) == 1
    # Re-running the original tape into its own folder still works.
    assert main(["split", str(dv_tape), "-o", str(tmp_path), "--dry-run"]) == 0


@needs_ffmpeg
def test_short_opening_shot_stays_with_its_recording(tmp_path):
    """Red 4 s | blue 1.5 s | navy 4 s: the 1.5 s blue shot opens the blue/navy
    recording, so it must join the navy clip, not the red one."""
    import shutil
    import subprocess

    tape = tmp_path / "tape.mov"
    ffmpeg = shutil.which("ffmpeg")
    parts = [("red", 4), ("0x2040ff", 1.5), ("0x1830c0", 4)]
    args = []
    for color, dur in parts:
        args += ["-f", "lavfi", "-i", f"color=c={color}:s=320x240:r=30:d={dur}"]
    subprocess.run(
        [ffmpeg, "-loglevel", "error", "-y", *args, "-filter_complex",
         "concat=n=3:v=1:a=0", "-c:v", "mjpeg", "-q:v", "3", str(tape)],
        check=True,
    )
    assert main(["split", str(tape), "-o", str(tmp_path / "out"), "--dry-run",
                 "--threshold", "8"]) == 0
    clips = json.loads((tmp_path / "out" / "tape" / "clips.json").read_text())["clips"]
    assert len(clips) == 2
    assert abs(clips[0]["end"] - 4.0) < 0.1
