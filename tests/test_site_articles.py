"""What somebody wrote for the papers: put on the site from a folder (homevideo.site.articles),
and in order on one page (static/js/articles.js, run with Node)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_site_items import _json, _login, docs_site  # noqa: F401  (fixture)
from test_site import lib  # noqa: F401  (fixture)

from homevideo.site.articles import checked, import_articles

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js"
node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")


def _folder(root, *entries, **more):
    folder = root / "Articles"
    folder.mkdir(exist_ok=True)
    for e in entries:
        (folder / e["file"]).write_text(e.pop("text", "It rained.\n\nIt stopped.\n"), encoding="utf-8")
    (folder / "articles.json").write_text(json.dumps({"articles": list(entries), **more}))
    return folder


def _entry(n, **more):
    return {"file": f"{n}.txt", "title": f"Story {n}", "date": f"1962-08-0{n}", "paper": "The Gazette",
            "people": ["Vera Moss"], **more}


def test_articles_are_put_on_the_site_once_and_corrected(docs_site):  # noqa: F811
    base, app, ids = docs_site
    store, root = app.store, app.items.roots[0]
    there = store.item(ids["Letter from Bruna"])
    folder = _folder(root, _entry(1, page="1A", series="Rain", part=1), _entry(2),
                     _entry(3, **{"with": there["files"][0]["sha256"]}), source="An archive")
    before = len(store.items())
    dry = import_articles(store, folder, "ben", dry_run=True)
    assert dry["added"] == ["Story 1", "Story 2"] and dry["joined"] == ["Story 3"]
    assert len(store.items()) == before
    assert import_articles(store, folder, "ben") == dry
    items = {i["title"]: i for i in store.items()}
    one = items["Story 1"]
    assert one["article"] == {"paper": "The Gazette", "page": "1A", "series": "Rain", "part": 1}
    assert one["people"] == ["Vera Moss"] and one["source"] == "An archive" and one["date"] == "1962-08-01"
    # The text of one that was there goes with it, and changes nothing else about it.
    joined = store.item(there["id"])
    assert "Story 3" not in items and joined["title"] == there["title"] and joined["people"] == there["people"]
    assert [f["n"] for f in joined["files"]] == [f["n"] for f in there["files"]] + [len(there["files"])]
    assert import_articles(store, folder, "ben") == {"added": [], "joined": [], "changed": [], "same": 3}
    # A correction, in the words or in what is known, changes the one that is there.
    folder = _folder(root, _entry(1, page="2A"), _entry(2, text="Snow, not rain.\n"), _entry(3))
    assert import_articles(store, folder, "ben")["changed"] == ["Story 1", "Story 2"]
    items = {i["title"]: i for i in store.items()}
    assert items["Story 1"]["article"]["page"] == "2A" and len(items["Story 2"]["files"]) == 1
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert _json(ben, f"{base}/api/items/{items['Story 2']['id']}/text/0")[1]["text"] == "Snow, not rain."
    rows = {r["title"]: r for r in _json(ben, base + "/api/items")[1]["items"]}
    assert rows["Story 1"]["article"]["paper"] == "The Gazette" and "article" not in rows["Harbor pass 1954"]
    # Nobody but an admin sees one until it is shared; erased for good, nothing of it is left.
    assert _json(walt, base + "/api/items")[1]["items"] == []
    store.set_gone(one["key"])
    assert not store._db().execute("SELECT 1 FROM article WHERE item_id = ?", (one["id"],)).fetchall()


def test_a_folder_with_a_mistake_in_it_changes_nothing(docs_site):  # noqa: F811
    _, app, _ = docs_site
    store, root = app.store, app.items.roots[0]
    before = len(store.items())
    for bad, says in ((_entry(2, title=" "), "title"), (_entry(2, date="March"), "date"),
                      (_entry(2, part=1), "series"), (_entry(2, **{"with": "0" * 64}), "goes with"),
                      (_entry(2, links=[{"label": "x", "url": "http://example.org"}]), "https"),
                      (_entry(2, people="Vera"), "people"), (_entry(1), "twice")):
        with pytest.raises(ValueError, match=says):
            import_articles(store, _folder(root, _entry(1), bad), "ben")
    outside = _folder(root, _entry(1))
    (outside / "articles.json").write_text(json.dumps({"articles": [_entry(1) | {"file": "../1.txt"}]}))
    with pytest.raises(ValueError, match="in the folder"):
        import_articles(store, outside, "ben")
    assert len(store.items()) == before
    assert checked({"page": "", "deck": " Two  lines\n", "made up": 1}) == {"deck": "Two lines"}
    with pytest.raises(ValueError, match="paper"):
        checked({"paper": 7})


# ---- the page -------------------------------------------------------------------


def _run(code, *args):
    res = subprocess.run(["node", "--input-type=module", "-e",
                          "const a = await import(process.argv[1] + '/articles.js'), x = JSON.parse(process.argv[2]);"
                          f"console.log(JSON.stringify({code}));", str(JS), json.dumps(args)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _row(n, date, people=("Vera Moss",), **article):
    return {"id": f"doc:{n}", "mid": n, "title": f"Story {n}", "date": date, "year": int(date[:4]),
            "date_label": date, "people": list(people), "article": article}


ROWS = [_row(1, "1964-05-01", subject="Rain", paper="The Gazette"),
        _row(2, "1962-08-13", (), series="Kites", part=2),
        _row(3, "1962-08-06", series="Kites", part=1),
        {"id": "doc:7", "mid": 7, "title": "A letter", "date": "1950", "year": 1950, "people": ["Vera Moss"]}]


@node
def test_a_series_is_in_its_order_whoever_wrote_it():
    assert _run("a.seriesOf(x[0], 'Kites').map(i => i.mid)", ROWS) == [3, 2]
    assert _run("[a.seriesOf(x[0], ''), a.seriesOf(x[0], 'Droughts')]", ROWS) == [[], []]


@node
def test_captions_are_apart_from_the_story():
    assert _run("a.articleText(x[0])", "It rained.\nIt stopped.\n\nPictures in the paper\n\nPhoto: A roof.\n\nMap: The river.") == {
        "story": "It rained.\nIt stopped.", "captions": ["Photo: A roof.", "Map: The river."]}
    assert _run("a.articleText(x[0])", "She liked the pictures in the paper.") == {
        "story": "She liked the pictures in the paper.", "captions": []}
