// filters.js: on a phone, the kinds, the filters and the order behind one Filters button.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// The sheet is the same markup a wider screen shows as a row (#facets, drawn by
// library.js), so a filter is written once. What is picked applies at once; the
// button at its foot says how much is left and closes it.

import { CLUTTER_KEYS, FACETS, itemKind } from "./search.js";
import { $, esc, state } from "./core.js";
import { clearAll, refresh, sortMode } from "./library.js";
import { replaceAddress, syncAddress } from "./address.js";
import { closeFacet } from "./nav.js";
import { countWords } from "./layout.js";
import { mp } from "./map.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

const phone = matchMedia("(max-width: 640px)");
/** Whether there is a sheet to open here (a wider screen has the filters in a row). */
export const hasSheet = () => phone.matches;

// While the sheet is open, ``state.filters`` is {under}: the address of the step
// before it, the library it was opened from (null when a link opened it).
let after = null;  // what to do once Back has closed it

function showSheet(under) {
  state.filters = { under };
  const el = $("#fsheet");
  el.classList.add("open");
  el.setAttribute("role", "dialog"); el.setAttribute("aria-modal", "true"); el.setAttribute("aria-label", "Filters");
  $("#filters-toggle").setAttribute("aria-expanded", "true");
  document.body.classList.add("filters-open");
  $("#filters-close").focus();
}

function hideSheet() {
  state.filters = null;
  const el = $("#fsheet"), had = el.contains(document.activeElement);
  el.classList.remove("open");
  for (const a of ["role", "aria-modal", "aria-label"]) el.removeAttribute(a);
  $("#filters-toggle").setAttribute("aria-expanded", "false");
  document.body.classList.remove("filters-open");
  closeFacet();
  if (had && hasSheet()) $("#filters-toggle").focus({ preventScroll: true });
}

/** The sheet as the address has it: open (over ``under``) or not. */
export function setSheet(on, under) {
  if (on) showSheet(under); else if (state.filters) hideSheet();
}

/** Close the sheet, then do ``then``. The step it was opened with is taken back,
 * so Back never opens it again. */
export function closeFilters(then) {
  if (!state.filters) { if (then) then(); return; }
  const here = new URLSearchParams(location.hash.slice(1));
  if (state.filters.under !== null && here.has("filters")) { after = then || null; history.back(); return; }
  hideSheet(); replaceAddress();
  if (then) then();
}

/** Back, from the open sheet to the library it was opened from: only the sheet
 * goes. What was picked in it stays (a filter is no step for Back). */
export function backFromFilters() {
  const then = after;
  after = null;
  if (!state.filters || state.filters.under !== location.hash) return false;
  hideSheet(); replaceAddress();
  if (then) then();
  return true;
}

const ORDERS = [["new", "Newest first"], ["old", "Oldest first"], ["tape", "Tape order"]];

/** The parts only the sheet has: how many filters are on (on the button), the
 * order, and how much what is picked leaves. */
export function renderSheet(f) {
  const n = FACETS.reduce((t, [k]) => t + (k === "mine" ? 0 : f[k].size), 0) + (state.hideCls.size < CLUTTER_KEYS.length || $("#blank").checked ? 1 : 0);
  const b = $("#filters-toggle");
  b.classList.toggle("on", n > 0);
  $("#filters-n").textContent = n ? ` (${n})` : "";
  // (Pins on a map have no order.)
  $("#fs-order").hidden = mp.on;
  const mode = sortMode(), tapes = state.results.some(s => s.tape);
  $("#fs-order").innerHTML = `<h3>Order</h3><div>${ORDERS.filter(([k]) => k !== "tape" || tapes || mode === k).map(([k, words]) =>
    `<button type="button" class="kind${mode === k ? " on" : ""}" data-order="${k}" aria-pressed="${mode === k}">${esc(words)}</button>`).join("")}</div>`;
  const all = state.results, one = new Set(all.map(itemKind)).size === 1;
  $("#filters-done").textContent = !all.length ? "Nothing matches" : one ? `Show ${countWords(all)}` : `Show all ${all.length.toLocaleString()}`;
  $("#filters-clear").disabled = !n && !$("#q").value.trim();
}

setup.push(() => {
  $("#filters-toggle").addEventListener("click", () => { showSheet(location.hash); syncAddress(); });
  $("#fsheet").addEventListener("click", ev => {
    if (!state.filters) return;
    if (ev.target === $("#fsheet") || ev.target.closest("#filters-close, #filters-done")) { closeFilters(); return; }
    const order = ev.target.closest("[data-order]");
    if (order) { state.sort = order.dataset.order; refresh(); $(`[data-order="${state.sort}"]`).focus(); return; }
    if (ev.target.closest("#filters-clear")) {
      state.hideCls = new Set(CLUTTER_KEYS); $("#blank").checked = false;
      clearAll();
    }
  });
  document.addEventListener("keydown", ev => { if (ev.key === "Escape" && state.filters) closeFilters(); });
  // Turned on its side, or a window made wider: the filters are a row again.
  phone.addEventListener("change", () => { if (!phone.matches) closeFilters(); });
});
