// deleted.js: Recently deleted: what this login deleted, to put back or to delete for good.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// Deleting itself is asked where "who can see this" is said (mine.js). The server:
// homevideo.site.added.

import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import { closeSheet, openSheet } from "./account.js";
import { syncAddress } from "./address.js";
import { closeSections } from "./nav.js";
import { loadItems } from "./library.js";
import { fetchCollections } from "./albums.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// items: as the server lists them (null while asked for). sure: the one asked about.
export const dl = { items: null, sure: "", busy: false, error: "", session: 0 };

export async function openDeleted() {
  const mine = ++dl.session;
  Object.assign(dl, { items: null, sure: "", busy: false, error: "" });
  openSheet("#deleted");
  render();
  let items = [], error = "";
  try { ({ items } = await api("/api/deleted")); } catch (e) { error = e.message; }
  if (dl.session !== mine) return;
  Object.assign(dl, { items, error });
  render();
}
function closeDeleted() {
  dl.session++;
  closeSheet("#deleted"); syncAddress();
}

function left(until) {
  const days = Math.ceil((until - Date.now() / 1000) / 86400);
  return days < 1 ? "Goes for good today" : `Goes for good in ${days} day${days === 1 ? "" : "s"}`;
}

function render() {
  const off = dl.busy ? ` disabled aria-busy="true"` : "";
  const row = i => {
    const what = { image: "photo", video: "video" }[i.kind] || "document";
    return `<li><span class="dl-pic">${what === "document" ? `<i aria-hidden="true">📄</i>` : `<img src="/media/deleted/${enc(i.key)}" alt="" loading="lazy">`}</span>
      <span class="dl-t"><b>${esc(i.name)}</b><small>${esc(left(i.until))}</small></span>
      ${dl.sure === i.key ? `<span class="dl-sure"><b>Delete this ${what} for good? Nobody can get it back.</b>
        <button type="button" class="pillbtn dl-gone" data-dl="erase" data-key="${esc(i.key)}"${off}>Yes, for good</button><button type="button" class="pillbtn" data-dl="no"${off}>No, keep it</button></span>`
      : `<span class="dl-do"><button type="button" class="primary" data-dl="back" data-key="${esc(i.key)}"${off}>Put it back</button><button type="button" class="pillbtn" data-dl="sure" data-key="${esc(i.key)}"${off}>Delete for good</button></span>`}</li>`;
  };
  $("#deleted-body").innerHTML = `<div class="add-page"><h2>Recently deleted</h2>
    ${dl.error ? `<p class="login-error" role="alert">${esc(dl.error)}</p>` : ""}
    ${!dl.items ? `<p class="muted" role="status">Looking…</p>` : dl.items.length
      ? `<p class="add-lead">Only you see these. Put one back and it is as it was, for everyone who saw it before.</p><ul class="dl-list">${dl.items.map(row).join("")}</ul>`
      : dl.error ? "" : `<p class="add-lead">Nothing here. What you delete stays here for ${state.adding.days} days, in case you want it back.</p>`}</div>`;
}

async function act(what, key) {
  const mine = dl.session;
  dl.busy = true; dl.error = "";
  render();
  let items = dl.items, error = "";
  try { ({ items } = await api("/api/deleted", { method: "POST", body: { items: [key], do: what } })); }
  catch (e) { error = e.message; }
  // (With the albums and hearts it had: a page opened since doesn't know them.)
  if (!error && what === "back") fetchCollections().then(() => loadItems());
  if (dl.session !== mine) return;
  Object.assign(dl, { items, error, busy: false, sure: "" });
  render();
  ($("#deleted-body button") || $("#deleted-close")).focus();
}

setup.push(() => {
  $("#mine-head").addEventListener("click", ev => {
    if (!ev.target.closest("[data-deleted-open]")) return;
    closeSections(); openDeleted(); syncAddress();
  });
  $("#deleted-close").addEventListener("click", closeDeleted);
  $("#deleted-body").addEventListener("click", ev => {
    const t = ev.target.closest("[data-dl]");
    if (!t || dl.busy) return;
    const what = t.dataset.dl;
    if (what === "back" || what === "erase") { act(what, t.dataset.key); return; }
    const was = dl.sure;
    dl.sure = what === "sure" ? t.dataset.key : "";
    render();
    // (The safe answer has the focus, or the button that asked.)
    $(what === "sure" ? '#deleted-body [data-dl="no"]' : `#deleted-body [data-dl="sure"][data-key="${CSS.escape(was)}"]`)?.focus();
  });
});
