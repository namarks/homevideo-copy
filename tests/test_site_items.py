"""Documents (and later other kinds) kept in site.db: importing a folder, who may
see them (admins only until shared), their pictures and files, editing details."""

import json
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest
from test_site import _client, lib  # noqa: F401  (fixture)

from homevideo.site.items import (Items, date_from, import_dir, sha256_of, title_from,
                                  year_from)
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store, item_key


def _png(path: Path):
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=white:s=80x100", "-frames:v", "1", str(path)], check=True)


def _folder(root: Path) -> Path:
    """A copied folder of Gilbert's papers: a harbor pass, two kinds of file and one the
    site can't show."""
    gilbert = root / "Gilbert Calloway"
    (gilbert / "Boat papers").mkdir(parents=True)
    (gilbert / "Keepsakes").mkdir()
    (gilbert / "Boat papers" / "Harbor pass 1954.pdf").write_bytes(b"%PDF-1.4 a")
    (gilbert / "Keepsakes" / "Letter_from_Bruna.pdf").write_bytes(b"%PDF-1.4 b")
    (gilbert / "Keepsakes" / "budget.ledger").write_bytes(b"sums")
    (gilbert / ".DS_Store").write_bytes(b"x")
    if shutil.which("ffmpeg"):
        _png(gilbert / "Keepsakes" / "Photo 1949.png")
    manifest = [{"folder": "Boat papers", "name": "Harbor pass 1954.pdf",
                 "sha256": sha256_of(gilbert / "Boat papers"
                                     / "Harbor pass 1954.pdf")}]
    (gilbert / "manifest.json").write_text(json.dumps(manifest))
    return gilbert


def test_names_dates_and_keys():
    assert title_from("Letter_from_Bruna.pdf") == "Letter from Bruna"
    assert year_from("Harbor pass 1954.pdf") == "1954"
    assert year_from("scan 12345.pdf") is None
    assert item_key("document", 4) == "doc:4"


def test_store_items(tmp_path):
    store = Store(tmp_path / "site.db")
    f = [{"path": "/x/a.pdf", "mime": "application/pdf", "bytes": 3, "sha256": "abc"}]
    a = store.add_item("document", "  Boat   licence ", f, "ben", date="1957",
                       approximate=True, people=["Gilbert", "gilbert", " "])
    b = store.add_item("document", "Undated", [{**f[0], "sha256": "def"}], "ben")
    items = store.items()
    assert [i["id"] for i in items] == [a, b]  # dated first
    assert items[0]["title"] == "Boat licence" and items[0]["people"] == ["Gilbert"]
    assert items[0]["key"] == f"doc:{a}" and items[0]["approximate"] is True
    assert store.item_by_sha("def") == b and store.item_by_sha("zzz") is None
    store.update_item(a, {"date": "1957-05-04", "approximate": False, "notes": "Kept in the shed",
                          "people": ["Gilbert", "Imogen"]}, "ben")
    got = store.item(a)
    assert got["date"] == "1957-05-04" and not got["approximate"]
    assert got["notes"] == "Kept in the shed" and got["people"] == ["Gilbert", "Imogen"]
    for bad in ({"date": "May 1957"}, {"title": " "}, {"username": "x"}, {"people": "Gilbert"}):
        with pytest.raises(ValueError):
            store.update_item(a, bad, "ben")
    with pytest.raises(ValueError):
        store.add_item("spreadsheet", "x", f, "ben")
    with pytest.raises(KeyError):
        store.update_item(999, {"title": "x"}, "ben")


def test_import_dir(tmp_path):
    store = Store(tmp_path / "site.db")
    gilbert = _folder(tmp_path / "docs")
    dry = import_dir(store, gilbert, kind="document", people=["Gilbert"], username="import",
                     source_prefix="Old laptop", dry_run=True)
    assert store.items() == [] and dry["unsupported"] == ["Keepsakes/budget.ledger"]
    out = import_dir(store, gilbert, kind="document", people=["Gilbert"], username="import",
                     source_prefix="Old laptop")
    assert len(out["added"]) == len(dry["added"]) >= 2 and out["skipped"] == []
    harbor = next(i for i in store.items() if i["title"] == "Harbor pass 1954")
    assert harbor["date"] == "1954" and harbor["approximate"]
    assert harbor["source"] == "Old laptop / Boat papers"
    assert harbor["people"] == ["Gilbert"] and harbor["files"][0]["mime"] == "application/pdf"
    letter = next(i for i in store.items() if i["title"] == "Letter from Bruna")
    assert letter["date"] is None and not letter["approximate"]
    # Running it again adds nothing; a new file is added.
    (gilbert / "Keepsakes" / "Postcard 1958.pdf").write_bytes(b"%PDF-1.4 c")
    again = import_dir(store, gilbert, kind="document", people=["Gilbert"], username="import")
    assert [e["file"] for e in again["added"]] == ["Keepsakes/Postcard 1958.pdf"]
    assert len(again["skipped"]) == len(out["added"])


@pytest.fixture
def docs_site(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_user("walt", "Walt", "testpassword")
    store.set_user("flora", "Flora", "testpassword")
    root = tmp_path / "nas" / "Family documents"
    gilbert = _folder(root)
    import_dir(store, gilbert, kind="document", people=["Gilbert Calloway"], username="import")
    # One item whose file sits outside the roots is never listed or served.
    store.add_item("document", "Elsewhere", [{"path": "/etc/hosts", "mime": "image/png"}],
                   "ben", people=["Gilbert Calloway"])
    app = App(lib, store, items=Items(store, [root], tmp_path / "cache"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    ids = {i["title"]: i["id"] for i in store.items()}
    yield f"http://127.0.0.1:{httpd.server_address[1]}", app, ids
    httpd.shutdown()


def _login(base, name):
    call = _client()
    call(base + "/api/login", "POST", {"username": name, "password": "testpassword"})
    return call


def _json(call, url):
    status, _, body = call(url)
    return status, json.loads(body) if status == 200 else None


def test_a_stack_of_documents_is_listed_once_not_for_each(docs_site, monkeypatch):
    base, app, ids = docs_site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    docs = [f"doc:{i}" for i in ids.values()]
    shown = [k for k in docs if k != f"doc:{ids['Elsewhere']}"]
    real, listed = app.listed_items, []
    monkeypatch.setattr(app, "listed_items", lambda: listed.append(1) or real())
    made = ben(base + "/api/albums", "POST", {"title": "Papers", "items": [*docs, "doc:999999", "doc:x"]})
    assert made[0] == 200 and len(listed) == 2  # (what goes in, and the answer)
    assert _json(ben, base + "/api/collections")[1]["albums"][0]["items"] == shown and len(shown) > 2 and len(listed) == 3
    assert _json(walt, base + "/api/collections")[1]["albums"] == []
    ben(base + "/api/visibility", "POST", {"items": shown[:1], "level": "family"})
    assert _json(walt, base + "/api/collections")[1]["albums"][0]["items"] == shown[:1]


def test_documents_are_admins_only_until_shared(docs_site):
    base, app, ids = docs_site
    ben, walt, flora = (_login(base, n) for n in ("ben", "walt", "flora"))
    doc = ids["Harbor pass 1954"]
    # Ben sees them in the library, on Gilbert's page, and can open the file.
    assert _json(ben, base + "/api/library")[1]["items"] is True
    rows = _json(ben, base + "/api/items")[1]["items"]
    assert "Elsewhere" not in [r["title"] for r in rows]
    row = next(r for r in rows if r["id"] == doc)
    assert row["key"] == f"doc:{doc}" and row["kind"] == "document"
    assert row["visibility"] is None and row["files"][0]["name"] == "Harbor pass 1954.pdf"
    status, headers, body = ben(base + f"/media/item/{doc}/file/0")
    assert status == 200 and body == b"%PDF-1.4 a"
    assert headers["Content-Type"] == "application/pdf"
    assert "inline" in headers["Content-Disposition"]
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert ben(base + f"/media/item/{doc}/file/1")[0] == 404
    assert ben(base + f"/media/item/{ids['Elsewhere']}/file/0")[0] == 404
    person = _json(ben, base + "/api/person?name=Gilbert%20Calloway")
    assert person[0] == 200 and doc in [i["id"] for i in person[1]["items"]]
    # Family: no hint at all.
    assert _json(walt, base + "/api/library")[1]["items"] is False
    assert _json(walt, base + "/api/items")[1]["items"] == []
    assert walt(base + f"/media/item/{doc}/file/0")[0] == 404
    assert walt(base + f"/media/item/{doc}/thumb")[0] == 404
    assert walt(base + "/api/person?name=Gilbert%20Calloway")[0] == 404
    # Shared with Walt only.
    assert ben(base + "/api/visibility", "POST", {"items": [f"doc:{doc}"], "level": "logins",
                                                  "logins": ["walt"]})[0] == 200
    rows = _json(walt, base + "/api/items")[1]["items"]
    assert [r["id"] for r in rows] == [doc] and "visibility" not in rows[0]
    assert walt(base + f"/media/item/{doc}/file/0")[0] == 200
    assert [i["id"] for i in _json(walt, base + "/api/person?name=Gilbert%20Calloway")[1]["items"]] \
        == [doc]
    assert _json(flora, base + "/api/items")[1]["items"] == []
    assert ben(base + "/api/visibility", "POST", {"items": ["doc:9999"],
                                                  "level": "family"})[0] == 404


def test_editing_a_document(docs_site):
    base, app, ids = docs_site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    doc = ids["Letter from Bruna"]
    ben(base + "/api/visibility", "POST", {"items": [f"doc:{doc}"], "level": "family"})
    change = {"title": "Letter from a pen friend", "date": "1955-03", "approximate": True,
              "people": ["Gilbert Calloway", "Imogen Calloway"], "notes": "In Italian"}
    assert walt(base + f"/api/items/{doc}", "PATCH", change)[0] == 403
    status, _, body = ben(base + f"/api/items/{doc}", "PATCH", change)
    row = json.loads(body)["item"]
    assert status == 200 and row["title"] == "Letter from a pen friend"
    assert row["date"] == "1955-03" and row["people"] == ["Gilbert Calloway", "Imogen Calloway"]
    assert ben(base + f"/api/items/{doc}", "PATCH", {"date": "spring"})[0] == 400
    assert ben(base + "/api/items/9999", "PATCH", {"title": "x"})[0] == 404
    # The new person finds it on their page.
    imogen = _json(walt, base + "/api/person?name=Imogen%20Calloway")[1]
    assert [i["id"] for i in imogen["items"]] == [doc]


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_document_picture(docs_site):
    base, app, ids = docs_site
    ben = _login(base, "ben")
    doc = ids["Photo 1949"]
    status, headers, body = ben(base + f"/media/item/{doc}/thumb")
    assert status == 200 and body[:2] == b"\xff\xd8"
    assert ben(base + f"/media/item/{doc}/huge")[0] == 404
    # Made once: the second ask doesn't convert again.
    first = app.items.picture(app.store.item(doc), "thumb")
    assert first.exists() and app.items.picture(app.store.item(doc), "thumb") == first


def test_import_from_a_relative_folder_is_served(tmp_path, monkeypatch):
    store = Store(tmp_path / "site.db")
    _folder(tmp_path / "docs")
    monkeypatch.chdir(tmp_path)
    import_dir(store, Path("docs/Gilbert Calloway"), kind="document", people=[], username="import")
    assert all(Path(f["path"]).is_absolute() for i in store.items() for f in i["files"])
    items = Items(store, [tmp_path / "docs"], tmp_path / "cache")
    assert len(items.listed()) == len(store.items()) >= 2


def test_a_link_out_of_the_roots_is_never_served(tmp_path):
    store = Store(tmp_path / "site.db")
    root = tmp_path / "docs"
    root.mkdir()
    secret = tmp_path / "outside.pdf"
    secret.write_bytes(b"%PDF secret")
    (root / "linked.pdf").symlink_to(secret)
    assert import_dir(store, root, kind="document", people=[], username="i")["added"] == []
    # A row made some other way (or a file later swapped for a link) is not followed.
    store.add_item("document", "Linked", [{"path": str(root / "linked.pdf"),
                                           "mime": "application/pdf"}], "ben")
    items = Items(store, [root], tmp_path / "cache")
    item = store.items()[0]
    assert items.file(item, 0) is None and items.picture(item, "thumb") is None


def test_renaming_a_person_renames_their_documents(docs_site):
    base, app, ids = docs_site
    ben = _login(base, "ben")
    doc = ids["Letter from Bruna"]
    status, _, body = ben(base + "/api/people/rename", "POST",
                          {"name": "Gilbert Calloway", "new": "Gilbert"})
    assert status == 200, body
    batch = json.loads(body)["batch"]
    assert json.loads(body)["items_changed"] == 4  # the page reloads document rows
    assert app.store.item(doc)["people"] == ["Gilbert"]
    assert doc in [i["id"] for i in _json(ben, base + "/api/person?name=Gilbert")[1]["items"]]
    # Undo puts the documents back too.
    status, _, body = ben(base + "/api/faces/undo", "POST", {"batch": batch})
    assert status == 200 and json.loads(body)["items_changed"] == 4
    assert app.store.item(doc)["people"] == ["Gilbert Calloway"]


@pytest.mark.parametrize("name,want", [
    ("Letter in Italian 1958-02-11.pdf", ("1958-02-11", False)),
    ("Rezept 19. Oktober 1956.pdf", ("1956-10-19", False)),
    ("Notice March 4, 1957.pdf", ("1957-03-04", False)),
    ("Pass 08-17-1954.pdf", ("1954-08-17", False)),
    ("scan_2006_02_05.pdf", ("2006-02-05", False)),
    ("Licence_May_1957.pdf", ("1957-05", False)),
    ("Notice_March_4_1957.pdf", ("1957-03-04", False)),  # words and numbers by _
    ("Rezept_19_Oktober_1956.pdf", ("1956-10-19", False)),
    ("Recette 4 février 1957.pdf", ("1957-02-04", False)),
    ("4 août 1957.pdf", ("1957-08-04", False)),
    ("4 décembre 1957.pdf", ("1957-12-04", False)),
    ("Rezept 4. März 1957.pdf", ("1957-03-04", False)),
    ('Rezept 4. März 1957.pdf', ("1957-03-04", False)),  # macOS: decomposed accents
    ("county fair 1954.pdf", ("1954", True)),  # a bare year is "about"
    ("Club 2014-15.pdf", ("2014", True)),  # not a month 15
    ("Bad 1957-02-30.pdf", ("1957", True)),  # no such day
    ("Rezept 31. April 1957.pdf", ("1957", True)),  # no April 31: not "April 1957"
    ("Notice April 31, 1957.pdf", ("1957", True)),
    ("IMG_1234.jpg", (None, False)),
])
def test_dates_from_file_names(name, want):
    assert date_from(name) == want


def _text_pdf(path: Path, lines: list[str]) -> None:
    """A one-page PDF with a real text layer (Helvetica), written by hand."""
    ops = "BT /F1 11 Tf 40 760 Td 14 TL " + " ".join(
        "(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '"
        for ln in lines) + " ET"
    objs = ["<< /Type /Catalog /Pages 2 0 R >>",
            "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 5 0 R >> >> "
            "/Contents 4 0 R >>",
            f"<< /Length {len(ops)} >>\nstream\n{ops}\nendstream",
            "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    path.write_bytes(out)


def test_tidy_text_joins_lines_back_into_paragraphs():
    from homevideo.site.items import tidy_text
    long = "x" * 90
    text = f"Title\n\n\n{long}\n{long}\nend of it.\nNext paragraph.   \n"
    assert tidy_text(text) == f"Title\n\n{long} {long} end of it.\nNext paragraph."


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="needs pdftotext")
def test_a_documents_typed_text_is_read_for_the_viewer(docs_site, tmp_path):
    base, app, ids = docs_site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    root = app.items.roots[0]
    pdf = root / "Gilbert Calloway" / "Keepsakes" / "Letter - translation.pdf"
    _text_pdf(pdf, ["English translation", "Good morning, all of you!"])
    doc = ids["Harbor pass 1954"]
    item = next(i for i in app.store.items() if i["id"] == doc)
    import sqlite3
    with sqlite3.connect(app.store.path) as db:  # a second file: the typed translation
        db.execute("INSERT INTO item_file (item_id, n, path, mime, bytes) VALUES (?, 1, ?, ?, ?)",
                   (doc, str(pdf), "application/pdf", pdf.stat().st_size))
    status, out = _json(ben, base + f"/api/items/{doc}/text/1")
    assert status == 200 and "Good morning, all of you!" in out["text"], out
    assert _json(ben, base + f"/api/items/{doc}/text/0")[1]["text"] == ""  # no text layer
    assert ben(base + f"/api/items/{doc}/text/7")[0] == 404
    assert walt(base + f"/api/items/{doc}/text/1")[0] == 404  # not shared
    assert item["files"][0]["n"] == 0


def _pdf(path, rotate=0, crop=None):
    """A one-page 600x800 pt PDF: grey everywhere, a black box at its lower left."""
    content = b"0.5 g 0 0 600 800 re f 0 g 0 0 200 100 re f"
    extra = (f"/Rotate {rotate} " if rotate else "") + \
        (f"/CropBox [{' '.join(map(str, crop))}] " if crop else "")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] {extra}/Contents 4 0 R >>".encode(),
            b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream"]
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(out)


@pytest.mark.skipif(shutil.which("pdftoppm") is None, reason="poppler not installed")
def test_pdf_pages_are_turned_and_cropped_like_a_reader(tmp_path):
    """A scan stored with /Rotate 90 shows landscape; a CropBox cuts the right part."""
    from PIL import Image
    from homevideo.site.photos import make_jpeg
    turned, cropped = tmp_path / "turned.pdf", tmp_path / "cropped.pdf"
    _pdf(turned, rotate=90)
    _pdf(cropped, crop=[0, 0, 300, 200])  # just the lower left, with the black box
    assert make_jpeg(turned, tmp_path / "t.jpg", 400)
    assert Image.open(tmp_path / "t.jpg").size == (400, 300)
    assert make_jpeg(cropped, tmp_path / "c.jpg", 300)
    img = Image.open(tmp_path / "c.jpg").convert("L")
    assert img.size == (300, 200)
    assert img.getpixel((50, 180)) < 40 and img.getpixel((250, 20)) > 90  # box at the lower left
    assert not list(tmp_path.glob("*.pdf.jpg"))  # nothing left over


def test_a_second_scan_says_which_document_it_is_of(docs_site):
    base, app, ids = docs_site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    first, second = ids["Letter from Bruna"], ids["Harbor pass 1954"]

    def say(item, of, call=ben):
        return call(base + f"/api/items/{item}", "PATCH", {"scan_of": of})[0]

    def scans(call=ben):
        return {r["id"]: r["scan_of"] for r in _json(call, base + "/api/items")[1]["items"] if "scan_of" in r}
    assert say(second, first, walt) == 403
    assert [say(second, bad) for bad in (second, 9999, "1", True)] == [400] * 4
    assert say(second, first) == 200 and scans() == {second: first}
    assert say(first, second) == 400  # (no scan of a scan)
    # Somebody who may see the second one alone sees it as a document like any other.
    ben(base + "/api/visibility", "POST", {"items": [f"doc:{second}"], "level": "family"})
    assert scans(walt) == {}
    ben(base + "/api/visibility", "POST", {"items": [f"doc:{first}"], "level": "family"})
    assert scans(walt) == {second: first}
    assert say(second, None) == 200 and scans() == {}
