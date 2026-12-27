// cast.js: who is in a video: the row of faces under it.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import {
  closeFaces, drawFaceBoxes, fx, loadFaces, nextFace, openFacePop, openFaces, playMoment,
  removeFace, renderIdle, saveFace, showFaceItem, skipFace, stopMoment, undoFace, unskipFaces
} from "./faces.js";
import { fmtDur, refresh, replaceScene } from "./library.js";
import { nowTagClose, nowTagFor, nowTagHtml, nowTagOpen, nowTick } from "./nowtag.js";
import { clipAt, closeScene, renderInfo, seekTo, tl } from "./video.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- who's in it: a face for each person, like a film's cast list ----
// Shown with People wherever a video's People are (scene page, Edit details,
// Help label). Named people show their clearest face; faces nobody has named
// yet come first with "Who?" and open the Faces sheet on that face. While the
// video plays, the people in the shot on screen light up.

export const faceCache = new Map();  // scene id -> promise of its faces

function facesData(sid) {
  if (!faceCache.has(sid)) {
    const p = api(`/api/scenes/${enc(sid)}/faces`);
    p.catch(() => faceCache.delete(sid));
    faceCache.set(sid, p);
  }
  return faceCache.get(sid);
}

export function faceRowHtml(s, where) {
  return state.facesOn ? `<div class="face-row" data-face-row="${esc(s.id)}" data-where="${where}"></div>` : "";
}

export function fillFaceRows() {
  document.querySelectorAll("[data-face-row]").forEach(async el => {
    const sid = el.dataset.faceRow;
    let data;
    try { data = await facesData(sid); } catch (e) { return; }
    if (el.isConnected && el.dataset.faceRow === sid) renderFaceRow(el, state.byId.get(sid), data);
  });
}

function area(b) { return (b[2] - b[0]) * (b[3] - b[1]); }

// One entry per named person (their largest face on a still) and one per
// unnamed face on a still. Faces tagged on video frames have no picture to
// crop, so they only count towards who is on screen.
function castOf(s, data) {
  const byName = new Map(), unnamed = [];
  data.stills.forEach((faces, i) => faces.forEach(f => {
    const t = s.frames[i] ? s.frames[i][0] : 0;
    if (!f.name) { if (!f.aside) unnamed.push({ still: i, face: f, times: [t] }); return; }
    const k = f.name.toLowerCase(), cur = byName.get(k);
    if (!cur) byName.set(k, { name: f.name, still: i, face: f, times: [t] });
    else {
      cur.times.push(t);
      if (area(f.box) > area(cur.face.box)) Object.assign(cur, { still: i, face: f });
    }
  }));
  for (const f of data.video) {
    if (!f.name) continue;
    const k = f.name.toLowerCase();
    if (!byName.has(k)) byName.set(k, { name: f.name, still: null, face: f, times: [] });
    byName.get(k).videoMs = [...(byName.get(k).videoMs || []), f.frame_ms];
  }
  // Face tracks: whole stretches of the video a person is on screen.
  for (const r of data.tracks || []) {
    const c = byName.get(r.name.toLowerCase());
    if (c) c.tracks = [...(c.tracks || []), r];
  }
  // The cast is the video's People list, which an editor may have changed by
  // hand; faces only supply each person's picture and when they're on screen.
  // People typed in with no face yet show their initial.
  const people = s.people.map(p => {
    const c = byName.get(p.toLowerCase());
    return c ? { ...c, name: p } : { name: p, still: null, face: null, times: [] };
  }).sort((a, b) => (b.times.length + (b.face ? 1 : 0)) - (a.times.length + (a.face ? 1 : 0)) || a.name.localeCompare(b.name));
  // Named on a face here but not on the People list (the face scan's names,
  // or a tag that may be wrong): shown too, so it can be seen and fixed.
  const listed = new Set(s.people.map(p => p.toLowerCase()));
  for (const c of byName.values()) if (!listed.has(c.name.toLowerCase())) people.push({ ...c, tagged: true });
  unnamed.sort((a, b) => area(b.face.box) - area(a.face.box));
  return { people, unnamed, stills: data.stills.length };
}

function renderFaceRow(el, s, data) {
  if (!s) return;
  const cast = castOf(s, data);
  el._cast = cast;
  el._faces = data;
  const edit = state.user.can_edit;
  // On the video's own page the naming is behind one line, open for whoever helps
  // (state.naming, from one video to the next).
  const page = el.dataset.where === "scene" && !state.editing, folded = page && !state.naming && !nowTagOpen(s.id);
  const shownUnnamed = edit && !folded ? cast.unnamed.slice(0, 8) : [];
  const pic = c => c.face && (c.still != null || c.face.frame_ms != null);
  const card = (c, name) => `<button type="button" class="fcast${name ? "" : " who"}${c.tagged ? " tagged" : ""}"
        ${c.face && c.still != null ? `data-face-pick="${c.still}:${c.face.id}"` : ""} ${c.face && c.still == null && c.face.frame_ms != null ? `data-face-vpick="${c.face.frame_ms}:${c.face.id}"` : ""} ${name ? `data-face-person="${esc(name)}"` : ""}
        title="${name ? esc(name) + (c.tagged ? ": tagged on a face here, not on the People list" : "") : "Who is this? Tap to say"}"><span class="fimg">${pic(c) ? "" : `<b>${esc((name || "?").trim().charAt(0).toUpperCase())}</b>`}</span><span class="fname">${name ? esc(name) : (c.face && c.face.suggest ? `${esc(c.face.suggest)}?` : "Who?")}</span></button>`;
  // (Every face without a name: on the stills, and on the video's own frames.)
  const left = cast.unnamed.length + data.video.filter(f => !f.name && !f.aside).length;
  // While the video plays, the ones on screen are asked about beside it (nowtag.js).
  // (Its panel also says what was just saved, so it outlasts the last face named.)
  if (el.dataset.where === "scene") nowTagFor(s.id);
  const nowOn = edit && page && !folded && (left > 0 || nowTagOpen(s.id));
  const hint = edit && left
    ? `${left} face${left > 1 ? "s" : ""} not named yet.`
    : (cast.people.length ? "" : (cast.stills ? "No faces found in the pictures." : ""));
  // Someone with no clear face (back to the camera, far away): add them by name.
  // (Not while Edit details is open: it has its own People box, and redrawing
  // the page would throw away what's typed there.)
  const add = edit && !state.editing && !folded ? `<button type="button" class="fcast add" data-face-add title="Add someone who's in this video"><span class="fimg"><b>+</b></span><span class="fname">Add person</span></button>` : "";
  el.innerHTML = `${cast.people.length || shownUnnamed.length || add ? `<div class="fcasts">${cast.people.map(c => card(c, c.name)).join("")}${shownUnnamed.map(c => card(c, null)).join("")}${add}</div>` : ""}
      ${add ? `<form class="fadd" data-face-add-form hidden><input name="who" list="fadd-people" placeholder="Who's in it? Type a name" autocomplete="off" aria-label="Name">
        <datalist id="fadd-people">${state.vocab.names.map(p => `<option value="${esc(p)}">`).join("")}</datalist>
        <button type="submit" class="pillbtn">Add</button> <button type="button" class="link small" data-face-add-cancel>Cancel</button></form>` : ""}
      ${faceAdds.has(s.id) && !state.editing ? `<div class="muted small fadd-msg">${esc(faceAdds.get(s.id).text)} <button type="button" class="link small" data-face-add-undo>Undo</button></div>` : ""}
      ${nowOn ? nowTagHtml() : ""}
      ${folded ? (edit && left ? `<button type="button" class="name-line" data-naming="1"><span>${left === 1 ? "1 more face has no name yet" : `${left.toLocaleString()} more faces have no name yet`}</span><b>Help</b></button>` : "")
        : `<div class="face-row-foot">${hint ? `<span class="muted small">${hint}</span>` : ""}
        ${edit && left ? `<button type="button" class="pillbtn" data-face-queue>Name them one by one</button>` : ""}
        <button type="button" class="link small" data-face-all>${edit ? "See or fix faces in the pictures" : "See the faces in the pictures"}</button>
        ${page ? `<button type="button" class="link small" data-naming="">Hide this</button>` : ""}</div>`}`;
  // Crops: positioned with the CSSOM since the page's policy blocks inline styles.
  el.querySelectorAll("[data-face-pick]").forEach(b => {
    const [still, id] = b.dataset.facePick.split(":").map(Number);
    const face = data.stills[still].find(f => f.id === id);
    cropFace(b.querySelector(".fimg"), `/media/frame/${enc(s.id)}/${still}`, face.box);
  });
  el.querySelectorAll("[data-face-vpick]").forEach(b => {
    const [ms, id] = b.dataset.faceVpick.split(":").map(Number);
    const face = data.video.find(f => f.id === id);
    if (face) cropFace(b.querySelector(".fimg"), `/media/vframe/${enc(s.id)}/${ms}`, face.box);
  });
  markOnScreen(el);
  nowTick(el);
  if (el.dataset.where === "scene" && tl.follow) {
    el.querySelectorAll(".fcast").forEach(b => b.classList.toggle("following", b.dataset.facePerson === tl.follow.name));
  }
}

// Show the face's box, widened to a square with some room around it (``room``
// times its longer side). The picture's shape is read once it loads (the browser
// caches it for the crop).
export function cropFace(div, url, box, done, room = 1.6) {
  const img = new Image();
  img.onload = () => {
    const A = img.naturalWidth / img.naturalHeight || 4 / 3;
    const cx = (box[0] + box[2]) / 2, cy = (box[1] + box[3]) / 2;
    const side = Math.min(1, Math.max((box[2] - box[0]) * A, box[3] - box[1]) * room);
    const w = side / A, h = side;
    const left = Math.min(Math.max(cx - w / 2, 0), 1 - w), top = Math.min(Math.max(cy - h / 2, 0), 1 - h);
    div.style.backgroundImage = `url("${url}")`;
    div.style.backgroundSize = `${100 / w}% ${100 / h}%`;
    div.style.backgroundPosition = `${w < 1 ? left / (1 - w) * 100 : 0}% ${h < 1 ? top / (1 - h) * 100 : 0}%`;
    if (done) done();
  };
  img.src = url;
}

// The shot on screen is the last still at or before the playhead.
function markOnScreen(el, t) {
  const cast = el._cast, s = state.byId.get(el.dataset.faceRow);
  if (!cast || !s) return;
  if (t == null) {
    const v = el.dataset.where === "label" ? $("#label-video") : $("#video");
    if (!v || state.open !== s.id && el.dataset.where !== "label") return;
    t = v.currentTime;
    if (!t) return;
  }
  let still = -1;
  s.frames.forEach((f, i) => { if (f[0] <= t + 0.5) still = i; });
  const now = c => (still >= 0 && c.times.includes(s.frames[still][0]))
    || (c.videoMs || []).some(ms => Math.abs(ms / 1000 - t) < 3)
    || (c.still === still && still >= 0);
  const all = [...cast.people, ...cast.unnamed];
  el.querySelectorAll(".fcast").forEach((b, i) => b.classList.toggle("now", !!all[i] && now(all[i]) && t > 0));
}

// When one person is on screen in this video, as [start, end] seconds: the
// shot of each still they're on (until the next still, the clip's end or 20 s),
// a few seconds around each face tagged on the video, and their face tracks.
function momentsOf(s, c) {
  if (!s || !c) return [];
  const total = s.duration || 0, iv = [];
  const clipEnd = t => { const i = clipAt(s, t); return s.clip_offsets[i] + (s.clip_durations[i] || 0); };
  for (const t of c.times || []) {
    const next = s.frames.find(f => f[0] > t + 0.01);
    iv.push([t, Math.min(next ? next[0] : total, clipEnd(t), t + 20)]);
  }
  for (const ms of c.videoMs || []) {
    if (ms == null) continue;
    iv.push([Math.max(0, ms / 1000 - 1.5), Math.min(total || Infinity, ms / 1000 + 1.5)]);
  }
  for (const r of c.tracks || []) iv.push([r.start_ms / 1000, Math.max(r.end_ms, r.start_ms + 500) / 1000]);
  iv.sort((a, b) => a[0] - b[0]);
  const out = [];
  for (const [a, b] of iv) {
    if (out.length && a <= out[out.length - 1][1] + 1) out[out.length - 1][1] = Math.max(out[out.length - 1][1], b);
    else out.push([a, b]);
  }
  return out;
}

function followPerson(name, cast) {
  tl.follow = name ? { name, moments: momentsOf(tl.scene, cast) } : null;
  renderFollow();
  if (tl.follow) $("#fine").open = true;  // (where the moments are marked)
  if (tl.follow && tl.follow.moments.length) followStep(1, true);
}

export function renderFollow() {
  const bar = $("#follow"), layer = $("#moments"), f = tl.follow;
  layer.replaceChildren();
  document.querySelectorAll('[data-where="scene"] .fcast').forEach(b =>
    b.classList.toggle("following", !!f && b.dataset.facePerson === f.name));
  if (!f || !tl.scene) { bar.hidden = true; bar.innerHTML = ""; return; }
  const total = tl.scene.duration || 1;
  // Built as elements: the page's CSP forbids inline style attributes.
  for (const [a, b] of f.moments) {
    const m = document.createElement("div");
    m.className = "moment";
    m.style.left = `${(a / total * 100).toFixed(3)}%`;
    m.style.width = `${Math.max(0.4, (b - a) / total * 100).toFixed(3)}%`;
    layer.appendChild(m);
  }
  const n = f.moments.length, secs = f.moments.reduce((sum, [a, b]) => sum + b - a, 0);
  bar.innerHTML = n
    ? `<span class="fl-who"><b>${esc(f.name)}</b> <span class="muted small">on screen ${n === 1 ? "once" : `${n} times`}, about ${esc(fmtDur(secs))}</span></span>
        <button type="button" class="pillbtn" data-fl="-1" title="Previous moment with ${esc(f.name)}">&lsaquo; Previous</button>
        <button type="button" class="pillbtn" data-fl="1" title="Next moment with ${esc(f.name)}">Next &rsaquo;</button>
        <button type="button" class="link small" data-fl-all>All ${esc(f.name)}'s videos</button>
        <button type="button" class="icon small" data-fl-off aria-label="Stop following">&times;</button>`
    : `<span class="fl-who"><b>${esc(f.name)}</b> <span class="muted small">is in this video's People, but no face of theirs is tagged yet, so there's nowhere to jump to.</span></span>
        <button type="button" class="link small" data-fl-all>All ${esc(f.name)}'s videos</button>
        <button type="button" class="icon small" data-fl-off aria-label="Close">&times;</button>`;
  bar.hidden = false;
}

// Jump to the next (or previous) moment with the followed person, and play.
function followStep(dir, first = false) {
  const f = tl.follow, v = $("#video");
  if (!f || !f.moments.length) return;
  const t = v.currentTime || 0;
  let target;
  if (first) target = f.moments.find(([a, b]) => b > t + 0.5) || f.moments[0];
  else if (dir > 0) target = f.moments.find(([a]) => a > t + 0.5) || f.moments[0];
  else target = [...f.moments].reverse().find(([a]) => a < t - 2) || f.moments[f.moments.length - 1];
  if (first && target[0] <= t && t < target[1]) return;  // already watching them
  seekTo(Math.max(0, target[0] - 0.3));
  v.play().catch(() => {});
}

setup.push(() => {
  $("#follow").addEventListener("click", ev => {
    const b = ev.target.closest("button");
    if (!b) return;
    if (b.dataset.fl) followStep(+b.dataset.fl);
    else if (b.dataset.flOff !== undefined) followPerson(null);
    else if (b.dataset.flAll !== undefined && tl.follow) {
      const name = tl.follow.name;
      closeScene(true);
      state.picked.people.add(name); refresh();
      window.scrollTo(0, 0);
    }
  });
});

export function onScreenTick(where, t) {
  document.querySelectorAll(`[data-face-row][data-where="${where}"]`).forEach(el => {
    markOnScreen(el, t);
    if (where === "scene") nowTick(el, t);
  });
}

setup.push(() => {
  document.addEventListener("click", ev => {
    const t = ev.target.closest && ev.target.closest("[data-naming]");
    if (!t) return;
    state.naming = !!t.dataset.naming;
    if (!state.naming) nowTagClose();
    fillFaceRows();
  });
});

export function openFacesFrom(row, focus) {
  const sid = row.dataset.faceRow;
  const src = row.dataset.where === "label"
    ? ($("#peek-bar").hidden ? $("#label-video") : null)
    : $("#video");
  openFaces(sid, 0, src, focus);
}

setup.push(() => {
  document.addEventListener("click", ev => {
    const t = ev.target.closest && ev.target.closest("[data-face-pick],[data-face-vpick],[data-face-all],[data-face-queue],[data-face-person]");
    if (!t) return;
    const row = t.closest("[data-face-row]");
    if (!row) return;
    ev.preventDefault();
    // On the scene page a person shows when they're on screen, with buttons to
    // jump between those moments (and a link to their other videos); while
    // editing or labelling it opens their face to check or fix.
    if (t.dataset.facePerson != null && row.dataset.where === "scene" && !state.editing) {
      const name = t.dataset.facePerson;
      if (tl.follow && tl.follow.name === name) followPerson(null);
      else followPerson(name, (row._cast ? row._cast.people : []).find(c => c.name === name));
    } else if (t.dataset.facePick) {
      const [still, faceId] = t.dataset.facePick.split(":").map(Number);
      openFacesFrom(row, { still, faceId });
    } else if (t.dataset.faceVpick) {
      // A face tagged in a video frame: open that frame with its name box.
      const [ms, faceId] = t.dataset.faceVpick.split(":").map(Number);
      openFacesFrom(row, { ms, faceId });
    } else openFacesFrom(row, t.dataset.faceQueue != null ? { queue: true } : null);
  });
});

// "+ Add person": a name typed into the video's People list, with Undo.
const faceAdds = new Map();  // scene id -> {text, name}: the last name added there
// ``added``: the name just added (Undo takes out only that name, keeping any
// People change made since).
async function setScenePeople(row, people, added) {
  const sid = row.dataset.faceRow, s = state.byId.get(sid);
  if (!s) return;
  const updated = await api(`/api/scenes/${enc(sid)}`, { method: "PATCH", body: { people } });
  replaceScene(updated);
  if (added) faceAdds.set(sid, { text: `Added ${added}.`, name: added }); else faceAdds.delete(sid);
  refresh(false);
  if (state.open === sid) renderInfo(); else fillFaceRows();
}

setup.push(() => {
  document.addEventListener("click", async ev => {
    const t = ev.target.closest && ev.target.closest("[data-face-add],[data-face-add-cancel],[data-face-add-undo]");
    if (!t) return;
    const row = t.closest("[data-face-row]");
    if (!row) return;
    ev.preventDefault();
    if (state.editing) return;
    const form = row.querySelector("[data-face-add-form]");
    if (t.dataset.faceAdd != null) {
      form.hidden = false; form.who.value = ""; form.who.focus();
    } else if (t.dataset.faceAddCancel != null) {
      form.hidden = true;
    } else if (faceAdds.has(row.dataset.faceRow)) {
      const s = state.byId.get(row.dataset.faceRow), gone = faceAdds.get(row.dataset.faceRow).name;
      if (!s) return;
      try { await setScenePeople(row, s.people.filter(p => p.toLowerCase() !== gone.toLowerCase()), null); }
      catch (e) { alertRow(row, e.message); }
    }
  });

  document.addEventListener("submit", async ev => {
    const form = ev.target.closest && ev.target.closest("[data-face-add-form]");
    if (!form) return;
    ev.preventDefault();
    const row = form.closest("[data-face-row]"), s = row && state.byId.get(row.dataset.faceRow);
    if (state.editing) return;
    let name = form.who.value.trim().replace(/\s+/g, " ");
    if (!s || !name) return;
    // Spelled as they're already known, if they are.
    name = state.vocab.names.find(p => p.toLowerCase() === name.toLowerCase()) || name;
    if (s.people.some(p => p.toLowerCase() === name.toLowerCase())) { form.hidden = true; return; }
    try { await setScenePeople(row, [...s.people, name], name); }
    catch (e) { alertRow(row, e.message); }
  });
});

function alertRow(row, text) {
  const foot = row.querySelector(".face-row-foot");
  if (foot) foot.insertAdjacentHTML("afterbegin", `<span class="edit-error small">${esc(text)}</span> `);
}

function framePoint(ev) {
  const r = $("#faces-img").getBoundingClientRect();
  return [Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width)),
    Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height))];
}

setup.push(() => {
  $("#faces-pic").addEventListener("pointerdown", ev => {
    const box = ev.target.closest(".fbox[data-face-id]");
    const x = fx.items[fx.at];
    if (!x) return;
    // (The moment is playing over the picture: a tap stops it.)
    if (!$("#faces-clip").hidden) { ev.preventDefault(); stopMoment(); return; }
    if (box) {
      ev.preventDefault();
      fx.draft = null;
      openFacePop(x.faces.find(f => String(f.id) === box.dataset.faceId));
      return;
    }
    if (!state.user.can_edit || !$("#faces-img").getAttribute("src")) return;
    ev.preventDefault();
    $("#faces-pic").setPointerCapture(ev.pointerId);
    fx.drag = framePoint(ev);
    fx.face = null; fx.draft = null;
    $("#faces-pop").hidden = true;
  });

  $("#faces-pic").addEventListener("pointermove", ev => {
    if (!fx.drag) return;
    const [x2, y2] = framePoint(ev), [x1, y1] = fx.drag;
    fx.draft = [Math.min(x1, x2), Math.min(y1, y2), Math.max(x1, x2), Math.max(y1, y2)];
    drawFaceBoxes(fx.items[fx.at]);
  });

  $("#faces-pic").addEventListener("pointerup", () => {
    if (!fx.drag) return;
    fx.drag = null;
    const b = fx.draft;
    if (!b || b[2] - b[0] < 0.02 || b[3] - b[1] < 0.02) {
      fx.draft = null; drawFaceBoxes(fx.items[fx.at]);
      $("#faces-msg").textContent = "To add a face, drag a box around it.";
      return;
    }
    openFacePop(null);
  });

  $("#faces").addEventListener("click", async ev => {
    const t = ev.target.closest("[data-face-item],[data-face-name],[data-face-undo],#face-name-add,#face-not,#face-remove,#face-cancel,#face-skip,#faces-next-face,#faces-unskip,#faces-play");
    if (!t) return;
    if (t.dataset.faceItem) { fx.at = +t.dataset.faceItem; showFaceItem(); }
    else if (t.id === "face-skip") skipFace();
    else if (t.id === "faces-next-face") nextFace();
    else if (t.id === "faces-unskip") unskipFaces();
    else if (t.id === "faces-play") playMoment();
    else if (t.dataset.faceName) saveFace(t.dataset.faceName, t.dataset.pid ? +t.dataset.pid : null);
    else if (t.dataset.faceUndo) undoFace(t.dataset.faceUndo);
    else if (t.id === "face-name-add") {
      const name = $("#face-name").value.trim();
      if (name) saveFace(name); else $("#face-name").focus();
    } else if (t.id === "face-not") saveFace(null);
    else if (t.id === "face-remove") removeFace();
    else if (t.id === "face-cancel") { fx.draft = fx.face = null; $("#faces-pop").hidden = true; drawFaceBoxes(fx.items[fx.at]); renderIdle(); }
  });

  document.addEventListener("keydown", ev => {
    if ($("#faces").hidden) return;
    if (ev.target.id === "face-name" && ev.key === "Enter") { ev.preventDefault(); $("#face-name-add").click(); return; }
    if (ev.target.matches(".fbox") && (ev.key === "Enter" || ev.key === " ")) {
      ev.preventDefault();
      openFacePop(fx.items[fx.at].faces.find(f => String(f.id) === ev.target.dataset.faceId));
      return;
    }
    if (/INPUT|TEXTAREA|SELECT/.test(ev.target.tagName)) return;
    if (ev.key === "Escape") { ev.stopImmediatePropagation(); closeFaces(); }
    else if (ev.key === "ArrowLeft" && fx.at > 0) { fx.at--; showFaceItem(); }
    else if (ev.key === "ArrowRight" && fx.at < fx.items.length - 1) { fx.at++; showFaceItem(); }
    else if (ev.metaKey || ev.ctrlKey || ev.altKey || ev.repeat) return;
    // One key each for going through the faces: 1 to 9 a name on offer, S skip,
    // N the next face, Z undo, P the moment played.
    else if (/^[1-9]$/.test(ev.key)) {
      const pick = document.querySelectorAll("#faces-pop:not([hidden]) .fpick")[+ev.key - 1];
      if (pick) { ev.preventDefault(); pick.click(); }
    } else {
      const press = { s: "#face-skip", n: "#faces-next-face", z: "#faces-msg [data-face-undo]", p: "#faces-play" }[ev.key.toLowerCase()];
      const at = press && $(press);
      if (at && !at.hidden && !at.closest("[hidden]")) { ev.preventDefault(); at.click(); }
    }
  });

  $("#faces-prev").addEventListener("click", () => { if (fx.at > 0) { fx.at--; showFaceItem(); } });
  $("#faces-next").addEventListener("click", () => { if (fx.at < fx.items.length - 1) { fx.at++; showFaceItem(); } });
  $("#faces-close").addEventListener("click", closeFaces);
  $("#faces-all").addEventListener("change", () => {
    const x = fx.items[fx.at];
    loadFaces(x ? x.t : null);
  });
  $("#faces-grab").addEventListener("click", () => {
    const t = fx.src ? fx.src.currentTime : 0;
    fx.temp = Math.round(t * 1000);
    $("#faces-msg").textContent = "Drag a box around a face in this frame.";
    loadFaces(t);
  });
});
