import csv
import json

from homevideo.cli import main
from homevideo.events import validate


def _event(first, last, **extra):
    return {"first_clip": first, "last_clip": last, "title": f"Event {first}", **extra}


def test_validate_requires_every_clip_exactly_once():
    assert validate({"events": [_event(1, 2), _event(3, 5)]}, 5) == []
    assert validate({"events": [_event(1, 2), _event(4, 5)]}, 5)  # clip 3 missing
    assert validate({"events": [_event(1, 3), _event(3, 5)]}, 5)  # clip 3 twice
    assert validate({"events": [_event(1, 4)]}, 5)  # stops early
    assert validate({"events": []}, 5)
    assert validate({"events": [_event(1, 5, on_screen_date="May 1991")]}, 5)
    assert validate({"events": [_event(1, 5, on_screen_date="1991-02-30")]}, 5)
    assert validate({"events": [_event(1, 5, on_screen_date="1991-19-39")]}, 5)


def test_events_are_copied_onto_clips(tmp_path):
    tape = tmp_path / "03"
    tape.mkdir()
    clips = [
        {"index": i, "file": f"03_clip{i:03d}.mp4", "start": float(i), "end": float(i + 1),
         "recorded_at": None, "recorded_at_source": None}
        for i in range(1, 4)
    ]
    clips[2]["recorded_at"], clips[2]["recorded_at_source"] = "1991-07-08", "on-screen"
    (tape / "clips.json").write_text(json.dumps({"clips": clips}))
    (tape / "events.json").write_text(json.dumps({
        "described_by": "test",
        "events": [
            _event(1, 2, description="Kitchen games", location_guess=None,
                   on_screen_date="1991-05-23", confidence="high"),
            _event(3, 3, location_guess="lake shore", on_screen_date="1991-01-01"),
        ],
    }))
    assert main(["events", str(tape)]) == 0
    manifest = json.loads((tape / "clips.json").read_text())
    first, _, third = manifest["clips"]
    assert (first["event"], first["title"], first["description"]) == (1, "Event 1", "Kitchen games")
    assert (first["recorded_at"], first["recorded_at_source"]) == ("1991-05-23", "on-screen-described")
    # A date already on the clip is kept.
    assert (third["recorded_at"], third["recorded_at_source"]) == ("1991-07-08", "on-screen")
    assert third["location"] == "lake shore"
    assert [e["start"] for e in manifest["events"]] == [1.0, 3.0]
    rows = list(csv.DictReader((tape / "clips.csv").open()))
    assert rows[0]["title"] == "Event 1" and rows[2]["location"] == "lake shore"

    # Correct the first event's date, drop it from nothing else, and re-apply:
    # the clips follow the events file, and the stronger date is still kept.
    doc = json.loads((tape / "events.json").read_text())
    doc["events"][0]["on_screen_date"] = "1991-05-24"
    (tape / "events.json").write_text(json.dumps(doc))
    assert main(["events", str(tape)]) == 0
    clips = json.loads((tape / "clips.json").read_text())["clips"]
    assert clips[0]["recorded_at"] == "1991-05-24"
    doc["events"][0]["on_screen_date"] = None
    (tape / "events.json").write_text(json.dumps(doc))
    assert main(["events", str(tape)]) == 0
    clips = json.loads((tape / "clips.json").read_text())["clips"]
    assert (clips[0]["recorded_at"], clips[0]["recorded_at_source"]) == (None, None)
    assert (clips[2]["recorded_at"], clips[2]["recorded_at_source"]) == ("1991-07-08", "on-screen")


def test_bad_events_file_changes_nothing(tmp_path):
    tape = tmp_path / "03"
    tape.mkdir()
    original = json.dumps({"clips": [{"index": 1, "start": 0.0, "end": 1.0}]})
    (tape / "clips.json").write_text(original)
    (tape / "events.json").write_text(json.dumps({"events": [_event(1, 2)]}))
    assert main(["events", str(tape)]) == 1
    assert (tape / "clips.json").read_text() == original


def _tape(tmp_path, sources):
    """A tape folder whose clips carry the given (recorded_at, source) pairs."""
    tape = tmp_path / "out" / "03"
    tape.mkdir(parents=True)
    clips = [
        {"index": i, "file": f"03_clip{i:03d}.mp4", "start": float(i), "end": float(i + 1),
         "recorded_at": when, "recorded_at_source": source}
        for i, (when, source) in enumerate(sources, start=1)
    ]
    (tape / "clips.json").write_text(json.dumps({"clips": clips}))
    return tape


def test_a_date_read_in_one_clip_dates_the_whole_event(tmp_path):
    # Clip 3 was read by OCR; clips 1-2 were only inherited from an earlier day.
    tape = _tape(tmp_path, [
        ("1991-05-23", "on-screen-inherited"), ("1991-05-23", "on-screen-inherited"),
        ("1991-06-21", "on-screen"), ("1991-06-21", "on-screen-inherited"),
        ("1991-06-21", "on-screen-inherited"), ("1994-01-01", "manual"),
    ])
    (tape / "events.json").write_text(json.dumps({"events": [
        _event(1, 4),  # holds the OCR reading
        _event(5, 5, on_screen_date="1991-07-08"),  # described date beats inherited
        _event(6, 6, on_screen_date="1991-07-08"),  # manual date is kept
    ]}))
    assert main(["events", str(tape)]) == 0
    clips = json.loads((tape / "clips.json").read_text())["clips"]
    got = [(c["recorded_at"], c["recorded_at_source"]) for c in clips]
    assert got == [
        ("1991-06-21", "on-screen-event"), ("1991-06-21", "on-screen-event"),
        ("1991-06-21", "on-screen"), ("1991-06-21", "on-screen-event"),
        ("1991-07-08", "on-screen-described"), ("1994-01-01", "manual"),
    ]


def test_merge_dates_copies_readings_and_reapplies_events(tmp_path):
    tape = _tape(tmp_path, [(None, None), (None, None), ("1994-01-01", "manual")])
    live = json.loads((tape / "clips.json").read_text())
    live["clips"][0]["title"] = "kept"  # something another step wrote meanwhile
    (tape / "clips.json").write_text(json.dumps(live))
    (tape / "events.json").write_text(json.dumps({"events": [_event(1, 3)]}))
    export = tmp_path / "dates" / "03"
    export.mkdir(parents=True)
    dated = {"date_scan": {"engine": "test"}, "clips": [
        {"index": 1, "start": 1.0, "recorded_at": None, "recorded_at_source": None,
         "ocr_text": None, "date_readings": []},
        {"index": 2, "start": 2.0, "recorded_at": "1991-06-21", "recorded_at_source": "on-screen",
         "ocr_text": "JUN. 21 1991", "date_readings": [{"seconds": 2.5}]},
        {"index": 3, "start": 3.0, "recorded_at": "1991-06-21",
         "recorded_at_source": "on-screen-inherited", "ocr_text": "JUN. 21 1991"},
    ]}
    (export / "clips.json").write_text(json.dumps(dated))
    assert main(["merge-dates", str(tmp_path / "dates"), str(tmp_path / "out")]) == 0
    clips = json.loads((tape / "clips.json").read_text())["clips"]
    assert [(c["recorded_at"], c["recorded_at_source"]) for c in clips] == [
        ("1991-06-21", "on-screen-event"), ("1991-06-21", "on-screen"), ("1994-01-01", "manual"),
    ]
    assert clips[0]["title"] == "Event 1" and clips[1]["ocr_text"] == "JUN. 21 1991"
    # An export that does not line up with the live clips is refused.
    dated["clips"][1]["start"] = 9.0
    (export / "clips.json").write_text(json.dumps(dated))
    assert main(["merge-dates", str(tmp_path / "dates"), str(tmp_path / "out")]) == 1


def test_scene_numbers_are_kept_and_used_once():
    assert validate({"events": [_event(1, 2, scene=1), _event(3, 5, scene=3)]}, 5) == []
    assert validate({"events": [_event(1, 2), _event(3, 5, scene=4)]}, 5) == []
    assert validate({"events": [_event(1, 2, scene=2), _event(3, 5, scene=2)]}, 5)
    assert validate({"events": [_event(1, 2, scene=3), _event(3, 5)]}, 5)  # 3 then 2, by its place
    # (A video cut off another one later has a new number, wherever it is on the tape.)
    assert validate({"events": [_event(1, 2, scene=3), _event(3, 5, scene=2)]}, 5) == []
    assert validate({"events": [_event(1, 5, scene=0)]}, 5)
    assert validate({"events": [_event(1, 5, scene="2")]}, 5)
    assert validate({"events": [_event(1, 5, scene=True)]}, 5)


def test_a_merged_event_leaves_a_gap_instead_of_renumbering(tmp_path):
    tape = tmp_path / "08"
    tape.mkdir()
    clips = [{"index": i, "file": f"08_clip{i:03d}.mp4", "start": float(i), "end": float(i + 1),
              "recorded_at": None, "recorded_at_source": None} for i in range(1, 5)]
    (tape / "clips.json").write_text(json.dumps({"clips": clips}))
    # Events 1 and 2 were merged; event 3 keeps its number.
    (tape / "events.json").write_text(json.dumps({"events": [
        _event(1, 3, scene=1), _event(4, 4, scene=3)]}))
    assert main(["events", str(tape)]) == 0
    manifest = json.loads((tape / "clips.json").read_text())
    assert [c["event"] for c in manifest["clips"]] == [1, 1, 1, 3]
    assert [e["event"] for e in manifest["events"]] == [1, 3]
