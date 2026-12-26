// captions.js: what the family wrote under a photo.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { refresh } from "./library.js";
import { isCurrentPhoto, ph, photoKey, pvInfo, pvPending, paintMeta } from "./photos.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- what the family wrote under a photo -------------------------------------
// One line under the picture, written by anyone who may edit; it shows on the
// photo's card and the search reads it. (POST /api/photo/<id>/caption.)
export const words = { edit: false };

export function wordsHtml(p) {
  const can = state.user.can_edit, cap = p.caption || "";
  if (words.edit && can) {
    return `<form class="pv-words-form" id="pv-words-form"><input name="caption" maxlength="500" value="${esc(cap)}" placeholder="What is happening here?" aria-label="Caption" autocomplete="off">
        <button type="submit" class="pillbtn">Save</button><button type="button" class="link" data-words-cancel>Cancel</button>
        <span class="login-error" id="pv-words-msg" role="alert"></span></form>`;
  }
  // With no caption of the family's, the photo's suggested title (serve --titles).
  return `${cap ? `<p class="pv-caption">${esc(cap)}</p>` : p.title ? `<p class="pv-caption pv-suggested">${esc(p.title)}</p>` : ""}${can ? `<button type="button" class="link small" data-words-edit>${cap ? "Change the caption" : "Add a caption"}</button>` : ""}`;
}

export function paintWords(p) {
  const el = $("#pv-words");
  if (el) el.innerHTML = wordsHtml(p);
}

function currentPhoto() {
  const v = ph.view, p = v && v.list[v.index];
  return p && p.kind !== "document" && p.kind !== "recipe" ? p : null;
}

setup.push(() => {
  $("#pv-cap").addEventListener("click", ev => {
    const p = currentPhoto();
    if (!p) return;
    if (ev.target.closest("[data-words-edit]")) {
      words.edit = true; paintWords(p);
      const box = $("#pv-words-form").caption;
      box.focus(); box.setSelectionRange(box.value.length, box.value.length);
    } else if (ev.target.closest("[data-words-cancel]")) { words.edit = false; paintWords(p); $("#photo-view").focus(); }
    else if (ev.target.closest(".pv-caption")) ev.target.closest(".pv-caption").classList.toggle("open");  // all of a long one
  });
  $("#pv-cap").addEventListener("keydown", ev => {
    const p = currentPhoto();
    if (ev.key === "Escape" && p && ev.target.closest("#pv-words-form")) {
      ev.stopPropagation(); words.edit = false; paintWords(p); $("#photo-view").focus();
    }
  });
  $("#pv-cap").addEventListener("submit", async ev => {
    if (ev.target.id !== "pv-words-form") return;
    ev.preventDefault();
    const p = currentPhoto();
    if (!p) return;
    const mid = p.mid || p.id;
    let r;
    try { r = await api(`/api/photo/${mid}/caption`, { method: "POST", body: { caption: ev.target.caption.value } }); }
    catch (e) { if ($("#pv-words-msg")) $("#pv-words-msg").textContent = e.message; return; }
    // What the page keeps of the photo's details (or is still being sent) says
    // the old words: it learns the new ones, so the next look does not bring a
    // caption back that was just taken away.
    const kept = `${state.user.username}:${mid}`, said = i => { i.family_caption = r.caption; };
    if (pvInfo.cache.has(kept)) said(pvInfo.cache.get(kept));
    if (pvPending.has(kept)) pvPending.get(kept).then(said, () => {});
    // The same photo wherever it is listed (the grid's row, a person's page).
    const row = state.items.find(x => x.key === photoKey(p));
    for (const x of [p, row]) if (x) { x.caption = r.caption; x._hay = null; }
    if (isCurrentPhoto(mid)) { words.edit = false; paintWords(p); paintMeta(p); $("#photo-view").focus(); }
    if (row) refresh(false);
  });
});
