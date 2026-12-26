// stacks.js: documents that belong together, as one thing in the library's list by date.
// Pure (no page needed): tests/test_site_stacks.py runs it with Node.
//
// An album that holds only documents is a stack ("Letters from Bruna"); nothing else says
// what one is, and whoever may edit makes one with "Add to a stack" on a document. It
// stands in the list where its documents begin, in place of them, and each later heading (a
// decade, a year) that has some of them says so with a link: ``folded`` works that out,
// layout.js puts it under the headings. Opened, a stack is the library showing that album,
// laid out for what is in it (``kindOf``): articles, letters, or other papers.

import { sceneValues } from "./search.js";

/** Whether an album is a stack (one with nothing in it yet is just an album). */
export const isStack = album => album.items.length > 0 && album.items.every(k => k.startsWith("doc:"));

const LETTER = /\b(letters?|postcards?)\b/i, FORMAL = /\b(recommendation|reference|commendation|appreciation|form letter)\b/i;
/** Whether a document is a letter somebody wrote to somebody, by what it is called. */
export const isLetter = d => !d.article && LETTER.test(d.title || "") && !FORMAL.test(d.title);
/** What most of these are: "articles", "letters" or "papers" (anything else). */
export const kindOf = docs => (docs.every(d => d.article) ? "articles" : docs.filter(isLetter).length * 2 > docs.length ? "letters" : "papers");

/** The stacks among ``albums``: [{title, description, docs, count, from, to, kind}], the
 * oldest papers first. ``docs`` are in the order they were put in. One whose documents are
 * still on their way (or are not for this login) is left out. A second scan is not counted. */
export function stacksOf(albums, items) {
  const again = secondScans(items), by = new Map(items.filter(x => x.kind === "document" && !again.has(x.id)).map(x => [x.key, x]));
  return albums.filter(isStack).map(a => {
    const docs = a.items.map(k => by.get(k)).filter(Boolean);
    return { title: a.title, description: a.description || "", docs, count: docs.length, kind: kindOf(docs), ...yearsOf(docs) };
  }).filter(s => s.count).sort((a, b) => (a.from || 9999) - (b.from || 9999) || a.title.localeCompare(b.title));
}

function yearsOf(docs) {
  const years = docs.map(x => x.year).filter(Boolean);
  return { from: years.length ? Math.min(...years) : null, to: years.length ? Math.max(...years) : null };
}

/** The keys of all that is in a stack. */
export const stackedKeys = albums => new Set(albums.filter(isStack).flatMap(a => a.items));

/** A sorted list of the library's things with the documents of each stack put together:
 * {rows, inside}. ``rows``: a thing as it was; at a stack's first document the row
 * {...it, stack, shown} (``shown``: its documents in this list); for each later one a mark,
 * {...it, mark: stack}, for its heading to count. ``inside``: the ids of what the stacks took.
 * One document alone of a larger stack stands as itself. */
export function folded(list, stacks) {
  const here = new Set(list.map(x => x.key)), of = new Map();
  for (const s of stacks) {
    const shown = s.docs.filter(d => here.has(d.key));
    if (!shown.length || (shown.length === 1 && s.count > 1)) continue;
    for (const d of shown) of.set(d.key, [...(of.get(d.key) || []), { stack: s, shown }]);
  }
  const rows = [], begun = new Set();
  for (const x of list) {
    const mine = of.get(x.key);
    if (!mine) { rows.push(x); continue; }
    for (const { stack, shown } of mine) {
      if (!begun.has(stack)) { begun.add(stack); rows.push({ ...x, stack, shown }); }
      // (One without a date is in its stack; no heading has to say so.)
      else if (x.year) rows.push({ ...x, mark: stack });
    }
  }
  return { rows, inside: new Set(list.filter(x => of.has(x.key)).map(x => x.id)) };
}

/** "12 stories, 1961 to 1964", "8 letters", "5 of 12 stories": how much of a stack is shown. */
export function muchOf(stack, shown = stack.docs) {
  const word = { articles: ["story", "stories"], letters: ["letter", "letters"] }[stack.kind] || ["document", "documents"];
  const n = shown.length, all = stack.count, { from, to } = yearsOf(shown), num = x => x.toLocaleString("en-US");
  const years = !from ? "" : from === to ? String(from) : `${from} to ${to}`;
  return [`${n < all ? `${num(n)} of ` : ""}${num(all)} ${word[+(all !== 1)]}`, years].filter(Boolean).join(", ");
}

/** The topics of a stack's articles, to pick from: [{topic, label, docs, count, from, to, first,
 * series, award}]: a series that won a prize first (named by it), then other series, then
 * what they are about, most first, and at the end what is said to be about nothing.
 * ``first``: the oldest one's headline. (One alone is nothing to choose between: the page offers no choice then.) */
export function topicsOf(docs) {
  const n = new Map(), rank = x => (x.series ? x.award ? 0 : 1 : x.rest ? 3 : 2);
  for (const d of docs) for (const topic of sceneValues(d, "topics")) {
    const a = d.article, t = n.get(topic) || { topic, docs: [], series: a.series === topic, award: "", rest: ![a.subject, a.series].includes(topic) };
    t.docs.push(d);
    if (t.series && a.award) t.award = a.award;
    n.set(topic, t);
  }
  return [...n.values()].sort((a, b) => rank(a) - rank(b) || b.docs.length - a.docs.length || a.topic.localeCompare(b.topic))
    .map(({ topic, docs: list, series, award }) => ({ topic, label: award || topic, docs: list, count: list.length, series, award, ...yearsOf(list),
      first: list.reduce((a, b) => ((b.date || "9999") < (a.date || "9999") ? b : a)).title || "" }));
}

/** How long after one document the next was written: "19 days later", "5 months later"
 * ("" when the days are not known well enough to say). */
export function laterThan(a, b) {
  if (![a, b].every(d => d.date_precision === "day" && d.date && !d.approximate)) return "";
  const days = Math.round((Date.parse(b.date) - Date.parse(a.date)) / 864e5);
  if (!(days > 0)) return days === 0 ? "The same day" : "";
  const [n, word] = days < 60 ? [days, "day"] : days < 700 ? [Math.round(days / 30.4), "month"] : [Math.round(days / 365.25), "year"];
  return `${n} ${word}${n === 1 ? "" : "s"} later`;
}

/** A document's second scans among ``items`` (each says which it is another scan of:
 * ``scan_of``), and which of them wait under it instead of standing in the list too. */
export const scansOf = (items, d) => items.filter(x => x.scan_of === d.mid && x.id !== d.id);
export function secondScans(items) {
  const have = new Set(items.filter(x => x.kind === "document" && !x.scan_of).map(x => x.mid));
  return new Set(items.filter(x => x.scan_of && have.has(x.scan_of)).map(x => x.id));
}
