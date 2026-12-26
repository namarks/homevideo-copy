// tape.js: the whole tape a video comes from, start to end: a player that goes from one video
// to the next, the tape as a bar with every video on it, and the list of them.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// The original recordings are in a form browsers can't play, and the videos cut from a tape
// cover all of it, so the videos themselves are played, one after the other (tapetime.js).

import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import { openSheet } from "./account.js";
import { fmtDur, thumbUrl } from "./library.js";
import { fromTape } from "./layout.js";
import { replaceAddress, syncAddress } from "./address.js";
import { closeSections } from "./nav.js";
import { openSceneAt } from "./people.js";
import { cancelCut, cutHtml, drawCutHead, endCut, startCut } from "./tapecut.js";
import { endOf, piecesOf, startOf, toTape, toVideo, videoAt } from "./tapetime.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ``at``: the moment of the tape shown (seconds); ``i``: which video that is in, ``pieces``:
// how that one's file lies on the tape (null until its file has said how long it is);
// ``from``: the video the page was opened from ({id, t}), which closing it goes back to;
// ``cut``: whether its videos can be cut otherwise (tapecut.js).
export const tp = { session: 0, tape: null, cut: false, videos: [], length: 0, i: -1, at: 0, pieces: null, from: null, dragging: false };

const video = () => $("#tape-video");
const sceneOf = i => tp.videos[i] && state.byId.get(tp.videos[i].id);

/** Whether there is more of the video's tape to see (an editor has a use for the page of a
 * tape that is one video: tapecut.js). */
export const tapeHasMore = s => !!s.tape && (state.user.can_edit && fromTape(s) || state.scenes.some(o => o.tape === s.tape && o.id !== s.id));

/** Open a tape at ``at`` seconds, or at the moment ``t`` of one of its videos (``scene``),
 * and with ``change`` at once with where that one starts and ends. */
export async function openTape(tape, { at = 0, scene = null, t = 0, real = 0, change = false } = {}) {
  const session = ++tp.session;
  endCut();
  openSheet("#tape");
  Object.assign(tp, { tape, videos: [], length: 0, i: -1, at, pieces: null, from: scene ? { id: scene, t } : null, dragging: false });
  $("#tape-title").textContent = `Tape ${tape}`;
  $("#tape-about").textContent = "";
  $("#tape-msg").textContent = "Loading…";
  $("#tape-main").hidden = true;
  let data;
  try { data = await api(`/api/tape/${enc(tape)}`); }
  catch (e) { if (session === tp.session) $("#tape-msg").textContent = e.message; return; }
  if (session !== tp.session) return;
  tp.videos = data.videos.filter(v => state.byId.has(v.id));
  if (!tp.videos.length) { $("#tape-msg").textContent = "There are no videos from this tape."; return; }
  tp.length = endOf(tp.videos[tp.videos.length - 1]);
  tp.cut = !!data.cut;
  $("#tape-msg").textContent = "";
  $("#tape-main").hidden = false;
  const file = (sceneOf(0).source || {}).file;
  $("#tape-about").textContent = `${fmtDur(tp.length)} in ${tp.videos.length} video${tp.videos.length === 1 ? "" : "s"}`;
  $("#tape-file").textContent = `This is the whole recording${file ? ` (${file})` : ""}, played as the videos cut from it.`;
  drawBar();
  drawList();
  const v = tp.videos.find(x => x.id === scene);
  goTo(v ? toTape(piecesOf(v.clips, real), t) : at);
  if (change) startCut("ends");
  syncAddress();
}

export function closeTape() {
  tp.session++;
  endCut();
  const v = video();
  v.pause(); v.removeAttribute("src"); v.load();
  tp.i = -1; tp.pieces = null;
  $("#tape").hidden = true;
  document.body.classList.remove("noscroll");
}

/** Close it as whoever watches does: back to the video it was opened from. */
function leave() {
  const from = tp.from;
  closeTape();
  if (from && state.byId.has(from.id)) openSceneAt(from.id, from.t); else syncAddress();
}

// ---- playing ----

/** Show the moment ``at`` of the tape, and go on playing if ``play``. */
export function goTo(at, play = !video().paused) {
  let i = videoAt(tp.videos, at);
  if (i < 0) { i = tp.videos.length - 1; at = endOf(tp.videos[i]) - 0.1; }
  tp.at = Math.max(at, startOf(tp.videos[i]));
  const v = video();
  if (i !== tp.i) {
    tp.i = i; tp.pieces = null;
    const s = sceneOf(i);
    v.poster = stillAt(tp.at) || (s ? thumbUrl(s) : "");
    v.src = `/media/video/${enc(tp.videos[i].id)}`;
    v.playbackRate = v.defaultPlaybackRate = +$("#tape-speed").value;
    markNow();
  } else if (tp.pieces) v.currentTime = toVideo(tp.pieces, tp.at);
  if (play) v.play().catch(() => {});
  drawHead();
}

/** An address named another moment of the tape that is open already. */
export function showMoment(at) {
  if (tp.videos.length && Math.abs(at - tp.at) > 0.2) goTo(at);
}

/** The skip buttons and the arrow keys. (Paused, nothing else would tell the address.) */
function skip(seconds) {
  goTo(Math.max(0, tp.at + seconds));
  syncAddress();
}

const playPause = () => { const v = video(); if (v.paused) v.play().catch(() => {}); else v.pause(); };

setup.push(() => {
  const v = video();
  v.addEventListener("loadedmetadata", () => {
    if (tp.i < 0) return;
    tp.pieces = piecesOf(tp.videos[tp.i].clips, v.duration);
    v.currentTime = toVideo(tp.pieces, tp.at);
  });
  v.addEventListener("timeupdate", () => {
    if (tp.dragging || !tp.pieces || v.seeking) return;
    tp.at = toTape(tp.pieces, v.currentTime);
    drawHead();
  });
  v.addEventListener("ended", () => {
    if (tp.pieces && tp.i + 1 < tp.videos.length) goTo(startOf(tp.videos[tp.i + 1]), true);
  });
  v.addEventListener("click", playPause);
  for (const kind of ["play", "pause"]) v.addEventListener(kind, () => {
    $("#tape-play").textContent = v.paused ? "Play" : "Pause";
    if (kind === "pause" && !$("#tape").hidden) syncAddress();
  });
  $("#tape-play").addEventListener("click", playPause);
  $("#tape-back").addEventListener("click", () => skip(-10));
  $("#tape-on").addEventListener("click", () => skip(10));
  $("#tape-speed").addEventListener("change", ev => { v.playbackRate = v.defaultPlaybackRate = +ev.target.value; });
  // (An iPhone can only show a bare video full screen, without the bar: not offered there.)
  const full = $("#tape-full"), box = $("#tape-player");
  full.hidden = !box.requestFullscreen;
  full.addEventListener("click", () => { if (document.fullscreenElement) document.exitFullscreen(); else box.requestFullscreen().catch(() => {}); });
  $("#tape-close").addEventListener("click", leave);
  document.addEventListener("keydown", ev => {
    if ($("#tape").hidden || !tp.videos.length && ev.key !== "Escape" || /INPUT|TEXTAREA|SELECT/.test(ev.target.tagName)) return;
    if (ev.key === "Escape") { if (!cancelCut()) leave(); }
    else if (ev.key === "ArrowLeft") { ev.preventDefault(); skip(-10); }
    else if (ev.key === "ArrowRight") { ev.preventDefault(); skip(10); }
    else if (ev.key === " " && ev.target.tagName !== "BUTTON") { ev.preventDefault(); playPause(); }
  });
});

// ---- the bar: the whole tape, a stretch for each video ----

const pct = at => `${(at / tp.length * 100).toFixed(3)}%`;

function drawBar() {
  // Built as elements: the page's CSP forbids inline style attributes.
  $("#tape-segs").replaceChildren(...tp.videos.map((v, i) => {
    const d = document.createElement("div"), s = sceneOf(i);
    d.className = `seg${i % 2 ? " odd" : ""}${s.blank ? " blank" : ""}`;
    d.style.left = pct(startOf(v));
    d.style.width = pct(endOf(v) - startOf(v));
    return d;
  }));
  $("#tape-end").textContent = fmtDur(tp.length);
}

function drawHead() {
  $("#tape-head").style.left = pct(Math.min(tp.at, tp.length));
  $("#tape-now").textContent = fmtDur(tp.at);
  drawCutHead();
  $("#tape-bar").setAttribute("aria-valuenow", Math.round(tp.at));
  $("#tape-bar").setAttribute("aria-valuemax", Math.round(tp.length));
  $("#tape-bar").setAttribute("aria-valuetext", `${fmtDur(tp.at)}${sceneOf(tp.i) ? `, ${sceneOf(tp.i).title}` : ""}`);
}

/** The picture nearest a moment of the tape, or "". */
function stillAt(at) {
  const i = videoAt(tp.videos, at), s = sceneOf(i);
  if (!s || !s.frames.length) return "";
  const t = toVideo(piecesOf(tp.videos[i].clips), at);
  let best = 0;
  s.frames.forEach((f, k) => { if (Math.abs(f[0] - t) < Math.abs(s.frames[best][0] - t)) best = k; });
  return `/media/frame/${enc(s.id)}/${best}`;
}

function atPointer(ev) {
  const r = $("#tape-bar").getBoundingClientRect();
  return Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)) * tp.length;
}

function hover(at) {
  const box = $("#tape-hover"), i = videoAt(tp.videos, at), s = sceneOf(i);
  if (!s || at < startOf(tp.videos[i])) { box.hidden = true; return; }
  const src = stillAt(at), img = $("#tape-hover-img");
  img.hidden = !src;
  if (src && img.getAttribute("src") !== src) img.src = src;
  $("#tape-hover-label").innerHTML = `<b>${fmtDur(at)}</b> · ${esc(s.title)}`;
  const w = $("#tape-bar").clientWidth;
  box.style.left = `${Math.min(Math.max(at / tp.length * w, 98), w - 98)}px`;
  box.hidden = false;
}

setup.push(() => {
  const bar = $("#tape-bar");
  // While it is dragged the pictures follow the finger; the video goes there when let go.
  bar.addEventListener("pointerdown", ev => {
    if (!tp.videos.length) return;
    bar.setPointerCapture(ev.pointerId);
    tp.dragging = true;
    tp.at = atPointer(ev); drawHead(); hover(tp.at);
  });
  bar.addEventListener("pointermove", ev => {
    if (!tp.videos.length) return;
    if (tp.dragging) { tp.at = atPointer(ev); drawHead(); }
    hover(atPointer(ev));
  });
  const drop = ev => {
    if (!tp.dragging) return;
    tp.dragging = false;
    if (ev.pointerType !== "mouse") $("#tape-hover").hidden = true;
    goTo(tp.at);
    syncAddress();
  };
  bar.addEventListener("pointerup", drop);
  bar.addEventListener("pointercancel", drop);
  bar.addEventListener("pointerleave", () => { if (!tp.dragging) $("#tape-hover").hidden = true; });
});

// ---- the videos on it ----

function drawList() {
  $("#tape-list").innerHTML = tp.videos.map((v, i) => {
    const s = sceneOf(i);
    return `<li><button type="button" class="tape-row${s.blank ? " blank" : ""}" data-tape-i="${i}">
        <img loading="lazy" decoding="async" src="${thumbUrl(s)}" alt="" data-drop-broken>
        <span><b>${esc(s.title)}</b><small class="muted">${s.blank ? "" : `${esc(s.date_label)} · `}${fmtDur(startOf(v))} to ${fmtDur(endOf(v))}</small></span></button></li>`;
  }).join("");
}

/** Which video is on: said under the player, and marked in the list and on the bar. */
function markNow() {
  const s = sceneOf(tp.i);
  $("#tape-segs").querySelectorAll(".seg").forEach((el, i) => el.classList.toggle("now", i === tp.i));
  $("#tape-list").querySelectorAll(".tape-row").forEach((el, i) => {
    if (i !== tp.i) { el.removeAttribute("aria-current"); return; }
    el.setAttribute("aria-current", "true");
    // (Only where the list scrolls by itself: on a phone it is further down the page.)
    const list = $("#tape-list");
    if (list.scrollHeight > list.clientHeight + 1) list.scrollTop = el.offsetTop - list.offsetTop - list.clientHeight / 3;
  });
  shownNow();
}

/** The card of the video that is on, under the player. */
export function shownNow() {
  const s = sceneOf(tp.i);
  $("#tape-this").innerHTML = s ? `<div class="tape-card"><div><b>${esc(s.title)}</b><small class="muted">${esc(s.date_label)}</small></div>
      <button type="button" class="pillbtn big" data-tape-open>Open this video</button></div>${cutHtml(s)}` : "";
}

setup.push(() => {
  $("#tape-list").addEventListener("click", ev => {
    const t = ev.target.closest("[data-tape-i]");
    if (!t) return;
    goTo(startOf(tp.videos[+t.dataset.tapeI]), true);
    syncAddress();
  });
  $("#tape-this").addEventListener("click", ev => {
    const s = sceneOf(tp.i);
    if (!ev.target.closest("[data-tape-open]") || !s) return;
    const t = tp.pieces ? video().currentTime : 0;
    replaceAddress();  // (Back comes back to this moment of the tape)
    closeTape();
    openSceneAt(s.id, t);
  });
  // The way in, on a video's page.
  $("#info").addEventListener("click", ev => {
    const way = ev.target.closest("[data-tape]");
    if (!way) return;
    const s = state.byId.get(state.open), v = $("#video");
    const from = { scene: s.id, t: v.currentTime || 0, real: v.duration || 0, change: way.dataset.tape === "change" };
    closeSections();  // (the video can be open over one: the tape is a place of its own)
    openTape(s.tape, from);
    syncAddress();
  });
});
