// people.js: the People section and a person's page.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { itemRow, partialDate } from "./search.js";
import { $, enc, esc, state } from "./core.js";
import { api, fresh } from "./session.js";
import { cropFace, faceCache } from "./cast.js";
import { fmtDur, loadItems, refresh, replaceOthers, setPlayList, shortName, showOnly, thumbUrl } from "./library.js";
import { dateKey } from "./layout.js";
import { openScene } from "./video.js";
import { renderHome } from "./home.js";
import { showItem, syncAddress } from "./address.js";
import { MONTH_NAMES } from "./help.js";
import { closeSheet, openSheet } from "./account.js";
import { familyAlbum, openTree, tr, treeForPeople } from "./tree.js";
import { closeFilters } from "./filters.js";
import { syncFinder } from "./finder.js";
import { personChaptersHtml, personVisControl, personVisMark, photoFace } from "./photos.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- People: everyone on the videos, named or not ----
// Named people (from faces and from People lists typed by hand) and groups of
// look-alike faces nobody has named yet. Open one to see all their faces,
// name a group in one go, take out faces that aren't them, or (admins)
// rename or merge someone.

export const pp = { list: null, tab: "named", q: "", limit: 120, who: null, data: null,
  sel: new Set(), session: 0, faceLimit: 300, undoTo: {}, open: new Set(),
  // A named person's faces: what each video tile picks (by its key), the answer
  // to the last "Yes" shown above the faces, and the faces it just confirmed.
  tiles: new Map(), done: null, fresh: new Set(), keep: [] };

const cropObserver = typeof IntersectionObserver === "function"
  ? new IntersectionObserver(entries => {
    for (const e of entries) if (e.isIntersecting) { cropObserver.unobserve(e.target); applyCrop(e.target); }
  }, { rootMargin: "400px" }) : null;

export function applyCrop(el) {
  const c = JSON.parse(el.dataset.crop);
  // (at: a video's picture by the frame the box is on; see coverAt in search.js.)
  cropFace(el, c.photo != null ? `/media/photo/${c.photo}/${c.size || "thumb"}${c.at != null ? `?t=${c.at}` : ""}`
    : c.still != null ? `/media/frame/${enc(c.scene)}/${c.still}`
    : `/media/vframe/${enc(c.scene)}/${c.ms}`, c.box);
}

// A face's picture: on a photo, the one the site sends (``crop``); else its
// still, or the video at the face's moment.
const faceCrop = f => f.photo != null ? f.crop || null : f.still != null ? { scene: f.scene, still: f.still, box: f.box }
  : f.frame_ms != null ? { scene: f.scene, ms: f.frame_ms, box: f.box } : null;
const faceArea = f => (f.box[2] - f.box[0]) * (f.box[3] - f.box[1]);
const ODD_FIT = 0.3;
// Names a machine guessed and nobody checked: marked "?" so they can be looked at first.
// The face itself says so (a machine's name, not locked by a person). Where its
// name came from is no test: the face scan writes its guesses into the history
// too, and those once counted as "named on this site" and were never asked about.
const GUESS_SOURCES = ["immich", "engine"];
const isGuess = f => f.source != null ? !f.locked && GUESS_SOURCES.includes(f.source)
  : !!(f.named_by && GUESS_SOURCES.includes(f.named_by.how));
const SURE_FIT = 0.5;  // a computer's guess this like their other faces needs no check
// Only the guesses worth checking get a "?": a good match is taken as right.
const isUnsure = f => isGuess(f) && (f.fit == null || f.fit < SURE_FIT);
// Worth a second look: a computer's guess unlike the person's other faces. A
// name a person gave (or confirmed) is taken as checked and never listed.
const isOdd = (f, d) => d.total >= 6 && isGuess(f) && f.fit != null && f.fit < ODD_FIT;
const GUESS_MARK = `<i class="pguess" title="A computer's guess that doesn't look much like their other faces">?</i>`;
// On a named person's page every face is one or the other: "?" not confirmed yet, "✓" confirmed.
const TO_CHECK_MARK = `<i class="pguess" title="The computer's guess: nobody has confirmed it yet">?</i>`;
const OK_MARK = `<i class="pok" title="Confirmed: a person named it or said yes">✓</i>`;  // cosine to the person's average face below which a face is worth a look

export function lazyCrops(root) {
  root.querySelectorAll("[data-crop]").forEach(el => cropObserver ? cropObserver.observe(el) : applyCrop(el));
}

export const cropAttr = c => c ? ` data-crop="${esc(JSON.stringify(c))}"` : "";
export const initial = name => esc((name || "?").trim().charAt(0).toUpperCase());
export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// ``pid``: the person's id, when the address that asks for them carries one.
/** People: everyone (``tab``: or the faces nobody has named yet), or one person's page. */
export async function openPeople(who, pid = null, tab = "named") {
  const session = ++pp.session;
  openSheet("#people");
  $("#people-msg").textContent = "";
  pp.who = pp.want = null;
  if (!who) { pp.tab = tab; pp.q = ""; }
  // Something on screen at once: the sheet may still hold someone else.
  $("#people-body").innerHTML = `<p class="muted ploading">${who && who.name ? `Loading ${esc(who.name)}…` : "Loading people…"}</p>`;
  if (who) {
    // One person: their page needs only their own faces. The list (for the
    // name boxes) follows in the background when it isn't loaded yet.
    if (!pp.list) (pp.listing || loadPeople(true)).then(fillPeopleNames);
    return openPerson(who, false, false, pid);  // (awaited by an address that also names one of their photos)
  }
  await Promise.all([loadPeople(), loadGroups()]);
  // A person asked for meanwhile, or People closed: the list must not cover that.
  if (session !== pp.session) return;
  renderPeople();
}

/** Everyone with these letters in their name, from wherever in People one is. */
export function findPerson(words) {
  const there = !pp.who && !pp.want && pp.tab === "named";
  if (!there) { openPeople(); syncAddress(); }
  pp.q = words; pp.limit = 120;
  if (there && pp.list) { renderPeople(); $("#people-body").scrollTop = 0; }
}

// A birth year beside a name, unless the name says it already ("Oscar Calloway (b. 1920)").
export const bornMark = p => p.born && !p.name.includes(`(b. ${p.born})`) ? `b. ${p.born}` : "";
// Whose page is open, as a request says it: by id where the site knows them as a
// person (the id decides; the name here can be one they had a moment ago).
const me = d => (d.id != null ? { name: d.name, name_id: d.id } : { name: d.name });
// The id of the person the page was sent under exactly this name, if any.
const idNamed = name => {
  const p = pp.list && pp.list.named.find(p => p.id != null && p.name === name);
  return p ? p.id : null;
};
// What someone is called, without what tells them apart from a namesake.
const plainName = p => p.plain || p.name;
// The people called this (by their name or by their label), but for one of them.
const calledLike = (text, but) => {
  const v = text.trim().toLowerCase();
  return v && pp.list ? pp.list.named.filter(p => p.id != null && p.name !== but
    && (p.name.toLowerCase() === v || plainName(p).toLowerCase() === v)) : [];
};

// A name suggestion, with the birth year and the other names they go by (maiden
// name…) as its label.
const nameOption = p => {
  const more = [bornMark(p), ...(p.aka || [])].filter(Boolean);
  return `<option value="${esc(p.name)}"${more.length ? ` label="${esc(more.join(", "))}"` : ""}>`;
};

// The name suggestions on a person's page, once the list arrives after it.
function fillPeopleNames() {
  const dl = document.getElementById("people-names");
  if (dl && pp.list) dl.innerHTML = pp.list.named.map(nameOption).join("");
}

export function loadPeople(quiet = false) {
  const p = pp.listing = (async () => {
    // (``pp.old``: the list is the one the browser kept from an earlier visit.)
    try { pp.list = (await fresh("/api/people", !pp.list)) || pp.list; pp.old = false; }
    catch (e) { if (!quiet) $("#people-body").innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
    finally { if (pp.listing === p) pp.listing = null; }
  })();
  return p;
}

// Who is whose (the family tree), which the page puts everyone in order by. Read again
// after a change here, and each time People is opened.
function loadGroups() {
  const p = pp.grouping = treeForPeople().finally(() => { if (pp.grouping === p) { pp.grouping = null; pp.grouped = true; } });
  return p;
}

/** The People list as it is now, where there is none yet or only the one the browser
 * kept: Home and the name suggestions of an open page follow. */
export function renewPeople() {
  if ((pp.list && !pp.old) || pp.listing || state.facesOn === false) return;
  loadPeople(true).then(() => { fillPeopleNames(); if (state.home) renderHome(); });
}

export function closePeople() {
  pp.session++; pp.want = null;
  closeLook();
  closeSheet("#people");
  // Names changed here: bring the grid and the sidebar's People up to date.
  if (pp.dirty) { pp.dirty = false; refresh(false); }
}

function peopleMatch(name, q) {
  if (!q) return true;
  const n = name.toLowerCase();
  return n.includes(q) || n.split(/\s+/).some(w => w.startsWith(q));
}

// "On 3 tapes · 14 videos": how widely an unnamed group is seen says most
// about whether they are family.
function groupMeta(g) {
  return [g.tapes > 1 ? `on ${g.tapes} tapes` : "", g.videos || !g.photos ? plural(g.videos, "video") : "",
    g.photos ? plural(g.photos, "photo") : "", plural(g.faces, "face")].filter(Boolean).join(" · ");
}

// The unnamed group to look at after this one, in the list's order.
function nextGroup(after) {
  const L = pp.list;
  if (!L) return null;
  const list = pp.showSmall ? L.unknown : L.unknown.filter(g => !g.small);
  const i = list.findIndex(g => g.group === after);
  const next = i >= 0 ? (list[i + 1] || list[i - 1]) : list[0];
  return next && next.group !== after ? next.group : null;
}

export function renderPeople() {
  const L = pp.list;
  syncFinder();
  $("#people-back").hidden = pp.tab === "named";
  $("#people-back").textContent = "\u2039 Everyone";
  $("#people-title").textContent = pp.tab === "named" ? "People" : "Faces with no name yet";
  if (!L) {
    // Still on its way (a person was opened first): show it when it comes.
    $("#people-body").innerHTML = `<p class="muted ploading">Loading people…</p>`;
    const session = pp.session;
    (pp.listing || loadPeople()).then(() => {
      if (session === pp.session && !pp.who && pp.list) renderPeople();
    });
    return;
  }
  if (pp.tab === "named" && !pp.grouped) {  // (who is whose is still to come, or has changed)
    const session = pp.session;
    // (Not under someone who is typing: the form they fill in would be drawn afresh, empty.)
    const typing = () => tr.data && document.querySelector("#people-body .padd[open], #people-q:focus");
    (pp.grouping || loadGroups()).then(() => { if (session === pp.session && !pp.who && pp.list && !typing()) renderPeople(); });
    if (!tr.data) { $("#people-body").innerHTML = `<p class="muted ploading">Loading people…</p>`; return; }
  }
  const q = pp.q.trim().toLowerCase();
  // Small and blurry groups (the face scan's side-on, brief or body-only ones)
  // wait behind a button, so the list starts with the faces worth naming.
  const clear = L.unknown.filter(g => !g.small), nSmall = L.unknown.length - clear.length;
  const tabs = [["unknown", "Not named yet", pp.showSmall ? L.unknown.length : clear.length]];
  if (L.loose && state.user.can_edit) tabs.push(["loose", "Faces in no group", L.loose]);
  const asideList = L.aside || [];
  if (state.user.can_edit && (asideList.length || pp.tab === "aside")) tabs.push(["aside", "Not family", asideList.length]);
  let items = [], hint = "";
  if (pp.tab === "named") {
    items = L.named.filter(p => peopleMatch(p.name, q) || (p.aka || []).some(a => peopleMatch(a, q)));
  } else if (pp.tab === "unknown") {
    items = pp.showSmall ? L.unknown : clear;
    hint = state.user.can_edit
      ? "Groups of faces that look like the same person. People seen on the most tapes come first, since they are most likely family. Open one and say who it is, or that they aren't family."
      : "Groups of faces that look like the same person and nobody has named yet.";
  } else if (pp.tab === "aside") {
    items = asideList;
    hint = "People someone said aren't family (classmates, passers-by), newest first. Nobody is asked about them any more. Open one to bring it back.";
  }
  const face = (p, none) => `<span class="pimg"${cropAttr(p.cover)}>${p.cover ? "" : `<b>${none}</b>`}</span>`;
  // Someone with a name: their face, and what they are to whoever is looking.
  const person = (p, says) => `<button type="button" class="pcard" data-p-name="${esc(p.name)}">${face(p, initial(p.name))}
          <span class="pname">${esc(p.name)}${personVisMark(p.visibility)}</span><span class="pmeta">${esc([says, bornMark(p)].filter(Boolean).join(" · "))}</span></button>`;
  const group = p => `<button type="button" class="pcard who" data-p-group="${p.group}">${face(p, "?")}
          <span class="pname">${pp.tab === "aside" ? "Not family" : "Who?"}</span><span class="pmeta">${groupMeta(p)}</span></button>`;
  const more = n => n > 0 ? `<button type="button" class="pillbtn big pmore" data-p-more>Show more</button>` : "";
  const none = `<p class="muted">${q ? `Nobody called “${esc(pp.q)}”.` : "Nobody here yet."}</p>`;
  const edit = state.user.can_edit;
  let html;
  if (pp.tab === "named") {
    // As in a family album: the closest first and large, then each side of the family.
    const groups = familyAlbum(items);
    const grid = (g, n) => `<div class="pgrid${g.big && !q ? " large" : ""}">${g.people.slice(0, n).map(x => person(x.p, x.says)).join("")}</div>`;
    // (Once somebody is looked for, only who fits: one row, no headings.)
    const found = groups.flatMap(g => g.people);
    html = `<div class="people-tools">
        <input id="people-q" type="search" placeholder="Find a person" value="${esc(pp.q)}" autocomplete="off" aria-label="Find a person">
        <button type="button" class="pillbtn big" data-p-tree-all>Family tree</button>
        ${edit ? `<details class="padd"${pp.adding ? " open" : ""}><summary>Add a person</summary>
          <p class="muted small">Family is easiest to add on the family tree: tap a relative, then Add. This is for anyone else, also when someone already has the same name.</p>
          <span class="pmove"><input id="p-new-name" placeholder="Name" autocomplete="off" aria-label="Name" maxlength="80">
          <input id="p-new-born" placeholder="Born (a year is enough)" autocomplete="off" aria-label="Born" inputmode="numeric">
          <button type="button" class="pillbtn big" data-p-new>Add</button></span><p class="muted small" id="p-new-note"></p></details>` : ""}
      </div>
      ${!items.length ? none : q ? grid({ people: found }, pp.limit) + more(found.length - pp.limit)
        : groups.map(g => `<section class="pgroup" data-group="${esc(g.key)}">${groups.length > 1 ? `<h2>${esc(g.title)}</h2>` : ""}${grid(g, g.key === "other" ? pp.limit : Infinity)}${
          g.key === "other" ? more(g.people.length - pp.limit) : ""}</section>`).join("")}
      ${edit && !q && (L.unknown.length || L.loose || asideList.length) ? `<button type="button" class="pillbtn big pnoname" data-p-tab="unknown">${
        clear.length ? "Some faces have no name yet. Do you know them?" : "Faces with no name yet"}</button>` : ""}`;
  } else {
    const shown = items.slice(0, pp.limit);
    html = `<div class="people-tools"><div class="ptabs" role="tablist">${tabs.map(([k, label, n]) =>
          `<button type="button" role="tab" class="ptab${pp.tab === k ? " on" : ""}" aria-selected="${pp.tab === k}" data-p-tab="${k}">${label} <em>${n}</em></button>`).join("")}</div></div>
      ${pp.tab === "loose"
        ? `<div class="pempty"><p>${plural(L.loose, "face")} on the videos aren't in any look-alike group (often small, blurry or side-on).</p>
           <button type="button" class="primary" data-p-loose>Look through them, clearest first</button></div>`
        : `<p class="muted small phint">${hint}${pp.tab === "unknown" && nSmall
            ? ` <button type="button" class="link" data-p-small>${pp.showSmall ? "Hide the small and blurry ones"
              : `Also show ${nSmall.toLocaleString()} small and blurry ones`}</button>` : ""}</p>
           ${shown.length ? `<div class="pgrid">${shown.map(group).join("")}</div>` : none}${more(items.length - shown.length)}`}`;
  }
  $("#people-body").innerHTML = html;
  lazyCrops($("#people-body"));
}

// Returns false when they can't be shown (e.g. their last face just moved away).
// ``quiet``: then go back to everyone without replacing the message (and its Undo).
// ``pid``: who an address means by id, beside the name it was written with. The
// id says who: a link kept from before a rename opens the person under the name
// they go by now (and the name alone is asked where the id is nobody's here).
async function openPerson(who, keepSel = false, quiet = false, pid = null) {
  const session = ++pp.session;
  if (!quiet) { pp.want = who; pp.wantPid = pid; syncAddress(); syncFinder(); }  // (whom, and by which id, is on the way)
  if (!quiet && JSON.stringify(pp.who) !== JSON.stringify(who)) {
    $("#people-body").innerHTML = `<p class="muted ploading">Loading…</p>`;
  }
  const qs = who.group != null ? `group=${who.group}` : who.loose ? "loose=1" : `name=${enc(who.name)}`;
  let data, byId = false;
  try {
    if (pid != null && who.name != null) {
      try { data = await api(`/api/person?id=${pid}&limit=${pp.faceLimit}`); } catch (e) { data = null; }
      if (session !== pp.session) return !!data;
      byId = !!data;
    }
    if (!data) data = await api(`/api/person?${qs}&limit=${pp.faceLimit}`);
  } catch (e) {
    if (session !== pp.session) return false;
    if (!quiet) $("#people-msg").textContent = e.message;
    pp.who = pp.want = null; renderPeople(); syncAddress(); return false;
  }
  if (session !== pp.session) return true;
  // Asked for by id and called something else by now (renamed, or merged into
  // someone, whose id the page then carries): this is their page.
  if (byId && data.name && data.name !== who.name) who = { name: data.name };
  if (!keepSel || !pp.who || JSON.stringify(pp.who) !== JSON.stringify(who)) {
    // A group is probably all one person: start with every face picked.
    pp.sel = new Set(who.group != null ? data.faces.map(f => f.id) : []);
    pp.open = new Set();
    pp.done = null; pp.fresh = new Set();
    pp.manage = false;
    pp.pics = false;
  } else pp.sel = new Set([...pp.sel].filter(id => data.faces.some(f => f.id === id)));
  const same = keepSel && pp.who && JSON.stringify(pp.who) === JSON.stringify(who);
  data.served = data.faces.length;  // (how far the server's list has been read: "Show more" goes on from there)
  // Faces a Yes just confirmed stay on the page under Confirmed even when the
  // server, sending what is left to check first, has no room for them on this page.
  if (same && pp.keep.length) {
    const have = new Set(data.faces.map(f => f.id));
    data.faces.push(...pp.keep.filter(f => !have.has(f.id)));
  }
  pp.keep = [];
  if (data.items) data.items = data.items.map(itemRow);
  if (data.recipes) data.recipes = data.recipes.map(itemRow);
  pp.who = who; pp.data = data; pp.want = null;
  if (!quiet) pp.byId = byId ? pid : null;  // (the id an address asked for and got them by)
  if (same) rerenderPerson(); else renderPerson();  // the same person: keep forms open
  syncAddress();
  if (data.photos_warming) {  // photos still being gathered: ask again shortly
    setTimeout(() => {
      if (session === pp.session && !$("#people").hidden) openPerson(who, true, true);
    }, 3000);
  }
  return true;
}

function faceTime(f) {
  if (f.still == null) return (f.frame_ms || 0) / 1000;
  const s = state.byId.get(f.scene);
  return s && s.frames[f.still] ? s.frames[f.still][0] : 0;
}

// The button that answers "are the picked faces really them?".
const confirmLabel = (n, name) => `Yes, ${n === 1 ? "this is" : "these are"} ${name}`;

// The answer to the last "Yes", shown right above the faces it moved.
const doneBanner = () => pp.done ? `<div class="pdone" role="status"><i class="pok-inline">✓</i> <span>${esc(pp.done.text)}</span>${
    pp.done.batch ? ` <button type="button" class="link" data-p-undo="${esc(pp.done.batch)}">Undo</button>` : ""}</div>` : "";

// Picking again starts a new answer: the last one's message and highlight go.
function newAnswer() {
  if (!pp.done && !pp.fresh.size) return;
  pp.done = null; pp.fresh = new Set();
  const b = document.querySelector("#people-body .pdone");
  if (b) b.remove();
  document.querySelectorAll("#people-body .ptile.fresh").forEach(el => el.classList.remove("fresh"));
}

export function renderPerson() {
  const d = pp.data, who = pp.who, edit = state.user.can_edit;
  const named = who.name != null, title = named ? d.name : who.loose ? "Faces in no group" : "Who is this?";
  $("#people-back").hidden = false;
  $("#people-back").textContent = named ? "\u2039 Everyone" : "\u2039 Faces with no name";
  $("#people-title").textContent = title;
  const cover = d.faces.find(f => f.still != null) || d.faces.find(f => f.frame_ms != null)
    || d.faces.find(f => f.crop);
  const n = pp.sel.size;
  const names = (pp.list ? pp.list.named : []).map(nameOption).join("");
  // ``mark``: the badge a face carries (a named person's page: "?" or "✓"; else "?" on doubtful guesses).
  const markOf = f => !named ? (isUnsure(f) ? GUESS_MARK : "") : isGuess(f) ? TO_CHECK_MARK : OK_MARK;
  const tile = (f, withTitle = true) => {
    const s = state.byId.get(f.scene);
    const label = f.photo != null ? `${f.clip ? "Video" : "Photo"}${f.taken_at ? " · " + esc(String(f.taken_at).slice(0, 10)) : ""}`
      : withTitle ? `${s ? esc(s.title) : esc(f.scene)} · ${fmtDur(faceTime(f))}` : fmtDur(faceTime(f));
    const crop = faceCrop(f);
    return `<div class="ptile${pp.sel.has(f.id) ? " on" : ""}${pp.fresh.has(f.id) ? " fresh" : ""}">
        <button type="button" class="pface" data-p-face="${f.id}" aria-pressed="${pp.sel.has(f.id)}" title="${edit ? "Tap to pick" : label}"${edit ? "" : " disabled"}>
          <span class="pimg"${cropAttr(crop)}>${crop ? "" : "<b>▶︎</b>"}</span>${markOf(f)}</button>
        <button type="button" class="link small pgo" data-p-look="${f.id}" title="Look closer">${label}</button></div>`;
  };
  // Faces grouped by video (oldest first): one tile per video picks them all;
  // "Show" opens the video's faces one by one. Faces that don't look much like
  // the rest come first, one by one, so a stray face isn't hidden in a group.
  // A named person's faces are split in two: "To check" (the computer's guesses
  // nobody confirmed) and "Confirmed", so a "Yes" visibly moves faces from one
  // to the other.
  const grouped = !who.loose;
  const odd = grouped ? d.faces.filter(f => isOdd(f, d)) : [];
  const oddIds = new Set(odd.map(f => f.id));
  // A group's faces on photos (admins) come after its videos, one tile each.
  const onPhotos = grouped ? d.faces.filter(f => f.photo != null && !oddIds.has(f.id)) : [];
  const sceneKey = sid => { const s = state.byId.get(sid); return s ? dateKey(s) : "~" + sid; };
  const groupsOf = list => {
    const groups = new Map();
    for (const f of list) {
      if (oddIds.has(f.id) || f.photo != null) continue;
      if (!groups.has(f.scene)) groups.set(f.scene, []);
      groups.get(f.scene).push(f);
    }
    return [...groups.entries()].sort((a, b) => sceneKey(a[0]) < sceneKey(b[0]) ? -1 : sceneKey(a[0]) > sceneKey(b[0]) ? 1 : 0);
  };
  pp.tiles = new Map();
  // ``part``: "c" (to check) or "k" (confirmed) on a named person's page, so one
  // video can have a tile in each; "" elsewhere.
  const groupTile = part => ([sid, fs]) => {
    const key = part ? `${part}:${sid}` : sid;
    pp.tiles.set(key, fs.map(f => f.id));
    const s = state.byId.get(sid);
    const title = s ? esc(s.title) : esc(sid);
    const when = s && s.date_label ? ` · ${esc(s.date_label)}` : "";
    const picked = fs.filter(f => pp.sel.has(f.id)).length;
    if (pp.open.has(key) && fs.length > 1) {
      return `<div class="pgroupopen"><div class="pgrouphead"><b>${title}</b><span class="muted small">${when.slice(3)}</span>
          ${edit ? `<button type="button" class="link small" data-p-video="${esc(key)}">${picked === fs.length ? "Pick none" : "Pick all " + fs.length}</button>` : ""}
          <button type="button" class="link small" data-p-open="${esc(key)}">Hide</button></div>
          <div class="pfaces">${fs.map(f => tile(f, false)).join("")}</div></div>`;
    }
    const rep = [...fs].sort((a, b) => ((b.still != null) - (a.still != null)) || ((b.fit || 0) - (a.fit || 0)) || (faceArea(b) - faceArea(a)))[0];
    const crop = faceCrop(rep);
    const state_ = picked === fs.length ? " on" : picked ? " part" : "";
    const mark = part === "c" ? TO_CHECK_MARK : part === "k" ? OK_MARK : fs.some(isUnsure) ? GUESS_MARK : "";
    const fresh = fs.some(f => pp.fresh.has(f.id)) ? " fresh" : "";
    return `<div class="ptile pgroup${state_}${fresh}">
        <button type="button" class="pface" data-p-video="${esc(key)}" aria-pressed="${picked === fs.length}" title="${edit ? `Tap to pick ${fs.length === 1 ? "it" : `all ${fs.length}`}` : title}"${edit ? "" : " disabled"}>
          <span class="pimg"${cropAttr(crop)}>${crop ? "" : "<b>▶︎</b>"}</span>${fs.length > 1 ? `<i class="pcount">${fs.length}</i>` : ""}${mark}</button>
        <button type="button" class="link small pgo" data-p-look="${rep.id}" title="Look closer">${title}</button>
        ${s && s.date_label ? `<span class="pdate">${esc(s.date_label)}</span>` : ""}
        ${fs.length > 1 ? `<button type="button" class="link small popen" data-p-open="${esc(key)}">${picked && picked < fs.length ? `${picked} of ${fs.length} picked · ` : ""}Show the ${fs.length}</button>` : ""}</div>`;
  };
  const oddHtml = odd.length ? `<h3 class="ph3">Worth a look <span class="muted small">${plural(odd.length, "face")} that ${named ? `may not be ${esc(d.name)}` : "may not belong here"}</span>${
            edit && odd.length > 1 ? ` <button type="button" class="link small" data-p-odd>${odd.every(f => pp.sel.has(f.id)) ? "Pick none of these" : `Pick all ${odd.length}`}</button>` : ""}</h3>
          <div class="pfaces">${odd.map(f => tile(f)).join("")}</div>` : "";
  // How many of their faces still wait for a yes (the server counts them all;
  // they come first, so the ones shown are the first of them).
  const guesses = named ? d.faces.filter(isGuess) : [];
  const confirmed = named ? d.faces.filter(f => !isGuess(f)) : [];
  const toCheck = named ? (d.to_check != null ? d.to_check : guesses.length) : 0;
  let facesHtml;
  if (named) {
    const checkGroups = groupsOf(guesses), doneGroups = groupsOf(confirmed);
    const checkHtml = guesses.length
      ? `<section class="pcheck"><h3 class="ph3"><i class="pguess-inline">?</i> To check <span class="muted small">${plural(toCheck, "face")} the computer put on ${esc(d.name)}${edit ? `: pick the ones that are ${esc(d.name)}, then Yes` : ""}</span>${
            edit && guesses.length > 1 ? ` <button type="button" class="link small" data-p-guesses>${guesses.every(f => pp.sel.has(f.id)) ? "Pick none of these" : `Pick all ${guesses.length}`}</button>` : ""}</h3>
          ${oddHtml}${odd.length && checkGroups.length ? `<h3 class="ph3 psub">By video</h3>` : ""}
          <div class="pfaces">${checkGroups.map(groupTile("c")).join("")}</div></section>`
      : `<p class="pallok"><i class="pok-inline">✓</i> Nothing to check: every face of ${esc(d.name)} here is confirmed.</p>`;
    // Confirmed faces wait closed below while there are guesses to check, and
    // open by themselves once a Yes has moved some there.
    const doneOpen = !guesses.length || pp.fresh.size > 0;
    const doneHtml = confirmed.length
      ? `<details class="pdonebox" data-keep="confirmed"${doneOpen ? " open" : ""}>
          <summary><i class="pok-inline">✓</i> <b>Confirmed</b> <span class="muted small">${plural(confirmed.length, "face")}${
            d.total > d.faces.length ? " shown" : ""} a person named or said yes to${edit ? ` · pick any that aren't ${esc(d.name)}, then Not ${esc(d.name)} or Move` : ""}</span></summary>
          <div class="pfaces">${doneGroups.map(groupTile("k")).join("")}</div></details>`
      : "";
    facesHtml = checkHtml + doneHtml;
  } else if (grouped) {
    facesHtml = `${oddHtml}${odd.length ? `<h3 class="ph3">By video</h3>` : ""}
          <div class="pfaces">${groupsOf(d.faces).map(groupTile("")).join("")}</div>
          ${onPhotos.length ? `<h3 class="ph3">On photos <span class="muted small">${plural(onPhotos.length, "face")}</span></h3>
            <div class="pfaces">${onPhotos.map(f => tile(f)).join("")}</div>` : ""}`;
  } else facesHtml = `<div class="pfaces">${d.faces.map(f => tile(f)).join("")}</div>`;
  let bar = "";
  if (edit && d.faces.length) {
    const pick = `<span class="psel"><span class="pidle muted small"></span><span class="pact"><b class="pcountsel">${n} picked</b> · <button type="button" class="link small" data-p-none>Clear</button> · </span><button type="button" class="link small" data-p-all>Pick all</button></span>`;
    // Named: nothing is picked at first, so the buttons appear once a face is.
    bar = named
      ? `<div class="pbar${n ? "" : " empty"}">${pick}
            <span class="pact"><button type="button" class="primary" data-p-confirm ${n ? "" : "disabled"}>${esc(confirmLabel(n, d.name))}</button>
            <button type="button" class="pillbtn big" data-p-not ${n ? "" : "disabled"}>Not ${esc(d.name)}</button>
            <span class="pmove"><input id="p-move" list="people-names" placeholder="Someone else…" autocomplete="off" aria-label="Move the picked faces to">
            <button type="button" class="pillbtn big" data-p-move ${n ? "" : "disabled"}>Move</button></span></span></div>`
      : `<div class="pbar">${pick}
            <span class="pmove"><input id="p-name" list="people-names" placeholder="Who is this?" autocomplete="off" aria-label="Name the picked faces">
            <button type="button" class="primary" data-p-name ${n ? "" : "disabled"}>Name ${plural(n, "face")}</button></span>
            <button type="button" class="pillbtn big" data-p-not ${n ? "" : "disabled"} title="Take the picked faces out of this group">Not the same person</button></div>`;
  }
  const isGroup = who.group != null;
  const notFamily = isGroup && edit && !d.aside
    ? `<button type="button" class="pillbtn big" data-p-notfamily title="A classmate, a passer-by, someone on TV: set the whole group aside so nobody is asked about it again">Not family</button>` : "";
  let suggest = "";
  if (d.aside) {
    suggest = `<div class="psuggest aside"><span>Set aside as <b>not family</b>, so nobody is asked about these faces.</span>
        ${edit ? `<button type="button" class="pillbtn big" data-p-family>Bring back</button>` : ""}</div>`;
  } else if (d.suggest && edit) {
    suggest = `<div class="psuggest"><span>Is this <b>${esc(d.suggest)}</b>? These faces look like them.</span>
        <span class="pask"><button type="button" class="primary" data-p-yes ${n ? "" : "disabled"}>Yes, ${esc(d.suggest)}${n < d.total ? ` (${n} picked)` : ""}</button>
        ${isGroup ? `<button type="button" class="pillbtn big" data-p-else>Someone else</button>` : ""}${notFamily}</span></div>`;
  } else if (notFamily) {
    suggest = `<div class="psuggest"><span>Do you know who this is? Type a name below, or say they aren't family.</span>
        <span class="pask">${notFamily}</span></div>`;
  }
  const rename = named && state.user.is_admin
    ? `<details class="prename"><summary>Rename or merge</summary>
          <p class="muted small">Type a new name. If someone already has it, you say which it is: the same person (${esc(d.name)} is merged into them, faces and People lists) or someone else of that name. Undo puts it back.</p>
          <span class="pmove"><input id="p-rename" list="people-names" value="${esc(d.name)}" autocomplete="off" aria-label="New name">
          <button type="button" class="pillbtn big" data-p-rename>Rename</button>
          <button type="button" class="pillbtn big" data-p-rename-apart hidden></button></span><p class="muted small" id="p-rename-note"></p></details>` : "";
  const whoSees = named && state.user.is_admin
    ? `<div class="pwho"><span class="lbl">Who can see ${esc(d.name)}</span> ${personVisControl(d.name, d.visibility, d.id)}
          <p class="muted small">Anyone left out gets no name, face, page or place in the tree for ${esc(d.name)}. The videos and photos they are in stay as they are.</p></div>` : "";
  const vids = d.videos.map(sid => state.byId.get(sid)).filter(Boolean);
  const hint = edit ? (named
    ? `Tap faces to pick them, then say what they are: Yes, Not ${esc(d.name)} or Move. Picking alone changes nothing.`
    : who.loose ? "Tap the faces of one person to pick them, then name them."
      : "Untick any face that isn't the same person, then name the rest. \"Show\" opens a video's faces one by one.")
    : "";
  const facesBlock = d.faces.length
    ? `${suggest}${bar}${doneBanner()}<p class="muted small phint">${hint} Tap the line under a face to look closer.</p>
        ${facesHtml}
        ${d.total > d.faces.length ? `<button type="button" class="pillbtn big pmore" data-p-more-faces>Show more faces (${d.faces.length} of ${d.total} shown)</button>` : ""}`
    : "";
  const videosHtml = vids.length ? `<h3 class="ph3">Videos <span class="muted small">${vids.length}</span>${named ? ` <button type="button" class="link small" data-p-videos>Show them in the library</button>` : ""}</h3><div class="pvids">${vids.slice(0, 60).map(s =>
        `<button type="button" class="pvid" data-p-go="${esc(s.id)}" data-t="0"><img loading="lazy" src="${thumbUrl(s)}" alt=""><span>${esc(s.title)}<em>${esc(s.date_label || "")}</em></span></button>`).join("")}</div>
        ${vids.length > 60 ? `<p class="muted small">And ${vids.length - 60} more${named ? `: <button type="button" class="link small" data-p-videos>see them all</button>` : "."}</p>` : ""}` : "";
  // A named person's picture comes from the site (the one chosen for them, else
  // the clearest face it finds), as on the People list.
  const pic = (named && d.cover) || (cover && faceCrop(cover)) || (named && photoFace(d));
  const avatar = `<span class="pimg big"${cropAttr(pic)}>${pic ? "" : `<b>${named ? initial(d.name) : "?"}</b>`}</span>`;
  if (!named) {  // a group or loose faces: the faces are the whole job
    $("#people-body").innerHTML = `
        <datalist id="people-names">${names}</datalist>
        <div class="phead">${avatar}
          <div><h2>${esc(title)}</h2>
            <p class="muted">${d.total ? plural(d.total, "face") : "No faces yet"}${vids.length ? ` · ${plural(vids.length, "video")}` : ""}${d.on_photos ? ` · ${plural(d.on_photos, "photo")}` : ""}</p></div>
        </div>
        ${facesBlock}${videosHtml}`;
    lazyCrops($("#people-body"));
    $("#people-body").scrollTop = 0;
    return;
  }
  // A named person: who they are, their family and their videos first; fixing
  // faces, details and names wait behind "Edit" and a closed Faces section.
  const info = d.info || {};
  const about = [];
  if (info.kind === "pet") about.push("Pet");
  if (info.kind === "friend") about.push("Friend of the family");
  if (info.full_name && info.full_name !== d.name) about.push(esc(info.full_name));
  if (info.nickname) about.push(`Called ${esc(info.nickname)}`);
  const bornLine = bornText(info, d.name);
  if (bornLine) about.push(bornLine);
  if (info.other_names) about.push(`Also known as ${esc(info.other_names.split("; ").join(", "))}`);
  if (info.died) about.push(`Died ${info.died_approx ? "about " : ""}${esc(fmtPartial(info.died))}`);
  if (vids.length) about.push(plural(vids.length, "video"));
  if ((d.photos || []).length) about.push(plural(d.photos.length, "photo"));
  const fam = d.family || {};
  // Close family here; aunts, cousins and the rest are on the tree.
  const CLOSE = ["parents", "partners", "children", "siblings", "grandparents", "grandchildren"];
  const famLine = CLOSE.filter(k => fam[k] && fam[k].length).map(k =>
    `<span class="pfam-mini"><span class="muted">${REL[k][0]}</span> ${fam[k].map(e =>
        `<button type="button" class="link" data-p-person="${esc(e.name)}">${esc(e.name || "Someone")}</button>`).join(", ")}</span>`).join("");
  const odd_ = odd.length, life = personChaptersHtml(d, vids, shortName(d.name).split(" ")[0]);
  const facesOpen = pp.sel.size > 0;
  $("#people-body").innerHTML = `
      <datalist id="people-names">${names}</datalist>
      <div class="phead">${avatar}
        <div class="phead-text"><h2>${esc(title)}${personVisMark(d.visibility)}</h2>
          ${about.length ? `<p class="muted">${about.join(" · ")}</p>` : ""}
          ${famLine ? `<p class="pfam-line">${famLine}</p>` : ""}
          ${life.company}
          <div class="phead-btns">
            ${vids.length || (d.photos || []).length ? `<button type="button" class="pillbtn" data-p-videos>All in the library</button>` : ""}
            <button type="button" class="pillbtn" data-p-tree>Family tree</button>
            ${edit ? `<button type="button" class="pillbtn${pp.manage ? " on" : ""}" data-p-manage aria-expanded="${!!pp.manage}">Edit</button>` : ""}
            ${edit && pic ? `<button type="button" class="pillbtn${pp.pics ? " on" : ""}" data-p-pics aria-expanded="${!!pp.pics}">Change picture</button>` : ""}
          </div></div>
      </div>
      ${edit && pp.pics ? picturesHtml(d) : ""}
      ${info.notes ? `<p class="pabout-notes">${esc(info.notes)}</p>` : ""}
      ${edit && pp.manage ? `<div class="pmanage">${d.info ? aboutHtml(d, true, true) + familyHtml(d, true, true) : ""}${whoSees}${rename}</div>` : ""}
      ${life.html.trim() || `<p class="muted">${d.faces.length ? "" : "Not on any video yet: they're here as family."}</p>`}
      ${d.faces.length ? `<details class="pfacesbox" data-keep="faces"${facesOpen ? " open" : ""}>
        <summary><span class="ph3-inline">Faces</span> <span class="muted small">${d.total}${toCheck
          ? ` · <span class="pguess-inline">?</span> ${toCheck} to check${odd_ ? `, ${odd_} worth a look` : ""}`
          : ` · <span class="pok-inline">✓</span> all confirmed`}</span></summary>
        ${facesBlock}</details>` : ""}`;
  lazyCrops($("#people-body"));
  for (const el of document.querySelectorAll("#people-body .pch-pic")) el.style.setProperty("--r", el.dataset.r);
  $("#people-body").scrollTop = 0;
}

// Choosing a person's picture: their clearest faces (the site's own ranking:
// confirmed, big enough, newest first); one tap makes it their picture everywhere.
function picturesHtml(d) {
  const got = pp.picsFor === d.name ? pp.picsData : null;
  if (!got) return `<div class="ppics"><p class="muted small">Finding their clearest faces…</p></div>`;
  if (!got.pictures.length) return `<div class="ppics"><p class="muted small">No faces of ${esc(d.name)} to choose from.</p></div>`;
  return `<div class="ppics">
      <p class="muted small">Tap the one to show for ${esc(d.name)} on People, in their family tree and here.${got.chosen != null
        ? ` <button type="button" class="link small" data-p-pic-auto>Let the site choose again</button>` : ""}</p>
      <div class="ppics-grid">${got.pictures.map(p => `<button type="button" class="ppic${p.face === got.chosen ? " on" : ""}" data-p-pic="${p.face}" aria-pressed="${p.face === got.chosen}" title="${p.on === "video" ? "From a video" : "From a photo"}${p.when ? `, ${esc(p.when)}` : ""}">
          <span class="pimg"${cropAttr(p.cover)}></span><em>${p.face === got.chosen ? "Chosen" : esc((p.when || "").slice(0, 4) || (p.on === "video" ? "Video" : "Photo"))}</em></button>`).join("")}</div>
    </div>`;
}

async function loadPictures(name) {
  const session = pp.session;
  let got;
  try { got = await api(`/api/person/pictures?name=${enc(name)}`); }
  catch (e) { $("#people-msg").textContent = e.message; pp.pics = false; rerenderPerson(); return; }
  if (session !== pp.session || !pp.pics || !pp.data || pp.data.name !== name) return;
  pp.picsFor = name; pp.picsData = got;
  rerenderPerson();
}

// Who a person is (details any editor can fill in) and their family, worked
// out from parent-child and couple links (only admins change those).
export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
export function fmtPartial(text) {
  if (!text) return "";
  const [y, m, d] = text.split("-");
  return [d ? String(+d) : "", m ? MONTHS[+m - 1] : "", y].filter(Boolean).join(" ");
}

const REL = {
  parents: ["Parents", { F: "mother", M: "father" }, "parent"],
  partners: ["Partners", {}, "partner"],
  children: ["Children", { F: "daughter", M: "son" }, "child"],
  siblings: ["Brothers and sisters", { F: "sister", M: "brother" }, "brother or sister"],
  grandparents: ["Grandparents", { F: "grandmother", M: "grandfather" }, "grandparent"],
  grandchildren: ["Grandchildren", { F: "granddaughter", M: "grandson" }, "grandchild"],
  aunts_uncles: ["Aunts and uncles", { F: "aunt", M: "uncle" }, "aunt or uncle"],
  nieces_nephews: ["Nieces and nephews", { F: "niece", M: "nephew" }, "niece or nephew"],
  cousins: ["Cousins", {}, "cousin"],
};
const DIRECT = new Set(["parents", "partners", "children", "siblings"]);

function relWord(key, e) {
  let word = REL[key][1][e.sex] || REL[key][2];
  if (key === "partners") {
    const ended = e.kind === "divorced" || e.kind === "separated" || !!e.until;
    word = e.kind === "married" || e.kind === "divorced"
      ? ({ F: "wife", M: "husband" }[e.sex] || "spouse") : "partner";
    if (ended) word = (e.kind === "separated" ? "former " : "ex-") + word;
    const span = [e.since && `since ${fmtPartial(e.since)}`, e.until && `until ${fmtPartial(e.until)}`].filter(Boolean).join(", ");
    if (span) word += ` (${span})`;
  }
  const pre = { adopted: "adoptive ", step: "step", foster: "foster " }[e.child_kind];
  if (pre && key === "parents") word = pre + word;
  if (pre && key === "children") word = (pre === "adoptive " ? "adopted " : pre) + word;
  if (key === "siblings" && e.half) word = "half-" + word;
  return word;
}

// "Born Josephine Ruth Ellsworth, about 1966": the birth (maiden) name and date.
function bornText(i, name) {
  const as = i.birth_name && i.birth_name !== name && i.birth_name !== i.full_name ? esc(i.birth_name) : "";
  const when = i.born ? `${i.born_approx ? "about " : ""}${esc(fmtPartial(i.born))}` : "";
  return as || when ? `Born ${as}${as && when ? ", " : ""}${when}` : "";
}

function aboutHtml(d, edit, inPanel = false) {
  const i = d.info, bits = [];
  if (i.kind === "pet") bits.push("Pet");
  if (i.kind === "friend") bits.push("Friend of the family");
  if (i.full_name && i.full_name !== d.name) bits.push(`Full name ${esc(i.full_name)}`);
  if (i.nickname) bits.push(`Called ${esc(i.nickname)}`);
  const bornLine = bornText(i, d.name);
  if (bornLine) bits.push(bornLine);
  if (i.other_names) bits.push(`Also known as ${esc(i.other_names.split("; ").join(", "))}`);
  if (i.died) bits.push(`Died ${i.died_approx ? "about " : ""}${esc(fmtPartial(i.died))}`);
  const view = bits.length || i.notes
    ? `<p class="pabout-line">${bits.join(" · ")}</p>${i.notes ? `<p class="pabout-notes">${esc(i.notes)}</p>` : ""}` : "";
  if (!edit) return view ? `<div class="pabout">${view}</div>` : "";
  const viewShown = inPanel ? "" : view;  // the Edit panel: the header already says it
  const sel = (id, opts, v) => `<select id="${id}">${opts.map(([k, t]) => `<option value="${k}"${k === v ? " selected" : ""}>${t}</option>`).join("")}</select>`;
  return `<div class="pabout">${viewShown}
      <details class="pedit" data-keep="about"><summary>${inPanel ? "Details" : bits.length || i.notes ? "Edit details" : `Add details about ${esc(d.name)}`}</summary>
        <div class="pform">
          <label>Is ${sel("p-i-kind", [["person", "a person"], ["pet", "a pet"], ["friend", "a friend (not family)"]], i.kind)}</label>
          <label>Words to use ${sel("p-i-sex", [["", "not set"], ["F", "she (daughter, sister…)"], ["M", "he (son, brother…)"]], i.sex)}</label>
        </div>
        <div class="pform">
          ${nameInputs(i, d.name)}
        </div>
        <div class="pform">
          <label>Maiden name <input id="p-i-birthname" value="${esc(i.birth_name || "")}" placeholder="name at birth, if different" autocomplete="off"></label>
          <label>Nickname <input id="p-i-nickname" value="${esc(i.nickname)}" placeholder="what family calls them" autocomplete="off"></label>
          <label>Other names <input id="p-i-othernames" value="${esc(i.other_names || "")}" placeholder="earlier married names; separate with ;" autocomplete="off"></label>
        </div>
        <p class="muted small">Shown on the site as <b>${esc(d.name)}</b>${state.user.is_admin ? " (change that under Rename or merge)" : ""}.</p>
        <div class="pform">
          ${dateField("p-i-born", "Born", i.born, i.born_approx)}
          ${dateField("p-i-died", "Died", i.died, i.died_approx)}
        </div>
        <div class="pform">
          <label class="pwide">Notes <textarea id="p-i-notes" rows="3">${esc(i.notes)}</textarea></label>
          <button type="button" class="primary" data-p-info-save>Save details</button>
        </div>
        <p class="muted small">Only know the year? Pick "Year only", and tick "about" for a guess. The birth year helps us guess dates and match faces as people grow up.</p>
      </details></div>`;
}

// First, middle and last name. Details saved before these existed have only a
// full name: split it to start from ("Walter Lewis Calloway").
function nameInputs(i, name) {
  let [first, middle, last] = [i.given_name || "", i.middle_name || "", i.surname || ""];
  if (!first && !middle && !last && i.full_name) {
    const w = i.full_name.trim().split(/\s+/);
    first = w[0] || ""; last = w.length > 1 ? w[w.length - 1] : ""; middle = w.slice(1, -1).join(" ");
  }
  const hint = (name || "").trim().split(/\s+/);
  return `<label>First name <input id="p-i-given" value="${esc(first)}" placeholder="${esc(hint[0] || "")}" autocomplete="off"></label>
      <label>Middle name <input id="p-i-middle" value="${esc(middle)}" autocomplete="off"></label>
      <label>Last name <input id="p-i-surname" value="${esc(last)}" placeholder="${esc(hint.length > 1 ? hint[hint.length - 1] : "")}" autocomplete="off"></label>`;
}

// A date that may be only partly known: a calendar for a day, or a month and
// year, or just a year; "about" for a guess. Stored as 1967-05-17, 1967-05 or 1967.
function dateField(id, label, value, approx) {
  const v = value || "";
  const prec = v.length === 10 ? "day" : v.length === 7 ? "month" : v.length === 4 ? "year" : "day";
  const year = v.slice(0, 4), month = v.length >= 7 ? +v.slice(5, 7) : 0;
  const today = new Date().toISOString().slice(0, 10);
  const opt = (k, t) => `<option value="${k}"${k === prec ? " selected" : ""}>${t}</option>`;
  return `<div class="pfield pdate" data-date="${id}"><span>${label}</span><span class="pinline">
      <select id="${id}-prec" data-date-prec="${id}" aria-label="${label}: how much is known">${opt("day", "Exact day")}${opt("month", "Month and year")}${opt("year", "Year only")}</select>
      <input type="date" id="${id}-day" value="${prec === "day" ? esc(v) : ""}" min="1700-01-01" max="${today}" aria-label="${label}"${prec === "day" ? "" : " hidden"}>
      <select id="${id}-mon" aria-label="${label}: month"${prec === "month" ? "" : " hidden"}><option value="">Month</option>${MONTH_NAMES.map((m, n) => `<option value="${String(n + 1).padStart(2, "0")}"${n + 1 === month ? " selected" : ""}>${m}</option>`).join("")}</select>
      <input type="number" id="${id}-yr" class="pyear" value="${prec === "day" ? "" : esc(year)}" min="1700" max="${today.slice(0, 4)}" placeholder="Year" inputmode="numeric" aria-label="${label}: year"${prec === "day" ? " hidden" : ""}>
      <label class="pcheck"><input type="checkbox" id="${id}-about"${approx ? " checked" : ""}> about</label></span></div>`;
}

function dateValue(id) {
  const prec = $(`#${id}-prec`).value, yr = $(`#${id}-yr`).value.trim();
  if (prec === "day") return $(`#${id}-day`).value;
  if (!yr) return "";
  const mon = $(`#${id}-mon`).value;
  return prec === "month" && mon ? `${yr.padStart(4, "0")}-${mon}` : yr;
}

export function dateShowFor(id) {
  const prec = $(`#${id}-prec`).value;
  // Keep what was typed when switching: a day keeps its year and month.
  const day = $(`#${id}-day`).value, yr = $(`#${id}-yr`);
  if (prec !== "day" && day && !yr.value) { yr.value = day.slice(0, 4); $(`#${id}-mon`).value = day.slice(5, 7); }
  $(`#${id}-day`).hidden = prec !== "day";
  $(`#${id}-mon`).hidden = prec !== "month";
  yr.hidden = prec === "day";
}

function familyHtml(d, admin, inPanel = false) {
  const f = d.family;
  const rows = Object.keys(REL).filter(k => f[k] && f[k].length).map(k =>
    `<div class="pfam-row"><span class="pfam-key">${REL[k][0]}</span><span class="pfam-chips">${f[k].map(e =>
        `<span class="pchip"><button type="button" class="link" data-p-person="${esc(e.name)}">${esc(e.name || "Someone")}</button><span class="muted small"> ${esc(relWord(k, e))}</span>${admin && DIRECT.has(k) && !(k === "siblings" && e.family == null) ? `<button type="button" class="pchip-x" data-p-unlink="${esc(e.name)}" data-p-unlink-id="${e.id != null ? e.id : ""}" title="Not ${esc(relWord(k, e))} of ${esc(d.name)}" aria-label="Remove">×</button>` : ""}</span>`).join("")}</span></div>`).join("");
  if (!rows && !admin) return "";
  let add = "";
  if (admin) {
    const partners = f.partners || [];
    add = `<details class="pedit" data-keep="family"><summary>Add a relative</summary>
        <div class="pform">
          <label>Who <input id="p-rel-name" list="people-names" placeholder="Name" autocomplete="off"></label>
          <label>is ${esc(d.name)}'s <select id="p-rel-kind">
            <option value="parent">parent</option><option value="child">child</option>
            <option value="sibling">brother or sister</option><option value="partner">partner or spouse</option></select></label>
          <label>How <select id="p-rel-how"><option value="">—</option><option value="birth">by birth</option>
            <option value="adopted">adopted</option><option value="step">step</option><option value="foster">foster</option></select></label>
          ${partners.length ? `<label>Child's other parent <select id="p-rel-with"><option value="">nobody known</option>${partners.map(p => `<option value="${esc(p.name)}"${partners.length === 1 ? " selected" : ""}>${esc(p.name)}</option>`).join("")}</select></label>` : ""}
          <button type="button" class="primary" data-p-rel-add>Add</button>
        </div>
        ${partners.map(p => `<div class="pform pcouple"><b>${esc(d.name)} and ${esc(p.name)}</b>
          <select id="p-c-kind-${p.family}">${[["", "a couple"], ["married", "married"], ["partners", "partners"], ["divorced", "divorced"], ["separated", "separated"]]
            .map(([v, t]) => `<option value="${v}"${(p.kind || "") === v ? " selected" : ""}>${t}</option>`).join("")}</select>
          <label>since <input id="p-c-since-${p.family}" value="${esc(p.since || "")}" placeholder="year" inputmode="numeric"></label>
          <label>until <input id="p-c-until-${p.family}" value="${esc(p.until || "")}" placeholder="year" inputmode="numeric"></label>
          <button type="button" class="pillbtn" data-p-couple="${p.family}">Save</button></div>`).join("")}
        <p class="muted small">Only parents, children and couples are stored; brothers, grandparents, aunts and cousins follow from them. A new name becomes a person here even if they're on no video.</p>
      </details>`;
  }
  if (inPanel) return `<div class="pfamily"><details class="pedit" data-keep="family-list"${rows ? "" : " hidden"}><summary>Family</summary>${rows}${admin ? `<p class="muted small">Tap × to take someone off ${esc(d.name)}'s family.</p>` : ""}</details>${add}</div>`;
  return `<div class="pfamily"><h3 class="ph3">Family ${rows ? `<button type="button" class="link small" data-p-tree>See the family tree</button>` : ""}</h3>${rows || `<p class="muted small">No family added yet.</p>`}${add}</div>`;
}

// A closer look at one face: the whole picture with the box on it, and where
// its name came from, so a doubtful name can be judged before changing it.
const NAMED_BY = {
  apple: "From Apple Photos (named by hand there)",
  "immich-hand": "Named by hand in Immich",
  immich: "Guessed by Immich's face matching. Nobody has checked it",
  engine: "Guessed by our face matching. Nobody has checked it",
  none: "Not named yet",
};

function namedByText(nb) {
  if (!nb) return "";
  if (nb.how === "site") {
    const when = nb.when ? new Date(nb.when * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "";
    return `Named on this site by ${nb.who}${when ? `, ${when}` : ""}`;
  }
  return NAMED_BY[nb.how] || "";
}

function lookCloser(id) {
  const d = pp.data, f = d && d.faces.find(x => x.id === id);
  if (!f) return;
  const s = state.byId.get(f.scene);
  const onPhoto = f.photo != null;
  const url = onPhoto ? (f.crop ? `/media/photo/${f.photo}/large${f.crop.at != null ? `?t=${f.crop.at}` : ""}` : null)
    : f.still != null ? `/media/frame/${enc(f.scene)}/${f.still}`
    : f.frame_ms != null ? `/media/vframe/${enc(f.scene)}/${f.frame_ms}` : null;
  const who = pp.who.name != null ? d.name : null;
  closeLook();
  const box = document.createElement("div");
  box.className = "plook";
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-label", "Face");
  box.innerHTML = `<div class="plook-card">
      <div class="plook-pic">${url ? `<img alt="" src="${url}"><span class="plook-box"></span>` : `<p class="muted">Found on the video at a moment we don't know yet.</p>`}</div>
      <div class="plook-info">
        ${onPhoto ? `<b>${f.clip ? "A video" : "A photo"}</b>
        <span class="muted small">${f.taken_at ? esc(String(f.taken_at).slice(0, 10)) : "Date unknown"}</span>`
        : `<b>${s ? esc(s.title) : esc(f.scene)}</b>
        <span class="muted small">${s && s.date_label ? esc(s.date_label) + " · " : ""}${fmtDur(faceTime(f))}${f.still != null ? " · still" : " · on the video"}</span>`}
        <span>${esc(f.name || "")}${f.name ? ": " : ""}${esc(namedByText(f.named_by))}</span>
        ${f.fit != null ? `<span class="muted small">${f.fit < ODD_FIT ? "Doesn't look much like their other faces" : f.fit < SURE_FIT ? "Looks somewhat like their other faces" : "Looks like their other faces"} (${Math.round(f.fit * 100)}%)</span>` : ""}
        <span class="plook-btns">
          ${onPhoto ? `<button type="button" class="pillbtn big" data-p-item="photo:${f.photo}">Open the ${f.clip ? "video" : "photo"}</button>`
            : `<button type="button" class="pillbtn big" data-p-go="${esc(f.scene)}" data-t="${faceTime(f)}">Open the video here</button>`}
          ${state.user.can_edit && who && isGuess(f) ? `<button type="button" class="primary" data-p-look-yes="${f.id}">Yes, it's ${esc(who)}</button>` : ""}
          ${state.user.can_edit ? `<button type="button" class="pillbtn big" data-p-look-not="${f.id}">${who ? `Not ${esc(who)}` : "Not the same person"}</button>` : ""}
          <button type="button" class="pillbtn big" data-p-look-close>Close</button>
        </span>
      </div></div>`;
  $("#people").appendChild(box);
  const mark = box.querySelector(".plook-box");
  if (mark) {
    const [x1, y1, x2, y2] = f.box;
    Object.assign(mark.style, { left: `${x1 * 100}%`, top: `${y1 * 100}%`, width: `${(x2 - x1) * 100}%`, height: `${(y2 - y1) * 100}%` });
  }
  box.addEventListener("click", ev => { if (ev.target === box) closeLook(); });
  const close = box.querySelector("[data-p-look-close]");
  if (close) close.focus();
}

export function closeLook() {
  document.querySelectorAll("#people .plook").forEach(el => el.remove());
}

/** renderPerson, keeping what was typed, what was open and where the page was. */
function rerenderPerson() {
  const body = $("#people-body"), keep = body.scrollTop;
  const typed = {};
  // Keep only what was typed and not saved yet: anything still as rendered takes
  // the fresh value from the server (after an Undo, say).
  const edited = el => el.tagName === "SELECT"
    ? el.selectedIndex !== Math.max(0, [...el.options].findIndex(o => o.defaultSelected))
    : el.type === "checkbox" ? el.checked !== el.defaultChecked : el.value !== el.defaultValue;
  body.querySelectorAll("input[id],select[id],textarea[id]").forEach(el => {
    if (edited(el)) typed[el.id] = el.type === "checkbox" ? el.checked : el.value;
  });
  const renameOpen = !!(body.querySelector(".prename") || {}).open;
  const open = new Set([...body.querySelectorAll("details[data-keep]")].filter(el => el.open).map(el => el.dataset.keep));
  renderPerson();
  for (const [id, v] of Object.entries(typed)) {
    const el = $("#" + id);
    if (el) { if (el.type === "checkbox") el.checked = v; else el.value = v; }
  }
  const det = body.querySelector(".prename");
  if (det && renameOpen) det.open = true;
  body.querySelectorAll("details[data-keep]").forEach(el => { if (open.has(el.dataset.keep)) el.open = true; });
  body.scrollTop = keep;
}

export function openSceneAt(sid, t) {
  closePeople();
  openScene(sid);
  const v = $("#video");
  const go = () => { v.currentTime = t; };
  if (t > 0) { if (v.readyState >= 1) go(); else v.addEventListener("loadedmetadata", go, { once: true }); }
}

function peopleToast(text, batch) {
  $("#people-msg").innerHTML = `${esc(text)}${batch ? ` <button type="button" class="link" data-p-undo="${esc(batch)}">Undo</button>` : ""}`;
}

async function peopleChange(path, body, done) {
  const session = pp.session;
  let res;
  try { res = await api(path, { method: "POST", body }); }
  catch (e) { $("#people-msg").textContent = e.message; return false; }  // (nothing changed)
  replaceOthers(res.others);
  if (res.items_changed) loadItems();  // a rename reached documents: their names too
  pp.dirty = true; pp.grouped = false;
  await loadPeople();
  if (session !== pp.session) return;
  const before = pp.who;
  const said = done(res);  // (null: the page shows the answer itself)
  if (said == null) $("#people-msg").textContent = "";
  else { pp.done = null; pp.fresh = new Set(); peopleToast(said, res.batch); }
  if (res.batch && res.next) pp.undoTo[res.batch] = before;  // Undo goes back there
  const next = res.toList ? null : (res.next || pp.who);
  if (!next) {
    if (res.batch && before) pp.undoTo[res.batch] = before;
    pp.session++; pp.who = pp.want = null; renderPeople(); syncAddress(); return;
  }
  const shown = await openPerson(next, true, true);
  // They're gone (every face moved away): Undo should bring us back to them.
  if (!shown && res.batch && before) pp.undoTo[res.batch] = before;
}

setup.push(() => {
  $("#people-open").addEventListener("click", () => openPeople());
  document.addEventListener("click", ev => {
    if (ev.target.closest && ev.target.closest("[data-people-all]")) closeFilters(() => openPeople());
  });
  $("#people-close").addEventListener("click", closePeople);
  $("#people-back").addEventListener("click", () => {
    // One of the faces with no name goes back to those; anyone else, and those, to everyone.
    const on = pp.who || pp.want;
    pp.tab = !on || on.name != null ? "named" : pp.tab === "named" ? "unknown" : pp.tab;
    pp.session++; pp.who = pp.want = null; closeLook(); $("#people-msg").textContent = ""; renderPeople(); syncAddress();
  });

  $("#people").addEventListener("input", ev => {
    if (ev.target.id === "people-q") {
      pp.q = ev.target.value; pp.limit = 120;
      const pos = ev.target.selectionStart;
      renderPeople();
      const q = $("#people-q"); q.focus(); q.setSelectionRange(pos, pos);
    } else if (ev.target.id === "p-rename") {
      const v = ev.target.value.trim().toLowerCase(), d = pp.data;
      // Someone has that name already: the same person (a merge), or someone else
      // of the name (two people, told apart by birth year).
      const same = calledLike(v, d.name);
      const other = same.find(p => p.name.toLowerCase() === v) || (same.length === 1 ? same[0] : null);
      const merge = $("[data-p-rename]"), apart = $("[data-p-rename-apart]");
      merge.textContent = other ? `Same person: merge into ${other.name}` : same.length ? "Pick which one above" : "Rename";
      merge.disabled = !other && same.length > 0;
      apart.hidden = !same.length;
      if (same.length) { apart.dataset.pRenameApart = plainName(same[0]); apart.textContent = `Someone else called ${plainName(same[0])}`; }
      $("#p-rename-note").textContent = other
        ? `Same person: ${d.name} and ${other.name} become one, called ${other.name}. Someone else: both stay, two people of one name, told apart by birth year.`
        : same.length ? `${same.map(p => p.name).join(" and ")} are called that. Type one of them in full to merge, or keep ${d.name} as someone else of the name.` : "";
    } else if (ev.target.id === "p-new-name") {
      pp.adding = true;
      const same = calledLike(ev.target.value);
      $("#p-new-note").textContent = same.length
        ? `There is ${same.map(p => p.name).join(" and ")} already. Add adds someone else called ${plainName(same[0])}; a birth year tells them apart.` : "";
    }
  });

  $("#people").addEventListener("keydown", ev => {
    if (ev.key === "Escape" && document.querySelector("#people .plook")) {
      ev.preventDefault(); ev.stopImmediatePropagation(); closeLook(); return;
    }
    if (ev.key !== "Enter") return;
    const id = ev.target.id;
    const btn = id === "p-name" ? "[data-p-name]" : id === "p-move" ? "[data-p-move]" : id === "p-rename" ? "[data-p-rename]"
      : id === "p-new-name" || id === "p-new-born" ? "[data-p-new]" : null;
    if (btn && $(btn)) { ev.preventDefault(); $(btn).click(); }
  });

  $("#people").addEventListener("click", ev => {
    const t = ev.target.closest("button");
    if (!t) return;
    const d = pp.data, ds = t.dataset;
    if (ds.pTab) { pp.tab = ds.pTab; pp.limit = 120; pp.q = ""; $("#people-body").scrollTop = 0; renderPeople(); syncAddress(); return; }
    if (ds.pTreeAll !== undefined) { openTree(); return; }
    if (ds.pMore !== undefined) { pp.limit += 240; renderPeople(); return; }
    if (ds.pSmall !== undefined) { pp.showSmall = !pp.showSmall; renderPeople(); return; }
    if (ds.pNew !== undefined) {
      const name = $("#p-new-name").value.trim(), born = partialDate($("#p-new-born").value);
      if (!name) { $("#p-new-name").focus(); return; }
      if (!born) { $("#p-new-note").textContent = "A birth date is a year (1967), a month (May 1967) or a day (5/17/1967)."; $("#p-new-born").focus(); return; }
      pp.adding = false;
      peopleChange("/api/people/new", { name, born: born.date, born_approx: born.about }, r => { r.next = { name: r.name }; return `Added ${r.name}`; });
      return;
    }
    if (ds.pName !== undefined && t.classList.contains("pcard")) { openPerson({ name: ds.pName }); return; }
    if (ds.pGroup) { openPerson({ group: +ds.pGroup }); return; }
    if (ds.pLoose !== undefined) { openPerson({ loose: true }); return; }
    if (ds.pGo) {
      // From a person's videos: Next goes through them all (not only the ones shown).
      if (t.closest(".pvids, .pchapters") && d && d.videos) setPlayList(d.videos, d.name ? `in ${d.name}'s videos` : "in these videos");
      else setPlayList(null);
      openSceneAt(ds.pGo, +ds.t || 0); return;
    }
    if (ds.pItem) { closeLook(); showItem(ds.pItem); return; }
    if (ds.pPerson !== undefined) { closeLook(); openPerson({ name: ds.pPerson }); return; }
    if (ds.pTree !== undefined) { openTree(pp.data && pp.data.name); return; }
    if (ds.pManage !== undefined) { pp.manage = !pp.manage; rerenderPerson(); return; }
    if (ds.pPics !== undefined) {
      pp.pics = !pp.pics; pp.picsFor = pp.picsData = null;
      rerenderPerson();
      if (pp.pics) loadPictures(pp.data.name);
      return;
    }
    if (ds.pPic !== undefined || ds.pPicAuto !== undefined) {
      const d = pp.data, face = ds.pPic !== undefined ? +ds.pPic : null;
      if (face != null && pp.picsData && face === pp.picsData.chosen) return;
      t.disabled = true;
      peopleChange("/api/people/picture", { ...me(d), face }, r => {
        pp.pics = false; pp.picsFor = pp.picsData = null;
        if (r.cover && pp.data) pp.data.cover = r.cover;  // shown now; the page reloads next
        rerenderPerson();
        return r.batch ? (face != null ? `${d.name} has a new picture.` : `The site chooses ${d.name}'s picture again.`)
          : "That is their picture already.";
      }).then(ok => { if (ok === false) t.disabled = false; });
      return;
    }
    if (ds.pInfoSave !== undefined) {
      const v = id => $("#" + id);
      const parts = { given_name: v("p-i-given").value, middle_name: v("p-i-middle").value,
        surname: v("p-i-surname").value };
      const born = dateValue("p-i-born");
      peopleChange("/api/people/info", {
        ...me(d), kind: v("p-i-kind").value, ...parts,
        ...(Object.values(parts).some(x => x.trim()) ? {} : { full_name: "" }),
        nickname: v("p-i-nickname").value, birth_name: v("p-i-birthname").value,
        other_names: v("p-i-othernames").value, born,
        born_approx: v("p-i-born-about").checked, died: dateValue("p-i-died"),
        died_approx: v("p-i-died-about").checked, sex: v("p-i-sex").value, notes: v("p-i-notes").value,
      }, r => {
        // (A birth year can change what two people of one name are told apart by.)
        if (r.name && r.name !== d.name) r.next = { name: r.name };
        return r.batch ? `Saved details for ${r.name || d.name}` : "Nothing changed";
      }).then(() => {
        const det = document.querySelector('#people-body details[data-keep="about"]');
        if (det && pp.data && pp.data.info && pp.data.info.born === born) det.open = false;
      });
      return;
    }
    if (ds.pRelAdd !== undefined) {
      const other = $("#p-rel-name").value.trim();
      if (!other) { $("#p-rel-name").focus(); return; }
      const kind = $("#p-rel-kind").value, withEl = $("#p-rel-with");
      const word = { parent: "a parent", child: "a child", sibling: "a brother or sister", partner: "a partner" }[kind];
      peopleChange("/api/people/family", {
        ...me(d), action: kind, other, other_id: idNamed(other), child_kind: $("#p-rel-how").value,
        with: kind === "child" && withEl ? withEl.value : "",
        with_id: kind === "child" && withEl ? idNamed(withEl.value) : null,
      }, () => `Added ${other} as ${word} of ${d.name}`).then(() => {
        const el = $("#p-rel-name");
        if (el && el.value.trim() === other) el.value = "";
      });
      return;
    }
    if (ds.pUnlink !== undefined) {
      peopleChange("/api/people/family", { ...me(d), action: "remove", other: ds.pUnlink, other_id: +t.dataset.pUnlinkId || null },
        () => `${ds.pUnlink} is no longer linked to ${d.name}`);
      return;
    }
    if (ds.pCouple) {
      const fid = +ds.pCouple;
      peopleChange("/api/people/family", {
        ...me(d), action: "couple", family: fid, kind: $(`#p-c-kind-${fid}`).value,
        since: $(`#p-c-since-${fid}`).value.trim(), until: $(`#p-c-until-${fid}`).value.trim(),
      }, r => r.batch ? "Saved" : "Nothing changed");
      return;
    }
    if (ds.pLook) { lookCloser(+ds.pLook); return; }
    if (ds.pLookClose !== undefined) { closeLook(); return; }
    if (ds.pLookYes) {
      closeLook();
      peopleChange("/api/people/assign", { ids: [+ds.pLookYes], ...me(d) }, () => `Confirmed: ${d.name}`);
      return;
    }
    if (ds.pLookNot) {
      closeLook();
      peopleChange("/api/people/reject", { ids: [+ds.pLookNot] }, r =>
        pp.who.name != null ? `Took ${plural(r.rejected, "face")} off ${d.name}` : `Took ${plural(r.rejected, "face")} out of the group`);
      return;
    }
    if (ds.pVideos !== undefined) {
      closePeople(); showOnly({ people: [d.name] }); return;
    }
    if (ds.pYears) { const name = d.name; closePeople(); showOnly({ people: [name], days: [ds.pYears] }); return; }
    if (ds.pWith) { const name = d.name; closePeople(); showOnly({ people: [name, ds.pWith] }); return; }
    if (ds.pFace) {
      newAnswer();
      const id = +ds.pFace;
      if (pp.sel.has(id)) pp.sel.delete(id); else pp.sel.add(id);
      const keepScroll = $("#people-body").scrollTop;
      t.parentElement.classList.toggle("on", pp.sel.has(id));
      t.setAttribute("aria-pressed", String(pp.sel.has(id)));
      updatePeopleBar();
      $("#people-body").scrollTop = keepScroll;
      return;
    }
    if (ds.pVideo || ds.pOpen) {
      if (ds.pOpen) { if (pp.open.has(ds.pOpen)) pp.open.delete(ds.pOpen); else pp.open.add(ds.pOpen); }
      else {
        newAnswer();
        const fs = pp.tiles.get(ds.pVideo) || [];  // (the faces that tile stands for)
        const all = fs.every(id => pp.sel.has(id));
        fs.forEach(id => all ? pp.sel.delete(id) : pp.sel.add(id));
      }
      rerenderPerson();
      return;
    }
    if (ds.pOdd !== undefined || ds.pGuesses !== undefined) {
      newAnswer();
      const fs = d.faces.filter(f => ds.pOdd !== undefined ? isOdd(f, d) : isGuess(f)), all = fs.every(f => pp.sel.has(f.id));
      fs.forEach(f => all ? pp.sel.delete(f.id) : pp.sel.add(f.id));
      rerenderPerson();
      return;
    }
    if (ds.pAll !== undefined || ds.pNone !== undefined) {
      newAnswer();
      pp.sel = new Set(ds.pAll !== undefined ? d.faces.map(f => f.id) : []);
      rerenderPerson();
      return;
    }
    const ids = [...pp.sel];
    if (ds.pElse !== undefined) { const el = $("#p-name"); if (el) { el.focus(); el.scrollIntoView({ block: "center" }); } return; }
    if (ds.pNotfamily !== undefined || ds.pFamily !== undefined) {
      const group = pp.who.group, on = ds.pNotfamily !== undefined;
      const next = on ? nextGroup(group) : null;  // worked out before the list reloads
      peopleChange("/api/people/not-family", { groups: [group], on }, r => {
        faceCache.clear();  // their "Who?" leaves (or returns to) the videos' cast rows
        if (on && next != null) r.next = { group: next };
        else if (on) r.next = null, r.toList = true;
        return on ? "Set aside as not family." : "Brought back: it's in Not named yet again.";
      });
      return;
    }
    if (ds.pConfirm !== undefined) {
      if (!ids.length) return;
      // Only a computer's guess needs a yes: a face somebody named is theirs
      // already. Either way the picks are answered, so they are let go and the
      // message says what happened.
      const guesses = d.faces.filter(f => pp.sel.has(f.id) && isGuess(f)).map(f => f.id);
      const before = ids.length - guesses.length;
      // The answer shows right above the faces (not only at the foot of the
      // screen), and the faces it confirmed move to Confirmed, lit up a moment.
      if (!guesses.length) {
        pp.sel = new Set();
        pp.done = { text: `${ids.length === 1 ? "That face was" : `All ${ids.length} faces were`} already confirmed as ${d.name}. Nothing to change.` };
        $("#people-msg").textContent = "";
        rerenderPerson();
        return;
      }
      t.disabled = true; t.textContent = "Saving…";  // (many faces can take a moment)
      peopleChange("/api/people/assign", { ids: guesses, ...me(d) }, r => {
        pp.sel = new Set();
        pp.fresh = new Set(guesses);
        pp.keep = d.faces.filter(f => pp.fresh.has(f.id)).map(f => ({ ...f, source: "human", locked: true, named_by: { how: "site" } }));
        pp.done = { batch: r.batch, text: `Confirmed: ${plural(guesses.length, "face")} ${guesses.length === 1 ? "is" : "are"} ${d.name}, now under Confirmed.${before ? ` The other ${before} ${before === 1 ? "was" : "were"} confirmed before.` : ""}` };
        return null;
      }).then(ok => { if (ok === false) updatePeopleBar(); });
      return;
    }
    if (ds.pYes !== undefined) {
      if (!ids.length) return;
      const wholeGroup = ids.length === d.total;
      // A whole group answered: on to the next one (Undo comes back here).
      const next = wholeGroup && pp.who.group != null ? nextGroup(pp.who.group) : null;
      peopleChange("/api/people/assign", { ids, name: d.suggest }, r => {
        if (wholeGroup) r.next = next != null ? { group: next } : { name: r.name };
        return `Named ${plural(r.named, "face")}: ${r.name}`;
      });
      return;
    }
    if (ds.pMoreFaces !== undefined) { loadMoreFaces(); return; }
    if (ds.pName !== undefined || ds.pMove !== undefined) {
      const input = $(ds.pName !== undefined ? "#p-name" : "#p-move");
      const name = input.value.trim();
      if (!name) { input.focus(); return; }
      const wholeGroup = pp.who.group != null && ids.length === d.total;
      peopleChange("/api/people/assign", { ids, name }, r => {
        if (wholeGroup) r.next = { name: r.name };
        return `${ds.pMove !== undefined ? "Moved" : "Named"} ${plural(r.named, "face")}: ${r.name}`;
      });
      return;
    }
    if (ds.pNot !== undefined) {
      peopleChange("/api/people/reject", { ids }, r =>
        pp.who.name != null ? `Took ${plural(r.rejected, "face")} off ${d.name}` : `Took ${plural(r.rejected, "face")} out of the group`);
      return;
    }
    if (ds.pRenameApart !== undefined) {
      const name = ds.pRenameApart;
      if (!name) return;
      peopleChange("/api/people/rename", { ...me(d), new: name, apart: true }, r => {
        r.next = { name: r.name }; return `${d.name} is now ${r.name}: someone else of that name`;
      });
      return;
    }
    if (ds.pRename !== undefined) {
      const name = $("#p-rename").value.trim();
      if (!name || name === d.name) return;
      // (A name someone else has: the person the page showed under it.)
      peopleChange("/api/people/rename", { ...me(d), new: name, new_id: idNamed(name) }, r => {
        r.next = { name: r.name }; return `${d.name} is now ${r.name} (${plural(r.videos, "video")} updated)`;
      });
      return;
    }
    if (ds.pUndo) {
      const back = pp.undoTo[ds.pUndo];
      delete pp.undoTo[ds.pUndo];
      newAnswer();  // (the answer it takes back goes at once)
      peopleChange("/api/faces/undo", { batch: ds.pUndo }, r => {
        r.batch = null;
        faceCache.clear();
        if (back) r.next = back;
        return "Undone.";
      }).then(() => { $("[data-p-undo]") && $("[data-p-undo]").remove(); });
    }
  });
});

async function loadMoreFaces() {
  const who = pp.who, d = pp.data, session = pp.session;
  const qs = who.group != null ? `group=${who.group}` : who.loose ? "loose=1" : `name=${enc(who.name)}`;
  let more;
  const from = d.served != null ? d.served : d.faces.length;
  try { more = await api(`/api/person?${qs}&offset=${from}&limit=${pp.faceLimit}`); }
  catch (e) { $("#people-msg").textContent = e.message; return; }
  if (session !== pp.session || pp.data !== d) return;
  const have = new Set(d.faces.map(f => f.id));
  const added = more.faces.filter(f => !have.has(f.id));
  d.faces.push(...added);
  d.served = from + more.faces.length;
  d.total = more.total;
  if (who.group != null) added.forEach(f => pp.sel.add(f.id));  // a group starts all picked
  rerenderPerson();
}

function updatePeopleBar() {
  const n = pp.sel.size;
  const yes = document.querySelector("#people [data-p-yes]");
  if (yes && pp.data) {
    yes.disabled = !n;
    yes.textContent = `Yes, ${pp.data.suggest}${n < pp.data.total ? ` (${n} picked)` : ""}`;
  }
  const confirm = document.querySelector("#people [data-p-confirm]");
  if (confirm && pp.data) { confirm.disabled = !n; confirm.textContent = confirmLabel(n, pp.data.name); }
  document.querySelectorAll("#people [data-p-not],#people [data-p-move],#people [data-p-name]").forEach(b => {
    if (!b.classList.contains("pcard")) b.disabled = !n;
  });
  const nameBtn = document.querySelector("#people .pbar [data-p-name]");
  if (nameBtn) nameBtn.textContent = `Name ${plural(n, "face")}`;
  const count = document.querySelector("#people .pcountsel");
  if (count) count.textContent = `${n} picked`;
  const bar = document.querySelector("#people .pbar");
  if (bar) bar.classList.toggle("empty", !n);
}
