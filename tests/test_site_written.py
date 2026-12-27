"""Documents found by their own words (homevideo.site.written)."""

import shutil
import time

import pytest

from homevideo.site.understanding import Gather, beside, connect
from homevideo.site.words import terms_of
from homevideo.site.written import CLOSE, closest, places, written
from test_site import lib  # noqa: F401  (fixture)
from test_site_items import _json, _login, docs_site  # noqa: F401  (fixture)
from test_site_words import _node


def _find(pages, asked, about="a letter"):
    rows = {"doc:1": [(n, text, text.lower()) for n, text in pages]}
    return written(rows, terms_of(asked), lambda item: about).get("doc:1")


def test_a_word_is_found_as_itself_and_not_inside_another():
    assert places("ran")("a grandmother ran, she runs.") == [14, 23]
    assert places("land")("island. lands; landlady") == [8]
    assert places("light")("the lighthouse and the light") == [4, 23]  # (long enough to be a beginning)
    assert places("caffè")("molti caffè, granocaffè") == [6]
    assert places("harbor wall")("a harbor wall") == [2]
    assert closest([[0, 50, 400], [60, 900]]) == (50, 60) and closest([[7]]) == (7, 7)


def test_the_words_of_a_search_stand_close_together():
    far = "x " * CLOSE
    assert _find([(1, "The attic is full of kites.")], ["attic", "kite"]) == {
        "kind": "written", "at": None, "page": 1, "text": "The attic is full of kites."}
    assert _find([(1, f"The attic. {far} Kites.")], ["attic", "kites"]) is None
    assert _find([(1, "The attic."), (2, "Kites.")], ["attic", "kites"]) is None
    # What is written about it counts, wherever the text has the word as well; not by itself.
    assert _find([(1, "The attic."), (2, "Kites.")], ["letter", "kites"])["page"] == 2
    assert _find([(None, f"A letter. {far} Kites.")], ["letter", "kites"])["text"].endswith("Kites.")
    assert _find([(1, "Nothing of it.")], ["letter"]) is None
    # The page with the most of it, the words closest together.
    assert _find([(1, "Kites."), (2, "Your letter, and kites.")], ["letter", "kites"])["page"] == 2
    assert _find([(1, "Tea, then a long walk, then cake."), (2, "Tea and cake.")], ["tea", "cake"])["page"] == 2


def test_documents_are_found_by_their_text_for_who_may_see_them(docs_site):  # noqa: F811
    base, app, ids = docs_site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    folder = app.items.roots[0]
    path = folder / "letter.txt"
    path.write_text("[page 1]\nDear Gilbert\n[page 2]\nThe attic is\nfull of kites.\n")
    item = app.store.add_item("document", "To Gilbert", [
        {"path": str(path), "mime": "text/plain", "bytes": 9, "sha256": "one"}], "ben", people=["Gilbert Calloway"])
    url = base + "/api/moments?q=attic&q=kites"
    assert _json(ben, url)[1] == {"moments": {}} and _json(ben, base + "/api/library")[1]["texts"] is False

    def gather():
        run = Gather(beside(app.store.path), scenes={}, photos=set(), docs=app.store.items())
        with connect(run.path, write=True) as db:
            run.text(db, app.items)
            run.finish(db)
    gather()
    hit = {"kind": "written", "at": None, "page": 2, "text": "The attic is full of kites."}
    assert _json(ben, url)[1] == {"moments": {}, "written": {f"doc:{item}": hit}}
    assert _json(ben, base + "/api/library")[1]["texts"] is True
    assert _json(ben, base + "/api/moments?q=kites&q=gilbert")[1]["written"]  # (who is in it)
    assert _json(walt, url)[1] == {"moments": {}} and _json(walt, base + "/api/library")[1]["texts"] is False
    ben(base + "/api/visibility", "POST", {"items": [f"doc:{item}"], "level": "family"})
    assert _json(walt, url)[1]["written"] and _json(walt, base + "/api/library")[1]["texts"] is True

    # Other files now: what the old ones said is not shown, until they are read.
    with app.store._db() as db:
        db.execute("UPDATE item_file SET sha256 = 'two' WHERE item_id = ?", (item,))
    assert _json(ben, url)[1] == {"moments": {}}
    time.sleep(0.01)
    gather()
    assert _json(ben, url)[1]["written"]
    beside(app.store.path).write_bytes(b"not a database, whatever its name says" * 40)
    assert _json(ben, url)[0] == 200


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_page_tells_what_only_the_text_holds():
    out = _node("""
const {WRITTEN, matches, onlyWritten} = await import(process.argv[1]);
const doc = (id, title) => ({id, title, description: "", setting: "", location: "", people: [],
  occasions: [], activities: [], comments: [], tape: null});
const pool = [doc("doc:1", "A letter"), doc("doc:2", "Kites in a letter"), doc("doc:3", "A letter")];
WRITTEN.items = new Map([["doc:1", {}], ["doc:2", {}]]); WRITTEN.words = new Set(["letter", "kites"]);
const ask = text => pool.filter(s => matches(s, {}, text)).map(s => [s.id, onlyWritten(s, text)]);
console.log(JSON.stringify([ask(["letter", "kites"]), ask(["letter", "pears"])]));""")
    assert out == [[["doc:1", True], ["doc:2", False]], []]
