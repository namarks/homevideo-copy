#!/usr/bin/env python3
"""Try searches on the tape videos the way the site's page does them, and score them.

    scripts/try_searches.py OUT --db site.db --faces faces.db --searches FILE
                            [--words seen.jsonl] [--aliases aliases.json] [--top 5]
                            [--meaning http://127.0.0.1:11434]

FILE holds one search a line, as JSON: {"q": "boat on the lake", "right": ["02:3@20", "02:5"]}
("right": the videos that answer it, the second it happens after the @; leave it out to
only see what comes). For each search it prints the first videos with the moment each
opens at, and where the first right one came; at the end how many searches had a right
one first and among the first five, and how many opened within 15 seconds of the moment.

site.db and faces.db are copied first and only the copies are used: with --words a words
file (``import-words``) can be tried before it is in the site. Needs node, which runs the
page's own search code. --meaning: as serve --meaning, its numbers made anew each time.
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import subprocess
import tempfile
from collections import Counter
from pathlib import Path

from homevideo.faces.store import FaceStore
from homevideo.site import words
from homevideo.site.library import Library
from homevideo.site.meaning import NAME, Meaning
from homevideo.site.server import App
from homevideo.site.store import Store

JS = Path(words.__file__).parent / "static" / "js" / "search.js"
NEAR = 15  # seconds: opened close enough to what was asked for

PARSE = """
const {parseQuery, wantsMoments} = await import(process.argv[1]);
const {vocab, asked, meaning} = JSON.parse(require("fs").readFileSync(0, "utf8"));
vocab.often = new Map(Object.entries(vocab.often));
console.log(JSON.stringify(asked.map(q => {
  const parsed = parseQuery(q, vocab), of = kind => parsed.filter(p => p.kind === kind).map(p => p.value);
  const literal = parsed.some(p => p.quoted);
  return {parsed, literal, moments: meaning && !literal ? of("text").length > 0 : wantsMoments(of("text"), of("people"))};
})));
"""
RANK = """
const {matches, nearly, widerOf, ALIKE, DEEP} = await import(process.argv[1]);
const {inOrder, sortFor} = await import(process.argv[1].replace("search.js", "layout.js"));
const sorted = list => inOrder(list, sortFor("", new Set()));  // as the page does by itself
const {scenes, searches} = JSON.parse(require("fs").readFileSync(0, "utf8"));
const pool = scenes.filter(s => !s.blank);
console.log(JSON.stringify(searches.map(({parsed, terms, moments}) => {
  DEEP.clear();
  for (const [t, hits] of Object.entries(terms)) DEEP.set(t, new Map(Object.entries(hits)));
  const f = {}, words = parsed.filter(p => p.kind === "text");
  ALIKE.ids = new Set(Object.keys(moments).filter(id => moments[id].like));
  ALIKE.words = new Set(ALIKE.ids.size ? words.map(w => w.value) : []);
  for (const p of parsed) if (p.kind !== "text") (f[p.kind] ||= new Set()).add(p.value);
  f.wider = widerOf(parsed);
  const all = pool.filter(s => matches(s, f, words.map(w => w.value)));
  const near = nearly(pool, f, words, all.length, new Map(Object.entries(moments)));
  const list = near ? [...near.best.flatMap(sorted), ...sorted(near.rest)] : sorted(all);
  return {ids: list.map(s => s.id), best: near ? near.best.flat().length : null, all: all.length};
})));
"""


def node(code: str, data: dict):
    r = subprocess.run(["node", "--input-type=module", "-e",
                        'import {createRequire} from "module"; const require = createRequire(import.meta.url);' + code,
                        str(JS)], input=json.dumps(data), text=True, capture_output=True)
    if r.returncode:
        raise SystemExit(f"the page's search code failed:\n{r.stderr}")
    return json.loads(r.stdout)


def copy_db(src: Path, dest: Path) -> Path:
    a, b = sqlite3.connect(f"file:{src}?mode=ro", uri=True), sqlite3.connect(dest)
    with a, b:
        a.backup(b)
    a.close()
    b.close()
    return dest


def try_searches(app, searches: list[dict]) -> list[dict]:
    """[{"q", "read": how the page reads it, "found": [(video, second)], "best", "rank":
    place of the first right video, "near": it opens near the moment}]"""
    scenes = app.library_payload()["scenes"]
    vocab = {k: sorted({v for s in scenes for v in s[k]}) for k in ("people", "occasions", "activities")}
    vocab |= {"areas": sorted({s["area"] for s in scenes if s["area"]}), "aliases": app.aliases_out(),
              "often": Counter(p for s in scenes for p in s["people"]), "names": app.name_choices(),
              "tapes": sorted({s["tape"] for s in scenes})}
    for s in scenes:
        s["comments"] = s.get("comments") or []
    parsed = node(PARSE, {"vocab": vocab, "asked": [s["q"] for s in searches], "meaning": app.meaning is not None})
    asks = []
    for parts, together, literal in ((p["parsed"], p["moments"], p["literal"]) for p in parsed):
        text = [p["value"] for p in parts if p["kind"] == "text"]
        who = [p["value"] for p in parts if p["kind"] == "people"]
        asks.append({"parsed": parts, "terms": app.deep_search(text)["terms"],
                     "moments": app.search_moments(text, who, literal)["moments"] if together else {}})
    out = []
    for search, ask, got in zip(searches, asks, node(RANK, {"scenes": scenes, "searches": asks})):
        def opens(sid):
            hit = ask["moments"].get(sid) or next((h[sid] for h in ask["terms"].values() if sid in h), {})
            return hit.get("at"), hit.get("text", "")
        found = [(sid, *opens(sid)) for sid in got["ids"]]
        right = dict((r.split("@") + [None])[:2] for r in search.get("right") or [])
        rank = next((n for n, (sid, *_) in enumerate(found, 1) if sid in right), None)
        near = None
        if rank and right[found[rank - 1][0]] is not None:
            at = found[rank - 1][1]
            near = at is not None and abs(at - float(right[found[rank - 1][0]])) <= NEAR
        out.append({"q": search["q"], "read": [f"{p['kind']}:{p['value']}" for p in ask["parsed"]],
                    "found": found, "best": got["best"], "all": got["all"], "rank": rank, "near": near,
                    "scored": bool(right)})
    return out


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("out", type=Path)
    p.add_argument("--db", type=Path, required=True)
    p.add_argument("--faces", type=Path, required=True)
    p.add_argument("--faces-root", type=Path, help="as serve --faces-root")
    p.add_argument("--media-root", type=Path, help="as serve --media-root")
    p.add_argument("--aliases", type=Path, help="as serve --aliases")
    p.add_argument("--words", type=Path, action="append", default=[])
    p.add_argument("--searches", type=Path, required=True)
    p.add_argument("--meaning", metavar="URL", help="as serve --meaning")
    p.add_argument("--top", type=int, default=5)
    args = p.parse_args()
    searches = [json.loads(line) for line in args.searches.read_text().splitlines() if line.strip()]
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(copy_db(args.db, Path(tmp) / "site.db"))
        faces = FaceStore(copy_db(args.faces, Path(tmp) / "faces.db"))
        for path in args.words:
            words.import_words(store, words.read_records(path))
        library = Library(args.out, media_root=args.media_root)
        library.refresh()
        app = App(library, store, faces=faces, faces_root=args.faces_root,
                  aliases=json.loads(args.aliases.read_text()) if args.aliases else None,
                  meaning=Meaning(Path(tmp) / NAME, args.meaning) if args.meaning else None)
        if app.meaning:
            app.follow_meaning(wait=True)
        results = try_searches(app, searches)
    for r in results:
        print(f"\n{r['q']}   [{', '.join(r['read'])}]   {len(r['found'])} shown, "
              f"{r['all']} hold it all" + (f", {r['best']} best" if r["best"] is not None else "")
              + (f"   first right one: {r['rank'] or 'none'}" if r["scored"] else "")
              + ("" if r["near"] is None else ", at the moment" if r["near"] else ", at another moment"))
        for sid, at, text in r["found"][:args.top]:
            print(f"  {sid}" + (f" at {at:.0f} s: {text}" if at is not None else ""))
    scored = [r for r in results if r["scored"]]
    if scored:
        timed = [r for r in scored if r["near"] is not None]
        print(f"\n{len(scored)} searches: right one first in {sum(r['rank'] == 1 for r in scored)}, among the "
              f"first five in {sum(bool(r['rank']) and r['rank'] <= 5 for r in scored)}; opened at the moment in "
              f"{sum(r['near'] for r in timed)} of {len(timed)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
