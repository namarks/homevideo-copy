"""How the library's grid is laid out (static/js/layout.js), run with Node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js/layout.js"
MADE = """
const m = await import(process.argv[1]);
const at = (kind, date, more = {}) => ({ kind, date, year: date ? +date.slice(0, 4) : null,
  decade: date ? date.slice(0, 3) + "0s" : null, title: "", people: [], area: null, ...more });
const many = (n, kind, date, more) => Array.from({ length: n }, () => at(kind, date, more));
const shape = groups => groups.map(g => [g.label, g.blocks.map(b => [b.form, b.sub, b.items.length])]);
const count = groups => groups.reduce((t, g) => t + g.blocks.reduce((n, b) => n + b.items.length, 0), 0);
"""


def _run(body):
    res = subprocess.run(["node", "--input-type=module", "-e", MADE + body, str(JS)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_each_kind_gets_its_own_form_under_the_year():
    out = _run("""
    const list = [...many(3, "video", "1995-03-01"), at("document", "1995-04-01"), ...many(2, "photo", "1995-05-01")];
    console.log(JSON.stringify(shape(m.layoutOf(list, "old"))));
    """)
    assert out == [["1995", [["cards", "", 3], ["tiles", "May", 2], ["pages", "", 1]]]]


def test_sparse_years_share_a_heading_and_nothing_is_lost():
    out = _run("""
    const letters = ["1921-03-05", "1925", "1927-01-01", "1956-04-19"].map(d => at("document", d));
    const list = [...letters, ...many(19, "video", "1990-04-01"), ...many(19, "video", "1991-04-01"), at("video", null)];
    const g = m.layoutOf(list, "old");
    const back = m.layoutOf([...list].reverse(), "new");
    console.log(JSON.stringify({ g: shape(g), n: count(g), back: back.map(x => x.label), short: g.map(x => x.short) }));
    """)
    assert out["g"] == [["1921 – 1956", [["pages", "", 4]]], ["1990", [["cards", "", 19]]],
                        ["1991", [["cards", "", 19]]], ["Date unknown", [["cards", "", 1]]]]
    assert out["n"] == 43
    assert "1921 – 1956" in out["back"]
    assert out["short"][-1] == "No date"


def test_a_few_things_over_many_years_go_by_the_decade():
    out = _run("""
    const list = ["1911", "1925", "1925", "1927", "1941"].map(d => at("document", d));
    console.log(JSON.stringify(shape(m.layoutOf(list, "old"))));
    """)
    assert [g[0] for g in out] == ["1910s", "1920s", "1940s"]


def test_photos_go_by_the_month_and_a_big_day_stands_alone():
    out = _run("""
    const town = { area: "Carmel, California", people: ["Gilbert"] };
    const list = [...many(8, "photo", "2016-12-20"), ...many(7, "photo", "2016-08-20"),
      ...many(30, "photo", "2016-08-13", town), ...many(9, "photo", "2016-08-02")];
    const g = m.layoutOf(list, "new");
    console.log(JSON.stringify({ g: shape(g), note: g[0].blocks[2].note, n: count(g) }));
    """)
    assert out["g"] == [["2016", [["tiles", "December", 8], ["tiles", "August", 7],
                                  ["tiles", "Saturday, August 13", 30], ["tiles", "Earlier in August", 9]]]]
    assert out["note"] == "Carmel · Gilbert"
    assert out["n"] == 54


def test_tape_order_and_recipes():
    out = _run("""
    const tape = m.layoutOf([at("video", "1995", { tape: "02" }), at("video", "1990", { tape: "13" }), at("photo", "2016-01-01")], "tape");
    const recipes = m.layoutOf([at("recipe", null, { title: "Soup" })], "old");
    console.log(JSON.stringify([shape(tape), shape(recipes)]));
    """)
    assert [g[0] for g in out[0]] == ["Tape 02", "Tape 13", "Not from a tape"]
    assert out[1] == [["", [["recipes", "", 1]]]]


def test_a_film_the_family_made_is_not_from_a_tape():
    out = _run("""
    const film = at("video", "2020-01-01", { tape: "Our Film - cut 2", date_source: "compilation-created" });
    console.log(JSON.stringify([m.fromTape(film), m.fromTape(at("video", "1995", { tape: "02" })), m.fromTape(at("photo", "1995")),
      shape(m.layoutOf([film], "tape"))]));
    """)
    assert out[:3] == [False, True, False]
    assert [g[0] for g in out[3]] == ["Not from a tape"]


def test_small_helpers():
    out = _run("""
    console.log(JSON.stringify({
      sort: [m.sortFor("", new Set(["Photos"])), m.sortFor("", new Set()), m.sortFor("old", new Set(["Photos"])), m.sortFor("", new Set(["Photos", "Videos"])),
             m.sortFor("tape", new Set(["Photos"])), m.sortFor("tape", new Set(["Videos"])), m.sortFor("", new Set(["Videos"])), m.sortFor("", new Set(["Documents"])), m.sortFor("", new Set(["Photos"]), true)],
      ratio: [m.ratioOf({ w: 3000, h: 4000 }), m.ratioOf({ w: 9000, h: 1000 }), m.ratioOf({})],
      hours: [m.hoursOf(90000), m.hoursOf(3600), m.hoursOf(900), m.hoursOf(20)],
      words: [m.countWords([at("photo"), at("photo", null, { clip: true })]), m.countWords([])],
      rest: m.notInTitle(["Gilbert Vance", "Imogen Vance", "Al Reed"], "Gilbert's birthday at Alma's, with Imogen"),
      spread: [m.spread(3, 6), m.spread(10, 4)],
    }));
    """)
    assert out["sort"] == ["new", "new", "old", "new", "new", "tape", "old", "old", "old"]
    assert out["ratio"] == [0.75, 2.4, 1.333]
    assert out["hours"] == ["25 hours", "1 hour", "15 minutes", "1 minute"]
    assert out["words"] == ["1 video and 1 photo", ""]
    assert out["rest"] == ["Al Reed"]
    assert out["spread"] == [[0, 1, 2], [0, 3, 6, 9]]


def test_the_group_of_a_time_another_heading_names_in_either_order():
    out = _run("""
    const groups = [2001, 1994, 1993, 1987].map(year => ({ all: [{ year }] }));
    console.log(JSON.stringify([groups, groups.slice().reverse()].map(g => ["1990s", "1993", "1985 \\u2013 1988", "1950s", ""].map(l => m.groupAt(g, l)))));
    """)
    assert out == [[1, 2, 3, -1, -1], [1, 1, 0, -1, -1]]
