"""Searching what was said in a video and what a photo shows (homevideo.site.words)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_site import lib  # noqa: F401  (fixture)
from homevideo.site.__main__ import main
from homevideo.site.store import Store
from homevideo.site.words import import_words, moments, search, snippet, terms_of, word_forms
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)


def test_terms_snippets_and_search():
    assert terms_of(["Blow  Out", "the", "candles,", "ok", "candles,"]) == {
        "Blow  Out": "blow out", "the": "the", "candles,": "candles"}
    long = "word " * 60 + "the pier at night " + "more " * 60
    cut = snippet(long, long.index("pier"))
    assert "pier" in cut and len(cut) <= 142 and cut.startswith("…") and cut.endswith("…")
    index = {"scene:13:1": [("said", 2.0, "Hello there", "hello there"),
                            ("said", 9.5, "Blow out the candle now", "blow out the candle now")],
             "photo:7": [("seen", None, "A dog on a beach", "a dog on a beach")]}
    found = search(index, {"candles": "candles", "dog": "dog", "zebra": "zebra"})
    assert list(search(index, {"Out the": "out the"})["Out the"]) == ["scene:13:1"]
    assert found["candles"] == {"scene:13:1": {"kind": "said", "at": 9.5,
                                               "text": "Blow out the candle now"}}
    assert list(found["dog"]) == ["photo:7"] and found["zebra"] == {}


def test_a_photo_is_found_by_whole_words():
    def finds(word, text):
        low = text.lower()
        photo = search({"photo:7": [("seen", None, text, low)]}, {word: word})[word]
        return bool(photo), bool(search({"scene:13:1": [("seen", 2.0, text, low)]}, {word: word})[word])
    # (A photo is told in several sentences: a short word is inside another in many of them.)
    for word, text in (("cat", "A sign indicating the way"), ("hat", "A boat that sails"), ("sun", "People at sunset")):
        assert finds(word, text) == (False, True)
    for word, text in (("cat", "Two cats asleep"), ("running", "A boy runs"), ("child", "Three children wave"),
                       ("candles", "A cake with one candle"), ("t-shirt", "A man in a T-shirt.")):
        assert finds(word, text)[0], word


WORDS = ["running", "ran", "chased", "playing", "car", "candles", "kissing", "evening", "swim",
         "glass", "rolling", "the pier", "95", "ok"]


def test_a_word_finds_its_other_forms():
    assert {"run", "runs", "ran", "running"} <= set(word_forms("running"))
    assert "running" in word_forms("ran") and "chasing" in word_forms("chased")
    assert "roll" in word_forms("rolling") and "caring" not in word_forms("car")
    assert word_forms("evening") == word_forms("the pier") == word_forms("95") == []
    index = {"scene:1:1": [("said", 1.0, "Who ate brunch?", "who ate brunch?"),
                           ("said", 8.0, "He ran away", "he ran away")]}
    assert search(index, {"running": "running"})["running"]["scene:1:1"]["at"] == 8.0
    assert search(index, {"run": "run"})["run"]["scene:1:1"]["at"] == 8.0  # not "brunch"
    assert search(index, {"brun": "brun"})["brun"]["scene:1:1"]["at"] == 1.0  # while typing


JS = Path(__file__).parents[1] / "src/homevideo/site/static/js/search.js"


def _node(script):
    return json.loads(subprocess.run(["node", "--input-type=module", "-e", script, str(JS)],
                                     capture_output=True, text=True, check=True).stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_page_and_the_site_know_the_same_forms():
    out = _node(f"const m = await import(process.argv[1]);"
                f"console.log(JSON.stringify({json.dumps(WORDS)}.map(m.wordForms)));")
    assert [sorted(f) for f in out] == [sorted(word_forms(w)) for w in WORDS]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_a_sentence_finds_what_nearly_fits():
    """Someone by what they are called, little words left out, and the videos of the
    people asked for when no video holds the rest of the words."""
    out = _node("""
const {parseQuery, matches, nearly} = await import(process.argv[1]);
const vocab = {people: ["Gilbert Ellsworth", "Ben Calloway"], aliases: {Pop: "Gilbert Ellsworth", "Uncle Gi": "Gilbert Ellsworth", Mo: "Nobody Here"}};
const says = q => parseQuery(q, vocab).map(p => p.kind + ":" + p.value);
const video = (id, title, people) => ({id, title, description: "", setting: "", location: "",
  people, occasions: [], activities: [], comments: [], tape: "13"});
const pool = [video("1", "On the sofa", ["Gilbert Ellsworth", "Ben Calloway"]),
  video("2", "A run on the lawn", ["Gilbert Ellsworth", "Ben Calloway"]),
  video("3", "Running a race", ["Ben Calloway"])];
const ask = q => {
  const parsed = parseQuery(q, vocab), words = parsed.filter(p => p.kind === "text");
  const f = {people: new Set(parsed.filter(p => p.kind === "people").map(p => p.value))};
  const found = pool.filter(s => matches(s, f, words.map(w => w.value)));
  const near = nearly(pool, f, words, found.length);
  return near && [near.best.map(g => g.map(s => s.id)), near.rest.map(s => s.id)];
};
console.log(JSON.stringify({
  said: ["pop running around with ben", "uncle gi's cake", "mo cake"].map(says),
  asked: ["pop running around with ben", "pop kayaking", "kayaking", "pop", 'pop "on the lawn"', 'pop cake "on the lawn"'].map(ask),
  tiers: nearly([...pool, video("4", "A run with a kite", ["Ben Calloway"])], {people: new Set(["Ben Calloway"])},
    [{value: "run"}, {value: "kite"}], 1).best.map(g => g.map(s => s.id)),
  // (Two Bens: the one who is in ten times as much, else nobody.)
  bens: [[200, 10], [200, 60], null].map(n => parseQuery("ben", {people: ["Ben Finch", "Ben Calloway"],
    often: n && new Map([["Ben Calloway", n[0]], ["Ben Finch", n[1]]])}).map(p => p.kind + ":" + p.value)),
  odd: parseQuery("constructor valueOf", vocab).map(p => matches(pool[0], {}, [p.value])),
  many: nearly(pool, {people: new Set(["Ben Calloway"])}, [{value: "run"}], 12),
}));""")
    assert out["said"] == [["people:Gilbert Ellsworth", "text:running", "people:Ben Calloway"],
                           ["people:Gilbert Ellsworth", "text:cake"], ["text:mo", "text:cake"]]
    assert out["asked"] == [[[["2"]], ["1"]], [[], ["1", "2"]], None, None, None, [[], ["2"]]]
    assert out["tiers"] == [["4"], ["2", "3"]]  # most words first; the page sorts each group
    assert out["bens"] == [["people:Ben Calloway"], ["text:ben"], ["text:ben"]]
    assert out["odd"] == [False, False]
    assert out["many"] is None  # enough was found


def test_the_page_puts_first_what_comes_together_in_one_shot():
    out = _node("""
const {nearly} = await import(process.argv[1]);
const video = (id, title) => ({id, title, description: "", setting: "", location: "", people: ["Gilbert", "Ben"],
  occasions: [], activities: [], comments: [], tape: "13"});
const pool = ["1", "2", "3", "4"].map(id => video(id, id === "4" ? "On the sofa" : "A run"));
const moment = (words, shot, here) => ({words, shot, here});
const moments = new Map([["2", moment(1, ["Gilbert"], ["Gilbert"])], ["3", moment(1, ["Gilbert", "Ben"], ["Ben"])]]);
const ask = (found, ms) => {
  const near = nearly(pool, {people: new Set(["Gilbert", "Ben"])}, [{value: "running"}], found, ms);
  return near && [near.best.map(g => g.map(s => s.id)), near.rest.map(s => s.id), near.loose];
};
const all = ["Gilbert", "Ben"], kinds = new Map([["1", {...moment(1, all, all), kind: "said"}], ["2", {...moment(1, all, ["Gilbert"]), kind: "seen"}]]);
console.log(JSON.stringify([ask(3, moments), ask(30, moments), ask(30, new Map([["2", moments.get("2")]])), ask(30), ask(30, kinds)]));""")
    assert out == [[[["3"], ["2"], ["1"]], ["4"], True],  # few: the same shot, then the same video, then the rest
                   [[["3"]], ["1", "2"], False],  # many: those that fit, the same shot first
                   None, None,
                   [[["2"], ["1"]], ["3"], False]]  # what is seen before what is only said


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_a_piano_is_more_than_music():
    """A word that says more than the activity it belongs to still finds all of that, but
    what mentions the word itself comes first."""
    out = _node("""
const {parseQuery, matches, nearly, wantsMoments, widerOf} = await import(process.argv[1]);
const vocab = {people: ["Ben Calloway"], activities: ["Music", "Snow"]};
const video = (id, title, activities) => ({id, title, description: "", setting: "", location: "",
  people: ["Ben Calloway"], occasions: [], activities, comments: [], tape: "13"});
const pool = [video("1", "A drum", ["Music"]), video("2", "At home", []), video("3", "Lunch", [])];
pool[1].description = "A girl plays the piano.";
const ask = q => { const parsed = parseQuery(q, vocab); return pool.filter(s => matches(s, {wider: widerOf(parsed)}, parsed.map(p => p.value))); };
const [piano] = parseQuery("piano", vocab), found = ask("piano");
const moments = new Map([["2", {words: 1, shot: [], here: [], kind: "seen"}]]);
const near = nearly(pool, {wider: widerOf([piano])}, [piano], found.length, moments);  // (also of a few)
console.log(JSON.stringify([parseQuery("ben piano music", vocab).map(p => p.kind + ":" + p.value), found.map(s => s.id),
  near.best.map(g => g.map(s => s.id)), near.rest.map(s => s.id),
  [["piano"], ["running"], []].map(w => wantsMoments(w, [])), wantsMoments(["running"], ["Ben Calloway"]),
  // (Without a moment, and with the filter of a person: the word itself first all the same.)
  [near, nearly(pool, {wider: widerOf([piano])}, [piano], 2), nearly(pool, {wider: widerOf([piano]), people: new Set(["Ben Calloway"])}, [piano], 2),
    nearly(pool.slice(1), {wider: widerOf([piano])}, [piano], 1)].map(n => n && n.best.map(g => g.map(s => s.id))),
  ['"piano"', 'piano "piano"'].map(q => ask(q).map(s => s.id))]));""")
    assert out == [["people:Ben Calloway", "text:piano", "activities:Music"], ["1", "2"], [["2"]], ["1"],
                   [True, False, False], True, [[["2"]], [["2"]], [["2"], ["1"]], None], [["2"], ["2"]]]  # (in quotes: only the word)


def test_the_moment_that_fits_a_search_best():
    """The words and the people in one shot, over the words alone, over a word said."""
    run = "Two kids run on a lawn. (chasing, playing tag)"
    rows = [("said", 3.0, "Run and get the cake"), ("seen", 0.0, "People sit at a table. (dinner)"),
            ("seen", 10.0, run), ("seen", 40.0, run), ("seen", 52.0, "A dog sleeps.")]
    index = {"scene:1:1": [(k, at, text, text.lower()) for k, at, text in rows],
             "scene:1:2": [("said", 5.0, "Run!", "run!")], "photo:4": [("seen", None, run, run.lower())]}
    shots = [(0, 10), (10, 30), (30, 70)]
    people = {"Gilbert": [(2, 8), (60, 62)], "Ben": [(12, 13), (41, 45)]}

    def ask(*words, who=lambda item: (shots, people)):
        return moments(index, {w: w for w in words}, who)
    found = ask("running")
    assert found["scene:1:1"] == {"kind": "seen", "at": 40.0, "text": "Two kids run on a lawn.", "words": 1,
                                  "here": ["Ben"], "shot": ["Gilbert", "Ben"]}
    assert list(found) == ["scene:1:1", "scene:1:2"]  # (a photo has no moments)
    # (Whoever comes on after the cut is in another shot, however soon it is.)
    soon = ask("running", who=lambda item: ([(0, 5), (5, 30)], {"Gilbert": [(5, 9)], "Ben": [(0, 0)]}))
    assert soon["scene:1:2"]["shot"] == ["Gilbert"]
    index["scene:1:3"] = [("seen", 0.0, run, run.lower())]
    soon = ask("running", who=lambda item: ([(0, 5), (5, 30)], {"Gilbert": [(5, 9)], "Ben": [(0, 0)]}))["scene:1:3"]
    assert soon["here"] == soon["shot"] == ["Ben"]
    del index["scene:1:3"]
    index["scene:1:3"] = [("said", t, text, text.lower()) for t, text in ((1.0, "Brunch is ready"), (31.0, "Run!"))]
    assert ask("run")["scene:1:3"]["at"] == 31.0  # (not brunch, with Gilbert in it)
    del index["scene:1:3"]
    index["scene:1:3"] = [("said", 41.0, "Run!", "run!"), ("seen", 0.0, run, run.lower())]
    assert ask("run")["scene:1:3"]["kind"] == "seen"  # (said with both there, done with one of them)
    del index["scene:1:3"]
    assert ask("cake", "running")["scene:1:1"]["at"] == 3.0  # both words in one breath
    assert ask("running", who=lambda item: (shots, {}))["scene:1:1"]["at"] == 10.0
    assert ask("zebra") == {} and ask("running", who=lambda item: None) == {}


def test_moments_know_who_is_on_screen(site):
    """From the faces on a video's stills, and only for who may see it."""
    base, app, _ = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    at = app.library.get("13:1")["frames"][1][0]  # (the still with Walt's face on it)
    import_words(app.store, [{"item": "scene:13:1", "kind": "seen", "segments": [
        {"at": 0, "text": "A man waves."}, {"at": at, "text": "A man waves from a boat. (sailing)"}]}])
    url = base + "/api/moments?q=waving&with=Walt%20Calloway&with=Nobody"
    status, got = _get(ben, url)
    assert status == 200
    assert got["moments"]["13:1"]["here"] == ["Walt Calloway"] and got["moments"]["13:1"]["words"] == 1
    assert _get(ben, url.replace("Walt%20Calloway", "WALT%20calloway"))[1]["moments"]["13:1"]["here"] == ["WALT calloway"]
    assert _get(ben, base + "/api/moments?q=sailing")[1]["moments"]["13:1"]["text"] == "A man waves from a boat."
    assert _get(ben, base + "/api/search?q=sailing")[1]["terms"]["sailing"]["13:1"]["text"] == "A man waves from a boat."
    ben(base + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})
    assert _get(walt, url)[1]["moments"] == {}


def test_moments_go_by_the_stills_that_are_in_the_video(site):
    """Where ``trim`` left a fragment out, the stills after it come sooner, and one of the
    fragment itself shows nobody."""
    base, app, _ = site
    ben = _login(base, "ben")
    app.library.min_interval = 0
    path = app.library.out_root / "13" / "clips.json"
    was = path.read_text()

    def here(clip, keep, at):
        tape = json.loads(was)
        tape["clips"][clip]["keep"] = keep
        path.write_text(json.dumps(tape))
        app.library.refresh()
        import_words(app.store, [{"item": "scene:13:1", "kind": "seen",
                                  "segments": [{"at": at, "text": "A man waves."}]}])
        status, got = _get(ben, base + "/api/moments?q=waving&with=Walt%20Calloway")
        assert status == 200
        return app.library.get("13:1")["_in_video"], got["moments"]["13:1"]["here"]
    # (Two shots of ten seconds, each with a still in its middle; Walt is on the second.)
    assert here(0, {"to": 4.0}, 4.0) == ([None, 9.0], ["Walt Calloway"])
    assert here(0, {"from": 4.0}, 6.0) == ([1.0, 11.0], ["Walt Calloway"])
    assert here(1, {"to": 4.0}, 10.0) == ([5.0, None], [])


def test_the_search_knows_what_people_are_called(site):
    """The nicknames and other names on people's pages, as the People list has them."""
    base, app, _ = site
    ben = _login(base, "ben")
    for name, info in (("Walt Calloway", {"nickname": "Pop", "full_name": "Walter Calloway"}),
                       ("Josephine Calloway", {"nickname": "Nonna"}), ("Tabitha Finch", {"nickname": "Nonna"})):
        assert ben(base + "/api/people/info", "POST", {"name": name, **info})[0] == 200
    called = _get(ben, base + "/api/library")[1]["aliases"]
    assert called == {"Pop": "Walt Calloway", "Walter Calloway": "Walt Calloway"}  # (two people are "Nonna")
    ben(base + "/api/people/info", "POST", {"name": "Walt Calloway", "nickname": "Skip"})  # shown at once
    assert _get(ben, base + "/api/library")[1]["aliases"] == {"Skip": "Walt Calloway", "Walter Calloway": "Walt Calloway"}
    ben(base + "/api/people/info", "POST", {"name": "Walt Calloway", "nickname": "Pop"})
    # A nickname someone was listed under before the two were joined.
    face = app.faces.add_face(app.still_paths(app.library.get("13:2"))[0], (0.1, 0.1, 0.3, 0.4), "importer", name="Skipper")
    assert face and ben(base + "/api/people/info", "POST", {"name": "Walt Calloway", "other_names": "Skipper"})[0] == 200
    assert "Skipper" not in _get(ben, base + "/api/library")[1]["aliases"]  # (still a person of that name)
    assert ben(base + "/api/people/rename", "POST", {"name": "Skipper", "new": "Walt Calloway"})[0] == 200
    assert _get(ben, base + "/api/library")[1]["aliases"]["Skipper"] == "Walt Calloway"
    ben(base + "/api/people/info", "POST", {"name": "Walt Calloway", "other_names": ""})
    app.aliases = {"pop": "Gilbert"}  # the site's own list has the last word
    assert _get(ben, base + "/api/library")[1]["aliases"] == {"Walter Calloway": "Walt Calloway", "pop": "Gilbert"}


def test_import_and_search_only_what_a_login_may_see(site, tmp_path, capsys):
    base, app, ids = site
    josephine = ids["josephine.jpg"]
    words = tmp_path / "words.json"
    words.write_text(json.dumps({"items": [
        {"item": "scene:13:1", "kind": "said", "segments": [
            {"at": 1.0, "text": "Okay  everybody"}, {"at": 4.25, "text": "Blow out the candles!"}]},
        {"item": "scene:13:2", "kind": "said", "segments": [{"at": 0, "text": "More cake, anyone?"}]},
        {"item": f"photo:{josephine}", "kind": "seen", "text": "A woman by a cake with candles"},
        {"item": "movie:1", "kind": "said", "text": "x"},
        {"item": "scene:13:1", "kind": "sung", "text": "x"}]}))
    lines = tmp_path / "more.jsonl"
    lines.write_text(json.dumps({"item": "scene:13:2", "kind": "said",
                                 "segments": [{"at": 3, "text": "Second helping of cake"}]}) + "\n")
    assert main(["import-words", "--db", str(tmp_path / "site.db"), str(words), str(lines)]) == 0
    out = capsys.readouterr().out
    assert "4 items kept" in out and "2 left out" in out
    store = Store(tmp_path / "site.db")
    # (The second file replaced what the first said about 13:2.)
    assert [r[2] for r in store.item_words()["scene:13:2"]] == ["Second helping of cake"]

    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert _get(ben, base + "/api/library")[1]["words"] is True
    found = _get(ben, base + "/api/search?q=candles&q=cake&q=xy")[1]["terms"]
    assert "xy" not in found  # too short to look up
    assert found["candles"] == {
        "13:1": {"kind": "said", "at": 4.25, "text": "Blow out the candles!"},
        f"photo:{josephine}": {"kind": "seen", "at": None, "text": "A woman by a cake with candles"}}
    assert set(found["cake"]) == {"13:2", f"photo:{josephine}"}
    # Walt may not see the photo, nor a video kept private.
    assert ben(base + "/api/visibility", "POST", {"items": ["scene:13:2"], "level": "private"})[0] == 200
    found = _get(walt, base + "/api/search?q=candles&q=cake")[1]["terms"]
    assert list(found["candles"]) == ["13:1"] and found["cake"] == {}
    assert _get(_login(base, "nobody"), base + "/api/search?q=cake")[0] == 401
    # Nothing kept: the page is told so, and asks nothing.
    report = import_words(store, [{"item": "scene:13:1", "kind": "said", "segments": []},
                                  {"item": "scene:13:2", "kind": "said", "segments": []},
                                  {"item": f"photo:{josephine}", "kind": "seen", "text": ""}])
    assert report["kept"] == 3 and report["rows"] == 0
    assert _get(ben, base + "/api/library")[1]["words"] is False


def test_words_kept_again_are_read_again(tmp_path):
    """The running site keeps what it read until the table changes: keeping the
    newest item's words again, as many as before, is a change too."""
    store = Store(tmp_path / "site.db")
    import_words(store, [{"item": "scene:1:1", "kind": "said", "text": "one"},
                         {"item": "scene:1:2", "kind": "said", "text": "the pier at nite"}])
    site = Store(tmp_path / "site.db")
    assert site.item_words()["scene:1:2"][0][2] == "the pier at nite"
    import_words(store, [{"item": "scene:1:2", "kind": "said", "text": "the pier at night"}])
    assert site.item_words()["scene:1:2"][0][2] == "the pier at night"
