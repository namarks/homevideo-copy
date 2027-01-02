"""What was said in a video and what a photo shows, so the search can find it.

The words come from tools that listen and look (a speech-to-text run over the
videos, a describing model over the photos); the site only keeps and searches
them. A words file is JSON, ``{"items": [...]}`` or one record per line:

    {"item": "scene:<scene id>", "kind": "said",
     "segments": [{"at": 12.5, "text": "blow out the candles"}, ...]}
    {"item": "photo:<faces.db media id>", "kind": "seen",
     "text": "two children and a dog on a beach"}

``python -m homevideo.site import-words --db site.db FILE ...`` puts them in
site.db (``item_words``); a record replaces what was kept for that item and kind.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

KINDS = ("said", "seen")
SNIPPET = 140  # letters of a moment shown with a result
TERMS = 8  # words of a search looked up here
BEGINS = 5  # letters of a word from which ``places`` also finds longer ones that begin with it
SEGMENT = 2000  # letters kept of one stretch of speech or one description


def read_records(path: Path) -> list[dict]:
    """The records of a words file (one JSON document, or JSON Lines)."""
    text = path.read_text()
    try:
        data = json.loads(text)
    except ValueError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(data, dict):
        data = [data] if "item" in data else (data.get("items") or [])  # (a file of one line)
    if not isinstance(data, list):
        raise ValueError(f"{path}: expected a list of records")
    return data


def rows_of(record: dict) -> tuple[str, str, list[tuple[float | None, str]]]:
    """(item, kind, [(at, text)]) of one record, checked."""
    if not isinstance(record, dict):
        raise ValueError("a record is an object")
    item, kind = str(record.get("item") or ""), str(record.get("kind") or "")
    what, _, rest = item.partition(":")
    if what not in ("scene", "photo") or not rest or (what == "photo" and not rest.isdigit()):
        raise ValueError(f"item must be scene:<id> or photo:<id>, not {item!r}")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    segments = record.get("segments")
    if segments is None:
        segments = [{"at": None, "text": record.get("text")}]
    if not isinstance(segments, list):
        raise ValueError("segments is a list")
    rows = []
    for seg in segments:
        if not isinstance(seg, dict):
            raise ValueError("a segment is an object")
        text = " ".join(str(seg.get("text") or "").split())[:SEGMENT]
        at = seg.get("at")
        if at is not None and (isinstance(at, bool) or not isinstance(at, (int, float)) or at < 0):
            raise ValueError("at is seconds into the video")
        if text:
            rows.append((None if at is None else round(float(at), 2), text))
    return item, kind, rows


def import_words(store, records: list[dict], *, known=None, dry_run: bool = False) -> dict:
    """Keep these records. ``known(item)`` says whether the item exists (records
    for anything else are reported, not kept). Returns {"kept", "rows", "unknown",
    "bad"}."""
    report = {"kept": 0, "rows": 0, "unknown": [], "bad": []}
    for n, record in enumerate(records):
        try:
            item, kind, rows = rows_of(record)
        except ValueError as exc:
            report["bad"].append(f"record {n + 1}: {exc}")
            continue
        if known is not None and not known(item):
            report["unknown"].append(item)
            continue
        if not dry_run:
            store.set_item_words(item, kind, rows)
        report["kept"] += 1
        report["rows"] += len(rows)
    return report


def terms_of(asked: list[str]) -> dict[str, str]:
    """{as asked: as looked up} for the words (or quoted phrases) of a search
    worth looking up: lower case, three letters or more, the first few."""
    out: dict[str, str] = {}
    for raw in asked:
        word = " ".join(str(raw).lower().split()).strip(",.;:!?()\"'“”")
        if len(word) >= 3 and raw not in out and len(out) < TERMS:
            out[raw] = word
    return out


# The other forms of a word: "running" also finds "runs" and "ran". The page matches
# titles and descriptions the same way (search.js: keep the two in step).
PAST = {"ran": "run", "swam": "swim", "sang": "sing", "sung": "sing", "rode": "ride",
        "ridden": "ride", "drove": "drive", "threw": "throw", "thrown": "throw",
        "caught": "catch", "ate": "eat", "eaten": "eat", "fell": "fall", "held": "hold",
        "slept": "sleep", "danced": "dance", "blew": "blow", "gave": "give", "took": "take"}
# (Words that only look like a form of another.)
WHOLE = {"evening", "morning", "wedding", "during", "ceiling", "something", "nothing",
         "anything", "everything", "hundred", "sacred", "naked", "wicked"}


def word_forms(term: str) -> list[str]:
    """Every form of a word worth finding with it, itself first; [] for what has
    none (a phrase, a number, a short word)."""
    if not re.fullmatch(r"[a-z]{3,}", term) or term in WHOLE:
        return []

    def verb(b: str) -> list[str]:
        if b.endswith("e"):
            return [b, f"{b}s", f"{b}d", f"{b[:-1]}ing"]
        long = b + b[-1] if re.search(r"[^aeiou][aeiou][bdgklmnprtv]$", b) else b  # run, running
        return [b, f"{b}es" if re.search(r"(?:[sxz]|ch|sh)$", b) else f"{b}s", f"{long}ed", f"{long}ing"]

    cut = (term[:-3] if len(term) > 5 and term.endswith("ing")
           else term[:-2] if len(term) > 4 and term.endswith("ed") else "")
    bases = [PAST.get(term, term)]
    if term not in PAST:
        if cut and re.search(r"[aeiouy]", cut):
            bases = ([cut] if re.search(r"(ss|ll|zz)$", cut) else [cut[:-1]]
                     if re.search(r"(.)\1$", cut) else [cut, f"{cut}e"])
        elif len(term) > 3 and re.search(r"[^s]s$", term):
            bases = [term[:-1]]
    past = [p for p, now in PAST.items() if now in bases]
    return list(dict.fromkeys([term, *(f for b in bases for f in verb(b)), *past]))


def shown(kind: str, text: str, at: int) -> str:
    """What to show of a stretch of speech or a description that holds a word at ``at``.
    A description ends in other words for the same thing, in brackets (homevideo.describe):
    those are for finding it, the sentence is for reading."""
    if kind == "seen" and text.endswith(")") and (cut := text.rfind(" (")) > 0:
        return snippet(text[:cut], at if at < cut else 0)
    return snippet(text, at)


def snippet(text: str, at: int, size: int = SNIPPET) -> str:
    """About ``size`` letters of ``text`` around position ``at``, cut at spaces."""
    if len(text) <= size:
        return text
    start = max(0, at - size // 3)
    end = min(len(text), start + size)
    start = max(0, end - size)
    if start:
        start = text.find(" ", start) + 1 or start
    if end < len(text):
        end = text.rfind(" ", start, end) if text.rfind(" ", start, end) > start else end
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


def search(index: dict[str, list[tuple]], terms: dict[str, str]) -> dict[str, dict[str, dict]]:
    """{term as asked: {item: {"kind", "at", "text"}}}: for each word, the items
    whose words hold it and the first moment that does. A plural also finds the
    singular ("candles" finds "candle") and a verb its other forms ("running" finds
    "ran"), as the page's own search does. What a photo shows is told at length (a
    description with no time), so there a word counts only as a word (``places``): "cat"
    is not in "indicating"."""
    out: dict[str, dict[str, dict]] = {}
    for asked, term in terms.items():
        find, stands = finder(term), places(term)
        hits = {}
        for item, rows in index.items():
            for kind, at, text, low in rows:
                if kind == "seen" and at is None:
                    pos = next(iter(stands(low)), -1)
                    sure = pos >= 0
                else:
                    pos, sure = find(low)
                # (The word itself, over an earlier one it is only a part of: run, brunch.)
                if sure or (pos >= 0 and item not in hits):
                    hits[item] = {"kind": kind, "at": at, "text": shown(kind, text, pos)}
                if sure:
                    break
        out[asked] = hits
    return out


def finder(term: str):
    """A function from a text (lower case) to (where the word is, -1 when nowhere;
    whether it is the word itself or a form of it, not a part of another)."""
    forms = [term] + ([term[:-1]] if len(term) > 3 and term.endswith("s") else [])
    others = word_forms(term)
    whole = re.compile(rf"\b(?:{'|'.join(others)})\b") if others else None

    def find(low: str) -> tuple[int, bool]:
        if whole and (m := whole.search(low)):
            return m.start(), True
        pos = next((p for p in (low.find(f) for f in forms) if p >= 0), -1)
        return pos, pos >= 0 and whole is None
    return find


def places(term: str):
    """A function from a text (lower case) to where the word stands in it: as itself, in
    another of its forms, or at the start of a longer one. Not inside another word: in a
    long text that is nearly always chance."""
    forms = "|".join(map(re.escape, word_forms(term) or [term]))
    longer = rf"|{re.escape(term)}" if len(term) >= BEGINS else ""
    find = re.compile(rf"(?<!\w)(?:(?:{forms})(?!\w){longer})")
    return lambda low: [m.start() for m in find.finditer(low)]


LONGEST = 20.0  # seconds a moment lasts when nothing says where it ends
AROUND = 2.0  # seconds someone may be seen before or after a moment (in its shot) and count as in it


def on_screen(spans: list[tuple], a: float, b: float) -> bool:
    """Whether one of the spans (a still's is a point) is between ``a`` and ``b``."""
    return any(s < b and (e > a or s >= a) for s, e in spans)


def there(seen: tuple, at: float, end: float) -> tuple[list[str], list[str]]:
    """Of the people asked for (``seen``: what ``who`` answers, below), those on screen in
    the shot of the moment from ``at`` to ``end``, and those on screen just then."""
    shots, people = seen
    # (Nobody of the next shot: what is seen or said here is not of them.)
    a, b = next(((s, e) for s, e in shots if s <= at + 0.05 < e), (at - AROUND, end + AROUND))
    shot = [p for p, spans in people.items() if on_screen(spans, a, b)]
    return shot, [p for p in shot if on_screen(people[p], max(a, at - AROUND), min(b, end + AROUND))]


def ending(rows: list[tuple], n: int) -> float:
    """The second where the moment in ``rows[n]`` (of those with a time) is over."""
    kind, at = rows[n][:2]
    return min(rows[n + 1][1] if n + 1 < len(rows) and rows[n + 1][0] == kind else at + LONGEST, at + LONGEST)


LIKE = 0.42  # how near in meaning a moment has to be to a search (for homevideo.site.meaning's model)
TOGETHER = 0.15  # what it counts that everyone asked for is in its shot
ALIKE = 300  # videos found by meaning, at most


def alike(index: dict[str, list[tuple]], near, key, terms: dict[str, str], who) -> dict[str, dict]:
    """The videos where something happens that means about what was asked, the nearest first:
    as ``moments``, each with "like", how well it fits. Only what is seen counts: someone who
    says "run" is seldom running. ``near``: {key(text): how near its meaning is}."""
    finds = [finder(term) for term in terms.values()]
    out = {}
    for item, rows in index.items():
        timed = [r for r in rows if r[1] is not None]
        held = [(n, near[k]) for n, r in enumerate(timed) if r[0] == "seen" and (k := key(r[2])) in near]
        if not held or (seen := who(item)) is None:
            continue
        best = None
        for n, like in held:
            kind, at, text, low = timed[n]
            shot, here = there(seen, at, ending(timed, n))
            like += TOGETHER * len(shot) / max(len(seen[1]), 1)
            if best is None or like > best["like"]:
                best = {"kind": kind, "at": at, "text": shown(kind, text, 0), "like": round(like, 4),
                        "words": sum(find(low)[0] >= 0 for find in finds), "here": here, "shot": shot}
        out[item] = best
    return dict(sorted(out.items(), key=lambda kv: -kv[1]["like"])[:ALIKE])


def moments(index: dict[str, list[tuple]], terms: dict[str, str], who) -> dict[str, dict]:
    """The one moment of each video that fits the whole search best: {item: {"kind",
    "at", "text", "words": how many of the words it holds, "here": the people asked for
    who are on screen then, "shot": ... at some time in the same shot}}. Only moments
    that hold a word; of those with as many, what is seen before what is only said, then
    the one with more of the people, then the first.

    ``who(item)`` answers ([(start, end)] of the video's shots, {name: [(start, end)]
    when each person asked for is on screen}), in seconds, or None: not a video."""
    finds = [finder(term) for term in terms.values()]
    out = {}
    for item, rows in index.items():
        timed = [r for r in rows if r[1] is not None]
        held = []
        for n, (kind, at, text, low) in enumerate(timed):
            found = [(pos, sure) for pos, sure in (f(low) for f in finds) if pos >= 0]
            if found:
                held.append((kind, at, ending(timed, n), text, found))
        if not held or (seen := who(item)) is None:
            continue
        best = None
        for kind, at, end, text, found in held:
            shot, here = there(seen, at, end)
            # (The word itself, over one it is only a part of: run, brunch.)
            rank = (len(found), sum(sure for _, sure in found), kind == "seen", len(shot), len(here))
            if best is None or rank > best[0]:
                best = (rank, {"kind": kind, "at": at, "text": shown(kind, text, found[0][0]),
                               "words": len(found), "here": here, "shot": shot})
        out[item] = best[1]
    return out
