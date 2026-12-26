// tapecut.js: on the page of a whole tape (tape.js), for editors: where the video that is on
// starts and ends, or cutting it in two.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// Nothing is cut here: a change waits for the daily update, with Undo until then. All times
// are seconds on the tape.

import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import { fmtDur } from "./library.js";
import { goTo, shownNow, tp } from "./tape.js";
import { endOf, startOf } from "./tapetime.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// The video being changed: its place among the tape's (``i``), ``mode`` "ends" or "split",
// where it starts and ends now (``was``) and as chosen (``at``: {start, end} or {split}),
// how far each may go (``min``, ``max``), what the bar shows (``lo`` to ``hi``), and ``stop``,
// where playing it to check the end stops.
let cut = null;
/** Escape: out of the change that was being made, if there was one. */
export function cancelCut() {
  if (!cut) return false;
  leaveCut();
  return true;
}

const LEAST = 1;  // seconds: the shortest a video may become (site/app/recuts.py)
const NEAR = 0.2;  // ...and a change smaller than this is none
const sceneAt = i => tp.videos[i] && state.byId.get(tp.videos[i].id);

/** The video right before (-1) or after (1) the tape's ``i``th, if it touches it. */
function beside(i, dir) {
  const s = sceneAt(i), o = sceneAt(i + dir);
  return s && o && (dir < 0 ? o.last_clip + 1 === s.first_clip : o.first_clip - 1 === s.last_clip) ? o : null;
}

const exact = at => {
  const tenths = Math.round(at * 10);
  return `${fmtDur(Math.floor(tenths / 10))}.${tenths % 10}`;
};
/** Done with it, saved or not: the video it was about is on again. */
function leaveCut() {
  const { i, was } = cut;
  endCut();
  if (tp.i !== i) goTo(was.start, false); else shownNow();
}

const span = d => d >= 60 ? `${fmtDur(d)} minutes` : `${+d.toFixed(d < 10 ? 1 : 0)} second${+d.toFixed(1) === 1 ? "" : "s"}`;
const named = s => `“${esc(s.title)}”`;

// ---- what is waiting ----

const waitingOn = s => (state.recuts || []).filter(r => r.tape === s.tape && (r.scene === s.scene || r.kind === "edge" && r.other === s.scene));
export const cutWaits = s => waitingOn(s).length > 0;

function waitingText(r, s) {
  if (r.kind === "split" && !r.blank) return `It becomes two videos at ${exact(r.at)}, the second called ${named(r)}`;
  const start = r.kind === "split" ? r.side === "before" : r.other === s.scene;
  return `It ${start ? "starts" : "ends"} at ${exact(r.at)} on the tape${r.blank ? `, and what is ${start ? "before" : "after"} that is left out of every video` : ""}`;
}

/** Under the player: what is waiting for the video that is on, and the ways to change it. */
export function cutHtml(s) {
  const late = r => Date.now() / 1000 - r.created_at > 2 * 86400;
  const rows = waitingOn(s).map(r => `<p class="cut-wait">${waitingText(r, s)} from the next daily update (asked by ${esc(r.username)}).${
    r.held ? " It waits: the video beside it is not shared with the same people any more." : late(r) ? " This should have happened by now, so something is stopping it." : ""}${
    state.user.can_edit ? ` <button type="button" class="link" data-cut-undo="${r.id}">Undo</button>` : ""}</p>`).join("");
  const ways = state.user.can_edit && tp.cut
    ? `<div class="cut-ways"><button type="button" class="pillbtn big" data-cut="ends">Change start or end</button> <button type="button" class="pillbtn big" data-cut="split">Split in two</button></div>` : "";
  return rows + ways + `<p class="edit-error" id="cut-undo-error" role="alert"></p>`;
}

// ---- choosing ----

/** Start changing the video that is on. */
export function startCut(mode) {
  const i = tp.i, v = tp.videos[i], s = sceneAt(i);
  if (!s || !tp.cut || !state.user.can_edit) return;
  const start = startOf(v), end = endOf(v), prev = beside(i, -1), next = beside(i, 1), long = end - start;
  if (mode === "split" && long < 2 * LEAST) mode = "ends";
  const room = Math.max(20, long * 0.25);
  cut = {
    i, id: s.id, mode, was: { start, end }, prev, next, leave: { start: !prev, end: !next }, stop: null, busy: false,
    at: mode === "ends" ? { start, end } : { split: Math.min(end - LEAST, Math.max(start + LEAST, tp.at)) },
    title: `${s.title}, part 2`.slice(0, 200),
    // (The one beside it may be shorter than that already: then it has nothing to give.)
    min: prev ? Math.min(start, startOf(tp.videos[i - 1]) + LEAST) : start,
    max: next ? Math.max(end, endOf(tp.videos[i + 1]) - LEAST) : end,
  };
  cut.lo = mode === "ends" && prev ? Math.max(startOf(tp.videos[i - 1]), start - room) : start;
  cut.hi = mode === "ends" && next ? Math.min(endOf(tp.videos[i + 1]), end + room) : end;
  $("#tape-this").hidden = true;
  $("#tape-cut").hidden = false;
  $("#tape-player").classList.add("cutting");
  draw();
  if (mode === "split") goTo(cut.at.split, false);
  $("#tape-cut h3").focus();
}

export function endCut() {
  cut = null;
  $("#tape-player").classList.remove("cutting");
  $("#tape-cut").hidden = true;
  $("#tape-cut").innerHTML = "";
  $("#tape-this").hidden = false;
}

const row = (key, words) => `<div class="cut-row" data-cut-row="${key}">
    <b>${words}</b> <output data-cut-at="${key}"></output>
    <span class="cut-set"><button type="button" class="pillbtn big" data-cut-here="${key}">Use this moment</button>
      <button type="button" class="pillbtn big" data-cut-by="${key}:-1" aria-label="${words} one second earlier">&minus;1 s</button>
      <button type="button" class="pillbtn big" data-cut-by="${key}:1" aria-label="${words} one second later">+1 s</button>
      ${key === "split" ? "" : `<button type="button" class="pillbtn big" data-cut-play="${key}">Check it</button>`}</span>
    <p class="cut-says" data-cut-says="${key}"></p></div>`;

function draw() {
  const s = sceneAt(cut.i), ends = cut.mode === "ends";
  $("#tape-cut").innerHTML = `<h3 tabindex="-1">${ends ? "Where" : "Cut"} ${named(s)} ${ends ? "starts and ends" : "in two"}</h3>
    <p class="muted small">${ends ? "Play or tap the bar to find the moment, then press Use this moment, or drag the handles." : "Play or tap the bar to find where the second video should start, then press Use this moment."}</p>
    <div class="timeline cut-bar" id="cut-bar"><div class="segs" id="cut-segs"></div>
      ${ends ? ["start", "end"].map(k => `<button type="button" class="cut-grip" data-cut-grip="${k}" role="slider" aria-label="${k === "start" ? "Start" : "End"}"></button>`).join("")
        : `<button type="button" class="cut-grip" data-cut-grip="split" role="slider" aria-label="Where it is cut"></button>`}
      <div class="playhead" id="cut-head"></div></div>
    <div class="tl-foot"><span>${fmtDur(cut.lo)}</span><span>${fmtDur(cut.hi)}</span></div>
    ${ends ? row("start", "Start") + row("end", "End") : row("split", "Second video from")
      + `<label class="cut-title">Title of the second video<input id="cut-title" maxlength="200" value="${esc(cut.title)}"></label>`}
    <p class="edit-error" id="cut-error" role="alert"></p>
    <div class="cut-done"><button type="button" class="primary" data-cut-save>Save</button> <button type="button" class="link" data-cut-cancel>Cancel</button></div>
    <p class="muted small">The videos are cut again at the next daily update, and you can Undo until then. Names, dates and comments stay, and the tape itself is never changed.</p>`;
  show();
}

const pct = at => `${((Math.min(cut.hi, Math.max(cut.lo, at)) - cut.lo) / (cut.hi - cut.lo) * 100).toFixed(3)}%`;

/** What an end chosen elsewhere means for the footage between. */
function saysOf(key) {
  if (key === "split") return `The first video is ${span(cut.at.split - cut.was.start)} long, the second ${span(cut.was.end - cut.at.split)}.`;
  const start = key === "start", d = cut.at[key] - cut.was[key], gives = start ? d > 0 : d < 0;
  const o = start ? cut.prev : cut.next, size = span(Math.abs(d));
  if (Math.abs(d) <= NEAR) return `As it is now.${o ? "" : ` There is no video right ${start ? "before" : "after"} it, so it can only become shorter here.`}`;
  if (!gives) return `The ${start ? "last" : "first"} ${size} of ${named(o)} come${size === "1 second" ? "s" : ""} to this video.`;
  const what = `The ${start ? "first" : "last"} ${size}`;
  if (!o) return `${what}: left out of every video.`;
  return `${what}: <select data-cut-leave="${key}" aria-label="Where that part goes"><option value="">into the video ${start ? "before" : "after"}, ${named(o)}</option><option value="1"${cut.leave[key] ? " selected" : ""}>left out of every video</option></select>`;
}

const changed = () => cut.mode === "split" || ["start", "end"].some(k => Math.abs(cut.at[k] - cut.was[k]) > NEAR);

/** The panel as chosen so far. */
function show() {
  const parts = cut.mode === "split" ? [[cut.was.start, cut.at.split, "mine"], [cut.at.split, cut.was.end, "mine odd"]]
    : [[cut.lo, cut.at.start, ""], [cut.at.start, cut.at.end, "mine"], [cut.at.end, cut.hi, ""]];
  // Built as elements: the page's CSP forbids inline style attributes.
  $("#cut-segs").replaceChildren(...parts.filter(([a, b]) => b > a).map(([a, b, kind]) => {
    const d = document.createElement("div");
    d.className = `seg ${kind}`;
    d.style.left = pct(a);
    d.style.width = `${(b - a) / (cut.hi - cut.lo) * 100}%`;
    return d;
  }));
  for (const [key, at] of Object.entries(cut.at)) {
    const grip = $(`[data-cut-grip=${key}]`), [min, max] = limits(key);
    grip.style.left = pct(at);
    grip.setAttribute("aria-valuemin", Math.round(min));
    grip.setAttribute("aria-valuemax", Math.round(max));
    grip.setAttribute("aria-valuenow", Math.round(at));
    grip.setAttribute("aria-valuetext", exact(at));
    $(`[data-cut-at=${key}]`).textContent = exact(at);
    $(`[data-cut-says=${key}]`).innerHTML = saysOf(key);
  }
  $("[data-cut-save]").disabled = cut.busy || !changed();
  drawCutHead();
}

/** The playhead on the panel's bar (tape.js calls this as it plays). */
export function drawCutHead() {
  if (!cut) return;
  $("#cut-head").style.left = pct(tp.at);
  $("#cut-head").hidden = tp.at < cut.lo - 0.05 || tp.at > cut.hi + 0.05;
  if (cut.stop !== null && tp.at >= cut.stop) { cut.stop = null; $("#tape-video").pause(); }
}

function limits(key) {
  if (key === "split") return [cut.was.start + LEAST, cut.was.end - LEAST];
  // (Neither goes past where the other one is now: each change can be made by itself.)
  return key === "start" ? [cut.min, Math.min(cut.at.end, cut.was.end) - LEAST]
    : [Math.max(cut.at.start, cut.was.start) + LEAST, cut.max];
}

function put(key, at, look = true) {
  const [min, max] = limits(key);
  cut.at[key] = Math.min(max, Math.max(min, at));
  // (The bar grows when a second at a time goes past what it shows.)
  cut.lo = Math.min(cut.lo, cut.at[key]);
  cut.hi = Math.max(cut.hi, cut.at[key]);
  cut.stop = null;
  $("#cut-error").textContent = "";
  show();
  if (look) goTo(cut.at[key], false);
}

async function save() {
  const mine = cut, body = {};
  if (mine.mode === "split") Object.assign(body, { split: mine.at.split, title: $("#cut-title").value.trim() });
  else for (const k of ["start", "end"]) {
    if (Math.abs(mine.at[k] - mine.was[k]) <= NEAR) continue;
    body[k] = mine.at[k];
    if (mine.leave[k]) body[`leave_${k}`] = true;
  }
  mine.busy = true; show();
  try {
    const r = await api(`/api/scenes/${enc(mine.id)}/recut`, { method: "POST", body });
    state.recuts = r.recuts || [];
    if (cut === mine) leaveCut();
  } catch (e) {
    if (cut !== mine) return;
    mine.busy = false; show();
    $("#cut-error").textContent = e.message;
  }
}

setup.push(() => {
  const box = $("#tape-cut");
  box.addEventListener("click", ev => {
    if (!cut) return;
    const t = ev.target.closest("button");
    if (!t) return;
    const { cutHere, cutBy, cutPlay } = t.dataset;
    if (cutHere) put(cutHere, tp.at, false);
    else if (cutBy) { const [key, by] = cutBy.split(":"); put(key, cut.at[key] + +by); }
    else if (cutPlay) {
      // The first seconds of it, or the last ones up to where it ends.
      goTo(cutPlay === "start" ? cut.at.start : Math.max(cut.at.start, cut.at.end - 4), true);
      cut.stop = cutPlay === "start" ? Math.min(cut.at.end, cut.at.start + 4) : cut.at.end;
    }
    else if ("cutSave" in t.dataset) save();
    else if ("cutCancel" in t.dataset) leaveCut();
  });
  box.addEventListener("change", ev => {
    const key = ev.target.dataset.cutLeave;
    if (cut && key) cut.leave[key] = !!ev.target.value;
  });
  // The bar: a tap goes there, a handle is dragged (the picture follows when it is let go).
  const at = ev => { const r = $("#cut-bar").getBoundingClientRect(); return cut.lo + Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)) * (cut.hi - cut.lo); };
  let held = null;
  box.addEventListener("pointerdown", ev => {
    if (!cut || !ev.target.closest("#cut-bar")) return;
    const grip = ev.target.closest("[data-cut-grip]");
    if (!grip) { cut.stop = null; goTo(at(ev)); return; }
    held = grip.dataset.cutGrip;
    grip.setPointerCapture(ev.pointerId);
  });
  box.addEventListener("pointermove", ev => { if (cut && held) put(held, at(ev), false); });
  for (const kind of ["pointerup", "pointercancel"]) box.addEventListener(kind, () => {
    if (cut && held) goTo(cut.at[held], false);
    held = null;
  });
  box.addEventListener("keydown", ev => {
    if (cut && ev.target.id === "cut-title" && ev.key === "Enter") { ev.preventDefault(); save(); return; }
    if (cut && ev.target.id === "cut-title" && ev.key === "Escape") { ev.stopPropagation(); cancelCut(); return; }
    const key = cut && ev.target.dataset.cutGrip, by = { ArrowLeft: -0.1, ArrowRight: 0.1, PageDown: -5, PageUp: 5 }[ev.key];
    if (!key || !by) return;
    ev.preventDefault(); ev.stopPropagation();
    put(key, cut.at[key] + by);
  });
  $("#tape-this").addEventListener("click", async ev => {
    const way = ev.target.closest("[data-cut]"), undo = ev.target.closest("[data-cut-undo]");
    if (way) startCut(way.dataset.cut);
    if (!undo) return;
    undo.disabled = true;
    try {
      state.recuts = (await api(`/api/recuts/${undo.dataset.cutUndo}/undo`, { method: "POST" })).recuts || [];
      shownNow();
    } catch (e) {
      undo.disabled = false;
      $("#cut-undo-error").textContent = e.message;
    }
  });
});
