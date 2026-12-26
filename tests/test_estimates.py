import json

import pytest

from homevideo.cli import main
from homevideo.estimates import check_entry, load_file
from homevideo.scenes import is_guess, plan_tape, scene_date, scene_tags, scene_text


def _clip(i, recorded_at=None, source=None):
    return {"index": i, "file": f"30_clip{i:03d}.mov", "start": float(i), "end": float(i + 1),
            "recorded_at": recorded_at, "recorded_at_source": source, "people": []}


def _event(n, first, last, title=""):
    return {"event": n, "first_clip": first, "last_clip": last, "title": title,
            "description": None}


def _tape(tmp_path, stem, clips, events):
    folder = tmp_path / stem
    folder.mkdir()
    manifest = {"source": {"file": f"{stem}.mov", "path": f"/tapes/{stem}.mov"},
                "clips": clips, "events": events}
    (folder / "clips.json").write_text(json.dumps(manifest))
    return folder


def _read(folder):
    return json.loads((folder / "clips.json").read_text())


def test_entry_is_checked_and_shaped():
    entry = check_entry({"date": "2004-03-04", "between": ["2002-11-03", "2004-05-09"],
                         "basis": "a kite, recorded over a cooking class", "confidence": "low"},
                        "tape 30 scene 2")
    assert entry == {"date": "2004-03-04", "precision": "range",
                     "between": ["2002-11-03", "2004-05-09"],
                     "basis": "a kite, recorded over a cooking class", "reviewed": True,
                     "confidence": "low"}
    # A single day needs no range; a range alone is an era, filed at its middle.
    assert check_entry({"date": "1998-04-12", "basis": "egg hunt"}, "x")["precision"] == "month"
    era = check_entry({"between": ["1940-01-01", "1959-12-31"], "basis": "old film"}, "x")
    assert era["era"] is True and era["date"] == "1949-12-31"
    for bad in ({"date": "2004-03-04"},  # no basis
                {"date": "2005-01-01", "between": ["2002-11-03", "2004-05-09"], "basis": "b"},
                {"between": ["2004-05-09", "2002-11-03"], "basis": "b"},  # backwards
                {"date": "March 2004", "basis": "b"},
                {"date": "2004-03-04", "basis": "b", "confidence": "sure"},
                {"date": "2004-03-04", "basis": "b", "notes": "x"}):
        with pytest.raises(ValueError):
            check_entry(bad, "x")


def test_reviewed_estimate_replaces_the_automatic_one(tmp_path, capsys):
    clips = [_clip(1), _clip(2), _clip(3, "2004-06-16T10:00:00", "dv-timestamp")]
    folder = _tape(tmp_path, "30", clips, [_event(1, 1, 1), _event(2, 2, 2), _event(3, 3, 3)])
    wanted = tmp_path / "reviewed.json"
    wanted.write_text(json.dumps({"30": {
        "2": {"date": "2004-03-04", "between": ["2002-11-03", "2004-05-09"],
              "basis": "a kite, recorded over a cooking class", "confidence": "low"},
        "3": {"date": "2004-03-05", "basis": "same day"}}}))
    assert load_file(wanted)["30"][2]["reviewed"] is True

    assert main(["estimates", str(tmp_path), "--file", str(wanted), "--dry-run"]) == 0
    assert "reviewed_dates" not in _read(folder)
    assert main(["estimates", str(tmp_path), "--file", str(wanted)]) == 0
    out = capsys.readouterr().out
    assert "2 reviewed estimate(s)" in out and "scene 3 has a date on its clips" in out

    manifest = _read(folder)
    assert manifest["reviewed_dates"]["2"]["clips"] == [2, 2]
    first, second, third = plan_tape(manifest)
    # Scene 1 has no entry: the automatic estimate stays.
    assert first["date_estimate"]["basis"] == "dated scenes around it on the same tape"
    assert second["date_estimate"]["date"] == "2004-03-04"
    assert scene_date(second) == ("2004-03-04", True) and not is_guess(second)
    assert "Date/Approximate" in scene_tags(second)
    assert ("Date estimated: about 2004-03-04, between 2002-11-03 and 2004-05-09 "
            "(a kite, recorded over a cooking class).") in scene_text(second)[1]
    # A date on the clips themselves wins over a reviewed estimate.
    assert third["date"] == "2004-06-16" and third["date_estimate"] is None

    # Events redrawn: scene 2 now means other clips, so its entry no longer applies.
    manifest["events"] = [_event(1, 1, 1), _event(2, 2, 3)]
    manifest["clips"][2]["recorded_at"] = None
    assert plan_tape(manifest)[1]["date_estimate"] is None

    # An empty object clears the tape; other tapes are untouched.
    wanted.write_text(json.dumps({"30": {}}))
    assert main(["estimates", str(tmp_path), "--file", str(wanted)]) == 0
    assert "reviewed_dates" not in _read(folder)


def test_era_and_single_day_notes(tmp_path):
    folder = _tape(tmp_path, "old film", [_clip(1), _clip(2)], [_event(1, 1, 1), _event(2, 2, 2)])
    wanted = tmp_path / "reviewed.json"
    wanted.write_text(json.dumps({"old film": {
        "1": {"between": ["1940-01-01", "1959-12-31"], "basis": "black and white film"},
        "2": {"date": "1998-04-12", "basis": "egg hunt = Easter Sunday"}}}))
    assert main(["estimates", str(tmp_path), "--file", str(wanted)]) == 0
    era, day = plan_tape(_read(folder))
    assert "Date estimated: between 1940 and 1959 (black and white film)." in scene_text(era)[1]
    assert "Date estimated: 1998-04-12 (egg hunt = Easter Sunday)." in scene_text(day)[1]


def test_bad_files_change_nothing(tmp_path, capsys):
    folder = _tape(tmp_path, "30", [_clip(1)], [_event(1, 1, 1)])
    wanted = tmp_path / "reviewed.json"
    for doc in ({"99": {"1": {"date": "2004-03-04", "basis": "b"}}},  # no such tape
                {"30": {"7": {"date": "2004-03-04", "basis": "b"}}},  # no such scene
                {"30": {"1": {"date": "2004-03-04"}}}):  # no basis
        wanted.write_text(json.dumps(doc))
        assert main(["estimates", str(tmp_path), "--file", str(wanted)]) == 2
        assert "reviewed_dates" not in _read(folder)
    assert "error:" in capsys.readouterr().out
