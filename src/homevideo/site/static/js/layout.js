// layout.js: how a list of items is laid out: under which headings, in which form.
// Pure (only search.js is needed), so tests load this file with Node.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { MONTHS, itemKind, naturalKey, typeOf } from "./search.js";

// Each kind of thing is shown in the form that suits looking at it. A tape video is
// one of a few hundred and has a title: a card. A photo is one of thousands and says
// it all itself: a tile of its own shape, in rows, with no words under it. A document
// is a page: an upright page. A recipe is its name (and a picture when it has one).
// A stack opened (stacks.js) shows its documents in a way of their own: articles as a list
// of headlines ("rows"), letters one after another ("letters"), other papers large ("papers").
export const FORMS = ["cards", "tiles", "pages", "rows", "letters", "papers", "recipes"];
const FORM_OF = { video: "cards", photo: "tiles", document: "pages", recipe: "recipes" };
export function formOf(s) { return FORM_OF[itemKind(s)] || "cards"; }

/** Did this video come off a tape? A film the family put together (its date is the day
 * it was made) has a folder like a tape's, but its name says nothing to a viewer. */
export const fromTape = s => !!s.tape && s.date_source !== "compilation-created";

const LONG_MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August",
  "September", "October", "November", "December"];
const WEEKDAYS = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"];

const SPARSE = 4;  // a year with fewer things than this shares a heading with its neighbours
const SPARSE_MOST = 12;  // ... until this many are together
const FEW_PHOTOS = 6;  // the same for a month of photos
const FEW_MOST = 24;
const BIG_DAY = 12;  // a day with this many photos is an occasion: a heading of its own

/** A width-to-height for a tile: the photo's own, but no sliver either way. */
export function ratioOf(s) {
  const r = s.w > 0 && s.h > 0 ? s.w / s.h : 4 / 3;
  return Math.round(Math.min(2.4, Math.max(0.56, r)) * 1000) / 1000;
}

/** Which order to show a list in: what was chosen, else the newest first (they are the
 * ones looked for). Videos and papers alone go from the beginning, and so does what
 * tells one story, an album or a trip (``story``). */
export function sortFor(chosen, kinds, story = false) {
  // (Only videos come from tapes: tape order says nothing about a list without them.)
  if (chosen === "old" || chosen === "new" || (chosen === "tape" && (!kinds.size || kinds.has("Videos")))) return chosen;
  return !story && (!kinds.size || kinds.has("Photos")) ? "new" : "old";
}

// (By its clips: a video cut off another one later has a number out of the tape's order.)
export const tapeKey = s => s.tape ? naturalKey(s.tape) + String(s.first_clip).padStart(4, "0") : "~" + s.id;
// (A photo's own time of day keeps the shots of one day in the order they were taken.)
export const dateKey = s => (s.year ? s.taken_at || s.date : "9999") + tapeKey(s);

/** A list in the order asked for (sortFor): what has no date comes last. */
export function inOrder(list, mode) {
  return list.slice().sort((a, b) => {
    if (mode === "tape") return tapeKey(a) < tapeKey(b) ? -1 : 1;
    const ka = dateKey(a), kb = dateKey(b);
    if (mode === "new") {
      if (!a.year !== !b.year) return a.year ? -1 : 1;
      return ka < kb ? 1 : -1;
    }
    return ka < kb ? -1 : 1;
  });
}

/** "25 hours", "1 hour", "28 minutes": how much there is to watch. */
export function hoursOf(sec) {
  const n = sec >= 5400 ? Math.round(sec / 3600) : sec >= 3300 ? 1 : 0;
  if (n) return `${n.toLocaleString("en-US")} hour${n === 1 ? "" : "s"}`;
  const m = Math.max(1, Math.round(sec / 60));
  return `${m} minute${m === 1 ? "" : "s"}`;
}

/** "20 videos", "1,500 photos and 12 videos": what a list holds. */
export function countWords(list) {
  const n = new Map();
  for (const s of list) n.set(typeOf(s), (n.get(typeOf(s)) || 0) + 1);
  const parts = ["video", "photo", "document", "recipe"].filter(k => n.get(k))
    .map(k => `${n.get(k).toLocaleString("en-US")} ${k}${n.get(k) === 1 ? "" : "s"}`);
  return parts.length > 1 ? `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1]}` : parts[0] || "";
}

// Neighbours in a list of groups that hold few things each are put together, so one
// letter from 1921 and one from 1925 don't take a row each. ``may``: whether two may.
function together(groups, few, most, may = () => true) {
  const out = [];
  for (const g of groups) {
    const last = out[out.length - 1];
    if (last && last.few && g.items.length < few && last.items.length + g.items.length <= most && may(last, g)) {
      last.items = last.items.concat(g.items);
      last.to = g.to;
    } else out.push({ ...g, few: g.items.length < few });
  }
  return out;
}

function runs(list, keyOf) {
  const out = [];
  for (const s of list) {
    const key = keyOf(s), last = out[out.length - 1];
    if (last && last.key === key) last.items.push(s); else out.push({ key, from: key, to: key, items: [s] });
  }
  return out;
}

// The towns and the people most of these photos are of: "Carmel · Gilbert, Imogen".
export function whereWho(items, shortName = n => n) {
  const top = (values, most) => {
    const n = new Map();
    for (const v of values) n.set(v, (n.get(v) || 0) + 1);
    const least = items.length > 8 ? 2 : 1;
    return [...n].filter(([, c]) => c >= least).sort((a, b) => b[1] - a[1]).slice(0, most).map(([v]) => v);
  };
  const towns = top(items.filter(s => s.area).map(s => s.area.split(",")[0].trim()), 2);
  const people = top(items.flatMap(s => s.people || []), 3).map(shortName);
  return [towns.join(", "), people.join(", ")].filter(Boolean).join(" · ");
}

// Photos under the months they were taken in: a month with few shares its heading
// with the next one, and a day with many (a wedding, a trip) gets its own.
function photoBlocks(items, oneYear, mode, shortName) {
  const parts = [];
  for (const m of runs(items, s => (s.date || "").slice(0, 7))) {
    const days = runs(m.items, s => (s.date || "").slice(0, 10));
    let cut = false;
    for (const d of days) {
      const big = d.key.length === 10 && d.items.length >= BIG_DAY;
      const last = parts[parts.length - 1];
      if (big) { parts.push({ day: d.key, from: m.key, to: m.key, items: d.items }); cut = true; }
      else if (last && !last.day && last.month === m.key) last.items = last.items.concat(d.items);
      else parts.push({ month: m.key, from: m.key, to: m.key, items: d.items, rest: cut });
    }
  }
  const month = (key, year) => key.length < 7 ? key : `${LONG_MONTHS[+key.slice(5, 7) - 1]}${year ? ` ${key.slice(0, 4)}` : ""}`;
  const short = (key, year) => key.length < 7 ? key : `${MONTHS[+key.slice(5, 7) - 1]}${year ? ` ${key.slice(0, 4)}` : ""}`;
  return together(parts, FEW_PHOTOS, FEW_MOST, (a, b) => !a.day && !b.day).map(p => {
    let label;
    if (p.day) {
      const at = new Date(Date.UTC(+p.day.slice(0, 4), +p.day.slice(5, 7) - 1, +p.day.slice(8, 10)));
      label = `${WEEKDAYS[at.getUTCDay()]}, ${LONG_MONTHS[at.getUTCMonth()]} ${at.getUTCDate()}${oneYear ? "" : `, ${p.day.slice(0, 4)}`}`;
    } else if (p.from !== p.to) {
      const [a, b] = p.from < p.to ? [p.from, p.to] : [p.to, p.from];
      const same = a.slice(0, 4) === b.slice(0, 4);
      label = `${short(a, !oneYear && !same)} – ${short(b, !oneYear)}`;
    } else label = p.rest ? `${mode === "new" ? "Earlier" : "Later"} in ${month(p.from, !oneYear)}` : month(p.from, !oneYear);
    return { form: "tiles", sub: label, note: whereWho(p.items, shortName), items: p.items };
  });
}

/** A sorted list as groups (a heading each) of blocks (one form each):
 * ``[{label, short, items, blocks: [{form, sub, note, items}]}]``. ``mode`` is the
 * order the list is in. Nothing is left out and nothing changes places within a form.
 * ``docs``: the form of documents, in a stack that is open. ``list`` may have stacks in it
 * (`folded`): a group then also has ``links``, [{stack, count}], for what it has in stacks
 * that began under another heading, and ``all``, everything of its time. */
export function layoutOf(list, mode, shortName, docs = "") {
  let groups;
  // (Letters, and the papers of one thing: few, in order, each with its own date.)
  if (list.length && (docs === "letters" || docs === "papers"))
    return [{ label: "", short: "", items: list, all: list, links: [], blocks: [{ form: docs, sub: "", note: "", items: list }] }];
  const undated = s => !s.year;
  if (mode === "tape") {
    groups = runs(list, s => fromTape(s) ? `Tape ${s.tape}` : "").map(g => ({ ...g, label: g.key || "Not from a tape", short: g.key ? g.key.slice(5) : "Other" }));
  } else {
    const dated = list.filter(s => !undated(s)), rest = list.filter(undated);
    const stand = dated.filter(s => !s.mark), years = new Set(stand.map(s => s.year));
    // A few things spread over many years read better by the decade.
    const wide = years.size > 3 && stand.length / years.size < SPARSE;
    groups = wide ? runs(dated, s => s.decade).map(g => ({ ...g, label: g.key }))
      : together(runs(dated, s => s.year), SPARSE, SPARSE_MOST).map(g => {
        const a = Math.min(g.from, g.to), b = Math.max(g.from, g.to);
        return { ...g, oneYear: a === b, label: a === b ? String(a) : `${a} – ${b}` };
      });
    const recipes = rest.filter(s => itemKind(s) === "recipe"), other = rest.filter(s => itemKind(s) !== "recipe");
    if (other.length) groups.push({ label: "Date unknown", short: "No date", items: other });
    if (recipes.length) groups.push({ label: groups.length ? "Recipes" : "", short: "Recipes", items: recipes });
  }
  return groups.map(g => {
    const blocks = [], own = g.items.filter(s => !s.mark), begun = new Set(own.map(s => s.stack)), links = new Map();
    for (const { mark } of g.items) if (mark && !begun.has(mark)) links.set(mark, (links.get(mark) || 0) + 1);
    for (const form of FORMS) {
      const items = own.filter(s => (docs && itemKind(s) === "document" ? docs : formOf(s)) === form);
      if (!items.length) continue;
      if (form === "tiles" && mode !== "tape" && !undated(items[0])) blocks.push(...photoBlocks(items, !!g.oneYear, mode, shortName));
      else blocks.push({ form, sub: "", note: "", items });
    }
    return { label: g.label, short: g.short || g.label.slice(0, 5).trim(), items: own, all: [...new Map(g.items.map(s => [s.key || s.id, s])).values()], links: [...links].map(([stack, count]) => ({ stack, count })), blocks };
  });
}

/** A test for what is of the time a heading names ("1990s", "1993", "1993 – 1995"). */
export function ofTime(label) {
  const [a, b] = label.match(/\d{4}/g) || [], from = +a, to = b ? +b : /s$/.test(label) ? from + 9 : from;
  return s => s.year >= from && s.year <= to;
}
/** Where among ``groups`` something of a time first stands, in whichever order they are (-1: nowhere). */
export const groupAt = (groups, label) => groups.findIndex(g => g.all.some(ofTime(label)));

/** Some finds of a search as one group under a heading, each form in the order they come in. */
export function bestOf(list, label, short) {
  const blocks = FORMS.map(form => ({ form, sub: "", note: "", items: list.filter(s => formOf(s) === form) })).filter(b => b.items.length);
  return [{ label, short, items: list, all: list, links: [], blocks }];
}

/** The people on it that its title doesn't already name (by first name). */
export function notInTitle(people, title) {
  const words = new Set(String(title || "").toLowerCase().replace(/[’']s\b/g, "").split(/[^\p{L}\p{N}-]+/u));
  return people.filter(p => !words.has(String(p).trim().split(/\s+/)[0].toLowerCase()));
}

/** ``n`` places spread evenly over ``count`` stills, first and last included. */
export function spread(count, n) {
  if (count <= n) return [...Array(count).keys()];
  return [...Array(n).keys()].map(i => Math.round(i * (count - 1) / (n - 1)));
}
