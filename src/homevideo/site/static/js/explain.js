// explain.js: "Who can see what": what private and shared mean here, in a few plain words.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// It says what the server does (site/access.py), so a change to who sees what changes this
// too. For the keeper the words are their own: they see what the others keep private.

import { CIRCLE, everyone, keeperName, listed, onlyYou, others } from "./owners.js";
import { SHARING, neverShared } from "./search.js";
import { $, esc, state } from "./core.js";
import { closeSheet, openSheet } from "./account.js";
import { syncAddress } from "./address.js";
import { closeSections } from "./nav.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

export const ex = { session: 0 };

export function openExplain() {
  ex.session++;
  openSheet("#explain");
  const keep = keeperName(), all = everyone(), adding = state.adding;
  const why = keep ? `<p>${esc(keep)} is included because ${esc(keep)} looks after the server and could open the files there anyway. For something nobody else may ever read, use a safe place of your own.</p>`
    : CIRCLE.keeper ? "<p>You look after the server, so you also see what the others keep private. The site tells them so, everywhere it says private.</p>" : "";
  const never = SHARING.on ? `<p>${esc(neverShared())}</p>` : "";
  const some = !others().length ? "" : keep ? `<p>Or only the people you choose, and ${esc(keep)}.</p>` : "<p>Or only the people you choose.</p>";
  $("#explain-body").innerHTML = `<div class="add-page explain"><h2>Who can see what</h2>
    <section class="ex-box private"><h3><span aria-hidden="true">🔒</span> Private</h3>
      <p>${esc(onlyYou().replace(/^o/, "O"))} see${keep ? "" : " what you keep private"}${keep ? " it. Nobody else in the family does." : "."}</p>${never}${why}</section>
    <section class="ex-box"><h3><span aria-hidden="true">👥</span> Shared</h3>
      <p>${all ? `Everyone in the family sees it: ${esc(all)}.` : "Everyone in the family sees it."}</p>${some}
      <p>You can take it back at any time. Someone may have saved a copy before that.</p></section>
    <ul class="ex-more">
      <li>What you add is yours. Only you can share it, stop sharing it${adding ? " or delete it" : ""}.</li>
      ${adding ? `<li>Deleted something by mistake? You can get it back for ${adding.days} days, from "Recently deleted" in My things.</li>` : ""}
      ${adding && adding.faces ? `<li>The server looks for faces in the photos you add. It does that itself and sends them nowhere. The names it guesses are shown only to ${keep ? `${state.user.is_admin ? "you and " : ""}${esc(keep)}` : "you"}, never to the others you share a photo with.</li>` : ""}
      <li>Only people with a family login can get in. Nobody else can see anything here.</li>
      ${CIRCLE.moviesOnly.length ? `<li>${esc(listed(CIRCLE.moviesOnly))} can sign in for movies and TV shows only, and ${CIRCLE.moviesOnly.length > 1 ? "see" : "sees"} none of this, not even what everyone in the family sees.</li>` : ""}
      ${adding && !adding.backed_up ? "<li>Keep your own copies too. There is only one copy of what you put here for now.</li>" : ""}
    </ul>
    ${adding ? `<button type="button" class="primary add-big" data-ex-add>Add photos or documents</button>` : ""}</div>`;
}

setup.push(() => {
  $("#explain-open").addEventListener("click", () => { closeSections(); openExplain(); syncAddress(); });
  $("#mine-head").addEventListener("click", ev => { if (ev.target.closest("[data-explain]")) $("#explain-open").click(); });
  $("#explain-close").addEventListener("click", () => { ex.session++; closeSheet("#explain"); syncAddress(); });
  $("#explain-body").addEventListener("click", ev => { if (ev.target.closest("[data-ex-add]")) { $("#explain-close").click(); $("#add-open").click(); } });
});
