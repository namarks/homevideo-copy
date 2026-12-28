// session.js: talking to the server, signing in and out, and starting the page for a login.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, state } from "./core.js";
import { load, loadKept, redraw } from "./library.js";
import { putRules } from "./photos.js";
import { pp, renewPeople } from "./people.js";
import { inputs, readHash } from "./address.js";
import { moveOldSkips, updateHelpCount } from "./help.js";
import { countProblems } from "./account.js";
import { collectionsChanged, fetchCollections } from "./albums.js";
import { loadProgress } from "./home.js";
import { showExtrasEntry } from "./extras.js";
import { showMoviesEntry } from "./movies.js";
import { showUploadsEntry } from "./uploads.js";
import { showDiscsEntry } from "./discs.js";
import { meetFamily } from "./whoami.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

let changes = 0;  // how many changes this page has sent (and had answered)

export async function api(path, opts = {}) {
  const res = await ask(path, opts);
  let data = null;
  try { data = await res.json(); } catch (e) { /* empty */ }
  if (opts.method) { changes++; tags.clear(); }  // (what the page shows is its own from here: see fresh())
  if (res.status === 401 && path !== "/api/login") { showLogin(); throw new Error("signed out"); }
  // (This login has only movies and TV shows since the page was opened: start over as that.)
  if (data && data.movies_only && state.user && !state.user.movies_only) { location.reload(); return new Promise(() => {}); }
  if (!res.ok) {
    // (A bare name several people share: the answer says who they are.)
    const choices = data && Array.isArray(data.choices) && data.choices.length ? ` ${data.choices.join(", ")}` : "";
    throw new Error(((data && data.error) || res.statusText) + choices);
  }
  // Who may see what changed with it: also a photo shared by itself once a face is confirmed.
  if (data && data.rules && opts.method) putRules(data.rules);
  if (opts.tag) opts.tag(res.headers.get("ETag"));
  return data;
}

function ask(path, opts) {
  return fetch(path, {
    method: opts.method || "GET", credentials: "same-origin", cache: opts.cache || "default",
    headers: Object.assign({ "X-Requested-With": "fetch" },
      opts.body ? { "Content-Type": "application/json" } : {}),
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
}

// ---- the big lists, kept by the browser ----
// The library, the photos and documents, the people and the albums are the same as last
// time on most visits, and the server can be slow to list them (when its machine is busy
// with a movie, say). So the browser keeps each answer (`send_kept` in web/plumbing.py)
// and the page is drawn from those at once, while it asks the server for them again.
// They are kept per login (``?as=``), read only once the server has said who is signed
// in, and gone when that login signs out.

const tags = new Map();  // path -> the ETag of what this page shows of it (forgotten with any change made here)
const mine = path => `${path}?as=${encodeURIComponent(state.user.username)}`;
const flag = () => `kept:${state.user.username}`;

/** What the browser kept of this list from an earlier visit, or null. */
export async function kept(path) {
  try {
    if (!localStorage.getItem(flag())) return null;  // (asking for what isn't there is an error in the console)
    const res = await fetch(mine(path), { cache: "only-if-cached", mode: "same-origin", credentials: "same-origin" });
    const tag = res.ok && res.headers.get("ETag");
    if (!tag) return null;
    const data = await res.json();
    tags.set(path, tag);
    return data;
  } catch (e) { return null; }
}

/** One of those lists as it is now; null when it is what the page shows already.
 * ``always``: give it all the same. */
export async function fresh(path, always = false) {
  for (let tries = 0; ; tries++) {
    const at = changes;
    let tag = null;
    const data = await api(mine(path), { cache: "no-cache", tag: t => { tag = t; } });
    // (Something was changed here while the server was listing: the list may be from
    // before it, and would put the old value back. Ask again.)
    if (at !== changes && tries < 3) continue;
    const same = !!tag && tags.get(path) === tag;
    if (tag) tags.set(path, tag); else tags.delete(path);
    if (tag) try { localStorage.setItem(flag(), "1"); } catch (e) { /* private mode */ }
    return same && !always ? null : data;
  }
}

// ---- login ----

let shownTo = null;  // the login this page has shown its library to (start())

export function showLogin() {
  state.items = [];  // the next login must never see the last one's photos or documents
  $("#app").hidden = true; $("#scene").hidden = true; $("#login").hidden = false;
  $("#whoami").hidden = true; $("#whoami-list").innerHTML = "";  // (it stands beside the app, and shows the family)
  $("#login-form [name=username]").focus();
}

setup.push(() => {
  $("#login-form").addEventListener("submit", async ev => {
    ev.preventDefault();
    const f = ev.target;
    $("#login-error").textContent = "";
    try {
      const r = await api("/api/login", { method: "POST",
        body: { username: f.username.value, password: f.password.value } });
      state.user = r.user; f.password.value = "";
      // Someone else signing in on a page that already showed a login's library
      // (their session ran out) starts the page over: everything it gathered
      // (people, the tree, photos, where they stopped watching, answers still
      // on their way) was the last login's to see, not this one's.
      if (shownTo !== null && shownTo !== r.user.username) { location.reload(); return; }
      start();
    } catch (e) { $("#login-error").textContent = e.message; }
  });

  $("#logout").addEventListener("click", async () => {
    await api("/api/logout", { method: "POST" }).catch(() => {});
    try { localStorage.removeItem(flag()); } catch (e) { /* private mode */ }
    location.hash = ""; location.reload();
  });
});

// ---- start ----

/** ``first``: they have just come in by their welcome link. */
export async function start(first = false) {
  shownTo = state.user.username;
  $("#login").hidden = true; $("#welcome").hidden = true; $("#app").hidden = false;
  $("#me-name").textContent = state.user.display_name;
  $("#me-av").textContent = (state.user.display_name || state.user.username || "?").trim().charAt(0).toUpperCase();
  $("#help-open").hidden = !state.user.can_edit;
  $("#help-more").hidden = !state.user.can_edit;
  $("#help-group").hidden = !state.user.can_edit;
  $("#admin-nav").hidden = !state.user.is_admin;
  $("#changes-open").hidden = !state.user.can_edit;
  // Movies and TV shows, and nothing else that is here: the page is that place alone
  // (app.css leaves the others out), and nothing kept from when there was more is read.
  const films = state.user.movies_only;
  document.body.classList.toggle("movies-only", films);
  for (const b of document.querySelectorAll("#tabbar [data-watch]")) b.hidden = !films;
  // What the browser kept from the last visit first, then what the server says now.
  document.body.classList.add("starting");
  $("#opening").textContent = "Opening the library…"; $("#opening").hidden = false;
  const had = !films && await loadKept();
  const news = Promise.all([load(had), films ? false : fetchCollections(had)]);
  // (A link to a video added since that visit: it is only in what is on its way. And a
  // whole tape is put together from all its videos, as they are now.)
  const at = new URLSearchParams(location.hash.slice(1)), asked = at.get("scene");
  if (!had || at.has("tape") || (asked && !state.byId.has(asked))) {
    try { await news; } catch (e) {
      $("#opening").textContent = "The library could not be opened. Reload the page to try again.";
      throw e;
    }
  }
  document.body.classList.remove("starting"); $("#opening").hidden = true;
  showEntries();
  const address = location.hash, step = history.state, taps = inputs;
  let back = false;  // (Back or Forward meanwhile)
  addEventListener("popstate", () => { back = true; }, { once: true });
  readHash();
  if (pp.old) renewPeople();
  if (had) {
    // (Drawn again only when something is new since then.)
    const [library, albums] = await news.catch(e => { console.warn("the library could not be refreshed:", e.message); return []; });
    if (library) showEntries();
    if (albums) collectionsChanged(redraw); else if (library) redraw();
    // (The address asked for something this login could not open the last time, movies
    // say, and was let go: once more, unless they have gone on from there.)
    if (library && location.hash !== address && taps === inputs && !back) { history.replaceState(step, "", address || location.pathname); readHash(); }
  }
  if (films) return;
  meetFamily(first);
  updateHelpCount();
  moveOldSkips();
  loadProgress();
  countProblems();
}

// The parts of the page that only some logins have, as the library says.
function showEntries() {
  // Photos live in the grid; the sheet is the admin's sharing review.
  $("#photos-open").hidden = !(state.photosOn && state.user.is_admin);
  $("#share-pick").hidden = !state.user.is_admin;
  showExtrasEntry();
  showMoviesEntry();
  showUploadsEntry();
  showDiscsEntry();
}
