// nav.js: the menu's places and the sections (Library, People, Family tree, Help label, Movies, TV shows, Discs and requests, Uploads, Add, Recently deleted, Who can see what, a whole tape), and the filter menus.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, state } from "./core.js";
import { refresh, showKind, showOnly } from "./library.js";
import { toggleMeMenu } from "./home.js";
import { mv, openMovies, openShows } from "./movies.js";
import { openDiscs } from "./discs.js";
import { showMine } from "./mine.js";
import { mp, setMapView } from "./map.js";
import { syncAddress } from "./address.js";
import { closeTape } from "./tape.js";
import { closePhotoView } from "./photos.js";
import { docOpen } from "./documents.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- sections: Library, People, Family tree, Help label ----
// The tabs (top bar; bottom bar on phones) switch between these places.
// People, the tree, Help label, Movies, TV shows, Discs and requests, Uploads and Add open under the top bar, so it stays.
// Everything else (a video, a photo, Account, Logins) still opens over all.

export const SECTIONS = { "people-open": "#people", "tree-open": "#tree", "help-open": "#labeler", "movies-open": "#movies", "shows-open": "#movies", "discs-open": "#discs", "uploads-open": "#uploads", "add-open": "#add", "deleted-open": "#deleted", "explain-open": "#explain", "tape-open": "#tape" };
const CLOSERS = { "#people": "#people-close", "#tree": "#tree-close", "#labeler": "#label-close", "#movies": "#movies-close", "#discs": "#discs-close", "#uploads": "#uploads-close", "#add": "#add-close", "#deleted": "#deleted-close", "#explain": "#explain-close" };
// (A tape's own Close goes back to the video it was opened from.)
export function openSection() {
  // (Movies and TV shows share a panel.)
  for (const [btn, id] of Object.entries(SECTIONS)) if (!$(id).hidden) return id === "#movies" && mv.tv ? "shows-open" : btn;
  return null;
}
export function closeSections(except) {
  for (const id of Object.values(SECTIONS)) {
    if (id === except || $(id).hidden) continue;
    if (id === "#tape") closeTape(); else $(CLOSERS[id]).click();
  }
}
// The menu's few places. Movies, TV shows and Discs and requests are one of them (tabs on
// their pages lead from one to the other), and so is the library whatever kind it shows.
const WATCH = { movies: ["#movies", () => openMovies()], shows: ["#movies", () => openShows()], discs: ["#discs", () => openDiscs()] };
/** The menu entry (its id) that the place shown belongs to. */
export function placeOf() {
  const at = openSection();
  if (at === "tape-open") return "library-open";
  if (at) return at === "shows-open" || at === "discs-open" ? "movies-open" : at;
  return state.home ? "home-open" : state.picked.mine.size ? "mine-open" : "library-open";
}
/** The library, from the menu: back to it as it was left, and from the library itself to
 * all of it, from the top. */
export function goLibrary() {
  const section = !!openSection();
  // (From a document read over the library: back to where it was opened.)
  if (docOpen()) { closePhotoView(); if (!section && !state.home && !state.picked.mine.size) return; }
  closeSections();
  if (state.picked.mine.size || !(section || state.home)) { if (mp.on) setMapView(false); showOnly({}); }
  else if (state.home) { state.home = false; refresh(); window.scrollTo(0, 0); }
}
setup.push(() => {
  // A document leaves the menu in reach: going anywhere from there closes it first.
  for (const box of ["#side", "#tabbar"]) $(box).addEventListener("click", ev => {
    const t = ev.target.closest("button, a");
    if (t && docOpen() && t.id !== "library-open" && !["library", "me-btn"].includes(t.dataset.go)) closePhotoView();
  }, true);
  // Runs before the buttons' own handlers: leave the section you're in first.
  $("#side").addEventListener("click", ev => {
    const t = ev.target.closest("#people-open, #tree-open, #help-open, #movies-open, #add-open");
    if (t) closeSections(SECTIONS[t.id]);
  }, true);
  $("#library-open").addEventListener("click", goLibrary);
  // Movies, TV shows, Discs and requests: the tabs on their pages (and Home's tiles).
  document.addEventListener("click", ev => {
    const t = ev.target.closest("[data-watch]");
    if (!t || !WATCH[t.dataset.watch]) return;
    const [sheet, open] = WATCH[t.dataset.watch];
    closeSections(sheet); open(); syncAddress();
  });
  $("#tabbar").addEventListener("click", ev => {
    const t = ev.target.closest("[data-go]");
    if (!t) return;
    if (t.dataset.go === "me-btn") { ev.stopPropagation(); toggleMeMenu(); return; }
    if (t.dataset.go === "mine") { showMine(""); return; }
    if (t.dataset.go === "library") { goLibrary(); return; }
    if (t.dataset.go === "home") { $("#home-open").click(); return; }
    $("#" + t.dataset.go).click();
  });
  // On a phone, the places the tab bar has no room for are under More.
  $("#me-menu").addEventListener("click", ev => { const t = ev.target.closest("[data-more]"); if (t) $("#" + t.dataset.more).click(); });
  // Typing a search means the library: that's where the answers are.
  $("#q").addEventListener("input", () => { if (docOpen()) closePhotoView(); if (openSection()) closeSections(); });
  for (const box of [$("#nav-kinds"), $("#kinds")]) box.addEventListener("click", ev => {
    const t = ev.target.closest("[data-kind-tab]");
    if (t) { closeSections(); showKind(t.dataset.kindTab); }
  });
  // Filters: one list open at a time; a tap outside closes it.
  $("#facets").addEventListener("click", ev => {
    const t = ev.target.closest("[data-fopen]");
    if (!t) return;
    const kind = t.dataset.fopen;
    state.openFacet = state.openFacet === kind ? null : kind;
    for (const b of $("#facets").querySelectorAll("[data-fopen]")) {
      const on = b.dataset.fopen === state.openFacet;
      b.setAttribute("aria-expanded", String(on));
      b.nextElementSibling.hidden = !on;
    }
    const box = state.openFacet === "people" && $("#people-find");
    if (box && !matchMedia("(hover: none)").matches) box.focus();
  });
});
export function closeFacet() {
  if (!state.openFacet) return;
  state.openFacet = null;
  for (const b of $("#facets").querySelectorAll("[data-fopen]")) { b.setAttribute("aria-expanded", "false"); b.nextElementSibling.hidden = true; }
}
setup.push(() => {
  document.addEventListener("click", ev => {
    // Picks re-draw the filters, so a click that came from inside one counts as inside.
    if (state.openFacet && ev.target.isConnected && !ev.target.closest(".fdrop, .fsheet.open")) closeFacet();
  });
  document.addEventListener("keydown", ev => { if (ev.key === "Escape" && state.openFacet) closeFacet(); });
});
