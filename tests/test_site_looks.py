"""Photos found by what is in the picture (homevideo.site.looks, homevideo.faces.clip_words)."""

import gzip
import json
import os
import shutil
import time

import pytest

from homevideo.site import looks
from homevideo.site.looks import Looks
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)
from test_site_words import _node

PROGRAM = """import json, sys, time
print(json.dumps({"ready": True}), flush=True)
for line in sys.stdin:
    asked = json.loads(line)
    if asked["text"] == "end":
        break
    if asked["text"] == "slow":
        time.sleep(1)
    if asked["text"] == "broken":
        print(json.dumps({"n": asked["n"], "error": "half written"}), flush=True)
    else:
        print(json.dumps({"n": asked["n"], "found": IDS if "dog" in asked["text"] else []}), flush=True)
"""


@pytest.fixture
def program(tmp_path):
    made = []

    def make(found=((7, 5.5), (3, 3.1), (4, 2.2))):
        path, vectors = tmp_path / "program.py", tmp_path / "vectors.npz"
        path.write_text(PROGRAM.replace("IDS", repr([list(f) for f in found])))
        vectors.write_bytes(b"1")
        made.append(Looks(tmp_path, vectors, program=path))
        return made[-1]
    yield make
    for one in made:
        if one._run is not None:
            one._run.kill()


def test_the_program_answers_and_is_left_alone_when_it_does_not(program, monkeypatch, capsys):
    one = program()
    assert one.near("A  dog") == [(7, 5.5), (3, 3.1), (4, 2.2)] and one.near("a cat") == []
    asked = one._n
    assert one.near("a dog") and one._n == asked  # (remembered)
    one.vectors.write_bytes(b"22")  # new photos: asked again
    os.utime(one.vectors, ns=(1, 1))
    assert one.near("a dog") and one._n == asked + 1

    assert one.near("broken") == [] and "half written" in capsys.readouterr().out
    assert one.near("another dog") == []  # (not asked for a while)
    one._silent = 0
    assert one.near("end") == [] and "ended" in capsys.readouterr().out
    one._silent = 0
    assert one.near("another dog")  # started again
    monkeypatch.setattr(looks, "WAIT", 0.3)
    assert one.near("slow") == [] and "in time" in capsys.readouterr().out
    one._silent = 0
    time.sleep(1)
    assert one.near("a third dog")  # (not the late answer to the one before)
    one.vectors.unlink()
    assert one.near("a dog") == []


def test_photos_that_look_like_it_for_who_may_see_them(site, program):  # noqa: F811
    base, app, ids = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    url = base + "/api/moments?q=dog&look=a%20dog"
    assert _get(ben, url)[1] == {"moments": {}} and _get(ben, base + "/api/library")[1]["looks"] is False
    photos = [p["id"] for p in app.photos.catalog().values() if not p.get("clip")]
    app.looks = program([(99999, 9.0), (photos[1], 5.2), (photos[0], 4.0), (photos[2], looks.NEAR - 0.1)])
    assert _get(ben, base + "/api/library")[1]["looks"] is True
    assert _get(ben, url)[1] == {"moments": {}, "looks": [f"photo:{photos[1]}", f"photo:{photos[0]}"]}
    app.looks._found.clear()
    app.looks.near = lambda text: [(photos[1], 3.1 + looks.SPREAD), (photos[0], 3.0)] if "dog" in text else []
    assert _get(ben, url)[1]["looks"] == [f"photo:{photos[1]}"]  # (far behind the nearest)
    app.looks.near = lambda text: [(photos[1], 5.0), (photos[0], 4.0)] if "dog" in text else []
    assert _get(ben, url + "&literal=1")[1] == {"moments": {}}
    assert _get(ben, base + "/api/moments?look=a%20cat")[1] == {"moments": {}}
    assert "looks" not in _get(walt, url)[1]  # (none is shared with him)
    # With somebody: the photos they are on.
    named = {f["name"]: p["id"] for p in app.visible_photos() for f in p["faces"] if f["name"]}
    name, on = next((n, i) for n, i in named.items() if i in photos[:2])
    got = _get(ben, url + f"&with={name.replace(' ', '%20')}")[1]["looks"]
    assert f"photo:{on}" in got and all(any(f["name"] == name for f in app.photos.catalog()[int(k[6:])]["faces"]) for k in got)


def test_the_words_become_what_the_model_reads(tmp_path):
    from homevideo.faces.clip_words import WORDS, Tokens
    with gzip.open(tmp_path / WORDS, "wt", encoding="utf-8") as f:
        f.write("#version\nd o\ndo g</w>\na t</w>\n")
    t = Tokens(tmp_path / WORDS)
    named = {n: w for w, n in t.ids.items()}
    said = t("A Dog  at 19 caf\u00e9s")
    assert said[0] == t.start == len(named) and said[-1] == t.end == t.start + 1
    assert [named[n] for n in said[1:-1]] == [
        "a</w>", "dog</w>", "at</w>", "1</w>", "9</w>", "c", "a", "f", "\u00c3", "\u00a9", "s</w>"]
    assert len(t("dog " * 200)) == 77


def test_the_nearest_photos_first(tmp_path):
    np = pytest.importorskip("numpy")
    from homevideo.faces.clip_words import Finder
    turned = np.eye(4)[[0] + [1] * 60 + [2] * 60]
    turned[1] = [0.9, 0.43, 0, 0]
    np.savez(tmp_path / "s.npz", ids=np.arange(100, 221), vectors=turned.astype(np.float16))
    one = Finder.__new__(Finder)
    one.state, one.at = tmp_path / "s.npz", None
    one.vector = lambda text: np.array([1.0, 0, 0, 0]) if text == "a photo of dogs" else None
    found = one.find("dogs")
    assert [i for i, _ in found] == [100, 101] and found[0][1] > found[1][1] > 5
    assert json.dumps(found)
    np.savez(tmp_path / "s.npz", ids=np.arange(0), vectors=np.zeros((0, 4)))
    assert one.find("dogs") == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_what_a_picture_could_show_of_a_search():
    out = _node("""
const {LOOKS, lookOf, matches, parseQuery} = await import(process.argv[1]);
const vocab = {people: ["Gilbert Elder"], occasions: ["Christmas"], activities: ["swimming"], tapes: [], kinds: ["Photos", "Videos"], areas: []};
const look = q => lookOf(q, parseQuery(q, vocab));
const photo = {id: "photo:1", title: "", description: "", setting: "", location: "", people: ["Gilbert Elder"],
  occasions: [], activities: [], comments: [], tape: null, year: 1994, kind: "photo"};
LOOKS.ids = new Map([["photo:1", 0]]); LOOKS.words = new Set(["tree"]); LOOKS.typed = {occasions: new Set(["Christmas"])};
const fits = f => matches(photo, f, ["tree"]);
console.log(JSON.stringify([
  ["a dog in the snow", "photos of Gilbert with a dog in 1994", "Gilbert swimming at christmas", "Gilbert Elder 1994", '"dog" snow', ""].map(look),
  [{}, {occasions: new Set(["Christmas"])}, {occasions: new Set(["Birthday"])}, {years: new Set(["1995"])}].map(fits)]));""")
    assert out == [["dog in the snow", "dog", "swimming at christmas", "", "", ""], [True, True, False, False]]
