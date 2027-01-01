// manage.js: the admins' Manage page: who sees what, the logins, how the server is doing.
// One of the page's files (browser modules, no build step): main.js loads them all.
// (The logins themselves, and the site's name, are in account.js.)

import {
  CLUTTER_KEYS, KIND_LABELS, MANAGE_TABS, SHARED, SHARING, THEIRS, family, itemKind, moviesOnly, photoShown, seenBy, seesIt,
  setSharing, sharedWith, typeOf
} from "./search.js";
import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { closeSheet, dayWord, loadUsers, openSheet, timeOf } from "./account.js";
import { refresh, showOnly } from "./library.js";
import { countWords } from "./layout.js";
import { syncAddress } from "./address.js";
import { closeSections } from "./nav.js";
import { startPicking } from "./share.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// follow: whose photos are about to be shared with a login by themselves: {login, name (as
// typed), photos (how many that is today; null: not asked yet), busy, error}.
export const mg = { tab: "sharing", session: 0, follow: null };

/** Open the page on one of its tabs (or go to another tab of it). */
export function openManage(tab) {
  const was = !$("#admin").hidden;
  if (was && mg.tab === tab) return;
  mg.tab = tab;
  mg.session++;
  for (const t of MANAGE_TABS) $(`#manage-${t}`).hidden = t !== tab;
  for (const b of document.querySelectorAll("[data-mg-tab]")) {
    b.classList.toggle("on", b.dataset.mgTab === tab);
    b.setAttribute("aria-selected", String(b.dataset.mgTab === tab));
  }
  if (!was) openSheet("#admin");
  if (tab === "sharing") openSharing();
  else if (tab === "logins") { $("#admin-link-box").hidden = true; $("#add-user-msg").textContent = ""; $("#add-user-films").hidden = !state.moviesOn; loadUsers(); }
  else openServer();
  syncAddress();
}
export function closeManage() {
  mg.session++;
  closeSheet("#admin");
  syncAddress();
}

// ---- sharing -------------------------------------------------------------------

function openSharing() {
  $("#movies-for").hidden = !state.moviesOn || state.moviesForAll;  // (once shown, the ticks under Logins say it all)
  $("#movies-for-all").checked = state.moviesForAll;
  $("#movies-for-msg").textContent = "";
  mg.follow = null;
  renderSharing();
  const session = mg.session;
  // (Someone may have been added, or photos turned on, since the library was loaded.)
  api("/api/visibility").then(d => {
    setSharing(d, state.user.username);
    if (session === mg.session) renderSharing();
  }).catch(e => { if (session === mg.session) $("#mg-msg").textContent = e.message; });
}

/** The library was read or filtered again: its numbers may be other ones (photos arrive late). */
export function sharingChanged() { if (!$("#admin").hidden && mg.tab === "sharing") renderSharing(); }

const every = () => state.scenes.concat(state.items);
const isClutter = s => !photoShown(s, new Set(CLUTTER_KEYS));

function renderSharing() {
  const all = every(), clutter = all.filter(isClutter), list = all.filter(s => !isClutter(s));
  const kinds = Object.entries(KIND_LABELS).map(([k, label]) => [label, list.filter(s => typeOf(s) === k)]).filter(([, l]) => l.length);
  const cell = (n, kind, value) => `<td>${n ? `<button type="button" class="link" data-mg-kind="${esc(kind)}" data-mg-shared="${esc(value)}">${n.toLocaleString()}</button>` : `<span class="muted">0</span>`}</td>`;
  const what = `<table class="mg-table"><thead><tr><th scope="col"><span class="mg-sr">Kind</span></th>${SHARED.map(v => `<th scope="col">${v}</th>`).join("")}</tr></thead><tbody>
      ${kinds.map(([label, l]) => `<tr><th scope="row">${label}</th>${SHARED.map(v => cell(l.filter(s => sharedWith(s) === v).length, label, v)).join("")}</tr>`).join("")}</tbody></table>`;
  const theirs = all.filter(s => sharedWith(s) === THEIRS);
  const open = clutter.filter(s => sharedWith(s) !== SHARED[2]).length;
  const people = SHARING.logins.map(u => {
    if (u.movies_only) return `<li data-mg-films="${esc(u.username)}"><b>${esc(u.display_name)}</b><span>Movies and TV shows only</span></li>`;
    const sees = all.filter(s => seesIt(u, s));
    return `<li><b>${esc(u.display_name)}</b><span>${sees.length ? esc(countWords(sees)) : "Nothing yet"}</span>
        ${u.can_watch ? `<small class="muted">Movies and TV shows${state.moviesForAll || u.is_admin ? "" : " in the apps only"}</small>` : ""}
        ${u.is_admin ? `<small class="muted">Manages the site too</small>` : ""}
        ${sees.length ? `<button type="button" class="link" data-mg-shared="${esc(seenBy(u))}">Show</button>` : ""}</li>`;
  }).join("");
  const typing = document.activeElement && document.activeElement.id === "mg-follow-name";
  const waiting = all.filter(s => itemKind(s) === "photo" && !s.owner && sharedWith(s) !== SHARED[2]).length;
  $("#mg-sharing").innerHTML = `
    <section class="mg-box"><h2>What is shared</h2>
      <p class="muted small">Tap a number to see them in the library.</p>
      ${what}
      ${moviesOnly() ? `<p class="muted small">Everyone means everyone in the family. ${esc(moviesOnly())} can only see movies and TV shows, whatever is shared here.</p>` : ""}
      ${theirs.length ? `<p class="muted small">Not counted: ${esc(countWords(theirs))} that others keep private. You see them because you look after the server, and only they can share them. <button type="button" class="link" data-mg-shared="${esc(THEIRS)}">Show</button></p>` : ""}
      ${clutter.length ? `<p class="muted small">Not counted: ${esc(countWords(clutter))} filed as repeats, screenshots and other clutter${open ? `, ${open.toLocaleString()} of them shared` : ""}.</p>` : ""}
      ${state.photosOn && !state.itemsSettled ? `<p class="muted small">Photos are still being gathered.</p>` : ""}
      <p><button type="button" class="primary" data-mg-pick>Pick things to share</button></p>
    </section>
    <section class="mg-box"><h2>What each person sees</h2>
      ${people ? `<ul class="mg-people">${people}</ul>` : `<p class="muted">Nobody else can sign in yet. Add someone under Logins.</p>`}
    </section>
    ${state.photosOn ? `<section class="mg-box"><h2>Photos and phone videos</h2>
      <label class="show-pw"><input type="checkbox" id="mg-photos"${SHARING.photos ? " checked" : ""}> Show the shared ones to the other logins</label>
      <p class="muted small">${SHARING.photos ? "On: the others see what was shared with them, and nothing else."
        : `Off: nobody else sees any, even shared ones, except what someone added themselves and shared. ${waiting ? `${many(waiting, "photo or phone video", "photos and phone videos")} would show once you turn this on.` : "None are shared yet, so turning this on shows nobody anything new."}`}</p>
    </section>` : ""}
    ${state.photosOn && family().some(u => !u.is_admin) ? `<section class="mg-box"><h2>Photos they are in</h2>
      <p class="muted small">Let someone see the photos they are in, new ones too, without picking each one. A photo counts once somebody has confirmed their face in it, not when the site only guesses. Screenshots, documents and repeats are left out, and where you chose who can see a photo, that stays.${SHARING.photos ? "" : " They stay hidden until you turn on the switch above."}</p>
      <ul class="mg-follows">${family().filter(u => !u.is_admin).map(followRow).join("")}</ul>
      <datalist id="mg-follow-names">${state.vocab.names.map(n => `<option value="${esc(n)}">`).join("")}</datalist>
    </section>` : ""}
    <p id="mg-msg" class="login-error" role="status"></p>`;
  if (typing && $("#mg-follow-name")) $("#mg-follow-name").focus();
}

/** A login's row under "Photos they are in". */
function followRow(u) {
  const f = mg.follow && mg.follow.login === u.username ? mg.follow : null, who = esc(u.display_name), login = esc(u.username);
  const off = f && f.busy ? " disabled" : "";
  const error = f && f.error ? `<small class="login-error" role="alert">${esc(f.error)}</small>` : "";
  if (u.follows !== undefined)
    return `<li><b>${who}</b><span>Sees photos of ${u.follows ? esc(u.follows) : "someone you can't see here"}</span>${error}
        <button type="button" class="link" data-mg-unfollow="${login}"${off}>Stop</button></li>`;
  if (!f) return `<li><b>${who}</b><span class="muted">Only what you pick for them</span>
        <button type="button" class="link" data-mg-follow="${login}">Share photos of ${who}…</button></li>`;
  if (f.photos === null) return `<li><b>${who}</b><form id="mg-follow-form" class="mg-follow">
        <label for="mg-follow-name">Who is ${who} in the photos?</label>
        <input id="mg-follow-name" list="mg-follow-names" autocomplete="off" value="${esc(f.name)}" required>
        <button type="submit" class="primary"${off}>Next</button><button type="button" class="pillbtn" data-mg-follow-no>Cancel</button></form>${error}</li>`;
  return `<li><b>${who}</b><div class="mg-follow"><span>${f.photos ? `${who} will see ${many(f.photos, "more photo or video", "more photos and videos")} of ${esc(f.name)} right away` : `No more photos of ${esc(f.name)} to share today`}, and new ones once their face is confirmed.</span>
        <button type="button" class="primary" data-mg-follow-yes${off}>Yes, share</button><button type="button" class="pillbtn" data-mg-follow-no>Cancel</button></div>${error}</li>`;
}

/** Ask the server about the row being filled in (or stop sharing with a login), and draw what it says. */
async function follow(f, body, then) {
  mg.follow = Object.assign(f, { busy: true, error: "" });
  renderSharing();
  try { then(await api("/api/photo-follow", { method: "POST", body: { login: f.login, ...body } })); }
  catch (e) { f.error = e.message; }
  f.busy = false;
  if (!$("#admin").hidden && mg.tab === "sharing") renderSharing();
}
function followed(d) {
  setSharing(d.sharing, state.user.username);
  mg.follow = null;
  refresh(false);
}

/** The library with these filters, and nothing in front of it. */
function showLibrary(picked) {
  closeManage(); closeSections();
  // (The numbers count blank tape; for one person, clutter too: what they see is what it says.)
  $("#blank").checked = state.scenes.some(s => s.blank);
  state.hideCls = new Set(picked.kinds ? CLUTTER_KEYS : []);
  showOnly(picked);
}

// ---- server --------------------------------------------------------------------

function openServer() {
  $("#mg-server").innerHTML = `<p class="muted ploading">Asking the server…</p>`;
  $("#mg-read").innerHTML = "";
  return loadServer();
}

async function loadServer() {
  const session = mg.session;
  let d;
  try { d = await api("/api/admin/status"); }
  catch (e) { if (session === mg.session) $("#mg-server").innerHTML = `<p class="muted">${esc(e.message)}</p>`; return; }
  if (session !== mg.session) return;
  renderServer(d);
  // (Counted over the whole library, so it comes after the rest, and nothing waits for it.)
  let read;
  try { read = await api("/api/admin/understanding"); }
  catch (e) { read = { error: e.message }; }
  if (session === mg.session) renderRead(read);
}

const READ = { described: "A description", speech: "What was said", looking: "What happens, moment by moment",
  dates: "The date on the tape", sorting: "Sorted: good photo or clutter", faces: "Faces", text: "Typed words" };
const READ_KINDS = { tape: "Tape videos", clip: "Phone videos", photo: "Photos", document: "Documents" };

/** How much of the library each tool has read, from the record they share. */
function renderRead(d) {
  if (!d.error && !d.readers.length) return;  // (there is no record yet)
  const kinds = Object.keys(READ_KINDS).filter(k => (d.readers || []).some(r => r.kinds[k]));
  const cell = (c, kind) => !c ? `<td class="none"><span class="muted" aria-hidden="true">–</span><span class="mg-sr">Not for these</span></td>`
    : `<td data-kind="${READ_KINDS[kind]}"><b>${c.read.toLocaleString()}</b> <span class="muted">of ${c.total.toLocaleString()}</span>${
      c.nothing ? `<small class="muted">${c.nothing.toLocaleString()} had none</small>` : ""}${
      c.failed ? `<small class="mg-bad">${c.failed.toLocaleString()} failed</small>` : ""}</td>`;
  $("#mg-read").innerHTML = `<section class="mg-box"><h2>What has been read</h2>
      ${d.error ? `<p class="mg-bad">${esc(d.error)}</p>` : `
      <p class="muted small">How much of the library the server's tools have looked at or listened to so far.</p>
      <table class="mg-table mg-readers"><thead><tr><th scope="col"><span class="mg-sr">What</span></th>${
        kinds.map(k => `<th scope="col">${READ_KINDS[k]}</th>`).join("")}</tr></thead><tbody>
        ${d.readers.map(r => `<tr><th scope="row">${esc(READ[r.reader] || r.reader)}</th>${kinds.map(k => cell(r.kinds[k], k)).join("")}</tr>`).join("")}
      </tbody></table>
      <p class="muted small">${d.warming ? "The photos are still being counted: look again in a minute. " : ""}${
        d.at ? `Brought together ${esc(when(d.at).replace(/^(Today|Yesterday)/, w => w.toLowerCase()))}.` : ""}</p>`}</section>`;
}

const many = (n, one, more = `${one}s`) => `${n.toLocaleString()} ${n === 1 ? one : more}`;
/** Bytes as a disk is sold: 1 TB = 1,000 GB. */
const size = n => n >= 1e12 ? `${(n / 1e12).toFixed(1)} TB` : n >= 1e9 ? `${Math.round(n / 1e9)} GB` : `${Math.max(1, Math.round(n / 1e6))} MB`;
const when = ts => `${dayWord(ts)}, ${timeOf(ts)}`;
const listed = l => l.length > 1 ? `${l.slice(0, -1).join(", ")} and ${l[l.length - 1]}` : l[0] || "";
const JOB = { ok: "Fine", running: "Running now", failed: "Something went wrong", stopped: "Stopped partway", late: "Late", unknown: "No word from it" };

function renderServer(d) {
  const [first, ...rest] = d.disks.filter(x => !x.own), own = d.disks.find(x => x.own);
  const disk = (x, name, note = "") => {
    const low = x.free < Math.min(x.total / 10, 100e9);
    return `<div class="mg-disk${low ? " low" : ""}"><div><b>${esc(name)}</b><span>${size(x.free)} free of ${size(x.total)}</span></div>
        <progress max="100" value="${Math.round(100 * x.used / x.total)}" aria-label="${esc(name)}: how full"></progress>
        <small class="muted">${esc(note)} ${low ? "Getting full." : ""}</small></div>`;
  };
  const b = d.backup, busy = d.busy, up = busy.uploads, now = [];
  for (const t of busy.streams) now.push(`Making the light versions of ${esc(t)}`);
  for (const t of busy.copies) now.push(`Making a phone copy of ${esc(t)}`);
  if (busy.copies_waiting) now.push(`${many(busy.copies_waiting, "phone copy", "phone copies")} waiting to be made`);
  if (up.sending) now.push(`${many(up.sending, "upload")} being sent`);
  if (up.working) now.push(`${many(up.working, "upload")} being checked and added`);
  if (up.ready) now.push(`${many(up.ready, "upload")} waiting to be added${busy.importer && busy.importer.note ? `: ${esc(busy.importer.note)}` : ""}`);
  if (up.stopped) now.push(`<b>${many(up.stopped, "upload")} stopped: look at Add movies and TV</b>`);
  const f = busy.faces;
  if (f && f.waiting) now.push(f.trouble ? `<b>Faces in ${many(f.waiting, "new photo")} are not looked for: ${esc(f.trouble)}</b>` : `Looking for faces in ${many(f.waiting, "new photo")}`);
  if (f && f.failed) now.push(`${many(f.failed, "new photo")} could not be opened to look for faces`);
  for (const j of d.jobs) if (j.state === "running") now.push(esc(j.name));
  $("#mg-server").innerHTML = `
    <section class="mg-box"><h2>Space left</h2>
      ${first ? disk(first, d.storage, `Holds the ${listed(first.holds)}.`) : ""}
      ${rest.map(x => disk(x, `${d.storage}: ${listed(x.holds)}`, "Maybe part of the space above, with a limit of its own.")).join("")}
      ${own ? disk(own, "The server's own disk") : ""}
      ${d.away.length ? `<p class="mg-bad">No answer from where the ${esc(listed(d.away))} are kept.</p>` : ""}
    </section>
    ${b ? `<section class="mg-box"><h2>Last backup</h2>
      ${b.away ? `<p class="mg-bad">The backups can't be reached right now.</p>`
        : `<p><b${b.late ? ` class="mg-bad"` : ""}>${esc(when(b.at))}</b> · ${many(b.copies, "file")}, ${size(b.bytes)}</p>
      <p class="muted small">Names, dates, faces and who can see what, not the videos and photos themselves. ${b.late ? "It should have run again by now." : ""}</p>`}</section>` : ""}
    <section class="mg-box"><h2>Being worked on now</h2>
      ${now.length ? `<ul class="mg-list">${now.map(t => `<li>${t}</li>`).join("")}</ul>` : `<p class="muted">Nothing at the moment.</p>`}
      ${state.uploadsOn ? `<p><button type="button" class="link" data-mg-uploads>Open Add movies and TV</button></p>` : ""}
    </section>
    ${d.jobs.length ? `<section class="mg-box"><h2>Regular jobs</h2>
      <ul class="mg-jobs">${d.jobs.map(j => `<li><b>${esc(j.name)}</b>
        <span class="${["failed", "stopped", "late"].includes(j.state) ? "mg-bad" : "muted"}">${JOB[j.state] || JOB.unknown}</span>
        <small class="muted">${j.started ? `${j.state === "running" ? "Since" : "Last run"} ${esc(when(j.started).replace(/^(Today|Yesterday)/, w => w.toLowerCase()))}` : ""}</small></li>`).join("")}</ul></section>` : ""}
    <p class="muted small">As of ${esc(timeOf(Date.now() / 1000))}. <button type="button" class="link" data-mg-again>Look again</button></p>`;
}

setup.push(() => {
  $("#admin-open").addEventListener("click", () => { closeSections(); openManage("sharing"); });
  $("#admin-close").addEventListener("click", closeManage);
  $("#admin").addEventListener("click", ev => {
    const t = ev.target.closest("[data-mg-tab], [data-mg-shared], [data-mg-pick], [data-mg-again], [data-mg-uploads],"
      + " [data-mg-follow], [data-mg-unfollow], [data-mg-follow-yes], [data-mg-follow-no]");
    if (!t) return;
    const ds = t.dataset;
    if (ds.mgFollow) {
      mg.follow = { login: ds.mgFollow, name: "", photos: null, busy: false, error: "" };
      renderSharing();
      $("#mg-follow-name").focus();
      return;
    }
    if (ds.mgUnfollow) { follow({ login: ds.mgUnfollow }, { name: null }, followed); return; }
    if (ds.mgFollowYes !== undefined) { follow(mg.follow, { name: mg.follow.name }, followed); return; }
    if (ds.mgFollowNo !== undefined) { mg.follow = null; renderSharing(); return; }
    if (ds.mgTab) openManage(ds.mgTab);
    else if (ds.mgShared) showLibrary({ shared: [ds.mgShared], ...(ds.mgKind && { kinds: [ds.mgKind] }) });
    else if (ds.mgPick !== undefined) { closeManage(); closeSections(); showOnly({}); startPicking(); }
    else if (ds.mgUploads !== undefined) { closeManage(); $("#uploads-open").click(); }
    else { t.disabled = true; loadServer(); }
  });
  $("#admin").addEventListener("input", ev => { if (ev.target.id === "mg-follow-name") mg.follow.name = ev.target.value; });
  $("#admin").addEventListener("submit", ev => {
    if (ev.target.id !== "mg-follow-form") return;
    ev.preventDefault();
    const f = mg.follow;
    follow(f, { name: f.name, dry: true }, d => { f.photos = d.photos; });
  });
  $("#admin").addEventListener("change", async ev => {
    if (ev.target.id !== "mg-photos") return;
    const box = ev.target, on = box.checked;
    box.disabled = true;
    let said = "";
    try {
      SHARING.photos = (await api("/api/photo-settings", { method: "POST", body: { family: on } })).family_on;
      refresh(false);
    } catch (e) { said = e.message; }
    renderSharing();
    $("#mg-msg").textContent = said || "Saved.";
  });
});
