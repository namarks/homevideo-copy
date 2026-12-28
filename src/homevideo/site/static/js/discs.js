// discs.js: Discs and requests: the discs that go into the library one by one, which of them
// are in, and the titles people would like to have.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { discMatches } from "./search.js";
import { api } from "./session.js";
import { closeSheet, openSheet } from "./account.js";
import { syncAddress } from "./address.js";
import { closeSections } from "./nav.js";
import { syncFinder } from "./finder.js";
import { plural } from "./people.js";
import { openMovies, openShows } from "./movies.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ``data``: the server's last answer. ``open``: the disc whose details are open ("new": one
// being added). ``edit``: its form is open too. ``box``: the title being looked for. ``closing``:
// the request an admin is answering with "can't be added". ``say``: what the last tap did, and
// ``at``, the part of the page that says it.
export const dc = { session: 0, data: null, filter: "all", q: "", open: null, edit: false,
  box: { kind: "movie", q: "", found: null, busy: false }, closing: null, say: "", at: "" };

const WORDS = { library: "In the library", on_way: "Being added", copied: "Copied, not sent yet", todo: "Not yet", copy: "Second copy" };
const ASKED = { library: "In the library", on_way: "Being added", on_disc: "Not yet, but it is on one of the discs", asked: "Not yet", no: "Can't be added" };
const FILTERS = [["all", "All"], ["todo", "Not yet"], ["coming", "On the way"], ["library", "In the library"], ["asked", "Asked for"]];

const called = x => `${x.title}${x.year ? ` (${x.year})` : ""}`;
const day = t => new Date(t * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
const listed = names => names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
const button = (what, id, label, cls = "pillbtn big") => `<button type="button" class="${cls}" data-dc="${what}" data-id="${esc(id)}">${esc(label)}</button>`;

/** The menus' entries, there with Movies, and how many requests an admin hasn't seen. */
export function showDiscsEntry() {
  for (const el of document.querySelectorAll("[data-requests-new]")) el.textContent = state.requestsNew || "";
}

// ---- opening and closing ------------------------------------------------------------

export async function openDiscs() {
  const session = ++dc.session;
  Object.assign(dc, { open: null, edit: false, closing: null, say: "", box: { kind: "movie", q: "", found: null, busy: false } });
  openSheet("#discs");
  $("#discs-body").innerHTML = `<div class="dc-wrap"><section id="dc-ask"></section><section id="dc-requests"></section><section id="dc-discs"></section></div>`;
  render();
  await look(session);
  if (session !== dc.session || !dc.data || !state.requestsNew) return;
  state.requestsNew = 0;
  showDiscsEntry();
  api("/api/requests/seen", { method: "POST", body: {} }).catch(() => {});
}

function closeDiscs() {
  dc.session++; dc.q = "";
  closeSheet("#discs");
  $("#discs-body").innerHTML = "";
  syncAddress();
}

async function look(session = dc.session) {
  let data = null, error = "";
  try { data = await api("/api/discs"); } catch (e) { error = e.message; }
  if (session !== dc.session) return;
  if (data) dc.data = data;
  else if (!dc.data) { $("#dc-discs").innerHTML = `<p class="muted pempty">${esc(error)}</p>`; return; }
  render();
}

/** What the server said, on the page. What somebody is typing stays: the search box, a disc's
 *  form and an answer are only drawn again by what is done with them (``at``: where that was). */
function render(at = "") {
  for (const el of document.querySelectorAll("#discs .dc-say[role]")) el.remove();
  if (at === "ask" || !$("#dc-ask").firstChild) renderAsk();
  if (!$("[data-dc-no]") || dc.closing === null) renderRequests();
  if (!$("[data-dc-form]") || (!dc.edit && dc.open !== "new")) renderDiscs();
}

const said = at => dc.say && dc.at === at ? `<p class="dc-say" role="status">${esc(dc.say)}</p>` : "";

// ---- asking for a title ---------------------------------------------------------------

function renderAsk() {
  const el = $("#dc-ask"), b = dc.box;
  if (!dc.data) { el.innerHTML = ""; return; }
  el.innerHTML = `<h2>Ask for a movie or show</h2>
    <form class="dc-ask" data-dc-search>
      <select name="kind" aria-label="A movie or a TV show"><option value="movie">Movie</option><option value="tv"${b.kind === "tv" ? " selected" : ""}>TV show</option></select>
      <input type="search" name="q" value="${esc(b.q)}" maxlength="200" placeholder="Its name" aria-label="Its name" autocomplete="off">
      <button class="primary">${dc.data.search ? "Search" : "Ask for it"}</button></form>
    ${b.kind === "tv" ? `<div class="dc-ask dc-say"><input id="dc-note" maxlength="200" value="${esc(b.note || "")}" placeholder="Which seasons, if not all" aria-label="Which seasons, if not all"></div>` : ""}
    ${said("ask")}${b.busy ? `<p class="muted">Searching…</p>` : foundHtml(b)}`;
}

function foundHtml(b) {
  if (!b.found) return "";
  const rows = b.found.slice(0, 6).map((m, n) => {
    const there = m.item && b.kind === "movie";
    return `<li>${thumb(m.poster && `/api/requests/poster/${b.kind}/${m.id}`)}
      <div><h3>${esc(called(m))}</h3><p class="muted small">${there ? "In the library already" : esc((m.overview || "").slice(0, 140))}</p></div>
      <div class="dc-do">${there ? `<button type="button" class="pillbtn big" data-dc="watch" data-item="${esc(m.item)}">Open</button>` : button("pick", n, "Ask for this one", "primary")}</div></li>`;
  }).join("");
  return `${rows ? `<ul class="dc-list">${rows}</ul>` : `<p class="muted">Nothing was found by that name.</p>`}
    <p>${button("typed", "", `Ask for “${b.q}” as you typed it`, "link")}</p>`;
}

const thumb = (src, round = false) => `<span class="dc-thumb${round ? " round" : ""}">${src ? `<img src="${esc(src)}" alt="" loading="lazy" data-drop-broken>` : ""}</span>`;

async function search(kind, q) {
  const b = dc.box = { ...dc.box, kind, q, found: null, busy: true };
  dc.say = "";
  if (!dc.data.search) { b.busy = false; await ask({ kind, title: q }); return; }
  renderAsk();
  let r = null, error = "";
  try { r = await api(`/api/requests/search?kind=${kind}&name=${enc(q)}`); } catch (e) { error = e.message; }
  if (dc.box !== b) return;  // (another search since, or the page was closed)
  b.busy = false;
  if (r) b.found = r.matches; else { b.found = []; dc.say = error; dc.at = "ask"; }
  renderAsk();
}

/** Ask for something; the search is done with once that is kept. */
async function ask(body) {
  const note = dc.box.kind === "tv" && body.kind === "tv" ? { note: dc.box.note || "" } : {};
  if (await change("ask", "/api/requests", "POST", { ...body, ...note }, `${body.title} is on the list.`)) {
    dc.box = { kind: dc.box.kind, q: "", found: null, busy: false };
    renderAsk();
  }
}

/** Send a change and draw what the server answers; ``at``: where on the page to say how it went. */
async function change(at, path, method, body, done = "") {
  const session = dc.session;
  let ok = true;
  try { const data = await api(path, { method, body }); if (session === dc.session) dc.data = data; }
  catch (e) { ok = false; done = e.message; }
  if (session !== dc.session) return false;
  dc.at = at; dc.say = done;
  render(at);
  return ok;
}

// ---- the requests -----------------------------------------------------------------------

function renderRequests() {
  const el = $("#dc-requests");
  if (!dc.data) { el.innerHTML = ""; return; }
  const list = dc.data.requests;
  el.innerHTML = `<h2>Requests</h2>${said("requests")}${list.length ? `<ul class="dc-list">${list.map(requestHtml).join("")}</ul>`
    : `<p class="muted">Nobody has asked for anything yet.</p>`}`;
}

function requestHtml(r) {
  const admin = state.user.is_admin, over = r.state === "library" || r.state === "no";
  const src = r.item ? `/media/art/${enc(r.item)}/poster` : r.poster ? `/media/request/${r.id}` : "";
  const facts = [r.kind === "tv" ? "TV show" : "", r.note].filter(Boolean).join(" · ");
  const todo = [
    r.item ? `<button type="button" class="pillbtn big" data-dc="watch" data-item="${esc(r.item)}">Open</button>` : "",
    over ? "" : r.mine ? button("leave", r.id, "Take back my request") : button("join", r.id, "I'd like it too"),
    admin && !over ? button("added", r.id, "Mark as added") + button("no", r.id, "Can't add it") : "",
    admin && r.outcome ? button("reopen", r.id, "Open again") : "",
    admin && over ? button("drop", r.id, "Remove") : ""].join("");
  return `<li>${src || !r.disc_picture ? thumb(src) : thumb(`/media/disc/${r.disc}`, true)}
    <div><h3>${esc(called(r))}</h3>
      <p>${facts ? `${esc(facts)} · ` : ""}<span class="dc-state ${r.state}">${ASKED[r.state]}</span>${r.answer ? `: ${esc(r.answer)}` : ""}</p>
      <p class="muted small">Asked for${r.people.length ? ` by ${esc(listed(r.people))}` : ""}, ${day(r.created_at)}${r.have ? `. ${plural(r.have, "episode")} in the library so far` : ""}</p></div>
    <div class="dc-do">${todo}</div>
    ${dc.closing === r.id ? `<form class="dc-close" data-dc-no="${r.id}"><input name="answer" maxlength="200" placeholder="Why not? (they will see this)" aria-label="Why it can't be added"><button class="primary">Save</button>${button("keep", r.id, "Cancel")}</form>` : ""}</li>`;
}

// ---- the discs ----------------------------------------------------------------------------

const inFilter = d => dc.filter === "all" || (dc.filter === "coming" ? d.state === "on_way" || d.state === "copied"
  : dc.filter === "asked" ? !!d.asked : d.state === dc.filter);

/** Whether there are discs to look through (while the list is on its way: yes). */
export const hasDiscs = () => !dc.data || dc.data.discs.length > 0;
/** Only the discs with these words. */
export function findDisc(words) {
  dc.q = words; dc.open = null; dc.edit = false;
  if (!$("#dc-grid")) return;
  renderGrid();
  const box = $("#dc-find");  // (both boxes hold it: a phone that is turned shows the other one)
  if (box && box.value !== words) box.value = words;
  syncFinder();
}

function renderDiscs() {
  const el = $("#dc-discs"), data = dc.data;
  syncFinder();
  if (!data) { el.innerHTML = `<p class="muted ploading">Loading…</p>`; return; }
  const admin = state.user.is_admin;
  if (!data.discs.length && !admin) { el.innerHTML = ""; return; }
  const count = data.discs.filter(d => d.state !== "copy"), copies = data.discs.length - count.length;
  const n = s => count.filter(d => d.state === s).length;
  const facts = [n("on_way") ? `${n("on_way")} being added` : "", n("copied") ? `${n("copied")} copied but not sent yet` : "", `${n("todo")} to go`,
    copies ? `not counting ${copies === 1 ? "a second copy" : `${copies} second copies`}` : ""].filter(Boolean).join(", ");
  const typing = document.activeElement === $("#dc-find");
  el.innerHTML = `<h2>${esc(data.title)}</h2>
    ${count.length ? `<p class="dc-count"><b>${n("library")} of ${count.length}</b> are in the library: ${facts}.</p>
    <progress class="dc-bar" max="${count.length}" value="${n("library")}" aria-label="How many are in the library"></progress>` : ""}
    <div class="dc-filters">${data.discs.length ? FILTERS.map(([key, label]) =>
      `<button type="button" class="pillbtn big" data-dc="filter" data-id="${key}" aria-pressed="${dc.filter === key}">${label}</button>`).join("")
      + `<input type="search" id="dc-find" value="${esc(dc.q)}" placeholder="Find a disc" aria-label="Find a disc" autocomplete="off">` : ""}${
      admin ? button("new", "", "Add a disc") : ""}</div>
    ${said("discs")}${dc.open === "new" ? `<div class="dc-more new"><div><h3>Another disc</h3>${formHtml({ title: "", kind: "movie", what: "main" })}</div></div>` : ""}
    <div class="dc-grid" id="dc-grid"></div>`;
  renderGrid();
  if (typing) { const box = $("#dc-find"); box.focus(); box.setSelectionRange(box.value.length, box.value.length); }
}

function renderGrid() {
  const list = dc.data.discs.filter(d => inFilter(d) && discMatches(d, dc.q));
  $("#dc-grid").innerHTML = list.map(d => discHtml(d) + (dc.open === d.id ? moreHtml(d) : "")).join("")
    || (dc.data.discs.length ? `<p class="muted">No disc like that.</p>` : "");
}

const face = d => `<span class="dc-face"><span>${d.picture ? `<img src="/media/disc/${d.id}" alt="" loading="lazy" decoding="async" data-drop-broken>` : ""}</span>${
  d.state === "library" ? `<i aria-hidden="true">✓</i>` : ""}</span>`;

const discHtml = d => `<button type="button" class="dc-disc" data-dc="open" data-id="${d.id}" aria-expanded="${dc.open === d.id}">${face(d)}<b>${esc(d.title)}</b>
    <small class="muted">${[d.year, d.season != null ? `Season ${d.season}` : "", d.disc].filter(Boolean).map(esc).join(" · ")}</small>
    <small class="dc-state ${d.state}">${WORDS[d.state]}</small>${d.asked && d.state !== "library" ? `<small class="muted">Asked for</small>` : ""}</button>`;

/** What there is to say about where a disc stands, when its state isn't all. */
function standing(d) {
  if (d.state === "library" || d.state === "copy") return "";
  if (d.total) return `${d.have} of the season's ${d.total} episodes are in the library.`;
  if (d.what === "extras" && d.item) return `The movie is in the library. ${state.user.is_admin ? "Whether this disc's extras are too can't be told from here: tick it by hand once they are." : ""}`;
  return "";
}

function moreHtml(d) {
  const admin = state.user.is_admin, wish = d.asked && dc.data.requests.find(r => r.id === d.asked);
  const facts = [d.year, d.season != null ? `Season ${d.season}` : "", d.disc, d.format, d.place].filter(Boolean).map(esc).join(" · ");
  const can = !dc.edit && d.what === "main" && (d.state === "todo" || d.state === "copied") && !(wish && wish.mine);
  return `<div class="dc-more">${face(d)}<div><h3>${esc(d.title)}</h3><p class="muted">${facts}</p>
    <p class="dc-state ${d.state}">${WORDS[d.state]}</p>${[standing(d), d.about, wish ? `Asked for${wish.people.length ? ` by ${listed(wish.people)}` : ""}.` : "", d.note ? `Note: ${d.note}` : ""]
      .filter(Boolean).map(t => `<p>${esc(t)}</p>`).join("")}
    <div class="dc-do">${d.item ? `<button type="button" class="${can ? "pillbtn big" : "primary"}" data-dc="watch" data-item="${esc(d.item)}">Open ${d.kind === "tv" ? "the show" : "the movie"}</button>` : ""}${
      can ? button("wish", d.id, wish ? "I'd like it too" : "Ask for this one next", "primary") : ""}${
      admin && !dc.edit ? button("edit", d.id, "Change") : ""}${button("shut", d.id, "Close")}</div>
    ${admin && dc.edit ? formHtml(d) : ""}</div></div>`;
}

function formHtml(d) {
  const text = (name, label, most, wide = "") => `<label${wide}>${label}<input name="${name}" maxlength="${most}" value="${esc(d[name])}"></label>`;
  const number = (name, label) => `<label>${label}<input name="${name}" inputmode="numeric" maxlength="4" value="${esc(d[name])}"></label>`;
  const pick = (name, label, now, options) => `<label>${label}<select name="${name}">${options.map(([v, words]) =>
    `<option value="${v}"${(now || "") === v ? " selected" : ""}>${words}</option>`).join("")}</select></label>`;
  return `<form class="dc-form" data-dc-form>${text("title", "Title", 200, ' class="wide"')}${number("year", "Year")}
    ${pick("kind", "What it is", d.kind, [["movie", "A movie"], ["tv", "A TV show"]])}${number("season", "Season (of a show)")}
    ${pick("what", "What is on it", d.what, [["main", "The movie or episodes"], ["extras", "Only extras"]])}${text("disc", "Which disc (“Disc 2”)", 60)}${text("format", "DVD or Blu-ray", 40)}
    ${pick("state", "State", d.hand, [["", "Worked out from the library"], ["copied", "Copied, not sent yet"], ["library", "In the library (by hand)"], ["copy", "A second copy"]])}
    ${text("place", "Where it is", 100)}${text("note", "Note, for admins", 500, ' class="wide"')}
    <div class="dc-do"><button class="primary">Save</button>${dc.open === "new" ? button("shut", "", "Cancel") : button("remove", d.id, "Take it off the list")}</div></form>`;
}

async function saveDisc(form) {
  const whole = v => /^\d+$/.test(v.trim()) ? +v : null;
  const body = Object.fromEntries(["title", "kind", "what", "disc", "format", "place", "note"].map(k => [k, form[k].value]));
  Object.assign(body, { year: whole(form.year.value), season: body.kind === "tv" ? whole(form.season.value) : null, state: form.state.value || null });
  const fresh = dc.open === "new";
  for (const b of form.querySelectorAll("button")) b.disabled = true;
  const was = { open: dc.open, edit: dc.edit };
  dc.edit = false; if (fresh) dc.open = null;
  // (Nothing is drawn over what was typed when it can't be kept.)
  const session = dc.session;
  try {
    const data = await api(fresh ? "/api/discs" : `/api/discs/${was.open}`, { method: fresh ? "POST" : "PATCH", body });
    if (session !== dc.session) return;
    dc.data = data; dc.at = "discs"; dc.say = "Saved."; render("discs");
  } catch (e) {
    if (session !== dc.session) return;
    Object.assign(dc, was);
    for (const b of form.querySelectorAll("button")) b.disabled = false;
    let line = form.querySelector(".login-error");
    if (!line) { form.insertAdjacentHTML("beforeend", `<p class="login-error wide" role="alert"></p>`); line = form.querySelector(".login-error"); }
    line.textContent = e.message;
  }
}

// ---- what a tap does ------------------------------------------------------------------------

async function act(t) {
  const what = t.dataset.dc, id = +t.dataset.id, request = `/api/requests/${id}`;
  if (what === "watch") {
    const item = t.dataset.item;
    closeSections("#movies"); (item.startsWith("s") ? openShows : openMovies)(item); syncAddress();
  } else if (what === "pick") { const m = dc.box.found[id]; await ask({ kind: dc.box.kind, title: m.title, year: m.year, number: m.id }); }
  else if (what === "typed") await ask({ kind: dc.box.kind, title: dc.box.q });
  else if (what === "join" || what === "leave") await change("requests", request, "POST", { on: what === "join" });
  else if (what === "added") await change("requests", request, "PATCH", { outcome: "added" });
  else if (what === "reopen") await change("requests", request, "PATCH", { outcome: null });
  else if (what === "no") { dc.closing = id; renderRequests(); $("[data-dc-no] input").focus(); }
  else if (what === "keep") { dc.closing = null; renderRequests(); }
  else if (what === "drop" || what === "remove") {
    if (t.dataset.sure === undefined) { t.dataset.sure = ""; t.textContent = what === "drop" ? "Remove it?" : "Take it off?"; return; }  // (a second tap says it is meant)
    if (what === "remove") { dc.open = null; dc.edit = false; }
    await change(what === "drop" ? "requests" : "discs", what === "drop" ? request : `/api/discs/${id}`, "DELETE");
  } else if (what === "filter") { dc.filter = t.dataset.id; dc.open = null; dc.edit = false; dc.say = ""; renderDiscs(); $(`[data-dc="filter"][data-id="${dc.filter}"]`).focus(); }
  else if (what === "wish") { const d = dc.data.discs.find(x => x.id === id); await change("discs", "/api/requests", "POST", { disc: id }, `${d.title} is on the list of requests.`); }
  else if (what === "new") { dc.open = "new"; dc.edit = false; dc.say = ""; renderDiscs(); $("[data-dc-form] [name=title]").focus(); }
  else {  // open, shut, edit
    dc.edit = what === "edit"; dc.say = "";
    dc.open = what === "edit" || (what === "open" && dc.open !== id) ? id : null;
    renderDiscs();
    if (dc.open) $(".dc-more").scrollIntoView({ block: "nearest" });
    const at = $(dc.edit ? "[data-dc-form] [name=title]" : `[data-dc="open"][data-id="${id || 0}"]`);
    if (at) at.focus({ preventScroll: true });
  }
}

setup.push(() => {
  const body = $("#discs-body");
  $("#discs-close").addEventListener("click", closeDiscs);
  body.addEventListener("click", ev => { const t = ev.target.closest("[data-dc]"); if (t) act(t); });
  body.addEventListener("submit", ev => {
    ev.preventDefault();
    const f = ev.target;
    if (f.dataset.dcSearch !== undefined) { const q = f.q.value.trim(); if (q) search(f.kind.value, q); }
    else if (f.dataset.dcNo) { dc.closing = null; change("requests", `/api/requests/${f.dataset.dcNo}`, "PATCH", { outcome: "no", answer: f.answer.value }); }
    else saveDisc(f);
  });
  body.addEventListener("input", ev => {
    if (ev.target.id === "dc-find") findDisc(ev.target.value);
    else if (ev.target.id === "dc-note") dc.box.note = ev.target.value;
  });
  body.addEventListener("change", ev => {
    if (ev.target.name !== "kind" || !ev.target.closest("[data-dc-search]")) return;
    dc.box = { ...dc.box, kind: ev.target.value, q: ev.target.form.q.value, found: null, busy: false };
    renderAsk(); $("[data-dc-search] [name=kind]").focus();
  });
  // Back on this tab: what came in meanwhile.
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && !$("#discs").hidden && dc.data) look();
  });
});
