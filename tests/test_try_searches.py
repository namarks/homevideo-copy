"""scripts/try_searches.py: the page's own search, tried from the command line. (Needs node.)"""

import json
import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from homevideo.site import demo

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "try_searches.py"


@pytest.mark.skipif(not shutil.which("node"), reason="needs node")
def test_searches_are_tried_on_copies_and_scored(tmp_path):
    root = demo.build(tmp_path / "demo")

    def kept():
        """What the site's own database holds for the search."""
        with closing(sqlite3.connect(root / "site.db")) as db:
            return db.execute("SELECT * FROM item_words ORDER BY 1, 2").fetchall()
    before = kept()
    app = demo.demo_app(root)
    sid = next(s["id"] for s in app.library_payload()["scenes"] if s["people"] and not s["blank"])
    scenes = [s for s in app.library_payload()["scenes"] if not s["blank"]]
    who = next(s for s in scenes if s["id"] == sid)["people"][0]
    (tmp_path / "seen.jsonl").write_text(json.dumps({"item": f"scene:{sid}", "kind": "seen", "segments": [
        {"at": 2, "text": "Someone sits."}, {"at": 5, "text": "Someone juggles. (circus)"}]}) + "\n")
    (tmp_path / "searches").write_text("".join(json.dumps(s) + "\n" for s in (
        {"q": f"{who} juggling around", "right": [f"{sid}@6"]}, {"q": "circus", "right": ["0:0"]}, {"q": "cake"})))
    r = subprocess.run([sys.executable, SCRIPT, root / "out", "--db", root / "site.db", "--faces", root / "faces.db",
                        "--words", tmp_path / "seen.jsonl", "--searches", tmp_path / "searches"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert f"{sid} at 5 s: Someone juggles." in r.stdout
    assert "2 searches: right one first in 1, among the first five in 1; opened at the moment in 1 of 1" in r.stdout
    assert kept() == before

    # In the page's own order: the newest first (undated last), not as the tapes are numbered.
    def dates(scenes):
        return [s["date"] if s["year"] else "" for s in scenes]
    assert dates(scenes) != sorted(dates(scenes), reverse=True)
    (tmp_path / "searches").write_text(json.dumps({"q": "e"}) + "\n")
    r = subprocess.run([sys.executable, SCRIPT, root / "out", "--db", root / "site.db", "--faces", root / "faces.db",
                        "--searches", tmp_path / "searches", "--top", "999"], capture_output=True, text=True)
    by_id = {s["id"]: s for s in scenes}
    found = [by_id[line.split()[0]] for line in r.stdout.splitlines() if line.startswith("  ")]
    assert len(found) > 5 and dates(found) == sorted(dates(found), reverse=True)
