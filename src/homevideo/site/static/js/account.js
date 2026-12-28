// account.js: welcome links, the account sheet, Recent changes, Report a problem, logins (admins).
// One of the page's files (browser modules, no build step): main.js loads them all.

import { accountWho } from "./whoami.js";
import { $, enc, esc, state } from "./core.js";
import { api, showLogin, start } from "./session.js";
import { load, loadItems, replaceOthers, setPlayList } from "./library.js";
import { closeScene, openScene } from "./video.js";
import { openDialogs, syncAddress } from "./address.js";
import { openPeople, plural, pp } from "./people.js";
import { openTree, tr } from "./tree.js";
import { closeSections } from "./nav.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- welcome links ----

let welcomeToken = null;

export async function showWelcome(token) {
  welcomeToken = token;
  $("#app").hidden = true; $("#login").hidden = true; $("#welcome").hidden = false;
  try {
    const r = await api(`/api/invite/${enc(token)}`);
    $("#welcome-title").textContent = `Welcome, ${r.display_name.split(" ")[0]}!`;
    $("#welcome-username").textContent = r.username;
    if (r.movies_only) $("#welcome-what").textContent = "Movies and TV shows to watch.";
    $("#welcome-form").username.value = r.username;
    $("#welcome-form").hidden = false; $("#welcome-bad").hidden = true;
    $("#welcome-form").password.focus();
  } catch (e) {
    $("#welcome-form").hidden = true; $("#welcome-bad").hidden = false;
  }
}

setup.push(() => {
  document.addEventListener("change", ev => {  // "Show password", signing in and choosing one
    if (ev.target.matches("[data-show-pw]")) ev.target.closest("form").password.type = ev.target.checked ? "text" : "password";
  });
  $("#welcome-form").addEventListener("submit", async ev => {
    ev.preventDefault();
    $("#welcome-error").textContent = "";
    try {
      const r = await api(`/api/invite/${enc(welcomeToken)}`, { method: "POST",
        body: { password: ev.target.password.value } });
      ev.target.password.value = ""; welcomeToken = null;
      $("#welcome").hidden = true;
      state.user = r.user; start(true);
    } catch (e) { $("#welcome-error").textContent = e.message; }
  });
  $("#welcome-signin").addEventListener("click", () => { $("#welcome").hidden = true; showLogin(); });
});

// ---- account ----

export function openSheet(id) {
  closeScene(false);
  $(id).hidden = false; document.body.classList.add("noscroll");
}
export function closeSheet(id) {
  $(id).hidden = true; document.body.classList.remove("noscroll");
  if (id === "#tree") tr.session++;  // a tree still loading has nowhere to draw
}

setup.push(() => {
  $("#account-open").addEventListener("click", () => {
    $("#password-form").reset(); $("#password-msg").textContent = "";
    $("#password-form").username.value = state.user.username;
    openSheet("#account"); accountWho();
  });
  $("#account-close").addEventListener("click", () => closeSheet("#account"));
});

// ---- recent changes (with Undo), and "Report a problem" ------------------------
// Editors see what they changed lately; admins see everyone's, and the problems
// family members reported. Undo here is the same Undo offered right after a
// change, so a mistake noticed a day later can still be taken back.
const ch = { list: [], more: false, next: "", login: "", tab: "changes", reports: [], open: 0, logins: null, session: 0 };

function showProblemCount() {
  $("#changes-n").hidden = !ch.open;
  $("#changes-n").textContent = ch.open ? `${plural(ch.open, "problem")}` : "";
}
export async function countProblems() {
  if (!state.user.is_admin) return;
  try { const r = await api("/api/reports"); ch.reports = r.reports; ch.open = r.open; } catch { return; }
  showProblemCount();
}

export function openChanges() {
  openSheet("#changes");
  ch.tab = "changes"; ch.list = []; ch.more = false; ch.next = "";
  $("#changes-msg").textContent = "";
  $("#changes-body").innerHTML = `<p class="muted ploading">Loading…</p>`;
  syncAddress();
  return loadChanges(false);
}
export function closeChanges() {
  ch.session++;
  closeSheet("#changes");
  syncAddress();
}

async function loadChanges(older) {
  const session = ++ch.session;
  const q = new URLSearchParams({ limit: "60" });
  if (ch.login) q.set("login", ch.login);
  if (older && ch.next) q.set("before", ch.next);  // (where the page above ended)
  let d, r = null;
  try {
    d = await api(`/api/changes?${q}`);
    if (state.user.is_admin && !older) r = await api("/api/reports");
  } catch (e) {
    if (session === ch.session) $("#changes-body").innerHTML = `<p class="muted changes-none">${esc(e.message)}</p>`;
    return;
  }
  if (session !== ch.session) return;  // closed, or asked for again, meanwhile
  ch.list = older ? ch.list.concat(d.changes) : d.changes;
  ch.more = d.more; ch.next = d.next || ""; ch.logins = d.logins || null;
  if (r) { ch.reports = r.reports; ch.open = r.open; showProblemCount(); }
  renderChanges();
}

export const dayWord = ts => {
  const d = new Date(ts * 1000), now = new Date();
  const days = Math.round((new Date(now.getFullYear(), now.getMonth(), now.getDate())
    - new Date(d.getFullYear(), d.getMonth(), d.getDate())) / 86400000);
  return days === 0 ? "Today" : days === 1 ? "Yesterday"
    : d.toLocaleDateString(undefined, { weekday: "long", month: "long", day: "numeric", year: d.getFullYear() === now.getFullYear() ? undefined : "numeric" });
};
export const timeOf = ts => new Date(ts * 1000).toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });

function renderChanges() {
  const admin = state.user.is_admin;
  $("#changes-title").textContent = admin ? "Recent changes" : "Your recent changes";
  $("#changes-who").hidden = !(admin && ch.logins && ch.tab === "changes");
  if (admin && ch.logins) {
    $("#changes-login").innerHTML = `<option value="">everyone</option>` + ch.logins.map(u =>
      `<option value="${esc(u.username)}"${u.username === ch.login ? " selected" : ""}>${esc(u.name)}</option>`).join("");
  }
  $("#changes-tabs").hidden = !admin;
  if (admin) {
    $("#changes-tabs").innerHTML = [["changes", "Changes", ""], ["problems", "Reported problems", ch.open || ""]].map(([k, label, n]) =>
      `<button type="button" role="tab" class="ptab${ch.tab === k ? " on" : ""}" aria-selected="${ch.tab === k}" data-ch-tab="${k}">${label}${n ? ` <em>${n}</em>` : ""}</button>`).join("");
  }
  const body = $("#changes-body");
  if (ch.tab === "problems") {
    body.innerHTML = ch.reports.map(r => `<div class="change${r.done_at ? " undone" : ""}">
          <div class="change-what change-text">${esc(r.text)}</div>
          <div class="change-meta"><span>${esc(r.display_name || r.username)}</span><span>${esc(dayWord(r.created_at))}, ${esc(timeOf(r.created_at))}</span>
            <span>${/Mobi|iPhone|Android/.test(r.agent) ? "on a phone" : "on a computer"}</span>
            ${r.address ? `<a class="link" href="#${esc(r.address)}" data-ch-where>Open where they were</a>` : ""}</div>
          <div class="change-do"><button type="button" class="pillbtn" data-ch-done="${r.id}" data-on="${r.done_at ? "" : "1"}">${r.done_at ? "Not done after all" : "Done"}</button></div>
        </div>`).join("") || `<p class="muted changes-none">Nobody has reported a problem.</p>`;
    return;
  }
  let day = "";
  const rows = ch.list.map((c, i) => {
    const d = dayWord(c.at), head = d !== day ? `<h3 class="changes-day">${esc(d)}</h3>` : "";
    day = d;
    const go = c.scene ? `<button type="button" class="link" data-ch-scene="${esc(c.scene)}">Open the video</button>`
      : c.tree !== undefined ? `<button type="button" class="link" data-ch-tree="${esc(c.tree)}">Open the tree</button>`
      : c.person ? `<button type="button" class="link" data-ch-person="${esc(c.person)}">Open ${esc(c.person)}</button>` : "";
    return `${head}<div class="change${c.undone ? " undone" : ""}">
          <div class="change-what">${esc(c.what)}</div>
          <div class="change-meta">${admin ? `<span>${esc(c.by)}</span>` : ""}<span>${esc(timeOf(c.at))}</span>${go}</div>
          <div class="change-do">${c.undo ? `<button type="button" class="pillbtn" data-ch-undo="${i}">Undo</button>` : `<span class="muted small">Undone</span>`}</div>
        </div>`;
  });
  body.innerHTML = rows.join("") || `<p class="muted changes-none">${ch.login ? "No changes by this login yet." : admin ? "Nothing has been changed yet." : "You haven't changed anything yet."}</p>`;
  if (ch.more) body.insertAdjacentHTML("beforeend", `<p class="changes-none"><button type="button" class="pillbtn" data-ch-older>Show older changes</button></p>`);
}

async function undoChange(c) {
  $("#changes-msg").textContent = "";
  let res;
  try {
    res = c.undo.batch ? await api("/api/faces/undo", { method: "POST", body: { batch: c.undo.batch, scene: c.scene || "" } })
      : await api("/api/changes/undo", { method: "POST", body: { edits: c.undo.edits } });
  } catch (e) { $("#changes-msg").textContent = e.message; return; }
  // Everything the change had reached is fresh again: the videos, People, the tree.
  replaceOthers([...(res.scenes || []), ...(res.scene ? [res.scene] : []), ...(res.others || [])]);
  if (res.items_changed) loadItems();
  pp.dirty = true; pp.list = null; tr.data = null; pp.grouped = false;
  $("#changes-msg").textContent = "Undone.";
  const keep = ch.list.length;
  await loadChanges(false);
  // (Still looking at older ones: keep as many on the page as there were.)
  while (ch.more && ch.list.length < keep && !$("#changes").hidden) await loadChanges(true);
}

setup.push(() => {
  $("#changes-open").addEventListener("click", () => { closeSections(); openChanges(); });
  $("#changes-close").addEventListener("click", closeChanges);
  $("#changes-login").addEventListener("change", ev => { ch.login = ev.target.value; loadChanges(false); });
  $("#changes").addEventListener("click", async ev => {
    const t = ev.target.closest("[data-ch-tab], [data-ch-undo], [data-ch-older], [data-ch-scene], [data-ch-person], [data-ch-tree], [data-ch-done], [data-ch-where]");
    if (!t) return;
    const ds = t.dataset;
    if (ds.chTab) { ch.tab = ds.chTab; renderChanges(); }
    else if (ds.chOlder !== undefined) { t.disabled = true; await loadChanges(true); }
    else if (ds.chUndo) { t.disabled = true; await undoChange(ch.list[+ds.chUndo]); }
    else if (ds.chScene) {
      if (!state.byId.has(ds.chScene)) { $("#changes-msg").textContent = "That video isn't in the library any more."; return; }
      closeChanges(); setPlayList(null); openScene(ds.chScene);
    }
    else if (ds.chPerson) { closeChanges(); openPeople({ name: ds.chPerson }); }
    else if (ds.chTree !== undefined) { closeChanges(); openTree(ds.chTree || undefined); }
    else if (ds.chWhere !== undefined) closeChanges();  // (the link itself goes there)
    else if (ds.chDone) {
      try {
        const r = await api(`/api/reports/${ds.chDone}`, { method: "POST", body: { done: !!ds.on } });
        ch.open = r.open;
        const row = ch.reports.find(x => x.id === +ds.chDone);
        if (row) row.done_at = ds.on ? Date.now() / 1000 : null;
        showProblemCount(); renderChanges();
      } catch (e) { $("#changes-msg").textContent = e.message; }
    }
  });
});

let reportFrom = "";
setup.push(() => {
  // (The menu's entry, and the line under a video: anything marked data-report.)
  document.addEventListener("click", ev => {
    if (!ev.target.closest("[data-report]")) return;
    reportFrom = location.hash.slice(1);  // where they were when it went wrong
    $("#report-form").reset(); $("#report-msg").textContent = "";
    $("#report-form").hidden = false; $("#report-thanks").hidden = true;
    // (Over whatever is open, a video included: that is what the report is about.)
    $("#report").hidden = false; document.body.classList.add("noscroll");
    $("#report-form").text.focus();
  });
  for (const id of ["#report-close", "#report-done"]) $(id).addEventListener("click", () => {
    $("#report").hidden = true;
    if (!openDialogs()) document.body.classList.remove("noscroll");
  });
  $("#report-form").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target, text = f.text.value.trim();
    if (!text) { f.text.focus(); return; }
    try { await api("/api/reports", { method: "POST", body: { text, address: reportFrom } }); }
    catch (e) { $("#report-msg").textContent = e.message; return; }
    f.hidden = true; $("#report-thanks").hidden = false;
    countProblems();
  });
  $("#password-form").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target;
    try {
      await api("/api/password", { method: "POST", body: { current: f.current.value, new: f.new.value } });
      f.reset(); f.username.value = state.user.username;
      $("#password-msg").textContent = "Done: your password is changed.";
    } catch (e) { $("#password-msg").textContent = e.message; }
  });
});

// ---- people (admins) ----

const day = t => new Date(t * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });

function userStatus(u) {
  if (u.disabled) return "Turned off: can't sign in";
  const link = u.invite_expires ? ` · welcome link works until ${day(u.invite_expires)}` : "";
  if (!u.has_password) return `Hasn't chosen a password yet${link}`;
  return (u.last_login ? `Last signed in ${day(u.last_login)}` : "Hasn't signed in yet") + link;
}

function renderUsers(users) {
  const self = state.user.username;
  $("#admin-users").className = "users";
  $("#admin-users").innerHTML = users.map(u => `
      <div class="user-row${u.disabled ? " off" : ""}" data-user="${esc(u.username)}">
        <div class="user-head"><b>${esc(u.display_name)}</b><span class="muted">signs in as ${esc(u.username)}</span></div>
        <div class="muted small">${esc(userStatus(u))}</div>
        <div class="user-flags">
          <label><input type="checkbox" data-flag="can_edit" ${u.can_edit && !u.movies_only ? "checked" : ""} ${u.movies_only ? "disabled" : ""}> Can edit</label>
          <label><input type="checkbox" data-flag="is_admin" ${u.is_admin ? "checked" : ""} ${u.username === self || u.movies_only ? "disabled" : ""}> Can manage people</label>
          ${"can_watch" in u ? `<label><input type="checkbox" data-flag="can_watch" ${u.can_watch ? "checked" : ""} ${u.movies_only ? "disabled" : ""}> Movies and TV shows</label>` : ""}
          ${"movies_only" in u && !u.is_admin ? `<label><input type="checkbox" data-flag="movies_only" ${u.movies_only ? "checked" : ""}> Movies and TV shows only</label>` : ""}
        </div>
        ${u.movies_only ? `<p class="muted small">Sees nothing of the family's: no videos, photos, documents, people or trees, not even what is shared with everyone.</p>` : ""}
        <div class="user-actions">
          ${u.disabled ? "" : `<button type="button" class="${u.has_password ? "" : "primary"}" data-invite>${u.has_password ? "Make a password-reset link" : "Make a welcome link"}</button>`}
          ${u.username === self ? "" : `<button type="button" data-toggle-off>${u.disabled ? "Turn on" : "Turn off"}</button>`}
        </div>
      </div>`).join("");
}

export async function loadUsers() {
  try { renderUsers((await api("/api/admin/users")).users); }
  catch (e) { $("#admin-users").textContent = e.message; }
}

// A button that's working says so and can't be pressed twice (a busy
// server can take a few seconds to answer).
async function busy(button, label, work) {
  if (!button || button.disabled) return;
  const was = button.textContent;
  button.disabled = true; button.textContent = label; button.setAttribute("aria-busy", "true");
  try { return await work(); }
  finally { button.disabled = false; button.textContent = was; button.removeAttribute("aria-busy"); }
}

function showLink(user, link) {
  const box = $("#admin-link-box");
  const first = user.display_name.split(" ")[0];
  box.innerHTML = `
      <div><b>Link for ${esc(user.display_name)}</b> <span class="muted small">works once, for 14 days. Any older link for ${esc(first)} stops working.</span></div>
      <input readonly id="admin-link" value="${esc(link)}" aria-label="Link">
      <div class="user-actions"><button type="button" class="primary" id="admin-copy">Copy link</button>
      ${navigator.share ? '<button type="button" id="admin-share">Share…</button>' : ""}</div>`;
  box.hidden = false;
  box.scrollIntoView({ block: "nearest" });
}

setup.push(() => {
  $("#admin").addEventListener("change", async ev => {
    const flag = ev.target.dataset.flag;
    if (!flag) return;
    const name = ev.target.closest("[data-user]").dataset.user;
    try { await api(`/api/admin/users/${enc(name)}`, { method: "PATCH", body: { [flag]: ev.target.checked } }); }
    catch (e) { ev.target.checked = !ev.target.checked; $("#add-user-msg").textContent = e.message; }
    loadUsers();
    if (flag === "movies_only") load(true).catch(() => {});  // (who "everyone" is, everywhere on the page)
  });
  $("#admin").addEventListener("click", async ev => {
    const t = ev.target.closest("button");
    if (!t) return;
    if (t.id === "admin-copy") {
      const input = $("#admin-link");
      try { await navigator.clipboard.writeText(input.value); t.textContent = "Copied"; }
      catch (e) { input.select(); }
      return;
    }
    if (t.id === "admin-share") {
      navigator.share({ title: document.title, url: $("#admin-link").value }).catch(() => {});
      return;
    }
    const row = t.closest("[data-user]");
    if (!row) return;
    const name = row.dataset.user;
    if (t.disabled) return;
    try {
      if (t.dataset.invite !== undefined) {
        const r = await busy(t, "Making the link…", () => api(`/api/admin/users/${enc(name)}/invite`, { method: "POST" }));
        if (r) showLink(r.user, r.link);
      } else if (t.dataset.toggleOff !== undefined) {
        const off = t.textContent.trim() === "Turn off";
        await busy(t, off ? "Turning off…" : "Turning on…",
          () => api(`/api/admin/users/${enc(name)}`, { method: "PATCH", body: { disabled: off } }));
      } else return;
    } catch (e) { $("#add-user-msg").textContent = e.message; }
    loadUsers();
  });
  $("#movies-for-all").addEventListener("change", async ev => {
    const box = ev.target;
    box.disabled = true; $("#movies-for-msg").textContent = "";
    try {
      state.moviesForAll = (await api("/api/site", { method: "POST", body: { movies_for_all: box.checked } })).movies_for_all;
      $("#movies-for-msg").textContent = "Saved.";
    } catch (e) { $("#movies-for-msg").textContent = e.message; }
    box.checked = state.moviesForAll; box.disabled = false;
  });
  // The site's name (admins): shown on every page and under the home-screen icon.
  {
    const form = $("#site-name-form");
    // (The fields hold only what an admin typed; the page fills them in. A
    // blank title keeps following the family name.)
    form.addEventListener("submit", async ev => {
      ev.preventDefault();
      $("#site-name-msg").textContent = "";
      try {
        await busy(form.querySelector("button[type=submit]"), "Saving…",
          () => api("/api/site", { method: "POST", body: {
            title: form.site_title.value, short: form.site_short.value,
            family: form.site_family.value, contact: form.site_contact.value } }));
      } catch (e) { $("#site-name-msg").textContent = e.message; return; }
      location.reload();  // the name is in the page itself
    });
  }

  $("#add-user-form").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target, btn = f.querySelector("button[type=submit]");
    if (btn.disabled) return;  // already adding: a second press would say "already exists"
    $("#add-user-msg").textContent = "";
    try {
      await busy(btn, "Adding…", async () => {
        const r = await api("/api/admin/users", { method: "POST", body: {
          display_name: f.display_name.value, username: f.username.value, can_edit: f.can_edit.checked, movies_only: f.movies_only.checked } });
        btn.textContent = "Making the link…";
        const inv = await api(`/api/admin/users/${enc(r.user.username)}/invite`, { method: "POST" });
        f.reset(); delete f.username.dataset.touched;
        showLink(inv.user, inv.link); loadUsers();
      });
    } catch (e) { $("#add-user-msg").textContent = e.message; }
  });
  $("#add-user-form").display_name.addEventListener("input", ev => {
    const u = $("#add-user-form").username;
    if (!u.dataset.touched) u.value = ev.target.value.trim().split(/\s+/)[0].toLowerCase().replace(/[^a-z0-9._-]/g, "");
  });
  $("#add-user-form").username.addEventListener("input", ev => { ev.target.dataset.touched = "1"; });
});
