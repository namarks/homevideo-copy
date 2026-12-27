// session.js: talking to the server, signing in and out, and starting the page for a login.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, state } from "./core.js";
import { load } from "./library.js";
import { putRules } from "./photos.js";
import { readHash } from "./address.js";
import { moveOldSkips, updateHelpCount } from "./help.js";
import { countProblems } from "./account.js";
import { fetchCollections } from "./albums.js";
import { loadProgress } from "./home.js";
import { showExtrasEntry } from "./extras.js";
import { showMoviesEntry } from "./movies.js";
import { showUploadsEntry } from "./uploads.js";
import { showDiscsEntry } from "./discs.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

export async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || "GET", credentials: "same-origin",
    headers: Object.assign({ "X-Requested-With": "fetch" },
      opts.body ? { "Content-Type": "application/json" } : {}),
    body: opts.body ? JSON.stringify(opts.body) : undefined,
  });
  let data = null;
  try { data = await res.json(); } catch (e) { /* empty */ }
  if (res.status === 401 && path !== "/api/login") { showLogin(); throw new Error("signed out"); }
  if (!res.ok) {
    // (A bare name several people share: the answer says who they are.)
    const choices = data && Array.isArray(data.choices) && data.choices.length ? ` ${data.choices.join(", ")}` : "";
    throw new Error(((data && data.error) || res.statusText) + choices);
  }
  // Who may see what changed with it: also a photo shared by itself once a face is confirmed.
  if (data && data.rules && opts.method) putRules(data.rules);
  return data;
}

// ---- login ----

let shownTo = null;  // the login this page has shown its library to (start())

export function showLogin() {
  state.items = [];  // the next login must never see the last one's photos or documents
  $("#app").hidden = true; $("#scene").hidden = true; $("#login").hidden = false;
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
    location.hash = ""; location.reload();
  });
});

// ---- start ----

export async function start() {
  shownTo = state.user.username;
  $("#login").hidden = true; $("#welcome").hidden = true; $("#app").hidden = false;
  $("#me-name").textContent = state.user.display_name;
  $("#me-av").textContent = (state.user.display_name || state.user.username || "?").trim().charAt(0).toUpperCase();
  $("#help-open").hidden = !state.user.can_edit;
  $("#help-more").hidden = !state.user.can_edit;
  $("#help-group").hidden = !state.user.can_edit;
  $("#admin-nav").hidden = !state.user.is_admin;
  $("#changes-open").hidden = !state.user.can_edit;
  await Promise.all([load(), fetchCollections()]);
  // Photos live in the grid; the sheet is the admin's sharing review.
  $("#photos-open").hidden = !(state.photosOn && state.user.is_admin);
  $("#share-pick").hidden = !state.user.is_admin;
  showExtrasEntry();
  showMoviesEntry();
  showUploadsEntry();
  showDiscsEntry();
  readHash();
  updateHelpCount();
  moveOldSkips();
  loadProgress();
  countProblems();
}
