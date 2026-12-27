// movies.js: Movies: the posters, a movie's page (its chapters, what else was on the disc) and the player.
// TV shows are in the same panel, with the same player; a show's own page is in shows.js.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { episodeAfter, playsHere, spotOf } from "./search.js";
import { api } from "./session.js";
import { closeSheet, openSheet } from "./account.js";
import { fmtDur } from "./library.js";
import { syncAddress } from "./address.js";
import { closeSections } from "./nav.js";
import { syncNav } from "./home.js";
import { syncFinder } from "./finder.js";
import { episodeCode, showHtml, sizeOf } from "./shows.js";
import { ROWS } from "./extras.js";
import { dropHls, playHls, startWithFilm, streamOf } from "./stream.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ``tv``: TV shows are open, not Movies. ``id``: the movie or show whose page is open
// (null: the posters). ``play``: what plays on it (the movie's own id, or one of its
// extras' or episodes'). ``season``: the one chosen on a show's page (null: the one being
// watched). All are in the address. ``turn``: the latest thing asked to play.
// ``at``: where to go on while a message stands in the player's place.
// ``top``: how far down the posters were left.
export const mv = { session: 0, list: null, shows: null, error: null, q: "", tv: false, id: null, data: null,
  play: null, season: null, turn: null, at: null, top: 0, sentAt: 0 };

const FIND_FROM = 13;  // (on a phone, fewer movies than this are found by looking)
const SAVE_EVERY = 10000;  // ms between two "stopped here" while something plays

/** The menus' entries: only for a login the section is open to. */
export function showMoviesEntry() {
  for (const id of ["#movies-group", "#movies-more"]) $(id).hidden = !state.moviesPage;
}

// ---- opening and closing ---------------------------------------------------------

/** Open the posters, or one movie's page (``id``), with something playing on it. */
export const openMovies = (id = null, play = null) => open(false, id, play);
/** The same for TV shows; ``season``: the one to show on the page. */
export const openShows = (id = null, play = null, season = null) => open(true, id, play, season);

/** The movie or show whose page is open. */
const subject = () => mv.data && (mv.data.movie || mv.data.series);

async function open(tv, id, play, season = null) {
  const session = ++mv.session, body = $("#movies-body");
  if (!$("#movies").hidden && !mv.id) mv.top = body.scrollTop;  // (Back finds the posters where they were)
  stopPlaying();
  if (tv !== mv.tv) { mv.top = 0; mv.q = ""; }
  openSheet("#movies");
  mv.tv = tv; mv.id = id; mv.season = season;
  syncNav();
  body.scrollTop = 0;
  if (id) {
    if (!mv.data || subject().id !== id) { mv.data = null; note("Loading…"); } else renderPage();
    drawBar();
    let data;
    try { data = await api(`/api/media/${tv ? "series" : "movie"}/${enc(id)}`); }
    catch (e) {
      if (session !== mv.session) return;
      mv.data = null; drawBar();
      note(e.message === "no such movie" ? "This movie isn't here any more." : e.message === "no such series" ? "This show isn't here any more." : e.message);
      return;
    }
    if (session !== mv.session) return;  // (somewhere else since)
    mv.data = data;
    drawBar(); renderPage();
    if (play) { startPlaying(play); showSeason(season); }
    return;
  }
  drawBar();
  if (mv.list) { renderPosters(); body.scrollTop = mv.top; } else note("Loading…");
  try {
    const d = await api("/api/media");
    const byTitle = (a, b) => a.sort_title.localeCompare(b.sort_title, undefined, { numeric: true });
    mv.list = d.movies.sort(byTitle); mv.shows = d.series.sort(byTitle);
    mv.error = d.error;
  } catch (e) {
    if (session === mv.session && !mv.list) note(e.message);
    return;
  }
  if (session !== mv.session) return;
  drawBar(); renderPosters();
}

/** The posters with these words in their names, from wherever one is (a movie's page, or
 * Discs and requests). */
export function findTitle(words, tv = mv.tv) {
  const there = !$("#movies").hidden && !mv.id && mv.tv === tv;
  mv.tv = tv; mv.q = words; mv.top = 0;
  if (!there) { closeSections("#movies"); open(tv, null, null); syncAddress(); }
  else if (mv.list) { drawBar(); renderPosters(); $("#movies-body").scrollTop = 0; }
}

/** Whether this is what the page shows already (an address being opened asks). */
export const moviesAt = (tv, id, play) => !$("#movies").hidden && mv.tv === tv && mv.id === id && mv.play === play;

/** From an address: the same movie's page with something else playing, or nothing,
 * needs no loading. Answers false when it does. */
export function changePlaying(id, play) {
  if ($("#movies").hidden || !id || mv.id !== id || !mv.data) return false;
  mv.session++;  // (a page still loading was asked to play something else)
  if (play) startPlaying(play); else { stopPlaying(); renderPage(); }
  return true;
}

/** The season an address names on the show's page that is open (null: the one being watched). */
export function showSeason(season) {
  if (mv.season === season) return;
  mv.season = season;
  if (mv.id && mv.data) renderPage();
}

function closeMovies() {
  mv.session++;
  stopPlaying();
  mv.id = null; mv.season = null; mv.top = 0; mv.q = "";
  closeSheet("#movies");
  $("#movies-body").innerHTML = "";
  syncAddress();
}

function note(words) { $("#movies-body").innerHTML = `<p class="muted pempty">${esc(words)}</p>`; }

function drawBar() {
  $("#movies-back").hidden = !mv.id;
  const all = mv.tv ? "TV shows" : "Movies", find = $("#movies-find");
  $("#movies").setAttribute("aria-label", all);
  $("#movies-back").textContent = mv.tv ? "‹ All TV shows" : "‹ All movies";
  // The posters' page says where it is with the tabs (Movies, TV shows, Discs and requests); one movie's page with its title.
  $("#movies-tabs").hidden = !($("#movies-title").hidden = !mv.id);
  $("#movies-title").textContent = mv.id ? (mv.data ? subject().title : "") : all;
  for (const b of $("#movies-tabs").querySelectorAll("[data-watch]")) {
    const on = b.dataset.watch === (mv.tv ? "shows" : "movies");
    b.classList.toggle("on", on);
    if (on) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
  }
  find.placeholder = find.ariaLabel = mv.tv ? "Find a show" : "Find a movie";
  find.hidden = !!mv.id || !mv.list || rows().length < FIND_FROM && !mv.q && document.activeElement !== find;
  if (find.value !== mv.q) find.value = mv.q;
  syncFinder();
}

// ---- the posters -----------------------------------------------------------------

/** What the posters are of. */
const rows = () => mv.tv ? mv.shows : mv.list;
export const isStarted = x => !!x.progress && !x.progress.watched && x.progress.position >= 10;
export const bar = x => isStarted(x) ? `<progress class="hprog" max="100" value="${Math.min(100, Math.round(100 * x.progress.position / (x.progress.duration || 1)))}" aria-label="Watched so far"></progress>` : "";

const leftOf = x => isStarted(x) ? `${fmtDur(x.progress.duration - x.progress.position)} left` : "";

/** A poster with its name and ``facts``; ``at``: the one of its videos the bar is about. */
function card(m, facts, at) {
  return `<a class="mv-card" href="#${mv.tv ? "show" : "movie"}=${enc(m.id)}" data-mv="${esc(m.id)}">
      <span class="mv-poster"><b>${esc(m.title)}</b>${m.art.includes("poster") ? `<img src="/media/art/${enc(m.id)}/poster" alt="" loading="lazy" decoding="async" data-drop-broken>` : ""}${at ? bar(at) : ""}</span>
      <span class="mv-name">${esc(m.title)}</span>
      <small class="muted">${facts.filter(Boolean).join(" · ")}</small></a>`;
}
const movieCard = m => card(m, [m.year, leftOf(m) || (m.progress && m.progress.watched ? "Watched" : "")], m);
const showCard = s => card(s, [s.year, sizeOf(s)]);
/** A show being watched: the episode to go on with. */
const goingCard = s => card(s, isStarted(s.next) ? [episodeCode(s.next), leftOf(s.next)] : [`Next: ${episodeCode(s.next)}`], s.next);

function renderPosters() {
  const all = rows(), q = mv.q.trim().toLowerCase();
  const found = all.filter(m => !q || `${m.title} ${m.year || ""}`.toLowerCase().includes(q));
  const going = q ? [] : all.filter(mv.tv ? s => s.progress && s.next : isStarted).sort((a, b) => b.progress.updated_at - a.progress.updated_at).slice(0, 6);
  const grid = (list, one) => `<div class="mv-grid">${list.map(one).join("")}</div>`;
  $("#movies-body").innerHTML = `<div class="mv-wrap">${
    going.length ? `<h2>Continue watching</h2>${grid(going, mv.tv ? goingCard : movieCard)}<h2>${mv.tv ? "All TV shows" : "All movies"}</h2>` : ""}${
    found.length ? grid(found, mv.tv ? showCard : movieCard)
      : `<p class="muted pempty">${q ? `No ${mv.tv ? "show" : "movie"} by that name.` : mv.error ? `The list of ${mv.tv ? "shows" : "movies"} can't be reached right now. Try again in a minute.` : `No ${mv.tv ? "TV shows" : "movies"} yet.`}</p>`}${
    // (TMDB asks for these words wherever its descriptions and posters are shown.)
    found.length ? `<p class="muted mv-credit"><small>${mv.tv ? "Descriptions and pictures from TheTVDB." : "Descriptions and pictures from TMDB. This product uses the TMDB API but is not endorsed or certified by TMDB."}</small></p>` : ""}</div>`;
}

// ---- a movie's page --------------------------------------------------------------

export const lasts = sec => {
  const min = Math.round(sec / 60), h = Math.floor(min / 60);
  return !min ? "" : h ? `${h} h${min % 60 ? ` ${min % 60} min` : ""}` : `${min} min`;
};
/** What a file's picture is, in a word ("4K HDR"), when it is more than ordinary HD. */
function sharpness(file) {
  const width = parseInt(file.resolution, 10) || 0;
  return [width > 2600 ? "4K" : "", file.hdr ? "HDR" : ""].filter(Boolean).join(" ");
}

function movieHtml() {
  const { movie: m, extras, chapters } = mv.data;
  const facts = [m.year, lasts(m.runtime), m.certification, sharpness(m.file), m.rating ? `★ ${(+m.rating).toFixed(1)}` : ""];
  const again = isStarted(m);
  const still = (id, n) => `<img src="/media/still/${enc(id)}/${n}" alt="" loading="lazy" decoding="async" data-drop-broken>`;
  const row = (title, tiles) => tiles.length ? `<section class="mv-row"><h2>${esc(title)}</h2><div class="mv-stills">${tiles.join("")}</div></section>` : "";
  const extra = x => `<button type="button" class="mv-still${mv.play === x.id ? " on" : ""}" data-mv-play="${esc(x.id)}">
      <span class="ex-pic">${still(x.id, 0)}${x.runtime ? `<span>${fmtDur(x.runtime)}</span>` : ""}${bar(x)}</span><b>${esc(x.title)}</b></button>`;
  const chapter = c => `<button type="button" class="mv-still" data-mv-play="${esc(m.id)}" data-at="${c.start}">
      <span class="ex-pic">${still(m.id, c.n)}<span>${fmtDur(c.start)}</span></span><b>${esc(c.title || `Chapter ${c.n + 1}`)}</b></button>`;
  return `
      <div class="mv-hero">
        ${m.art.includes("poster") ? `<img class="mv-hero-poster" src="/media/art/${enc(m.id)}/poster" alt="" data-drop-broken>` : ""}
        <div class="mv-about">
          <h1>${esc(m.title)}</h1>
          <p class="mv-facts">${facts.filter(Boolean).map(f => `<span>${esc(f)}</span>`).join("")}</p>
          ${m.genres.length ? `<p class="muted">${m.genres.map(esc).join(", ")}</p>` : ""}
          <p class="mv-plot">${esc(m.overview)}</p>
          <div class="mv-do"${mv.play === m.id ? " hidden" : ""}>
            <button type="button" class="primary" data-mv-play="${esc(m.id)}">▶ ${again ? `Resume from ${fmtDur(m.progress.position)}` : "Play"}</button>
            ${again ? `<button type="button" class="pillbtn big" data-mv-play="${esc(m.id)}" data-at="0">Start over</button>` : ""}
          </div>
        </div>
      </div>
      ${ROWS.map(([key, words]) => row(words, extras.filter(x => x.row === key).map(extra))).join("")}
      ${row("Chapters", chapters.map(chapter))}
      <p class="scene-report"><button type="button" class="link small" data-report>Something wrong with this movie? Report a problem</button></p>`;
}

/** Draw the open movie's or show's page. */
export function renderPage() {
  const html = mv.tv ? showHtml() : movieHtml();
  const page = $("#mv-page");
  // (What plays is left alone: only what is under it is drawn again.)
  if (page) { page.innerHTML = html; return; }
  $("#movies-body").innerHTML = `<div class="mv-wrap"><div id="mv-stage" class="mv-stage" hidden></div><div id="mv-page">${html}</div></div>`;
}

// ---- playing ---------------------------------------------------------------------
// ``sourceOf`` is the one place that says what the player is given: the stream of
// the movie or extra (lighter versions made ahead of time), else the file as it is when
// the browser can play it.

const itemOf = id => mv.data && (mv.data.series ? mv.data.episodes.find(x => x.id === id)
  : id === mv.data.movie.id ? mv.data.movie : mv.data.extras.find(x => x.id === id));
const isEpisode = item => item.kind === "episode";
const wordFor = item => isEpisode(item) ? "episode" : "movie";
/** The episode that comes after this one; null after the last, and for a movie. */
const nextOf = item => isEpisode(item) ? episodeAfter(mv.data.episodes, item) : null;
/** The light versions of a movie, an extra or an episode, as the server describes them. */
const lightOf = item => item.kind === "movie" ? mv.data.stream : item.stream;
const video = () => $("#mv-video");
const canPlay = type => document.createElement("video").canPlayType(type);

/** What to play for a movie, an extra or an episode: its address, ``how`` ("own": a stream the
 * browser plays by itself, "hls": one it needs hls.js for, "file"), and what this
 * browser lacks for it ("" when nothing, else "picture" or "sound"). ``asFile``: the
 * file, whatever streams there are. */
function sourceOf(item, asFile = false) {
  const stream = !asFile && streamOf(lightOf(item));
  return stream ? { ...stream, trouble: "" }
    : { src: `/media/file/${enc(item.id)}`, how: "file", trouble: playsHere(item.file, canPlay) };
}

/** Play the movie, one of its extras or an episode, from ``at`` seconds (else where it was left). */
async function startPlaying(id, at = null) {
  const item = itemOf(id);
  if (!item) { syncAddress(); return; }  // (one that is gone)
  if (mv.play === id && (at !== null || isEpisode(item)) && video() && video().readyState) {  // another chapter of what plays
    if (at !== null) video().currentTime = at;
    video().play().catch(() => {}); showStage(); return;
  }
  stopPlaying();
  mv.play = id; mv.season = null;
  renderPage(); syncAddress();
  // (A show can have a hundred episodes: each is asked about when it is played.)
  if (isEpisode(item) && !item.stream) {
    const turn = mv.turn = {};
    message(item, "Loading…");
    const stream = await api(`/api/media/${enc(id)}/stream`).catch(() => null);
    if (turn !== mv.turn) return;  // (closed, or another one chosen, meanwhile)
    item.stream = stream;
  }
  const { trouble } = sourceOf(item);
  if (trouble) cannot(item, trouble, at); else putVideo(item, at);
}

function showStage() { $("#mv-stage").hidden = false; $("#mv-stage").scrollIntoView({ block: "nearest" }); }

function stage(item, inside, note = false) {
  const next = nextOf(item);
  $("#mv-stage").innerHTML = `<div class="mv-screen">${inside}</div>
    <div class="mv-now"><b>${esc(isEpisode(item) ? `${episodeCode(item)} · ${item.title}` : item.title)}</b><span class="grow"></span>${
      next ? `<button type="button" class="pillbtn" data-mv-play="${esc(next.id)}">Next episode</button>` : ""}<button type="button" class="pillbtn" data-mv-stop>Close player</button></div>
    <div class="mv-menus" id="mv-menus"></div>
    ${!note || "audioTracks" in HTMLMediaElement.prototype ? "" : `<p class="muted small">Other soundtracks and subtitles, when there are any, can be chosen in Safari. This browser plays the main soundtrack.</p>`}`;
  $("#movies-body").scrollTop = 0;
  showStage();
}

function putVideo(item, at = null, asFile = false) {
  const { src, how } = sourceOf(item, asFile);
  dropHls();
  stage(item, `<video id="mv-video" controls playsinline preload="metadata"></video>`, how === "file");
  const v = video();
  if (item.kind !== "extra" && subject().art.includes("fanart")) v.poster = `/media/art/${enc(mv.id)}/fanart`;
  const start = at !== null ? at : isStarted(item) ? item.progress.position : 0;
  v.addEventListener("loadedmetadata", () => {
    if (v !== video()) return;
    if (start > 0 && how !== "hls") v.currentTime = start;  // (hls.js was told where)
    // Sound without a picture: the browser can't show this kind of video.
    if (!v.videoWidth && item.kind !== "extra" && how === "file") failed(item, "picture", src, how, start);
  }, { once: true });
  const gaveUp = () => { if (v === video()) failed(item, "file", src, how, start); };
  if (how !== "hls") {
    v.addEventListener("error", gaveUp);  // (hls.js mends some by itself)
    startWithFilm(v, how === "own" ? lightOf(item) : null);
  }
  v.addEventListener("timeupdate", () => saveSpot(false));
  for (const kind of ["pause", "ended"]) v.addEventListener(kind, () => saveSpot(true));
  v.addEventListener("ended", () => { if (v === video()) ended(item); });
  if (how === "hls") playHls(v, src, start, lightOf(item), $("#mv-menus"), gaveUp);
  else {
    v.src = src;
    v.play().catch(() => { /* not without a tap (after a reload): the controls are there */ });
  }
  v.focus({ preventScroll: true });
}

/** An episode is over: offer the one after it. */
function ended(item) {
  const next = nextOf(item);
  if (!next) return;
  dropHls();
  renderPage();
  message(item, `Next: ${episodeCode(next)} · ${next.title}`, [["next", "Play next episode"]]);
}

/** The browser gave up on what it was playing: go on with the file when that was a
 * stream and the browser can play the file, else say why. */
async function failed(item, trouble, src, how, start) {
  const v = video(), at = v.currentTime || start;
  const reached = await fetch(src, { method: "HEAD" }).then(r => r.ok, () => false);
  if (v !== video()) return;  // (closed, or started again, meanwhile)
  if (reached && how !== "file" && !sourceOf(item, true).trouble) { putVideo(item, at, true); return; }
  dropHls();
  if (reached) cannot(item, trouble, at); else message(item, `The ${wordFor(item)} can't be reached right now. Try again in a minute.`, [["again", "Try again"]], at);
}

const TROUBLE = {
  sound: what => `This browser can't play this ${what}'s sound.`,
  picture: what => `This browser can't show this ${what}'s picture.`,
  file: what => `This browser can't play this ${what} as it is.`,
};

/** Words in the player's place, with things to do about it ([what, label]). */
function message(item, words, todo = [], at = null) {
  stage(item, `<div class="mv-say" role="status"><p>${esc(words)}</p>${todo.length ? `<p class="mv-todo">${todo.map(([what, label], i) =>
    `<button type="button" class="${i ? "pillbtn big" : "primary"}" data-mv-todo="${what}">${esc(label)}</button>`).join("")}</p>` : ""}</div>`);
  mv.at = at;
}

/** This browser can't play it: what it lacks, and what does play it. */
function cannot(item, trouble, at = null) {
  message(item, `${TROUBLE[trouble](wordFor(item))} ${item.file.playable ? "Safari on a Mac, iPhone or iPad can." : "It has to be converted first."}`,
    trouble === "sound" ? [["asis", "Play without sound"]] : [], at);
}

/** End what plays (its place is kept) and take the player away. */
function stopPlaying() {
  const v = video();
  if (v) { if (!v.paused) saveSpot(true); v.pause(); dropHls(); v.removeAttribute("src"); v.load(); v.remove(); }
  mv.play = mv.turn = null;
  const box = $("#mv-stage");
  if (box) { box.hidden = true; box.innerHTML = ""; }
}

/** Remember where it stopped: every 10 s while it plays, and always (``now``) when it
 * stops. The TV and phone apps go on from the same place, so one left paused here is
 * not saved again later: it may have been watched further there since. */
function saveSpot(now) {
  const v = video(), item = itemOf(mv.play);
  if (!v || !item || !v.duration || !isFinite(v.duration) || v.currentTime < 5) return;
  if (!now && Date.now() - mv.sentAt < SAVE_EVERY) return;
  mv.sentAt = Date.now();
  item.progress = spotOf(v.currentTime, v.duration);
  const row = mv.list && rows().find(m => m.id === mv.id);
  if (isEpisode(item)) {
    const next = item.progress.watched ? nextOf(item) : item;
    mv.data.series.next = next && next.id;
    if (row) { row.progress = item.progress; row.next = next; }
  } else if (row && row.id === item.id) row.progress = item.progress;
  api("/api/progress", { method: "POST", body: { item: item.id, position: item.progress.position, duration: item.progress.duration } }).catch(() => {});
}

setup.push(() => {
  $("#movies-open").addEventListener("click", () => { openMovies(); syncAddress(); });
  $("#movies-more").addEventListener("click", () => { closeSections(); openMovies(); syncAddress(); });
  $("#movies-close").addEventListener("click", closeMovies);
  $("#movies-back").addEventListener("click", () => { open(mv.tv, null, null); syncAddress(); });
  $("#movies-find").addEventListener("input", ev => findTitle(ev.target.value));
  $("#movies-body").addEventListener("click", ev => {
    const t = ev.target.closest("[data-mv],[data-mv-play],[data-mv-stop],[data-mv-todo]");
    if (!t) return;
    if (t.dataset.mv) {
      if (ev.metaKey || ev.ctrlKey || ev.shiftKey) return;  // (a new tab: the link's own address)
      ev.preventDefault(); open(mv.tv, t.dataset.mv, null); syncAddress();
    } else if (t.dataset.mvPlay) startPlaying(t.dataset.mvPlay, t.dataset.at === undefined ? null : +t.dataset.at);
    else if (t.dataset.mvStop !== undefined) { stopPlaying(); renderPage(); syncAddress(); }
    else {
      const item = itemOf(mv.play), what = t.dataset.mvTodo;
      if (!item) return;
      if (what === "asis") putVideo(item, mv.at, true);
      else if (what === "next") startPlaying(nextOf(item).id);
      else { const { play, at } = mv; stopPlaying(); startPlaying(play, at); }
    }
  });
  document.addEventListener("keydown", ev => {
    if (ev.key !== "Escape" || ev.target.id === "find" || $("#movies").hidden || !mv.play || document.fullscreenElement || !$("#report").hidden) return;
    stopPlaying(); renderPage(); syncAddress();
  });
  // Another tab or app, or the page closing: keep the place while there is time.
  document.addEventListener("visibilitychange", () => { if (document.hidden && video() && !video().paused) saveSpot(true); });
});
