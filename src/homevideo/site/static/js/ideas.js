// ideas.js: what a search could be about, from the first letter: people, places, years,
// big days and trips, found in the library itself.
// Pure (only other pure files are needed), so tests load this file with Node.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { itemKind } from "./search.js";
import { countWords } from "./layout.js";
import { outings, spanLabel } from "./moments.js";

const fold = s => String(s || "").toLowerCase().normalize("NFD").replace(/[\u0300-\u036f’']/g, "");
const wordsOf = s => fold(s).split(/[^\p{L}\p{N}]+/u).filter(Boolean);

// Of several things, the one to stand for them: a picture with people in it, a wide one first.
function coverOf(items) {
  const pics = items.filter(x => ["video", "photo"].includes(itemKind(x)));  // (a page of writing says nothing this small)
  return pics.find(x => x.people.length && (itemKind(x) === "video" || x.w > x.h)) || pics.find(x => x.people.length) || pics[0] || null;
}

/** Everything a search could be about: ``[{kind, label, note, pick, n, cover | person}]``.
 * ``people``: ``[{name, n, more: other words for them, cover, born: "b. 1950"}]``. ``pick`` is what choosing it asks for (`FACETS`). */
export function ideasOf(items, people, shortName = n => n) {
  const by = kind => {
    const map = new Map();
    for (const x of items) for (const v of kind(x)) { if (!map.has(v)) map.set(v, []); map.get(v).push(x); }
    return [...map];
  };
  const about = (kind, says, list, pick, labelOf = v => v) => list.map(([v, l]) =>
    ({ kind, label: labelOf(v), note: `${says} · ${countWords(l)}`, pick: { [pick]: [v] }, n: l.length, cover: coverOf(l), words: wordsOf(v) }));
  return [
    ...people.map(p => ({ kind: "person", label: p.name, note: ["Person", p.born].filter(Boolean).join(" · "), pick: { people: [p.name] }, n: p.n, person: p.cover || null, words: wordsOf([p.name, ...(p.more || [])].join(" ")) })),
    ...about("place", "Place", by(x => x.area ? [x.area] : []), "areas"),
    ...about("day", "Big days", by(x => x.occasions || []), "occasions"),
    ...outings(items, shortName).map(t => ({ kind: "trip", label: t.title, note: `${t.from === t.to ? "Big day" : "Trip"} · ${spanLabel(t.from, t.to)}`,
      pick: { days: [`${t.from}..${t.to}`] }, n: t.items.length, cover: coverOf(t.items), words: wordsOf(t.title) })),
    ...about("year", "Year", by(x => x.year ? [String(x.year)] : []), "years"),
  ];
}

const SAME = 3;  // of one kind at most, so a common letter does not bring only names
const RANK = { person: 0, place: 1, day: 2, trip: 3, year: 4 };

/** Those that go on from what is typed: every word typed begins a word of it. When only
 * the last word does ("Ann chr"), those for that word, and ``kept``, what stood before it. */
export function ideasFor(ideas, typed, most = 6) {
  const asked = wordsOf(typed), last = asked[asked.length - 1];
  if (!last) return { list: [], kept: "" };
  const fits = words => ideas.filter(i => words.every(w => i.words.some(x => x.startsWith(w))));
  let list = fits(asked), kept = "";
  if (!list.length && asked.length > 1) { list = fits([last]); kept = typed.trim().replace(/\S+$/, "").trim(); }
  // (What begins with it before what has it further on; then who and what there is most of.)
  const first = i => (i.words[0].startsWith(kept ? last : asked[0]) ? 0 : 1);
  const n = {};
  return { kept, list: list.sort((a, b) => first(a) - first(b) || RANK[a.kind] - RANK[b.kind] || b.n - a.n)
    .filter(i => (n[i.kind] = (n[i.kind] || 0) + 1) <= SAME).slice(0, most) };
}

/** What people often look for, for whoever found nothing: two people, a place, a big day, a trip. */
export function usualIdeas(ideas) {
  const top = (kind, n) => ideas.filter(i => i.kind === kind).sort((a, b) => b.n - a.n).slice(0, n);
  return [...top("person", 2), ...top("place", 1), ...top("day", 1), ...top("trip", 1)];
}
