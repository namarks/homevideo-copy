// add.js: Add: anyone in the family putting photos, videos and documents of their own here.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// One page, three moments: choose files, say who can see them (nothing is chosen for you,
// and nothing is sent before), watch them arrive. The words here are for people who have
// never done this: no sizes, no formats, no jargon. The server: homevideo.site.added.

import { CIRCLE, everyone, keeperName, listed, onlyYou, others, seenWith } from "./owners.js";
import { $, enc, esc, state } from "./core.js";
import { api, showLogin } from "./session.js";
import { closeSheet, openSheet } from "./account.js";
import { syncAddress } from "./address.js";
import { closeSections } from "./nav.js";
import { loadItems } from "./library.js";
import { showMine, whoChoice } from "./mine.js";
import { sum } from "./uploads.js";
import { partialDate } from "./search.js";
import { refresh, setScenes } from "./library.js";
import { fmtPartial } from "./people.js";
import { col, collectionsChanged, fetchCollections, showAlbum } from "./albums.js";
import { isStack } from "./stacks.js";
import { HOW, sayWhen } from "./when.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

const AT_ONCE = 3;  // small photos go quicker a few at a time
const WAITS = [2, 5, 15, 30, 60];  // seconds between tries when the connection drops
const PIECE_TIME = 5 * 60 * 1000;
const WHOLE = 64 * 1024 * 1024;  // up to here a file is read at once, to compare it with one that is there
// step: "pick" | "who" | "send" | "done". files: [{file, name, kind, url, have, state: "" |
// "in" | "again" | "no", why, key: what the site calls it now,
// asks: it does not say when it is from; said: they did; placed: it is in the album}].
// who: "" until they say, then private | logins | family. album: "" | an album's id | "new"
// (called ``title``); it stays for what they add next, as a trip's album is filled day by day.
export const ad = { step: "pick", files: [], left: [], who: "", logins: [], note: "", stop: false, session: 0, when: "", album: "", title: "", wrong: "" };

const extOf = name => (/\.[a-z0-9]{1,8}$/i.exec(name) || [""])[0].toLowerCase();
const kindOf = name => Object.entries(state.adding.kinds).find(([, exts]) => exts.includes(extOf(name)))?.[0];
/** "12 photos, 1 video and 2 documents". */
function words(files) {
  const n = kind => files.filter(f => f.kind === kind).length;
  return listed([["image", "photo"], ["video", "video"], ["document", "document"]].filter(([k]) => n(k))
    .map(([k, word]) => `${n(k).toLocaleString()} ${word}${n(k) === 1 ? "" : "s"}`));
}

// ---- opening and closing -------------------------------------------------------------

export function openAdd() {
  ad.session++;
  openSheet("#add");
  render();
}
function closeAdd() {
  ad.session++;
  if (ad.step === "done") startOver();  // (they have seen how it went)
  closeSheet("#add"); showAddEntry(); syncAddress();
}

function startOver() {
  for (const f of ad.files) if (f.url) URL.revokeObjectURL(f.url);
  Object.assign(ad, { step: "pick", files: [], left: [], who: "", logins: [], note: "", stop: false, when: "", wrong: "" });
}

/** What the ways in say: while something is being sent, how far it is (``short``: the tab bar). */
function addLabel(short = false) {
  const going = ad.step === "send", over = ad.step === "done" && $("#add").hidden;
  const missed = ad.files.some(f => f.state === "no");
  const n = `${Math.min(settled() + 1, ad.files.length)} of ${ad.files.length}`;
  if (short) return over ? (missed ? "Not all" : "✓ Added") : going ? n : "Add";
  return over ? (missed ? "Some were not added" : "✓ Added") : going ? `Adding ${n}…` : "+ Add photos or documents";
}
/** The entries in the menus. */
export function showAddEntry() {
  $("#add-open").hidden = $("#tab-add").hidden = !state.adding;
  $("#add-open").textContent = addLabel();
  $("#tab-add-t").textContent = addLabel(true);
}

// ---- choosing ------------------------------------------------------------------------

function choose(files) {
  if (!files.length || ad.step === "send") return;
  if (ad.step === "done") startOver();
  ad.left = [];
  const known = new Set(ad.files.map(f => `${f.name}|${f.file.size}|${f.file.lastModified}`));
  for (const file of files) {
    const kind = kindOf(file.name), id = `${file.name}|${file.size}|${file.lastModified}`;
    if (file.name.startsWith(".") || known.has(id)) continue;
    if (!kind || !file.size) { ad.left.push(file.name); continue; }
    known.add(id);
    ad.files.push({ file, name: file.name, kind, url: "", have: 0, state: "", why: "" });
  }
  ad.files.slice(0, 8).forEach(f => { if (f.kind === "image" && !f.url) f.url = URL.createObjectURL(f.file); });
  ad.step = ad.files.length ? "who" : "pick";
  render();
}

// ---- the page ------------------------------------------------------------------------

const settled = () => ad.files.filter(f => f.state).length;
const keepYours = () => (state.adding.backed_up ? "" : `<p class="add-keep"><b>Keep your own copies too.</b> There is only one copy of what you put here for now, so don't delete anything from your phone or computer.</p>`);
const leftOut = () => (ad.left.length ? `<p class="add-left">${ad.left.length === 1 ? "This one" : "These"} can't be kept here yet: ${esc(listed(ad.left.slice(0, 5)))}${ad.left.length > 5 ? ` and ${ad.left.length - 5} more` : ""}.</p>` : "");
/** What the one button at the end says: it names who will see them. */
const sayYes = () => (ad.who === "private" ? `Add, only for ${listed(["me", keeperName()].filter(Boolean))}` : ad.who === "family" ? "Add and share with everyone"
  : ad.who === "logins" && ad.logins.length ? `Add and share with ${listed(others().filter(u => ad.logins.includes(u.login)).map(u => u.name))}` : "");
const whoNow = () => (ad.who === "private" ? `Private: ${onlyYou()}` : ad.who === "family" ? `Everyone in the family sees ${ad.files.length === 1 ? "it" : "them"}: ${everyone()}`
  : `${listed(["You", seenWith(ad.logins)].filter(Boolean))} see ${ad.files.length === 1 ? "it" : "them"}`);

function render() {
  showAddEntry();
  if ($("#add").hidden || !state.adding) return;
  const box = $("#add-body"), top = box.scrollTop;
  box.innerHTML = `<div class="add-page">${{ pick: pickHtml, who: whoPageHtml, send: sendHtml, done: doneHtml }[ad.step]()}</div>`;
  box.scrollTop = top;
}

const pickHtml = () => `<h2>Add photos, videos and documents</h2>
  <p class="add-lead">They go to the family's own server, not to a company. You choose who can see them.</p>
  <button type="button" class="primary add-big" data-add="files">Choose photos or documents</button>
  <p class="add-drop muted">On a computer you can also drop them here.</p>
  ${leftOut()}${keepYours()}
  ${state.icloud && state.icloud.can ? `<p class="add-keep"><b>Photos in iCloud?</b> They can be copied here every day by themselves. <a class="link" href="/icloud">See how that works</a></p>` : ""}`;

function whoPageHtml() {
  const pics = ad.files.filter(f => f.url), one = ad.files.length === 1, names = ad.files.filter(f => f.kind === "document").slice(0, 4);
  const choice = (level, cls, icon, title, note) => whoChoice(`data-add-who="${level}" aria-pressed="${ad.who === level}"`, `${cls}${ad.who === level ? " on" : ""}`, icon, title, note, ad.who === level ? "✓" : "");
  const people = others();
  return `<h2>${esc(words(ad.files))}</h2>
    <div class="add-pics">${pics.map(f => `<img src="${f.url}" alt="" data-drop-broken>`).join("")}${names.map(f => `<span>${esc(f.name)}</span>`).join("")}</div>
    <p><button type="button" class="link" data-add="files">Choose more</button> · <button type="button" class="link" data-add="over">Start over</button></p>
    ${leftOut()}
    <h2 id="add-who-h">Who can see ${one ? "this" : "these"}?</h2>
    <div class="add-who" role="group" aria-labelledby="add-who-h">
      ${choice("private", "private", "🔒", "Private", `${onlyYou().replace(/^o/, "O")} see ${one ? "it" : "them"}`)}
      ${people.length || CIRCLE.keeper !== CIRCLE.me ? choice("family", "shared", "👥", "Everyone in the family", everyone()) : ""}
      ${people.length ? choice("logins", "", "✓", "Choose people", ad.logins.length ? seenWith(ad.logins) : "Only the ones you pick") : ""}
      ${ad.who === "logins" ? `<div class="add-people">${keeperName() ? `<p class="muted">You and ${esc(keeperName())} always can.</p>` : ""}${people.map(u =>
        `<label class="who-row"><input type="checkbox" value="${esc(u.login)}"${ad.logins.includes(u.login) ? " checked" : ""}> ${esc(u.name)}</label>`).join("")}</div>` : ""}
    </div>
    ${albumHtml()}
    <button type="button" class="primary add-big" data-add="send"${sayYes() ? "" : " disabled"}>${esc(sayYes() || (ad.who === "logins" ? "Pick someone first" : "Choose who can see them first"))}</button>
    <p class="muted">You can change who sees something at any time.</p>
    ${keepYours()}`;
}

const albumNow = () => col.albums.find(a => String(a.id) === ad.album);
/** The albums that things can be put in here (a stack of documents is filled from its documents). */
const albums = () => col.albums.filter(a => !isStack(a) || a === albumNow());
function albumHtml() {
  if (!state.user.can_edit) return "";
  if (ad.album && ad.album !== "new" && !albumNow()) ad.album = "";  // (it is gone meanwhile)
  const option = (value, label) => `<option value="${esc(value)}"${ad.album === value ? " selected" : ""}>${esc(label)}</option>`;
  return `<div class="add-album"><h2><label for="add-album">Put ${ad.files.length === 1 ? "it" : "them"} in an album?</label></h2>
    <select id="add-album">${option("", "No album")}${albums().map(a => option(String(a.id), a.title)).join("")}${option("new", "+ New album")}</select>
    ${ad.album === "new" ? `<input id="add-album-title" maxlength="80" placeholder="What is it called?" aria-label="The new album's name" autocomplete="off" value="${esc(ad.title)}">` : ""}
    ${ad.album ? `<p class="muted" id="add-album-who">${esc(albumSees())}</p>` : ""}
    <p class="login-error" id="add-album-msg" role="alert">${esc(ad.wrong)}</p></div>`;
}
/** An album shows each person only what they may see, which is not what everyone expects of one. */
const albumSees = () => (ad.who === "private" ? `In the album too, ${onlyYou()} see ${ad.files.length === 1 ? "it" : "them"}. Choose who else can above.`
  : "Whoever can see them finds them in the album.");

function sendHtml() {
  const total = ad.files.reduce((n, f) => n + f.file.size, 0) || 1, have = ad.files.reduce((n, f) => n + (f.state ? f.file.size : f.have), 0);
  return `<h2 aria-live="polite">Adding ${Math.min(settled() + 1, ad.files.length)} of ${ad.files.length}</h2>
    <progress max="100" value="${(100 * have / total).toFixed(1)}" aria-label="How far it is"></progress>
    <p class="add-lead">${esc(ad.note) || "Keep this page open until it is done. You can look around the site meanwhile."}</p>
    <p class="who-line${ad.who === "private" ? " private" : ""}">${ad.who === "private" ? `<span aria-hidden="true">🔒</span> ` : ""}${esc(whoNow())}</p>
    <button type="button" class="pillbtn" data-add="stop">Stop</button>`;
}

/** What was just added and doesn't say when it is from: old prints, papers. (A scan's
 * file has a date, but of the day it was scanned.) */
const undated = () => ad.files.filter(f => f.state === "in" && f.asks && !f.said).map(f => state.items.find(x => x.key === f.key)).filter(Boolean);
/** Asked once it is all here, where the one who knows is still looking at it. */
function whenAsk() {
  const list = undated(), one = list.length === 1;
  const said = ad.when ? `<p class="who-line" role="status">✓ ${esc(ad.when)}</p>` : "";
  if (!list.length) return said;
  return `${said}<form class="add-when" id="add-when"><h3>${one ? "Do you know when it is from?" : `Do you know when ${list.length === ad.files.length ? "they" : `${list.length} of them`} are from?`}</h3>
    <p class="muted">${one ? "It doesn't" : "They don't"} say${list.some(x => x.year) ? ", and an old print goes by the day it was scanned" : `, so ${one ? "it is" : "they are"} last in the library`} until someone does. ${HOW}${one ? "" : " For different years, open each one and choose Details."}</p>
    <span class="add-when-row"><input name="date" placeholder="1978, or about 1978" autocomplete="off" aria-label="When ${one ? "it is" : "they are"} from"><button type="submit" class="primary">Save</button></span>
    <p class="login-error" id="add-when-msg" role="alert"></p></form>`;
}

/** Whether they are in the album, and what to do about those that are not. */
function placedHtml(here) {
  const a = ad.album && here.length && albumNow();
  if (!a) return "";
  const out = here.filter(f => !f.placed).length;
  return out ? `<div class="add-left"><b>${out === here.length ? (out === 1 ? "It is" : "They are") : `${out} of them ${out === 1 ? "is" : "are"}`} not in “${esc(a.title)}” yet</b>
      <button type="button" class="pillbtn" data-add="place">Try again</button></div>`
    : `<p class="who-line">In the album “${esc(a.title)}”</p>`;
}

function doneHtml() {
  const inn = ad.files.filter(f => f.state === "in"), again = ad.files.filter(f => f.state === "again"), not = ad.files.filter(f => !f.state || f.state === "no");
  return `<h2>${inn.length ? `✓ ${esc(words(inn))} added` : again.length && !not.length ? "Already here" : "Nothing was added"}</h2>
    ${inn.length ? `<p class="who-line${ad.who === "private" ? " private" : ""}">${ad.who === "private" ? `<span aria-hidden="true">🔒</span> ` : ""}${esc(whoNow())}</p>` : ""}
    ${placedHtml([...inn, ...again])}
    ${whenAsk()}
    ${again.length ? `<p>You had added ${esc(words(again))} before. ${again.length === 1 ? "It is" : "They are"} still there, and who sees ${again.length === 1 ? "it" : "them"} has not changed.</p>` : ""}
    ${not.length ? `<div class="add-left"><b>${esc(words(not))} not added</b><ul>${not.slice(0, 20).map(f => `<li>${esc(f.name)}: ${esc(f.why || "stopped before it was sent")}</li>`).join("")}</ul>${not.length > 20 ? `<p>and ${not.length - 20} more</p>` : ""}
      <button type="button" class="pillbtn" data-add="retry">Try ${not.length === 1 ? "it" : "these"} again</button></div>` : ""}
    ${inn.length || again.length ? ad.album && albumNow() && [...inn, ...again].some(f => f.placed) ? `<button type="button" class="primary add-big" data-add="album">See the album</button>`
      : `<button type="button" class="primary add-big" data-add="see">See my things</button>` : ""}
    <button type="button" class="pillbtn add-big" data-add="more">Add more</button>
    ${inn.length ? keepYours() : ""}`;
}

// ---- sending -------------------------------------------------------------------------

let awake = null;
async function stayAwake(on) {  // (a phone that goes to sleep stops sending)
  try {
    if (on && !awake && navigator.wakeLock) awake = await navigator.wakeLock.request("screen");
    else if (!on && awake) { const was = awake; awake = null; await was.release(); }
  } catch (e) { awake = null; }
}

/** The album they asked for, there before the first file is: each goes in as it arrives, so
 * whoever follows it sees them come, and what has arrived is in it if this page is closed. */
async function albumReady() {
  if (ad.album !== "new") return true;
  const title = ad.title.replace(/\s+/g, " ").trim();
  ad.wrong = title ? "" : "Give the album a name, or choose No album.";
  if (title) {
    try {
      const r = await api("/api/albums", { method: "POST", body: { title, description: "" } });
      col.albums = [...col.albums, r.album];
      Object.assign(ad, { album: String(r.id), title: "" });
    } catch (e) { ad.wrong = e.message; }
  }
  if (!ad.wrong) return true;
  render();
  const name = $("#add-album-title");
  if (name) name.focus();
  return false;
}
async function place(f) {
  if (!ad.album || !f.key || f.placed) return;
  // (Not in it is no reason to say that a file did not arrive: it is said by itself.)
  try { f.placed = (await ask(`/api/albums/${enc(ad.album)}`, json({ add: [f.key] }))).ok; } catch (e) { f.placed = false; }
}
async function placed() {
  if (ad.album) { await fetchCollections(); collectionsChanged(() => refresh(false)); }
}

async function sendAll() {
  if (!await albumReady()) return;
  ad.step = "send"; ad.stop = false; ad.note = "";
  render(); stayAwake(true);
  const queue = ad.files.filter(f => f.state !== "in" && f.state !== "again");
  for (const f of queue) { f.state = ""; f.why = ""; f.have = 0; }
  const worker = async () => {
    for (let f; !ad.stop && (f = queue.shift());) {
      try { f.state = await sendOne(f); await place(f); }
      catch (e) { f.state = ad.stop ? "" : "no"; f.why = ad.stop ? "" : e.message; }
      if (ad.step === "send") render();
    }
  };
  await Promise.all(Array.from({ length: AT_ONCE }, worker));
  stayAwake(false);
  for (const f of ad.files) if (!f.state) f.why = ad.note.startsWith("you were") ? ad.note : "";
  ad.step = "done"; ad.note = "";
  await loadItems(true);
  await placed();
  render();
}

/** One request, tried again while the connection or the server is away: {status, answer}. */
async function ask(path, opts) {
  for (let tries = 0; ; tries++) {
    if (ad.stop) throw new Error("stopped");
    let res = null, answer = {};
    try {
      res = await fetch(path, { method: "POST", credentials: "same-origin", signal: AbortSignal.timeout(PIECE_TIME), ...opts, headers: { "X-Requested-With": "fetch", ...opts.headers } });
      answer = await res.json();
    } catch (e) { res = null; }
    if (res && res.status === 401) { ad.stop = true; ad.note = "you were signed out before it was sent"; showLogin(); throw new Error(ad.note); }
    if (res && res.status < 500 && ![408, 422, 429].includes(res.status)) { ad.note = ""; return { ok: res.ok, status: res.status, answer }; }
    if (res && res.status === 507) return { ok: false, status: 507, answer };
    if (tries >= 20) throw new Error(answer.error || "The connection was gone for too long.");
    ad.note = `${answer.error || "The connection dropped."} Trying again, nothing is lost…`; render();
    await new Promise(done => setTimeout(done, WAITS[Math.min(tries, WAITS.length - 1)] * 1000));
  }
}
const json = body => ({ headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });

async function read(blob) {
  try { return await blob.arrayBuffer(); }
  catch (e) { throw new Error("It can't be read any more. Choose it again."); }
}

/** Send one file, from where it stopped if part of it is here: "in", or "again" when they had it. */
async function sendOne(f) {
  const size = f.file.size, who = { level: ad.who, logins: ad.who === "logins" ? ad.logins : [] };
  const about = { name: f.name, size, modified: f.file.lastModified / 1000, not: [], ...who,
    head: await sum(await read(f.file.slice(0, 1 << 20))) };
  const start = async () => {
    const r = await ask("/api/add", json(about));
    if (!r.ok) throw new Error(r.answer.error || "The server didn't take it.");
    return r.answer;
  };
  const mine = [];  // its pieces: [bytes, sha256]
  // (Not as we left it, or gone: look again what is there. Also a second page may be
  // sending the same file, or another version of it with the same name.)
  const changed = r => { if (![409, 410].includes(r.status)) throw new Error(r.answer.error || "The server didn't take it."); };
  for (let wrong = 0, most = 0; wrong < 5; wrong++) {
    let said = await start();
    // Something of theirs begins the same: is it all the same? A very large file is just sent.
    if (said.look) { about.sha256 = size <= WHOLE ? await sum(await read(f.file)) : ""; said = await start(); }
    if (said.key) { f.key = said.key; return "again"; }
    let at = 0, n = 0, same = true;
    for (const [bytes, digest] of said.sums) {
      if (!mine[n] || mine[n][0] !== bytes) { mine.length = n; mine[n] = [bytes, await sum(await read(f.file.slice(at, at + bytes)))]; }
      if (!(same = mine[n][1] === digest)) break;
      at += bytes; n++;
    }
    if (!same) { about.not.push(said.id); wrong--; continue; }
    const url = `/api/add/${enc(said.id)}`;
    f.have = at; paintBar();
    while (at < size) {
      const data = await read(f.file.slice(at, at + said.piece)), digest = await sum(data);
      const r = await ask(`${url}?at=${at}`, { body: data, headers: { "Content-Type": "application/octet-stream", "X-Piece-SHA256": digest } });
      if (!r.ok) { changed(r); break; }
      mine[n++] = [data.byteLength, digest];
      f.have = at += data.byteLength; paintBar();
      if (at > most) { most = at; wrong = 0; }
    }
    if (at < size) continue;
    const pieces = await sum(new TextEncoder().encode(mine.slice(0, n).map(m => m[1]).join("\n")));
    const end = await ask(`${url}/finish`, json({ pieces, ...who }));
    if (end.ok) { f.key = end.answer.key; f.asks = end.answer.dated === false; return end.answer.again ? "again" : "in"; }
    changed(end);
  }
  throw new Error("It kept arriving damaged.");
}

function paintBar() {
  const bar = ad.step === "send" && $("#add-body progress");
  if (!bar) return;
  const total = ad.files.reduce((n, f) => n + f.file.size, 0) || 1;
  bar.value = 100 * ad.files.reduce((n, f) => n + (f.state ? f.file.size : f.have), 0) / total;
}

// ---- what a tap does -----------------------------------------------------------------

setup.push(() => {
  const body = $("#add-body"), sheet = $("#add"), picker = $("#add-files");
  $("#add-open").addEventListener("click", () => { openAdd(); syncAddress(); });
  $("#add-close").addEventListener("click", closeAdd);
  $("#mine-head").addEventListener("click", ev => { if (ev.target.closest("[data-add-open]")) { openAdd(); syncAddress(); } });
  body.addEventListener("click", ev => {
    const who = ev.target.closest("[data-add-who]"), t = ev.target.closest("[data-add]");
    if (who) { ad.who = who.dataset.addWho; render(); $(`#add-body [data-add-who="${ad.who}"]`).focus(); return; }
    if (!t) return;
    const what = t.dataset.add;
    if (what === "files") picker.click();
    else if (what === "over" || what === "more") { startOver(); render(); }
    else if (what === "send" || what === "retry") { t.disabled = true; sendAll(); }
    else if (what === "place") {
      t.disabled = true; ad.stop = false;
      (async () => { for (const f of ad.files) await place(f); await placed(); render(); })();
    }
    else if (what === "album") { const a = albumNow(); closeAdd(); if (a) showAlbum(a.title); }
    else if (what === "stop") { ad.stop = true; t.disabled = true; t.textContent = "Stopping…"; }
    else if (what === "see") { const only = ad.files.some(f => f.state === "again") ? "" : ad.who === "private" ? "Private" : "Shared by me"; closeAdd(); showMine(only); }
  });
  body.addEventListener("input", ev => { if (ev.target.id === "add-album-title") ad.title = ev.target.value; });
  body.addEventListener("change", ev => {
    if (ev.target.id === "add-album") {
      ad.album = ev.target.value; ad.wrong = "";
      render();
      $(ad.album === "new" ? "#add-album-title" : "#add-album").focus();
      return;
    }
    if (ev.target.type !== "checkbox") return;
    ad.logins = [...body.querySelectorAll(".add-people input:checked")].map(i => i.value);
    const value = ev.target.value;
    render();
    $(`#add-body .add-people input[value="${CSS.escape(value)}"]`).focus();
  });
  body.addEventListener("submit", async ev => {
    if (ev.target.id !== "add-when") return;
    ev.preventDefault();
    const at = partialDate(ev.target.date.value), list = undated(), button = ev.target.querySelector("button");
    if (!at || !at.date) { $("#add-when-msg").textContent = HOW; return; }
    button.disabled = true;
    // (Each is noted as it is said: one that fails, or comes with a second try, is asked about alone.)
    try { for (const x of list) { await sayWhen(x, at); ad.files.find(f => f.key === x.key).said = true; } }
    catch (e) { $("#add-when-msg").textContent = e.message; button.disabled = false; return; }
    ad.when = `${list.length === 1 ? "It is" : "They are"} with ${at.about ? "about " : ""}${fmtPartial(at.date)} now.`;
    setScenes(state.scenes); refresh(false); render();
  });
  picker.addEventListener("change", () => { const files = [...picker.files]; picker.value = ""; choose(files); });
  for (const kind of ["dragenter", "dragover"]) sheet.addEventListener(kind, ev => { ev.preventDefault(); sheet.classList.add("dropping"); });
  sheet.addEventListener("dragleave", ev => { if (!sheet.contains(ev.relatedTarget)) sheet.classList.remove("dropping"); });
  sheet.addEventListener("drop", ev => { ev.preventDefault(); sheet.classList.remove("dropping"); choose([...ev.dataTransfer.files]); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && ad.step === "send") { awake = null; stayAwake(true); } });
  addEventListener("beforeunload", ev => { if (ad.step === "send") ev.preventDefault(); });
});
