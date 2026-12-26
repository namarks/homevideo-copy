"""Documents that belong together as one stack (static/js/stacks.js, layout.js), run with Node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js"


def _run(code, *args):
    res = subprocess.run(["node", "--input-type=module", "-e",
                          "const g = await import(process.argv[1] + '/stacks.js'), l = await import(process.argv[1] + '/layout.js'), x = JSON.parse(process.argv[2]);"
                          f"console.log(JSON.stringify({code}));", str(JS), json.dumps(args)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _doc(n, year, **more):
    return {"kind": "document", "key": f"doc:{n}", "id": f"doc:{n}", "mid": n, "title": f"Paper {n}", "year": year,
            "decade": year and f"{year // 10 * 10}s", "date": year and str(year), "date_precision": "year", **more}


ITEMS = [_doc(1, 1941), _doc(2, 1938), _doc(3, None), _doc(4, 1910), {"kind": "photo", "key": "photo:5", "year": 1950}]
ALBUMS = [{"title": "A summer", "items": ["photo:5", "doc:1"]},
          {"title": "Certificates", "description": "Births and diplomas", "items": ["doc:4"]},
          {"title": "Letters", "description": "", "items": ["doc:2", "doc:1", "doc:3"]},
          {"title": "Nothing yet", "items": []},
          {"title": "Undated", "items": ["doc:3"]},
          {"title": "On its way", "items": ["doc:99"]}]


def test_an_album_of_nothing_but_documents_is_a_stack():
    assert _run("x[0].filter(g.isStack).map(a => a.title)", ALBUMS) == ["Certificates", "Letters", "Undated", "On its way"]
    assert sorted(_run("[...g.stackedKeys(x[0])]", ALBUMS)) == ["doc:1", "doc:2", "doc:3", "doc:4", "doc:99"]


def test_the_stacks_oldest_first_with_their_years():
    got = _run("g.stacksOf(x[0], x[1])", ALBUMS, ITEMS)
    assert [(s["title"], s["count"], s["from"], s["to"], s["docs"][0]["key"]) for s in got] == [
        ("Certificates", 1, 1910, 1910, "doc:4"),
        ("Letters", 3, 1938, 1941, "doc:2"),  # (in the order they were put in)
        ("Undated", 1, None, None, "doc:3")]  # (one whose documents are not here yet waits)
    assert got[0]["description"] == "Births and diplomas"


def test_a_stack_is_shown_by_what_most_of_it_is():
    letter, card = _doc(1, 1941, title="Letter from Bruna, second scan"), _doc(2, 1941, title="Report card")
    formal, story = _doc(3, 1950, title="Letter of recommendation"), _doc(4, 1963, title="Letters to the harbor", article={"paper": "The Gazette"})
    kind = lambda *docs: _run("g.kindOf(x[0])", list(docs))
    assert [kind(letter), kind(letter, card), kind(letter, letter, card)] == ["letters", "papers", "letters"]
    assert [kind(formal), kind(story), kind(story, letter)] == ["papers", "articles", "papers"]


FOLD = """(() => { const {rows, inside} = g.folded(x[0], g.stacksOf(x[1], x[0]));
  return {inside: [...inside], rows: rows.map(r => r.stack ? [r.stack.title, r.shown.length] : r.mark ? [r.key, "in", r.mark.title] : r.key),
    groups: l.layoutOf(rows, "old").map(h => [h.label, h.items.length, h.all.length, h.links.map(k => [k.stack.title, k.count])])}; })()"""


def test_a_stack_stands_where_it_begins_and_later_headings_link_to_it():
    docs = [_doc(1, 1930), _doc(2, 1938), _doc(3, 1941), _doc(4, 1946), _doc(5, 1947), _doc(6, 1962), _doc(7, 1981), _doc(8, None), _doc(9, None)]
    got = _run(FOLD, docs, [{"title": "School", "items": ["doc:2", "doc:3", "doc:5", "doc:6", "doc:8"]}])
    assert got["rows"] == ["doc:1", ["School", 5], ["doc:3", "in", "School"], "doc:4", ["doc:5", "in", "School"],
                           ["doc:6", "in", "School"], "doc:7", "doc:9"]
    assert got["inside"] == ["doc:2", "doc:3", "doc:5", "doc:6", "doc:8"]
    assert got["groups"] == [["1930s", 2, 2, []], ["1940s", 1, 3, [["School", 2]]],
                             ["1960s", 0, 1, [["School", 1]]],  # (nothing else is from then: the link alone)
                             ["1980s", 1, 1, []], ["Date unknown", 1, 1, []]]


def test_a_filter_leaves_a_stack_what_fits_and_one_alone_stands_as_itself():
    docs = [_doc(n, 1990 + n % 3) for n in range(1, 7)]
    albums = [{"title": "Six", "items": [d["key"] for d in docs]}]
    fold = "(() => { const {rows, inside} = g.folded(x[1], g.stacksOf(x[2], x[0])); return [rows.map(r => r.stack ? g.muchOf(r.stack, r.shown) : r.key), inside.size]; })()"
    assert _run(fold, docs, docs[:2], albums) == [["2 of 6 documents, 1991 to 1992", "doc:2"], 2]  # (its second: a mark)
    assert _run(fold, docs, docs[:1], albums) == [["doc:1"], 0]


def test_a_document_in_two_stacks_is_in_both_and_counted_once():
    docs = [_doc(1, 1941), _doc(2, 1942), _doc(3, 1943)]
    got = _run(FOLD, docs, [{"title": "Harbor", "items": ["doc:1", "doc:2"]}, {"title": "Papers", "items": ["doc:2", "doc:3"]}])
    assert got["rows"] == [["Harbor", 2], ["doc:2", "in", "Harbor"], ["Papers", 2], ["doc:3", "in", "Papers"]]
    assert got["inside"] == ["doc:1", "doc:2", "doc:3"]
    assert [h[2] for h in got["groups"]] == [3]


def test_how_much_is_in_a_stack_in_words():
    much = lambda kind, years: _run("g.muchOf({kind: x[0], count: x[1].length, docs: x[1]})", kind, [_doc(n, y) for n, y in enumerate(years)])
    assert much("articles", [1961, 1964]) == "2 stories, 1961 to 1964"
    assert much("letters", [1941]) == "1 letter, 1941"
    assert much("papers", [None, None]) == "2 documents"


def test_how_long_after_a_letter_the_next_one_was_written():
    day = lambda d, **more: {"date": d, "date_precision": "day", **more}
    later = lambda a, b: _run("g.laterThan(x[0], x[1])", a, b)
    assert later(day("1958-02-11"), day("1958-03-02")) == "19 days later"
    assert later(day("1958-02-11"), day("1958-02-12")) == "1 day later"
    assert later(day("1949-01-10"), day("1949-12-09")) == "11 months later"
    assert later(day("1948-12-26"), day("1958-12-26")) == "10 years later"
    assert later(day("1958-02-11"), day("1958-02-11")) == "The same day"
    assert later(day("1958-02-11"), {"date": "1958", "date_precision": "year"}) == ""
    assert later(day("1958-02-11"), day("1958-03-02", approximate=True)) == ""


def test_a_second_scan_waits_under_the_first_while_that_is_there():
    first, second = _doc(1, 1941), _doc(2, 1941, scan_of=1)
    assert _run("[...g.secondScans(x[0])]", [first, second]) == ["doc:2"]
    assert _run("[...g.secondScans(x[0])]", [second]) == []
    assert _run("g.scansOf(x[0], x[0][0]).map(d => d.id)", [first, second]) == ["doc:2"]
    # A stack with both in it says, and shows, one.
    stack = [{"title": "Letters", "items": ["doc:1", "doc:2"]}]
    assert _run("g.stacksOf(x[0], x[1]).map(s => [s.count, s.docs.map(d => d.mid)])", stack, [first, second]) == [[1, [1]]]


def test_a_stacks_articles_have_topics_the_series_that_won_first():
    def article(n, **a):
        return _doc(n, 1960 + n, article=a)
    docs = [article(1, subject="Rain"), article(2, series="Kites", subject="Rain", award="A Prize"),
            article(3, subject="Boats"), article(4), article(5, series="Fairs"), article(6, series="Kites", award="A Prize"),
            article(7), article(8)]
    assert [(t["label"], t["topic"], t["count"], t["from"], t["to"], t["first"]) for t in _run("g.topicsOf(x[0])", docs)] == [
        ("A Prize", "Kites", 2, 1962, 1966, "Paper 2"), ("Fairs", "Fairs", 1, 1965, 1965, "Paper 5"), ("Rain", "Rain", 2, 1961, 1962, "Paper 1"),
        ("Boats", "Boats", 1, 1963, 1963, "Paper 3"), ("Other stories", "Other stories", 3, 1964, 1968, "Paper 4")]
    assert _run("g.topicsOf(x[0])", ITEMS[:3]) == []  # (letters have none)
    # Nothing but the series that won: it is still there to begin with.
    assert _run("g.topicsOf(x[0]).map(t => [t.topic, t.series, t.award])", docs[5:6]) == [["Kites", True, "A Prize"]]


def test_the_documents_of_an_open_stack_are_laid_out_for_what_they_are():
    docs = [_doc(n, 1984 + n) for n in range(5)]
    form = lambda docs_as: _run("l.layoutOf(x[0], 'old', n => n, x[1]).map(h => [h.label, h.blocks.map(b => b.form)])", docs, docs_as)
    assert form("letters") == [["", ["letters"]]] and form("papers") == [["", ["papers"]]]
    assert {f for _, forms in form("rows") for f in forms} == {"rows"}
