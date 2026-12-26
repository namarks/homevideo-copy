"""Newspaper and magazine articles kept with the documents: documents whose words
are a text file, with what the paper printed around them (`import-articles`).

A folder of them holds one text file per article and ``articles.json``: {"source": ...,
"articles": [...]}, each entry with ``file`` (the text, beside it), ``title``, ``date``
and what ``FIELDS`` names, all of it optional:

    people    its writers, as the site names them: the article is on their page
    with      the sha256 of a file already on the site: the text goes with that document
              (which keeps its own title, date, people and sharing) in place of a new one
    paper, page, author (as printed), deck (the line under the headline), subject, summary
    series, part, award       the series it ran in, its place there, a prize the series won
    warning   said before the article is shown at all
    links     [{"label", "url"}], such as the page it was on

In the text file a blank line ends a paragraph, and after a line "Pictures in the paper"
every paragraph is the caption of one picture (static/js/articles.js). Run again after a
correction, it changes the text and what ``FIELDS`` names instead of adding it twice (a
title, a date and people are corrected on the site, where somebody may have done it).
"""

from __future__ import annotations

import json
from pathlib import Path

from .items import sha256_of
from .store import check_item_date

FIELDS = {"paper": 120, "page": 20, "author": 300, "deck": 600, "subject": 80, "summary": 2000,
          "series": 200, "award": 200, "warning": 400}  # each with its most letters


def checked(entry: dict) -> dict:
    """What the site keeps of an entry beside the document's own details; ValueError
    for what it can't be."""
    out = {}
    for field, most in FIELDS.items():
        value = entry.get(field)
        if value in (None, ""):
            continue
        if not isinstance(value, str) or len(value) > most:
            raise ValueError(f"{field} must be text of at most {most} letters")
        out[field] = " ".join(value.split())
    part = entry.get("part")
    if part is not None:
        if type(part) is not int or not 1 <= part <= 999 or "series" not in out:
            raise ValueError("part must be a number, in a series")
        out["part"] = part
    links = entry.get("links") or []
    if not isinstance(links, list) or len(links) > 10:
        raise ValueError("links must be a list")
    for link in links:
        if not (isinstance(link, dict) and isinstance(link.get("label"), str) and link["label"].strip()
                and isinstance(link.get("url"), str) and link["url"].startswith("https://")):
            raise ValueError("a link needs a label and an https address")
        out.setdefault("links", []).append({"label": " ".join(link["label"].split())[:200],
                                            "url": link["url"][:500]})
    return out


def read_folder(folder: Path) -> tuple[str | None, list[dict]]:
    """(the source, the entries) of ``folder``/articles.json, each entry checked, with
    ``path`` and ``article``; ValueError says which one can't be used."""
    data = json.loads((folder / "articles.json").read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("articles"), list):
        raise ValueError('articles.json must be {"articles": [...]}')
    entries, seen = [], set()
    for e in data["articles"]:
        if not isinstance(e, dict):
            raise ValueError("an article must be an object")
        name = e.get("file")
        try:
            if not isinstance(name, str) or Path(name).name != name or not name.endswith(".txt"):
                raise ValueError("file must be the name of a .txt file in the folder")
            if name in seen:
                raise ValueError("file is named twice")
            seen.add(name)
            path = folder / name
            if path.is_symlink() or not path.is_file():
                raise ValueError("no such file")
            if not isinstance(e.get("title"), str) or not e["title"].strip():
                raise ValueError("an article needs a title")
            people = e.get("people") or []
            if not isinstance(people, list) or not all(isinstance(p, str) for p in people):
                raise ValueError("people must be a list of names")
            entries.append({"file": name, "path": path, "title": e["title"], "people": people,
                            "date": check_item_date(e.get("date")), "with": e.get("with"),
                            "article": checked(e)})
        except ValueError as exc:
            raise ValueError(f"{name}: {exc}") from None
    return data.get("source") or None, entries


def import_articles(store, folder: Path, username: str, dry_run: bool = False) -> dict:
    """Add the articles in ``folder``: {"added": [...], "joined": [...] (to a document that
    was there), "changed": [...], "same": n}. Everything is checked before anything is
    written."""
    folder = Path(folder).expanduser().resolve()  # stored paths must match --items-root
    source, entries = read_folder(folder)
    report = {"added": [], "joined": [], "changed": [], "same": 0}
    items = {i["id"]: i for i in store.items()}
    paths = {f["path"]: i for i in items.values() for f in i["files"]}
    shas = {f["sha256"]: i for i in items.values() for f in i["files"] if f["sha256"]}
    todo = []
    for e in entries:
        there, with_ = paths.get(str(e["path"])), e["with"]
        if there is None and with_ and with_ not in shas:
            raise ValueError(f"{e['file']}: no document on the site has the file it goes with")
        todo.append((e, there, shas.get(with_) if with_ else None))
    for e, there, joins in todo:
        f = {"path": str(e["path"]), "mime": "text/plain", "bytes": e["path"].stat().st_size,
             "sha256": sha256_of(e["path"])}
        item = there or joins
        if there is not None:
            old = next(x for x in there["files"] if x["path"] == f["path"])
            if old["sha256"] == f["sha256"] and there.get("article") == e["article"]:
                report["same"] += 1
                continue
        report["changed" if there else "joined" if joins else "added"].append(e["title"])
        if dry_run:
            continue
        if item is None:
            item_id = store.add_item("document", e["title"], [f], username, date=e["date"],
                                     source=source, people=e["people"])
        else:
            item_id = item["id"]
            store.put_item_file(item_id, f)
        store.set_article(item_id, e["article"])
    return report
