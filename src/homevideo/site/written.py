"""Finding a document by its own words: the typed text of letters, articles and other
papers, as the one record keeps it (homevideo.site.understanding, the ``text`` reader).

A long text holds nearly every common word somewhere, so holding them all is not enough:
the words of the search have to stand close together, apart from those that what is
written about the document (its title, its notes, who is in it) already has.
"""

from __future__ import annotations

import re
import sqlite3

from . import understanding
from .words import finder, snippet, word_forms

CLOSE = 600  # letters between the first and the last word of a search, at most
BEGINS = 5  # letters of a word from which it also finds longer ones that begin with it


class Texts:
    """The documents' texts in the record beside ``site_db``, read again after a ``gather``."""

    def __init__(self, site_db) -> None:
        self.path = understanding.beside(site_db)
        self._kept: tuple[float | None, dict] = (None, {})

    def all(self) -> dict[str, tuple[str, list[tuple]]]:
        """{item: (the mark of the files it was read from, [(page, text, in lower case)])}."""
        if not self.path.is_file():
            return {}
        try:
            with understanding.connect(self.path) as db:
                at = db.execute("SELECT MAX(at) FROM gathered").fetchone()[0]
                if at is None or at == self._kept[0]:
                    return self._kept[1]
                out: dict[str, tuple[str, list[tuple]]] = {}
                for r in db.execute("SELECT item, mark, page, value FROM reading JOIN finding ON reading.id = reading"
                                    " WHERE reader = 'text' AND kind = 'text' ORDER BY reading, n"):
                    text = " ".join(r["value"].split())
                    out.setdefault(r["item"], (r["mark"], []))[1].append((r["page"], text, text.lower()))
        except sqlite3.Error:  # (being made, or not one: what there was stays)
            return self._kept[1]
        self._kept = (at, out)
        return out

    def of(self, docs) -> dict[str, list[tuple]]:
        """{item: [(page, text, in lower case)]} of these documents. One whose files are
        others now waits for the next ``gather``: its old words are not shown."""
        kept = self.all()
        return {d["key"]: kept[d["key"]][1] for d in docs
                if d["key"] in kept and kept[d["key"]][0] == understanding.text_mark(d["files"])}


def places(term: str):
    """A function from a text (lower case) to where the word stands in it: as itself, in
    another of its forms, or at the start of a longer one. Not inside another word: in a
    long text that is nearly always chance."""
    forms = "|".join(map(re.escape, word_forms(term) or [term]))
    longer = rf"|{re.escape(term)}" if len(term) >= BEGINS else ""
    find = re.compile(rf"(?<!\w)(?:(?:{forms})(?!\w){longer})")
    return lambda low: [m.start() for m in find.finditer(low)]


def closest(found: list[list[int]]) -> tuple[int, int]:
    """The shortest stretch with a place of every word (each has one): (first, last)."""
    spots = sorted((at, n) for n, spots in enumerate(found) for at in spots)
    last: dict[int, int] = {}
    best = None
    for at, n in spots:
        last[n] = at
        if len(last) == len(found):
            first = min(last.values())
            if best is None or at - first < best[1] - best[0]:
                best = (first, at)
    return best


def written(texts: dict[str, list[tuple]], terms: dict[str, str], about) -> dict[str, dict]:
    """{item: {"kind": "written", "at": None, "page", "text"}}: the documents whose text
    holds the search, and where. ``about(item)``: what is written about it, in lower case.
    A word found there need not be in the text as well, but one at least has to be."""
    finds = [(places(term), finder(term)) for term in terms.values()]
    out = {}
    for item, pages in texts.items():
        need = best = None
        for page, text, low in pages:
            found = [find(low) for find, _ in finds]
            if not any(found):
                continue
            if need is None:
                said = about(item)
                need = [n for n, (_, held) in enumerate(finds) if held(said)[0] < 0]
            if not all(found[n] for n in need):
                continue
            near = closest([found[n] for n in need] if need else [min(filter(None, found))[:1]])
            # (The most words of it on one page, then the closest together, then the first.)
            rank = (sum(map(bool, found)), near[0] - near[1])
            if near[1] - near[0] <= CLOSE and (best is None or rank > best[0]):
                best = (rank, {"kind": "written", "at": None, "page": page, "text": snippet(text, near[0])})
        if best:
            out[item] = best[1]
    return out


def facts(row: dict) -> str:
    """What is written about a document (a row of ``App.item_row``), as the page's own
    search reads it (``haystack`` in static/js/search.js)."""
    a = row.get("article") or {}
    return " \n ".join(str(x) for x in (row["title"], row.get("source"), row.get("notes"), *row["people"],
                                        a.get("deck"), a.get("summary"), a.get("paper")) if x).lower()
