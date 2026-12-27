"""What the search offers from the first letter on (static/js/ideas.js), run with Node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js"
MADE = """
const m = await import(process.argv[1] + "/ideas.js");
const at = (kind, year, more = {}) => ({ kind, date: `${year}-06-01`, year, title: "", people: [], occasions: [], area: null, ...more });
const items = [at("video", 1994, { occasions: ["Christmas"], people: ["Greta Vance"] }), at("photo", 1994, { area: "Lakeside, Maine" }),
  at("photo", 2004, { area: "Lakeside, Maine", people: ["Greta Vance"], w: 4, h: 3 }), at("photo", 2005, { area: "Grovetown, Ohio" }),
  at("document", 2004, { people: ["Greta Vance"] })];
const people = [{ name: "Greta Vance", n: 9, born: "b. 1950" }, { name: "Gilbert Vance", n: 20, more: ["Pop"] }, { name: "Åsa Reed", n: 1 }];
const ideas = m.ideasOf(items, people);
const ask = (q, n) => { const r = m.ideasFor(ideas, q, n); return [r.kept, r.list.map(i => i.label)]; };
"""


def _run(body):
    res = subprocess.run(["node", "--input-type=module", "-e", MADE + f"console.log(JSON.stringify({body}))", str(JS)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_people_places_years_and_days_from_the_first_letter():
    out = _run("[ask('g'), ask('lake'), ask('199'), ask('chr'), ask('pop'), ask('asa'), ask('vance')]")
    assert out == [["", ["Gilbert Vance", "Greta Vance", "Grovetown, Ohio"]], ["", ["Lakeside, Maine"]], ["", ["1994"]],
                   ["", ["Christmas"]], ["", ["Gilbert Vance"]], ["", ["Åsa Reed"]], ["", ["Gilbert Vance", "Greta Vance"]]]


def test_the_last_word_is_gone_on_from_and_the_rest_kept():
    assert _run("[ask('Greta chr'), ask('greta v'), ask('xqzvw'), ask('')]") == [
        ["Greta", ["Christmas"]], ["", ["Greta Vance"]], ["", []], ["", []]]


def test_what_choosing_one_asks_for_and_what_stands_for_it():
    out = _run("[ideas.find(i => i.label === 'Lakeside, Maine'), m.usualIdeas(ideas).map(i => i.label)]")
    assert out[0]["pick"] == {"areas": ["Lakeside, Maine"]} and out[0]["note"] == "Place · 2 photos"
    assert out[0]["cover"]["year"] == 2004  # (the one with someone on it)
    # A letter never stands for a year, though someone is named in it.
    assert _run("ideas.find(i => i.label === '2004').cover.kind") == "photo"
    # Two relatives of one name are told apart by birth year.
    assert _run("ideas.filter(i => i.kind === 'person').map(i => i.note)") == ["Person · b. 1950", "Person", "Person"]
    assert out[1] == ["Gilbert Vance", "Greta Vance", "Lakeside, Maine", "Christmas"]
