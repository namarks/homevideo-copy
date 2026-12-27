// albums.js: favorites and albums.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { ALBUMS_OF, FACETS, FAVORITES, KIND_LABELS, keyOf } from "./search.js";
import { $, esc, state } from "./core.js";
import { api, fresh } from "./session.js";
import { headings, jumpToTime, refresh, showKind } from "./library.js";
import { isStack, muchOf, secondScans, stackedKeys, stacksOf, topicsOf } from "./stacks.js";
import { seriesOf } from "./articles.js";
import { saveHash, syncAddress } from "./address.js";
import { closeSections, openSection } from "./nav.js";
import { docOpen } from "./documents.js";
import { closePhotoView, openPhotoView } from "./photos.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- favourites and albums ------------------------------------------------------
// A heart is one login's own mark. An album is a named list anyone who may edit
// can make and fill; everyone sees it, with the things in it they may see. Both
// come from GET /api/collections and act as the "Album" filter, so an album has
// an address and combines with every other filter and the search.
export const col = { favorites: new Set(), albums: [], pick: undefined, edit: false, timer: 0 };

export function setCollections(r) {
  col.favorites = new Set(r.favorites || []);
  col.albums = r.albums || [];
  ALBUMS_OF.clear();
  const put = (k, t) => { const l = ALBUMS_OF.get(k); if (l) l.push(t); else ALBUMS_OF.set(k, [t]); };
  for (const k of col.favorites) put(k, FAVORITES);
  for (const a of col.albums) for (const k of a.items) put(k, a.title);
}

/** At the start: the page draws once, with them (none, if they can't be had). ``had``:
 * they are shown already as the browser kept them. Whether there was anything new. */
export async function fetchCollections(had = false) {
  try {
    const r = await fresh("/api/collections", !had);
    if (r) setCollections(r);
    return !!r;
  } catch (e) { return false; /* the library works without them */ }
}

/** After a change, or once the server's answer replaced what the browser kept: everything
 * that shows them follows. ``draw``: how the library is drawn again. */
export function collectionsChanged(draw = refresh) {
  // An album that is gone (deleted, or renamed) is no filter any more.
  const titles = new Set([FAVORITES, ...col.albums.map(a => a.title)]);
  let dropped = false;
  for (const v of [...state.picked.albums]) if (!titles.has(v)) { state.picked.albums.delete(v); dropped = true; }
  draw(dropped);
  paintCollect();
  if (col.pick !== undefined) renderPick();
}

async function reloadCollections() {
  await fetchCollections();
  collectionsChanged();
}

/** [title, how many] for the library's page and Home: favourites first, when there are any.
 * (Stacks of documents stand in the list itself.) */
export function albumRows() {
  const rows = col.favorites.size ? [[FAVORITES, col.favorites.size]] : [];
  return rows.concat(col.albums.filter(a => !isStack(a)).map(a => [a.title, a.items.length]));
}

// ---- documents that belong together (stacks.js) ----------------------------------

/** The stacks there are, for this login. */
export const stacks = () => stacksOf(col.albums, state.items);
/** The stacks any of ``docs`` (rows) stands in. */
export function stacksWith(docs) {
  const keys = new Set(docs.map(x => x.key));
  return stacks().filter(s => s.docs.some(x => keys.has(x.key)));
}
/** A line that leads to a stack. */
export const stackDoor = (s, says = "") => `<button type="button" class="wr-door" data-to-stack="${esc(s.title)}"><span>${says ? `<small>${esc(says)}</small>` : ""}<b>${esc(s.title)}</b><small>${esc(muchOf(s))}</small></span><span aria-hidden="true">›</span></button>`;
/** What to step through from a document opened by itself: a test for those of its stack, or, of one in none, for those in none.
 * (A second scan stands in no list: it comes with what the first one stands among.) */
export function besides(row) {
  const first = (row.scan_of && state.items.find(x => x.kind === "document" && x.mid === row.scan_of)) || row;
  const [stack] = first.key.startsWith("doc:") ? stacksWith([first]) : [], keys = stack ? new Set(stack.docs.map(x => x.key)) : stackedKeys(col.albums);
  const again = secondScans(state.items);
  return x => x.key === row.key || (!again.has(x.id) && keys.has(x.key) === !!stack);
}

/** The album the library is showing, when the Album filter names exactly one. */
export function onlyAlbum() {
  return state.picked.albums.size === 1 ? [...state.picked.albums][0] : null;
}

/** The stack it is showing, if that album is one. */
export function stackShown() {
  const one = onlyAlbum(), a = one && col.albums.find(x => x.title === one);
  return (a && stacksOf([a], state.items)[0]) || null;
}

export function favMark(s) {
  return col.favorites.has(keyOf(s)) ? `<span class="fav-mark" title="One of your favorites" aria-label="Favorite">♥</span>` : "";
}

const favLabel = on => `${on ? "♥" : "♡"}<span class="fav-word"> Favorite</span>`;
function albumLabel(key) {
  const inside = col.albums.filter(a => a.items.includes(key));
  return !inside.length ? (key.startsWith("doc:") ? "Add to a stack" : "Add to album") : inside.length === 1 ? `In “${inside[0].title}”` : `In ${inside.length} ${inside.every(isStack) ? "stacks" : "albums"}`;
}

const albumWord = key => { const n = col.albums.filter(a => a.items.includes(key)).length; return !n ? "Album" : `In ${n} ${n === 1 ? "album" : "albums"}`; };

/** The heart and "Add to album" for one item (a video, photo, document or recipe). */
export const collectHtml = key => `<span class="collect">${favHtml(key)}${state.user.can_edit ? albumHtml(key) : ""}</span>`;
export function favHtml(key) {
  const on = col.favorites.has(key);
  return `<button type="button" class="pillbtn favbtn${on ? " on" : ""}" data-fav="${esc(key)}" aria-pressed="${on}" aria-label="Favorite" title="Your own list: only you see your favorites">${favLabel(on)}</button>`;
}
/** The same two as pictures with a word under them (the video page). */
export function collectIcons(key) {
  const on = col.favorites.has(key);
  return `<button type="button" class="vact favbtn${on ? " on" : ""}" data-fav="${esc(key)}" aria-pressed="${on}" title="Your own list: only you see your favorites"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M12 20C5 15 3 11 4 8c1-4 6-4 8 0 2-4 7-4 8 0 1 3-1 7-8 12Z"/></svg>Favorite</button>${state.user.can_edit
    ? `<button type="button" class="vact" data-album-add="${esc(key)}"><svg aria-hidden="true" viewBox="0 0 24 24"><path d="M4 7h11v11H4zM8 4h12v11M9.500 10v5M7 12.500h5"/></svg><span data-album-t>${esc(albumWord(key))}</span></button>` : ""}`;
}
export const albumHtml = key => `<button type="button" class="pillbtn" data-album-add="${esc(key)}">${esc(albumLabel(key))}</button>`;

/** The buttons already on the page, after a change. */
function paintCollect() {
  for (const b of document.querySelectorAll("[data-fav]")) {
    const on = col.favorites.has(b.dataset.fav);
    b.classList.toggle("on", on); b.setAttribute("aria-pressed", String(on)); if (!b.classList.contains("vact")) b.innerHTML = favLabel(on);
  }
  for (const b of document.querySelectorAll("[data-album-add]")) {
    const word = b.querySelector("[data-album-t]");
    if (word) word.textContent = albumWord(b.dataset.albumAdd); else b.textContent = albumLabel(b.dataset.albumAdd);
  }
}

function albumSay(html) {
  clearTimeout(col.timer);
  $("#album-msg").innerHTML = html;
  if (html) col.timer = setTimeout(() => { $("#album-msg").innerHTML = ""; }, 9000);
}

export function renderAlbumNav() {
  const rows = albumRows(), one = onlyAlbum();
  // Beside the kinds, over the library's page: the albums there are, and a way to start one.
  $("#nav-albums").innerHTML = (rows.length ? `<span class="lib-albums-h">Albums</span>` : "")
    + rows.map(([t, n]) => `<button type="button" class="lib-album${one === t ? " on" : ""}" data-album="${esc(t)}" aria-pressed="${one === t}"><span>${t === FAVORITES ? "♥ " : ""}${esc(t)}</span><small>${n.toLocaleString()}</small></button>`).join("")
    + (state.user.can_edit ? `<button type="button" class="lib-album lib-album-new" data-album-new>+ New album</button>` : "");
}

/** Above the grid while one album is shown: what it is, and for whoever made it
 * (or an admin) its name, its words and deleting it. */
export function renderAlbumHead() {
  const el = $("#album-head"), one = onlyAlbum();
  const a = one && one !== FAVORITES ? col.albums.find(x => x.title === one) : null;
  if (!one || state.home || (one !== FAVORITES && !a)) { el.hidden = true; el.innerHTML = ""; el.dataset.album = ""; col.edit = false; return; }
  el.hidden = false;
  if (one === FAVORITES) {
    el.dataset.album = "";
    el.innerHTML = `<h2>♥ Favorites</h2><p class="muted">What you marked with a heart. Only you see this list.</p>`;
    return;
  }
  if (col.edit && a.mine) {
    if (el.dataset.album === String(a.id) && el.querySelector("form")) return;  // being typed in
    el.innerHTML = `<form class="album-form" id="album-form">
        <label>Name <input name="title" maxlength="80" required value="${esc(a.title)}" autocomplete="off"></label>
        <label>What it is <textarea name="description" rows="2" maxlength="2000">${esc(a.description || "")}</textarea></label>
        <span class="album-btns"><button type="submit">Save</button><button type="button" class="link" data-album-cancel>Cancel</button></span>
        <p class="login-error" id="album-form-msg" role="alert"></p></form>`;
  } else {
    col.edit = false;
    const stack = stackShown();
    el.innerHTML = `${stack ? `<button type="button" class="link stack-back" data-stack-back>‹ Documents</button>` : ""}<h2>${esc(a.title)}</h2>${a.description ? `<p class="album-desc">${esc(a.description)}</p>` : ""}
        <p class="muted small">${stack ? esc(muchOf(stack)) : `An album${a.by ? ` by ${esc(a.by)}` : ""}`}${a.mine ? ` · <button type="button" class="link" data-album-edit>Rename or describe</button> · <button type="button" class="link" data-album-del>${stack ? "Take this stack apart" : "Delete album"}</button>` : ""}</p>
        ${!stack ? "" : stack.kind === "articles" ? frontHtml(stack) : stack.kind === "letters" && state.results.length > 1 ? `<button type="button" class="primary" data-read-all>Read ${state.results.length === stack.count ? "them all" : `these ${state.results.length}`} in order</button>` : ""}`;
    // (As tall as they are many: the page allows no inline styles.)
    for (const b of el.querySelectorAll("[data-tall]")) b.style.setProperty("--tall", `${b.dataset.tall}%`);
  }
  el.dataset.album = String(a.id);
}

// How a stack of articles opens: the series that won something, what the others are about,
// and the years. With a topic picked, or anything else asked, just the topics to change to.
function frontHtml(stack) {
  const topics = topicsOf(stack.docs), on = state.picked.topics;
  const asked = $("#q").value.trim() || FACETS.some(([k]) => k !== "albums" && k !== "kinds" && state.picked[k].size);
  if (asked) {
    const chip = (topic, label, n) => `<button type="button" class="lib-album${topic ? on.has(topic) ? " on" : "" : on.size ? "" : " on"}" data-topic="${esc(topic)}" aria-pressed="${topic ? on.has(topic) : !on.size}"><span>${esc(label)}</span><small>${n.toLocaleString()}</small></button>`;
    return topics.length > 1 ? `<div class="stack-topics" role="group" aria-label="What about">${chip("", "Everything", stack.count)}${topics.map(t => chip(t.topic, t.label, t.count)).join("")}</div>` : "";
  }
  const won = topics.find(t => t.series && t.award), parts = won ? seriesOf(state.items, won.topic) : [];
  const lead = !won ? "" : `<section class="stack-lead"><div><small>${esc(won.award)}</small><h3>${esc(won.topic)}</h3><p>${parts.length} ${parts.length === 1 ? "part" : "parts"}, ${won.from === won.to ? won.from : `${won.from} to ${won.to}`}</p>
      <button type="button" class="primary" data-part="0">Read from the beginning</button></div>
    ${parts.slice(0, 4).map((p, i) => `<button type="button" class="headline" data-part="${i}"><small>${p.article.part ? `Part ${p.article.part}` : esc(p.date_label)}</small><b>${esc(p.title)}</b></button>`).join("")}</section>`;
  const rest = topics.length > 1 ? topics.filter(t => t !== won) : [];
  return `${lead}${rest.length ? `<h3>What they are about</h3><div class="stack-tiles">${rest.map(t =>
    `<button type="button" data-topic="${esc(t.topic)}"><b>${esc(t.label)}</b><small>${esc(muchOf({ ...stack, ...t }))}</small><i>${esc(t.first)}</i></button>`).join("")}</div>` : ""}
    ${yearsHtml()}`;
}
// Each heading of the list below as a bar as tall as it has articles.
function yearsHtml() {
  const list = headings(), most = Math.max(...list.map(h => h.count));
  return list.length < 4 ? "" : `<h3>Every story</h3><div class="stack-years">${list.map((h, i) =>
    `<button type="button" data-jump="${i}" data-tall="${Math.max(6, Math.round(100 * h.count / most))}" aria-label="${esc(`${h.label}: ${h.count}`)}"><i></i><span>${esc(h.label)}</span></button>`).join("")}</div>`;
}

/** The library showing one album (or the favourites), and nothing else asked. */
export function showAlbum(title) {
  closeSections();
  $("#q").value = "";
  for (const [k] of FACETS) state.picked[k].clear();
  state.picked.albums.add(title);
  state.home = false; col.edit = false;
  refresh(); window.scrollTo(0, 0);
}

// A stack, from a document or a person: as it is. From the list (``keep``): what else is
// asked for stays, and a link under a later heading opens it at that time.
function openStack({ toStack, keep, at }) {
  if (docOpen()) closePhotoView();
  if (keep === undefined) return showAlbum(toStack);
  state.picked.kinds.clear(); state.picked.albums = new Set([toStack]);
  state.home = false; col.edit = false;
  refresh(); window.scrollTo(0, 0);
  if (at) jumpToTime(at);
}

setup.push(() => {
  $("#nav-albums").addEventListener("click", ev => {
    const t = ev.target.closest("[data-album]");
    if (t) return showAlbum(t.dataset.album);
    if (ev.target.closest("[data-album-new]")) openPick(null);
  });

  $("#album-head").addEventListener("click", async ev => {
    if (ev.target.closest("[data-stack-back]")) return showKind(KIND_LABELS.document);
    const read = ev.target.closest("[data-read-all], [data-part]");
    if (read) return read.dataset.part ? openPhotoView(seriesOf(state.items, topicsOf(stackShown().docs).find(t => t.series && t.award).topic), +read.dataset.part) : openPhotoView(state.results.slice(), 0);
    const topic = ev.target.closest("[data-topic]");
    if (topic) {
      state.picked.topics = new Set(topic.dataset.topic ? [topic.dataset.topic] : []);
      refresh();
      const now = [...$("#album-head").querySelectorAll("[data-topic]")].find(x => x.dataset.topic === topic.dataset.topic);
      if (now) now.focus({ preventScroll: true });
      return;
    }
    const a = col.albums.find(x => String(x.id) === $("#album-head").dataset.album);
    if (!a) return;
    if (ev.target.closest("[data-album-edit]")) { col.edit = true; renderAlbumHead(); $("#album-form").title.focus(); return; }
    if (ev.target.closest("[data-album-cancel]")) { col.edit = false; $("#album-head").dataset.album = ""; renderAlbumHead(); return; }
    const del = ev.target.closest("[data-album-del]");
    if (!del) return;
    del.disabled = true;
    try { await api(`/api/albums/${a.id}`, { method: "POST", body: { deleted: true } }); }
    catch (e) { del.disabled = false; albumSay(esc(e.message)); return; }
    await reloadCollections();
    albumSay(`${isStack(a) ? `“${esc(a.title)}” is taken apart: its documents stand in the list again.` : `Deleted the album “${esc(a.title)}”. What was in it is untouched.`} <button type="button" class="link" data-album-back="${a.id}" data-title="${esc(a.title)}">Undo</button>`);
  });

  $("#album-head").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target, id = $("#album-head").dataset.album;
    const title = f.title.value.replace(/\s+/g, " ").trim();
    let r;
    try { r = await api(`/api/albums/${id}`, { method: "POST", body: { title, description: f.description.value.trim() } }); }
    catch (e) { $("#album-form-msg").textContent = e.message; return; }
    col.edit = false; $("#album-head").dataset.album = "";
    // The filter (and so the address) names the album: it follows the new name.
    await fetchCollections();
    if (r.album) { state.picked.albums.clear(); state.picked.albums.add(r.album.title); }
    collectionsChanged(); saveHash();
  });

  $("#album-msg").addEventListener("click", async ev => {
    const t = ev.target.closest("[data-album-back]");
    if (!t) return;
    t.disabled = true;
    try { await api(`/api/albums/${t.dataset.albumBack}`, { method: "POST", body: { deleted: false } }); }
    catch (e) { albumSay(esc(e.message)); return; }
    albumSay("");
    await fetchCollections();
    if (col.albums.some(a => a.title === t.dataset.title) && !state.home && !openSection()) showAlbum(t.dataset.title);
    else collectionsChanged();
  });

  // The heart and "Add to album", wherever they are drawn.
  document.addEventListener("click", async ev => {
    const door = ev.target.closest("[data-to-stack]");
    if (door) return openStack(door.dataset);
    const fav = ev.target.closest("[data-fav]");
    if (fav) {
      const key = fav.dataset.fav, on = !col.favorites.has(key);
      // (Not disabled meanwhile: that would take the focus, and with it the
      // photo's own keys, away from where it is.)
      if (fav.dataset.busy) return;
      fav.dataset.busy = "1";
      try { await api("/api/favorites", { method: "POST", body: { item: key, on } }); }
      catch (e) { albumSay(esc(e.message)); return; }
      finally { delete fav.dataset.busy; }
      const list = [...col.favorites].filter(k => k !== key);
      if (on) list.unshift(key);
      setCollections({ favorites: list, albums: col.albums });
      collectionsChanged();
      return;
    }
    const add = ev.target.closest("[data-album-add]");
    if (add) openPick(add.dataset.albumAdd);
  });
});

// The sheet: which albums this one thing is in (tick or untick), or a new album.
// With no item (the side menu's "+ New album") it only makes one.
export function openPick(key) {
  col.opener = document.activeElement;
  col.pick = key;
  $("#apick-new").reset(); $("#apick-msg").textContent = "";
  renderPick();
  $("#apick").hidden = false;
  const first = $("#apick-list input") || $("#apick-new").title;
  first.focus();
  syncAddress();
}

export function closePick() {
  col.pick = undefined;
  $("#apick").hidden = true;
  // Back to where it was opened from (a video or a photo keeps its keys).
  if (col.opener && col.opener.isConnected) col.opener.focus();
  col.opener = null;
  syncAddress();
}

function renderPick() {
  const key = col.pick;
  const what = key && key.startsWith("doc:") ? "stack" : "album";  // (an album of documents is a stack)
  $("#apick-h").textContent = key ? `Add to ${what === "stack" ? "a stack" : "an album"}` : "New album";
  $("#apick-new-h").textContent = `Or start a new ${what}`;
  $("#apick-list").hidden = !key;
  $("#apick-new-h").hidden = !key;
  $("#apick-new button[type=submit]").textContent = key ? "Create and add" : "Create";
  if (!key) return;
  $("#apick-list").innerHTML = [...col.albums].sort((a, b) => (what === "stack" ? isStack(b) - isStack(a) : 0)).map(a =>
    `<label class="apick-row"><input type="checkbox" data-apick="${a.id}"${a.items.includes(key) ? " checked" : ""}> <span>${esc(a.title)}</span><small>${a.items.length.toLocaleString()}</small></label>`).join("")
    || `<p class="muted">There are no ${what}s yet. Name the first one below.</p>`;
}

setup.push(() => {
  $("#apick-list").addEventListener("change", async ev => {
    const box = ev.target.closest("[data-apick]"), key = col.pick;
    if (!box || !key) return;
    box.disabled = true; $("#apick-msg").textContent = "";
    try { await api(`/api/albums/${box.dataset.apick}`, { method: "POST", body: box.checked ? { add: [key] } : { remove: [key] } }); }
    catch (e) { box.checked = !box.checked; box.disabled = false; $("#apick-msg").textContent = e.message; return; }
    await reloadCollections();
  });

  $("#apick-new").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target, key = col.pick;
    const title = f.title.value.replace(/\s+/g, " ").trim();
    $("#apick-msg").textContent = "";
    if (!title) { f.title.focus(); return; }
    let r;
    try { r = await api("/api/albums", { method: "POST", body: { title, description: f.description.value.trim(), items: key ? [key] : [] } }); }
    catch (e) { $("#apick-msg").textContent = e.message; return; }
    f.reset();
    await fetchCollections();
    if (key) { collectionsChanged(); return; }
    closePick();
    if (r.album) showAlbum(r.album.title); else collectionsChanged();
  });

  $("#apick-done").addEventListener("click", closePick);
  $("#apick").addEventListener("click", ev => { if (ev.target === $("#apick")) closePick(); });
  // (Before the video's and the photo's own keys: it is open over them, and no key
  // pressed in it is theirs, or the sheet would be left over another video.)
  document.addEventListener("keydown", ev => {
    if ($("#apick").hidden) return;
    ev.stopPropagation();
    if (ev.key === "Escape") { ev.stopImmediatePropagation(); closePick(); }
  }, true);
});
