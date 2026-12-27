// moments.js: what Home leads with, found in the library itself: this day in past
// years, trips and big days, a picture for each decade.
// Pure (only search.js is needed), so tests load this file with Node.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { MONTHS, itemKind } from "./search.js";

const dayNo = d => Math.round(Date.parse(`${d.slice(0, 10)}T00:00:00Z`) / 864e5);
const dated = x => /^\d{4}-\d{2}-\d{2}/.test(String(x.date || "")) && !x.approximate;
const wide = x => itemKind(x) === "video" || x.w > x.h;

/** "Jul 30 – Aug 2, 2019" for two days ("Jul 20, 2019" when they are one). */
export function spanLabel(a, b) {
  const day = d => `${MONTHS[+d.slice(5, 7) - 1]} ${+d.slice(8, 10)}`, y = d => d.slice(0, 4);
  if (a === b) return `${day(a)}, ${y(a)}`;
  if (y(a) !== y(b)) return `${day(a)}, ${y(a)} – ${day(b)}, ${y(b)}`;
  return a.slice(0, 7) === b.slice(0, 7) ? `${day(a)} – ${+b.slice(8, 10)}, ${y(a)}` : `${day(a)} – ${day(b)}, ${y(a)}`;
}

/** "Ann", "Ann and Bo", "Ann, Bo and Cy". */
export function listOf(words) {
  return words.length < 2 ? words[0] || "" : `${words.slice(0, -1).join(", ")} and ${words[words.length - 1]}`;
}

/** Of what happened on this day (``onThisDay``'s list), the few to lead with, from
 * different years while there are: a family video first, then pictures with people.
 * (``upright``: for a phone, whose large picture is higher than it is wide.) */
export function leadsOf(list, most = 3, upright = false) {
  const worth = x => (itemKind(x) === "video" ? 8 : 0) + (x.people.length ? 4 : 0) + (x.caption || x.title ? 2 : 0) + (wide(x) !== upright ? 1 : 0);
  const left = list.filter(x => itemKind(x) === "video" || itemKind(x) === "photo")
    .map((x, i) => [x, worth(x), i]).sort((a, b) => b[1] - a[1] || a[2] - b[2]).map(([x]) => x);
  const out = [], years = new Set();
  for (const again of [false, true]) for (const x of left) {
    if (out.length >= most) break;
    if (out.includes(x) || (!again && years.has(x.year))) continue;
    out.push(x); years.add(x.year);
  }
  return out;
}

/** What Home opens on when nothing is from this time of year: a dated picture with people
 * in it, another one each day (``turn``). */
export function memoryOf(all, turn) {
  const list = all.filter(x => x.year && (itemKind(x) === "video" || itemKind(x) === "photo"));
  const best = [x => x.people.length && wide(x), x => x.people.length, () => true].map(f => list.filter(f)).find(l => l.length);
  return best ? best[(turn * 7919) % best.length] : null;
}

// Which regions ("Maine" of "Lakeside, Maine") were home in a year: the one with
// photos on the most days, and any other with nearly as many (a year of moving).
function homesOf(days) {
  const n = new Map();  // year -> region -> days
  for (const d of days) if (d.region) {
    const y = d.date.slice(0, 4), m = n.get(y) || new Map();
    m.set(d.region, (m.get(d.region) || 0) + 1);
    n.set(y, m);
  }
  const homes = new Map();
  for (const [y, m] of n) {
    const top = Math.max(...m.values());
    homes.set(y, new Set([...m].filter(([, c]) => c >= top * 0.4).map(([r]) => r)));
  }
  return homes;
}

const most = (values, n) => {
  const count = new Map();
  for (const v of values) if (v) count.set(v, (count.get(v) || 0) + 1);
  return [...count].sort((a, b) => b[1] - a[1]).slice(0, n);
};

const regionOf = x => x.area ? x.area.split(",").slice(1).join(",").trim() : "";

const TRIP_LEAST = 15, TRIP_GAP = 4, DAY_LEAST = 30;

/** Trips and big days among the photos, newest first: ``[{from, to, title, items}]``.
 * A trip is days away from where that year's photos were mostly taken; a big day is
 * one day at home with many photos. Both need a place or a name to be called by. */
export function outings(photos, shortName = n => n) {
  const byDay = new Map();
  for (const x of photos) if (itemKind(x) === "photo" && dated(x)) {
    const d = x.date.slice(0, 10);
    if (!byDay.has(d)) byDay.set(d, []);
    byDay.get(d).push(x);
  }
  const days = [...byDay].sort((a, b) => a[0] < b[0] ? -1 : 1).map(([date, items]) => {
    const top = most(items.map(regionOf), 1)[0];
    return { date, items, region: top ? top[0] : "" };
  });
  const homes = homesOf(days), out = [];
  const isHome = d => !!d.region && homes.get(d.date.slice(0, 4)).has(d.region);
  let trip = null, loose = [];
  const close = () => {
    if (trip && trip.items.length >= TRIP_LEAST) out.push(named(trip)); else if (trip) for (const d of trip.days) big(d);
    trip = null; for (const d of loose) big(d); loose = [];
  };
  const named = t => {
    // (Where most of the pictures are: a stop on the way isn't part of its name.)
    const placed = t.items.filter(x => x.area), towns = most(placed.map(x => x.area), 1)[0];
    const regions = most(placed.map(regionOf), 3).filter(([, n], i) => !i || n >= placed.length * 0.15);
    // (One town for most of it: that is its name. Else the state or country, or several.)
    const oneTown = regions.length === 1 && towns[1] >= placed.length * 0.6;
    return { from: t.days[0].date, to: t.days[t.days.length - 1].date, items: t.items,
      title: oneTown ? towns[0].split(",")[0] : listOf(regions.map(([r]) => r)) };
  };
  const big = d => {
    if (d.items.length < DAY_LEAST) return;
    const who = most(d.items.flatMap(x => x.people || []), 3).filter(([, n]) => n > 1).map(([p]) => shortName(p));
    const town = most(d.items.map(x => x.area), 1)[0];
    if (who.length || town) out.push({ from: d.date, to: d.date, items: d.items, title: who.length ? `With ${listOf(who)}` : town[0].split(",")[0] });
  };
  for (const d of days) {
    const last = trip && trip.days[trip.days.length - 1];
    if (last && dayNo(d.date) - dayNo(last.date) > TRIP_GAP) close();
    if (isHome(d)) { close(); big(d); }
    else if (!d.region) { if (trip) loose.push(d); else big(d); }
    else {
      if (!trip) trip = { days: [], items: [] };
      // (Days between two of the trip with no place on them are part of it.)
      for (const x of [...loose, d]) { trip.days.push(x); trip.items = trip.items.concat(x.items); }
      loose = [];
    }
  }
  close();
  return out.sort((a, b) => a.from < b.from ? 1 : -1);
}

/** Three pictures to stand for many, spread over the whole time: with people first,
 * and people together in the large one. */
export function coversOf(items) {
  const good = items.filter(x => x.people.length && !x.clip), from = good.length >= 3 ? good : items;
  const together = from.filter(x => x.people.length > 1), at = (list, part) => list[Math.floor(list.length * part)];
  return [...new Set([at(together.length ? together : from, 0.5), at(from, 0.15), at(from, 0.85), ...from])].slice(0, 3);
}

/** The decades with something to look at: ``[{decade, count, cover}]``, oldest first.
 * ``turn`` (the day, say) picks another cover each time. */
export function decadesOf(all, turn = 0) {
  const by = new Map();
  for (const x of all) if (x.decade) {
    if (!by.has(x.decade)) by.set(x.decade, []);
    by.get(x.decade).push(x);
  }
  const out = [];
  for (const [decade, items] of [...by].sort((a, b) => a[0] < b[0] ? -1 : 1)) {
    const seen = items.filter(x => itemKind(x) === "video" || (itemKind(x) === "photo" && !x.clip));
    if (seen.length < 3) continue;
    const best = [1, 0].map(n => seen.filter(x => x.people.length > n && wide(x))), from = best.find(l => l.length) || seen;
    out.push({ decade, count: items.length, cover: from[(turn * 7) % from.length] });
  }
  return out;
}

/** What else is from the same day as ``s``: videos first, each kind as it was filmed. */
export function sameDayOf(s, all) {
  if (!dated(s) || (s.date_precision && s.date_precision !== "day")) return [];
  const day = s.date.slice(0, 10), kind = x => (itemKind(x) === "video" ? 0 : 1);
  return all.filter(x => x.id !== s.id && dated(x) && (!x.date_precision || x.date_precision === "day")
    && x.date.slice(0, 10) === day && ["video", "photo"].includes(itemKind(x)))
    .sort((a, b) => kind(a) - kind(b) || String(a.taken_at || "").localeCompare(String(b.taken_at || "")));
}

/** The photos of the day ``p`` was taken, ``p`` among them, out of ``items``: in the
 * order of ``list`` (what Next goes through) when that has them all, else as they
 * were taken. Empty when it is the only one, or its day isn't known. */
export function dayOf(p, list, items, keyOf) {
  const key = keyOf(p), me = items.find(x => keyOf(x) === key);
  if (!me) return [];
  const rest = sameDayOf(me, items).filter(x => itemKind(x) === "photo");
  if (!rest.length) return [];
  const day = sameDayOf({ ...me, id: null }, [...rest, me]);
  const at = new Map(list.map((x, i) => [keyOf(x), i]));
  return day.every(x => at.has(keyOf(x))) ? day.sort((a, b) => at.get(keyOf(a)) - at.get(keyOf(b))) : day;
}

/** Which ``n`` of ``count`` to show around the ``i``-th: [from, to). */
export function around(count, i, n) {
  const from = Math.max(0, Math.min(count - n, i - Math.floor(n / 2)));
  return [from, Math.min(count, from + n)];
}

/** The videos just before and after ``s`` on its tape, up to ``each`` a side, in
 * the tape's order: mostly the same weeks, whatever is known of their dates. */
export function tapeAround(s, all, each = 3) {
  const tape = all.filter(x => s.tape && x.tape === s.tape && (!x.blank || x.id === s.id)).sort((a, b) => a.first_clip - b.first_clip);
  const i = tape.findIndex(x => x.id === s.id);
  return i < 0 ? [] : [...tape.slice(Math.max(0, i - each), i), ...tape.slice(i + 1, i + 1 + each)];
}

/** The same occasion in other years: ``[{occasion, list}]``, one video a year, oldest
 * first. With someone who is in ``s`` when there are any (whose birthday it is matters). */
export function otherYearsOf(s, all, peopleOf = x => x.people) {
  const here = new Set(peopleOf(s)), shared = x => peopleOf(x).filter(p => here.has(p)).length;
  return (s.occasions || []).map(occasion => {
    const others = all.filter(x => itemKind(x) === "video" && !x.blank && x.year && x.year !== s.year && (x.occasions || []).includes(occasion));
    const known = others.filter(shared), best = new Map();
    for (const x of known.length ? known : others) if (!best.has(x.year) || shared(x) > shared(best.get(x.year))) best.set(x.year, x);
    return { occasion, list: [...best.values()].sort((a, b) => a.year - b.year) };
  }).filter(o => o.list.length);
}

/** How old someone born on ``born`` was on ``when`` (each "1950", "1950-03" or
 * "1950-03-10"), or null when that isn't certain. */
export function ageOn(born, when) {
  const least = d => (d + "-01-01").slice(0, 10), last = d => (d.length > 7 ? d : d.length > 4 ? d + "-31" : d + "-12-31");
  const years = (a, b) => +b.slice(0, 4) - +a.slice(0, 4) - (b.slice(5) < a.slice(5) ? 1 : 0);
  if (!/^\d{4}/.test(born || "") || !/^\d{4}/.test(when || "")) return null;
  const low = years(last(born), least(when)), high = years(least(born), last(when));
  return low === high && low >= 0 ? low : null;
}
