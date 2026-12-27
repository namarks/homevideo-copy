// faces.js: the Faces sheet of a video (the picture large, one face asked about at a time,
// a box drawn where a face was missed) and "name once".
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import { cropFace, faceCache, fillFaceRows } from "./cast.js";
import { fmtDur, replaceOthers, replaceScene, uniqueNames } from "./library.js";
import { faceNames } from "./search.js";
import { addPersonChip, renderInfo } from "./video.js";
import { lab } from "./help.js";
import { applyCrop, cropAttr, initial, loadPeople, pp } from "./people.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- faces: tap a face in a picture to name it, or drag a box around one ----
// Pictures are the scene's stills plus any video frames someone tagged. Names
// go to the faces database, and a new name also joins the video's People.

export const fx = { scene: null, data: null, items: [], at: 0, src: null, draft: null, face: null,
  drag: null, before: [], vid: null, temp: null, resume: false,
  // Faces passed over with "Skip" while the sheet is open, whether the next
  // face waits for an answer about look-alikes, and the sheet a save is on its way for.
  skipped: new Set(), waiting: false, saving: null };

function facesHelp() {
  return state.user.can_edit
    ? "Tap a box to say who it is. Someone without a box? Drag a box around their face."
    : "Boxes show the faces we found and who they are.";
}

export async function openFaces(id, startT = 0, srcVideo = null, focus = null) {
  const s = state.byId.get(id);
  if (!s) return;
  Object.assign(fx, { scene: s, at: 0, src: srcVideo, draft: null, face: null, temp: null, focus,
    before: [...s.people], session: (fx.session || 0) + 1, items: [], data: null,
    skipped: new Set(), waiting: false });
  // Nothing of the last scene stays on screen to be tapped or drawn on while
  // this one loads.
  $("#faces-img").removeAttribute("src");
  $("#faces-boxes").replaceChildren();
  $("#faces-strip").replaceChildren();
  $("#faces-pos").textContent = "";
  $("#faces").hidden = false;
  $("#faces").focus();
  // The sheet covers the whole page, so a video left playing would run on unseen
  // (and heard) behind it: it waits here, and goes on when the sheet closes.
  fx.resume = !!(srcVideo && !srcVideo.paused && !srcVideo.ended);
  if (fx.resume) srcVideo.pause();
  $("#faces-title").textContent = `· ${s.title}`;
  $("#faces-help").textContent = facesHelp();
  $("#faces-msg").textContent = "";
  $("#faces-pop").hidden = true;
  $("#faces-idle").hidden = true;
  $("#faces-left").hidden = true;
  hideOffer();
  // (Who to offer, and their pictures, come with the People list.)
  if ((!pp.list || pp.old) && state.facesOn && state.user.can_edit) {
    const session = fx.session;
    (pp.listing || loadPeople(true)).then(() => {
      if (session === fx.session && !$("#faces-pop").hidden && !$("#face-name").value) openFacePop(fx.face);
    }).catch(() => {});
  }
  const t = srcVideo && srcVideo.currentTime > 0 ? srcVideo.currentTime : startT;
  // Paused on someone the pictures missed? Tag them in that video frame.
  $("#faces-grab").hidden = !(state.user.can_edit && srcVideo && srcVideo.currentTime > 0.5);
  $("#faces-grab-at").textContent = fmtDur(t);
  await loadFaces(t);
}

export async function loadFaces(nearT) {
  const s = fx.scene, seq = fx.seq = (fx.seq || 0) + 1;
  // Only the newest request of the open sheet may draw: an older one, or one
  // for a scene closed since, would pair its boxes with the wrong pictures.
  const stale = () => seq !== fx.seq || fx.scene !== s || $("#faces").hidden;
  let data;
  try { data = await api(`/api/scenes/${enc(s.id)}/faces`); }
  catch (e) { if (!stale()) $("#faces-msg").textContent = e.message; return; }
  if (stale()) return;
  fx.data = data;
  const items = s.frames.map((f, i) => ({ kind: "still", i, t: f[0], faces: fx.data.stills[i] || [] }));
  const byMs = new Map();
  for (const face of fx.data.video) {
    if (!byMs.has(face.frame_ms)) byMs.set(face.frame_ms, []);
    byMs.get(face.frame_ms).push(face);
  }
  if (fx.temp != null && !byMs.has(fx.temp)) byMs.set(fx.temp, []);
  for (const [ms, faces] of byMs) items.push({ kind: "video", ms, t: ms / 1000, faces });
  items.sort((a, b) => a.t - b.t || (a.kind === "video") - (b.kind === "video"));
  const any = items.some(x => x.faces.length);
  if (!any) $("#faces-all").checked = true;
  const shown = $("#faces-all").checked ? items : items.filter(x => x.faces.length || x.kind === "video");
  fx.items = shown;
  if (nearT != null && shown.length) {
    let best = 0;
    shown.forEach((x, i) => { if (Math.abs(x.t - nearT) < Math.abs(shown[best].t - nearT)) best = i; });
    fx.at = best;
  }
  // Opened from a face in People: show its picture with "Who is this?" open.
  const focus = fx.focus;
  fx.focus = null;
  const at = !focus ? -1 : focus.ms != null
    ? shown.findIndex(x => x.kind === "video" && x.ms === focus.ms)
    : shown.findIndex(x => x.kind === "still" && x.i === focus.still);
  if (at >= 0) fx.at = at;
  fx.at = Math.min(fx.at, Math.max(0, shown.length - 1));
  renderFaceStrip();
  showFaceItem();
  if (at >= 0) {
    const face = shown[at].faces.find(f => f.id === focus.faceId);
    if (face) openFacePop(face);
  } else if (focus && focus.queue) nextFace(false);  // "Name them one by one": the clearest face first
  if (!$("#faces").contains(document.activeElement)) $("#faces").focus();
}

// ---- one face after another ----

const area = b => (b[2] - b[0]) * (b[3] - b[1]);

// The faces still to name, largest first: a large face is the easiest to know,
// and naming it often offers the same person's smaller ones in one go.
function toName() {
  const out = [];
  fx.items.forEach((x, n) => x.faces.forEach(face => {
    if (!face.name && !face.aside && !fx.skipped.has(face.id)) out.push({ n, face });
  }));
  return out.sort((a, b) => area(b.face.box) - area(a.face.box));
}

/** Ask about the next face without a name (not the one being asked about now):
 *  one in the picture that is showing while it has any, so the picture changes
 *  as seldom as it can, and otherwise the largest anywhere. */
export function nextFace(stay = true) {
  if (!state.user.can_edit) return;
  const left = toName().filter(q => !fx.face || q.face.id !== fx.face.id);
  const next = stay && left.find(q => q.n === fx.at) || left[0];
  if (!next) {
    fx.draft = fx.face = null;
    $("#faces-pop").hidden = true;
    if (fx.items[fx.at]) drawFaceBoxes(fx.items[fx.at]);
    renderIdle();
    return;
  }
  if (next.n !== fx.at) { fx.at = next.n; showFaceItem(); }
  openFacePop(next.face);
}

/** Not now: this face is passed over until the sheet is opened again. */
export function skipFace() {
  if (fx.face) fx.skipped.add(fx.face.id);
  nextFace();
}

// What the side says while no face is being asked about: how many are left, and
// the way on to the next one.
export function renderIdle() {
  const all = fx.items.reduce((n, x) => n + x.faces.filter(f => !f.name && !f.aside).length, 0);
  const left = toName().length, skipped = all - left;
  const plural = n => `${n} face${n === 1 ? "" : "s"}`;
  $("#faces-left").hidden = !all || !state.user.can_edit;
  $("#faces-left").textContent = all ? `${plural(all)} without a name` : "";
  const idle = $("#faces-idle"), asking = !$("#faces-pop").hidden;
  if (asking || !fx.items.length || !state.user.can_edit) { idle.hidden = true; return; }
  idle.innerHTML = left
    ? `<p><b>${plural(left)} here ${left === 1 ? "has" : "have"} no name yet.</b></p>
       <button type="button" class="primary" id="faces-next-face">Name ${left === 1 ? "it" : "the next one"} <kbd>N</kbd></button>`
    : skipped ? `<p><b>You skipped ${plural(skipped)}.</b> The rest have a name.</p>
       <button type="button" class="pillbtn" id="faces-unskip">Go through the skipped ones</button>`
    : `<p><b>Every face found in this video has a name.</b></p><p class="muted small">Someone missing? Drag a box around their face.</p>`;
  idle.hidden = false;
}

// ---- the picture, as large as the window allows ----
// A tape's still is 640 pixels wide, and a face in it a few dozen: it is shown up
// to three times its size. (The boxes are fractions of the picture, so they follow.)
const MOST = 3;
export function fitPicture() {
  const img = $("#faces-img");
  if ($("#faces").hidden || !img.naturalWidth) return;
  const narrow = window.matchMedia("(max-width: 900px)").matches;
  const wide = $("#faces-main").clientWidth - (narrow ? 0 : 110);  // (the arrows either side)
  const tall = narrow ? window.innerHeight * 0.42 : window.innerHeight - 290; // (bar, help, position, strip)
  const k = Math.min(wide / img.naturalWidth, Math.max(150, tall) / img.naturalHeight, MOST);
  img.style.width = `${Math.max(200, Math.round(img.naturalWidth * k))}px`;
}

// ---- the moment around a picture, played ----
// How someone moves and sounds often says who they are when a small still does not.
const BEFORE = 2, AFTER = 3;
export function stopMoment() {
  const v = $("#faces-clip");
  v.onloadedmetadata = null;  // (a start still waiting for the video is called off)
  if (v.hidden) return;
  v.pause();
  v.hidden = true;
  $("#faces-play").innerHTML = "&#9654; Play this moment";
}
export function playMoment() {
  const x = fx.items[fx.at], v = $("#faces-clip");
  if (!x) return;
  if (!v.hidden) { stopMoment(); return; }
  const url = `/media/video/${enc(fx.scene.id)}`, from = Math.max(0, x.t - BEFORE);
  const go = () => {
    v.onloadedmetadata = null;
    if (v.hidden) return;  // (stopped while the video was still loading)
    try { v.currentTime = from; } catch (e) { /* not loaded yet */ }
    v.play().catch(() => {});
  };
  v.ontimeupdate = () => { if (v.currentTime >= x.t + AFTER) stopMoment(); };
  v.onended = stopMoment;
  v.onerror = () => {
    if (v.hidden) return;  // (stopped before it could start: nothing to report)
    stopMoment();
    $("#faces-msg").textContent = "This moment could not be played.";
  };
  v.hidden = false;
  $("#faces-play").innerHTML = "&#9632; Stop";
  if (v.getAttribute("src") !== url) { v.onloadedmetadata = go; v.src = url; v.load(); } else go();
}

function faceThumb(x) {
  return x.kind === "still" ? `/media/frame/${enc(fx.scene.id)}/${x.i}` : `/media/vframe/${enc(fx.scene.id)}/${x.ms}`;
}

function renderFaceStrip() {
  $("#faces-strip").innerHTML = fx.items.map((x, n) => {
    const named = x.faces.filter(f => f.name).length;
    const badge = x.faces.length ? `<b class="fcount${named === x.faces.length ? " done" : ""}">${named}/${x.faces.length}</b>` : "";
    // Video frames show the frame itself (made on the server, loaded as they scroll
    // into view), with a small ▶︎ to tell them from the pictures.
    const img = x.kind === "still" ? `<img loading="lazy" src="${faceThumb(x)}" alt="">`
      : `<img loading="lazy" src="${faceThumb(x)}" alt=""><span class="vmark">▶︎</span>`;
    return `<button type="button" class="fthumb${n === fx.at ? " now" : ""}" data-face-item="${n}" title="${esc(fmtDur(x.t))}">${img}${badge}<small>${esc(fmtDur(x.t))}</small></button>`;
  }).join("") || `<p class="muted">No pictures for this video.</p>`;
}

function grabFrame(ms) {
  // A video frame is drawn from a hidden copy of the video, so the player keeps playing.
  return new Promise((resolve, reject) => {
    if (!fx.vid) {
      fx.vid = document.createElement("video");
      fx.vid.muted = true; fx.vid.preload = "auto"; fx.vid.playsInline = true;
    }
    const v = fx.vid, url = `/media/video/${enc(fx.scene.id)}`;
    const draw = () => {
      const c = document.createElement("canvas");
      c.width = v.videoWidth; c.height = v.videoHeight;
      c.getContext("2d").drawImage(v, 0, 0);
      resolve(c.toDataURL("image/jpeg", 0.9));
    };
    v.onseeked = draw;
    v.onerror = () => reject(new Error("could not read the video"));
    const go = () => { v.currentTime = ms / 1000; };
    if (!v.src.endsWith(url)) { v.src = url; v.onloadeddata = go; v.load(); } else go();
  });
}

export async function showFaceItem() {
  const x = fx.items[fx.at];
  $("#faces-prev").disabled = fx.at <= 0;
  $("#faces-next").disabled = fx.at >= fx.items.length - 1;
  $("#faces-boxes").replaceChildren();
  $("#faces-pop").hidden = true;
  fx.draft = fx.face = null;
  stopMoment();
  $("#faces-play").hidden = !x;
  document.querySelectorAll(".fthumb").forEach(b => b.classList.toggle("now", +b.dataset.faceItem === fx.at));
  const cur = document.querySelector(".fthumb.now");
  if (cur) cur.scrollIntoView({ block: "nearest", inline: "center" });
  if (!x) { $("#faces-img").removeAttribute("src"); $("#faces-pos").textContent = ""; renderIdle(); return; }
  const what = x.kind === "still" ? "Picture" : "Video frame";
  const n = x.faces.length;
  $("#faces-pos").textContent = `${what} ${fx.at + 1} of ${fx.items.length} · ${fmtDur(x.t)} · ${n ? `${n} face${n > 1 ? "s" : ""}` : "no faces found"}`;
  if (x.kind === "still") { $("#faces-img").onerror = null; $("#faces-img").src = faceThumb(x); }
  else {
    // The server cuts the frame out of the video (and keeps it), which is far
    // quicker than seeking a copy of the whole video in the browser. If that
    // fails, fall back to the browser.
    const img = $("#faces-img");
    img.onerror = async () => {
      img.onerror = null;
      let url;
      try { url = await grabFrame(x.ms); }
      catch (e) { if (fx.items[fx.at] === x) $("#faces-msg").textContent = e.message; }
      // Someone may have moved on while the video was seeking.
      if (url && fx.items[fx.at] === x && !$("#faces").hidden) img.src = url;
    };
    img.src = faceThumb(x);
  }
  drawFaceBoxes(x);
  renderIdle();
  // The frames either side, ready for the next tap.
  for (const n of [fx.at + 1, fx.at - 1]) {
    const y = fx.items[n];
    if (y && y.kind === "video") new Image().src = faceThumb(y);
  }
}

function boxEl(box, cls, label) {
  const d = document.createElement("div");
  d.className = `fbox ${cls}`;
  d.style.left = `${box[0] * 100}%`; d.style.top = `${box[1] * 100}%`;
  d.style.width = `${(box[2] - box[0]) * 100}%`; d.style.height = `${(box[3] - box[1]) * 100}%`;
  if (label != null) { const s = document.createElement("span"); s.textContent = label; d.appendChild(s); }
  return d;
}

export function drawFaceBoxes(x) {
  const layer = $("#faces-boxes");
  layer.replaceChildren(...x.faces.map(f => {
    const d = boxEl(f.box, f.name ? "named" : f.aside ? "unknown aside" : (f.suggest ? "unknown suggest" : "unknown"),
      f.name || (f.aside ? "Not family" : f.suggest ? `${f.suggest}?` : "Who?"));
    d.dataset.faceId = f.id;
    d.tabIndex = 0;
    d.setAttribute("role", "button");
    d.setAttribute("aria-label", f.name ? `Face: ${f.name}` : "Unnamed face");
    if (fx.face && fx.face.id === f.id) d.classList.add("on");
    return d;
  }));
  if (fx.draft) layer.appendChild(boxEl(fx.draft, "draft on", null));
}

// Who a face on this video could be (``faceNames`` in search.js says who and in
// which order), each with a picture: their largest face in this video, else the
// one the People list shows. (Also asked for the panel beside the player, nowtag.js.)
export function faceChoices(face, s = fx.scene, data = fx.data, most = 9) {
  const key = name => name.toLowerCase();
  const known = pp.list ? pp.list.named : [];
  const here = new Map();
  const see = (f, crop) => {
    if (!f.name) return;
    const cur = here.get(key(f.name));
    if (!cur || area(f.box) > area(cur.box)) here.set(key(f.name), { name: f.name, box: f.box, crop });
  };
  data.stills.forEach((faces, i) => faces.forEach(f => see(f, { scene: s.id, still: i, box: f.box })));
  data.video.forEach(f => { if (f.frame_ms != null) see(f, { scene: s.id, ms: f.frame_ms, box: f.box }); });
  const { hint, names } = faceNames({ suggest: face && face.suggest, current: face && face.name, scene: s,
    onFaces: [...here.values()].map(p => p.name), scenes: state.scenes, known, most });
  const covers = new Map(known.map(p => [key(p.name), p.cover]));
  return { hint, choices: names.map(c => ({ ...c,
    cover: here.has(key(c.name)) ? here.get(key(c.name)).crop : covers.get(key(c.name)) || null })) };
}

// Every name to offer as one is typed.
export function typeAhead(s = fx.scene, data = fx.data) {
  const seen = new Map();
  const add = p => { if (p && !seen.has(p.toLowerCase())) seen.set(p.toLowerCase(), p); };
  s.people.forEach(add);
  (data ? data.people : []).forEach(add);
  state.vocab.people.forEach(add);
  return uniqueNames([...seen.values()], state.vocab.names);
}

export function openFacePop(face) {
  fx.face = face;
  const pop = $("#faces-pop"), x = fx.items[fx.at];
  $("#faces-idle").hidden = true;
  const zoom = () => {
    const at = pop.querySelector(".pop-zoom"), box = face ? face.box : fx.draft;
    if (at && box && x) cropFace(at, x.kind === "still" ? faceThumb(x) : $("#faces-img").getAttribute("src") || faceThumb(x), box, null, 2.2);
  };
  if (!state.user.can_edit) {
    pop.innerHTML = `<div class="pop-zoom"></div><p>${face && face.name ? esc(face.name) : "We don't know who this is yet."}</p>`;
    pop.hidden = false; zoom(); return;
  }
  const { hint, choices } = faceChoices(face);
  const title = face && face.name ? `This is <b>${esc(face.name)}</b>. Someone else?`
    : hint ? `Is this <b>${esc(hint)}</b>? It looks like them.` : "Who is this?";
  const names = choices.map((c, i) => `<button type="button" class="fpick${face && face.name === c.name ? " on" : ""}${hint === c.name ? " hinted" : ""}" data-face-name="${esc(c.name)}"${c.id != null ? ` data-pid="${c.id}"` : ""}>
        <span class="pimg"${cropAttr(c.cover)}>${c.cover ? "" : `<b>${initial(c.name)}</b>`}</span>
        <span class="pn-text">${hint === c.name ? `Yes, ${esc(c.name)}` : esc(c.name)}${c.note ? `<small>${c.note}</small>` : ""}</span><kbd>${i + 1}</kbd></button>`).join("");
  pop.innerHTML = `<div class="pop-head"><div class="pop-zoom"></div>
      <div class="pop-title">${title}</div></div>
      <div class="pop-names">${names}</div>
      <div class="add-person"><input id="face-name" list="face-names" placeholder="Someone else: type a name" autocomplete="off" maxlength="80"><button type="button" id="face-name-add">Save</button></div>
      <datalist id="face-names">${typeAhead().map(p => `<option value="${esc(p)}">`).join("")}</datalist>
      <div class="pop-actions">${face && !face.name ? `<button type="button" class="link" id="face-skip" title="Leave this face for later and go on to the next">Skip <kbd>S</kbd></button>` : ""}
        ${face && face.name ? `<button type="button" class="link" id="face-not">Not ${esc(face.name)}</button>` : ""}
        ${face ? `<button type="button" class="link" id="face-remove" title="Not a face, or the box is far off: take it away (Undo brings it back)">Not a face? Remove the box</button>` : ""}
        <button type="button" class="link" id="face-cancel">Cancel</button></div>`;
  pop.querySelectorAll("[data-crop]").forEach(applyCrop);
  pop.hidden = false;
  zoom();
  drawFaceBoxes(fx.items[fx.at]);
  renderIdle();
  // On a narrow screen the picture stays at the top and the question sits right under it.
  if (matchMedia("(max-width: 900px)").matches) pop.closest(".faces-body").scrollTop = 0;
}

// A face save or undo that comes back after its sheet was closed: the forms
// were reconciled at closing, before this change, so carry it in now. If the
// sheet has since been reopened on the same video, count the change as
// already there when it opened, so closing it doesn't apply it twice.
function lateFaceReply(session, sid, before) {
  if (session === fx.session) return false;
  const after = state.byId.get(sid).people;
  faceCache.delete(sid);
  reconcileForms(sid, before, after);
  if ($("#faces").hidden) fillFaceRows();
  if (!$("#faces").hidden && fx.scene.id === sid) {
    const has = (list, name) => list.some(p => p.toLowerCase() === name.toLowerCase());
    const removed = before.filter(p => !has(after, p));
    fx.before = [...fx.before.filter(p => !has(removed, p)),
                 ...after.filter(p => !has(before, p) && !has(fx.before, p))];
  }
  return true;
}

// ``pid``: who a name picked from the choices is (the People list's id for them), so
// the face goes to the person the button showed even if their name has changed since.
export async function saveFace(name, pid = null) {
  // One save at a time: a key pressed twice must not name the face twice, nor
  // take the second press for the face asked about next.
  if (fx.saving === fx.session) return;
  const session = fx.saving = fx.session;
  try { await saveFaceNow(name, pid, session); }
  finally { if (fx.saving === session) fx.saving = null; }
}

async function saveFaceNow(name, pid, session) {
  const x = fx.items[fx.at], s = fx.scene;
  if (!x) return;
  // A face that had no name: once it has one, the next such face is asked about.
  const fresh = !!name && (fx.draft ? true : !!fx.face && !fx.face.name);
  const who = name && pid != null ? { name, name_id: pid } : { name };
  let res;
  try {
    if (fx.draft) {
      const body = { box: fx.draft, ...who };
      if (x.kind === "still") body.still = x.i; else body.frame_ms = x.ms;
      res = await api(`/api/scenes/${enc(s.id)}/faces`, { method: "POST", body });
    } else if (fx.face) {
      res = await api(`/api/faces/${fx.face.id}`, { method: "POST", body: { ...who, scene: s.id } });
    } else return;
  } catch (e) { if (session === fx.session) $("#faces-msg").textContent = e.message; return; }
  const before = [...state.byId.get(s.id).people];
  replaceScene(res.scene);
  if (lateFaceReply(session, s.id, before)) return;
  fx.scene = state.byId.get(s.id);
  faceToast(name ? `Saved: ${res.face.name}` : "Name taken off", res.batch);
  if (name) offerLookAlikes(res, pid); else hideOffer();
  await loadFaces(null);
  if (session !== fx.session || !fresh) return;
  // Look-alikes in this video are answered first: saying yes names faces that
  // would otherwise be asked about one by one.
  if (fx.offer && fx.offer.ids.size) fx.waiting = true; else nextFace();
}

// A box that isn't a face (or is far off): take it away. To fix one, remove
// it and drag a new box around the face.
export async function removeFace() {
  const s = fx.scene, session = fx.session, face = fx.face;
  if (!face) return;
  const fresh = !face.name;  // (one of the faces being gone through: on to the next)
  let res;
  try { res = await api(`/api/faces/${face.id}`, { method: "POST", body: { remove: true, scene: s.id } }); }
  catch (e) { if (session === fx.session) $("#faces-msg").textContent = e.message; return; }
  const before = [...state.byId.get(s.id).people];
  replaceScene(res.scene);
  if (lateFaceReply(session, s.id, before)) return;
  fx.scene = state.byId.get(s.id);
  fx.face = null;
  $("#faces-pop").hidden = true;
  hideOffer();
  faceToast("Box removed. Drag a new box around the face if it needs one.", res.batch);
  await loadFaces(null);
  if (session === fx.session && fresh) nextFace();
}

// ---- name once: offer the same person's other faces ----

function hideOffer() {
  fx.offer = null;
  $("#faces-offer").hidden = true;
  $("#faces-offer").replaceChildren();
}

function offerLookAlikes(res, pid = null) {
  const sim = res.similar || [], far = res.elsewhere, name = res.face.name;
  if (!sim.length && !far) { hideOffer(); return; }
  fx.offer = { name, pid, ids: new Set(sim.map(f => f.id)), group: far ? far.group : null, far };
  const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;
  const card = f => `<button type="button" class="fcast pick" data-offer-face="${f.id}" aria-pressed="true"
        title="Tap if this is not ${esc(name)}"><span class="fimg">${f.still == null && f.frame_ms == null ? "<b>▶︎</b>" : ""}</span>
        <span class="fname">${fmtDur(f.still == null ? f.frame_ms / 1000 : fx.scene.frames[f.still][0])}</span></button>`;
  const box = $("#faces-offer");
  box.innerHTML = `
      ${sim.length ? `<p><b>${plural(sim.length, "more face here looks", "more faces here look")} like ${esc(name)}.</b>
        Tap any that aren't, then say yes.</p>
        <div class="fcasts">${sim.map(card).join("")}</div>
        <div class="offer-actions"><button type="button" class="primary" data-offer-yes>Yes, ${sim.length === 1 ? "that's" : "they're all"} ${esc(name)}</button>` : `<div class="offer-actions">`}
        ${far ? `<button type="button" class="pillbtn" data-offer-group>Also name ${esc(name)} in ${plural(far.videos, "other video", "other videos")} (${plural(far.faces, "face", "faces")})</button>` : ""}
        <button type="button" class="link" data-offer-no>Not now</button></div>`;
  sim.forEach(f => {
    const at = box.querySelector(`[data-offer-face="${f.id}"] .fimg`);
    // A face in a video frame: crop it from that frame, as the People row does.
    if (f.still != null) cropFace(at, `/media/frame/${enc(fx.scene.id)}/${f.still}`, f.box);
    else if (f.frame_ms != null) cropFace(at, `/media/vframe/${enc(fx.scene.id)}/${f.frame_ms}`, f.box);
  });
  box.hidden = false;
}

async function nameGroup(body, what) {
  const s = fx.scene, session = fx.session, pid = fx.offer.pid;
  let res;
  try { res = await api("/api/faces/group", { method: "POST", body: { scene: s.id, name: fx.offer.name, ...(pid != null ? { name_id: pid } : {}), ...body } }); }
  catch (e) { if (session === fx.session) $("#faces-msg").textContent = e.message; return; }
  const before = [...state.byId.get(s.id).people];
  replaceOthers(res.others);
  replaceScene(res.scene);
  if (lateFaceReply(session, s.id, before)) return;
  fx.scene = state.byId.get(s.id);
  // Named the look-alikes here: still offer the other videos, if any.
  const far = body.ids && fx.offer && fx.offer.far;
  if (far) offerLookAlikes({ face: { name: res.name }, similar: [], elsewhere: far }, pid);
  else hideOffer();
  faceToast(what(res), res.batch);
  await loadFaces(null);
  if (session === fx.session) afterOffer();
}

// The look-alikes are answered (yes, or not now): on to the next face, if one
// was waiting for that.
function afterOffer() {
  if (!fx.waiting) return;
  fx.waiting = false;
  if ($("#faces-pop").hidden) nextFace();
}

setup.push(() => {
  $("#faces-offer").addEventListener("click", ev => {
    const t = ev.target.closest("[data-offer-face],[data-offer-yes],[data-offer-group],[data-offer-no]");
    if (!t || !fx.offer) return;
    if (t.dataset.offerFace) {
      const id = Number(t.dataset.offerFace), on = !fx.offer.ids.has(id);
      if (on) fx.offer.ids.add(id); else fx.offer.ids.delete(id);
      t.classList.toggle("off", !on);
      t.setAttribute("aria-pressed", String(on));
      const yes = $("#faces-offer [data-offer-yes]");
      if (yes) yes.disabled = !fx.offer.ids.size;
    } else if (t.dataset.offerYes !== undefined) {
      nameGroup({ ids: [...fx.offer.ids] }, r => `Named ${r.named} more: ${r.name}`);
    } else if (t.dataset.offerGroup !== undefined) {
      nameGroup({ group: fx.offer.group }, r => `Named ${r.name} on ${r.named} more face${r.named === 1 ? "" : "s"} in other videos`);
    } else { hideOffer(); afterOffer(); }
  });
});

setup.push(() => {
  $("#faces-img").addEventListener("load", fitPicture);
  window.addEventListener("resize", fitPicture);
});

/** "Go through the skipped ones". */
export function unskipFaces() {
  fx.skipped.clear();
  nextFace();
}

function faceToast(text, batch) {
  $("#faces-msg").innerHTML = `${esc(text)} <button type="button" class="link" data-face-undo="${esc(batch)}">Undo</button>`;
}

export async function undoFace(batch) {
  const sid = fx.scene.id, session = fx.session;
  let res;
  try { res = await api("/api/faces/undo", { method: "POST", body: { batch, scene: sid } }); }
  catch (e) { if (session === fx.session) $("#faces-msg").textContent = e.message; return; }
  const before = [...state.byId.get(sid).people];
  replaceOthers(res.others);
  if (res.scene) replaceScene(res.scene);
  if (lateFaceReply(session, sid, before)) return;
  if (res.scene) fx.scene = state.byId.get(res.scene.id);
  $("#faces-msg").textContent = "Undone.";
  await loadFaces(null);
}

export function closeFaces() {
  $("#faces").hidden = true;
  fx.session = (fx.session || 0) + 1;
  if (fx.vid) { fx.vid.removeAttribute("src"); fx.vid.load(); }
  stopMoment();
  if ($("#faces-clip").getAttribute("src")) { $("#faces-clip").removeAttribute("src"); $("#faces-clip").load(); }
  // Back to watching, if the video was playing when the sheet opened and is
  // still the one on the page (its page may have been closed under the sheet).
  if (fx.resume && fx.src && fx.src.isConnected && fx.src.getAttribute("src")) fx.src.play().catch(() => {});
  fx.resume = false;
  faceCache.delete(fx.scene.id);
  reconcileForms(fx.scene.id, fx.before, state.byId.get(fx.scene.id).people);
  fillFaceRows();
}

// Carry what faces changed on a video's People (before -> after) into a form
// open on that video. Only those names, so picks and edits made in the form
// and not saved yet stay as they are.
function reconcileForms(sid, before, after) {
  const has = (list, name) => list.some(p => p.toLowerCase() === name.toLowerCase());
  const added = after.filter(p => !has(before, p));
  const removed = before.filter(p => !has(after, p));
  if (!$("#labeler").hidden && $("#label-form") && lab.current && lab.current.id === sid) {
    const keep = $("#label-person").value;
    for (const name of added) {
      $("#label-person").value = name;
      $("#label-person-add").click();
    }
    $("#label-person").value = keep;
    for (const name of removed) {
      document.querySelectorAll("#label-form [data-person]").forEach(b => {
        if (b.dataset.person.toLowerCase() === name.toLowerCase()) b.classList.remove("on");
      });
    }
  } else if (state.open === sid && state.editing && $("#people-edit")) {
    const keep = $("#person-input").value;
    for (const name of added) { $("#person-input").value = name; addPersonChip(); }
    $("#person-input").value = keep;
    document.querySelectorAll("#people-edit .edit-chip").forEach(c => {
      if (has(removed, c.dataset.name)) c.remove();
    });
  } else if (state.open === sid) renderInfo();
}
