// uploads.js: "Add movies and TV" (admins, in the menu under their name): sending movies and TV to the library, and how each one is getting on.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { episodeLines, uploadPlan } from "./search.js";
import { api, showLogin } from "./session.js";
import { closeSheet, openSheet } from "./account.js";
import { syncAddress } from "./address.js";
import { closeSections } from "./nav.js";
import { plural } from "./people.js";
import { ROWS, openExtras } from "./extras.js";
import { openMovies, openShows } from "./movies.js";
import { sha256 } from "./sha256.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ``data``: the server's last answer. ``draft``: files chosen and not sent yet ("Is this
// right?"). ``jobs``: what this tab is sending, by upload id: {files, paused, note, rate}; it
// goes on while the page shows something else. ``ask``: the upload whose movie is being
// looked for. ``into``: the upload the next chosen files carry on.
export const up = { session: 0, data: null, error: "", timer: 0, draft: null, jobs: new Map(), ask: null, into: null };

const LOOK_EVERY = 3000;  // ms between two looks at the list
const WAITS = [2, 5, 10, 20, 40, 60];  // s before a piece is tried again
const OLD = 20;  // s: an answer older than this is said to be
const PIECE_TIME = 240000;  // ms before a piece that hangs is given up and tried again
const STEPS = ["Send", "Check", "Convert", "Add to library", "Lighter versions"];
const STEP_AT = { check: 1, convert: 2, add: 3 };

const words = match => match ? `${match.title}${match.year ? ` (${match.year})` : ""}` : "";
const ago = secs => secs < 50 ? `${secs} seconds` : secs < 90 ? "a minute" : `${Math.round(secs / 60)} minutes`;
const bytes = n => n >= 1e9 ? `${(n / 1e9).toFixed(n < 1e11 ? 1 : 0)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB`;

/** The menus' entries: only for an admin of a site that takes uploads. */
export function showUploadsEntry() {
  $("#uploads-open").hidden = !state.uploadsOn;
}

// ---- opening, closing, looking ------------------------------------------------------

export async function openUploads() {
  const session = ++up.session;
  shows.clear();
  openSheet("#uploads");
  render();
  await look(session);
}

function closeUploads() {
  up.session++;
  clearTimeout(up.timer);
  closeSheet("#uploads");
  syncAddress();
}

async function look(session = up.session) {
  clearTimeout(up.timer);
  try { up.data = await api("/api/uploads"); up.error = ""; }
  catch (e) { up.error = e.message; }
  if (session !== up.session || $("#uploads").hidden) return;
  if (!up.draft) render();
  up.timer = setTimeout(() => { if (!document.hidden) look(session); }, LOOK_EVERY);
}

/** A show's episodes by TVDB's number, for their titles: asked for once each time the page is
 * opened. (Without an answer, an upload says only which season and episode it is.) */
const shows = new Map();
function namesOf(u) {
  if (u.kind !== "tv" || !u.match) return [];
  const id = u.match.id;
  if (!shows.has(id)) {
    shows.set(id, []);
    api(`/api/uploads/episodes?id=${id}`).then(r => { shows.set(id, r.episodes); if (!up.draft) render(); }).catch(() => {});
  }
  return shows.get(id);
}

let drawn = "";
function render() {
  if ($("#uploads").hidden) return;
  const html = `<div class="up-wrap">${up.draft ? draftHtml(up.draft) : listHtml()}</div>`;
  const body = $("#uploads-body");
  if (html === drawn && body.firstChild) return;
  // (Drawn again every few seconds: the button or field in use stays in use.)
  const was = document.activeElement, key = body.contains(was) && was.dataset.key;
  const typed = key && was.tagName === "INPUT" ? was.value : null;
  drawn = body.innerHTML = html;
  const now = key && body.querySelector(`[data-key="${CSS.escape(key)}"]`);
  if (now) { if (typed !== null) now.value = typed; now.focus(); }
}

// ---- the list -----------------------------------------------------------------------

const button = (what, id, label, primary = false) =>
  `<button type="button" class="${primary ? "primary" : "pillbtn big"}" data-up="${what}" data-id="${esc(id)}" data-key="${esc(`${what}-${id}`)}">${label}</button>`;

function listHtml() {
  const d = up.data;
  const top = `<div class="up-drop" id="up-drop"><div><b>Drop a movie, a show or a disc's folder here</b>
      <p class="muted">Or press Send in Slipcase, or put it in the folder “Drop movies here” on the server. They all show up below.</p></div>
      <div class="up-do">${button("folder", "", "Choose a folder", true)}${button("files", "", "Choose files")}</div></div>`;
  if (!d) return `${top}<p class="muted">${esc(up.error || "Loading…")}</p>`;
  const says = up.error || (!d.there ? "The server's storage can't be reached right now."
    : d.age > OLD ? `The server's storage is busy. This is how things were ${ago(d.age)} ago.`
    : d.importer.note || (d.importer.there ? "" : "The part of the server that adds movies isn't running. What you send waits for it."));
  const is = (...stages) => d.uploads.filter(u => stages.includes(u.stage));
  const mine = u => up.jobs.has(u.id);
  const part = (title, list) => list.length
    ? `<h2>${title}</h2><ul class="up-list">${list.map(itemHtml).join("")}</ul>` : "";
  return top + (says ? `<p class="up-says" role="status">${esc(says)}</p>` : "")
    + part("Needs you", [...is("stopped"), ...is("sending").filter(u => !mine(u))])
    + part("On the way", [...is("sending").filter(mine), ...is("working"), ...is("ready")])
    + part("Added", is("added"))
    + (d.uploads.length ? "" : `<p class="muted">Nothing is on its way.</p>`);
}

function stepsHtml(at, part) {
  return `<ol class="up-steps">${STEPS.map((s, n) =>
    `<li${n === at ? ' class="on" aria-current="step"' : ""}><progress max="100" value="${n < at ? 100 : n === at ? Math.round(part) : 0}" aria-label="${s}"></progress>${s}</li>`).join("")}</ol>`;
}

function whatHtml(u) {
  const extras = u.files.filter(f => f.part === "extra").length;
  const what = u.kind === "tv" ? plural(u.files.length, "episode")
    : [u.files.some(f => f.part === "movie") ? "the movie" : "", extras ? plural(extras, "extra") : ""].filter(Boolean).join(" and ");
  return [u.source ? `From ${u.source}` : "", what, bytes(u.size)].filter(Boolean).join(", ");
}

function itemHtml(u) {
  const job = up.jobs.get(u.id), status = u.status || {};
  let line = status.message || "", steps = "", todo = "";
  if (u.stage === "sending" && job) {
    line = job.note || `Sending: ${bytes(u.have)} of ${bytes(u.size)}${leftOver(u, job)}`;
    steps = stepsHtml(0, 100 * u.have / u.size);
    todo = (job.paused ? button("resume", u.id, "Carry on") : button("pause", u.id, "Pause")) + button("cancel", u.id, "Cancel");
  } else if (u.stage === "sending") {
    line = `${bytes(u.have)} of ${bytes(u.size)} is here. If it isn't being sent from somewhere else, choose the same files again to carry on.`;
    todo = button("into-folder", u.id, "Choose the folder") + button("into-files", u.id, "Choose the files") + button("cancel", u.id, "Cancel");
  } else if (u.stage === "ready") {
    line = "All here. Next, the server checks it."; steps = stepsHtml(1, 0); todo = button("cancel", u.id, "Cancel");
  } else if (u.stage === "working") {
    line = u.cancelling ? "Cancelling…" : line || "The server is on it";
    steps = stepsHtml(STEP_AT[status.step] || 1, status.progress || 0);
    todo = u.cancelling ? "" : button("cancel", u.id, "Cancel");
  } else if (u.stage === "stopped") {
    line = line || "This one needs another look.";
    todo = (status.choices || []).slice(0, 3).map((m, n) =>
      `<button type="button" class="pillbtn big" data-up="is" data-n="${n}" data-id="${esc(u.id)}" data-key="is-${n}-${esc(u.id)}">${esc(words(m))}</button>`).join("")
      + (status.choices ? button("ask", u.id, "Search for another") : button("again", u.id, "Try again")) + button("cancel", u.id, "Remove");
  } else {
    if (u.lighter === false) line += `${line ? " " : ""}Its lighter versions for phones come later.`;
    todo = (u.to_name ? button("name", u.id, `Name ${plural(u.to_name, "extra")}`) : "")
      + (status.item && state.moviesPage ? button("open", u.id, "Open") : "");
  }
  return `<li class="up-item"><div class="up-head"><div class="up-what"><h3>${esc(words(u.match) || u.name || "No name yet")}</h3>${
      u.kind === "tv" ? `<ul class="up-episodes">${episodeLines(u.files, namesOf(u)).map(t => `<li>${esc(t)}</li>`).join("")}</ul>` : ""}
      <small class="muted">${esc(whatHtml(u))}</small>${line ? `<p>${esc(line)}</p>` : ""}</div><div class="up-do">${todo}</div></div>${steps}
      ${up.ask && up.ask.id === u.id ? searchHtml(up.ask) : ""}</li>`;
}

function leftOver(u, job) {
  if (!job.rate) return "";
  const secs = (u.size - u.have) / job.rate;
  return `, about ${secs < 90 ? "a minute" : secs < 5400 ? `${Math.round(secs / 60)} minutes` : `${Math.round(secs / 3600)} hours`} left`;
}

// ---- which movie or show (a draft's, or a stopped upload's) -----------------------------

/** The search box and what it found. ``box``: {kind, q, found, busy, error}. */
function searchHtml(box) {
  const list = (box.found || []).map((m, n) => `<li><button type="button" class="up-match" data-up="pick" data-n="${n}" data-key="pick-${n}">
      ${m.poster ? `<img src="/api/uploads/poster/${box.kind}/${m.id}" alt="" loading="lazy" data-drop-broken>` : ""}
      <span><b>${esc(words(m))}</b>${m.item ? ` <em>in the library already</em>` : ""}<small class="muted">${esc(m.overview)}</small></span></button></li>`).join("");
  return `<form class="up-search" data-up-search><input type="search" name="q" data-key="search" value="${esc(box.q)}" placeholder="Its name, and the year if you know it" aria-label="${box.kind === "tv" ? "Search for the show" : "Search for the movie"}">
      <button class="pillbtn big">Search</button></form>
      ${box.busy ? `<p class="muted">Searching…</p>` : box.error ? `<p class="muted">${esc(box.error)}</p>`
    : box.found ? list ? `<ul class="up-matches">${list}</ul>` : `<p class="muted">Nothing has that name.</p>` : ""}`;
}

async function search(box, q) {
  box.q = q; box.busy = true; box.error = ""; box.found = null;
  const asked = box.asked = (box.asked || 0) + 1;
  render();
  let r = null;
  try { r = await api(`/api/uploads/search?kind=${box.kind}&name=${enc(q)}`); }
  catch (e) { if (asked === box.asked) box.error = e.message; }
  if (asked !== box.asked) return null;
  box.busy = false;
  if (r) box.found = r.matches;
  render();
  return r;
}

// ---- "Is this right?" -------------------------------------------------------------------

async function startDraft(files) {
  if (!files.length) return;
  const plan = uploadPlan(files.map(f => ({ path: f.path || f.file.webkitRelativePath || f.file.name, size: f.file.size })));
  if (!plan.files.length) { up.error = "There is no video in what you chose."; render(); up.error = ""; return; }
  const d = up.draft = { files, name: plan.name, kind: plan.kind, rows: plan.files.map(r => ({ ...r, on: true })), match: null, looking: true, error: "" };
  await findFor(d);
}

async function findFor(d) {
  d.match = null; d.looking = false;
  const box = d.box = { kind: d.kind, q: d.name, found: null };
  const r = await search(box, d.name);
  if (up.draft !== d || d.box !== box || !r) return;  // (a movie's answer isn't a show's)
  d.box.q = `${r.title}${r.year ? ` ${r.year}` : ""}` || d.name;
  if (r.sure) choose(d, r.matches[0]); else render();
}

function choose(d, match) {
  d.match = match;
  // (The movie itself is there already: only its extras are new.)
  for (const r of d.rows) if (r.part === "movie") r.on = !match.item;
  render();
}

function draftHtml(d) {
  const m = d.match, on = d.rows.filter(r => r.on), tv = d.kind === "tv";
  const head = m ? `<div class="up-is">${m.poster ? `<img src="/api/uploads/poster/${d.kind}/${m.id}" alt="" data-drop-broken>` : ""}
      <div><h2>${esc(words(m))}</h2><p class="muted">${m.item && !tv ? "The movie is in the library already, so only its extras are ticked." : esc(m.overview)}</p>
      ${button("other", "", tv ? "Pick another show" : "Pick another movie")}</div></div>`
    : `<p>${tv ? "Which show is it?" : "Which movie is it?"}</p>${searchHtml(d.box)}`;
  const kinds = [["movie", "A movie"], ["tv", "TV episodes"]].map(([k, label]) =>
    `<label><input type="radio" name="up-kind" value="${k}" data-key="kind-${k}"${k === d.kind ? " checked" : ""}> ${label}</label>`).join("");
  return `<button type="button" class="pillbtn big" data-up="back">&lsaquo; Back to movies and TV</button><h1>Is this right?</h1>
    <div class="up-kinds" role="radiogroup" aria-label="What it is">${kinds}</div>${head}
    <ul class="up-files${tv ? " tv" : ""}">${d.rows.map((r, n) => rowHtml(r, n, tv)).join("")}</ul>
    ${tv ? "" : `<p class="muted">You can name extras later too.</p>`}
    <div class="up-do up-go"><button type="button" class="primary" data-up="send" data-key="send"${m && on.length ? "" : " disabled"}>Send ${on.length ? bytes(on.reduce((n, r) => n + r.size, 0)) : ""}</button>
      <span class="up-error" role="alert">${esc(d.error)}</span></div>
    <p class="muted">Keep this tab open while it sends. If it closes or the internet drops, choose the same files again and it carries on from there.</p>`;
}

function rowHtml(r, n, tv) {
  const input = (field, label, value, more = "") =>
    `<input data-row="${n}" data-field="${field}" data-key="${field}-${n}" aria-label="${label} of ${esc(r.name)}"${tv ? "" : ` placeholder="${label}"`} value="${esc(value)}"${more}>`;
  const number = (field, label, value) => `<label class="up-number">${label}${input(field, label, value, ' inputmode="numeric"')}</label>`;
  const what = tv ? number("season", "Season", r.season == null ? "" : r.season) + number("episodes", "Episode", (r.episodes || []).join(", "))
    : (r.part === "movie" ? `<b>The movie</b>` : input("title", "Name", r.title || "", ' maxlength="200"'))
      + `<select data-row="${n}" data-field="row" data-key="row-${n}" aria-label="What ${esc(r.name)} is"><option value="movie"${r.part === "movie" ? " selected" : ""}>The movie</option>${ROWS.map(([k, label]) =>
        `<option value="${k}"${r.part === "extra" && r.row === k ? " selected" : ""}>${label}</option>`).join("")}</select>`;
  return `<li><label class="up-tick"><input type="checkbox" data-row="${n}" data-field="on" data-key="on-${n}"${r.on ? " checked" : ""}> <span>${esc(r.name)}<small class="muted">${bytes(r.size)}</small></span></label>${what}</li>`;
}

/** A field of the draft was changed. */
function edit(d, field) {
  const r = d.rows[+field.dataset.row], what = field.dataset.field;
  if (what === "on") r.on = field.checked;
  else if (what === "title") { r.title = field.value; return; }
  else if (what === "season") { r.season = /^\d+$/.test(field.value.trim()) ? +field.value : null; return; }
  else if (what === "episodes") { r.episodes = (field.value.match(/\d+/g) || []).map(Number); return; }
  else if (field.value === "movie") {
    for (const x of d.rows) if (x.part === "movie") Object.assign(x, { part: "extra", title: "", row: "more" });
    r.part = "movie";
  } else Object.assign(r, { part: "extra", title: r.title || "", row: field.value });
  render();
}

async function sendDraft(d) {
  const rows = d.rows.filter(r => r.on);
  const missing = d.kind === "tv" && rows.find(r => r.season == null || !r.episodes.length);
  if (missing) { d.error = `Say which season and episode ${missing.name} is.`; render(); return; }
  d.error = "Starting…"; render();
  const { id, title, year } = d.match;
  const files = rows.map(({ at, name, size, part, title: called, row, season, episodes }) => ({
    name, size, modified: d.files[at].file.lastModified, part,
    ...(part === "episode" ? { season, episodes } : part === "extra" ? { title: called, row } : {}) }));
  let r;
  try { r = await api("/api/uploads", { method: "POST", body: { kind: d.kind, match: { id, title, year }, name: d.name, source: "the website", files } }); }
  catch (e) { d.error = e.message; render(); return; }
  if (up.draft === d) up.draft = null;
  begin(r, rows.map(x => d.files[x.at].file));
  await look();
}

// ---- sending ------------------------------------------------------------------------------

/** Send an upload's files from this tab. ``files``: File objects, in the upload's order. */
function begin({ upload, piece }, files) {
  const old = up.jobs.get(upload.id);
  if (old) old.over = true;
  up.jobs.set(upload.id, { id: upload.id, files, piece, have: upload.files.map(f => f.have || 0), paused: false, note: "Waiting for the one before it", rate: 0, over: false });
  next();
}

/** One upload at a time, in the order they were started. */
let sending = false;
async function next() {
  if (sending) return;
  sending = true;
  try {
    for (let job; (job = [...up.jobs.values()].find(j => !j.paused && !j.over));) {
      try { await send(job); }
      catch (e) { job.paused = true; job.note = e.message; }
      if (job.over && up.jobs.get(job.id) === job) up.jobs.delete(job.id);
      await look();
    }
  } finally { sending = false; }
}

export const sum = async data => crypto.subtle  // (only there on https)
  ? [...new Uint8Array(await crypto.subtle.digest("SHA-256", data))].map(b => b.toString(16).padStart(2, "0")).join("") : sha256(data);

async function send(job) {
  job.note = "";
  let since = Date.now(), sent = 0;
  for (let n = 0; n < job.files.length; n++) {
    const file = job.files[n];
    for (let tries = 0; job.have[n] < file.size;) {
      if (job.paused || job.over) return;
      let data;
      try { data = await file.slice(job.have[n], job.have[n] + job.piece).arrayBuffer(); }
      catch (e) { throw new Error(`${file.name} can't be read any more. Choose the same files again to carry on.`); }
      let res = null, answer = {};
      try {
        res = await fetch(`/api/uploads/${enc(job.id)}/files/${n}?at=${job.have[n]}`, { method: "POST", credentials: "same-origin", body: data,
          signal: AbortSignal.timeout(PIECE_TIME),
          headers: { "X-Requested-With": "fetch", "Content-Type": "application/octet-stream", "X-Piece-SHA256": await sum(data) } });
        answer = await res.json();
      } catch (e) { res = null; }
      if (job.over) return;
      if (res && typeof answer.have === "number") {  // (409 too: the server says where to go on)
        if (res.ok) sent += data.byteLength; else tries++;
        job.have[n] = answer.have; job.note = "";
        if (res.ok) tries = 0;
        const secs = (Date.now() - since) / 1000;
        if (secs > 3) job.rate = sent / secs;
        if (secs > 60) { since = Date.now() - 20000; sent = job.rate * 20; }  // (what it does lately)
        progress(job);
        if (tries < 5) continue;
      }
      if (res && res.status === 401) { showLogin(); throw new Error("Sign in again, then carry on."); }
      if (res && (res.status === 404 || res.status === 410)) { job.over = true; return; }  // (cancelled elsewhere)
      if (res && res.status < 500 && ![408, 409, 422, 429].includes(res.status)) throw new Error(answer.error || "The server didn't take it.");
      const wait = WAITS[Math.min(tries++, WAITS.length - 1)];
      job.note = `${(res && answer.error) || "The connection dropped"}. Trying again…`;
      progress(job);
      await new Promise(done => { job.wake = done; setTimeout(done, wait * 1000); });
      since = Date.now(); sent = 0;
    }
  }
  for (let tries = 0; !job.paused && !job.over; tries++) {
    try { await api(`/api/uploads/${enc(job.id)}/finish`, { method: "POST", body: {} }); job.over = true; }
    catch (e) {
      if (tries >= WAITS.length) throw e;
      await new Promise(done => setTimeout(done, WAITS[tries] * 1000));
    }
  }
}

/** What has gone out since the last look at the list, drawn at once. */
function progress(job) {
  const u = up.data && up.data.uploads.find(x => x.id === job.id);
  if (u) { u.have = job.have.reduce((a, b) => a + b, 0); if (!up.draft) render(); }
}

/** Files chosen again for an upload that stopped partway: the same ones, by name, size and
 * time. (Two folders can each have an "Extra 1.mkv": each file is taken once.) */
async function carryOn(id, chosen) {
  const u = up.data && up.data.uploads.find(x => x.id === id);
  if (!u || !chosen.length) return;
  const left = chosen.map(c => c.file);
  const files = u.files.map(f => {
    const n = left.findIndex(c => c.name === f.name && c.size === f.size && (!f.modified || c.lastModified === f.modified));
    return n < 0 ? undefined : left.splice(n, 1)[0];
  });
  const missing = u.files.filter((f, n) => !files[n] && f.have < f.size);
  if (missing.length) { up.error = `${missing[0].name} isn't among those files, or it has changed.`; render(); up.error = ""; return; }
  // (One that is all here already needs no file: an empty stand-in has nothing left to send.)
  begin({ upload: u, piece: 8 * 1024 * 1024 }, files.map(f => f || new File([], "")));
  render();
}

// ---- what a tap does -------------------------------------------------------------------------

const PICKERS = { folder: "#up-folder", files: "#up-files", "into-folder": "#up-folder", "into-files": "#up-files" };

async function act(t) {
  const what = t.dataset.up, id = t.dataset.id, job = up.jobs.get(id), d = up.draft;
  const u = up.data && up.data.uploads.find(x => x.id === id);
  if (PICKERS[what]) { up.into = what.startsWith("into") ? id : null; $(PICKERS[what]).click(); }
  else if (what === "back") { up.draft = null; await look(); }
  else if (what === "other") { d.match = null; render(); }
  else if (what === "send") await sendDraft(d);
  else if (what === "pick") {
    const box = d ? d.box : up.ask, m = box.found[+t.dataset.n];
    if (d) choose(d, m); else { const of = up.ask.id; up.ask = null; await answer(of, m); }
  } else if (what === "is") await answer(id, u.status.choices[+t.dataset.n]);
  else if (what === "again") await answer(id);
  else if (what === "ask") { up.ask = { id, kind: u.kind, q: "", found: null }; await search(up.ask, words(u.match) || u.name); }
  else if (what === "pause") { job.paused = true; job.note = "Paused"; if (job.wake) job.wake(); render(); }
  else if (what === "resume") { job.paused = false; job.note = ""; next(); render(); }
  else if (what === "open") { closeSections("#movies"); (u.kind === "tv" ? openShows : openMovies)(u.status.item); syncAddress(); }
  else if (what === "name") { closeSections(); openExtras(); }
  else if (what === "cancel") {
    if (t.dataset.sure === undefined && u.stage !== "added") {  // (a second tap says it is meant)
      t.dataset.sure = ""; t.textContent = u.stage === "stopped" ? "Remove it?" : "Cancel it?"; return;
    }
    if (job) { job.over = true; if (job.wake) job.wake(); up.jobs.delete(id); }
    await api(`/api/uploads/${enc(id)}`, { method: "DELETE" });
    await look();
  }
}

async function answer(id, match) {
  await api(`/api/uploads/${enc(id)}/again`, { method: "POST", body: match ? { match: { id: match.id, title: match.title, year: match.year } } : {} });
  await look();
}

/** The files in what was dropped, folders opened: [{path, file}]. */
async function dropped(items) {
  const out = [];
  const walk = async (entry, path) => {
    if (entry.isFile) out.push({ path: path + entry.name, file: await new Promise((ok, no) => entry.file(ok, no)) });
    else {
      const reader = entry.createReader();
      // (A folder's names come a hundred at a time.)
      for (let some; (some = await new Promise((ok, no) => reader.readEntries(ok, no))).length;)
        for (const e of some) await walk(e, `${path}${entry.name}/`);
    }
  };
  // (Taken at once: the list is gone after the first wait.)
  const entries = [...items].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
  for (const e of entries) await walk(e, "");
  return out;
}

setup.push(() => {
  const body = $("#uploads-body");
  const say = e => { up.error = e.message; if (up.draft) up.draft.error = e.message; render(); };
  $("#uploads-open").addEventListener("click", () => { closeSections(); openUploads(); syncAddress(); });
  $("#uploads-close").addEventListener("click", closeUploads);
  body.addEventListener("click", ev => {
    const t = ev.target.closest("[data-up]");
    if (t) act(t).catch(say);
  });
  body.addEventListener("submit", ev => {
    ev.preventDefault();
    const box = up.draft ? up.draft.box : up.ask, q = ev.target.q.value.trim();
    if (box && q) search(box, q);
  });
  body.addEventListener("input", ev => { if (up.draft && ev.target.dataset.row !== undefined && ev.target.type !== "checkbox" && ev.target.tagName === "INPUT") edit(up.draft, ev.target); });
  body.addEventListener("change", ev => {
    const d = up.draft, t = ev.target;
    if (!d) return;
    if (t.name === "up-kind") {
      d.kind = t.value;
      for (const [n, r] of d.rows.entries()) Object.assign(r, d.kind === "tv" ? { part: "episode", season: r.season ?? null, episodes: r.episodes || [] }
        : { part: n ? "extra" : "movie", title: r.title || "", row: r.row || "more" });
      findFor(d);
    } else if (t.dataset.row !== undefined && (t.type === "checkbox" || t.tagName === "SELECT")) edit(d, t);
  });
  for (const id of ["#up-folder", "#up-files"]) $(id).addEventListener("change", ev => {
    const files = [...ev.target.files].map(file => ({ file })), into = up.into;
    ev.target.value = ""; up.into = null;  // (the same folder can be chosen again)
    (into ? carryOn(into, files) : startDraft(files)).catch(say);
  });
  const sheet = $("#uploads");
  for (const kind of ["dragenter", "dragover"]) sheet.addEventListener(kind, ev => {
    ev.preventDefault();
    if (!up.draft) sheet.classList.add("dropping");
  });
  sheet.addEventListener("dragleave", ev => { if (!sheet.contains(ev.relatedTarget)) sheet.classList.remove("dropping"); });
  sheet.addEventListener("drop", ev => {
    ev.preventDefault(); sheet.classList.remove("dropping");
    if (!up.draft) dropped(ev.dataTransfer.items).then(startDraft).catch(say);
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !$("#uploads").hidden) look(); });
  addEventListener("beforeunload", ev => { if ([...up.jobs.values()].some(j => !j.paused && !j.over)) ev.preventDefault(); });
});
