// finder.js: one search box at a time. Where a place can be looked through itself (Movies,
// TV shows, Discs and requests, People, Family trees), the box in the top bar does that, in
// place of the library's search. On a phone the top bar is away there, and the place's own
// box shows instead (app.css); what is looked for is the same in both.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $ } from "./core.js";
import { openSection } from "./nav.js";
import { findTitle, mv } from "./movies.js";
import { dc, findDisc, hasDiscs } from "./discs.js";
import { findPerson, pp } from "./people.js";
import { findInTree } from "./tree.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// By section: ``says`` what is found there, ``is`` what is being looked for, ``find`` with every
// letter; ``list``: names the browser offers, and ``pick`` once one is chosen. From one
// movie's or person's page the first letter leads to all of them.
const title = tv => ({ says: tv ? "Find a show" : "Find a movie", is: () => mv.id ? "" : mv.q, find: v => findTitle(v, tv) });
const FINDERS = {
  "movies-open": () => title(false),
  "shows-open": () => title(true),
  // (With no list of discs there is nothing to find here but a movie to ask for: the ones there are come first.)
  "discs-open": () => hasDiscs() ? { says: "Find a disc", is: () => dc.q, find: findDisc } : { ...title(false), is: () => "" },
  "people-open": () => ({ says: "Find a person", is: () => pp.who || pp.want || pp.tab !== "named" ? "" : pp.q, find: findPerson }),
  "tree-open": () => ({ says: "Find someone in the tree", list: "tree-names", pick: findInTree }),
};
const finder = () => (FINDERS[openSection()] || (() => null))();

/** The top bar's box goes by the place shown. */
export function syncFinder() {
  const f = finder(), box = $("#find");
  $("#q").hidden = !!f; box.hidden = !f;
  if (!f) { box.value = ""; return; }
  if (box.placeholder !== f.says) { box.placeholder = box.ariaLabel = f.says; if (f.list) box.value = ""; }
  if (f.list) box.setAttribute("list", f.list); else box.removeAttribute("list");
  if (f.is && box.value !== f.is()) box.value = f.is();  // (else it stays as it is under the cursor)
}

setup.push(() => {
  $("#find").addEventListener("input", ev => { const f = finder(); if (f && f.find) f.find(ev.target.value); });
  $("#find").addEventListener("change", ev => { const f = finder(); if (f && f.pick) f.pick(ev.target); });
});
