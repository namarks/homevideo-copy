"""Search by meaning (homevideo.site.meaning), against a made-up model."""

import json
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import closing
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from homevideo.site import demo
from homevideo.site.meaning import NAME, Meaning
from homevideo.site.words import LIKE, alike, import_words
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)
from test_site_words import _node

# What this model knows: each group of words is one direction.
SENSES = [("chase", "tag", "silly"), ("eat", "dinner", "meal"), ("sleep", "nap")]


def numbers(text):
    text = text.lower()
    return [float(any(w in text for w in words)) for words in SENSES] + [0.2]


@pytest.fixture
def model():
    """A model's address, with what it was asked."""
    asked = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body["input"])
            data = json.dumps({"embeddings": [numbers(t) for t in body["input"]]} if not model.broken
                              else {"error": "no such model"}).encode()
            self.send_response(200)
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    class model:
        url, broken = f"http://127.0.0.1:{server.server_port}/", False
    model.asked = asked
    yield model
    server.shutdown()
    server.server_close()


def test_a_text_is_asked_about_once_and_forgotten_with_its_video(model, tmp_path):
    chase, dinner = "Two kids chase each other.", "A family eats at a table."
    m = Meaning(tmp_path / NAME, model.url)
    m.follow({chase, dinner}, wait=True)
    assert sum(map(len, model.asked)) == 2 and all(t.startswith("title: none | text: ") for t in model.asked[0])
    near = m.near("Silly  antics", LIKE)
    assert list(near) == [m.key(chase)] and 0.9 < near[m.key(chase)] <= 1.0001
    asked = len(model.asked)
    assert m.near("silly antics", LIKE) == near and len(model.asked) == asked  # (remembered)

    again = Meaning(tmp_path / NAME, model.url)  # another start of the site
    again.follow({chase, "A dog sleeps."}, wait=True)
    assert model.asked[-1] == ["title: none | text: A dog sleeps."]
    with closing(sqlite3.connect(tmp_path / NAME)) as db:
        assert {k for k, in db.execute("SELECT key FROM vector")} == {m.key(chase), m.key("A dog sleeps.")}
    assert Meaning(tmp_path / NAME, model.url, "another").key(chase) != m.key(chase)


def test_the_model_is_woken_when_the_library_is_opened(model, site, tmp_path):
    base, app, _ = site
    app.meaning = Meaning(tmp_path / NAME, model.url)
    ben = _login(base, "ben")

    def opened():
        assert _get(ben, base + "/api/library")[1]["meaning"] is True
    opened()
    for _ in range(100):
        if model.asked:
            break
        time.sleep(0.05)
    assert len(model.asked) == 1
    opened()
    time.sleep(0.2)
    assert len(model.asked) == 1  # (it is awake)
    app.meaning._woken -= 3600
    opened()
    for _ in range(100):
        if len(model.asked) == 2:
            break
        time.sleep(0.05)
    assert len(model.asked) == 2


def test_a_model_that_does_not_answer_is_left_alone_for_a_while(model, tmp_path, capsys):
    m = Meaning(tmp_path / NAME, model.url)
    texts = {"Two kids chase each other."}
    model.broken = True
    m.follow(texts, wait=True)
    assert "tried again later" in capsys.readouterr().out
    model.broken, asked = False, len(model.asked)
    m.follow(texts)
    assert m.near("silly antics", LIKE) == {} and len(model.asked) == asked
    m._silent = 0
    m.follow(texts, wait=True)
    assert m.near("silly antics", LIKE)
    m.url = "http://127.0.0.1:1"
    assert m.near("a nap", LIKE) == {}
    assert m.near("silly antics", LIKE)  # (what was asked before is still known)


def test_the_moment_nearest_in_meaning_with_the_people_in_it():
    chase = "Two kids chase each other. (tag)"
    rows = [("said", 1.0, chase), ("seen", 0.0, chase), ("seen", 30.0, chase), ("seen", 60.0, "A dog sleeps.")]
    index = {"scene:1:1": [(k, at, t, t.lower()) for k, at, t in rows], "scene:1:2": [("seen", 5.0, chase, chase.lower())],
             "photo:3": [("seen", None, chase, chase.lower())], "scene:1:4": [("said", 5.0, chase, chase.lower())]}
    shots = [(0, 30), (30, 90)]

    def ask(who, near={chase: 0.5}):
        return alike(index, near, str, {"tag": "tag"}, who)
    found = ask(lambda item: (shots, {"Gilbert": [(35, 36)] if item == "scene:1:1" else [], "Ben": [(40, 41)]}))
    assert list(found) == ["scene:1:1", "scene:1:2"]
    assert found["scene:1:1"] == {"kind": "seen", "at": 30.0, "text": "Two kids chase each other.", "like": 0.65,
                                  "words": 1, "here": ["Gilbert", "Ben"], "shot": ["Gilbert", "Ben"]}
    assert found["scene:1:2"]["like"] == 0.5
    assert ask(lambda item: None) == {} and ask(lambda item: (shots, {}), {}) == {}


def test_the_site_finds_what_means_the_same_for_who_may_see_it(site, model, tmp_path):  # noqa: F811
    base, app, _ = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    import_words(app.store, [{"item": "scene:13:1", "kind": "seen", "segments": [
        {"at": 0, "text": "A family eats at a table."}, {"at": 5, "text": "Two kids chase each other."}]}])
    url = base + "/api/moments?q=silly&q=antics"
    assert _get(ben, url)[1] == {"moments": {}} and _get(ben, base + "/api/library")[1]["meaning"] is False
    app.meaning = Meaning(tmp_path / NAME, model.url)
    app.follow_meaning(wait=True)
    assert _get(ben, base + "/api/library")[1]["meaning"] is True
    hit = _get(ben, url)[1]["moments"]["13:1"]
    assert (hit["at"], hit["text"], hit["words"]) == (5, "Two kids chase each other.", 0) and hit["like"] > 0.9
    assert _get(ben, base + "/api/moments?q=zebra")[1] == {"moments": {}}
    # In quotes: the moment that holds the word, not one that means about the same.
    assert _get(ben, base + "/api/moments?q=chase")[1]["moments"]["13:1"]["like"]
    assert "like" not in _get(ben, base + "/api/moments?q=chase&literal=1")[1]["moments"]["13:1"]
    assert _get(ben, url + "&literal=1")[1] == {"moments": {}}
    # Words that come in later are taken in by themselves.
    import_words(app.store, [{"item": "scene:13:2", "kind": "seen", "segments": [{"at": 2, "text": "A boy takes a nap."}]}])
    for _ in range(100):
        if "13:2" in _get(ben, base + "/api/moments?q=sleeping")[1]["moments"]:
            break
        time.sleep(0.05)
    else:
        raise AssertionError("not taken in")
    ben(base + "/api/visibility", "POST", {"items": ["scene:13:1"], "level": "private"})
    assert _get(walt, url)[1]["moments"] == {} and _get(ben, url)[1]["moments"]


def test_a_phones_video_has_moments_too(site, model, tmp_path):  # noqa: F811
    base, app, ids = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    path = str(tmp_path / "nas/icloud/2019/clip.mov")
    with app.faces.connect(write=True) as db:
        clip = app.faces.media_id(db, path, kind="video", library="iCloud originals (NAS)", taken_at="2019-05-01T10:00:00")
    for name, at, sure in (("Josephine Calloway", 9000, True), ("Tabitha Finch", None, True), ("Walt Calloway", 9000, False)):
        app.faces.add_face(path, (0.2, 0.2, 0.4, 0.5), "importer", name=name, frame_ms=at, drawn=False, lock=sure)
    app.photos.catalog(wait=True)
    key = f"photo:{clip}"
    import_words(app.store, [
        {"item": key, "kind": "seen", "segments": [{"at": 0, "text": "A woman eats."}, {"at": 9, "text": "Two kids chase a ball."}]},
        {"item": f"photo:{ids['josephine.jpg']}", "kind": "seen", "text": "Boys chase a ball."}])  # (a picture has no moments)
    url = base + "/api/moments?q=chase&q=ball&with=Josephine%20Calloway&with=Tabitha%20Finch&with=Walt%20Calloway"
    for _ in range(100):
        found = _get(ben, url)[1]["moments"]
        if found.get(key, {}).get("shot"):
            break
        time.sleep(0.05)
    # One take: whoever is on it is in the shot, also when nobody knows where in it.
    assert list(found) == [key] and (found[key]["at"], found[key]["words"]) == (9, 2)
    assert found[key]["shot"] == ["Josephine Calloway", "Tabitha Finch", "Walt Calloway"]
    assert found[key]["here"] == ["Josephine Calloway", "Walt Calloway"]
    assert _get(walt, url)[1]["moments"] == {}
    # Shared: a face nobody confirmed is not told, as on a person's page.
    ben(base + "/api/photo-settings", "POST", {"family": True})
    ben(base + "/api/visibility", "POST", {"items": [key], "level": "family"})
    assert _get(walt, url)[1]["moments"][key]["shot"] == ["Josephine Calloway", "Tabitha Finch"]
    app.meaning = Meaning(tmp_path / NAME, model.url)
    app.follow_meaning(wait=True)
    hit = _get(walt, base + "/api/moments?q=silly&q=off")[1]["moments"][key]
    assert hit["at"] == 9 and hit["like"] > 0.9


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_page_puts_first_what_is_nearest_in_meaning():
    out = _node("""
const {nearly, matches, ALIKE} = await import(process.argv[1]);
const video = (id, title, people) => ({id, title, description: "", setting: "", location: "", people,
  occasions: [], activities: [], comments: [], tape: "13"});
const pool = [video("1", "Silly antics", ["Ben"]), video("2", "At home", ["Ben"]), video("3", "Outside", ["Gilbert"]), video("4", "Lunch", ["Ben"])];
const like = n => ({kind: "seen", at: 1, words: 0, shot: [], here: [], like: n});
const moments = new Map([["2", like(0.5)], ["3", like(0.6)]]);
const words = [{value: "silly"}, {value: "antics"}], quoted = [{value: "silly", quoted: true}];
ALIKE.words = new Set(["silly", "antics"]); ALIKE.ids = new Set(moments.keys());
const ask = (f, words) => {
  const found = pool.filter(s => matches(s, f, words.map(w => w.value))), near = nearly(pool, f, words, found.length, moments);
  return [found.map(s => s.id), near && [near.best.map(g => g.map(s => s.id)), near.rest.map(s => s.id), near.loose, near.alike]];
};
const ben = {people: new Set(["Ben"])}, out = [ask({}, words), ask(ben, words)];
const many = nearly(pool, {}, words, 30, moments);  // enough is found: still the nearest first
out.push([many.best.map(g => g.map(s => s.id)), many.rest.map(s => s.id), many.loose]);
ALIKE.words = new Set(); ALIKE.ids = new Set();
console.log(JSON.stringify([...out, ask({}, quoted)]));""")
    assert out == [[["1", "2", "3"], [[["3"], ["2"]], ["1"], False, True]],  # (4 has nothing of it)
                   [["1", "2"], [[["2"], ["1"]], ["4"], True, True]],
                   [[["3"], ["2"]], ["1"], False],
                   [["1"], None]]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_searches_can_be_tried_by_meaning(model, tmp_path):
    root = demo.build(tmp_path / "demo")
    sid = next(s["id"] for s in demo.demo_app(root).library_payload()["scenes"] if not s["blank"])
    (tmp_path / "seen.jsonl").write_text(json.dumps({"item": f"scene:{sid}", "kind": "seen", "segments": [
        {"at": 2, "text": "Someone sits."}, {"at": 5, "text": "A boy takes a nap."}]}) + "\n")
    (tmp_path / "searches").write_text(json.dumps({"q": "somebody sleeping", "right": [f"{sid}@6"]}) + "\n")
    r = subprocess.run([sys.executable, Path(__file__).parent.parent / "scripts" / "try_searches.py", root / "out",
                        "--db", root / "site.db", "--faces", root / "faces.db", "--words", tmp_path / "seen.jsonl",
                        "--searches", tmp_path / "searches", "--meaning", model.url], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert f"{sid} at 5 s: A boy takes a nap." in r.stdout and "right one first in 1" in r.stdout
    assert not (root / NAME).exists()
