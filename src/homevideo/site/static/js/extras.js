// extras.js: naming a movie disc's extras (admins): a picture, a name, and its row in the TV app.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { api } from "./session.js";
import { closeSheet, openSheet } from "./account.js";
import { fmtDur } from "./library.js";
import { syncAddress } from "./address.js";
import { plural } from "./people.js";
import { closeSections } from "./nav.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

export const ROWS = [["bloopers", "Bloopers"], ["deleted", "Deleted scenes"], ["trailers", "Trailers"],
  ["documentaries", "Documentaries"], ["more", "More from the disc"]];
const ex = { movies: [], session: 0 };

export function openExtras() {
  openSheet("#extras");
  $("#extras-msg").textContent = "";
  $("#extras-body").innerHTML = `<p class="muted ploading">Loading…</p>`;
  syncAddress();
  return loadExtras();
}
export function closeExtras() {
  ex.session++;
  closeSheet("#extras");
  $("#extras-body").innerHTML = "";  // (a playing extra stops)
  syncAddress();
}

async function loadExtras() {
  const session = ++ex.session;
  let d;
  try { d = await api("/api/media/extras"); }
  catch (e) {
    if (session === ex.session) $("#extras-body").innerHTML = `<p class="muted changes-none">${esc(e.message)}</p>`;
    return;
  }
  if (session !== ex.session) return;  // closed, or opened again, meanwhile
  ex.movies = d.movies;
  $("#extras-body").innerHTML = ex.movies.map(m =>
    `<section class="ex-movie" data-ex-movie="${esc(m.id)}">${movieHtml(m)}</section>`).join("")
    || `<p class="muted changes-none">No movie has extras yet.</p>`;
}

function movieHtml(m) {
  const left = m.to_name ? `${plural(m.to_name, "extra")} to name` : "all named";
  // (The ones without a name come first; the rest are there to be changed.)
  const list = [...m.extras].sort((a, b) => a.named - b.named
    || (a.named ? 0 : a.title.localeCompare(b.title, undefined, { numeric: true })));
  return `<h3>${esc(m.title)}${m.year ? ` (${m.year})` : ""}: ${left}</h3>` + list.map(x => `
      <div class="ex-row" data-ex="${esc(x.id)}">
        <button type="button" class="ex-pic" data-ex-play aria-label="Play ${esc(x.title)}"${x.file.playable ? "" : " disabled"}>
          <img src="/media/still/${enc(x.id)}/0" alt="" loading="lazy">${x.runtime ? `<span>${fmtDur(x.runtime)}</span>` : ""}</button>
        <label>Name <input type="text" maxlength="200" value="${x.named ? esc(x.title) : ""}" placeholder="${esc(x.title)}"></label>
        <label>Row in the app <select>${ROWS.map(([k, word]) =>
          `<option value="${k}"${k === x.row ? " selected" : ""}>${word}</option>`).join("")}</select></label>
      </div>`).join("") + `<p class="ex-save"><button type="button" class="primary" data-ex-save>Save names</button></p>`;
}

/** Play one where its picture is (only one at a time). */
function playExtra(button) {
  for (const v of $("#extras-body").querySelectorAll("video")) v.pause();
  const video = document.createElement("video");
  video.className = "ex-pic"; video.controls = true; video.playsInline = true;
  video.src = `/media/file/${enc(button.closest("[data-ex]").dataset.ex)}`;
  button.replaceWith(video);
  video.play().catch(() => {});
}

async function saveNames(button) {
  const box = button.closest("[data-ex-movie]"), movie = ex.movies.find(m => m.id === box.dataset.exMovie);
  const changed = [];
  for (const row of box.querySelectorAll("[data-ex]")) {
    const was = movie.extras.find(x => x.id === row.dataset.ex);
    const title = row.querySelector("input").value.trim(), place = row.querySelector("select").value;
    if (title !== (was.named ? was.title : "") || place !== was.row) changed.push({ id: was.id, title, row: place });
  }
  if (!changed.length) { $("#extras-msg").textContent = "Nothing to save yet."; return; }
  const session = ex.session;
  button.disabled = true;
  try {
    const d = await api("/api/media/extras", { method: "POST", body: { extras: changed } });
    if (session !== ex.session) return;
    // (Only this movie is drawn again: names typed for another one stay.)
    const now = d.movies.find(m => m.id === movie.id);
    if (now) { ex.movies[ex.movies.indexOf(movie)] = now; box.innerHTML = movieHtml(now); }
    $("#extras-msg").textContent = "Saved.";
  } catch (e) {
    if (session === ex.session) { $("#extras-msg").textContent = e.message; button.disabled = false; }
  }
}

setup.push(() => {
  $("#extras-open").addEventListener("click", () => { closeSections(); openExtras(); });
  $("#extras-close").addEventListener("click", closeExtras);
  $("#extras-body").addEventListener("input", () => { $("#extras-msg").textContent = ""; });
  $("#extras-body").addEventListener("click", ev => {
    const play = ev.target.closest("[data-ex-play]"), save = ev.target.closest("[data-ex-save]");
    if (play) playExtra(play); else if (save) saveNames(save);
  });
});

/** The menu's entry: only for an admin of a site with movies. */
export function showExtrasEntry() { $("#extras-open").hidden = !(state.user.is_admin && state.moviesOn); }
