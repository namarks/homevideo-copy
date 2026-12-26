"""Someone's videos and photos as chapters of their life (static/js/chapters.js), run with Node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js"
MADE = """
const c = await import(process.argv[1] + "/chapters.js"), s = await import(process.argv[1] + "/search.js");
const rows = (...years) => years.map(year => ({ year }));
const shape = list => list.map(x => [x.title, x.from, x.to, x.rows.length]);
const say = x => console.log(JSON.stringify(x));
"""


def _run(body):
    res = subprocess.run(["node", "--input-type=module", "-e", MADE + body, str(JS)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_chapters_go_by_age_with_what_cannot_be_right_last():
    out = _run("say(shape(c.chaptersOf(rows(null, 1947, 1990, 1991, 1994, 1995, 2009, 2010, 2025, 2095), 1990)));")
    assert out == [["Baby", 1990, 1990, 1], ["Age 1 to 4", 1991, 1994, 2], ["Age 5 to 12", 1995, 1995, 1],
                   ["Teens", 2009, 2009, 1], ["Twenties", 2010, 2010, 1], ["Thirties", 2025, 2025, 1],
                   ["After 100", 2095, 2095, 1], ["Dated before their birth", 1947, 1947, 1], ["No date yet", None, None, 1]]


def test_without_a_birth_date_chapters_are_decades_or_years():
    out = _run("say([shape(c.chaptersOf(rows(1994, 1999, 2004))), shape(c.chaptersOf(rows(2021, 2021, 2023))), c.chaptersOf([])]);")
    assert out == [[["1990s", 1994, 1999, 2], ["2000s", 2004, 2004, 1]], [["2021", 2021, 2021, 2], ["2023", 2023, 2023, 1]], []]


def test_the_pictures_of_a_chapter_are_the_best_of_each_stretch():
    out = _run("""
    const list = [1, 5, 2, 9, 9, 3].map((n, i) => ({ n, i }));
    say([c.picksOf(list, 3, r => r.n).map(r => r.i), c.picksOf(list.slice(0, 2), 3, r => r.n).length]);
    """)
    assert out == [[1, 3, 4], 2]


def test_a_clear_face_and_a_title_with_the_name_score_higher():
    out = _run("""
    const face = (name, size, more) => ({ name, box: [0, 0, size, size], ...more });
    const of = (...faces) => c.photoScore({ faces }, "Ann");
    const near = of(face("Ann", 0.2)), far = of(face("Ann", 0.03)), filling = of(face("Ann", 0.6));
    const video = (title, area) => c.videoScore({ title }, "Ann", area && { area });
    say([near > of(face("Ann", 0.2, { guess: true })), near > far, far > of(), near > filling, of(face("Ann", 0.2), face("Bo", 0.2)) > near,
      video("Ann swims") > video("At the lake"), video("At the lake", 0.02) > video("Ann swims")]);
    """)
    assert out == [True] * 7


def test_the_still_nearest_a_moment():
    out = _run("""
    const stills = [[0], [4.5], [9]];
    say([c.stillNear(stills, 5000), c.stillNear(stills, 8000), c.stillNear(stills, 6800), c.stillNear(undefined, 0)]);
    """)
    assert out == [1, 2, None, None]


def test_company_is_who_is_there_more_than_once():
    out = _run("""
    const with_ = (...people) => ({ people });
    say(c.companyOf([with_("Ann", "Bo"), with_("Ann", "Bo", "Cy"), with_("Ann", "Di", "Cy"), with_("Ann", "Ed"), {}], "Ann"));
    """)
    assert out == [["Bo", 2], ["Cy", 2]]


def test_a_stretch_of_years_holds_what_is_dated_only_to_a_year():
    out = _run("""
    const x = { kind: "video", year: 1994, date: "1994-01-01", date_precision: "year", approximate: true };
    const on = (days, it = x) => s.matches(it, { days: new Set([days]) }, []);
    say([on("1992..1995"), on("1994"), on("1995..1996"), on("1994-01-01..1994-01-31"), on("1992..1995", { kind: "video" })]);
    """)
    assert out == [True, True, False, False, False]
