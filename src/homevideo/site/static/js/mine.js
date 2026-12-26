// mine.js: My things: what only this login sees and what it shared, and changing who sees it.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// Private things sit on a dark background and shared ones on a light one, everywhere, and
// it is always said in words too. Before something goes to everyone, the page names them.

import { CIRCLE, MINE, everyone, isMine, keeperName, listed, onlySee, onlyYou, others, ownerName, seenWith, whoSees } from "./owners.js";
import { SHARING, itemKind, keyOf, mineOf, sharedWith, SHARED } from "./search.js";
import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { syncAddress } from "./address.js";
import { countWords } from "./layout.js";
import { closeSections } from "./nav.js";
import { markPlace, markTabs } from "./home.js";
import { showAddEntry } from "./add.js";
import { refresh, renderGrid, showOnly } from "./library.js";
import { closePhotoView, ph, photoKey, putRules, repaintPhoto } from "./photos.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- the menu, and what stands above the grid ------------------------------------

/** What My things holds, of what the library shows (no blank tape, no clutter it leaves out). */
export const myThings = () => (state.pool || []).filter(mineOf);

/** What stands in place of the pictures when there are none. */
export const emptyMine = () => (state.picked.mine.has(MINE[0]) ? "What you add and keep private will be here." : "What you share with others will be here.");

/** The menu's entry, for whoever has something there or may add it, and the heading over the page. */
export function renderMine() {
  const mine = myThings(), picked = state.picked.mine;
  // The phone's tab bar has five places: Add and My things take those of People and Family
  // trees, which are under More then.
  const has = !!state.adding || !!mine.length;
  $("#mine-group").hidden = $("#tab-mine").hidden = $("#tree-more").hidden = $("#explain-open").hidden = !has;
  $("#tab-tree").hidden = has;
  $("#people-more").hidden = !($("#tab-people").hidden = !!state.adding);
  markTabs();
  showAddEntry();
  markPlace();
  const el = $("#mine-head");
  el.hidden = !picked.size || state.home;
  if (el.hidden) { el.innerHTML = ""; return; }
  const one = picked.size === 1 ? [...picked][0] : "", list = state.results;
  const things = list.length === 1 ? `this ${countWords(list).replace(/^1 /, "")}` : `these ${countWords(list)}`;
  el.className = `mine-head${one === MINE[0] ? " private" : one ? " shared" : ""}`;
  el.innerHTML = `<div><h2>${one === MINE[0] ? `<span aria-hidden="true">🔒</span> Private` : esc(one || "My things")}</h2>
      <p>${!list.length ? "Nothing here yet." : one === MINE[0] ? `${esc(onlySee(list).replace(/^o/, "O"))} see ${esc(things)}.`
        : one ? "Tap one to see who it is shared with, or to change that." : `What ${esc(onlySee(list.filter(s => mineOf(s) === MINE[0])))} see, and what you shared. The ones with a lock are private.`}</p>
      <button type="button" class="link" data-explain>What does "private" mean?</button></div>
    <div class="mine-seg" role="group" aria-label="Show">${["", ...MINE].map(v => `<button type="button" data-mine="${esc(v)}" aria-pressed="${v === one}">${v === MINE[0] ? `<span aria-hidden="true">🔒</span> ` : ""}${esc(v === MINE[1] ? "Shared" : v || "All")} <small>${(v ? mine.filter(s => mineOf(s) === v) : mine).length.toLocaleString()}</small></button>`).join("")}</div>
    ${state.adding ? `<button type="button" class="pillbtn mine-add" data-add-open>+ Add</button><button type="button" class="pillbtn mine-add" data-deleted-open>Recently deleted</button>` : ""}`;
}

export function showMine(which) {
  closeSections();
  showOnly({ mine: which ? [which] : MINE });
}

// ---- who sees one thing ------------------------------------------------------------

/** What a thing that belongs to someone says of who sees it, and for its owner the
 * button to change that ("" for what is nobody's). */
export function whoHtml(s) {
  if (!s.owner) {
    if (mineOf(s) !== MINE[0]) return "";
    // Nobody's, and seen by this admin alone (changed under Details). Photos shared while the others are not shown any wait for that.
    const waits = itemKind(s) === "photo" && !SHARING.photos && sharedWith(s) !== SHARED[2];
    return `<div class="who-box private"><span class="who-i" aria-hidden="true">🔒</span><span class="who-t"><b>Private: ${esc(onlySee([s]))}</b>${waits ? "<small>Shared, but the others are not shown photos yet</small>" : ""}</span></div>`;
  }
  const w = whoSees(s);
  return `<div class="who-box${w.dark ? " private" : ""}"><span class="who-i" aria-hidden="true">${w.dark ? "🔒" : "👥"}</span><span class="who-t"><b>${esc(w.title)}</b>${w.note ? `<small>${esc(w.note)}</small>` : ""}</span>${isMine(s)
    ? `<span class="who-do"><button type="button" data-who="${esc(photoKey(s))}">Change who sees it</button>${state.adding && s.kind !== "recipe" ? `<button type="button" data-who="${esc(photoKey(s))}" data-del>Delete</button>` : ""}</span>` : ""}</div>`;
}

/** The mark on its card. */
export function whoBadge(s) {
  const private_ = s.owner.level === "private";
  if (isMine(s)) return private_ ? `<i class="vbadge own">🔒 Private</i>` : `<i class="vbadge own shared">👥 Shared</i>`;
  return private_ ? `<i class="vbadge own" title="Private: only ${esc(ownerName(s))} and you">🔒 ${esc(ownerName(s))}</i>` : "";
}

// The question "Who can see this?". step: "" (the three answers), "some" (which people),
// "all" (are you sure) or "delete" (the same about deleting it); from: what had the focus before. The address has it as ``sees=1``
// beside the open picture (address.js), so Back closes it.
export const wh = { s: null, step: "", logins: [], busy: false, error: "", from: null };

export function openWho(s, from = null, step = "") {
  Object.assign(wh, { s, step, busy: false, error: "", from, logins: s.owner.level === "logins" ? s.visibility.logins.filter(u => u !== CIRCLE.me) : [] });
  $("#who").hidden = false;
  drawWho();
  syncAddress();
}
export function closeWho() {
  $("#who").hidden = true;
  wh.s = null;
  syncAddress();
  if (wh.from && wh.from.isConnected) wh.from.focus(); else { const b = $("#photo-view:not([hidden]) [data-who]"); if (b) b.focus(); }
}

/** One of the answers to "Who can see this?", as a large button (Add asks it too). */
export const whoChoice = (attrs, cls, icon, title, note, mark) => `<button type="button" class="who-choice ${cls}" ${attrs}><span aria-hidden="true">${icon}</span><span><b>${esc(title)}</b><small>${esc(note)}</small></span>${mark ? `<em>${esc(mark)}</em>` : ""}</button>`;

function drawWho() {
  const keep = keeperName(), busy = wh.busy ? ` disabled aria-busy="true"` : "";
  const what = { document: "document", recipe: "recipe" }[wh.s.kind] || (wh.s.clip ? "video" : "photo");
  const choice = (go, cls, icon, title, note, now) => whoChoice(`data-wh="${go}"${busy}`, cls, icon, title, note, now ? "Now" : "");
  const level = wh.s.owner.level, has = others().length > 0;
  $("#who-card").innerHTML = (wh.step === "delete"
    ? `<h2 id="who-h">Delete this ${what}?</h2><p>${level === "private" ? "It goes out of the family's library" : "Nobody will see it any more"}. You can get it back for ${state.adding.days} days, from "Recently deleted" in My things.</p>
      <button type="button" class="dl-gone" data-wh="delete"${busy}>Yes, delete it</button><button type="button" class="pillbtn" data-wh="close"${busy}>No, keep it</button>`
    : wh.step === "all"
    ? `<h2 id="who-h">Share it with everyone?</h2><p class="who-names">${esc(everyone())} will see this ${what}.</p>
      <p class="muted">You can take it back at any time.</p>
      <button type="button" class="primary" data-wh="yes"${busy}>Yes, share it</button><button type="button" class="pillbtn" data-wh="back"${busy}>No, go back</button>`
    : wh.step === "some"
      ? `<h2 id="who-h">Who else can see it?</h2>${keep ? `<p class="muted">You and ${esc(keep)} always can.</p>` : ""}
      ${others().map(u => `<label class="who-row"><input type="checkbox" value="${esc(u.login)}"${wh.logins.includes(u.login) ? " checked" : ""}> ${esc(u.name)}</label>`).join("")}
      <button type="button" class="primary" data-wh="chosen"${busy}>${esc(someLabel())}</button><button type="button" class="pillbtn" data-wh="back"${busy}>Go back</button>`
      : `<h2 id="who-h">Who can see this ${what}?</h2>
      ${choice("private", "private", "🔒", "Private", `${onlyYou().replace(/^o/, "O")} see it`, level === "private")}
      ${choice("all", "shared", "👥", "Everyone in the family", everyone(), level === "family")}
      ${has ? choice("some", "", "✓", "Choose people", level === "logins" ? `Now: ${seenWith(wh.logins)}` : "Only the ones you pick", level === "logins") : ""}
      <button type="button" class="pillbtn" data-wh="close">Close</button>`)
    + (wh.error ? `<p class="login-error" role="alert">${esc(wh.error)}</p>` : "");
  $("#who-card").querySelector(wh.step === "delete" ? '[data-wh="close"]' : "input, button").focus();
}
const someLabel = () => (wh.logins.length ? `Share with ${listed(others().filter(u => wh.logins.includes(u.login)).map(u => u.name))}` : "Nobody else: keep it private");

async function saveWho(level, logins = []) {
  const s = wh.s;
  wh.busy = true; wh.error = "";
  drawWho();
  try { putRules((await api("/api/visibility", { method: "POST", body: { items: [photoKey(s)], level, logins } })).rules); }
  catch (e) { if (wh.s !== s) return; wh.busy = false; wh.error = e.message; drawWho(); return; }
  const y = window.scrollY, shown = state.shown;
  refresh(false);
  if (shown > state.shown) { state.shown = shown; renderGrid(); }
  window.scrollTo(0, y);
  repaintPhoto();
  if (wh.s === s) closeWho();  // (Back may have closed it meanwhile)
}

async function deleteIt() {
  const s = wh.s, key = photoKey(s);
  wh.busy = true; wh.error = "";
  drawWho();
  try { await api("/api/deleted", { method: "POST", body: { items: [key], do: "delete" } }); }
  catch (e) { if (wh.s !== s) return; wh.busy = false; wh.error = e.message; drawWho(); return; }
  state.items = state.items.filter(x => keyOf(x) !== key);
  if (wh.s === s) closeWho();
  if (ph.view && photoKey(ph.view.list[ph.view.index]) === key) closePhotoView();
  const y = window.scrollY, shown = state.shown;
  refresh(false);
  if (shown > state.shown) { state.shown = shown; renderGrid(); }
  window.scrollTo(0, y);
}

setup.push(() => {
  document.addEventListener("click", ev => {
    const go = ev.target.closest("[data-mine]"), who = ev.target.closest("[data-who]");
    if (go) showMine(go.dataset.mine);
    else if (who) {
      const s = state.items.find(x => keyOf(x) === who.dataset.who);
      if (s && isMine(s)) openWho(s, who, "del" in who.dataset ? "delete" : "");
    }
  });
  $("#who").addEventListener("change", ev => {
    if (ev.target.type !== "checkbox") return;
    wh.logins = [...$("#who").querySelectorAll("input:checked")].map(i => i.value);
    $('#who [data-wh="chosen"]').textContent = someLabel();
  });
  $("#who").addEventListener("click", ev => {
    if (ev.target === $("#who") && !wh.busy) { closeWho(); return; }
    const t = ev.target.closest("[data-wh]");
    if (!t || wh.busy) return;
    const step = t.dataset.wh;
    if (step === "close") closeWho();
    else if (step === "private") saveWho("private");
    else if (step === "yes") saveWho("family");
    else if (step === "delete") deleteIt();
    else if (step === "chosen") saveWho(wh.logins.length ? "logins" : "private", wh.logins);
    else { wh.step = step === "back" ? "" : step; wh.error = ""; drawWho(); }
  });
  // (Before the photo's own keys: they must not turn the page under the question.)
  document.addEventListener("keydown", ev => {
    if ($("#who").hidden) return;
    ev.stopPropagation();
    if (ev.key === "Escape" && !wh.busy) { ev.preventDefault(); if (wh.step && wh.step !== "delete") { wh.step = ""; drawWho(); } else closeWho(); }
    if (ev.key !== "Tab") return;
    const all = [...$("#who-card").querySelectorAll("input, button:not([disabled])")], at = all.indexOf(document.activeElement);
    if (ev.shiftKey ? at <= 0 : at === all.length - 1) { ev.preventDefault(); (ev.shiftKey ? all[all.length - 1] : all[0])?.focus(); }
  }, true);
});
