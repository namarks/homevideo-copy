// whoami.js: who the login is in the family: asked once, on a first visit, and kept.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { closeSheet } from "./account.js";
import { bornMark, cropAttr, initial, lazyCrops, pp, renderPeople } from "./people.js";
import { tr, treeForPeople } from "./tree.js";
import { renderHome } from "./home.js";
import { inputs, syncAddress } from "./address.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

const FIRST = 8;  // how many are offered before a name is typed

const living = () => ((tr.data && tr.data.people) || []).filter(p => p.name && p.kind !== "pet" && !p.died);

/** Those it could be: whoever is called what the login is called first, then the most pictured. */
function candidates(q) {
  const words = t => t.toLowerCase().split(/\s+/).filter(Boolean);
  const mine = new Set(words(`${state.user.display_name || ""} ${state.user.username}`));
  const like = p => (p.id === tr.data.me ? 4 : 0) + words(p.name).filter(w => mine.has(w)).length;
  return living().filter(p => !q || words(p.name).some(w => w.startsWith(q)) || p.name.toLowerCase().includes(q))
    .sort((a, b) => like(b) - like(a) || !!b.cover - !!a.cover || (b.videos || 0) - (a.videos || 0)).slice(0, q ? 24 : FIRST);
}

function render() {
  const q = $("#whoami-q").value.trim().toLowerCase(), list = candidates(q);
  $("#whoami-list").innerHTML = list.map(p => `<button type="button" class="pcard" data-who-am="${p.id}"><span class="pimg"${cropAttr(p.cover)}>${p.cover ? "" : `<b>${initial(p.name)}</b>`}</span>
      <span class="pname">${esc(p.name)}</span><span class="pmeta">${esc(bornMark({ name: p.name, born: (p.born || "").slice(0, 4) }))}</span></button>`).join("") || `<p class="muted">Nobody by that name yet.</p>`;
  lazyCrops($("#whoami-list"));
}

function ask() {
  $("#whoami-q").value = ""; $("#whoami-msg").textContent = "";
  $("#whoami-q").hidden = living().length <= FIRST;
  $("#whoami").hidden = false;
  render();
  syncAddress();  // (a place like any other: Back leaves it)
}

/** The question, from its address or the account sheet. (Anything tapped, or gone somewhere
 * else (``still``), before the family tree came: it does not come up over that.) */
export async function askWho(still = () => true) {
  const taps = inputs;
  if (!tr.data) await treeForPeople();
  if (taps === inputs && still() && living().length) ask();
}

/** Home begins with the family of whoever is signed in; ``first``: they have just come in
 * by their welcome link. Asked where that isn't known, once, and only over Home (the one
 * place with nothing in its address): a link someone was sent opens what it is a link to. */
export async function meetFamily(first) {
  const taps = inputs;
  if (state.facesOn === false || !await treeForPeople()) return;
  // (Someone already on their way somewhere is not stopped for it: next time.)
  if (!state.user.asked_who && taps === inputs && (first || tr.data.me == null) && !location.hash && living().length) ask();
  if (state.home) renderHome();
}

async function say(id) {
  $("#whoami-msg").textContent = "";
  try { state.user = (await api("/api/me", { method: "POST", body: { i_am: id } })).user; }
  catch (e) { $("#whoami-msg").textContent = e.message; return; }
  $("#whoami").hidden = true;
  syncAddress();
  await treeForPeople();  // (also after "Skip this": who they were said to be is taken back)
  if (state.home) renderHome();
  if (!$("#people").hidden && !pp.who && !pp.want && pp.list) renderPeople();  // (its groups and words go by who one is)
}

/** On the account sheet: who this login is, and a way to say it (again). */
export function accountWho() {
  const p = tr.data && tr.data.people.find(q => q.id === tr.data.me);
  $("#account-who").hidden = !living().length;
  $("#account-who-is").textContent = p ? `On the family tree you are ${p.name}. Home and People start with your own family.`
    : "Say who you are, and Home and People start with your own family.";
  $("#account-who-change").textContent = p ? "That is not me" : "Say who you are";
}

setup.push(() => {
  $("#whoami-q").addEventListener("input", render);
  $("#whoami-skip").addEventListener("click", () => say(null));
  $("#whoami-list").addEventListener("click", ev => {
    const t = ev.target.closest("[data-who-am]");
    if (t) say(+t.dataset.whoAm);
  });
  $("#account-who-change").addEventListener("click", () => { closeSheet("#account"); askWho(); });
});
