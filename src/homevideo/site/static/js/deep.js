// deep.js: the search also looks in what was said in videos and what photos show.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { ALIKE, DEEP, LOOKS, WRITTEN, wantsMoments } from "./search.js";
import { esc, state } from "./core.js";
import { api } from "./session.js";
import { fmtDur, refresh } from "./library.js";

// ---- the search also listens and looks ---------------------------------------
// Words of the search are looked up in what was said in the videos and what the
// photos show (when the site has that: ``words`` in /api/library). Each word is
// asked once; the grid is drawn again when an answer adds something.
export const deep = { on: false, meaning: false, texts: false, looks: false, asked: new Set() };

export function deepLookup(text) {
  if (!deep.on) return;
  // (At most 8 words an ask, as the site answers; the rest at the next drawing.)
  const need = text.filter(t => t.trim().length >= 3 && !deep.asked.has(t)).slice(0, 8);
  if (!need.length) return;
  for (const t of need) deep.asked.add(t);
  api(`/api/search?${need.map(t => `q=${encodeURIComponent(t)}`).join("&")}`).then(r => {
    let any = false;
    for (const t of need) {
      const hits = Object.entries((r.terms || {})[t] || {});
      DEEP.set(t, new Map(hits));
      any = any || hits.length > 0;
    }
    // (Drawn again for what was found, and to ask for the words still waiting.)
    if (any || text.some(t => t.trim().length >= 3 && !deep.asked.has(t))) refresh(false);
  }).catch(() => { for (const t of need) deep.asked.delete(t); });  // asked again next time
}

// The moment of each video where the search comes together: its words, with the people it
// names on screen. Asked for the search as a whole, the newest one only, and again once
// the videos changed (a face named otherwise can make it another moment).
// With it come the documents whose typed text holds the search, and the photos that look
// like it (WRITTEN, LOOKS, search.js).
const together = { key: "", moments: new Map(), stale: false, ask: 0 };
export function momentsChanged() { together.stale = true; }

/** {video id: its best moment} for this search (its parsed text parts, and the people it
 * names), empty until the site has answered. ``look``: what of it a picture could show (lookOf). */
export function momentsLookup(parts, people, look = "") {
  const words = parts.map(p => p.value).filter(t => t.trim().length >= 3).slice(0, 8);
  // (Words in quotes have to be there: nothing is found by what it means then.)
  const literal = parts.some(p => p.quoted);
  const videos = deep.on && (deep.meaning && !literal ? words.length > 0 : wantsMoments(words, people));
  if (!deep.looks) look = "";
  const key = videos || look || (deep.texts && words.length) ? JSON.stringify([words, people, literal, look]) : "";
  if (key === together.key && !together.stale) return together.moments;
  // (The same search again: what it had stays until the new answer is here.)
  if (key !== together.key) keep({}, parts, words);
  Object.assign(together, { key, stale: false });
  const ask = ++together.ask;
  if (key) {
    const asked = [...words.map(w => `q=${encodeURIComponent(w)}`), ...people.map(p => `with=${encodeURIComponent(p)}`),
      ...(literal ? ["literal=1"] : []), ...(look ? [`look=${encodeURIComponent(look)}`] : [])];
    api(`/api/moments?${asked.join("&")}`).then(r => {
      if (together.ask !== ask) return;  // the search has moved on
      const had = found();
      keep({ moments: videos ? r.moments : {}, written: r.written, looks: r.looks }, parts, words);
      if (found() !== had) refresh(false);
    }).catch(() => { if (together.ask === ask) together.stale = true; });
  }
  return together.moments;
}

const found = () => JSON.stringify([[...together.moments], [...WRITTEN.items], [...LOOKS.ids]]);
function keep({ moments: of, written, looks }, parts, asked) {
  const moments = together.moments = new Map(Object.entries(of || {}));
  WRITTEN.items = new Map(Object.entries(written || {}));
  LOOKS.ids = new Map((looks || []).map((id, n) => [id, n]));
  LOOKS.words = new Set(parts.map(p => p.value));
  for (const kind of ["occasions", "activities"]) LOOKS.typed[kind] = new Set(state.parsed.filter(p => p.kind === kind).map(p => p.value));
  // (Only the words that were asked for: a short one, or a ninth, still has to be found.)
  WRITTEN.words = new Set(WRITTEN.items.size ? asked : []);
  ALIKE.ids = new Set([...moments].filter(([, m]) => m.like).map(([id]) => id));
  ALIKE.words = new Set(ALIKE.ids.size ? parts.map(p => p.value) : []);
}

/** Where this item answers the search by what was said or is shown, if it does. */
export function deepHit(s) {
  const moment = together.moments.get(s.id) || WRITTEN.items.get(s.id);
  if (moment) return moment;
  for (const p of state.parsed) {
    if (p.kind !== "text") continue;
    const found = DEEP.get(p.value), hit = found && found.get(s.id);
    if (hit) return hit;
  }
  return null;
}

export function deepLine(hit) {
  if (!hit) return "";
  const at = hit.at != null ? ` <small>at ${fmtDur(hit.at)}</small>` : "";
  if (hit.kind === "said") return `<div class="deep" title="Said in the video">“${esc(hit.text)}”${at}</div>`;
  if (hit.kind === "written") return `<div class="deep" title="Written in it">“${esc(hit.text)}”</div>`;
  return hit.at != null ? `<div class="deep" title="What happens in the video">${esc(hit.text)}${at}</div>`
    : `<div class="deep" title="What the picture shows">In the picture: ${esc(hit.text)}</div>`;
}
