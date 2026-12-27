// suggest.js: under the search, from the first letter on: who and what it could be about.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, esc, state } from "./core.js";
import { coverAt, itemKind, photoShown } from "./search.js";
import { refresh, shortName, thumbUrl } from "./library.js";
import { bornMark, cropAttr, initial, lazyCrops, pp } from "./people.js";
import { inColour } from "./motion.js";
import { secondScans } from "./stacks.js";
import { ideasFor, ideasOf, usualIdeas } from "./ideas.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// What there is to look for, found once and again when the library, the people or what
// is left out changed (`setScenes` makes ``byId`` afresh with every change to a video or photo).
let known = { ideas: [] };
function allIdeas() {
  const people = pp.list ? pp.list.named : null;
  const out = [...state.hideCls].sort().join();
  if (known.byId !== state.byId || known.items !== state.items || known.people !== people || known.out !== out) {
    const again = secondScans(state.items);  // (another scan of the same page is in no list)
    const list = state.scenes.filter(s => !s.blank).concat(state.items.filter(x => !again.has(x.id) && photoShown(x, state.hideCls)));
    // (What someone is called at home finds them too: "Pop".)
    const called = name => Object.entries(state.vocab.aliases || {}).filter(([, n]) => n === name).map(([a]) => a);
    const who = people ? people.map(p => ({ name: p.name, n: (p.videos || 0) + (p.photos || 0), more: called(p.name), cover: p.cover, born: bornMark(p) }))
      : (state.vocab.names || []).map(name => ({ name, n: 1, more: called(name) }));
    known = { byId: state.byId, items: state.items, people, out, ideas: ideasOf(list, who, shortName) };
  }
  return known.ideas;
}

let shown = { kept: "", list: [] };

const pictureOf = i => i.kind === "person" ? `<span class="pimg"${cropAttr(i.person)}>${i.person ? "" : `<b>${initial(i.label)}</b>`}</span>`
  : `<span class="sg-pic">${i.cover ? `<img loading="lazy" decoding="async" src="${itemKind(i.cover) === "video" ? thumbUrl(i.cover) : `/media/photo/${i.cover.mid}/thumb${coverAt(i.cover)}`}" alt=""${inColour(i.cover)} data-drop-broken>` : ""}</span>`;

/** Drawn with the library (refresh). ``sure``: whether what it shows holds what was typed;
 * if not, that is said, with what people often look for. */
export function renderSuggest(sure) {
  const el = $("#suggest"), typed = $("#q").value.trim();
  if (!typed || state.home) { el.hidden = true; el.innerHTML = ""; el.dataset.is = ""; shown = { kept: "", list: [] }; return; }
  shown = ideasFor(allIdeas(), typed);
  const lost = !sure && !shown.list.length;
  if (lost) shown = { kept: "", list: usualIdeas(allIdeas()) };
  const html = `${lost ? `<p class="sg-none"><b>Nothing fits “${esc(typed)}”.</b> Try a first name, a place or a year. Often looked for:</p>` : ""}
    <div class="sg-row">${shown.list.map((i, n) => `<button type="button" class="sg" data-idea="${n}">${pictureOf(i)}<span class="sg-t"><b>${esc(i.label)}</b><small class="muted">${esc(i.note)}</small></span></button>`).join("")}</div>`;
  el.hidden = !shown.list.length && !lost;
  if (el.dataset.is === html) return;  // (the same ones: they stay as they are under a finger)
  el.dataset.is = html;
  el.innerHTML = html;
  lazyCrops(el);
}

setup.push(() => {
  $("#suggest").addEventListener("click", ev => {
    const t = ev.target.closest("[data-idea]"), i = t && shown.list[+t.dataset.idea];
    if (!i) return;
    $("#q").value = shown.kept;
    for (const [k, v] of Object.entries(i.pick)) state.picked[k] = new Set(v);
    refresh();
    window.scrollTo(0, 0);
  });
});
