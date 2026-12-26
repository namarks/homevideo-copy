// deep.js: the search also looks in what was said in videos and what photos show.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { ALIKE, DEEP, wantsMoments } from "./search.js";
import { esc, state } from "./core.js";
import { api } from "./session.js";
import { fmtDur, refresh } from "./library.js";

// ---- the search also listens and looks ---------------------------------------
// Words of the search are looked up in what was said in the videos and what the
// photos show (when the site has that: ``words`` in /api/library). Each word is
// asked once; the grid is drawn again when an answer adds something.
export const deep = { on: false, meaning: false, asked: new Set() };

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
const together = { key: "", moments: new Map(), stale: false, ask: 0 };
export function momentsChanged() { together.stale = true; }

/** {video id: its best moment} for this search (its parsed text parts, and the people it
 * names), empty until the site has answered. */
export function momentsLookup(parts, people) {
  const words = parts.map(p => p.value).filter(t => t.trim().length >= 3).slice(0, 8);
  // (Words in quotes have to be there: nothing is found by what it means then.)
  const literal = parts.some(p => p.quoted);
  const key = deep.on && (deep.meaning && !literal ? words.length : wantsMoments(words, people)) ? JSON.stringify([words, people, literal]) : "";
  if (key === together.key && !together.stale) return together.moments;
  // (The same search again: what it had stays until the new answer is here.)
  if (key !== together.key) keep(new Map(), parts);
  Object.assign(together, { key, stale: false });
  const ask = ++together.ask;
  if (key) {
    const asked = [...words.map(w => `q=${encodeURIComponent(w)}`), ...people.map(p => `with=${encodeURIComponent(p)}`),
      ...(literal ? ["literal=1"] : [])];
    api(`/api/moments?${asked.join("&")}`).then(r => {
      if (together.ask !== ask) return;  // the search has moved on
      const had = JSON.stringify([...together.moments]);
      keep(new Map(Object.entries(r.moments || {})), parts);
      if (JSON.stringify([...together.moments]) !== had) refresh(false);
    }).catch(() => { if (together.ask === ask) together.stale = true; });
  }
  return together.moments;
}

function keep(moments, parts) {
  together.moments = moments;
  ALIKE.ids = new Set([...moments].filter(([, m]) => m.like).map(([id]) => id));
  ALIKE.words = new Set(ALIKE.ids.size ? parts.map(p => p.value) : []);
}

/** Where this item answers the search by what was said or is shown, if it does. */
export function deepHit(s) {
  const moment = together.moments.get(s.id);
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
  return hit.at != null ? `<div class="deep" title="What happens in the video">${esc(hit.text)}${at}</div>`
    : `<div class="deep" title="What the picture shows">In the picture: ${esc(hit.text)}</div>`;
}
