// shows.js: a TV show's page: its seasons and their episodes. The posters, the opening
// and closing and the player are the movies' (movies.js).
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc } from "./core.js";
import { fmtDur } from "./library.js";
import { syncAddress } from "./address.js";
import { bar, isStarted, lasts, mv, renderPage } from "./movies.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

/** "S1 E2" (a special: "Special 2"). */
export const episodeCode = e => e.season ? `S${e.season} E${e.episode}` : `Special ${e.episode}`;
const aired = day => new Date(`${day}T12:00`).toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
const seasonName = n => n ? `Season ${n}` : "Specials";
const countOf = (n, what) => `${n} ${what}${n === 1 ? "" : "s"}`;
/** How much of a show there is: its seasons, or its episodes while there is one season. */
export const sizeOf = show => show.seasons.length > 1 ? countOf(show.seasons.filter(Boolean).length, "season") : countOf(show.episode_count, "episode");

/** The season on the page: the one chosen, else the one of the episode to go on with. */
function seasonShown() {
  const { series, episodes } = mv.data, next = episodes.find(e => e.id === (mv.play || series.next));
  return series.seasons.includes(mv.season) ? mv.season : next ? next.season : series.seasons.find(Boolean) ?? series.seasons[0];
}

export function showHtml() {
  const { series: s, episodes } = mv.data;
  const facts = [s.year, sizeOf(s), s.certification, s.rating ? `★ ${(+s.rating).toFixed(1)}` : ""];
  const next = episodes.find(e => e.id === s.next), first = next || episodes.find(e => e.season) || episodes[0];
  const season = seasonShown();
  const button = (e, words, more = "") => `<button type="button" class="${more ? "pillbtn big" : "primary"}" data-mv-play="${esc(e.id)}"${more}>${words}</button>`;
  return `
      <div class="mv-hero">
        ${s.art.includes("poster") ? `<img class="mv-hero-poster" src="/media/art/${enc(s.id)}/poster" alt="" data-drop-broken>` : ""}
        <div class="mv-about">
          <h1>${esc(s.title)}</h1>
          <p class="mv-facts">${facts.filter(Boolean).map(f => `<span>${esc(f)}</span>`).join("")}</p>
          ${s.genres.length ? `<p class="muted">${s.genres.map(esc).join(", ")}</p>` : ""}
          <p class="mv-plot">${esc(s.overview)}</p>
          <div class="mv-do"${mv.play ? " hidden" : ""}>
            ${isStarted(first) ? button(first, `▶ Resume ${episodeCode(first)} from ${fmtDur(first.progress.position)}`) + button(first, "Start over", ' data-at="0"')
              : button(first, `▶ Play ${episodeCode(first)}`)}
          </div>
        </div>
      </div>
      <section class="mv-row">
        ${s.seasons.length > 1 ? `<div class="tv-seasons" role="group" aria-label="Seasons">${[...s.seasons].sort((a, b) => !a - !b || a - b).map(n =>
          `<button type="button" class="pillbtn big" data-tv-season="${n}" aria-pressed="${n === season}">${seasonName(n)}</button>`).join("")}</div>` : `<h2>${seasonName(season)}</h2>`}
        <ol class="tv-list">${episodes.filter(e => e.season === season && !e.shares).map(e => rowHtml(e, episodes)).join("")}</ol>
      </section>
      <p class="scene-report"><button type="button" class="link small" data-report>Something wrong with this show? Report a problem</button></p>`;
}

/** One line of the list: an episode, or the two (or more) that are one file. */
function rowHtml(e, episodes) {
  const rest = episodes.filter(x => x.shares === e.id), all = [e, ...rest];
  const seen = all.some(x => x.progress && x.progress.watched);
  // (The one of them watched last says where the file was left.)
  const now = all.filter(x => x.progress).sort((a, b) => b.progress.updated_at - a.progress.updated_at)[0] || e;
  const number = rest.length ? `${e.episode}–${rest[rest.length - 1].episode}` : e.episode;
  const facts = [lasts(e.runtime * all.length), e.air_date ? aired(e.air_date) : "",
    isStarted(now) ? `Stopped at ${fmtDur(now.progress.position)}` : seen ? "Watched" : ""];
  return `<li><button type="button" class="tv-ep${all.some(x => x.id === mv.play) ? " on" : ""}" data-mv-play="${esc(now.id)}">
      <span class="ex-pic"><img src="/media/still/${enc(e.id)}/0" alt="" loading="lazy" decoding="async" data-drop-broken>${bar(now)}</span>
      <span class="tv-about"><b>${number}. ${esc(all.map(x => x.title).filter(Boolean).join(" / ") || `Episode ${e.episode}`)}</b>
        <small class="muted">${facts.filter(Boolean).map(esc).join(" · ")}</small>
        ${all.some(x => x.overview) ? `<span class="tv-plot">${esc(all.map(x => x.overview).filter(Boolean).join(" "))}</span>` : ""}</span></button></li>`;
}

setup.push(() => {
  $("#movies-body").addEventListener("click", ev => {
    const t = ev.target.closest("[data-tv-season]");
    if (!t) return;
    mv.season = +t.dataset.tvSeason;
    renderPage(); syncAddress();
    $(`[data-tv-season="${mv.season}"]`).focus({ preventScroll: true });
  });
});
