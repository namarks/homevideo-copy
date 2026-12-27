// nowtag.js: naming a face while the video plays. The faces nobody has named show
// beside the player while they are on screen, and tapping one asks who it is right
// there: the video is not covered and plays on.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import { cropFace, faceCache, fillFaceRows, openFacesFrom } from "./cast.js";
import { faceChoices, typeAhead } from "./faces.js";
import { replaceOthers, replaceScene } from "./library.js";
import { applyCrop, cropAttr, initial, loadPeople, pp } from "./people.js";
import { clipAt } from "./video.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// The video the panel is open on, the face it asks about ({face, still | ms}),
// what it says after a save ({text, batch, name, similar, far}), whether a
// request is on its way, and the videos that have shown a face (their row
// keeps its height from then on, so the page under it does not jump).
const nt = { sid: null, ask: null, done: null, busy: false, typed: "", shown: new Set() };

const area = b => (b[2] - b[0]) * (b[3] - b[1]);
const MOST = 5;  // faces in the row at once
const NAMES = 6;  // names offered in the panel
const picture = (s, x) => x.still != null ? `/media/frame/${enc(s.id)}/${x.still}` : `/media/vframe/${enc(s.id)}/${x.ms}`;

/** The faces nobody has named that are on screen ``t`` seconds into the video,
 *  largest first: those on the still of the shot showing, and those the face scan
 *  followed through this moment (``on``, or within 3 s of the frame they are on). */
export function nowFaces(s, data, t) {
  const out = [];
  let i = -1;
  s.frames.forEach((f, n) => { if (f[0] <= t + 0.5) i = n; });
  if (i >= 0) {
    // A still stands for its shot: until the next still, the clip's end or 20 s on.
    const at = s.frames[i][0], next = s.frames.find(f => f[0] > at + 0.01), c = clipAt(s, at);
    const end = Math.min(next ? next[0] : Infinity, s.clip_offsets[c] + (s.clip_durations[c] || 0), at + 20);
    if (t < end + 0.5) for (const f of data.stills[i] || []) if (!f.name && !f.aside) out.push({ face: f, still: i });
  }
  const ms = t * 1000;
  for (const f of data.video) {
    if (f.name || f.aside || f.frame_ms == null) continue;
    const on = f.on ? ms >= f.on[0] - 500 && ms <= Math.max(f.on[1], f.on[0] + 500) + 500
      : Math.abs(f.frame_ms - ms) < 3000;
    if (on) out.push({ face: f, ms: f.frame_ms });
  }
  out.sort((a, b) => area(b.face.box) - area(a.face.box));
  // One person, one card: of an unnamed look-alike group only its largest face.
  const groups = new Set();
  return out.filter(x => !x.face.group || (!groups.has(x.face.group) && groups.add(x.face.group))).slice(0, MOST);
}

/** The row's place in a video's People (the cast row draws it, see cast.js). */
export function nowTagHtml() {
  return `<div class="nowtag" data-nowtag>
      <div class="nowtag-row" hidden><span class="muted small">On screen now, no name yet</span><div class="nowtag-faces"></div></div>
      <div class="nowtag-panel" hidden></div></div>`;
}

/** Draw the row for the moment ``t`` (the player's, when not given), and the panel. */
export function nowTick(el, t) {
  const box = el.querySelector("[data-nowtag]"), s = state.byId.get(el.dataset.faceRow), data = el._faces;
  if (!box || !s || !data) return;
  if (t == null) t = state.open === s.id ? $("#video").currentTime || 0 : 0;
  const list = t > 0 ? nowFaces(s, data, t) : [];
  if (list.length) nt.shown.add(s.id);
  const key = `${list.map(x => x.face.id).join()}|${nt.ask && nt.sid === s.id ? nt.ask.face.id : ""}`;
  if (box._key !== key) {
    box._key = key;
    const row = box.querySelector(".nowtag-row"), faces = box.querySelector(".nowtag-faces");
    row.hidden = !nt.shown.has(s.id);
    faces.innerHTML = list.map(x => `<button type="button" class="fcast who nowface${nt.ask && nt.sid === s.id && nt.ask.face.id === x.face.id ? " open" : ""}"
          data-now-face="${x.face.id}" title="Who is this? Tap to say, the video plays on"><span class="fimg"></span>
          <span class="fname">${x.face.suggest ? `${esc(x.face.suggest)}?` : "Who?"}</span></button>`).join("")
      || `<span class="muted small nowtag-none">Everyone on screen right now has a name, or no face was found.</span>`;
    list.forEach(x => {
      const b = faces.querySelector(`[data-now-face="${x.face.id}"]`);
      b._now = x;
      cropFace(b.querySelector(".fimg"), picture(s, x), x.face.box);
    });
  }
  if (!box._panel) { box._panel = true; drawPanel(box, s, data); }
}

// The panel: who is this (a larger crop, the names it could be, a name typed), or
// what was just saved, with Undo and the look-alikes it found.
function drawPanel(box, s, data) {
  const panel = box.querySelector(".nowtag-panel");
  if (nt.sid !== s.id || (!nt.ask && !nt.done)) { panel.hidden = true; panel.replaceChildren(); return; }
  if (nt.ask) {
    const face = nt.ask.face;
    const { hint, choices } = faceChoices(face, s, data, NAMES);
    panel.innerHTML = `<div class="nowtag-zoom"></div>
        <div class="nowtag-q"><div class="pop-title">${hint ? `Is this <b>${esc(hint)}</b>? It looks like them.` : "Who is this?"}</div>
          <div class="pop-names">${choices.map(c => `<button type="button" class="fpick${hint === c.name ? " hinted" : ""}" data-now-name="${esc(c.name)}"${c.id != null ? ` data-pid="${c.id}"` : ""}>
            <span class="pimg"${cropAttr(c.cover)}>${c.cover ? "" : `<b>${initial(c.name)}</b>`}</span>
            <span class="pn-text">${hint === c.name ? `Yes, ${esc(c.name)}` : esc(c.name)}</span></button>`).join("")}</div>
          <div class="add-person"><input id="now-name" list="now-names" placeholder="Someone else: type a name" autocomplete="off" maxlength="80" aria-label="Name"><button type="button" data-now-add>Save</button></div>
          <datalist id="now-names">${typeAhead(s, data).map(p => `<option value="${esc(p)}">`).join("")}</datalist>
          <div class="pop-actions"><button type="button" class="link" data-now-larger title="Open the whole picture, larger. The video waits meanwhile.">See the whole picture</button>
            <button type="button" class="link" data-now-close>Not now</button></div>
          <p class="nowtag-err small" role="status"></p></div>`;
    panel.querySelectorAll("[data-crop]").forEach(applyCrop);
    cropFace(panel.querySelector(".nowtag-zoom"), picture(s, nt.ask), face.box, null, 2.2);
    panel.querySelector("#now-name").value = nt.typed;
  } else {
    const d = nt.done, n = d.similar.length;
    const plural = (k, one, many) => `${k} ${k === 1 ? one : many}`;
    panel.innerHTML = `<div class="nowtag-q"><p class="faces-msg" role="status">${esc(d.text)}${d.batch ? ` <button type="button" class="link" data-now-undo>Undo</button>` : ""}</p>
        ${n ? `<p><b>${plural(n, "more face in this video looks", "more faces in this video look")} like ${esc(d.name)}.</b></p>
          <div class="fcasts">${d.similar.slice(0, 8).map(f => `<span class="fcast" data-now-like="${f.id}"><span class="fimg"></span></span>`).join("")}${n > 8 ? `<span class="muted small">and ${n - 8} more</span>` : ""}</div>` : ""}
        <div class="offer-actions">${n ? `<button type="button" class="primary" data-now-yes>Yes, ${n === 1 ? "that's" : "they're all"} ${esc(d.name)}</button>` : ""}
          ${d.far ? `<button type="button" class="pillbtn" data-now-group>Also name ${esc(d.name)} in ${plural(d.far.videos, "other video", "other videos")} (${plural(d.far.faces, "face", "faces")})</button>` : ""}
          <button type="button" class="link" data-now-close>${n || d.far ? "Not now" : "Close"}</button></div>
        <p class="nowtag-err small" role="status"></p></div>`;
    d.similar.slice(0, 8).forEach(f => {
      const at = panel.querySelector(`[data-now-like="${f.id}"] .fimg`);
      if (f.still != null) cropFace(at, `/media/frame/${enc(s.id)}/${f.still}`, f.box);
      else if (f.frame_ms != null) cropFace(at, `/media/vframe/${enc(s.id)}/${f.frame_ms}`, f.box);
    });
  }
  panel.hidden = false;
}

function redraw(sid) {
  faceCache.delete(sid);
  fillFaceRows();  // (draws the row and this panel again, from what is known now)
}

// The row was drawn again with nothing changed in the faces (the panel opened or
// closed): only the panel and the row's marks need drawing.
function repaint() {
  document.querySelectorAll('[data-face-row][data-where="scene"]').forEach(el => {
    const box = el.querySelector("[data-nowtag]");
    if (box) { box._panel = false; box._key = null; nowTick(el); }
  });
}

// On a phone the player stays at the top while a face is asked about (app.css):
// bring the question right under it.
function underPlayer(row) {
  const body = row.closest(".scene-body"), player = body && body.querySelector(".player"), panel = row.querySelector(".nowtag-panel");
  if (!player || !panel || getComputedStyle(player).position !== "sticky") return;
  body.scrollTop += panel.getBoundingClientRect().top - (body.getBoundingClientRect().top + player.offsetHeight) - 8;
}

function fail(e) {
  const at = document.querySelector('[data-where="scene"] .nowtag-err');
  if (at) at.textContent = e.message;
}

// One request at a time, and its answer only counts while the same video is open.
async function send(path, body) {
  if (nt.busy) { fail(new Error("Still saving the last one. Try again in a moment.")); return null; }
  const sid = nt.sid;
  nt.busy = true;
  try { return await api(path, { method: "POST", body: { scene: sid, ...body } }); }
  catch (e) { if (nt.sid === sid) fail(e); return null; }
  finally { nt.busy = false; }
}

function took(res, sid) {
  replaceOthers(res.others || []);
  if (res.scene) replaceScene(res.scene);
  const s = state.byId.get(sid), none = document.querySelector("#scene .people-row .muted");
  if (none && s && s.people.length) none.remove();  // ("No names yet")
}

// ``pid``: who a name picked from the choices is (the People list's id for them): the
// face, and the look-alikes named after it, go to the person the button showed even
// if their name has changed since. A name typed has none.
async function nameNow(name, pid = null) {
  const sid = nt.sid, ask = nt.ask;
  if (!ask || !name) return;
  const res = await send(`/api/faces/${ask.face.id}`, pid != null ? { name, name_id: pid } : { name });
  if (!res) return;
  took(res, sid);
  // The panel says so only while it still asks about that face: someone who went on
  // to another face meanwhile, or closed the panel, keeps what they have there.
  if (nt.sid === sid && nt.ask === ask) Object.assign(nt, { ask: null, typed: "",
    done: { text: `Saved: ${res.face.name}`, batch: res.batch, name: res.face.name, pid, similar: res.similar || [], far: res.elsewhere || null } });
  redraw(sid);
}

async function nameMore(body, what) {
  const sid = nt.sid, d = nt.done;
  if (!d) return;
  const res = await send("/api/faces/group", { name: d.name, ...(d.pid != null ? { name_id: d.pid } : {}), ...body });
  if (!res) return;
  took(res, sid);
  // Named the look-alikes here: the other videos are still on offer, if any.
  if (nt.sid === sid && nt.done === d) nt.done = { text: what(res), batch: res.batch, name: res.name, pid: d.pid, similar: [], far: body.ids ? d.far : null };
  redraw(sid);
}

async function undoNow() {
  const sid = nt.sid, d = nt.done;
  if (!d || !d.batch) return;
  const res = await send("/api/faces/undo", { batch: d.batch });
  if (!res) return;
  took(res, sid);
  if (nt.sid === sid && nt.done === d) nt.done = { text: "Undone.", batch: null, name: d.name, similar: [], far: null };
  redraw(sid);
}

/** The video page shows another video, or none: the panel belongs to the one it opened on. */
export function nowTagFor(sid) {
  if (nt.sid !== sid) Object.assign(nt, { sid, ask: null, done: null, typed: "" });
}

/** Put the panel away (the naming under a video is folded). */
export function nowTagClose() { Object.assign(nt, { ask: null, done: null, typed: "" }); }

/** Whether the panel has something to say on this video (a question, or what was saved). */
export function nowTagOpen(sid) {
  return nt.sid === sid && !!(nt.ask || nt.done);
}

setup.push(() => {
  document.addEventListener("click", ev => {
    const t = ev.target.closest && ev.target.closest("[data-now-face],[data-now-name],[data-now-add],[data-now-larger],[data-now-close],[data-now-undo],[data-now-yes],[data-now-group]");
    const row = t && t.closest('[data-face-row][data-where="scene"]');
    if (!row) return;
    ev.preventDefault();
    const sid = row.dataset.faceRow;
    if (t.dataset.nowFace) {
      // (Who to offer, and their pictures, come with the People list.)
      if (!pp.list || pp.old) (pp.listing || loadPeople(true)).then(() => { if (nt.sid === sid && nt.ask) repaint(); }).catch(() => {});
      const again = nt.sid === sid && nt.ask && nt.ask.face.id === t._now.face.id;
      Object.assign(nt, { sid, ask: again ? null : t._now, done: null, typed: "" });
      repaint();
      if (nt.ask) underPlayer(row);
    } else if (nt.sid !== sid) return;
    else if (t.dataset.nowName) nameNow(t.dataset.nowName, t.dataset.pid ? +t.dataset.pid : null);
    else if (t.dataset.nowAdd !== undefined) {
      const name = $("#now-name").value.trim();
      if (name) nameNow(name); else $("#now-name").focus();
    } else if (t.dataset.nowLarger !== undefined) {
      const x = nt.ask;
      Object.assign(nt, { ask: null, done: null, typed: "" });
      repaint();
      if (x) openFacesFrom(row, x.still != null ? { still: x.still, faceId: x.face.id } : { ms: x.ms, faceId: x.face.id });
    } else if (t.dataset.nowUndo !== undefined) undoNow();
    else if (t.dataset.nowYes !== undefined) nameMore({ ids: nt.done.similar.map(f => f.id) }, r => `Named ${r.named} more: ${r.name}`);
    else if (t.dataset.nowGroup !== undefined) nameMore({ group: nt.done.far.group }, r => `Named ${r.name} on ${r.named} more face${r.named === 1 ? "" : "s"} in other videos`);
    else { Object.assign(nt, { ask: null, done: null, typed: "" }); repaint(); }
  });
  // A name being typed outlasts the row being drawn again, and Enter saves it.
  document.addEventListener("input", ev => { if (ev.target.id === "now-name") nt.typed = ev.target.value; });
  document.addEventListener("keydown", ev => {
    if (ev.target.id !== "now-name") return;
    if (ev.key === "Enter") { ev.preventDefault(); const name = ev.target.value.trim(); if (name) nameNow(name); }
  });
});
