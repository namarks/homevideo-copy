"""What Home finds in the library (static/js/moments.js) and days as a filter, run with Node."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js"
MADE = """
const m = await import(process.argv[1] + "/moments.js"), s = await import(process.argv[1] + "/search.js");
const at = (kind, date, more = {}) => ({ kind, date, year: +date.slice(0, 4), decade: date.slice(0, 3) + "0s",
  title: "", people: [], area: null, ...more });
const many = (n, date, more) => Array.from({ length: n }, () => at("photo", date, more));
const home = { area: "Hometown, Ohio" }, homeDays = Array.from({ length: 12 }, (_, i) => at("photo", `2019-0${1 + i % 9}-1${i % 3}`, home));
const say = list => console.log(JSON.stringify(list));
const short = list => list.map(t => [t.title, t.from, t.to, t.items.length]);
"""


def _run(body):
    res = subprocess.run(["node", "--input-type=module", "-e", MADE + body, str(JS)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_a_trip_is_days_away_from_where_that_year_was_spent():
    out = _run("""
    say(short(m.outings([...homeDays,
      ...many(9, "2019-07-20", { area: "Lakeside, Maine" }), ...many(4, "2019-07-21"), ...many(9, "2019-07-23", { area: "Hillton, Vermont" }),
      ...many(20, "2019-09-20", { area: "Porttown, Maine" })])));
    """)
    # (July 21 has no place: it is between two days of the trip, so it is part of it.)
    assert out == [["Porttown", "2019-09-20", "2019-09-20", 20],
                   ["Maine and Vermont", "2019-07-20", "2019-07-23", 22]]


def test_days_far_apart_or_with_few_photos_are_no_trip():
    out = _run("""
    say(short(m.outings([...homeDays, ...many(9, "2019-07-20", { area: "Lakeside, Maine" }),
      ...many(9, "2019-07-28", { area: "Lakeside, Maine" }), ...many(40, "2019-08-20", { approximate: true, area: "Lakeside, Maine" })])));
    """)
    assert out == []


def test_a_big_day_at_home_is_named_by_who_is_there():
    out = _run("""
    const who = { ...home, people: ["Ann Example", "Bo Example"] };
    say(short(m.outings([...homeDays, ...many(35, "2019-05-07", who), ...many(35, "2019-06-06", home), ...many(35, "2018-06-06")],
      n => n.split(" ")[0])));
    """)
    # (A day with neither a place nor a name has nothing to be called by.)
    assert out == [["Hometown", "2019-06-06", "2019-06-06", 35], ["With Ann and Bo", "2019-05-07", "2019-05-07", 35]]


def test_a_stop_on_the_way_is_not_in_a_trips_name():
    out = _run("""
    say(short(m.outings([...homeDays, ...many(2, "2019-07-19", { area: "Airport, Texas" }),
      ...many(20, "2019-07-20", { area: "Lakeside, Maine" })])));
    """)
    assert out == [["Lakeside", "2019-07-19", "2019-07-20", 22]]


def test_covers_are_three_different_pictures_with_people_together_in_the_large_one():
    out = _run("""
    const list = [...many(5, "2019-07-19", { people: ["Ann"] }), at("photo", "2019-07-20", { people: ["Ann", "Bo"] }), ...many(5, "2019-07-21")];
    say([m.coversOf(list).map(x => x.people.length), new Set(m.coversOf(list)).size, m.coversOf(list.slice(0, 2)).length]);
    """)
    assert out == [[2, 1, 1], 3, 2]


def test_a_day_leads_with_a_video_then_other_years():
    out = _run("""
    const list = [...many(3, "2001-12-24", { people: ["Ann"] }), at("video", "1992-12-24"), at("video", "1992-12-24", { people: ["Bo"] }),
      at("document", "1950-12-24"), at("photo", "2010-12-24")];
    say([m.leadsOf(list).map(x => [x.kind, x.year, x.people.length]), m.leadsOf(list.slice(0, 2)).length, m.leadsOf([]).length]);
    """)
    assert out == [[["video", 1992, 1], ["photo", 2001, 1], ["photo", 2010, 0]], 2, 0]


def test_home_opens_on_another_memory_each_day_when_no_day_fits():
    out = _run("""
    const list = [...many(4, "1994-01-01"), at("document", "1911-01-01", { people: ["Ann"] }), at("video", "1995-01-01", { people: ["Ann"] }),
      at("photo", "2004-01-01", { people: ["Bo"], w: 4, h: 3 }), at("photo", "2005-01-01", { people: ["Bo"], w: 3, h: 4 })];
    const days = [1, 2, 3, 4].map(n => m.memoryOf(list, n).year);
    say([[...new Set(days)].sort(), days[0] === m.memoryOf(list, 1).year, m.memoryOf(list.slice(0, 4), 1).year, m.memoryOf([], 1)]);
    """)
    assert out == [[1995, 2004], True, 1994, None]


def test_decades_have_a_count_and_a_picture_of_someone():
    out = _run("""
    const list = [...many(4, "1994-01-01"), at("video", "1995-01-01", { people: ["Ann"] }), at("document", "1911-01-01"), ...many(3, "2004-01-01")];
    say(m.decadesOf(list, 5).map(d => [d.decade, d.count, d.cover.kind, d.cover.people.length]));
    """)
    assert out == [["1990s", 5, "video", 1], ["2000s", 3, "photo", 0]]


def test_a_stretch_of_days_and_a_day_of_any_year_as_filters():
    out = _run("""
    const on = (days, x) => s.matches(x, { days: new Set(days) }, []);
    const x = at("photo", "2019-07-21"), about = at("photo", "2018-07-21", { approximate: true });
    say([on(["2019-07-20..2019-07-23"], x), on(["2019-07-22..2019-07-23"], x), on(["2019-07-21"], x), on(["07-21"], x),
      on(["07-21"], about), on(["07-21"], at("photo", "2019-07")), on(["junk"], x),
      on(["2019-07-01..2019-07-31"], at("video", "2019-07-01", { date_precision: "month" })),
      m.spanLabel("2019-07-20", "2019-07-23"), m.spanLabel("2019-07-30", "2019-08-02"), m.spanLabel("2019-12-30", "2020-01-02"),
      m.spanLabel("2019-07-20", "2019-07-20")]);
    """)
    assert out == [True, False, True, True, False, False, False, False,
                   "Jul 20 – 23, 2019", "Jul 30 – Aug 2, 2019", "Dec 30, 2019 – Jan 2, 2020", "Jul 20, 2019"]


def test_the_rest_of_a_videos_day_is_videos_then_photos_as_they_were_taken():
    out = _run("""
    const v = (id, date, more) => at("video", date, { id, ...more }), p = (id, date, taken_at) => at("photo", date, { id, taken_at });
    const me = v("me", "1994-07-04");
    const all = [p("late", "1994-07-04", "1994-07-04 18:00"), p("early", "1994-07-04", "1994-07-04 09:00"), me, v("other", "1994-07-04"),
      v("next", "1994-07-05"), v("guess", "1994-07-04", { approximate: true }), at("document", "1994-07-04", { id: "letter" })];
    say([m.sameDayOf(me, all).map(x => x.id), m.sameDayOf({ ...me, approximate: true }, all).length]);
    """)
    assert out == [["other", "early", "late"], 0]


def test_an_occasion_in_other_years_is_one_video_a_year_with_the_same_people():
    out = _run("""
    const v = (id, year, people, occasions = ["Birthday"]) => at("video", year + "-06-01", { id, people, occasions });
    const me = v("me", 1994, ["Ann Example", "Bo Example"]);
    const all = [me, v("c", 1996, ["Ann Example"]), v("a", 1992, ["Bo Example"]), v("b", 1996, ["Ann Example", "Bo Example"]),
      v("same year", 1994, ["Ann Example"]), v("another's", 1993, ["Cy Example"]), v("party", 1995, ["Ann Example"], ["Party"])];
    const ids = o => o.map(r => [r.occasion, r.list.map(x => x.id)]);
    say([ids(m.otherYearsOf(me, all)), ids(m.otherYearsOf({ ...me, people: ["Di Example"] }, all)), ids(m.otherYearsOf({ ...me, occasions: ["Wedding"] }, all))]);
    """)
    assert out == [[["Birthday", ["a", "b"]]], [["Birthday", ["a", "another's", "c"]]], []]


def test_an_age_is_said_only_when_the_dates_make_it_certain():
    out = _run("""
    say([["1990-03-10", "1992-03-10"], ["1990-03-10", "1992-03-09"], ["1990-03-10", "1992-03"], ["1990-03-10", "1992-04"], ["1990-03-10", "1992"],
         ["1990", "1992-05-01"], ["1990-03", "1992-05-01"], ["1990-03-10", "1990-05"], ["1990-03-10", "1989-05-01"], ["", "1992"], ["1990", ""]]
        .map(([b, w]) => m.ageOn(b, w)));
    """)
    assert out == [2, 1, None, 2, None, None, 2, 0, None, None, None]


def test_beside_a_video_on_its_tape():
    out = _run("""
    const v = (scene, tape = "13", more) => at("video", "1994", { id: tape + ":" + scene, tape, scene, first_clip: scene, ...more });
    const all = [v(10), v(2), v(3), v(4), v(5, "13", { blank: true }), v(6), v(7), v(8), v(9), v(5, "14")];
    const ids = (s, n) => m.tapeAround(s, all, n).map(x => x.scene);
    say([ids(all[5], 3), ids(all[1], 2), ids(v(1, "15"), 3), ids(at("video", "1994", { id: "phone" }), 3)]);
    """)
    assert out == [[2, 3, 4, 7, 8, 9], [3, 4], [], []]


def test_a_photos_day_is_in_the_order_next_goes_when_the_list_has_it_all():
    out = _run("""
    const p = (id, time, day = "2021-10-02") => at("photo", day, { id, key: id, taken_at: `${day} ${time}` });
    const a = p("a", "09:00"), b = p("b", "10:00"), c = p("c", "11:00"), other = p("x", "10:00", "2021-10-03"), items = [c, other, a, b, at("video", "2021-10-02", { id: "v", key: "v" })];
    const day = (one, list) => m.dayOf(one, list, items, x => x.key).map(x => x.id);
    say([day(b, [other, c, b, a]), day(b, [b, other]), day(other, [other]), day({ key: "b" }, [{ key: "b" }]), day({ key: "gone" }, [])]);
    """)
    assert out == [["c", "b", "a"], ["a", "b", "c"], [], ["a", "b", "c"], []]


def test_as_many_as_fit_are_shown_around_the_open_one():
    out = _run("say([m.around(4, 2, 9), m.around(20, 0, 5), m.around(20, 10, 5), m.around(20, 19, 5)]);")
    assert out == [[0, 4], [0, 5], [8, 13], [15, 20]]
