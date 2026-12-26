import json
import shutil
import subprocess
from collections import Counter
from pathlib import Path

from conftest import needs_ffmpeg

from homevideo.cli import main
from homevideo.trim import keyframe_near, out_point


def _two_tone(path: Path, parts: list[tuple[str, float]], key_at: float | None = None) -> None:
    """A clip of solid colours in a row, encoded like the tape clips (H.264 with
    B-frames), optionally with a keyframe forced at ``key_at`` seconds."""
    inputs, total = [], 0.0
    for colour, seconds in parts:
        inputs += ["-f", "lavfi", "-i", f"color=c={colour}:s=320x240:r=30000/1001:d={seconds}"]
        total += seconds
    inputs += ["-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={total}"]
    chain = "".join(f"[{i}:v]" for i in range(len(parts)))
    cmd = [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y", *inputs,
           "-filter_complex", f"{chain}concat=n={len(parts)}:v=1:a=0[v]", "-map", "[v]",
           "-map", f"{len(parts)}:a", "-c:v", "libx264", "-preset", "fast", "-crf", "20",
           "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest"]
    if key_at is not None:
        cmd += ["-force_key_frames", str(key_at)]
    subprocess.run(cmd + [str(path)], check=True)


def _colours(path: Path) -> Counter:
    """How many frames of each (rounded) colour the video shows."""
    raw = subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-i", str(path), "-vf",
                          "scale=1:1", "-fps_mode", "passthrough", "-f", "rawvideo",
                          "-pix_fmt", "rgb24", "-"], capture_output=True, check=True).stdout
    names = Counter()
    for i in range(0, len(raw), 3):
        r, g, b = raw[i:i + 3]
        names["red" if r > 200 else "blue" if b > 200 else "green" if g > 100 else "other"] += 1
    return names


def test_cut_points_follow_decode_order():
    # (pts, dts, keyframe): the keyframe shown at 2.0 is stored before two
    # frames that are shown earlier.
    packets = [(0.0, -0.1, True), (0.1, 0.0, False), (2.0, 1.8, True), (1.9, 1.9, False),
               (1.8, 2.0, False), (2.1, 2.1, False)]
    assert keyframe_near(packets, 2.02) == 2.0
    assert keyframe_near(packets, 1.0) is None
    assert abs(out_point(packets, 2.0) - 1.75) < 1e-9  # half a 0.1 s frame early
    assert out_point(packets, 9.0) is None


@needs_ffmpeg
def test_scene_leaves_out_a_stray_fragment_without_touching_the_clip(tmp_path, monkeypatch,
                                                                     capsys):
    monkeypatch.chdir(tmp_path)
    tape = Path("out") / "09"
    tape.mkdir(parents=True)
    # Clip 1 opens with 1.2 s of an older recording (blue), clip 2 ends with 0.7 s of one.
    _two_tone(tape / "09_clip001.mp4", [("blue", 1.2345), ("red", 3)], key_at=1.2345)
    _two_tone(tape / "09_clip002.mp4", [("green", 2), ("blue", 0.7)])
    clips = [{"index": 1, "file": "09_clip001.mp4", "start": 100.0, "end": 104.234,
              "recorded_at": None, "recorded_at_source": None, "people": []},
             {"index": 2, "file": "09_clip002.mp4", "start": 104.234, "end": 106.934,
              "recorded_at": None, "recorded_at_source": None, "people": []}]
    manifest = {"source": {"file": "09.mov", "path": str(tmp_path / "tapes" / "09.mov")},
                "clips": clips,
                "events": [{"event": 1, "first_clip": 1, "last_clip": 2, "title": "Tea party",
                            "description": None}]}
    (tape / "clips.json").write_text(json.dumps(manifest))
    dest = Path("scenes")
    scene = dest / "09" / "09_scene001.mp4"

    assert main(["scenes", "out", "--dest", str(dest)]) == 0
    assert _colours(scene)["blue"] > 50

    before = {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in tape.glob("*.mp4")}
    # No keyframe half a second in: a stream copy cannot start there.
    assert main(["trim", str(tape), "--clip", "1", "--from", "0.5", "--reason", "x"]) == 2
    assert "needs a re-encode" in capsys.readouterr().out
    assert main(["trim", str(tape), "--clip", "1", "--from", "1.23"]) == 2  # no reason
    assert main(["trim", str(tape), "--clip", "9", "--from", "1.23", "--reason", "x"]) == 2
    assert main(["trim", str(tape), "--clip", "2", "--to", "9", "--reason", "x"]) == 2
    assert main(["trim", str(tape), "--clip", "1", "--from", "1.23",
                 "--reason", "older recording under this one", "--dry-run"]) == 0
    assert "keep" not in json.loads((tape / "clips.json").read_text())["clips"][0]

    assert main(["trim", str(tape), "--clip", "1", "--from", "1.23",
                 "--reason", "older recording under this one"]) == 0
    assert main(["trim", str(tape), "--clip", "2", "--to", "2.002",
                 "--reason", "older recording under this one"]) == 0
    doc = json.loads((tape / "clips.json").read_text())
    assert abs(doc["clips"][0]["keep"]["from"] - 1.2345) < 0.02  # snapped to the keyframe
    assert doc["clips"][1]["keep"] == {"to": 2.002, "reason": "older recording under this one"}

    assert main(["scenes", "out", "--dest", str(dest)]) == 0
    shown = _colours(scene)
    assert shown["blue"] == 0 and shown["other"] == 0
    assert 88 <= shown["red"] <= 91 and 56 <= shown["green"] <= 60
    record = json.loads((tape / "clips.json").read_text())["scenes"][0]
    assert [p["clip"] for p in record["left_out"]] == [1, 2]
    # The source span is the scene's own footage, without the fragments.
    assert abs(record["source"]["start"] - 101.2345) < 0.02
    assert record["source"]["end"] == 106.236
    assert "Original: 09.mov, 00:01:41.2" in (dest / "09" / "09_scene001.mp4.xmp").read_text()
    # The clip files are exactly as they were.
    assert before == {p.name: (p.stat().st_size, p.stat().st_mtime_ns)
                      for p in tape.glob("*.mp4")}

    stamp = scene.stat().st_mtime_ns
    assert main(["scenes", "out", "--dest", str(dest)]) == 0
    assert scene.stat().st_mtime_ns == stamp

    # Using the whole clip again rejoins the scene with the fragment back.
    assert main(["trim", str(tape), "--clip", "1", "--clear"]) == 0
    assert main(["scenes", "out", "--dest", str(dest)]) == 0
    assert _colours(scene)["blue"] > 30
    assert "left_out" in json.loads((tape / "clips.json").read_text())["scenes"][0]
    assert main(["trim", str(tape), "--clip", "2", "--clear"]) == 0
    assert main(["scenes", "out", "--dest", str(dest)]) == 0
    assert "left_out" not in json.loads((tape / "clips.json").read_text())["scenes"][0]


def test_saving_a_manifest_never_writes_through_a_link(tmp_path):
    """A link left at the temporary name must not send the write elsewhere."""
    from homevideo.batch import save_manifest

    tape = tmp_path / "source-tape.mov"
    tape.write_bytes(b"tape bytes")
    out = tmp_path / "out"
    out.mkdir()
    (out / "clips.json.part").symlink_to(tape)
    save_manifest(out, {"clips": []})
    assert tape.read_bytes() == b"tape bytes"
    assert json.loads((out / "clips.json").read_text()) == {"clips": []}
    assert not (out / "clips.json").is_symlink()
    assert not (out / "clips.json.part").exists()
