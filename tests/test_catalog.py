import csv
import json

from homevideo.cli import main


def _manifest(name, clips, events=None):
    doc = {"source": {"file": name, "duration": clips[-1]["end"]}, "clips": clips}
    if events:
        doc["events"] = events
    return doc


def test_catalog_lists_tapes_in_natural_order_with_dates(tmp_path):
    out = tmp_path / "out"
    clips = [
        {"index": 1, "start": 0.0, "end": 60.0, "recorded_at": "1991-05-23",
         "recorded_at_source": "on-screen"},
        {"index": 2, "start": 60.0, "end": 200.0, "recorded_at": "1991-05-23",
         "recorded_at_source": "on-screen-inherited", "people": ["Dana"]},
    ]
    events = [
        {"event": 1, "first_clip": 1, "last_clip": 1, "start": 0.0, "end": 60.0,
         "title": "Kitchen games", "description": "A puzzle at the table.", "location": None},
        {"event": 2, "first_clip": 2, "last_clip": 2, "start": 60.0, "end": 200.0,
         "title": "Kites | picnic", "description": "Kites by the water.", "location": "lake shore"},
    ]
    for name, doc in [("10", _manifest("10.mov", clips)), ("3", _manifest("3.mov", clips, events))]:
        (out / name).mkdir(parents=True)
        (out / name / "clips.json").write_text(json.dumps(doc))
    assert main(["catalog", str(out)]) == 0
    text = (out / "catalog.md").read_text()
    assert text.index("## Tape 3") < text.index("## Tape 10")
    assert "| 0:00 to 1:00 | 1991-05-23 | Kitchen games | A puzzle at the table. | 1-1 |" in text
    assert "| ~1991-05-23 | Kites / picnic | Kites by the water. (lake shore) People: Dana. |" in text
    assert "(not described yet)" in text
    rows = list(csv.DictReader((out / "catalog.csv").open()))
    assert [r["tape"] for r in rows] == ["3", "3", "10"]
    assert rows[1]["date_certainty"] == "approximate" and rows[0]["date_certainty"] == "read on screen"


def test_certainty_names_the_strongest_source():
    from homevideo.catalog import certainty

    assert certainty({"manual", "dv-timestamp"}) == "confirmed"
    assert certainty({"dv-timestamp", "on-screen-inherited"}) == "camera data"
    assert certainty({"on-screen-event", "on-screen-inherited"}) == "read on screen"
    assert certainty({"on-screen-described"}) == "read on screen"
    assert certainty({"on-screen-inherited"}) == "approximate"
