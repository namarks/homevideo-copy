// home.js: Home, the side menu and the name menu.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { FAVORITES, KIND_LABELS, cardsAcross, coverAt, itemKind, matches, onThisDay, photoShown, spotOf, stepTo, typeOf } from "./search.js";
import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import { fmtDur, itemCard, setPlayList, shortName, showKind, showOnly, thumbUrl, whoWhere } from "./library.js";
import { openScene } from "./video.js";
import { syncAddress } from "./address.js";
import { labelQueue, labelVideo } from "./help.js";
import { cropAttr, initial, lazyCrops, openPeople, pp, renewPeople } from "./people.js";
import { closestTo, tr } from "./tree.js";
import { openPhotoView } from "./photos.js";
import { SECTIONS, closeFacet, openSection, placeOf } from "./nav.js";
import { albumRows, showAlbum } from "./albums.js";
import { secondScans } from "./stacks.js";
import { countWords, notInTitle } from "./layout.js";
import { ownerName, sharedWithMe } from "./owners.js";
import { inColour } from "./motion.js";
import { syncFinder } from "./finder.js";
import { coversOf, decadesOf, leadsOf, listOf, memoryOf, outings, spanLabel } from "./moments.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- home: where to pick up, what happened on this day, who to look for -----
// Everything here comes from what the page already has (the library, the items,
// the People list) plus where this login stopped watching (/api/progress, shared
// with the TV app).

const prog = { map: {}, sentAt: 0, sentFor: null };

export async function loadProgress() {
  try { prog.map = (await api("/api/progress")).progress || {}; } catch (e) { return; }
  if (state.home) renderHome();
}

/** Remember where this video stopped: at most every 10 s while it plays, and
 * always (``now``) on pause, at the end and when it closes. */
export function saveProgress(now) {
  const v = $("#video"), id = state.open;
  if (!id || !v.duration || !isFinite(v.duration) || v.currentTime < 5) return;
  const t = Date.now();
  if (!now && prog.sentFor === id && t - prog.sentAt < 10000) return;
  prog.sentAt = t; prog.sentFor = id;
  const { position, duration } = prog.map["scene:" + id] = spotOf(v.currentTime, v.duration);
  api("/api/progress", { method: "POST", body: { item: "scene:" + id, position, duration } }).catch(() => {});
}

function homeContinue() {
  return Object.entries(prog.map)
    .filter(([k, v]) => k.startsWith("scene:") && !v.watched && v.position >= 10 && state.byId.has(k.slice(6)))
    .sort((a, b) => b[1].updated_at - a[1].updated_at).slice(0, 8)
    .map(([k, v]) => ({ s: state.byId.get(k.slice(6)), at: v.position, of: v.duration }));
}

// A video in "Pick up where you left off", with where this login stopped in it.
function contCard({ s, at, of }) {
  return `<a class="card hcard" href="#scene=${enc(s.id)}" data-home-scene="${esc(s.id)}" data-t="${at}">
      <div class="thumb"><img loading="lazy" decoding="async" src="${thumbUrl(s)}" alt=""><progress class="hprog" max="100" value="${Math.min(100, Math.round(100 * at / (of || 1)))}" aria-label="Watched so far"></progress><span class="dur">${fmtDur(Math.max(0, of - at))} left</span></div>
      <div class="card-text"><div class="title">${esc(s.title)}</div>${whoWhere({ ...s, people: notInTitle(s.people, s.title) })}<div class="when">${esc(s.date_label)}</div></div></a>`;
}

const homeRows = {};  // row name -> the items in it, for stepping through in the viewer

function picOf(x, size = "thumb") {
  return itemKind(x) === "video" ? thumbUrl(x) : `/media/photo/${x.mid}/${size}${coverAt(x)}`;
}
const picture = (x, size) => `<img loading="lazy" decoding="async" src="${picOf(x, size)}" alt=""${inColour(x)} data-drop-broken>`;

// What Home opens on: one large picture to play or look through, from this day in past years
// (or the days around it; from any time when nothing is). Nothing for an empty library.
function heroHtml(all, today) {
  // (Of what makes a picture here: a letter of this day must not hide the photos around it.)
  const day = onThisDay(all.filter(x => ["video", "photo"].includes(itemKind(x))), today, Infinity, Infinity);
  let x = leadsOf(day.list, 1, window.innerWidth <= 640)[0];
  // (Not before the photos are here, unless a video of this day leads whatever they are:
  // the picture would change under a finger.)
  if (!(x && day.exact && itemKind(x) === "video") && state.photosOn && state.itemsSettled === undefined && !state.items.length)
    return `<section class="hero wait" aria-hidden="true"></section>`;
  const found = !!x;
  x = x || memoryOf(all, Math.floor(today / 864e5));
  if (!x) return "";
  const video = itemKind(x) === "video", ago = today.getFullYear() - x.year, years = `${ago === 1 ? "1 year" : `${ago} years`} ago`;
  const when = !found ? `A memory from ${x.date_label || x.year}` : `${day.exact ? "On this day" : "Around this time of year"}, ${years}`;
  // What its button goes through: the videos of the day (this one, then those of each year), or that year's photos.
  const row = video ? [x, ...(found ? day.list.filter(y => itemKind(y) === "video" && y !== x) : [])]
    : (found ? day.list : all).filter(y => itemKind(y) === "photo" && y.year === x.year && (found || String(y.date).slice(0, 10) === String(x.date).slice(0, 10)));
  homeRows.hero = row;
  const who = x.people.slice(0, 3).map(shortName), town = x.area ? x.area.split(",")[0] : "";
  const title = x.caption || x.title || [listOf(who), town && `in ${town}`].filter(Boolean).join(" ") || (found ? "Photos from this day" : "From the family album");
  const go = `${video ? "data-home-scene" : "data-home-item"}="${esc(x.id)}" data-home-from="${found && day.exact ? "On this day" : "From the family album"}"`;
  const monthDay = `${String(today.getMonth() + 1).padStart(2, "0")}-${String(today.getDate()).padStart(2, "0")}`;
  const onDay = found && day.exact ? all.filter(y => matches(y, { days: new Set([monthDay]) }, [])).length : 0;  // (as the library counts them)
  const play = video ? (row.length > 1 ? "Play the day" : "Play") : row.length > 1 ? `Look at the ${countWords(row)}` : "Open the photo";
  const src = picOf(x, "large"), tall = !video && !(x.w > x.h);
  return `<section class="hero${tall ? " tall" : ""}" data-home-row="hero" aria-label="${esc(when)}">
      ${tall ? `<img class="hero-back" src="${src}" alt="" data-drop-broken>` : ""}<img class="hero-pic" src="${src}" alt="" fetchpriority="high"${inColour(x)} data-drop-broken>
      <a class="hero-all" href="#${video ? "scene" : "item"}=${enc(x.id)}" ${go} data-play tabindex="-1" aria-hidden="true"></a>
      <div class="hero-cap"><small>${esc(when)}</small><h2>${esc(title.charAt(0).toUpperCase() + title.slice(1))}</h2>
        <div class="hero-do"><button type="button" class="hero-go" ${go} data-play>${video ? `<i aria-hidden="true">▶</i>` : ""}${esc(play)}</button>${onDay > 1
    ? `<button type="button" class="hero-more" data-home-days="${monthDay}">See all ${onDay.toLocaleString()}</button>` : ""}</div></div></section>`;
}

// What the others shared with this login in the last weeks, the newest first, and in words
// who did last: "Vera shared 3 photos yesterday".
const FRESH_DAYS = 30;
function freshHtml(items, today) {
  const start = d => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const day = s => start(new Date(s.owner.since * 1000)), ago = s => Math.round((start(today) - day(s)) / 864e5);
  const list = homeRows.fresh = items.filter(s => itemKind(s) !== "recipe" && sharedWithMe(s) && s.owner.since && ago(s) < FRESH_DAYS)
    .sort((a, b) => b.owner.since - a.owner.since);
  if (!list.length) return ["", ""];
  const last = list[0], same = list.filter(s => s.owner.login === last.owner.login && day(s) === day(last)), d = ago(last);
  const when = d < 1 ? "today" : d === 1 ? "yesterday" : new Date(day(last)).toLocaleDateString("en-US", d < 7 ? { weekday: "long" } : { month: "long", day: "numeric" });
  return [`${ownerName(last)} shared ${countWords(same)} ${d > 1 ? "on " : ""}${when}`,
    stepped(`<div class="hrow" data-home-row="fresh">${list.slice(0, 24).map(s => itemCard(s, "hcard", "data-home-item")).join("")}</div>`)];
}

// One thing only the family knows, for logins that may answer it: a face nobody has
// named yet, else the next video that needs a date or names.
function askHtml() {
  // (Not before the faces are here: the question would change under a finger.)
  if (!state.user.can_edit || (!pp.list && state.facesOn !== false)) return "";
  const card = (attr, pic, title, text) => `<section class="hsec hask">${pic}<div><h2>${title}</h2><p class="muted">${text}</p></div>
      <button type="button" ${attr}>Answer</button></section>`;
  const more = n => `One question at a time, when you feel like it.${n ? ` ${n.toLocaleString()} more after this.` : ""}`;
  const groups = pp.list ? pp.list.unknown.filter(g => !g.small && g.cover) : [];
  if (groups.length) return card(`data-home-group="${groups[0].group}"`, `<span class="pimg"${cropAttr(groups[0].cover)}></span>`,
    "Do you know who this is?", more(groups.length - 1));
  const queue = labelQueue("all"), s = state.byId.get(queue[0]);
  return s ? card(`data-home-label="${esc(s.id)}"`, `<span class="hask-pic">${picture(s)}</span>`,
    s.year && !s.approximate ? "Do you know who is in this?" : "Do you know when this was?", more(queue.length - 1)) : "";
}

export function renderHome() {
  const el = $("#homepage");
  if (!state.home || !state.user) return;
  // (Seen only while there is nothing to watch: address.js opens Movies in its place.)
  if (state.user.movies_only) { el.innerHTML = `<p class="muted pempty">There is nothing to watch here right now. Try again later.</p>`; return; }
  const today = new Date(), hour = today.getHours();
  const hello = hour < 5 ? "Hello" : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  const first = (state.user.display_name || state.user.username || "").trim().split(/\s+/)[0];
  // The library as this login sees it, without the repeats and screenshots it leaves out.
  const videos = state.scenes.filter(s => !s.blank), again = secondScans(state.items), here = state.items.filter(x => !again.has(x.id));
  const items = here.filter(x => photoShown(x, state.hideCls));  // (as the library shows them)
  const all = videos.concat(items);
  const section = (title, body, { note = "", more = "", cls = "", from = "" } = {}) => body
    ? `<section class="hsec${cls}"${from ? ` data-from="${from}"` : ""}><div class="hsec-h"><h2>${title}</h2>${note ? `<span class="muted">${note}</span>` : ""}${more}</div>${body}</section>` : "";

  const [freshSays, fresh] = freshHtml(here, today);
  const cont = homeContinue();
  homeRows.continue = cont.map(c => c.s);

  // Family faces: the closest, then the people in the most videos and photos
  const L = pp.list;
  // (Their own family first, once the site knows who they are.)
  const near = new Map((L && tr.data ? closestTo(L.named) : []).map((p, i) => [p, i + 1]));
  const faces = L ? L.named.filter(p => p.cover || p.videos || p.photos)
    .sort((a, b) => (near.get(a) || 1e6) - (near.get(b) || 1e6)).slice(0, 30) : null;
  const facesHtml = faces && faces.length ? stepped(`<div class="hfaces">${faces.map(p =>
      `<button type="button" class="hface" data-home-person="${esc(p.name)}"><span class="pimg"${cropAttr(p.cover)}>${p.cover ? "" : `<b>${initial(p.name)}</b>`}</span><span>${esc(shortName(p.name))}</span></button>`).join("")}</div>`, " hwrap-faces")
    : faces ? "" : `<p class="muted small">Loading faces…</p>`;

  // Go to a time: another picture of each decade every day
  const decades = decadesOf(all, Math.floor(today / 864e5));
  const decadesHtml = decades.length < 2 ? "" : `<div class="hdecades">${decades.map(d =>
      `<button type="button" class="hdecade" data-home-decade="${esc(d.decade)}">${picture(d.cover)}<span class="hcap"><b>${esc(d.decade)}</b><small>${d.count.toLocaleString()}</small></span></button>`).join("")}</div>`;

  const trips = outings(items, shortName);
  const tripsHtml = trips.length ? stepped(`<div class="hrow htrips">${trips.slice(0, 60).map(t =>
      `<button type="button" class="htrip" data-home-days="${t.from}..${t.to}"><span class="hcollage">${coversOf(t.items).map(x => picture(x)).join("")}</span>
        <b>${esc(t.title)}</b><small>${spanLabel(t.from, t.to)} · ${countWords(t.items)}</small></button>`).join("")}</div>`, " hwrap-trips") : "";

  // Every kind, album and page, one tap: only on a phone, where the side menu isn't.
  const tile = (attr, label, n) => `<button type="button" class="htile" ${attr}><b>${esc(label)}</b>${n == null ? "" : `<small>${n.toLocaleString()}</small>`}</button>`;
  const kinds = [...new Set(state.vocab.kinds)];
  const browse = [tile(`data-home-kind=""`, "Everything", all.length)]
    .concat(kinds.length > 1 ? kinds.map(k => tile(`data-home-kind="${esc(k)}"`, k, (k === KIND_LABELS.video ? videos.length : 0)
      + items.filter(x => KIND_LABELS[typeOf(x)] === k).length)) : [])
    .concat(state.moviesPage ? [tile(`data-watch="movies"`, "Movies"), tile(`data-watch="shows"`, "TV shows")] : [])
    .concat(albumRows().map(([t, n]) => tile(`data-home-album="${esc(t)}"`, `${t === FAVORITES ? "♥ " : ""}${t}`, n))).join("");

  // (The large picture stays as it is while the rest is drawn again: it would blink.)
  const hero = heroHtml(all, today);
  if (!el.firstElementChild) el.innerHTML = `<h1></h1><div class="hero-slot"></div><div class="hbody"></div>`;
  const [h1, slot, body] = el.children;
  h1.textContent = $("#top-hello").textContent = `${hello}${first ? `, ${first}` : ""}`;
  if (slot.dataset.is !== hero) { slot.dataset.is = hero; slot.innerHTML = hero; }
  document.body.classList.toggle("has-hero", !!hero);
  heroPast();
  body.innerHTML = `${stoppedHtml()}
      ${section("Pick up where you left off", cont.length ? stepped(`<div class="hrow" data-home-row="continue">${cont.map(contCard).join("")}</div>`) : "", { from: "what you were watching" })}
      ${section(esc(freshSays), fresh, { cls: " hfresh", from: "New from the family" })}
      ${section("Family", facesHtml, { more: `<button type="button" class="link" data-home-go="people-open">Everyone</button><button type="button" class="link" data-home-go="tree-open">Family trees</button>` })}
      ${section("Go to a time", decadesHtml)}
      ${section("Trips and big days", tripsHtml, { note: "Found from the photos themselves" })}
      ${askHtml()}
      ${section("Browse", `<div class="htiles">${browse}</div>`, { cls: " hphone" })}`;
  lazyCrops(el);
  fitRows();
}

/** Whose daily iCloud copy has stopped: said to them, and to who looks after the server. */
const stoppedHtml = () => ((state.icloud && state.icloud.stopped) || []).map(s => `<p class="add-keep" role="status">${s.you
  ? `<b>Your iCloud photos aren't being copied any more.</b> <a class="link" href="/icloud">${s.state === "expired" ? "Sign in again" : "See why"}</a>`
  : `<b>${esc(s.name)}'s iCloud photos aren't being copied any more.</b> ${s.state === "expired" ? "They need to sign in again, on their own iCloud page here." : s.full ? "There is no room left on the server." : "The server keeps trying."}`}</p>`).join("");

// ---- rows that are paged, not dragged ----------------------------------------
// A row shows as many whole cards as fit (--hn, from the page's width) and has
// an arrow at each end that has more: one press shows the next cards. Nothing
// is cut off at the edge and no scroll bar has to be found and dragged. A swipe
// (trackpad or finger) still moves the row. On a phone the next card peeks in
// instead, and there are no arrows: a finger does it.

const FACE_MIN = 92, FACE_GAP = 14, TRIP_MIN = 230;  // (a card's own least width is cardsAcross's)

function stepped(rowHtml, cls = "") {
  return `<div class="hwrap${cls}"><button type="button" class="hstep hstep-prev" data-home-step="-1" aria-label="Show the ones before" hidden>‹</button>${rowHtml}<button type="button" class="hstep hstep-next" data-home-step="1" aria-label="Show more" hidden>›</button></div>`;
}

function rowOf(wrap) { return wrap.querySelector(".hrow, .hfaces"); }

// Which arrows a row needs (none when everything is in view).
function syncSteps(wrap) {
  const row = rowOf(wrap);
  if (!row) return;
  const more = row.scrollWidth - row.clientWidth;
  wrap.querySelector(".hstep-prev").hidden = row.scrollLeft <= 2;
  wrap.querySelector(".hstep-next").hidden = row.scrollLeft >= more - 2;
}

function fitRows() {
  const el = $("#homepage");
  if (!el || el.hidden) return;
  const cs = getComputedStyle(el);
  const width = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
  if (width > 0) {
    el.style.setProperty("--hn", cardsAcross(width));
    el.style.setProperty("--fn", cardsAcross(width, FACE_GAP, FACE_MIN));
    el.style.setProperty("--tn", cardsAcross(width, undefined, TRIP_MIN));
  }
  for (const wrap of el.querySelectorAll(".hwrap")) syncSteps(wrap);
}

function stepRow(wrap, dir) {
  const row = rowOf(wrap), kids = [...row.children];
  if (!kids.length) return;
  const zero = kids[0].offsetLeft;
  const left = stepTo(kids.map(k => k.offsetLeft - zero), kids.map(k => k.offsetWidth), row.scrollLeft, row.clientWidth, dir);
  const calm = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  row.scrollTo({ left, behavior: calm ? "auto" : "smooth" });
}

setup.push(() => {
  const el = $("#homepage");
  new ResizeObserver(fitRows).observe(el);
  // (A row's own scrolling does not bubble: listen on the way down.)
  el.addEventListener("scroll", ev => {
    const wrap = ev.target.closest && ev.target.closest(".hwrap");
    if (wrap) syncSteps(wrap);
  }, true);
});

// The top bar lies over the large picture until the page has moved past it.
function heroPast() {
  const hero = $("#homepage .hero"), top = $("#top").offsetHeight;
  document.body.classList.toggle("hero-past", !!hero && window.scrollY > hero.offsetHeight - top);
}

setup.push(() => {
  window.addEventListener("scroll", () => { if (state.home) heroPast(); }, { passive: true });
  // On a phone's Home the search is a button, which opens the box.
  $("#q-open").addEventListener("click", () => { document.body.classList.add("searching"); $("#q").focus(); });
  $("#q").addEventListener("blur", () => { if (!$("#q").value) document.body.classList.remove("searching"); });
});

// Shows Home in place of the grid and its filters (or the other way round).
export function applyHome() {
  const el = $("#homepage");
  if (!el) return;
  const was = !el.hidden;
  el.hidden = !state.home;
  document.body.classList.toggle("at-home", !!state.home);
  if (state.home) {
    renderHome();
    if (!state.user.movies_only) renewPeople();
  } else if (was) { el.innerHTML = ""; document.body.classList.remove("has-hero", "searching"); }
  syncNav();
}

setup.push(() => {
  $("#homepage").addEventListener("click", ev => {
    const t = ev.target.closest("[data-home-step],[data-home-scene],[data-home-item],[data-home-person],[data-home-go],[data-home-group],[data-home-label],[data-home-days],[data-home-decade],[data-home-kind],[data-home-album]");
    if (!t) return;
    ev.preventDefault();
    const ds = t.dataset;
    if (ds.homeStep) stepRow(t.closest(".hwrap"), +ds.homeStep);
    else if (ds.homeAlbum) showAlbum(ds.homeAlbum);
    else if (ds.homeScene) {
      // Next and Keep playing go on through this row (another year, another tape),
      // not the rest of the video's tape.
      const rowEl = t.closest("[data-home-row]"), name = rowEl && rowEl.dataset.homeRow;
      const sec = t.closest(".hsec"), title = ds.homeFrom || (sec && (sec.dataset.from || sec.querySelector("h2").textContent.trim()));
      setPlayList(((name && homeRows[name]) || []).map(x => x.id), title ? `in ${title}` : "in this row");
      openScene(ds.homeScene);
      const at = +ds.t || 0, v = $("#video");
      if (ds.play !== undefined) {
        // (Asked to play the day: one after the other, whatever is chosen for other times.)
        if (((name && homeRows[name]) || []).length > 1) $("#play-on").checked = true;
        v.play().catch(() => { /* the player's own button is there */ });
      }
      if (at > 0) { const go = () => { v.currentTime = at; }; if (v.readyState >= 1) go(); else v.addEventListener("loadedmetadata", go, { once: true }); }
    } else if (ds.homeItem) {
      // Step through the row it was in, of its own kind.
      const rowEl = t.closest("[data-home-row]"), list = (rowEl && homeRows[rowEl.dataset.homeRow]) || [];
      const kind = itemKind(list.find(x => x.id === ds.homeItem) || {});
      const same = list.filter(x => itemKind(x) === kind);
      openPhotoView(same, same.findIndex(x => x.id === ds.homeItem));
    } else if (ds.homePerson !== undefined) openPeople({ name: ds.homePerson });
    else if (ds.homeGo) $("#" + ds.homeGo).click();
    else if (ds.homeGroup) openPeople({ group: +ds.homeGroup });
    else if (ds.homeLabel) labelVideo(ds.homeLabel);
    else if (ds.homeDays) showOnly({ days: [ds.homeDays] });
    else if (ds.homeDecade) showOnly({ decades: [ds.homeDecade] });
    else if (ds.homeKind !== undefined) showKind(ds.homeKind);
  });
});

/** The phone's tab bar: which of its places this is (More, for one that is only there). */
export function markTabs() {
  const at = openSection() || (state.home ? "home" : state.picked.mine.size ? "mine" : "library");
  const tabs = [...document.querySelectorAll("#tabbar button")], place = b => b.dataset.go || `${b.dataset.watch}-open`;
  const on = tabs.find(b => place(b) === at && !b.hidden) || tabs[tabs.length - 1];
  for (const b of tabs) {
    b.classList.toggle("on", b === on);
    if (b === on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
}

/** The side menu: which of its places this is. */
export function markPlace() {
  const on = placeOf();
  for (const id of [...Object.keys(SECTIONS), "home-open", "library-open", "mine-open"]) {
    const b = $("#" + id);
    if (!b) continue;  // (Recently deleted and the pages under Movies and TV have no entry in the menu)
    b.classList.toggle("on", id === on);
    if (id === on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
}

export function syncNav() {
  markPlace();
  markTabs();
  syncFinder();
  // Anything else open on top (a video, a photo, Account...) hides the bottom bar; a
  // document leaves room for it.
  const over = [...document.querySelectorAll("#scene, #tape, #photo-view:not(.doc-mode), #account, #admin, #photos, #faces")]
    .some(el => !el.hidden);
  document.body.classList.toggle("over", over);
  const section = !!openSection();
  document.body.classList.toggle("in-section", section);
  document.body.classList.toggle("at-home", state.home);
  // A filter list belongs to the library: anything opening over it closes it.
  if (over || section || state.home) closeFacet();
  syncAddress();
}
const navWatch = new MutationObserver(syncNav);
setup.push(() => {
  for (const el of document.querySelectorAll(".scene")) navWatch.observe(el, { attributes: true, attributeFilter: ["hidden"] });

  // The top bar's height, for the sections that open under it.
  new ResizeObserver(() => {
    const top = $("#top");
    if (top.offsetHeight) document.documentElement.style.setProperty("--top-h", top.offsetHeight + "px");
  }).observe($("#top"));
});

export function toggleMeMenu(open) {
  const menu = $("#me-menu");
  const show = open === undefined ? menu.hidden : open;
  menu.hidden = !show;
  $("#me-btn").setAttribute("aria-expanded", String(show));
  if (show) { const first = menu.querySelector("button:not([hidden])"); if (first) first.focus(); }
}
setup.push(() => {
  $("#me-btn").addEventListener("click", ev => { ev.stopPropagation(); toggleMeMenu(); });
  $("#me-menu").addEventListener("click", ev => { if (ev.target.closest("button")) toggleMeMenu(false); });
  document.addEventListener("click", ev => {
    if (!$("#me-menu").hidden && !ev.target.closest("#me, #me-menu")) toggleMeMenu(false);
  });
  document.addEventListener("keydown", ev => {
    if (ev.key === "Escape" && !$("#me-menu").hidden) { toggleMeMenu(false); $("#me-btn").focus(); }
  });
});
