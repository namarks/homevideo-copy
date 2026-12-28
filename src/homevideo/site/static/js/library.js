// library.js: loading the library, filtering it and drawing the grid.
// One of the page's files (browser modules, no build step): main.js loads them all.

import {
  ALBUMS_OF, CLUTTER, CLUTTER_KEYS, FACETS, FAVORITES, KIND_LABELS, LOOKS, MONTHS, SEASON_MONTHS, SHARED, coverAt,
  itemKind, itemRow, lookOf, matches, naturalKey, nearly, onlyWritten, parseQuery, photoShown, sceneValues, setSharing, shortNamesOf, typeOf, widerOf
} from "./search.js";
import { $, enc, esc, state } from "./core.js";
import { api, fresh, kept } from "./session.js";
import { faceCache } from "./cast.js";
import { pp } from "./people.js";
import { saveHash, showItem, syncAddress, wantStill } from "./address.js";
import { setMarks } from "./help.js";
import { followItems, recipeUrl, visBadge } from "./photos.js";
import { deep, deepHit, deepLine, deepLookup, momentsChanged, momentsLookup } from "./deep.js";
import { followScene, renderAround, sceneSteps } from "./video.js";
import { favMark, onlyAlbum, renderAlbumHead, renderAlbumNav, setCollections, stackShown, stacks } from "./albums.js";
import { folded, laterThan, muchOf, secondScans } from "./stacks.js";
import { notesOf } from "./reading.js";
import { applyHome } from "./home.js";
import { mp, renderMap } from "./map.js";
import { spanLabel } from "./moments.js";
import { renderSheet } from "./filters.js";
import { inColour } from "./motion.js";
import { renderSuggest } from "./suggest.js";
import { paintPicks, picking, renderShareBar } from "./share.js";
import { sharingChanged } from "./manage.js";
import { setCircle } from "./owners.js";
import { emptyMine, renderMine } from "./mine.js";
import { bestOf, countWords, dateKey, groupAt, hoursOf, inOrder, layoutOf, notInTitle, ofTime, ratioOf, sortFor, spread } from "./layout.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- data ----

/** Draw from what the browser kept of an earlier visit (session.js): whether it had
 * the library. What it kept can be of an older page: anything wrong with it, and the
 * page waits for the server as on a first visit. */
export async function loadKept() {
  const [library, items, albums, people] = await Promise.all(
    ["/api/library", "/api/items", "/api/collections", "/api/people"].map(kept));
  if (!library || !albums || ((library.photos || library.items) && !items)) return false;
  try {
    setCollections(albums);
    state.items = items ? items.items.map(itemRow) : [];
    setLibrary(library);
    if (people) { pp.list = people; pp.old = true; }
    return true;
  } catch (e) {
    state.items = []; state.scenes = []; pp.list = null;
    return false;
  }
}

/** The library as the server has it now. ``had``: it is shown already, as the browser
 * kept it. Whether there was anything new. */
export async function load(had = false) {
  const data = await fresh("/api/library", !had), before = state.byId, items = state.items;
  if (data) setLibrary(data);
  if (data && had) followScene(before);
  // Photos and documents join the same grid, for logins that may see them.
  if (state.photosOn || state.papersOn) loadItems(had); else followItems(items);
  libraryAt = Date.now();
  return !!data;
}

function setLibrary(data) {
  state.aliases = data.aliases || {};
  state.names = data.names || [];
  state.facesOn = !!data.faces;
  state.questionsOn = !!data.questions;
  state.photosOn = !!data.photos;
  state.moviesOn = !!data.movies;
  state.moviesPage = !!data.movies_page;
  state.moviesForAll = !!data.movies_for_all;
  state.uploadsOn = !!data.uploads;
  state.adding = data.adding || null;  // {backed_up, kinds}: this login may add things of their own
  state.icloud = data.icloud || null;  // {can, stopped}: daily copies of someone's iCloud photos
  state.requestsNew = data.requests_new || 0;
  deep.on = !!data.words;
  deep.meaning = !!data.meaning;
  deep.texts = !!data.texts;
  deep.looks = !!data.looks;
  setSharing(data.sharing, state.user.username);
  setCircle(data.circle, state.user.username);
  state.clipMoves = data.clip_moves || [];
  state.recuts = data.recuts || [];
  setMarks(data.label);
  // Added, not hidden: Safari shows hidden <option>s anyway.
  const qopt = $("#label-focus option[value=questions]");
  if (state.questionsOn && !qopt) $("#label-focus").insertAdjacentHTML("afterbegin", '<option value="questions">Family questions</option>');
  else if (!state.questionsOn && qopt) qopt.remove();
  state.papersOn = !!data.items;
  if (!state.photosOn && !state.papersOn) state.items = [];  // none any more (or another login)
  setScenes(data.scenes);
}

/** Draw again after a refresh in the background: as much of the grid as was there, and
 * no jump away from what is being looked at. */
export function redraw(persist = false) {
  const { shown } = state, y = window.scrollY, from = gr.from && gr.groups[gr.from] ? gr.groups[gr.from].label : "";
  refresh(persist);
  sceneSteps();
  if (state.home || !y) return;
  const again = from ? gr.groups.findIndex(g => g.label === from) : -1;
  if (again > 0) startAt(again);
  drawTo(shown);
  window.scrollTo(0, y);
}

let itemsAt = 0, libraryAt = 0;
/** ``quiet``: there are some already (the browser kept them, or this is a look for
 * news back on the tab): drawn again only when something is new, where one was. */
export async function loadItems(quiet = false) {
  let rows;
  try {
    const r = await fresh("/api/items", !quiet);
    itemsAt = Date.now();
    if (r && r.warming) {  // photos still being gathered: ask again
      setTimeout(() => loadItems(quiet), 4000);
      if (quiet && state.items.length) return;  // (what is shown has them)
    }
    state.itemsSettled = !(r && r.warming);
    rows = r && (r.items || []).map(itemRow);
  } catch (e) {
    if (quiet) return;
    state.items = [];
    if (state.itemsSettled === undefined) { state.itemsSettled = false; redraw(); }  // (Home waits for them no longer)
    return;
  }
  if (rows) {
    const before = state.items;
    state.items = rows;
    setScenes(state.scenes);
    momentsChanged();  // (while photos were still being gathered, none was found)
    if (quiet) { redraw(); followItems(before); } else refresh(false);
  }
  renderAround();  // (a video opened before they arrived: the rest of its day)
  // The address named one before they arrived. (Not among them, and no more on
  // their way: showItem stops asking, and the address stops naming it.)
  if (state.wantItem) {
    if (wantStill()) showItem(state.wantItem); else state.wantItem = null;
    syncAddress();
  }
}

setup.push(() => {
  // Documents, photos or recipes added since the page opened (by someone else,
  // or by a script on the server) show up when you come back to the tab.
  document.addEventListener("visibilitychange", () => {
    // Since the last look at the items, or since the page loaded for a login
    // that had none to load then (the first shared document still shows up).
    const since = itemsAt || libraryAt;
    if (document.visibilityState === "visible" && state.user && !state.user.movies_only && since
        && Date.now() - since > 60000) loadItems(true);
  });
});

// The page's own files changed on the server (a deploy) while this tab stayed
// open: say so, once. A reload is enough, since the page names its files by
// version (no "hard reload" needed, which Safari used to).
const PAGE_VERSION = (document.querySelector('meta[name="site-version"]') || {}).content || "";
let versionAt = 0;
async function checkVersion() {
  if (!PAGE_VERSION || Date.now() - versionAt < 60000) return;
  versionAt = Date.now();
  try {
    const r = await fetch("/api/version", { credentials: "same-origin" });
    const v = r.ok ? await r.json() : null;
    if (v && v.static && v.static !== PAGE_VERSION) $("#newver").hidden = false;
  } catch (e) { /* offline or restarting: ask again next time */ }
}
setup.push(() => {
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "visible") checkVersion(); });
  $("#newver-go").addEventListener("click", () => location.reload());
});

export function setScenes(list) {
  momentsChanged();
  state.scenes = list;
  state.byId = new Map(list.map(s => [s.id, s]));
  const all = state.items.length ? list.concat(state.items) : list;
  const count = kind => {
    const m = new Map();
    for (const s of all) for (const v of sceneValues(s, kind)) m.set(v, (m.get(v) || 0) + 1);
    return m;
  };
  const often = count("people");
  state.vocab = {
    people: [...often.keys()], often, aliases: state.aliases,
    occasions: [...count("occasions").keys()], activities: [...count("activities").keys()],
    tapes: [...new Set(list.map(s => s.tape))], kinds: [...count("kinds").keys()],
    areas: [...count("areas").keys()],
  };
  // Everyone to offer when naming someone: the names in use first, then the
  // family tree (and, for admins, everyone with a name), filmed or not.
  state.vocab.names = uniqueNames(state.vocab.people, state.names || []);
  shortNames = shortNamesOf(state.vocab.people);
}

let shortNames = new Map();
export const shortName = name => shortNames.get(name) || name;

/** Names from several lists, each once (first spelling wins, case ignored). */
export function uniqueNames(...lists) {
  const seen = new Map();
  for (const list of lists) for (const p of list || []) {
    const k = p && p.toLowerCase();
    if (k && !seen.has(k)) seen.set(k, p);
  }
  return [...seen.values()];
}

// Other videos a group naming (or its Undo) changed: new People, stale cast.
export function replaceOthers(list) {
  if (!list || !list.length) return;
  for (const s of list) {
    const i = state.scenes.findIndex(x => x.id === s.id);
    if (i >= 0 && !("on_faces" in s)) s.on_faces = state.scenes[i].on_faces;
    if (i >= 0) state.scenes[i] = s;
    faceCache.delete(s.id);
  }
  setScenes(state.scenes);
}

export function replaceScene(s) {
  const i = state.scenes.findIndex(x => x.id === s.id);
  // Edit replies don't carry the admin's "who can see this"; keep what we had.
  if (i >= 0 && !("visibility" in s) && "visibility" in state.scenes[i])
    s.visibility = state.scenes[i].visibility;
  if (i >= 0 && !("on_faces" in s)) s.on_faces = state.scenes[i].on_faces;
  if (i >= 0) state.scenes[i] = s;
  setScenes(state.scenes);
}

// ---- filtering ----

function activeFilters() {
  const f = Object.fromEntries(FACETS.map(([k]) => [k, new Set(state.picked[k])]));
  f.wider = widerOf(state.parsed);
  const text = [];
  for (const p of state.parsed) {
    // (While what nearly fits is shown too, only a phrase in quotes still has to be there.)
    if (p.kind !== "text") f[p.kind].add(p.value); else if (!state.near || !state.near.loose || p.quoted) text.push(p.value);
  }
  return { f, text };
}

/** The order the grid is in: the one chosen, else the one that suits what is shown. */
export function sortMode() { return sortFor(state.sort, activeKinds(), state.picked.albums.size > 0 || state.picked.days.size > 0); }
function activeKinds() {
  return new Set([...state.picked.kinds, ...state.parsed.filter(p => p.kind === "kinds").map(p => p.value)]);
}

/** The events Earlier/Later step through: the current results, oldest first. */
export function chronological() {
  const list = state.results.some(x => x.id === state.open) ? state.results : state.pool;
  return list.filter(x => itemKind(x) === "video").sort((a, b) => (dateKey(a) < dateKey(b) ? -1 : 1));
}

/** Remember the row or list a video was opened from (``ids`` in the order it
 * was shown; ``label`` says what it is, "in On this day"), so Next and Keep
 * playing go on through that list and stop at its end. ``null``: no list. */
export function setPlayList(ids, label = "") {
  const seen = new Set();
  const list = (ids || []).filter(id => {
    const s = state.byId.get(id);
    if (!s || itemKind(s) !== "video" || seen.has(id)) return false;
    seen.add(id); return true;
  });
  state.playList = list.length ? { ids: list, label } : null;
}

/** What Next/Previous and Keep playing go through, for the open video: the
 * list it was opened from while it is in it, else the results by date. */
export function playOrder() {
  const pl = state.playList;
  if (pl && pl.ids.includes(state.open))
    return { list: pl.ids.map(id => state.byId.get(id)).filter(Boolean), label: pl.label, byDate: false };
  const list = chronological();
  return { list, label: `by date${list.length < state.pool.length ? ", in your filters" : ""}`, byDate: true };
}

/** The grid's results as a play list, in the order they are shown. */
export function gridPlayList() {
  const mode = sortMode();
  const order = mode === "tape" ? "tape order" : mode === "new" ? "newest first" : "oldest first";
  const where = state.results.length < state.pool.length ? "in your filters" : "in the library";
  setPlayList(state.results.map(s => s.id), `${where}, ${order}`);
}

const FIRST = { others: 8, photos: 12 };  // of a search, at the top, when there are photos that look like it
const sortScenes = list => inOrder(list, sortMode());

export function refresh(persist = true) {
  state.parsed = parseQuery($("#q").value, state.vocab);
  state.near = null;
  let { f, text } = activeFilters();
  deepLookup(text);
  // A search or a filter is a question for the library, wherever it was asked.
  if (state.home && ($("#q").value.trim() || FACETS.some(([k]) => state.picked[k].size))) state.home = false;
  const showBlank = $("#blank").checked || f.status.has("Blank or noise");
  // "All" is everything: videos, photos, documents and recipes in one grid.
  state.pool = (showBlank ? state.scenes : state.scenes.filter(s => !s.blank)).concat(state.items);
  // Clutter: only when the server filed the photos (admins with --photo-classes).
  state.photoPool = state.items.some(s => s.cls) ? state.pool : null;
  if (state.photoPool) state.pool = state.pool.filter(s => photoShown(s, state.hideCls));
  const again = secondScans(state.items);  // (what was scanned twice stands once: the other is on its page)
  if (again.size) state.pool = state.pool.filter(s => !again.has(s.id));
  $("#sort").value = sortMode();
  // Documents and recipes were not taken anywhere: no map of them.
  const kinds = activeKinds();
  document.body.classList.toggle("no-places", !!stackShown() || (kinds.size > 0 && [...kinds].every(k => k === KIND_LABELS.document || k === KIND_LABELS.recipe)));
  const parts = state.parsed.filter(p => p.kind === "text"), moments = momentsLookup(parts, [...f.people], lookOf($("#q").value, state.parsed));
  state.results = sortScenes(state.pool.filter(s => matches(s, f, text)));
  // What only the text of a document holds comes after what the search is about: a long
  // article says many things in passing. And photos that look like it are a guess: the
  // nearest few stand with the best matches, the others further down.
  const photos = state.results.filter(s => LOOKS.ids.has(s.id)).sort((a, b) => LOOKS.ids.get(a.id) - LOOKS.ids.get(b.id));
  const texts = state.results.filter(s => !LOOKS.ids.has(s.id) && onlyWritten(s, text)), apart = new Set([...photos, ...texts]);
  const others = apart.size ? state.results.filter(s => !apart.has(s)) : state.results;
  state.near = nearly(apart.size ? state.pool.filter(s => !apart.has(s)) : state.pool, f, parts, others.length, moments);
  let best = [], rest = others;
  const loose = !!state.near && state.near.loose;
  if (state.near) {
    best = state.near.best.flatMap(sortScenes);
    rest = sortScenes(state.near.rest);
    state.near = { best: best.length + photos.length + texts.length, rest: rest.length, loose, alike: state.near.alike };
    ({ f, text } = activeFilters());
  }
  const first = photos.length ? FIRST.others : best.length, all = { items: rest };
  // (With nothing that surely fits, only what looks like it: a guess is called one.)
  const some = best.length || (!loose && rest.length) || texts.length ? FIRST.photos : photos.length;
  const top = best.length ? { label: "Best matches", short: "Best" } : { label: "Photos that look like it", short: "Photos" };
  state.sections = [
    { ...top, items: [...best.slice(0, first), ...photos.slice(0, some)] },
    { label: "More like it", short: "More", items: best.slice(first) },
    ...(loose ? [] : [all]),
    { label: "Written in letters and papers", short: "Written", items: texts },
    { label: "More photos that look like it", short: "Photos", items: photos.slice(some) },
    ...(loose ? [all] : []),
  ].filter(x => x.items.length);
  state.results = state.sections.flatMap(x => x.items);
  $("#sort option[value=tape]").disabled = sortMode() !== "tape" && !state.results.some(s => s.tape);
  state.shown = GRID_STEP;
  renderChips();
  // (Photos that only look like it are a guess: with nothing else, nothing fits.)
  renderSuggest(best.length + texts.length > 0 || (!loose && rest.length > 0));
  if (!state.home) renderFacets(f, text);  // (Home stands in place of them: leaving it draws them)
  renderGrid();
  renderAlbumNav(); renderAlbumHead();
  renderMine();
  applyHome();
  if (mp.on) renderMap();
  renderShareBar(); sharingChanged();
  if (persist) saveHash();
}

// ---- rendering ----

export function fmtDur(sec) {
  sec = Math.round(sec);
  const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}` : `${m}:${String(s).padStart(2, "0")}`;
}

function cover(s) { return s.cover; }
export function thumbUrl(s, i) { return `/media/thumb/${enc(s.id)}/${i === undefined ? cover(s) : i}`; }  // (i: a clip's place in the video)

function renderChips() {
  const chips = [];
  for (const p of state.parsed) {
    const kindLabel = p.kind === "text" ? "Words" : FACETS.find(x => x[0] === p.kind)[1];
    chips.push(`<button class="chip parsed" data-remove-parsed="${p.start}-${p.end}" title="From your search: ${esc(kindLabel)}"><small>${esc(kindLabel)}</small> ${esc(p.label)} <span aria-hidden="true">×</span></button>`);
  }
  for (const [kind, label] of FACETS) {
    // (One kind of thing is a place in the menu, lit there: no chip says it again.)
    if (kind === "kinds" && state.picked.kinds.size === 1) continue;
    if (kind === "mine" || (["topics", "albums"].includes(kind) && stackShown())) continue;  // (nor for My things or a stack: they have their own heading)
    for (const v of state.picked[kind]) {
      chips.push(`<button class="chip" data-unpick="${esc(kind)}" data-value="${esc(v)}"><small>${esc(label)}</small> ${esc(kind === "days" ? daysLabel(v) : v)} <span aria-hidden="true">×</span></button>`);
    }
  }
  if (chips.length) chips.push(`<button class="link" id="clear">Clear all</button>`);
  $("#chips").innerHTML = chips.join("");
  $("#chips").hidden = !chips.length;
}

function daysLabel(v) {
  if (/^\d{2}-\d{2}$/.test(v)) return `${MONTHS[+v.slice(0, 2) - 1]} ${+v.slice(3)}, any year`;
  const [a, b = a] = v.split("..");
  if (/^\d{4}$/.test(a) && /^\d{4}$/.test(b)) return a === b ? a : `${a} – ${b}`;
  return /^\d{4}-\d{2}-\d{2}$/.test(a) && /^\d{4}-\d{2}-\d{2}$/.test(b) ? spanLabel(a, b) : v;
}

// The filters as a few questions, each a button with its lists under it.
const MENUS = [["people", "People", ["people"]], ["when", "When", ["decades", "years", "seasons", "days"]],
  ["areas", "Where", ["areas"]], ["what", "What", ["occasions", "activities", "topics", "albums"]],
  ["more", "More", ["tapes", "shared", "status"]]];

function renderFacets(f, text) {
  const lists = new Map();  // kind -> its list, as HTML ("" = nothing to choose from)
  for (const [kind, label] of FACETS) {
    if (kind === "mine") continue;  // (the menu and the top of the page have it: mine.js)
    if (kind === "days") continue;  // (asked for from Home: a trip, this day in past years)
    const counts = new Map();
    for (const s of state.pool) {
      if (!matches(s, f, text, kind)) continue;
      for (const v of sceneValues(s, kind)) counts.set(v, (counts.get(v) || 0) + 1);
    }
    for (const v of f[kind]) if (!counts.has(v)) counts.set(v, 0);
    if (kind === "kinds") { renderKinds(f, counts); continue; }  // the tabs over the page
    lists.set(kind, counts.size ? facetList(kind, label, counts, f) : "");
  }
  const html = [];
  for (const [key, label, kinds] of MENUS) {
    const body = kinds.map(k => lists.get(k)).join("") + (key === "more" ? leftOut(f, text) : "");
    if (!body) continue;
    const n = kinds.reduce((t, k) => t + f[k].size, 0);
    const on = n > 0 || (key === "more" && (state.hideCls.size < CLUTTER_KEYS.length || $("#blank").checked));
    const open = state.openFacet === key;
    // (In a phone's sheet the row has room to say what is picked.)
    const picked = kinds.flatMap(k => [...f[k]].map(v => (k === "days" ? daysLabel(v) : v))).join(", ");
    html.push(`<div class="fdrop"><button type="button" class="fbtn${on ? " on" : ""}" data-fopen="${key}" aria-expanded="${open}">${label}${n > 1 ? `<i> (${n})</i>` : ""} <small>${esc(picked)}</small><span aria-hidden="true">&#9662;</span></button><section class="fpop"${open ? "" : " hidden"}>${body}</section></div>`);
  }
  $("#facets").innerHTML = html.join("");
  filterPeopleFacet();
  renderSheet(f);
}

const sharedRank = v => (SHARED.includes(v) ? SHARED.indexOf(v) : SHARED.length);

function facetList(kind, label, counts, f) {
  const html = [`<div class="facet"><h3>${esc(label)}</h3>`];
  const entries = [...counts.entries()];
  if (kind === "years" || kind === "decades") entries.sort((a, b) => a[0] < b[0] ? -1 : 1);
  else if (kind === "tapes") entries.sort((a, b) => naturalKey(a[0]) < naturalKey(b[0]) ? -1 : 1);
  else if (kind === "seasons") entries.sort((a, b) => Object.keys(SEASON_MONTHS).indexOf(a[0]) - Object.keys(SEASON_MONTHS).indexOf(b[0]));
  else if (kind === "shared") entries.sort((a, b) => sharedRank(a[0]) - sharedRank(b[0]) || (a[0] < b[0] ? -1 : 1));
  else entries.sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : 1));
  if (kind === "people") {
    // There may be hundreds: the most-filmed few, a search box for the rest,
    // and the People page for everyone.
    if (entries.length > PEOPLE_TOP) {
      html.push(`<input class="facet-find" id="people-find" type="search" placeholder="Find a person" autocomplete="off" aria-label="Find a person" value="${esc(state.peopleFind || "")}">`);
    }
    html.push(`<div class="opts" id="people-opts">`);
    entries.forEach(([v, n], i) => {
      const on = f[kind].has(v);
      html.push(`<button class="opt${on ? " on" : ""}" data-pick="people" data-value="${esc(v)}" data-rank="${i}" aria-pressed="${on}"${n || on ? "" : " disabled"}><span>${esc(v)}</span><em>${n.toLocaleString()}</em></button>`);
    });
    html.push(`</div><p class="muted small" id="people-none" hidden>Nobody by that name here.</p>
        <button class="link more" data-people-all>See all people${entries.length > PEOPLE_TOP ? ` (${entries.length})` : ""}</button></div>`);
    return html.join("");
  }
  const limit = kind === "tapes" || kind === "areas" ? 12 : 99;
  const compact = kind === "years" || kind === "tapes" || kind === "decades" || kind === "seasons";
  const showAll = state.expanded.has(kind);
  html.push(`<div class="${compact ? "opts compact" : "opts"}">`);
  for (const [v, n] of showAll ? entries : entries.slice(0, limit)) {
    const on = f[kind].has(v);
    html.push(`<button class="opt${on ? " on" : ""}" data-pick="${esc(kind)}" data-value="${esc(v)}" aria-pressed="${on}"${n || on ? "" : " disabled"}><span>${esc(v)}</span><em>${n.toLocaleString()}</em></button>`);
  }
  html.push("</div>");
  if (entries.length > limit) {
    html.push(`<button class="link more" data-expand="${kind}">${showAll ? "Show fewer" : `Show all ${entries.length}`}</button>`);
  }
  html.push("</div>");
  return html.join("");
}

/** How many photos were filed as each kind of clutter, of what is asked for now. */
function clutterCounts(f, text) {
  const counts = new Map(CLUTTER_KEYS.map(k => [k, 0]));
  let photos = 0;
  for (const s of state.photoPool || []) {
    if (itemKind(s) !== "photo" || !matches(s, f, text)) continue;
    photos++;
    if (counts.has(s.cls)) counts.set(s.cls, counts.get(s.cls) + 1);
  }
  return { counts, photos };
}

// What the grid leaves out by itself, under "More": repeats, screenshots and other
// clutter among the photos (where the server filed them), blank stretches of tape.
function leftOut(f, text) {
  const parts = [];
  const { counts, photos } = clutterCounts(f, text);
  if (photos) {
    const hidden = state.hideCls;
    parts.push(...CLUTTER.map(([k, w]) => {
      const off = hidden.has(k), c = counts.get(k);
      return `<button class="opt${off ? "" : " on"}" data-clutter="${esc(k)}" aria-pressed="${!off}"${c || !off ? "" : " disabled"}><span>${off ? "Show" : "Showing"} ${esc(w)}</span><em>${c.toLocaleString()}</em></button>`;
    }));
  }
  const blanks = state.scenes.filter(s => s.blank && matches(s, f, text)).length, showing = $("#blank").checked;
  if (blanks || showing)
    parts.push(`<button class="opt${showing ? " on" : ""}" data-blank aria-pressed="${showing}"><span>${showing ? "Showing" : "Show"} blank tape</span><em>${blanks}</em></button>`);
  if (!parts.length) return "";
  return `<div class="facet"><h3>Left out unless you ask</h3><div class="opts">${parts.join("")}</div>${photos
    ? `<button class="link more" data-clutter-all="${state.hideCls.size ? "show" : "hide"}">${state.hideCls.size ? "Show every photo" : "Leave the clutter out again"}</button>` : ""}</div>`;
}

// What kind of thing: tabs over the library's page, and at the top of the filters: Everything first, what one looks at, then what one reads.
const KIND_ORDER = [KIND_LABELS.photo, KIND_LABELS.video, KIND_LABELS.document, KIND_LABELS.recipe];
const kindWord = label => !label ? "Everything" : label === KIND_LABELS.document ? "Letters and papers" : label;
function renderKinds(f, counts) {
  // Every kind the library has stays listed (a filter can bring its count to 0).
  const all = new Set([...(state.vocab.kinds || []), ...counts.keys(), ...f.kinds]);  // (none yet while the library is still on its way)
  const have = [...all].map(v => [v, counts.get(v) || 0])
    .sort((a, b) => KIND_ORDER.indexOf(a[0]) - KIND_ORDER.indexOf(b[0]));
  const one = f.kinds.size === 1 ? [...f.kinds][0] : !f.kinds.size && stackShown() ? KIND_LABELS.document : null;  // (a stack is a place in Documents)
  const total = have.reduce((t, [, n]) => t + n, 0);
  const inStack = !!stackShown();  // (a stack has only its own to count, and the tabs lead out of it)
  const rows = [["", kindWord(""), inStack ? null : total, !one && !f.kinds.size]];  // [value, label, count, on]
  if (have.length > 1) for (const [v, n] of have) rows.push([v, kindWord(v), inStack ? null : n, one === v]);
  const item = (cls, [value, label, n, on]) => `<button type="button" class="${cls}${on ? " on" : ""}" data-kind-tab="${esc(value)}" aria-pressed="${on}"><span>${esc(label)}</span>${n === null ? "" : `<small>${n.toLocaleString()}</small>`}</button>`;
  // The same choice twice: tabs over the library's page, chips in a phone's Filters.
  $("#nav-kinds").innerHTML = rows.map(r => item("lib-kind", r)).join("");
  $("#kinds").innerHTML = rows.map(r => item("kind", r)).join("");
  $("#kinds").hidden = rows.length < 2;
  // (My things has its own heading and its own three tabs.)
  $("#nav-kinds").hidden = rows.length < 2 || f.mine.size > 0;
}

// Show one kind (or, with "", what the library shows by itself). Kind words
// typed in the search ("documents", "photos") go: cut right to left from the
// raw text so earlier positions still hold, then tidy once.
export function showKind(label) {
  let q = $("#q").value;
  for (const p of state.parsed.filter(x => x.kind === "kinds").sort((a, b) => b.start - a.start))
    q = q.slice(0, p.start) + q.slice(p.end);
  $("#q").value = q.replace(/\s+/g, " ").trim();
  state.picked.kinds.clear();
  if (label) state.picked.kinds.add(label);
  if (stackShown()) { state.picked.albums.clear(); state.picked.topics.clear(); }  // (a stack is all documents: picking a kind leaves it)
  state.home = false;
  refresh(); window.scrollTo(0, 0);
}

/** Take away every filter and the search. */
export function clearAll() {
  $("#q").value = "";
  for (const [k] of FACETS) state.picked[k].clear();
  refresh();
}

/** The library with only these filters on ("days", "decades"...), from the top. */
export function showOnly(picked) {
  $("#q").value = "";
  for (const [k] of FACETS) state.picked[k] = new Set(picked[k] || []);
  state.home = false;
  refresh(); window.scrollTo(0, 0);
}

// The sidebar's People: the top few (and anyone picked), or whoever matches the box.
const PEOPLE_TOP = 8;
function filterPeopleFacet() {
  const box = $("#people-opts");
  if (!box) return;
  const q = (state.peopleFind || "").trim().toLowerCase();
  let shown = 0;
  box.querySelectorAll(".opt").forEach(b => {
    const name = b.dataset.value.toLowerCase();
    const hit = q ? (name.includes(q) || name.split(/\s+/).some(w => w.startsWith(q))) && shown < 30
      : +b.dataset.rank < PEOPLE_TOP || b.classList.contains("on");
    b.hidden = !hit;
    if (hit) shown++;
  });
  $("#people-none").hidden = !q || shown > 0;
}

setup.push(() => {
  document.addEventListener("input", ev => {
    if (ev.target.id !== "people-find") return;
    state.peopleFind = ev.target.value;
    filterPeopleFacet();
  });
});

/** Who is in it and where, for the top of a card: first names (the full name when
 * two people share one), at most three and a count, then the town. */
export function whoWhere(s) {
  const names = s.people.map(shortName);
  const who = names.length > 3 ? `${names.slice(0, 3).join(", ")} +${names.length - 3}` : names.join(", ");
  const where = s.area ? s.area.split(",")[0].trim() : "";
  const line = [who, where].filter(Boolean).join(" · ");
  return line ? `<div class="who" title="${esc(s.people.join(", "))}">${esc(line)}</div>` : "";
}

// A video's card: what it is, then who is in it that the title doesn't say, then when.
function card(s) {
  const note = (s.comments || []).length ? ` · 💬 ${s.comments.length}` : "";
  const hit = deepHit(s);
  return `<a class="card" href="#scene=${enc(s.id)}" data-open="${esc(s.id)}"${hit && hit.at ? ` data-at="${hit.at}"` : ""}>
      <div class="thumb"><img loading="lazy" decoding="async" src="${thumbUrl(s)}" alt=""><span class="dur">${fmtDur(s.duration)}</span>${favMark(s)}${visBadge(s, true)}</div>
      <div class="card-text"><div class="title">${esc(s.title)}</div>${whoWhere({ ...s, people: notInTitle(s.people, s.title) })}${deepLine(hit)}
      <div class="when${s.year ? "" : " unknown"}">${esc(s.date_label)}${note}</div></div></a>`;
}

setup.push(() => {
  // A picture that can't be made (a PDF with no converter, a file gone) is just left
  // out; the page's CSP allows no inline onerror, so one listener catches them all.
  document.addEventListener("error", ev => {
    if (ev.target instanceof HTMLImageElement && ev.target.hasAttribute("data-drop-broken"))
      ev.target.remove();
  }, true);
});

/** A card for any item of the library (the grid's, and a map pin's list). */
export function cardOf(s, form = "") {
  if (s.stack) return stackCard(s);
  if (form === "rows") return headlineRow(s);
  if (form === "letters") return letterRow(s);
  return itemKind(s) === "video" ? card(s) : form === "tiles" ? tile(s) : itemCard(s);
}

// A photo (or a phone's video) in the grid: the picture in its own shape, nothing cut
// off and nothing under it. Who, where and when show over it under the pointer; what
// the family wrote, and what a search found in it, always.
function tile(s) {
  const hit = deepHit(s), says = !!(s.caption || hit);
  const words = [s.clip ? "Video" : "Photo", s.caption || s.title, s.people.join(", "), s.area, s.date_label].filter(Boolean).join(", ");
  return `<a class="card item-card tile${says ? " says" : ""}" href="#" data-open-item="${esc(s.id)}"${s.clip && hit && hit.at ? ` data-at="${hit.at}"` : ""} data-r="${ratioOf(s)}" aria-label="${esc(words)}">
      <div class="thumb"><img loading="lazy" decoding="async" src="/media/photo/${s.mid}/thumb${coverAt(s)}" alt=""${inColour(s)} data-drop-broken>${s.clip ? `<span class="kind-tag">▶ Video</span>` : ""}${favMark(s)}${visBadge(s, true)}</div>
      <div class="card-text">${s.caption ? `<div class="title cap">${esc(s.caption)}</div>` : s.title ? `<div class="title">${esc(s.title)}</div>` : ""}${deepLine(hit)}<div class="more-of">${whoWhere(s)}<div class="when${s.year ? "" : " unknown"}">${esc(s.date_label)}</div></div></div></a>`;
}

/** A document whose files have no picture to show: a Word file and the like. */
export const noPicture = d => !!(d.files && d.files.length) && !d.files.some(f => /pdf|^image\//.test(f.mime));
/** What such a file is, in a word. */
export const fileWord = name => ({ doc: "Word", docx: "Word", pages: "Pages", xls: "Excel", xlsx: "Excel", numbers: "Numbers", ppt: "PowerPoint", pptx: "PowerPoint", key: "Keynote", txt: "Text", rtf: "Text" }[(/\.([a-z]+)$/i.exec(name) || [])[1]?.toLowerCase()] || "Document");

// Any other item: a document's page, a recipe; and a photo among a map pin's cards.
/** An article is shown by its headline, as the paper had it, until a picture or PDF of the page is there. */
const headline = d => !!d.article && noPicture(d);
/** What stands for a document on a card: its first page, its headline, or what kind of file it is. */
export const docPicture = d => (headline(d) ? `<span class="headline"><small>${esc(d.article.paper || "Article")}</small><b>${esc(d.title)}</b>${d.article.page ? `<i>Page ${esc(d.article.page)}</i>` : ""}</span>`
  : noPicture(d) ? `<span class="recipe-blank doc-blank">${esc(fileWord(d.files[0].name))}</span>` : `<img loading="lazy" decoding="async" src="/media/item/${d.mid}/thumb" alt="" data-drop-broken>`);

export function itemCard(s, cls = "", attr = "data-open-item") {
  const kind = itemKind(s), doc = kind === "document", recipe = kind === "recipe";
  const people = whoWhere(doc ? { ...s, people: notInTitle(s.people, s.title) } : s);
  const pic = recipe ? recipeUrl(s, "thumb") : `/media/photo/${s.mid}/thumb${coverAt(s)}`;
  const blank = recipe && !s.pictures;  // (its name stands where the picture would, once)
  const img = doc ? docPicture(s) : blank ? `<span class="recipe-blank">${esc(s.title)}</span>`
    : `<img loading="lazy" decoding="async" src="${pic}" alt=""${inColour(s)} data-drop-broken>`;
  const when = recipe && !s.year ? "" : `<div class="when${s.year ? "" : " unknown"}">${esc(s.date_label)}</div>`;
  const title = blank || (doc && headline(s)) ? "" : doc || recipe ? `<div class="title">${esc(s.title)}</div>`
    : s.caption ? `<div class="title cap">${esc(s.caption)}</div>` : s.title ? `<div class="title">${esc(s.title)}</div>` : "";
  const text = `${title}${people}${deepLine(deepHit(s))}${when}`;
  return `<a class="card item-card${doc ? " doc-card" : ""}${recipe ? " recipe-card" : ""}${cls && ` ${cls}`}" href="#" ${attr}="${esc(s.id)}">
      <div class="thumb">${img}${doc || recipe ? "" : `<span class="kind-tag">${s.clip ? "▶ Video" : "Photo"}</span>`}${favMark(s)}${visBadge(s, true)}</div>
      ${text ? `<div class="card-text">${text}</div>` : ""}</a>`;
}

// Documents that belong together, in the list: the first few pages of the pile, what they
// are and from when. (A button, with no item of its own: opening it shows what is in it.)
function stackCard({ stack, shown }) {
  const top = stack.docs.filter(d => shown.includes(d)).slice(0, 3);
  return `<button type="button" class="card stack-card" data-to-stack="${esc(stack.title)}" data-keep>
      <span class="stack-pile n${top.length}">${top.map(d => `<span>${docPicture(d)}</span>`).join("")}</span>
      <span class="stack-says"><b>${esc(stack.title)}</b><span>${esc(muchOf(stack, shown))}</span>${stack.description ? `<small>${esc(stack.description)}</small>` : ""}</span></button>`;
}
// In a stack of articles: when, the headline, which page.
function headlineRow(s) {
  const a = s.article || {}, hit = deepLine(deepHit(s));
  return `<a class="card row-card" href="#" data-open-item="${esc(s.id)}"><span class="when${s.year ? "" : " unknown"}">${esc(s.date_label)}</span>
      <span><b>${esc(s.title)}</b>${a.deck ? `<small>${esc(a.deck)}</small>` : ""}${hit}</span>
      <small>${esc(a.page ? `Page ${a.page}` : "")}${favMark(s)}${visBadge(s, true)}</small></a>`;
}
// In a stack of letters: how long after the one before, its first page, when, and what it says.
function letterRow(s) {
  const at = state.results.indexOf(s), gap = at > 0 && sortMode() !== "new" ? laterThan(state.results[at - 1], s) : "";
  const said = notesOf(s.notes), says = said.summary || (said.rest.length <= 400 ? said.rest : ""), lang = (said.facts.find(([k]) => k === "Language") || [])[1] || "";
  const english = s.files.some(f => /translation/i.test(f.name));
  return `${gap ? `<p class="gap-line">${esc(gap)}</p>` : ""}<a class="card letter-card" href="#" data-open-item="${esc(s.id)}"><span class="thumb">${docPicture(s)}${favMark(s)}${visBadge(s, true)}</span>
      <span class="letter-says"><b>${esc(s.year ? s.date_label : s.title)}</b>${s.year ? `<span>${esc(s.title)}</span>` : ""}${says ? `<span class="letter-sum">${esc(says)}</span>` : ""}${deepLine(deepHit(s))}
        ${lang || english ? `<small>${esc([lang, english && "with a translation"].filter(Boolean).join(", "))}</small>` : ""}</span></a>`;
}

// The grid draws this many at a time and more as you scroll (photos run to thousands).
const GRID_STEP = 400;

// Little holds every word that was typed: what is shown then, in a line.
function nearText() {
  const { best, rest } = state.near, parts = state.parsed.filter(p => p.kind !== "text").map(p => p.label);
  const words = state.parsed.filter(p => p.kind === "text" && !p.quoted).map(p => p.label).join(" ");
  if (!state.near.loose) return `Best matches first: ${words}${state.near.alike ? "" : state.parsed.some(p => p.kind === "people") ? " with them on screen" : words.includes(" ") ? " together" : ""}${rest ? `, then ${rest.toLocaleString()} more that fit` : ""}`;
  const others = `${best ? "everything else" : "everything"} for ${[...new Set(parts)].join(", ") || "your filters"}`;
  return best ? `Best matches for ${words} first${rest ? `, then ${others}` : ""}` : `Nothing found for ${words}. Showing ${others}`;
}

// "1,200 videos · 30 hours of tape"; of three kinds or more only how many there are (the
// tabs count each, and More under the filters says what is left out).
function countText(list) {
  if (!list.length) return "";
  if (state.near) return nearText();
  if (new Set(list.map(typeOf)).size > 2) return `${list.length.toLocaleString()} things`;
  const tape = list.reduce((t, s) => t + (s.duration || 0), 0);
  return countWords(list) + (tape ? ` · ${hoursOf(tape)} of tape` : "");
}

// What the grid is drawn from: groups (a year, a tape) of blocks (one form each). They
// are drawn in order, a few hundred items at a time, each after the ones before it, so
// what is on screen stays put while more arrives below.
const gr = { groups: [], g: 0, b: 0, i: 0, drawn: 0, io: null, from: 0 };  // (next: group, block, item; from: the first group there is)

export function renderGrid() {
  const all = state.results, { f, text } = activeFilters();
  $("#count").textContent = state.home ? "" : countText(all);
  if (gr.io) gr.io.disconnect();
  state.inside = new Set();
  gr.groups = []; gr.g = gr.b = gr.i = gr.drawn = gr.from = 0;
  if (state.home) { $("#grid").innerHTML = ""; renderJumps(); return; }
  if (!all.length) {
    const words = state.parsed.filter(p => p.kind === "text").map(p => p.label);
    const album = onlyAlbum(), only = state.picked.mine.size && FACETS.every(([k]) => k === "mine" || !f[k].size) && !text.length;
    $("#grid").innerHTML = only ? `<p class="empty">${emptyMine()}</p>` : album && !(ALBUMS_OF.size && [...ALBUMS_OF.values()].some(l => l.includes(album)))
      ? `<p class="empty">${album === FAVORITES ? "No favorites yet. Open a video or a photo and tap the heart."
          : `Nothing in this album yet. Open a video, a photo or a document and choose “Add to album”.`}</p>`
      : `<p class="empty">Nothing matches${words.length ? ` ${esc(words.join(" "))}` : " all of these filters"}. Try removing a filter above.</p>`;
    renderJumps();
    return;
  }
  // What belongs together stands as a stack where one looks around; a search finds the
  // things themselves, and so does an album. (While picking what to share, each is there to tap.)
  const open = stackShown(), whole = text.length || state.near || open || f.albums.size || f.mine.size || picking();
  // (``near``: a search still, whose words now only order what is found.)
  gr.total = 0;
  gr.groups = state.sections.flatMap(({ label, short, items }) => {
    const { rows, inside } = label || whole ? { rows: items, inside: state.inside } : folded(items, stacks());
    state.inside = inside;
    gr.total += rows.filter(s => !s.mark).length;
    return label ? bestOf(rows, label, short) : layoutOf(rows, sortMode(), shortName, open ? { articles: "rows" }[open.kind] || open.kind : "");
  });
  $("#grid").innerHTML = "";
  drawTo(state.shown);
  renderJumps();
}

// Under a heading: the stacks that began under another one and have something of this time.
const linksHtml = g => (!g.links.length ? "" : `<p class="stack-links"><span>Also from ${/^\d+s$/.test(g.label) ? "the " : ""}${esc(g.label)}:</span>
    ${g.links.map(({ stack, count }) => `<button type="button" class="lib-album" data-to-stack="${esc(stack.title)}" data-keep data-at="${esc(g.label)}"><span>${esc(stack.title)}</span><small>${count.toLocaleString()}</small></button>`).join("")}</p>`);

// Draw on until this many items are there (and, given a group, that group is begun).
function drawTo(count, group = -1) {
  const grid = $("#grid"), old = $("#grid-more");
  if (old) old.remove();
  if (gr.io) gr.io.disconnect();
  while (gr.g < gr.groups.length && (gr.drawn < count || gr.g < group || (gr.g === group && !gr.b && !gr.i))) {
    const g = gr.groups[gr.g], block = g.blocks[gr.b];
    if (!gr.b && !gr.i) grid.insertAdjacentHTML("beforeend", `<section class="gsec" data-g="${gr.g}">${g.label ? `<h2 class="group">${esc(g.label)} <small>${countWords(g.all)}</small></h2>` : ""}${linksHtml(g)}</section>`);
    if (!block) { gr.g++; continue; }  // (only links: all it has is in stacks that began earlier)
    // (A block can hold thousands, all the undated photos say: it goes on where it stopped.)
    const part = block.items.slice(gr.i, gr.i + GRID_STEP), cards = part.map(s => cardOf(s, block.form)).join("");
    const sub = block.sub && (g.blocks.length > 1 || block.note || !g.label.includes(block.sub))
      ? `<h3 class="when-h">${esc(block.sub)}${block.note ? ` <small>${esc(block.note)}</small>` : ""}</h3>` : "";
    if (!gr.i) grid.lastElementChild.insertAdjacentHTML("beforeend", `${sub}<div class="grid ${block.form}"></div>`);
    const box = grid.lastElementChild.lastElementChild, from = box.children.length;
    box.insertAdjacentHTML("beforeend", cards);
    // (A tile's shape is set here: the page allows no inline styles.)
    if (block.form === "tiles") for (const el of [...box.children].slice(from)) el.style.setProperty("--r", el.dataset.r);
    paintPicks([...box.children].slice(from));
    gr.drawn += part.length;
    gr.i += part.length;
    if (gr.i < block.items.length) continue;
    gr.i = 0;
    if (++gr.b >= g.blocks.length) { gr.g++; gr.b = 0; }
  }
  state.shown = Math.max(state.shown, gr.drawn);
  if (gr.g >= gr.groups.length) return;
  grid.insertAdjacentHTML("beforeend", `<button type="button" class="pillbtn big grid-more" id="grid-more">Show more (${gr.drawn.toLocaleString()} of ${gr.total.toLocaleString()})</button>`);
  if ("IntersectionObserver" in window) {
    gr.io = new IntersectionObserver(es => {
      if (es.some(e => e.isIntersecting)) drawTo(gr.drawn + GRID_STEP);
    }, { rootMargin: "1200px" });
    gr.io.observe($("#grid-more"));
  }
}

// ---- jumping to a year ---------------------------------------------------------
// Every group has a place in the rail at the right edge (on a phone: along a handle to
// drag), so any year is one tap away however long the library is.

const JUMPS_FROM = 4;  // fewer groups than this are a short scroll

function renderJumps() {
  const on = gr.groups.length >= JUMPS_FROM && !mp.on;
  document.body.classList.toggle("has-rail", on);
  $("#rail").hidden = $("#yeardrag").hidden = !on;
  if (!on) { $("#rail").innerHTML = ""; return; }
  $("#yeardrag").setAttribute("aria-valuemax", String(gr.groups.length - 1));
  fitRail();
}

// As many years as fit, evenly, the first and the last always.
function fitRail() {
  const rail = $("#rail");
  if (rail.hidden || !gr.groups.length) return;
  const room = Math.max(6, Math.floor((window.innerHeight - 230) / 21));
  rail.innerHTML = spread(gr.groups.length, room).map(i =>
    `<button type="button" data-jump="${i}" title="${esc(`${gr.groups[i].label}: ${countWords(gr.groups[i].all)}`)}">${esc(gr.groups[i].short)}</button>`).join("");
  markRail();
}

function markRail() {
  const rail = $("#rail");
  if (rail.hidden) return;
  const line = $("#top").offsetHeight + $("#lib-bar").offsetHeight + 60;
  let now = 0;
  for (const el of document.querySelectorAll("#grid > .gsec")) if (el.getBoundingClientRect().top <= line) now = +el.dataset.g;
  let best = null;
  for (const b of rail.children) if (+b.dataset.jump <= now) best = b;
  for (const b of rail.children) b.classList.toggle("on", b === best);
  if (!yd.on) { yd.at = now; placeDrag(); }
}

// The phone's handle: where it stands says which year, and a finger moves it to any other.
// It shows while the page moves, and goes again after.
const yd = { on: false, at: 0, went: -1, timer: 0 };
function placeDrag() {
  const el = $("#yeardrag"), top = $("#top").offsetHeight + $("#lib-bar").offsetHeight + 12, room = window.innerHeight - top - 84 - 72;
  el.style.top = `${Math.round(top + room * yd.at / Math.max(1, gr.groups.length - 1))}px`;
  const g = gr.groups[yd.at];
  el.firstElementChild.textContent = g ? g.label : "";
  el.setAttribute("aria-valuenow", String(yd.at)); el.setAttribute("aria-valuetext", g ? g.label : "");
}
function wakeDrag() {
  $("#yeardrag").classList.add("awake");
  clearTimeout(yd.timer);
  if (!yd.on) yd.timer = setTimeout(() => $("#yeardrag").classList.remove("awake"), 1600);
}
setup.push(() => {
  const el = $("#yeardrag");
  let due = 0;
  const go = () => { clearTimeout(due); if (yd.went !== yd.at) { yd.went = yd.at; jumpTo(yd.at); } };
  const move = ev => {
    if (!yd.on) return;
    const top = $("#top").offsetHeight + $("#lib-bar").offsetHeight + 12, room = window.innerHeight - top - 84 - 72;
    yd.at = Math.round(Math.min(1, Math.max(0, (ev.clientY - top - 36) / room)) * (gr.groups.length - 1));
    placeDrag();
    clearTimeout(due); due = setTimeout(go, 140);  // (the pictures follow where the finger rests)
  };
  const end = () => { if (!yd.on) return; yd.on = false; el.classList.remove("moving"); go(); wakeDrag(); };
  el.addEventListener("pointerdown", ev => {
    ev.preventDefault();
    el.setPointerCapture(ev.pointerId);
    yd.on = true; yd.went = yd.at; el.classList.add("moving"); wakeDrag();
  });
  el.addEventListener("pointermove", move);
  el.addEventListener("pointerup", end);
  el.addEventListener("pointercancel", end);
  el.addEventListener("keydown", ev => {
    const by = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[ev.key];
    if (by) { ev.preventDefault(); jumpTo(yd.at + by); }
  });
  window.addEventListener("scroll", wakeDrag, { passive: true });
  // The tabs' height, for the headings that stop under them.
  new ResizeObserver(() => document.documentElement.style.setProperty("--tabs-h", `${$("#lib-bar").offsetHeight}px`)).observe($("#lib-bar"));
});

const FAR = 600;  // more than this many things on the way there, and the list begins at that year instead
function jumpTo(i) {
  if (!(i >= 0 && i < gr.groups.length)) return;
  const between = gr.groups.slice(gr.g, i).reduce((n, g) => n + g.items.length, 0);
  if (i < gr.from || between > FAR) startAt(i);
  drawTo(0, i);
  // (What follows it too, or a short last year could not reach the top of the screen.)
  drawTo(gr.drawn + 60);
  const el = document.querySelector(`#grid > .gsec[data-g="${i}"]`);
  if (el) el.scrollIntoView();
  markRail();
}

// The list begins at this group, with a way back to the one before it.
function startAt(i) {
  if (gr.io) gr.io.disconnect();
  gr.from = gr.g = i; gr.b = gr.i = gr.drawn = 0;
  const before = gr.groups[i - 1];
  $("#grid").innerHTML = before ? `<button type="button" class="pillbtn big grid-less" data-jump="${i - 1}">Go to ${esc(before.label)}</button>` : "";
}

/** The headings there are now, to pick from: [{label, short, count}] (a tap on ``data-jump``, its place, goes there). */
export const headings = () => gr.groups.map(g => ({ label: g.label, short: g.short, count: g.all.length }));
/** Go to the first heading with something of this time ("1990s", "1993", "1993 – 1995"), or,
 * where a stack stands under none (letters, papers), to the first of that time itself. */
export function jumpToTime(label) {
  const i = groupAt(gr.groups, label), g = gr.groups[i];
  if (g && g.label) { if (i) jumpTo(i); return; }
  const first = g ? g.items.findIndex(ofTime(label)) : 0;
  if (first < 1) return;
  drawTo(first + 60);
  document.querySelector(`#grid [data-open-item="${CSS.escape(g.items[first].id)}"]`).scrollIntoView();
}

setup.push(() => {
  document.addEventListener("click", ev => {
    if (ev.target.id === "grid-more") drawTo(gr.drawn + GRID_STEP);
    const b = ev.target.closest("[data-jump]");
    if (b) jumpTo(+b.dataset.jump);
  });
  const later = fn => {
    let due = 0;
    return () => { if (!due) due = requestAnimationFrame(() => { due = 0; fn(); }); };
  };
  window.addEventListener("scroll", later(markRail), { passive: true });
  window.addEventListener("resize", later(fitRail));
});

// ---- looking through a video without opening it --------------------------------
// Moving the pointer across a video's picture goes through its stills, start to end.

const SKIM_MOST = 12;
setup.push(() => {
  if (!matchMedia("(hover: hover) and (pointer: fine)").matches) return;
  let on = null;  // the picture being gone through
  const stop = () => {
    if (!on) return;
    clearTimeout(on.timer);
    on.img.src = on.kept; on.bar.remove(); on = null;
  };
  document.addEventListener("pointerover", ev => {
    const box = ev.target.closest && ev.target.closest(".card[data-open] .thumb, .hcard[data-home-scene] .thumb");
    if (on && on.box === box) return;
    stop();
    if (!box) return;
    const el = box.parentElement, s = state.byId.get(el.dataset.open || el.dataset.homeScene), img = box.querySelector("img");
    if (!s || !img || !s.frames || s.frames.length < 3) return;
    const bar = document.createElement("i");
    bar.className = "skim";
    on = { box, img, bar, kept: img.getAttribute("src"), at: -1, ready: false,
      urls: spread(s.frames.length, SKIM_MOST).map(i => `/media/frame/${enc(s.id)}/${i}`) };
    // (Not for a pointer that is only passing.)
    const mine = on;
    on.timer = setTimeout(() => { mine.ready = true; box.append(bar); for (const u of mine.urls) new Image().src = u; }, 180);
  });
  document.addEventListener("pointermove", ev => {
    if (!on || !on.ready) return;
    const r = on.box.getBoundingClientRect();
    const x = Math.min(0.999, Math.max(0, (ev.clientX - r.left) / r.width)), i = Math.floor(x * on.urls.length);
    on.bar.style.width = `${Math.round(100 * (i + 1) / on.urls.length)}%`;
    if (i !== on.at) { on.at = i; on.img.src = on.urls[i]; }
  }, { passive: true });
  document.addEventListener("scroll", stop, { passive: true, capture: true });
});
