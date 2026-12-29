// video.js: the video page: timeline, clips, details and their editor, a clip in the wrong video.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, histState, state, typingIn } from "./core.js";
import { placeInput } from "./places.js";
import { api } from "./session.js";
import { faceRowHtml, fillFaceRows, renderFollow } from "./cast.js";
import { fmtDur, playOrder, refresh, replaceScene, setPlayList, shortName, showOnly, thumbUrl } from "./library.js";
import { hashFor, saveHash, wantStill } from "./address.js";
import { mark, tapePlace, tapePlaceHtml, updateHelpCount } from "./help.js";
import { openPhotoView, visControl } from "./photos.js";
import { loadPeople, pp } from "./people.js";
import { closeSections } from "./nav.js";
import { KIND_LABELS, coverAt, itemKind, photoShown, scenePeople } from "./search.js";
import { fromTape, spread } from "./layout.js";
import { ageOn, otherYearsOf, sameDayOf, tapeAround } from "./moments.js";
import { collectIcons } from "./albums.js";
import { renderHome, saveProgress } from "./home.js";
import { tapeHasMore } from "./tape.js";
import { cutWaits } from "./tapecut.js";
import { growInto, inColour, shrinkTo } from "./motion.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- scene page ----

export function openScene(id, push = true) {
  const s = state.byId.get(id);
  if (!s) return;
  const changed = state.open !== id;
  state.open = id; state.editing = false;
  if (push && state.wantItem && !wantStill()) state.wantItem = null;  // a picture still on its way: this video was chosen instead
  if (push && changed) history.pushState(histState(), "", hashFor(id));
  $("#scene").hidden = false;
  document.body.classList.add("noscroll");
  const v = $("#video");
  if (changed) {
    v.poster = thumbUrl(s);
    v.src = `/media/video/${enc(s.id)}`;
    document.querySelector("#scene .scene-body").scrollTop = 0;
    buildTimeline(s);
    renderAround(s);
    if (!pp.list && state.facesOn) (pp.listing || loadPeople(true)).then(() => {  // (who is how old needs them)
      const el = $("#ages"), now = state.byId.get(state.open);
      if (el && now) el.innerHTML = agesIn(now);
    });
  }
  renderInfo();
  sceneSteps();
  if (changed) growInto(v, v);
}

/** Where the open video stands in the list it plays through, and what comes before and
 * after it (also after a refresh: library.js redraw). */
export function sceneSteps() {
  if (!state.open) return;
  const { list: order, label, byDate } = playOrder();
  const i = order.findIndex(x => x.id === state.open);
  $("#scene-pos").textContent = i >= 0 ? `${byDate ? "Event" : "Video"} ${i + 1} of ${order.length} ${label}` : "";
  const prev = i >= 0 ? order[i - 1] : null, next = i >= 0 ? order[i + 1] : null;
  // By date the buttons say Earlier/Later; through a row or list, Previous/Next.
  $("#scene-prev").innerHTML = byDate ? "&lsaquo; Earlier" : "&lsaquo; Previous";
  $("#scene-next").innerHTML = byDate ? "Later &rsaquo;" : "Next &rsaquo;";
  $("#scene-prev").disabled = !prev;
  $("#scene-next").disabled = !next;
  $("#scene-prev").title = prev ? `${byDate ? "Earlier" : "Previous"}: ${prev.title} (${prev.date_label})` : byDate ? "This is the earliest" : "This is the first in the list";
  $("#scene-next").title = next ? `${byDate ? "Later" : "Next"}: ${next.title} (${next.date_label})` : byDate ? "This is the latest" : "This is the last in the list";
  renderNextUp(i >= 0 ? order.slice(i + 1, i + 1 + NEXT_MOST) : []);
}

// What plays after this one, in the order it was opened from: the first starts by itself.
const NEXT_MOST = 6;
function renderNextUp(list) {
  const s = state.byId.get(state.open), day = x => x.date_precision === "day" && !x.approximate ? String(x.date).slice(0, 10) : "";
  $("#next-up").hidden = !list.length;
  $("#nu-list").innerHTML = list.map(x => `<button type="button" class="nu" data-next="${esc(x.id)}">
      <span class="thumb"><img loading="lazy" decoding="async" src="${thumbUrl(x)}" alt="" data-drop-broken><span class="dur">${fmtDur(x.duration)}</span></span>
      <span class="nu-t"><b>${esc(x.title)}</b><small class="muted">${esc(s && day(s) && day(s) === day(x) ? "The same day" : x.date_label)}</small></span></button>`).join("");
}
setup.push(() => {
  $("#nu-list").addEventListener("click", ev => {
    const t = ev.target.closest("[data-next]");
    if (!t) return;
    openScene(t.dataset.next, false);
    history.replaceState(histState(), "", hashFor(t.dataset.next));
    $("#video").play().catch(() => { /* the player's own button is there */ });
  });
});

/** The library's videos are new ones (``before``: by id, as they were): the one that is
 * open follows, unless something is being typed there. One this login may no longer
 * see closes. */
export function followScene(before) {
  if (!state.open) return;
  const was = before.get(state.open), is = state.byId.get(state.open);
  if (!is) { closeScene(false); saveHash(); return; }
  renderAround(is);
  // (Its clips can be others since: a video that starts or ends elsewhere, a clip that moved.)
  const clips = s => JSON.stringify([s.duration, s.clip_offsets, s.clip_durations, s.clip_clock, s.frames]);
  if (clips(is) !== clips(was)) { buildTimeline(is); updatePlayhead($("#video").currentTime || 0); } else tl.scene = is;
  // (Drawn again also when its own row is the same: who has nobody to name, and which clips
  // are about to move, is said beside the rows.)
  if (!state.editing && !typingIn("#scene")) renderInfo();
}

// ---- scrubbing: timeline, clip navigation, filmstrip ----

const BIG_GAP = 60;  // seconds of real time that count as a break in filming

export const tl = { scene: null, clip: -1, dragging: false, pending: null };

function clockAt(s, i, into) {
  const c = s.clip_clock[i];
  if (!c) return null;
  const d = new Date(c + "Z");
  d.setUTCSeconds(d.getUTCSeconds() + Math.floor(into || 0));
  let h = d.getUTCHours();
  const m = String(d.getUTCMinutes()).padStart(2, "0");
  const ampm = h >= 12 ? "PM" : "AM";
  h = h % 12 || 12;
  return `${h}:${m} ${ampm}`;
}

/** Seconds of real time between the end of clip i-1 and the start of clip i, or null. */
function gapBefore(s, i) {
  if (i <= 0 || !s.clip_clock[i] || !s.clip_clock[i - 1]) return null;
  const a = Date.parse(s.clip_clock[i - 1] + "Z") / 1000 + s.clip_durations[i - 1];
  return Date.parse(s.clip_clock[i] + "Z") / 1000 - a;
}

/** A break in filming, as words ("2 min", "1 h 5 min", "next day"), or "" when there was none. */
function fmtGap(sec) {
  if (sec === null || Math.abs(sec) < BIG_GAP) return "";  // camera clock rounding
  if (sec < 0) return "out of order";
  if (sec >= 86400 * 1.5) return `${Math.round(sec / 86400)} days`;
  if (sec >= 20 * 3600) return "next day";
  if (sec >= 3600) { const h = Math.floor(sec / 3600), m = Math.round(sec % 3600 / 60); return `${h} h${m ? ` ${m} min` : ""}`; }
  return `${Math.round(sec / 60)} min`;
}

function gapWords(sec) {
  const g = fmtGap(sec);
  return !g ? "" : g === "out of order" ? "filmed before the clip ahead of it" : `after a ${g} break`;
}

export function clipAt(s, t) {
  let lo = 0, hi = s.clip_offsets.length - 1;
  while (lo < hi) { const mid = (lo + hi + 1) >> 1; if (s.clip_offsets[mid] <= t + 0.01) lo = mid; else hi = mid - 1; }
  return lo;
}

function frameAt(s, t) {
  const f = s.frames;
  if (!f.length) return -1;
  let best = 0;
  for (let i = 0; i < f.length; i++) if (Math.abs(f[i][0] - t) < Math.abs(f[best][0] - t)) best = i;
  return best;
}

// The strip under the player: as many stills as fit side by side, spread over the
// video. A tap plays from there; the one being watched is marked.
function drawStrip() {
  const s = tl.scene, el = $("#strip");
  if (!s) return;
  const n = Math.max(5, Math.min(10, Math.round(el.parentElement.clientWidth / 120)));
  if (tl.strip && tl.strip.s === s && tl.strip.n === n) return;
  tl.strip = { s, n };
  el.innerHTML = spread(s.frames.length, n).map(i =>
    `<button type="button" class="frame" data-seek="${s.frames[i][0]}" title="Play from ${fmtDur(s.frames[i][0])}" aria-label="Play from ${fmtDur(s.frames[i][0])}"><img loading="lazy" decoding="async" src="/media/frame/${enc(s.id)}/${i}" alt=""></button>`).join("");
  el.hidden = s.frames.length < 2;
  markStrip($("#video").currentTime || 0);
}
function markStrip(t) {
  const frames = [...document.querySelectorAll("#strip .frame")];
  const at = frames.findLastIndex(f => +f.dataset.seek <= t + 0.5);
  frames.forEach((f, i) => f.classList.toggle("now", i === Math.max(0, at)));
}
setup.push(() => new ResizeObserver(drawStrip).observe($("#strip").parentElement));

function buildTimeline(s) {
  tl.scene = s; tl.clip = -1; tl.follow = null;
  const total = s.duration || 1, n = s.clip_offsets.length;
  // Built as elements: the page's CSP forbids inline style attributes.
  const segs = document.createDocumentFragment();
  s.clip_offsets.forEach((o, i) => {
    const gap = gapBefore(s, i);
    const d = document.createElement("div");
    d.className = `seg${i % 2 ? " odd" : ""}${fmtGap(gap) ? " gap" : ""}`;
    d.dataset.i = i;
    d.style.left = `${(o / total * 100).toFixed(3)}%`;
    d.style.width = `${(s.clip_durations[i] / total * 100).toFixed(3)}%`;
    segs.appendChild(d);
  });
  $("#segs").replaceChildren(segs);
  $("#tl-end").textContent = fmtDur(total);
  $("#scrub").hidden = false;
  drawStrip();
  $("#clip-prev").disabled = $("#clip-next").disabled = n < 2;
  $("#speed").value = String($("#video").playbackRate || 1);
  renderFollow();
  updatePlayhead(0);
}

export function updatePlayhead(t) {
  const s = tl.scene;
  if (!s) return;
  $("#playhead").style.left = `${Math.min(100, t / (s.duration || 1) * 100)}%`;
  $("#tl-now").textContent = fmtDur(t);
  markStrip(t);
  const i = clipAt(s, t);
  if (i === tl.clip) return;
  tl.clip = i;
  document.querySelectorAll("#segs .seg").forEach(e => e.classList.toggle("played", +e.dataset.i < i));
  const n = s.clip_offsets.length;
  const when = clockAt(s, i);
  const gap = gapWords(gapBefore(s, i));
  $("#clip-info").innerHTML = n > 1
    ? `<b>Clip ${i + 1} of ${n}</b>${when ? ` · filmed ${esc(when)}` : ""}${gap ? ` · ${esc(gap)}` : ""}`
    : (when ? `Filmed ${esc(when)}` : "");
  renderClipMove();
}

// ---- a clip in the wrong video ----
// The first clip can go to the video before on the tape, the last to the one
// after. Nothing moves right away: the daily update joins the videos again.

/** The video next to s on its tape (dir -1 before, +1 after), if it touches s. */
function tapeNeighbour(s, dir) {
  let best = null;
  for (const o of state.scenes) {
    if (o.tape !== s.tape || o.id === s.id) continue;
    if (dir < 0 ? o.first_clip < s.first_clip && (!best || o.first_clip > best.first_clip)
                : o.first_clip > s.first_clip && (!best || o.first_clip < best.first_clip)) best = o;
  }
  if (!best) return null;
  return (dir < 0 ? best.last_clip === s.first_clip - 1 : best.first_clip === s.last_clip + 1) ? best : null;
}

function videoName(o) {
  return `“${o.title}”${o.date_label ? ` (${o.date_label})` : ""}`;
}

function renderClipMove() {
  const box = $("#clip-move"), s = tl.scene;
  if (!box || !s) return;
  const moves = (state.clipMoves || []).filter(m => m.tape === s.tape &&
    (m.from_scene === s.scene || m.to_scene === s.scene));
  const n = s.clip_offsets.length, i = tl.clip;
  const parts = moves.map(m => {
    const out = m.from_scene === s.scene;
    const other = state.byId.get(`${s.tape}:${out ? m.to_scene : m.from_scene}`);
    const where = other ? videoName(other) : "the video next to it";
    const what = out
      ? `Clip ${m.clip - s.first_clip + 1} is set to move to ${esc(where)}`
      : `A clip from ${esc(where)} is set to move into this video`;
    return `<div class="cm-row"><span>${what} at the next daily update (asked by ${esc(m.username)}).</span>${state.user.can_edit ? ` <button type="button" class="link" data-cm-undo="${m.id}">Undo</button>` : ""}</div>`;
  });
  if (state.user.can_edit && n > 1 && !moves.length) {
    const offer = [];
    if (i === 0 && tapeNeighbour(s, -1)) offer.push(`<button type="button" class="link" data-cm-ask="prev">This clip belongs to the video before…</button>`);
    if (i === n - 1 && tapeNeighbour(s, 1)) offer.push(`<button type="button" class="link" data-cm-ask="next">This clip belongs to the video after…</button>`);
    if (offer.length) parts.push(`<div class="cm-row muted">${offer.join(" ")}</div>`);
  }
  box.innerHTML = parts.join("");
  box.hidden = !parts.length;
}

setup.push(() => {
  $("#clip-move").addEventListener("click", async ev => {
    const s = tl.scene;
    if (!s) return;
    const box = $("#clip-move");
    const ask = ev.target.closest("[data-cm-ask]");
    if (ask) {
      const to = ask.dataset.cmAsk, other = tapeNeighbour(s, to === "prev" ? -1 : 1);
      if (!other) return;
      const clip = to === "prev" ? s.first_clip : s.last_clip;
      box.innerHTML = `<div class="cm-row">Move ${to === "prev" ? "the first" : "the last"} clip of this video to the ${to === "prev" ? "end" : "start"} of ${esc(videoName(other))}? Both videos are joined again at the next daily update, and you can Undo until then.</div>
        <div class="cm-row"><button type="button" class="pillbtn" data-cm-go="${to}" data-clip="${clip}">Move it</button> <button type="button" class="link" data-cm-cancel>Cancel</button> <span class="cm-msg muted small"></span></div>`;
      return;
    }
    if (ev.target.closest("[data-cm-cancel]")) return renderClipMove();
    const go = ev.target.closest("[data-cm-go]");
    const undo = ev.target.closest("[data-cm-undo]");
    if (!go && !undo) return;
    const btn = go || undo;
    btn.disabled = true;
    try {
      const r = go
        ? await api(`/api/scenes/${enc(s.id)}/move-clip`, { method: "POST", body: { clip: +go.dataset.clip, to: go.dataset.cmGo } })
        : await api(`/api/clip-moves/${enc(undo.dataset.cmUndo)}/undo`, { method: "POST" });
      state.clipMoves = r.clip_moves || [];
      renderClipMove();
    } catch (e) {
      btn.disabled = false;
      const msg = box.querySelector(".cm-msg");
      if (msg) msg.textContent = e.message;
      else box.insertAdjacentHTML("beforeend", `<div class="cm-row cm-msg">${esc(e.message)}</div>`);
    }
  });
});

function timeFromPointer(ev) {
  const r = $("#timeline").getBoundingClientRect();
  const x = Math.min(Math.max(ev.clientX - r.left, 0), r.width);
  return { t: x / r.width * (tl.scene.duration || 0), x };
}

function showHover(ev) {
  const s = tl.scene;
  if (!s) return;
  const { t, x } = timeFromPointer(ev);
  const fi = frameAt(s, t);
  const i = clipAt(s, t);
  const box = $("#hover");
  if (fi >= 0) {
    const src = `/media/frame/${enc(s.id)}/${fi}`;
    if ($("#hover-img").getAttribute("src") !== src) $("#hover-img").src = src;
  }
  const when = clockAt(s, i, t - s.clip_offsets[i]);
  const gap = t - s.clip_offsets[i] < 3 ? gapWords(gapBefore(s, i)) : "";
  $("#hover-label").innerHTML = `<b>${fmtDur(t)}</b> · clip ${i + 1}${when ? `<br>filmed ${esc(when)}` : ""}${gap ? `<br>${esc(gap)}` : ""}`;
  const w = $("#timeline").clientWidth;
  box.style.left = `${Math.min(Math.max(x, 98), w - 98)}px`;
  box.hidden = false;
}

export function seekTo(t) {
  const v = $("#video");
  tl.pending = t;
  updatePlayhead(t);
  requestAnimationFrame(() => {
    if (tl.pending === null) return;
    try { v.currentTime = tl.pending; } catch (e) { /* not loaded yet */ }
    tl.pending = null;
  });
}

export function stepClip(dir) {
  const s = tl.scene;
  if (!s) return;
  const v = $("#video");
  const i = clipAt(s, v.currentTime);
  // Going back from the middle of a clip first returns to its start.
  let target = dir < 0 && v.currentTime - s.clip_offsets[i] > 2 ? i : i + dir;
  target = Math.min(Math.max(target, 0), s.clip_offsets.length - 1);
  seekTo(s.clip_offsets[target] + 0.05);
  v.play().catch(() => {});
}

const timeline = $("#timeline");
setup.push(() => {
  timeline.addEventListener("pointerdown", ev => {
    if (!tl.scene) return;
    tl.dragging = true;
    timeline.setPointerCapture(ev.pointerId);
    seekTo(timeFromPointer(ev).t); showHover(ev);
  });
  timeline.addEventListener("pointermove", ev => {
    if (!tl.scene) return;
    showHover(ev);
    if (tl.dragging) seekTo(timeFromPointer(ev).t);
  });
});
const endDrag = ev => {
  tl.dragging = false;
  if (ev.pointerType !== "mouse") $("#hover").hidden = true;
};
setup.push(() => {
  timeline.addEventListener("pointerup", endDrag);
  timeline.addEventListener("pointercancel", endDrag);
  timeline.addEventListener("pointerleave", () => { if (!tl.dragging) $("#hover").hidden = true; });
  timeline.addEventListener("keydown", ev => {
    const v = $("#video");
    if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
      ev.preventDefault(); ev.stopPropagation();
      seekTo(Math.max(0, v.currentTime + (ev.key === "ArrowLeft" ? -10 : 10)));
    }
  });
  $("#clip-prev").addEventListener("click", () => stepClip(-1));
  $("#clip-next").addEventListener("click", () => stepClip(1));
  $("#speed").addEventListener("change", ev => { $("#video").playbackRate = +ev.target.value; });
});

export function closeScene(push = true) {
  if (!state.open) return;
  const v = $("#video");
  saveProgress(true);
  shrinkTo(v, `[data-open="${CSS.escape(state.open)}"],[data-home-scene="${CSS.escape(state.open)}"]`);
  v.pause(); v.removeAttribute("src"); v.load();
  state.open = null;
  $("#scene").hidden = true;
  document.body.classList.remove("noscroll");
  if (push) history.pushState(null, "", hashFor(null));
  if (state.home) renderHome();  // "Pick up where you left off" now has this one
}

/** Open the next (``dir`` 1) or previous video of the list it came from (see
 * playOrder); false at the end of the list, where playing on stops. */
export function step(dir, play = false) {
  const { list: order } = playOrder();
  const i = order.findIndex(x => x.id === state.open);
  const next = i >= 0 ? order[i + dir] : null;
  if (!next) return false;
  openScene(next.id, false);
  history.replaceState(histState(), "", hashFor(next.id));
  if (play) $("#video").play().catch(() => {});
  return true;
}

function when(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

// "· Ann is 2": the children in it, when their birth date and the day say so.
function agesIn(s) {
  if (!pp.list || !s.year || s.approximate) return "";
  const when = String(s.date || s.year).slice(0, s.date_precision === "day" ? 10 : s.date_precision === "month" ? 7 : 4);
  return scenePeople(s).map(name => {
    const p = pp.list.named.find(x => x.name === name), age = p && p.birthday ? ageOn(p.birthday, when) : null;
    return age != null && age < 18 ? ` · ${esc(shortName(name))} is ${age || "a baby"}` : "";
  }).slice(0, 4).join("");
}

// What to watch next: the rest of that day (else what is beside it on its tape),
// then the same occasion in other years.
const AROUND_MOST = 12;
let aroundRows = [];
export function renderAround(s = state.byId.get(state.open)) {
  if (!s) return;
  const all = state.scenes.filter(x => !x.blank).concat(state.items.filter(x => photoShown(x, state.hideCls)));
  const day = sameDayOf(s, all), beside = tapeAround(s, state.scenes);
  aroundRows = [...(day.length ? [{ title: "The same day", list: day, days: s.date.slice(0, 10) }] : beside.length ? [{ title: "Before and after on this tape", list: beside, tape: true }] : []),
    ...otherYearsOf(s, all, scenePeople).map(o => ({ title: `${o.occasion} in other years`, list: o.list, occasion: o.occasion }))];
  const card = (x, row) => {
    const video = itemKind(x) === "video", title = video ? x.title : x.caption || x.title || x.people.map(shortName).join(", ");
    return `<button type="button" class="acard" data-around="${row}" data-id="${esc(x.id)}">
        <span class="thumb"><img loading="lazy" decoding="async" src="${video ? thumbUrl(x) : `/media/photo/${x.mid}/thumb${coverAt(x)}`}" alt=""${inColour(x)} data-drop-broken>${video ? `<span class="dur">${fmtDur(x.duration)}</span>` : x.clip ? `<span class="dur">▶ Video</span>` : ""}</span>
        <b>${esc(title || "Photo")}</b><small class="muted">${esc(aroundRows[row].occasion ? String(x.year) : aroundRows[row].tape ? x.date_label : video ? "Video" : "Photo")}</small></button>`;
  };
  $("#around").innerHTML = aroundRows.map((r, i) => `<section><div class="hsec-h"><h2>${esc(r.title)}</h2>${r.list.length > AROUND_MOST
    ? `<button type="button" class="link" data-around-all="${i}">See all${r.days ? ` ${r.list.length + 1}` : ""}</button>` : ""}</div>
      <div class="acards">${r.list.slice(0, AROUND_MOST).map(x => card(x, i)).join("")}</div></section>`).join("");
}
setup.push(() => {
  $("#around").addEventListener("click", ev => {
    const all = ev.target.closest("[data-around-all]"), t = ev.target.closest("[data-around]");
    if (all) {
      const r = aroundRows[+all.dataset.aroundAll];
      closeScene(false); closeSections();
      showOnly(r.days ? { days: [r.days] } : { kinds: [KIND_LABELS.video], occasions: [r.occasion] });
      return;
    }
    if (!t) return;
    const r = aroundRows[+t.dataset.around], x = r.list.find(y => y.id === t.dataset.id);
    if (itemKind(x) === "video") {
      // (Next goes on through this row, the video it was opened from included; or
      // through the whole tape, of which the row shows the nearest.)
      const list = r.tape ? state.scenes.filter(y => y.tape === x.tape && !y.blank)
        : [state.byId.get(state.open), ...r.list.filter(y => itemKind(y) === "video")];
      if (r.occasion) list.sort((a, b) => a.year - b.year);
      if (r.tape) list.sort((a, b) => a.first_clip - b.first_clip);
      setPlayList(list.map(y => y.id), r.tape ? "on this tape" : r.days ? "of the same day" : `of ${r.title}`);
      openScene(x.id);
    } else {
      $("#video").pause();
      const photos = r.list.filter(y => itemKind(y) !== "video");
      openPhotoView(photos, photos.indexOf(x));
    }
  });
});

// What the family says about it, under the player.
function renderTalk(s) {
  const comments = (s.comments || []).map(c => `<li><div class="c-head"><b>${esc(c.display_name || c.username)}</b> · ${when(c.created_at)}${c.username === state.user.username ? ` <button class="link" data-del-comment="${c.id}">delete</button>` : ""}</div><div class="c-text">${esc(c.text)}</div></li>`).join("");
  $("#talk").innerHTML = `<h3>Comments</h3>
      <ul class="comments">${comments || `<li class="muted">No comments yet. Know who's here or when this was? Say so.</li>`}</ul>
      <form id="comment-form" class="comment-form"><textarea name="text" rows="2" maxlength="4000" placeholder="Add a comment or memory"></textarea><button type="submit">Post</button></form>`;
}

export function renderInfo() {
  const s = state.byId.get(state.open);
  if (!s) return;
  renderTalk(s);
  if (state.editing) return renderEditor(s);
  const tag = (kind, v) => `<button class="chip small" data-filter="${esc(kind)}" data-value="${esc(v)}">${esc(v)}</button>`;
  $("#info").innerHTML = `
      <h2 id="scene-title">${esc(s.title)}</h2>
      <div class="when-line">${esc(s.date_label)}${s.approximate && s.year ? ` <span class="pill">approximate</span>` : ""}<span id="ages">${agesIn(s)}</span></div>
      <div class="vacts">${collectIcons(`scene:${s.id}`)}<button type="button" class="vact" data-link title="Whoever has a login here can open it"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 16V4M7 9l5-5 5 5M4 15v5h16v-5"/></svg><span aria-live="polite">${shareWord(s.id)}</span></button>
        <button type="button" class="vact" id="scene-more" aria-expanded="${!!state.moreDetails}" aria-controls="more-panel"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M5 12h.01M12 12h.01M19 12h.01"/></svg>More</button></div>
      <div class="more-panel" id="more-panel"${state.moreDetails ? "" : " hidden"}>
        <div class="mp-do">${state.user.can_edit ? `<button id="edit" type="button" class="pillbtn big">Edit</button>` : ""}${state.user.can_edit && state.facesOn ? `<button type="button" class="pillbtn big" data-naming="1">Say who is in it</button>` : ""}${tapeHasMore(s) ? `<button type="button" class="pillbtn big" data-tape>See the whole tape</button>` : ""}<button type="button" class="pillbtn big" data-fine>Timeline, clips and speed</button></div>
        ${state.user.is_admin ? `<div class="row vis-row"><span class="lbl">Who can see this</span>${visControl([`scene:${s.id}`], s.visibility, true)}</div>` : ""}
        ${s.setting ? `<p class="muted small">${esc(s.setting)}</p>` : ""}
        ${fromTape(s) ? `<p class="muted small">From tape ${esc(s.tape)}, video ${s.scene} on it${s.source.file ? `. In the original file ${esc(s.source.file)} it runs from ${esc(s.source.start)} to ${esc(s.source.end)}` : ""}.</p>` : ""}
        <p class="mp-links"><button id="history" type="button" class="link">Who changed what</button><button type="button" class="link" data-report>Report a problem</button></p>
        <div id="history-list"></div>
      </div>
      ${s.description ? `<p class="desc">${esc(s.description)}</p>` : ""}
      ${cutWaits(s) ? `<p class="muted small">Where this video starts or ends changes at the next daily update. The page of the whole tape says how.</p>` : ""}
      ${state.facesOn ? `${s.people.length ? "" : state.nobody.has(s.id) ? `<p class="muted">Nobody to name in this one.${state.user.can_edit ? ` <button type="button" class="link" data-nobody-off>Take that back</button>` : ""}</p>` : ""}${faceRowHtml(s, "scene")}`
        : s.people.length ? `<div class="row">${s.people.map(p => tag("people", p)).join("")}</div>` : ""}
      ${s.occasions.length || s.activities.length ? `<div class="row tags">${s.occasions.map(o => tag("occasions", o)).join("")}${s.activities.map(a => tag("activities", a)).join("")}</div>` : ""}
      ${placeRow(s)}`;
  fillFaceRows();
}

setup.push(() => {
  // "Nobody to name" is one answer for everyone, so any editor can take it back here
  // (the video then returns to the Who's in it list).
  $("#info").addEventListener("click", ev => {
    const t = ev.target.closest("[data-nobody-off]");
    if (!t || !state.open) return;
    t.disabled = true;
    mark({ kind: "nobody", scenes: [state.open], on: false })
      .then(() => { renderInfo(); updateHelpCount(); })
      .catch(e => { t.disabled = false; t.textContent = e.message; });
  });

  // What is behind More stays open from one video to the next once someone opened it.
  $("#info").addEventListener("click", ev => {
    if (ev.target.closest("#scene-more")) {
      state.moreDetails = !state.moreDetails;
      $("#more-panel").hidden = !state.moreDetails;
      $("#scene-more").setAttribute("aria-expanded", String(state.moreDetails));
    } else if (ev.target.closest("[data-fine]")) {
      $("#fine").open = true;
      $("#fine").scrollIntoView({ block: "center" });
    } else if (ev.target.closest("[data-link]")) sendLink();
  });
});

// The video's address, to send to someone: with the phone's own way to share, else copied.
// (It opens for whoever has a login here and may see it.)
// ``linkSaid``: what the button says for a moment after that. (Kept apart from the button, which
// is drawn anew when the library comes in again.)
let linkSaid = null;
const shareWord = id => linkSaid && linkSaid.id === id ? linkSaid.word : "Share";

async function sendLink() {
  const s = state.byId.get(state.open), url = `${location.origin}${location.pathname}#${new URLSearchParams({ scene: s.id })}`;
  const phone = window.matchMedia("(hover: none)").matches;
  const draw = () => { const el = $("#info [data-link] span"); if (el) el.textContent = shareWord(state.open); };
  const say = word => {
    const said = linkSaid = { id: s.id, word };
    draw();
    setTimeout(() => { if (linkSaid === said) { linkSaid = null; draw(); } }, 2500);
  };
  try {
    if (phone && navigator.share) { await navigator.share({ title: s.title, url }); return; }
    await navigator.clipboard.writeText(url);
    say("Link copied");
  } catch (e) {
    if (e.name === "AbortError") return;  // (they closed the phone's own sheet)
    say("Not copied");
  }
}

function mapLink(s) {
  if (s.gps) return `https://maps.apple.com/?ll=${s.gps[0]},${s.gps[1]}&q=${enc(s.location || s.area || "Here")}`;
  const q = [s.edited.includes("location") ? s.location : "", s.area].filter(Boolean).join(", ");
  return q ? `https://maps.apple.com/?q=${enc(q)}` : null;
}

function placeRow(s) {
  const parts = [];
  if (s.location) parts.push(`<span>${esc(s.location)}</span>`);
  if (s.area) parts.push(`<button class="chip small" data-filter="areas" data-value="${esc(s.area)}">${esc(s.area)}</button>`);
  if (!parts.length && !s.gps) return "";
  const link = mapLink(s);
  const how = s.gps ? "exact spot" : (s.edited.includes("location") ? "" : (s.area ? "approximate" : ""));
  return `<div class="row"><span class="place">${parts.join(" ")}${how ? ` <span class="pill">${how}</span>` : ""}${link ? ` <a class="small" href="${esc(link)}" target="_blank" rel="noopener noreferrer">Map</a>` : ""}</span></div>`;
}

function renderEditor(s) {
  // (A chip of someone the site knows as a person carries their id: saved, the
  // list says who it means even if they were renamed since the page loaded.)
  const pids = s.people_ids || [];
  const peopleChips = s.people.map((p, i) => `<span class="chip small edit-chip" data-name="${esc(p)}"${pids[i] != null ? ` data-pid="${pids[i]}"` : ""}>${esc(p)} <button type="button" data-drop-person="${esc(p)}" aria-label="Remove ${esc(p)}">×</button></span>`).join("");
  const known = new Set(["Birthday", "Christmas", "Halloween", "Easter", "Thanksgiving", "Wedding", "Graduation", ...state.vocab.occasions]);
  const occ = [...known].sort().map(o => `<label class="check"><input type="checkbox" name="occ" value="${esc(o)}"${s.occasions.includes(o) ? " checked" : ""}> ${esc(o)}</label>`).join("");
  const exactDate = s.date_precision === "guess" ? "" : (s.date || "");
  $("#info").innerHTML = `
      <form id="edit-form" class="edit">
        <label>Title<input name="title" value="${esc(s.title)}" maxlength="200"></label>
        <div class="two">
          <label>Date<input name="date" value="${esc(exactDate)}" placeholder="1996, 1996-09 or 1996-09-14" inputmode="numeric"></label>
          <label class="check"><input type="checkbox" name="approx"${s.approximate && exactDate ? " checked" : ""}> Approximate</label>
        </div>
        <div class="field"><span>People</span><div class="people-edit" id="people-edit">${peopleChips}</div>
          <div class="add-person"><input id="person-input" list="people-list" placeholder="Add a name" autocomplete="off"><button type="button" id="person-add">Add</button></div>
          <datalist id="people-list">${state.vocab.names.map(p => `<option value="${esc(p)}">`).join("")}</datalist>
          ${faceRowHtml(s, "edit")}</div>
        <div class="field"><span>Occasion</span><div class="occ">${occ}</div>
          <input name="occ_new" placeholder="Other occasion (e.g. Family reunion)" maxlength="60"></div>
        <div class="field"><span>Place</span>
          <div class="two-eq">
            <label>Spot<input name="location" value="${esc(s.location)}" maxlength="200" placeholder="Grandma's house, or 1234 Main St"></label>
            <label>Area${placeInput(s.area, "Town, State")}</label>
          </div>
          ${tapePlaceHtml(s)}
          <label>GPS (optional)<input name="gps" value="${s.gps ? esc(s.gps.join(", ")) : ""}" placeholder="34.1478, -118.1445, or paste a Google or Apple Maps link" autocomplete="off"></label>
          <span class="hint">Give whatever you know. An area alone is fine; GPS marks the exact spot on a map.</span>
        </div>
        <label>Description<textarea name="description" rows="4" maxlength="4000">${esc(s.description)}</textarea></label>
        ${fromTape(s) ? `<div class="field"><span>Start and end</span><button type="button" class="link edit-cut" data-tape="change">Change where this video starts or ends</button></div>` : ""}
        <p class="edit-error" id="edit-error" role="alert"></p>
        <div class="actions"><button type="submit">Save</button><button type="button" class="link" id="edit-cancel">Cancel</button></div>
        <p class="muted small">Edits are saved with your name and can be changed back. The original tape is never touched.</p>
      </form>`;
  $("#edit-form [name=title]").focus();
  fillFaceRows();
}

function editorPeople() {
  return [...document.querySelectorAll("#people-edit .edit-chip")].map(e => e.dataset.name);
}
// Who each of them is: the person's id, or null for a name typed just now.
function editorPeopleIds() {
  return [...document.querySelectorAll("#people-edit .edit-chip")].map(e => e.dataset.pid ? +e.dataset.pid : null);
}

export function addPersonChip() {
  const input = $("#person-input");
  const name = input.value.trim().replace(/\s+/g, " ");
  if (!name) return;
  const match = state.vocab.names.find(p => p.toLowerCase() === name.toLowerCase());
  const final = match || name;
  if (!editorPeople().some(p => p.toLowerCase() === final.toLowerCase())) {
    $("#people-edit").insertAdjacentHTML("beforeend", `<span class="chip small edit-chip" data-name="${esc(final)}">${esc(final)} <button type="button" data-drop-person="${esc(final)}" aria-label="Remove">×</button></span>`);
  }
  input.value = ""; input.focus();
}

export async function saveEdit(form) {
  const s = state.byId.get(state.open);
  if ($("#person-input").value.trim()) addPersonChip();
  const occ = [...form.querySelectorAll("[name=occ]:checked")].map(i => i.value);
  const extra = form.occ_new.value.trim();
  if (extra && !occ.some(o => o.toLowerCase() === extra.toLowerCase())) occ.push(extra);
  const body = {
    title: form.title.value, description: form.description.value,
    location: form.location.value, area: form.area.value, gps: form.gps.value.trim() || null,
    people: editorPeople(), people_ids: editorPeopleIds(), occasions: occ,
  };
  const date = form.date.value.trim();
  const wasDate = s.date_precision === "guess" ? "" : (s.date || "");
  if (date !== wasDate || form.approx.checked !== (s.approximate && !!wasDate)) {
    body.date = date || null; body.date_approximate = form.approx.checked;
  }
  try {
    const updated = await api(`/api/scenes/${enc(s.id)}`, { method: "PATCH", body });
    replaceScene(updated);
    await tapePlace(form, s.id);
    state.editing = false;
    refresh(); renderInfo(); renderAround();
  } catch (e) { $("#edit-error").textContent = e.message; }
}

export async function showHistory() {
  const s = state.byId.get(state.open);
  const rows = await api(`/api/scenes/${enc(s.id)}/history`);
  const fmt = v => v === null ? "(back to original)" : Array.isArray(v) && typeof v[0] === "number" ? v.join(", ") : v === true ? "yes" : v === false ? "no" : Array.isArray(v) ? v.join(", ") : String(v);
  const names = { title: "Title", description: "Description", location: "Place", date: "Date",
    date_approximate: "Approximate", people: "People", occasions: "Occasion",
    area: "Area", gps: "GPS" };
  $("#history-list").innerHTML = rows.length
    ? `<ul class="history">${rows.map(r => `<li><b>${esc(r.display_name || r.username)}</b> · ${when(r.created_at)} · ${esc(names[r.field] || r.field)}: ${esc(fmt(r.value))}</li>`).join("")}</ul>`
    : `<p class="muted small">No edits yet; everything shown comes from the tape catalog.</p>`;
}
