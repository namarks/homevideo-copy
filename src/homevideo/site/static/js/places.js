// places.js: "Where was it?" town suggestions.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { norm } from "./search.js";
import { enc, esc, state } from "./core.js";
import { api } from "./session.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- "Where was it?": town suggestions as you type, typos forgiven -----------
// The server matches against places already used on the videos (shown first)
// and an offline list of world towns, so "san frnaciso" offers San Francisco.

export function placeInput(value, placeholder) {
  return `<span class="place-box"><input name="area" data-place value="${esc(value || "")}" maxlength="200"
      placeholder="${esc(placeholder)}" autocomplete="off" autocapitalize="words" spellcheck="false"
      role="combobox" aria-autocomplete="list" aria-expanded="false"><span class="place-list" role="listbox" hidden></span></span>`;
}

const placeTimers = new WeakMap();

function placeList(input) { return input.parentElement.querySelector(".place-list"); }

function closePlaces(input) {
  const list = placeList(input);
  list.hidden = true; list.innerHTML = "";
  input.setAttribute("aria-expanded", "false");
}

function localPlaces(q) {
  const n = norm(q);
  return (state.vocab.areas || []).filter(a => norm(a).includes(n)).slice(0, 8)
    .map(name => ({ name, used: 1 }));
}

async function suggestPlaces(input) {
  const q = input.value.trim();
  if (q.length < 2) return closePlaces(input);
  let places;
  try { places = (await api(`/api/places?q=${enc(q)}`)).places; }
  catch (e) { places = localPlaces(q); }
  if (input.value.trim() !== q || document.activeElement !== input) return;
  const list = placeList(input);
  if (!places.length || (places.length === 1 && places[0].name === q)) return closePlaces(input);
  list.innerHTML = places.map((p, i) => `<button type="button" role="option" class="place-opt${i ? "" : " on"}"
      data-place-pick="${esc(p.name)}" tabindex="-1">${esc(p.name)}${p.used ? `<small>${p.used === 1 ? "used once" : `used ${p.used}×`}</small>` : ""}</button>`).join("");
  list.hidden = false;
  input.setAttribute("aria-expanded", "true");
  list.scrollIntoView({ block: "nearest" });  // clear of the phone's bottom bar
}

function pickPlace(input, name) {
  input.value = name;
  closePlaces(input);
  input.dispatchEvent(new Event("change", { bubbles: true }));
}

setup.push(() => {
  document.addEventListener("input", ev => {
    const input = ev.target;
    if (!input.matches || !input.matches("input[data-place]")) return;
    clearTimeout(placeTimers.get(input));
    placeTimers.set(input, setTimeout(() => suggestPlaces(input), 120));
  });

  document.addEventListener("keydown", ev => {
    const input = ev.target;
    if (!input.matches || !input.matches("input[data-place]")) return;
    const list = placeList(input);
    if (list.hidden) return;
    const opts = [...list.querySelectorAll(".place-opt")];
    let at = opts.findIndex(o => o.classList.contains("on"));
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      at = (at + (ev.key === "ArrowDown" ? 1 : -1) + opts.length) % opts.length;
      opts.forEach((o, i) => o.classList.toggle("on", i === at));
    } else if (ev.key === "Enter" && at >= 0) {
      ev.preventDefault();
      pickPlace(input, opts[at].dataset.placePick);
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      closePlaces(input);
    }
  });

  // pointerdown, not click: picking must win over the input losing focus
  document.addEventListener("pointerdown", ev => {
    const opt = ev.target.closest && ev.target.closest("[data-place-pick]");
    if (opt) {
      ev.preventDefault();
      pickPlace(opt.closest(".place-box").querySelector("input"), opt.dataset.placePick);
      return;
    }
    for (const input of document.querySelectorAll("input[data-place]")) {
      if (!input.parentElement.contains(ev.target)) closePlaces(input);
    }
  });

  document.addEventListener("focusout", ev => {
    const input = ev.target;
    if (input.matches && input.matches("input[data-place]")) setTimeout(() => closePlaces(input), 150);
  });
});
