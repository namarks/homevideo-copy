import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

from conftest import needs_ffmpeg

from homevideo.cli import main
import pytest

from homevideo.scenes import (
    _fingerprint,
    container_tags,
    is_guess,
    parse_size,
    parse_span,
    plan_tape,
    region_names,
    scene_tags,
    scene_text,
    tape_estimate,
    tape_guesses,
    xmp_sidecar,
)


def _clip(i, recorded_at=None, source=None, people=None):
    return {"index": i, "file": f"07_clip{i:03d}.mp4", "start": float(i), "end": float(i + 1),
            "recorded_at": recorded_at, "recorded_at_source": source, "people": people or []}


def _event(n, first, last, title="", description=None):
    return {"event": n, "first_clip": first, "last_clip": last, "title": title,
            "description": description}


def _manifest(clips, events, stem="07", folder="/tapes"):
    return {"source": {"file": f"{stem}.mov", "path": f"{folder}/{stem}.mov"},
            "clips": clips, "events": events}


def test_dates_are_estimated_from_dated_scenes_around_them():
    clips = [_clip(1, "1991-05-23T10:00:00", "dv-timestamp"), _clip(2), _clip(3),
             _clip(4, "1991-05-31", "on-screen"), _clip(5), _clip(6, "1992-01-04", "on-screen"),
             _clip(7)]
    events = [_event(1, 1, 1), _event(2, 2, 3), _event(3, 4, 4), _event(4, 5, 5),
              _event(5, 6, 6), _event(6, 7, 7)]
    scenes = plan_tape(_manifest(clips, events))
    assert [s["date"] for s in scenes] == ["1991-05-23", None, "1991-05-31", None,
                                           "1992-01-04", None]
    between, across_years, after_last = (scenes[1]["date_estimate"], scenes[3]["date_estimate"],
                                         scenes[5]["date_estimate"])
    # Placed by position between the dates around it, so a timeline keeps tape order.
    assert between["precision"] == "month" and between["date"] == "1991-05-27"
    assert across_years["precision"] == "range" and across_years["date"] == "1991-09-17"
    assert across_years["between"] == ["1991-05-31", "1992-01-04"]
    # Past the last dated scene, only "after" is known.
    assert after_last["precision"] == "after" and after_last["date"] == "1992-01-04"
    assert "recorded after 1992-01-04" in scene_text(scenes[5])[1]
    assert "Date/Approximate" in scene_tags(scenes[1])
    assert "Date/Approximate" not in scene_tags(scenes[0])
    assert "between 1991-05-31 and 1992-01-04" in scene_text(scenes[3])[1]


def test_undated_tape_falls_between_its_neighbours():
    spans = {"06": ("1990-03-01", "1990-08-11"), "08": ("1990-09-01", "1990-12-24"),
             "12": ("1993-01-01", "1993-02-01")}
    guess = tape_estimate("07", spans)
    assert guess["precision"] == "year" and guess["between"] == ["1990-08-11", "1990-09-01"]
    assert tape_estimate("10", spans)["precision"] == "range"
    # At the ends of the numbering only one side is known.
    first = tape_estimate("05", spans)
    assert first["precision"] == "before" and first["date"] == "1990-03-01"
    assert tape_estimate("13", spans)["precision"] == "after"
    assert tape_estimate("intro", spans) is None
    # Neighbours filmed out of order: the tape falls within their whole span.
    jumbled = tape_estimate("23", {"22": ("2004-10-19", "2004-10-19"),
                                   "25": ("2004-06-15", "2004-06-15")})
    assert jumbled["between"] == ["2004-06-15", "2004-10-19"]
    assert "out of order" in jumbled["basis"]
    scenes = plan_tape(_manifest([_clip(1), _clip(2), _clip(3)],
                                 [_event(1, 1, 1), _event(2, 2, 2), _event(3, 3, 3)]), guess)
    assert scenes[0]["date_estimate"]["basis"] == "neighbouring tapes"
    # Spread across the gap in tape order.
    assert [s["date_estimate"]["date"] for s in scenes] == ["1990-08-16", "1990-08-21",
                                                            "1990-08-27"]
    assert plan_tape(_manifest([_clip(1)], [_event(1, 1, 1)]))[0]["date_estimate"] is None
    assert "Date/Undated" in scene_tags(plan_tape(_manifest([_clip(1)], [_event(1, 1, 1)]))[0])


def test_sidecar_is_valid_xmp_with_people_and_tags():
    clips = [_clip(1, "1991-12-25", "on-screen", ["Josephine Calloway"]),
             _clip(2, None, None, ["Ben Calloway", "Josephine Calloway"])]
    events = [_event(1, 1, 2, "Christmas morning", "Opening presents by the tree & fire")]
    scene = plan_tape(_manifest(clips, events))[0]
    root = ET.fromstring(xmp_sidecar(scene))
    ns = {"rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
          "dc": "http://purl.org/dc/elements/1.1/",
          "exif": "http://ns.adobe.com/exif/1.0/",
          "Iptc4xmpExt": "http://iptc.org/std/Iptc4xmpExt/2008-02-29/",
          "digiKam": "http://www.digikam.org/ns/1.0/",
          "lr": "http://ns.adobe.com/lightroom/1.0/"}
    desc = root.find("rdf:RDF/rdf:Description", ns)
    assert desc.find("dc:title/rdf:Alt/rdf:li", ns).text == "Christmas morning"
    assert "& fire" in desc.find("dc:description/rdf:Alt/rdf:li", ns).text
    assert desc.find("exif:DateTimeOriginal", ns).text == "1991-12-25T12:01:00"
    people = [li.text for li in desc.findall("Iptc4xmpExt:PersonInImage/rdf:Bag/rdf:li", ns)]
    assert people == ["Ben Calloway", "Josephine Calloway"]
    tags = [li.text for li in desc.findall("digiKam:TagsList/rdf:Seq/rdf:li", ns)]
    assert tags == ["People/Ben Calloway", "People/Josephine Calloway", "Occasion/Christmas", "Tape/07"]
    hier = [li.text for li in desc.findall("lr:hierarchicalSubject/rdf:Bag/rdf:li", ns)]
    assert "Occasion|Christmas" in hier


def test_face_regions_name_each_person_over_the_whole_frame():
    clips = [_clip(1, "1991-11-18", "on-screen", ["Gilbert", 'Ben "Benny" Calloway'])]
    scene = plan_tape(_manifest(clips, [_event(1, 1, 1, "Dinner")]))[0]
    plain = xmp_sidecar(scene)
    # No names, no block: the sidecar stays byte-identical to earlier runs.
    assert xmp_sidecar(scene, regions=((640, 480), [])) == plain
    assert "mwg-rs" not in plain
    names = region_names(scene, ["gilbert"])  # case does not matter
    assert names == ['Ben "Benny" Calloway']
    root = ET.fromstring(xmp_sidecar(scene, regions=((640, 480), region_names(scene))))
    ns = {"rdf": "http://www.w3.org/1999/02/22-rdf-syntax-ns#",
          "mwg-rs": "http://www.metadataworkinggroup.com/schemas/regions/",
          "stDim": "http://ns.adobe.com/xap/1.0/sType/Dimensions#",
          "stArea": "http://ns.adobe.com/xmp/sType/Area#"}
    regions = root.find("rdf:RDF/rdf:Description/mwg-rs:Regions", ns)
    dims = regions.find("mwg-rs:AppliedToDimensions", ns)
    assert (dims.get(f"{{{ns['stDim']}}}w"), dims.get(f"{{{ns['stDim']}}}h")) == ("640", "480")
    faces = regions.findall("mwg-rs:RegionList/rdf:Bag/rdf:li/rdf:Description", ns)
    assert [f.get(f"{{{ns['mwg-rs']}}}Name") for f in faces] == ['Ben "Benny" Calloway', "Gilbert"]
    assert all(f.get(f"{{{ns['mwg-rs']}}}Type") == "Face" for f in faces)
    area = faces[0].find("mwg-rs:Area", ns)
    assert [area.get(f"{{{ns['stArea']}}}{k}") for k in "xywh"] == ["0.5", "0.5", "1", "1"]
    assert parse_size("640x480") == (640, 480)
    for bad in ("640", "0x480", "axb", "640x"):
        with pytest.raises(ValueError):
            parse_size(bad)


def _make_clip(path: Path, color: str, size: str = "320x240", seconds: int = 2) -> None:
    subprocess.run(
        [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
         "-f", "lavfi", "-i", f"color=c={color}:s={size}:r=30000/1001:d={seconds}",
         "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate=48000:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-shortest", str(path)],
        check=True,
    )


def _duration(path: Path) -> float:
    out = subprocess.run([shutil.which("ffprobe"), "-v", "error", "-show_entries",
                          "format=duration:format_tags=title,creation_time", "-of", "json",
                          str(path)], capture_output=True, text=True, check=True).stdout
    return json.loads(out)["format"]


@needs_ffmpeg
def test_scenes_join_clips_by_stream_copy(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    out = Path("out")  # relative, as typed on the command line
    tape = out / "07"
    tape.mkdir(parents=True)
    for i, color in enumerate(["red", "green", "blue"], start=1):
        _make_clip(tape / f"07_clip{i:03d}.mp4", color)
    _make_clip(tape / "07_clip004.mp4", "white", size="640x480")
    clips = [_clip(1, "1994-07-04", "on-screen", ["Walt Calloway"]), _clip(2), _clip(3),
             _clip(4)]
    events = [_event(1, 1, 2, "Fourth of July at the lake"), _event(2, 3, 4, "Fireworks")]
    (tape / "clips.json").write_text(
        json.dumps(_manifest(clips, events, folder=str(tmp_path / "tapes"))))
    dest = Path("scenes")

    # Never inside the raw-tape folder.
    raw = tmp_path / "tapes"
    assert main(["scenes", str(out), "--dest", str(raw / "scenes")]) == 2
    assert not raw.exists()

    assert main(["scenes", str(out), "--dest", str(dest), "--dry-run"]) == 0
    assert not dest.exists()

    # Scene 2 mixes picture sizes, so it is skipped rather than joined badly.
    assert main(["scenes", str(out), "--dest", str(dest)]) == 0
    first = dest / "07" / "07_scene001.mp4"
    info = _duration(first)
    assert abs(float(info["duration"]) - 4.0) < 0.3
    assert info["tags"]["title"] == "Fourth of July at the lake"
    assert info["tags"]["creation_time"].startswith("1994-07-04")
    sidecar = (dest / "07" / "07_scene001.mp4.xmp").read_text()
    assert "Activity/Lake" in sidecar and "People/Walt Calloway" in sidecar
    assert not (dest / "07" / "07_scene002.mp4").exists()
    manifest = json.loads((tape / "clips.json").read_text())
    first_rec, second_rec = manifest["scenes"]
    assert first_rec["file"] == "07_scene001.mp4" and "problem" not in first_rec
    assert "different stream settings" in second_rec["problem"]
    assert manifest["clips"] == clips  # clip records untouched
    assert not (tape / ".work").exists()

    # The sidecar says where the footage sits in the original tape file.
    assert "<dc:source>07.mov 00:00:01.000-00:00:03.000</dc:source>" in sidecar
    assert "Original: 07.mov, 00:00:01.000 to 00:00:03.000." in sidecar
    assert first_rec["source"]["file"] == "07.mov"
    assert "Original:" not in str(info["tags"])

    # A second run leaves the written scene alone.
    stamp = first.stat().st_mtime_ns
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07"]) == 0
    assert first.stat().st_mtime_ns == stamp

    # A record from before the source line (one combined stamp, made with a
    # sidecar that had no source) only gets its sidecar rewritten.
    doc = json.loads((tape / "clips.json").read_text())
    scene = plan_tape(doc)[0]
    paths = [tape / f for f in scene["clip_files"]]
    old_xmp = xmp_sidecar(scene, with_source=False)
    doc["scenes"][0]["fingerprint"] = _fingerprint(scene, paths, old_xmp,
                                                   container_tags(scene))
    del doc["scenes"][0]["video_fingerprint"]
    (tape / "clips.json").write_text(json.dumps(doc))
    (dest / "07" / "07_scene001.mp4.xmp").write_text(old_xmp)
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07"]) == 0
    assert first.stat().st_mtime_ns == stamp
    assert "Original: 07.mov" in (dest / "07" / "07_scene001.mp4.xmp").read_text()
    assert "video_fingerprint" in json.loads((tape / "clips.json").read_text())["scenes"][0]

    # Face regions only rewrite the sidecar, and a skip list leaves out
    # people Immich already found on that scene.
    skip = tmp_path / "skip.json"
    skip.write_text(json.dumps({"07_scene001.mp4": []}))
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07",
                 "--face-regions", "640x480", "--skip-faces", str(skip)]) == 0
    assert first.stat().st_mtime_ns == stamp
    with_regions = (dest / "07" / "07_scene001.mp4.xmp").read_text()
    assert 'mwg-rs:Name="Walt Calloway"' in with_regions
    skip.write_text(json.dumps({"07_scene001.mp4": ["Walt Calloway"]}))
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07",
                 "--face-regions", "640x480", "--skip-faces", str(skip)]) == 0
    assert "mwg-rs" not in (dest / "07" / "07_scene001.mp4.xmp").read_text()
    assert first.stat().st_mtime_ns == stamp
    assert main(["scenes", str(out), "--dest", str(dest), "--skip-faces", str(skip)]) == 2
    assert main(["scenes", str(out), "--dest", str(dest), "--face-regions", "640"]) == 2
    skip.write_text(json.dumps({"07_scene001.mp4": "Walt Calloway"}))
    assert main(["scenes", str(out), "--dest", str(dest), "--face-regions", "640x480",
                 "--skip-faces", str(skip)]) == 2

    # Merging the two events leaves scene 2's file behind; it is listed for
    # review, never deleted (removing output on the share is the owner's call).
    _make_clip(tape / "07_clip004.mp4", "white")
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07"]) == 0
    assert (dest / "07" / "07_scene002.mp4").exists()
    doc = json.loads((tape / "clips.json").read_text())
    doc["events"] = [_event(1, 1, 4, "Fourth of July at the lake")]
    (tape / "clips.json").write_text(json.dumps(doc))
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07"]) == 0
    doc = json.loads((tape / "clips.json").read_text())
    assert doc["stale_scene_files"] == ["07_scene002.mp4"]
    assert (dest / "07" / "07_scene002.mp4").exists()
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07"]) == 0
    assert json.loads((tape / "clips.json").read_text())["stale_scene_files"] == [
        "07_scene002.mp4"]
    (dest / "07" / "07_scene002.mp4").unlink()
    (dest / "07" / "07_scene002.mp4.xmp").unlink()
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07"]) == 0
    assert "stale_scene_files" not in json.loads((tape / "clips.json").read_text())
    stamp = first.stat().st_mtime_ns

    # A deleted sidecar is restored without rejoining the video.
    (dest / "07" / "07_scene001.mp4.xmp").unlink()
    assert main(["scenes", str(out), "--dest", str(dest), "--tape", "07"]) == 0
    assert (dest / "07" / "07_scene001.mp4.xmp").exists()
    assert first.stat().st_mtime_ns == stamp

    # Fingerprints belong to the last destination: build elsewhere, retitle,
    # come back, and the first destination is rewritten, not trusted.
    assert main(["scenes", str(out), "--dest", "elsewhere"]) == 0
    doc = json.loads((tape / "clips.json").read_text())
    doc["events"][0]["title"] = "Fourth of July picnic"
    (tape / "clips.json").write_text(json.dumps(doc))
    assert main(["scenes", str(out), "--dest", "elsewhere"]) == 0
    assert main(["scenes", str(out), "--dest", str(dest)]) == 0
    assert "Fourth of July picnic" in (dest / "07" / "07_scene001.mp4.xmp").read_text()

    # A written scene whose clips later stop matching is skipped, and stays
    # flagged on every run after, rather than passing as unchanged.
    _make_clip(tape / "07_clip002.mp4", "green", size="640x480")
    assert main(["scenes", str(out), "--dest", str(dest)]) == 0
    assert "problem" in json.loads((tape / "clips.json").read_text())["scenes"][0]
    assert main(["scenes", str(out), "--dest", str(dest)]) == 0
    record = json.loads((tape / "clips.json").read_text())["scenes"][0]
    assert "different stream settings" in record["problem"]
    assert "fingerprint" not in record


@needs_ffmpeg
def test_dv_clips_join_into_a_mov_scene(tmp_path):
    out = tmp_path / "out"
    tape = out / "03"
    tape.mkdir(parents=True)
    for i, color in enumerate(["red", "green"], start=1):
        subprocess.run(
            [shutil.which("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
             "-f", "lavfi", "-i", f"color=c={color}:s=720x480:r=30000/1001:d=1",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1",
             "-c:v", "dvvideo", "-pix_fmt", "yuv411p", "-c:a", "pcm_s16le", "-shortest",
             str(tape / f"03_clip{i:03d}.mov")],
            check=True,
        )
    clips = [dict(_clip(1, "1994-07-04"), file="03_clip001.mov"),
             dict(_clip(2), file="03_clip002.mov")]
    (tape / "clips.json").write_text(json.dumps(
        _manifest(clips, [_event(1, 1, 2, "Parade")], stem="03", folder=str(tmp_path / "t"))))
    assert main(["scenes", str(out), "--dest", str(tmp_path / "scenes")]) == 0
    scene = tmp_path / "scenes" / "03" / "03_scene001.mov"
    assert abs(float(_duration(scene)["duration"]) - 2.0) < 0.3
    assert json.loads((tape / "clips.json").read_text())["scenes"][0]["file"] == scene.name


def test_scenes_refuse_a_linked_tape_folder(tmp_path):
    out, dest, raw = tmp_path / "out", tmp_path / "scenes", tmp_path / "raw"
    tape = out / "07"
    tape.mkdir(parents=True)
    (tape / "clips.json").write_text(json.dumps(
        _manifest([_clip(1, "1994-07-04")], [_event(1, 1, 1, "Parade")], folder=str(raw))))
    raw.mkdir()
    dest.mkdir()
    os.symlink(raw, dest / "07")
    assert main(["scenes", str(out), "--dest", str(dest)]) == 1
    assert list(raw.iterdir()) == []


def test_undated_span_spreads_a_guess_over_tapes_nothing_can_date():
    def m(stem, clips, events):
        return (Path(f"/out/{stem}"), _manifest(clips, events, stem=stem))

    manifests = {
        "02": m("02", [_clip(1, "1991-07-15", "on-screen")], [_event(1, 1, 1)]),
        "VHS 1": m("VHS 1", [_clip(1), _clip(2), _clip(3)],
                   [_event(1, 1, 1), _event(2, 2, 2), _event(3, 3, 3)]),
        "VHS 2": m("VHS 2", [_clip(1)], [_event(1, 1, 1)]),
    }
    assert tape_guesses(manifests)["VHS 1"] is None
    guesses = tape_guesses(manifests, parse_span("1990-01-01:1999-12-31"))
    assert guesses["02"] is None
    first, second = guesses["VHS 1"], guesses["VHS 2"]
    assert first["precision"] == second["precision"] == "guess"
    # Sliced by event count, in tape order: three quarters, then one quarter.
    assert first["between"] == ["1990-01-01", "1997-07-01"]
    assert second["between"] == ["1997-07-01", "1999-12-31"]
    scenes = plan_tape(manifests["VHS 1"][1], first)
    dates = [s["date_estimate"]["date"] for s in scenes]
    assert dates == sorted(dates) and dates[0] > "1990-01-01"
    assert all(is_guess(s) for s in scenes)
    tags = scene_tags(scenes[0])
    assert "Date/Undated" in tags and "Date/Approximate" in tags
    assert "rough guess within 1990-1999" in scene_text(scenes[0])[1]
    assert "<exif:DateTimeOriginal>" in xmp_sidecar(scenes[0])
    with pytest.raises(ValueError):
        parse_span("1999-12-31:1990-01-01")


def test_family_edits_override_the_pipeline(tmp_path):
    from homevideo.scenes import load_edits

    clips = [_clip(1, "1991-05-23", "on-screen", ["Gilbert"]), _clip(2), _clip(3), _clip(4)]
    events = [_event(1, 1, 1, "Birthday cake"), _event(2, 2, 2, "Lake day"),
              _event(3, 3, 3, "Garden"), _event(4, 4, 4, "Porch")]
    path = tmp_path / "edits.json"
    path.write_text(json.dumps({
        "07:1": {"title": "Ben's birthday", "people": ["Ben Calloway", "Gilbert"],
                 "occasions": []},
        "07:2": {"date": "1993-07", "occasions": ["Family reunion"]},
        "07:3": {"date": "1994-02-05", "date_approximate": False, "area": "Pasadena, California",
                 "location": "Grandma's house", "gps": [34.1478, -118.1445]},
        "07:4": {"date": "1995-06-01", "date_approximate": True},
    }))
    edits = load_edits(path)
    assert set(edits) == {"07"} and set(edits["07"]) == {1, 2, 3, 4}
    s1, s2, s3, s4 = plan_tape(_manifest(clips, events), None, edits["07"])
    assert s1["title"] == "Ben's birthday" and s1["people"] == ["Ben Calloway", "Gilbert"]
    assert "Occasion/Birthday" not in scene_tags(s1)  # cleared by hand
    assert s1["date"] == "1991-05-23"  # untouched
    assert s2["date"] is None and s2["date_estimate"]["precision"] == "month"
    assert s2["date_estimate"]["date"] == "1993-07-15"
    tags = scene_tags(s2)
    assert "Occasion/Family reunion" in tags and "Activity/Lake" in tags
    assert "Date/Approximate" in tags
    assert "family's edits" in scene_text(s2)[1]
    assert s3["date"] == "1994-02-05" and s3["date_source"] == "manual"
    assert "Date/Approximate" not in scene_tags(s3)
    assert s4["date_estimate"]["precision"] == "month" and s4["date_estimate"]["date"] == "1995-06-01"
    assert "<exif:DateTimeOriginal>1994-02-05T12:03:00" in xmp_sidecar(s3)
    assert "Place/Pasadena, California/Grandma's house" in scene_tags(s3)
    xmp = xmp_sidecar(s3)
    assert "<exif:GPSLatitude>34,8.8680N</exif:GPSLatitude>" in xmp
    assert "<exif:GPSLongitude>118,8.6700W</exif:GPSLongitude>" in xmp
    ET.fromstring(xmp)
    # Places live in the sidecar only: the video's own tags do not change.
    assert container_tags(s3) == container_tags({**s3, "area": None, "place": None, "gps": None})


def test_edits_file_with_a_bad_key_is_refused(tmp_path):
    from homevideo.scenes import load_edits

    path = tmp_path / "edits.json"
    path.write_text(json.dumps({"07": {"title": "x"}}))
    with pytest.raises(ValueError):
        load_edits(path)
    assert load_edits(None) == {}
