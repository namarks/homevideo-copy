// chapters.js: someone's videos and photos as the chapters of their life, and
// which few pictures stand for each.
// Pure (it needs no other file), so tests load this file with Node.
// One of the page's files (browser modules, no build step): main.js loads them all.

// The last age of each chapter. After the twenties, one for each ten years.
const AGES = [[0, "Baby"], [4, "Age 1 to 4"], [12, "Age 5 to 12"], [19, "Teens"], [29, "Twenties"], [39, "Thirties"],
  [49, "Forties"], [59, "Fifties"], [69, "Sixties"], [79, "Seventies"], [89, "Eighties"], [99, "Nineties"], [999, "After 100"]];

/** Chapters of ``rows`` (each with a ``year``, null when nobody knows it), oldest
 * first: ``[{title, from, to, rows}]``. By age when the birth year is known (going
 * by the year alone); else by decade, or by year when one decade holds it all.
 * What can't be right (dated before the birth) and what has no date come last. */
export function chaptersOf(rows, born = null) {
  const years = rows.map(r => r.year).filter(Boolean);
  const oneDecade = new Set(years.map(y => Math.floor(y / 10))).size < 2;
  const by = new Map();
  for (const r of rows) {
    const [order, title] = !r.year ? [9999, "No date yet"]
      : born && r.year < born ? [9998, "Dated before their birth"]
        : born ? AGES.find(([last]) => r.year - born <= last)
          : oneDecade ? [r.year, String(r.year)] : [Math.floor(r.year / 10) * 10, `${Math.floor(r.year / 10)}0s`];
    if (!by.has(title)) by.set(title, { order, title, from: null, to: null, rows: [] });
    const c = by.get(title);
    c.rows.push(r);
    if (r.year) { c.from = Math.min(c.from || r.year, r.year); c.to = Math.max(c.to || 0, r.year); }
  }
  return [...by.values()].sort((a, b) => a.order - b.order);
}

/** ``n`` of a chapter's rows, spread over its time: from each stretch the one that
 * shows the person best (``score``). */
export function picksOf(rows, n, score) {
  if (rows.length <= n) return rows;
  const out = [];
  for (let i = 0; i < n; i++) {
    const part = rows.slice(Math.floor(i * rows.length / n), Math.floor((i + 1) * rows.length / n));
    out.push(part.reduce((best, r) => (score(r) > score(best) ? r : best)));
  }
  return out;
}

// A face that can be recognised on a small picture, but doesn't fill it.
const faceScore = area => Math.min(1, area / 0.012) - Math.min(0.6, Math.max(0, area - 0.12) * 4);

/** How well a photo shows ``name``: their face is there, neither tiny nor all there
 * is to see, better with someone than alone, but not in a crowd. */
export function photoScore(p, name) {
  const faces = p.faces || [], f = faces.find(x => x.name === name && x.box);
  const area = f ? (f.box[2] - f.box[0]) * (f.box[3] - f.box[1]) : 0;
  return faceScore(area) + (faces.length > 1 && faces.length <= 5 ? 0.3 : faces.length > 8 ? -0.2 : 0) - (f && f.guess ? 0.4 : 0);
}

/** How well a video shows someone: ``shot`` is where their face is (if it is known),
 * and its title may say their name. */
export function videoScore(s, first, shot) {
  return (shot ? faceScore(shot.area) : 0) + (String(s.title || "").toLowerCase().includes(String(first).toLowerCase()) ? 0.3 : 0);
}

/** The still of a video nearest to ``ms`` (stills: [[seconds, ...], ...]), when one is
 * near enough to show the same moment; else null. */
export function stillNear(frames, ms, within = 2) {
  let best = null, gap = within;
  (frames || []).forEach((f, i) => { const d = Math.abs(f[0] - ms / 1000); if (d <= gap) { gap = d; best = i; } });
  return best;
}

/** Who is with ``name`` most often in ``rows`` (each with ``people``): [[name, times]]. */
export function companyOf(rows, name, most = 6) {
  const n = new Map();
  for (const r of rows) for (const p of new Set(r.people || [])) if (p && p !== name) n.set(p, (n.get(p) || 0) + 1);
  return [...n].filter(([, c]) => c > 1).sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1)).slice(0, most);
}
