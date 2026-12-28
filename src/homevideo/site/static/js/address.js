// address.js: the address bar: every place on the site has an address (Back, reload, links).
// One of the page's files (browser modules, no build step): main.js loads them all.

import { CLUTTER_KEYS, FACETS, itemKind, MANAGE_TABS, sigOf } from "./search.js";
import { $, histState, state } from "./core.js";
import { refresh } from "./library.js";
import { closeScene, openScene } from "./video.js";
import { lab, openLabeler } from "./help.js";
import { closeChanges, openChanges } from "./account.js";
import { closeExtras, openExtras } from "./extras.js";
import { closeManage, mg, openManage } from "./manage.js";
import { closeLook, openPeople, pp, renderPeople } from "./people.js";
import { openTree, tr } from "./tree.js";
import { closePhotoView, openPhotoView, ph, photoKey } from "./photos.js";
import { SECTIONS, closeSections, openSection } from "./nav.js";
import { askWho } from "./whoami.js";
import { besides, closePick, col, openPick } from "./albums.js";
import { mp, setMapView } from "./map.js";
import { closeWho, openWho, wh } from "./mine.js";
import { CIRCLE, isMine } from "./owners.js";
import { changePlaying, moviesAt, mv, openMovies, openShows, showSeason } from "./movies.js";
import { openUploads, up } from "./uploads.js";
import { ad, openAdd } from "./add.js";
import { dl, openDeleted } from "./deleted.js";
import { ex, openExplain } from "./explain.js";
import { dc, openDiscs } from "./discs.js";
import { openTape, showMoment, tp } from "./tape.js";
import { seriesOf } from "./articles.js";
import { backFromFilters, setSheet } from "./filters.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- URL state ----

export function hashFor(sceneId) {
  const p = new URLSearchParams();
  const q = $("#q").value.trim();
  if (q) p.set("q", q);
  for (const [kind] of FACETS) for (const v of state.picked[kind]) p.append(kind, v);
  if (state.sort) p.set("sort", state.sort);  // (only when chosen: else each kind has its own order)
  if ($("#blank").checked) p.set("blank", "1");
  if (CLUTTER_KEYS.some(k => !state.hideCls.has(k)))
    p.set("shown", CLUTTER_KEYS.filter(k => !state.hideCls.has(k)).join("|"));
  // The library with nothing asked of it needs saying: a bare address is Home.
  if (!state.home && !q && !FACETS.some(([kind]) => state.picked[kind].size)) p.set("lib", "1");
  // The library shown as a map (the same question, placed by where things were taken).
  if (!state.home && mp.on) p.set("map", "1");
  viewParams(p);
  if (sceneId) p.set("scene", sceneId);
  const s = p.toString();
  return s ? "#" + s : location.pathname;
}

export function saveHash() {
  if (state.user && !loading()) syncAddress();
  else history.replaceState(histState(), "", hashFor(state.open));
}

// ---- an address for every section ---------------------------------------------
// People, one person's page, the family tree (and who it is drawn around), Help
// label and an open photo or document are part of the address, so Back, reload
// and a link sent to someone all land in the right place.
const VIEW_KEYS = ["view", "person", "group", "tree", "tape", "at", "movie", "show", "season", "play", "item", "sees", "addto", "filters"];
// (An open picture, "Who can see this?" about it, the album sheet and a phone's filters lie over a place; they are not one.)
const OVER_KEYS = ["item", "sees", "addto", "filters"];
// ``addr.load`` is the address being opened, the newest one asked for, for as
// long as it owns the address bar: ``want`` (its parts) and ``left`` (whether a
// tap has gone somewhere else since its section began to load). ``addr.read``: the
// page's own address has been read (until then nothing may write over it: the photos
// can arrive before the rest of what the page starts with).
const addr = { sig: "", load: null, timer: 0, read: false };

// Every tap, key and typed letter is counted. Something that is still loading
// compares the count from before with the count after: whatever the family
// member did meanwhile is newer than what the load was asked for, so the load
// no longer decides where the site is (the address, the picture to open, whom
// the tree is drawn around), whichever control it was and whether or not this
// code knows about it.
export let inputs = 0;
setup.push(() => {
  for (const kind of ["click", "keydown", "input", "change"]) {
    document.addEventListener(kind, ev => {
      if (kind !== "keydown" || !["Shift", "Control", "Alt", "Meta"].includes(ev.key)) inputs++;
    }, true);
  }
});

/** Whether an address is still being opened. It stops owning the address bar
 * the moment the family member does anything while its section loads (a tap, a
 * key: the Library, another section or person, someone else in the tree,
 * anything opened or closed over the page): from then on every step is
 * recorded as usual, starting from the address that was being opened, and
 * its late answer changes nothing. */
function loading() {
  const l = addr.load;
  if (l && l.left && l.left()) { addr.load = null; addr.sig = sigOf(l.want); state.wantItem = null; }
  return !!addr.load;
}

/** The view as address parts, read from what is open (or, while an address is
 * still being opened, from that address). */
function viewParams(p) {
  if (loading()) {
    for (const k of VIEW_KEYS) if (addr.load.want.has(k)) p.set(k, addr.load.want.get(k));
    if (p.has("person") && addr.load.want.has("pid")) p.set("pid", addr.load.want.get("pid"));
    return;
  }
  if (!$("#whoami").hidden) p.set("view", "who-am-i");  // (over everything, like Recent changes)
  else if (!$("#changes").hidden) p.set("view", "changes");  // (a sheet over everything else)
  else if (!$("#extras").hidden) p.set("view", "extras");
  else if (!$("#admin").hidden) p.set("view", mg.tab);
  else if (!$("#labeler").hidden) p.set("view", "help");
  else if (!$("#tree").hidden) {
    const f = tr.data && tr.focus != null && tr.data.people.find(q => q.id === tr.focus);
    p.set("tree", f ? f.name : "");
  } else if (!$("#people").hidden) {
    const who = pp.want || pp.who;
    if (who && who.name) {
      p.set("person", who.name);
      // Their id beside the name, once their page says it: the address then
      // means them whatever they are called later (a bookmark, a link sent on).
      if (pp.data && pp.data.id != null && pp.data.name === who.name) p.set("pid", pp.data.id);
    }
    else if (who && who.group != null) p.set("group", who.group);
    else p.set("view", who && who.loose ? "loose" : pp.tab === "named" ? "people" : "faces");
  } else if (!$("#movies").hidden) {
    if (mv.id) p.set(mv.tv ? "show" : "movie", mv.id); else p.set("view", mv.tv ? "tv" : "movies");
    if (mv.id && mv.season != null) p.set("season", mv.season);
    if (mv.id && mv.play) p.set("play", mv.play);
  } else if (!$("#discs").hidden) p.set("view", "discs");
  else if (!$("#uploads").hidden) p.set("view", "uploads");
  else if (!$("#add").hidden) p.set("view", "add");
  else if (!$("#deleted").hidden) p.set("view", "deleted");
  else if (!$("#explain").hidden) p.set("view", "who-sees");
  else if (!$("#tape").hidden) {
    p.set("tape", tp.tape);
    if (tp.at >= 1) p.set("at", Math.ceil(tp.at * 10) / 10);  // (rounded down, a video's start would be the one before)
  }
  const item = ph.view ? ph.view.list[ph.view.index] : null;
  // (Photos opened from a person's page or the sharing sheet are raw rows with a
  // number for an id: the address always carries the library's "kind:id" key.)
  if (item && item.id != null) p.set("item", photoKey(item)); else if (state.wantItem) p.set("item", state.wantItem);
  // "Who can see this?" about that picture (or the one still waited for).
  if (item ? wh.s : state.wantItem && state.wantSees) p.set("sees", "1");
  // The album sheet ("Add to album", "New album"), over whatever else is open.
  if (!$("#apick").hidden) p.set("addto", col.pick || "new");
  if (state.filters) p.set("filters", "1");
}

// Runs once everything a tap set off has happened: leaving one section for another
// closes the first and then opens the second, and only where that ends up counts.
export function syncAddress() {
  if (!addr.timer) addr.timer = setTimeout(() => { addr.timer = 0; syncAddressNow(); }, 0);
}

/** Where the site is: the address without the open picture, and whatever is
 * open over the page (also what has no address: Account, Logins, a sheet). */
function placeNow() {
  const url = hashFor(state.open);
  const p = new URLSearchParams(url.startsWith("#") ? url.slice(1) : "");
  p.delete("item");
  return `${p}|${openDialogs()}`;
}
/** Everything open over the page (but ``except``), as one string to compare. */
export const openDialogs = except => [...document.querySelectorAll('[role="dialog"]:not([hidden])')]
  .map(el => el.id).filter(id => "#" + id !== except).join(",");

// A picture an address asked for that hasn't arrived yet (the items are still
// loading) belongs to the place that address opened. Anything chosen since (a
// video, a section, a person, a search, a dialog) is another place, and the
// picture must not pop up over it; opening any other picture ends the wait too
// (``openPhotoView``). (``wantAt`` is set once the address has been opened.)
export const wantStill = () => !!state.wantItem && (state.wantAt == null || state.wantAt === placeNow());

function syncAddressNow() {
  if (!state.user || !addr.read || loading()) return;
  if (state.wantItem && !wantStill()) state.wantItem = null;
  const url = hashFor(state.open);
  const sig = sigOf(new URLSearchParams(url.startsWith("#") ? url.slice(1) : ""));
  const here = location.hash || location.pathname;
  if (sig !== addr.sig) {
    addr.sig = sig;
    if (url !== here) history.pushState(histState(), "", url);
  } else if (url !== here) history.replaceState(histState(), "", url);
}

/** Put where the site is now in the address bar, in place of the step it is on. */
export function replaceAddress() {
  const url = hashFor(state.open);
  addr.sig = sigOf(new URLSearchParams(url.startsWith("#") ? url.slice(1) : ""));
  history.replaceState(histState(), "", url);
}

/** Open what the address names (and close what it doesn't). */
// Answers whether this address is still the one wanted once its section has
// loaded: a slow person page must not reopen its photo, or put its address back,
// after Back has already gone somewhere else.
async function applyView(p, under = null) {
  const load = addr.load = { want: p, left: null, under };  // (Back again while one loads: the newest owns)
  try {
    const view = p.get("view"), person = p.get("person"), group = p.get("group");
    const who = person ? { name: person } : group && /^\d+$/.test(group) ? { group: +group }
      : view === "loose" ? { loose: true } : null;
    // (The person's id, when the address has it: it says who, the name is how
    // the address was written.)
    const pid = person && /^\d{1,15}$/.test(p.get("pid") || "") ? +p.get("pid") : null;
    // The section this address is in, and what else was open over the page when
    // its loading began (a video, a dialog, a picture left open and which one).
    let place = null, session = null, around = null, taps = 0;
    const lookingAt = () => { const x = ph.view && ph.view.list[ph.view.index]; return x ? photoKey(x) : ""; };
    const surroundings = section => `${openDialogs(section)}|${lookingAt()}`;
    // (Each section counts its openings and closings: another person or tree
    // asked for, or the section closed, moves its number on.)
    const sessionOf = section => (section === "#people" ? pp : section === "#tree" ? tr : section === "#movies" ? mv : section === "#uploads" ? up : section === "#discs" ? dc : section === "#add" ? ad : section === "#deleted" ? dl : section === "#explain" ? ex : section === "#tape" ? tp : lab).session;
    const wait = async (section, opening) => {
      around = surroundings(section);
      session = sessionOf(section);
      taps = inputs;
      load.left = left;
      await opening;
    };
    // Gone somewhere else since the section began to load: anything tapped or
    // typed at all, and (should it happen without either) another section or
    // none, another person or tree asked for, the section closed, anything
    // opened or closed over the page, the next picture in the viewer.
    const left = () => taps !== inputs || (SECTIONS[openSection()] || null) !== place
      || session !== sessionOf(place) || around !== surroundings(place);
    // The album sheet lies over everything and waits for nothing, so it goes by
    // the address at once: Back closes it and leaves what is under it, a reload
    // or Forward opens it again for the same thing.
    const addto = p.get("addto");
    if (addto && state.user.can_edit && /^(new|(scene|photo|doc|recipe):.+)$/.test(addto)) {
      const key = addto === "new" ? null : addto;
      if ($("#apick").hidden || col.pick !== key) openPick(key);
    } else {
      p.delete("addto");  // (not a thing this login can open: not part of where it is)
      if (!$("#apick").hidden) closePick();
    }
    // A phone's filters lie over the library alone; elsewhere there is no sheet for them.
    const filters = p.has("filters") && !state.home && !p.has("scene") && !VIEW_KEYS.some(k => k !== "filters" && p.has(k));
    if (!filters) p.delete("filters");
    setSheet(filters, load.under);
    if (view !== "changes" && !$("#changes").hidden) closeChanges();
    if (view !== "who-am-i") $("#whoami").hidden = true;
    else if ($("#whoami").hidden) {  // (drawn once the family tree is here)
      const since = inputs;
      load.left = () => since !== inputs;
      await askWho(() => addr.load === load);
      if (addr.load !== load || load.left()) return false;  // (gone somewhere else: this address closes nothing there)
    }
    if (view !== "extras" && !$("#extras").hidden) closeExtras();
    const manage = state.user.is_admin && MANAGE_TABS.includes(view);
    if (!manage && !$("#admin").hidden) closeManage();
    if (manage) {
      closeSections();
      openManage(view);
    } else if (view === "extras" && state.user.is_admin && state.moviesOn) {
      closeSections();
      if ($("#extras").hidden) openExtras();
    } else if (view === "changes" && state.user.can_edit) {
      closeSections();
      if ($("#changes").hidden) openChanges();  // (drawn at once; its list follows)
    } else if (view === "help" && state.user.can_edit) {
      place = "#labeler";
      closeSections("#labeler");
      if ($("#labeler").hidden) await wait(place, openLabeler());
    } else if (p.has("tree")) {
      place = "#tree";
      closeSections("#tree");
      const name = p.get("tree");
      const f = tr.data && tr.focus != null && tr.data.people.find(q => q.id === tr.focus);
      if ($("#tree").hidden || (name && (!f || f.name !== name))) await wait(place, openTree(name || undefined));
    } else if (who || view === "people" || view === "faces") {
      place = "#people";
      closeSections("#people");
      // The same page as the one open or on its way: the same name and, where
      // the address says who by id, the same person (two addresses can be written
      // with one name and mean two people: one from before a rename, one since).
      const same = JSON.stringify(pp.want || pp.who || null) === JSON.stringify(who)
        && (who || (pp.tab === "named") === (view === "people"))
        && (pp.want ? (pp.wantPid == null ? null : pp.wantPid) === pid
          : pid == null || !pp.data || pp.data.id === pid || pp.byId === pid);
      if ($("#people").hidden || !same) {
        const tab = view === "faces" ? "unknown" : "named";
        if (who || $("#people").hidden) await wait(place, openPeople(who || undefined, pid, tab));
        else { if (view !== "faces" || pp.tab === "named") pp.tab = tab; pp.session++; pp.who = pp.want = null; closeLook(); renderPeople(); }
      }
    } else if ((view === "movies" || view === "tv" || p.has("movie") || p.has("show")) && state.moviesPage) {
      place = "#movies";
      closeSections("#movies");
      const tv = view === "tv" || p.has("show");
      const id = p.get(tv ? "show" : "movie") || null, play = (id && p.get("play")) || null;
      const season = /^\d{1,4}$/.test(p.get("season") || "") ? +p.get("season") : null;
      if (moviesAt(tv, id, play) || changePlaying(id, play)) showSeason(season);
      else await wait(place, tv ? openShows(id, play, season) : openMovies(id, play));
    } else if (view === "discs" && state.moviesPage) {
      place = "#discs";
      closeSections("#discs");
      if ($("#discs").hidden) await wait(place, openDiscs());
    } else if (view === "uploads" && state.uploadsOn) {
      place = "#uploads";
      closeSections("#uploads");
      if ($("#uploads").hidden) await wait(place, openUploads());
    } else if (view === "add" && state.adding) {
      place = "#add";
      closeSections("#add");
      if ($("#add").hidden) await wait(place, openAdd());
    } else if (view === "deleted" && state.adding) {
      place = "#deleted";
      closeSections("#deleted");
      if ($("#deleted").hidden) await wait(place, openDeleted());
    } else if (view === "who-sees" && CIRCLE.logins.length) {
      place = "#explain";
      closeSections("#explain");
      if ($("#explain").hidden) await wait(place, openExplain());
    } else if (p.has("tape")) {
      place = "#tape";
      closeSections("#tape");
      const at = Math.max(0, parseFloat(p.get("at")) || 0);
      if ($("#tape").hidden || tp.tape !== p.get("tape")) await wait(place, openTape(p.get("tape"), { at }));
      else if (p.has("at")) showMoment(at);
    } else closeSections();
    // Stale: while the section loaded, Back or Forward went somewhere else (a
    // newer address owns the bar), or a tap did (``loading`` saw it, or sees it
    // now). What is open now is where the family member is, and it has, or
    // ``finally`` gives it, its own address.
    if (addr.load !== load || (load.left && load.left())) return false;
    // Opened by id and called something else now: this address, under their
    // name of today, is still the same place (rewritten, not a step for Back).
    // (Merged into someone since: that person, whose own id the address gets.)
    if (pid != null && place === "#people" && pp.byId === pid && pp.who && pp.who.name
        && pp.who.name !== person) p.set("person", pp.who.name);
    const item = p.get("item");
    const open = ph.view ? ph.view.list[ph.view.index] : null;
    if (item && !(open && photoKey(open) === item)) {
      // One of the pictures being looked through, or of the person whose page
      // is open: stay in that set. Otherwise open it from the library.
      const sets = [ph.view && ph.view.list];
      if (!$("#people").hidden && pp.data) sets.push(pp.data.photos, pp.data.items, pp.data.recipes);
      const set = sets.find(l => l && l.some(x => photoKey(x) === item));
      if (set) openPhotoView(set, set.findIndex(x => photoKey(x) === item));
      else { state.wantAt = null; showItem(item); }  // (if it has to wait, ``finally`` says where)
    } else if (!item) { state.wantItem = null; if (ph.view) closePhotoView(); }
    // The question about it, once it is open (after a reload it may still be on its way).
    const now = ph.view ? ph.view.list[ph.view.index] : null;
    const seen = item && p.has("sees") && now && photoKey(now) === item ? now : null;
    state.wantSees = !!item && p.has("sees") && !seen && !!state.wantItem;
    if (wh.s && wh.s !== seen) closeWho();
    if (seen && isMine(seen) && !wh.s) openWho(seen);
    else if (!wh.s && !state.wantSees) p.delete("sees");
    return true;
  } finally {
    // (Only the newest address, and only while no tap has taken over, says
    // where the address bar is; an older or given-up one just ends.)
    if (addr.load === load) {
      addr.load = null; addr.sig = sigOf(p);
      state.wantAt = state.wantItem ? placeNow() : null;
    }
    syncAddress();
  }
}

/** Open one photo, document or recipe by its key; when the items haven't
 * arrived yet (just after the page loads), as soon as they have. */
export function showItem(key) {
  const row = state.items.find(x => x.id === key);
  // Not here: wait for the items if they are still loading, else let it go
  // (deleted, or not shared with this login).
  if (!row) { state.wantItem = state.itemsSettled ? null : key; return; }
  state.wantItem = null;
  const inResults = state.results.some(x => x.id === key) && !state.inside.has(key);
  // (Not in what is shown: an article is one of its series, a document one of its stack.)
  const own = inResults ? [] : seriesOf(state.items, row.article && row.article.series), beside = inResults ? null : besides(row);
  const same = own.length ? own : (inResults ? state.results : state.items).filter(x => itemKind(x) === itemKind(row) && (beside ? beside(x) : !state.inside.has(x.id)));
  openPhotoView(same, same.findIndex(x => x.id === key));
  if (state.wantSees && isMine(row)) openWho(row);
  state.wantSees = false;
}

export function readHash() {
  if (backFromFilters()) return;
  let p = new URLSearchParams(location.hash.slice(1));
  // (For a login that has only those, any other address is Movies.)
  if (state.user.movies_only && !(["movies", "tv", "discs"].includes(p.get("view")) || p.has("movie") || p.has("show"))) p = new URLSearchParams("view=movies");
  // (An old kind of address: what somebody wrote had a page of its own.)
  if (p.has("writing")) { p.delete("writing"); p.set("kinds", "Documents"); }
  // Forward to a phone's filters: they lie over the place just left. (After a
  // reload, over the one their step was opened from.)
  const keptUnder = history.state && typeof history.state.under === "string" ? history.state.under : null;
  const under = keptUnder !== null && addr.read ? hashFor(state.open) : keptUnder;
  addr.read = true;
  // The list this entry's video was opened from (none: Next goes by date).
  const kept = history.state && history.state.playList;
  state.playList = kept && Array.isArray(kept.ids) ? kept : null;
  $("#q").value = p.get("q") || "";
  for (const [kind] of FACETS) state.picked[kind] = new Set(p.getAll(kind));
  state.sort = ["old", "new", "tape"].includes(p.get("sort")) ? p.get("sort") : "";
  $("#blank").checked = p.get("blank") === "1";
  const shown = (p.get("shown") || "").split("|");
  state.hideCls = new Set(CLUTTER_KEYS.filter(k => !shown.includes(k)));
  state.home = !p.has("lib");  // (a search or a filter turns it off in refresh)
  if (p.has("map")) state.home = false;
  setMapView(p.get("map") === "1");
  refresh(false);  // the URL already says what to show; don't rewrite it yet
  const sid = p.get("scene");
  const scene = () => {
    if (sid && state.byId.has(sid)) openScene(sid, false); else closeScene(false);
    if (state.wantItem && !addr.load) state.wantAt = placeNow();  // the video is part of the place
  };
  // Opening a section closes the video, so a video named along with one opens after it.
  if (VIEW_KEYS.some(k => !OVER_KEYS.includes(k) && p.has(k))) applyView(p).then(ok => { if (ok) scene(); });
  else { scene(); applyView(p, under); }
}
