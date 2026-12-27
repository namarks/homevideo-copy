// when.js: when a photo is from, said by the family where the photo doesn't know.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// A scan of an old print carries no date, or the day it was scanned. Anyone who may edit
// says it, as they would say it: "1978", "about 1978", "May 1978". On the photo's details,
// and for everything just added at once (add.js). (POST /api/photo/<id>/date.)

import { itemRow, partialDate } from "./search.js";
import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { refresh, setScenes } from "./library.js";
import { fmtPartial } from "./people.js";
import { isCurrentPhoto, paintInfo, paintMeta, ph, photoKey, pvInfo } from "./photos.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

export const HOW = "A year is enough: 1978, about 1978, May 1978 or 5/17/1978.";
const when = { edit: null };  // the photo whose date is being written

/** On the details panel. ``taken``: what its file says, in words, if anything. */
export function whenHtml(info, p, taken) {
  const mid = p.mid || p.id, said = info.when;
  const now = said ? `<p>${said.approximate ? "About " : ""}${esc(fmtPartial(said.date))}</p>` : taken || `<p class="muted">Nobody has said yet.</p>`;
  const form = when.edit === mid ? `<form class="pform" id="pv-when"><input name="date" value="${esc(said ? (said.approximate ? "about " : "") + said.date : "")}" placeholder="1978, or about 1978" autocomplete="off" aria-label="When is this from?">
      <button type="submit" class="pillbtn">Save</button> <button type="button" class="link" data-when-cancel>Cancel</button><span class="muted small" id="pv-when-msg" role="status">${said ? "Leave it empty for what the photo itself says." : HOW}</span></form>`
    : state.user.can_edit ? `<p><button type="button" class="link" data-when-edit>${said || taken ? "Change the date" : "Say when this was"}</button></p>` : "";
  return `<h3>When</h3>${now}${form}`;
}

/** Keep a date with one photo or document of the library ({key, mid, kind}); their row
 * says it at once. ``at``: what `partialDate` made of the words. */
export async function sayWhen(x, at) {
  const row = state.items.find(i => i.key === photoKey(x)), mid = x.mid || x.id;
  const body = { date: at.date, approximate: at.about };
  if (x.kind === "document") {
    const { item } = await api(`/api/items/${mid}`, { method: "PATCH", body });
    if (row) Object.assign(row, itemRow(item), { _hay: null });
    return;
  }
  const r = await api(`/api/photo/${mid}/date`, { method: "POST", body });
  const kept = pvInfo.cache.get(`${state.user.username}:${mid}`);
  if (kept) kept.when = r.said ? { date: r.date, approximate: r.approximate } : undefined;
  if (row) Object.assign(row, itemRow({ ...row, id: row.mid, date: r.date, approximate: r.approximate }), { _hay: null });
  if (x !== row) Object.assign(x, { taken_at: r.date, approximate: r.approximate });
}

function current() {
  const v = ph.view, p = v && v.list[v.index];
  return p && p.kind !== "document" && p.kind !== "recipe" ? p : null;
}
async function edit(p, on) {
  when.edit = on ? p.mid || p.id : null;
  await paintInfo();
  if (on && $("#pv-when")) $("#pv-when").date.focus();
}

setup.push(() => {
  const panel = $("#pv-panel");
  panel.addEventListener("click", ev => {
    const p = current();
    if (p && ev.target.closest("[data-when-edit]")) edit(p, true);
    else if (p && ev.target.closest("[data-when-cancel]")) edit(p, false);
  });
  panel.addEventListener("keydown", ev => {  // (Escape leaves the form, not the photo; the arrows are its own)
    if (!ev.target.closest("#pv-when")) return;
    ev.stopPropagation();
    if (ev.key === "Escape") edit(current(), false);
  });
  panel.addEventListener("submit", async ev => {
    if (ev.target.id !== "pv-when") return;
    ev.preventDefault();
    const p = current(), at = partialDate(ev.target.date.value);
    if (!p) return;
    if (!at) { $("#pv-when-msg").textContent = HOW; return; }
    try { await sayWhen(p, at); }
    catch (e) { if ($("#pv-when-msg")) $("#pv-when-msg").textContent = e.message; return; }
    if (isCurrentPhoto(p.mid || p.id)) { edit(p, false); paintMeta(p); }
    setScenes(state.scenes); refresh(false);
  });
});
