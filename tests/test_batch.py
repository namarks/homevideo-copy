import json
import shutil
import subprocess
from datetime import datetime

import pytest

from conftest import needs_ffmpeg
from homevideo.batch import check_out_root
from homevideo.cli import main
from homevideo.dvmeta import parse_recording_time, recording_time_at
from homevideo.probe import probe
from homevideo.stills import keyframe_times


def test_keyframe_times_spread_through_the_clip():
    assert keyframe_times(10, 14) == [12.0]
    assert keyframe_times(0, 30) == [7.5, 22.5]
    assert len(keyframe_times(0, 3600)) == 6


def test_frame_without_packs_has_no_recording_time():
    assert parse_recording_time(bytes([0xFF]) * 120000) is None
    assert parse_recording_time(b"") is None


def test_output_inside_tape_folder_is_refused(tmp_path):
    tape = tmp_path / "tapes" / "01.mov"
    with pytest.raises(RuntimeError):
        check_out_root(tmp_path / "tapes" / "out", [tape])
    with pytest.raises(RuntimeError):
        check_out_root(tmp_path / "tapes", [tape])
    check_out_root(tmp_path / "out", [tape])


@needs_ffmpeg
def test_dv_recording_time_is_read_from_the_stream(tmp_path):
    # ffmpeg's raw DV muxer stamps creation_time into the recording-date packs.
    path = tmp_path / "stamped.dv"
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=s=720x480:r=30000/1001:d=3",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
         "-metadata", "creation_time=1998-07-04T12:34:56Z",
         "-c:v", "dvvideo", "-pix_fmt", "yuv411p", "-c:a", "pcm_s16le", "-ac", "2",
         str(path)],
        check=True,
    )
    assert recording_time_at(path, 0.0) == datetime(1998, 7, 4, 12, 34, 56)
    assert recording_time_at(path, 2.0) == datetime(1998, 7, 4, 12, 34, 58)


@needs_ffmpeg
def test_batch_indexes_then_cuts_and_resumes(dv_tape, tmp_path):
    out = tmp_path / "out"
    tapes = str(dv_tape.parent)
    assert main(["batch", tapes, "-o", str(out), "--stages", "index"]) == 0
    tape_out = out / dv_tape.stem
    manifest = json.loads((tape_out / "clips.json").read_text())
    assert manifest["stages"] == {"index": "done", "clips": "pending"}
    assert len(manifest["clips"]) == 3
    for clip in manifest["clips"]:
        assert clip["file"].endswith(".mp4")
        assert not (tape_out / clip["file"]).exists()  # index cuts no video
        assert clip["keyframes"] and (tape_out / clip["keyframes"][0]).exists()
    assert (tape_out / manifest["sheets"][0]).exists()

    assert main(["batch", tapes, "-o", str(out), "--preset", "ultrafast"]) == 0
    manifest = json.loads((tape_out / "clips.json").read_text())
    assert manifest["stages"]["clips"] == "done"
    for clip in manifest["clips"]:
        info = probe(tape_out / clip["file"])
        assert info.video_codec == "h264"
        assert abs(info.duration - clip["duration"]) < 0.2
    assert not list(tape_out.glob("*.part.*"))

    # A second run finds everything in place and leaves the clips alone.
    before = {p.name: p.stat().st_mtime_ns for p in tape_out.glob("*.mp4")}
    assert main(["batch", tapes, "-o", str(out), "--preset", "ultrafast"]) == 0
    assert before == {p.name: p.stat().st_mtime_ns for p in tape_out.glob("*.mp4")}
    status = json.loads((out / "batch-status.json").read_text())
    assert status["tapes"][dv_tape.stem]["clips"] == "3/3"


@needs_ffmpeg
def test_two_mono_tracks_become_one_stereo_track(tmp_path):
    tapes = tmp_path / "tapes"
    tapes.mkdir()
    src = tapes / "twomono.mov"
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", "color=c=red:s=720x480:r=30000/1001:d=3",
         "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
         "-f", "lavfi", "-i", "sine=frequency=880:sample_rate=48000:duration=3",
         "-map", "0:v", "-map", "1:a", "-map", "2:a",
         "-c:v", "dvvideo", "-pix_fmt", "yuv411p", "-c:a", "pcm_s16le", "-ac", "1",
         str(src)],
        check=True,
    )
    assert probe(src).audio_channels == [1, 1]
    out = tmp_path / "out"
    assert main(["batch", str(src), "-o", str(out), "--preset", "ultrafast"]) == 0
    manifest = json.loads((out / "twomono" / "clips.json").read_text())
    clip = probe(out / "twomono" / manifest["clips"][0]["file"])
    assert clip.audio_channels == [2]


@needs_ffmpeg
def test_index_reuses_cuts_from_an_interrupted_run(dv_tape, tmp_path, monkeypatch):
    out = tmp_path / "out"
    assert main(["batch", str(dv_tape), "-o", str(out), "--stages", "index", "--jobs", "1"]) == 0
    tape_out = out / dv_tape.stem
    manifest = json.loads((tape_out / "clips.json").read_text())
    # Put the tape back to "cuts found, stills not finished".
    manifest["stages"]["index"] = "cuts"
    for clip in manifest["clips"]:
        clip["keyframes"] = []
    (tape_out / "clips.json").write_text(json.dumps(manifest))
    shutil.rmtree(tape_out / "keyframes")

    import homevideo.batch as batch

    def no_detection(*args, **kwargs):
        raise AssertionError("cuts should be reused, not detected again")

    monkeypatch.setattr(batch, "detect_scenes", no_detection)
    summary = batch.index_tape(dv_tape, batch.BatchOptions(out=out))
    assert summary["index"] == "done" and summary["clips_total"] == 3
    redone = json.loads((tape_out / "clips.json").read_text())
    assert redone["stages"]["index"] == "done"
    assert all(c["keyframes"] for c in redone["clips"])
    assert [c["start"] for c in redone["clips"]] == [c["start"] for c in manifest["clips"]]


@needs_ffmpeg
def test_clips_can_go_to_a_separate_folder(dv_tape, tmp_path):
    out, share = tmp_path / "out", tmp_path / "share" / "family-clips"
    args = ["batch", str(dv_tape), "-o", str(out), "--clips-out", str(share),
            "--preset", "ultrafast"]
    # Nothing is indexed yet, so a clips-only pass with --skip-unindexed does nothing.
    assert main([*args, "--stages", "clips", "--skip-unindexed"]) == 0
    assert not share.exists()
    assert main(args) == 0
    tape_out, tape_share = out / dv_tape.stem, share / dv_tape.stem
    manifest = json.loads((tape_out / "clips.json").read_text())
    assert manifest["stages"]["clips"] == "done"
    assert manifest["clips_dir"] == str(tape_share.resolve())
    for clip in manifest["clips"]:
        assert (tape_share / clip["file"]).exists()
        assert not (tape_out / clip["file"]).exists()
    assert json.loads((tape_share / "clips.json").read_text())["clips_dir"] == manifest["clips_dir"]
    assert (tape_share / "clips.csv").exists()
    assert not list(tape_share.glob("*.part*")) and not list((tape_out / ".work").iterdir())
    # The clips folder must not sit inside the tape folder either.
    assert main(["batch", str(dv_tape), "-o", str(out),
                 "--clips-out", str(dv_tape.parent / "clips")]) == 1
