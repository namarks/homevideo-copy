"""How a document's words are split up to read them beside its pages (static/js/reading.js),
run with Node, and the pages of a PDF as the site draws them (homevideo.site.items)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_site_items import _login, _json, _pdf, docs_site  # noqa: F401  (fixture)
from test_site import lib  # noqa: F401  (fixture)

JS = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js"
node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
poppler = pytest.mark.skipif(not (shutil.which("pdftoppm") and shutil.which("pdfinfo")), reason="needs poppler")


def _run(call, *args):
    code = (f"const r = await import(process.argv[1] + '/reading.js');"
            f"console.log(JSON.stringify(r.{call}(...JSON.parse(process.argv[2]))));")
    res = subprocess.run(["node", "--input-type=module", "-e", code, str(JS), json.dumps(args)],
                         capture_output=True, text=True, timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


TYPED = """Letter from Bruna
Date

1951

Summary
News of the boat.

Italian transcription (copia)
[page 1]
Caro Gilbert!
[page 2]
La tua amica Bruna

English translation
[in the margin:] Good night.
[page 1]
My dear Gilbert!
Summary
[page 2]
Your friend Bruna

Translator's notes
• The lighthouse: by the harbor.
• A second note."""


@node
def test_a_typed_letter_is_split_into_languages_pages_and_notes():
    got = _run("wordsOf", TYPED)
    assert got["summary"] == "News of the boat."
    assert [p["label"] for p in got["parts"]] == ["English", "Italian"]  # to read first
    # What stands above the first mark is on that page; "Summary" further down is the letter's own.
    assert got["parts"][0]["pages"] == [
        {"page": 1, "paras": ["[in the margin:] Good night.", "My dear Gilbert!", "Summary"]},
        {"page": 2, "paras": ["Your friend Bruna"]}]
    assert got["notes"] == ["The lighthouse: by the harbor.", "A second note."]


@node
def test_words_without_headings_or_marks():
    assert _run("wordsOf", "The translation was poor.\nNotes") is None
    assert _run("wordsOf", "") is None
    got = _run("wordsOf", "Transcription\nOne.\nTwo.")
    assert got["parts"] == [{"label": "Original", "pages": [{"page": None, "paras": ["One.", "Two."]}]}]
    # A mark in the middle of a line (typed text run together) still turns the page.
    assert _run("pagesOf", "interrela[page 23] tions [see page 4]") == [
        {"page": 23, "paras": ["interrela", "tions [see page 4]"]}]


@node
def test_notes_give_facts_people_and_a_summary():
    got = _run("notesOf", "From: Bruna, in Harbor Town\nPeople mentioned: Tilly (an aunt; loud); Bo\n\n"
                          "Summary: All is well.\n\nBest lines:\n• One")
    assert got["facts"] == [["From", "Bruna, in Harbor Town"]]
    assert got["people"] == [{"name": "Tilly", "who": "an aunt; loud"}, {"name": "Bo", "who": ""}]
    assert got["summary"] == "All is well." and got["rest"] == "Best lines:\n• One"
    assert _run("notesOf", "Found in a box.\nFrom: nobody") == {
        "facts": [], "people": [], "summary": "", "rest": "Found in a box.\nFrom: nobody"}
    assert _run("notesOf", None)["rest"] == ""


@node
def test_pages_stand_beside_their_words():
    one = [{"page": None, "paras": ["All of it"]}]
    assert _run("rowsOf", 3, one) == [{"scan": [1, 2, 3], "paras": ["All of it"]}]
    assert _run("rowsOf", 2, None) == [{"scan": [1], "paras": []}, {"scan": [2], "paras": []}]
    # Marks that skip pages: those stand with the words that began before them.
    pages = [{"page": p, "paras": [str(p)]} for p in (2, 5, 9)]
    assert [r["scan"] for r in _run("rowsOf", 6, pages)] == [[1, 2, 3, 4], [5, 6], []]
    # A folded sheet scanned out of order goes by the words; a page nobody typed comes last,
    # and words on a page the scan lacks are not lost.
    pages = [{"page": p, "paras": [str(p)]} for p in (1, 3, 2, 9)]
    assert [(r["scan"], r["paras"]) for r in _run("rowsOf", 4, pages)] == [
        ([1], ["1"]), ([3], ["3"]), ([2], ["2"]), ([], ["9"]), ([4], [])]


def _three_pages(path):
    """The one-page PDF of test_site_items three times over, by poppler."""
    ones = []
    for i, rotate in enumerate((0, 90, 0)):
        ones.append(path.with_name(f"one{i}.pdf"))
        _pdf(ones[-1], rotate=rotate)
    subprocess.run(["pdfunite", *map(str, ones), str(path)], check=True)
    for p in ones:
        p.unlink()


@poppler
def test_every_page_of_a_pdf_is_drawn(docs_site):  # noqa: F811
    base, app, ids = docs_site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    doc = ids["Letter from Bruna"]
    pdf = Path(app.store.item(doc)["files"][0]["path"])
    assert _json(ben, f"{base}/api/items/{doc}/text/0")[1] == {"text": "", "pages": 1}  # (not a real PDF)
    _three_pages(pdf)
    assert _json(ben, f"{base}/api/items/{doc}/text/0")[1]["pages"] == 3
    got = [ben(f"{base}/media/item/{doc}/page/0/{p}") for p in (1, 2, 3)]
    assert [g[0] for g in got] == [200] * 3 and all(g[2][:2] == b"\xff\xd8" for g in got)
    assert got[1][2] != got[2][2]  # (the second lies on its side)
    for bad in ("0/0", "0/4", "1/1", "0/x", "0/99999999"):
        assert ben(f"{base}/media/item/{doc}/page/{bad}")[0] == 404, bad
    assert walt(f"{base}/media/item/{doc}/page/0/2")[0] == 404  # nobody shared it
    # Kept once made, and gone with the document.
    item = app.store.item(doc)
    kept = app.items.pages_cached(item["files"][0])
    assert sorted(p.name for p in kept.iterdir()) == ["2.jpg", "3.jpg"]  # (page 1 is its picture)
    app.items.forget(item)
    assert not kept.exists()
