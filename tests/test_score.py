import json
from pathlib import Path

from homevideo.cli import main
from homevideo.score import score

REFERENCE = Path(__file__).parent.parent / "reference" / "example.events.json"


def test_reference_file_is_well_formed():
    ref = json.loads(REFERENCE.read_text())
    starts = [e["start"] for e in ref["events"]]
    assert starts == sorted(starts) and starts[0] == 0.0
    assert ref["end"] > starts[-1]


def test_score_finds_events_and_flags_misses():
    ref = {"tolerance_seconds": 0.1, "events": [{"start": 0.0}, {"start": 41.5}, {"start": 200.0}]}
    clips = [{"start": 0.0}, {"start": 30.0}, {"start": 41.54}, {"start": 190.0}]
    results = score(clips, ref)
    assert [r.found for r in results] == [True, True, False]
    assert abs(results[2].offset + 10.0) < 1e-9


def test_score_command_exit_code(tmp_path, capsys):
    ref = json.loads(REFERENCE.read_text())
    clips = tmp_path / "clips.json"
    clips.write_text(json.dumps({"clips": [{"start": e["start"]} for e in ref["events"]]}))
    assert main(["score", str(clips), str(REFERENCE)]) == 0
    clips.write_text(json.dumps({"clips": [{"start": 0.0}]}))
    assert main(["score", str(clips), str(REFERENCE)]) == 1
    assert "MISS" in capsys.readouterr().out
