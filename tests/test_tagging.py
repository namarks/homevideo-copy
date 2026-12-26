import json
import subprocess

from conftest import needs_ffmpeg
from homevideo.cli import main
from homevideo.probe import probe
from homevideo.tagging import clip_tags, withdrawn_tags

CLIP = {"index": 7, "start_timecode": "00:01:00.000", "end_timecode": "00:01:09.000"}


def test_clip_tags_from_manifest_entry():
    assert clip_tags(CLIP, "03.mov") == {
        "title": "03 clip 7",
        "comment": "From 03.mov at 00:01:00.000-00:01:09.000",
    }
    full = clip_tags({**CLIP, "title": "Kite flying", "description": "Kites by the water.",
                      "recorded_at": "1991-05-23"}, "03.mov")
    assert full["title"] == "Kite flying (tape 03 clip 7)"
    assert full["description"] == "Kites by the water."
    assert full["creation_time"] == "1991-05-23T12:00:00"
    timed = clip_tags({**CLIP, "recorded_at": "1998-07-04T15:30:00"}, "03.mov")
    assert timed["creation_time"] == "1998-07-04T15:30:00"


@needs_ffmpeg
def test_tag_rewrites_only_clips_whose_tags_changed(dv_tape, tmp_path):
    out = tmp_path / "out"
    assert main(["batch", str(dv_tape), "-o", str(out), "--preset", "ultrafast"]) == 0
    tape_out = out / dv_tape.stem
    # Freshly cut clips already carry their tags.
    assert main(["tag", str(tape_out)]) == 0
    manifest = json.loads((tape_out / "clips.json").read_text())
    first = tape_out / manifest["clips"][0]["file"]
    untouched = tape_out / manifest["clips"][1]["file"]
    before = (first.stat().st_mtime_ns, untouched.stat().st_mtime_ns)
    assert main(["tag", str(tape_out)]) == 0
    assert before == (first.stat().st_mtime_ns, untouched.stat().st_mtime_ns)

    def video_frames(path):
        return subprocess.run(
            ["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0",
             "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, check=True).stdout.strip()

    frames = video_frames(first)
    manifest["clips"][0].update(title="Opening presents", recorded_at="1994-12-25",
                                description="Children open presents by the tree.")
    (tape_out / "clips.json").write_text(json.dumps(manifest))
    assert main(["tag", str(tape_out)]) == 0
    info = probe(first)
    assert info.tags["title"] == f"Opening presents (tape {dv_tape.stem} clip 1)"
    assert info.creation_time.startswith("1994-12-25")
    assert info.video_codec == "h264" and video_frames(first) == frames  # streams copied
    assert untouched.stat().st_mtime_ns == before[1]
    assert not list(tape_out.glob("*.tag.*"))
    saved = json.loads((tape_out / "clips.json").read_text())["clips"][0]
    assert saved["embedded_tags"]["creation_time"] == "1994-12-25T12:00:00"


def test_withdrawn_tags_name_what_the_file_still_carries():
    before = {"title": "Party", "description": "Cake.", "creation_time": "1996-01-01T12:00:00"}
    assert withdrawn_tags(before, {"title": "Party"}, "2020-09-22T12:30:00.000000Z") == {
        "description": "", "creation_time": "2020-09-22T12:30:00.000000Z"}
    assert withdrawn_tags(before, {"title": "Party"}, None) == {
        "description": "", "creation_time": ""}
    assert withdrawn_tags(before, before, "2020-09-22T12:30:00.000000Z") == {}
    assert withdrawn_tags(None, {"title": "Party"}, None) == {}


@needs_ffmpeg
def test_tag_takes_a_withdrawn_date_back_out_of_the_file(dv_tape, tmp_path):
    """A date that turns out wrong must not stay in the clip once clips.json drops it."""
    out = tmp_path / "out"
    assert main(["batch", str(dv_tape), "-o", str(out), "--preset", "ultrafast"]) == 0
    tape_out = out / dv_tape.stem
    path = tape_out / "clips.json"
    manifest = json.loads(path.read_text())
    clip = tape_out / manifest["clips"][0]["file"]
    undated = probe(clip).creation_time
    manifest["clips"][0].update(recorded_at="1996-01-01", description="Cake and presents.")
    path.write_text(json.dumps(manifest))
    assert main(["tag", str(tape_out)]) == 0
    assert probe(clip).creation_time.startswith("1996-01-01")
    manifest = json.loads(path.read_text())
    manifest["source"]["creation_time"] = "2020-09-22T12:30:00.000000Z"
    manifest["clips"][0].update(recorded_at=None, description=None)
    path.write_text(json.dumps(manifest))
    assert main(["tag", str(tape_out)]) == 0
    info = probe(clip)
    assert info.creation_time.startswith("2020-09-22T12:30:00")
    assert "description" not in info.tags
    saved = json.loads(path.read_text())["clips"][0]
    assert "creation_time" not in saved["embedded_tags"]
    stamp = clip.stat().st_mtime_ns
    assert main(["tag", str(tape_out)]) == 0  # nothing left to do
    assert clip.stat().st_mtime_ns == stamp
    assert undated is None or not undated.startswith("1996")


@needs_ffmpeg
def test_retag_copes_with_a_timecode_track(tmp_path):
    """Clips cut from DV tapes with timecode carry a tmcd data track, which mp4 cannot copy."""
    from homevideo.tagging import retag_file

    clip = tmp_path / "clip.mp4"
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=160x120:rate=30:duration=1",
         "-timecode", "00:01:00:00", "-c:v", "libx264", "-preset", "ultrafast", str(clip)],
        check=True)
    kinds = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "csv=p=0",
         str(clip)], capture_output=True, text=True, check=True).stdout.split()
    assert "data" in kinds  # the case that used to fail
    retag_file(clip, {"title": "Kite flying"})
    assert probe(clip).duration > 0.9
    title = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format_tags=title", "-of", "csv=p=0",
         str(clip)], capture_output=True, text=True, check=True).stdout.strip()
    assert title == "Kite flying"


@needs_ffmpeg
def test_tag_keeps_the_sidecars_beside_the_clips_current(dv_tape, tmp_path):
    """A change that leaves every clip's tags alone must still reach the share's sidecars."""
    out, share = tmp_path / "out", tmp_path / "share" / "family-clips"
    assert main(["batch", str(dv_tape), "-o", str(out), "--clips-out", str(share),
                 "--preset", "ultrafast"]) == 0
    tape_out, tape_share = out / dv_tape.stem, share / dv_tape.stem
    manifest = json.loads((tape_out / "clips.json").read_text())
    manifest["clips"][0]["unnamed_faces"] = 2  # what the people step adds; not a tag
    (tape_out / "clips.json").write_text(json.dumps(manifest, indent=2) + "\n")
    clip = tape_share / manifest["clips"][0]["file"]
    before = clip.stat().st_mtime_ns
    assert main(["tag", str(tape_out)]) == 0
    assert clip.stat().st_mtime_ns == before  # no clip file was rewritten
    shared = json.loads((tape_share / "clips.json").read_text())
    assert shared["clips"][0]["unnamed_faces"] == 2
    # A second run finds nothing to copy.
    stamp = (tape_share / "clips.json").stat().st_mtime_ns
    assert main(["tag", str(tape_out)]) == 0
    assert (tape_share / "clips.json").stat().st_mtime_ns == stamp
