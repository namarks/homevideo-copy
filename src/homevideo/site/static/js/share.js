// share.js: picking many things in the library and saying who can see them (admins).
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// "Pick to share" makes a tap on a picture pick it instead of opening it. What is picked
// stays picked while the search and the filters change, so it can be gathered from
// several of them; the bar at the bottom says how much it is, and asks before it shares.

import { SHARING, keyOf, itemKind } from "./search.js";
import { keeperToo, manySee, mayShare } from "./owners.js";
import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { countWords } from "./layout.js";
import { refresh, renderGrid } from "./library.js";
import { ph, putRules } from "./photos.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// picked: item key -> the item. ask: what the bar is asking about ({level, logins}), or
// null; done: what was shared last ({words, undo}); from: the last one tapped (for Shift).
const sh = { on: false, picked: new Map(), ask: null, done: null, error: "", busy: false, from: null };

/** Whether an admin is picking what to share. */
export const picking = () => sh.on;

export function startPicking() { sh.on = true; sh.done = null; sh.error = ""; if (state.inside.size) renderGrid(); show(); }  // (each document is there to tap, not the stacks)
function stopPicking() {
  Object.assign(sh, { on: false, ask: null, done: null, error: "", from: null });
  sh.picked.clear();
  if (state.results.length) renderGrid();  // (in stacks again)
  show();
}

function show() {
  document.body.classList.toggle("picking", sh.on);
  $("#share-pick").classList.toggle("on", sh.on);
  $("#share-pick").setAttribute("aria-pressed", String(sh.on));
  paintPicks(document.querySelectorAll("#grid .card"));
  renderShareBar();
}

const cardKey = el => el.dataset.open ? `scene:${el.dataset.open}` : el.dataset.openItem;

/** Mark which of these cards of the grid are picked. */
export function paintPicks(cards) {
  if (!state.user || !state.user.is_admin) return;
  for (const el of cards) {
    const on = sh.picked.has(cardKey(el));
    el.classList.toggle("picked", on);
    if (sh.on) el.setAttribute("aria-current", String(on)); else el.removeAttribute("aria-current");
  }
}

/** "this photo", "these 3 photos and 1 document". */
const these = list => list.length === 1 ? countWords(list).replace(/^1 /, "this ") : `these ${countWords(list)}`;

export function renderShareBar() {
  const bar = $("#sharebar");
  bar.hidden = !sh.on;
  if (!sh.on) { bar.innerHTML = ""; return; }
  const list = [...sh.picked.values()], what = countWords(list), a = sh.ask;
  const close = `<button type="button" class="link" data-sh="stop">Done</button>`;
  if (a && a.choosing) {
    bar.innerHTML = `<b>Who can see ${esc(these(list))}, besides you?</b>
      <span class="sh-who">${SHARING.logins.map(u => `<label class="check"><input type="checkbox" value="${esc(u.username)}"${a.logins.includes(u.username) ? " checked" : ""}> ${esc(u.display_name)}</label>`).join("")}</span>
      <span class="sh-do"><button type="button" class="primary" data-sh="chosen"${a.logins.length ? "" : " disabled"}>Next</button><button type="button" class="pillbtn" data-sh="back">Back</button></span>`;
    return;
  }
  if (a) {
    // (What this login added itself goes by its own choice alone, not by that switch.)
    const photos = !SHARING.photos && a.level !== "private" && list.filter(s => itemKind(s) === "photo" && !s.owner);
    bar.innerHTML = `<b>${esc(manySee(a, list))} will be able to see ${esc(these(list))}.</b>
      ${photos && photos.length ? `<span class="muted small">${photos.length < list.length ? `${esc(countWords(photos))} of these stay${photos.length === 1 ? "s" : ""}` : "Photos and phone videos stay"} hidden from the others until you turn them on under Manage, Sharing.</span>` : ""}
      <span class="sh-do"><button type="button" class="primary" data-sh="yes"${sh.busy ? ` disabled aria-busy="true"` : ""}>${sh.busy ? "Saving…" : a.level === "private" ? keeperToo(a, list) ? "Yes, make private" : "Yes, only me" : "Yes, share"}</button><button type="button" class="pillbtn" data-sh="back"${sh.busy ? " disabled" : ""}>Back</button></span>
      ${sh.error ? `<span class="login-error" role="alert">${esc(sh.error)}</span>` : ""}`;
    return;
  }
  const shown = state.results.filter(s => mayShare(s, true)).length, left = state.results.some(s => mayShare(s, true) && !sh.picked.has(keyOf(s)));
  const here = new Set(state.results.map(keyOf)), away = [...sh.picked.keys()].filter(k => !here.has(k)).length;
  bar.innerHTML = `<b aria-live="polite">${list.length ? `${esc(what)} picked` : sh.done ? esc(sh.done.words) : "Tap what you want to share"}</b>
    ${!list.length && sh.done && sh.done.undo ? `<button type="button" class="pillbtn" data-sh="undo"${sh.busy ? " disabled" : ""}>Undo</button>` : ""}
    ${away ? `<span class="muted small">${away.toLocaleString()} of them not in what is shown now</span>` : ""}
    ${sh.error ? `<span class="login-error" role="alert">${esc(sh.error)}</span>` : ""}
    <span class="sh-links">${shown && left ? `<button type="button" class="link" data-sh="all">Pick all ${shown.toLocaleString()} shown</button>` : ""}${list.length ? `<button type="button" class="link" data-sh="none">Clear</button>` : ""}${close}</span>
    ${list.length ? `<span class="sh-do"><span class="muted">Who can see them?</span>
      <button type="button" class="pillbtn" data-sh="family">Everyone</button>
      ${SHARING.logins.length ? `<button type="button" class="pillbtn" data-sh="logins">Chosen people…</button>` : ""}
      <button type="button" class="pillbtn" data-sh="private">${keeperToo({ level: "private", logins: [] }, list) ? "Private" : "Only me"}</button></span>` : ""}`;
}

function pick(el, through) {
  const key = cardKey(el);
  const cards = [...document.querySelectorAll("#grid .card")], a = cards.indexOf(el);
  const b = through && sh.from ? cards.findIndex(c => cardKey(c) === sh.from) : -1;
  const on = b >= 0 || !sh.picked.has(key);
  const byKey = new Map(state.results.map(s => [keyOf(s), s]));
  // (With Shift, everything from the last one tapped to this one.)
  for (const c of b < 0 ? [el] : cards.slice(Math.min(a, b), Math.max(a, b) + 1)) {
    const k = cardKey(c), s = byKey.get(k);
    if (!on) sh.picked.delete(k); else if (s && mayShare(s, true)) sh.picked.set(k, s);
  }
  sh.from = key; sh.done = null; sh.ask = null; sh.error = "";
  paintPicks(cards);
  renderShareBar();
}

/** New rules are in: the grid again, where it was. */
function redraw() {
  const shown = state.shown, y = window.scrollY;
  ph.logins = null;
  refresh(false);
  if (shown > state.shown) { state.shown = shown; renderGrid(); }
  window.scrollTo(0, y);
}

async function send(body, then) {
  if (sh.busy) return;
  sh.busy = true; sh.error = "";
  renderShareBar();
  try {
    const r = await api("/api/visibility", { method: "POST", body });
    putRules(r.rules);
    then(r);
    sh.busy = false;
    redraw();
  } catch (e) { sh.error = e.message; sh.busy = false; renderShareBar(); }
}

function share() {
  const a = sh.ask, list = [...sh.picked.values()], words = `${manySee(a, list)} can see ${these(list)} now.`;
  return send({ items: [...sh.picked.keys()], level: a.level, logins: a.logins }, r => {
    sh.done = { words, undo: r.undo };
    sh.ask = null; sh.from = null;
    sh.picked.clear();
  });
}

const undo = () => send({ undo: sh.done.undo }, r => {
  const n = Object.keys(r.rules).length;
  sh.done = { words: n ? "Undone: who can see them is as it was before." : "Nothing to undo: it was changed again since.", undo: null };
});

setup.push(() => {
  $("#share-pick").addEventListener("click", () => { if (sh.on) stopPicking(); else startPicking(); });
  // Before the grid's own handlers: a tap picks, and opens nothing.
  $("#grid").addEventListener("click", ev => {
    const el = sh.on && ev.target.closest(".card");
    if (!el) return;
    ev.preventDefault(); ev.stopPropagation();
    if (!sh.busy) pick(el, ev.shiftKey);
  }, true);
  $("#sharebar").addEventListener("change", ev => {
    if (!sh.ask) return;
    sh.ask.logins = [...$("#sharebar").querySelectorAll(".sh-who input:checked")].map(i => i.value);
    $('#sharebar [data-sh="chosen"]').disabled = !sh.ask.logins.length;
    ev.stopPropagation();
  });
  $("#sharebar").addEventListener("click", ev => {
    const t = ev.target.closest("[data-sh]");
    if (!t) return;
    const go = t.dataset.sh;
    if (go === "stop") { stopPicking(); return; }
    if (go === "yes") { share(); return; }
    if (go === "undo") { undo(); return; }
    sh.error = "";
    if (go === "all") { for (const s of state.results) if (mayShare(s, true)) sh.picked.set(keyOf(s), s); sh.done = null; }
    else if (go === "none") sh.picked.clear();
    else if (go === "back") sh.ask = sh.ask.level === "logins" && !sh.ask.choosing ? { ...sh.ask, choosing: true } : null;
    else if (go === "chosen") sh.ask = { ...sh.ask, choosing: false };
    else sh.ask = { level: go, logins: [], choosing: go === "logins" };
    show();
  });
  document.addEventListener("keydown", ev => {
    if (ev.key !== "Escape" || !sh.on || sh.busy || !$("#me-menu").hidden || state.openFacet || state.filters
      || document.querySelector('[role="dialog"]:not([hidden])')) return;
    if (sh.ask) { sh.ask = null; renderShareBar(); } else stopPicking();
  });
});
