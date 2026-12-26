// map.js: the library on a map: where each video and photo was taken.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// The map shows what the library shows (the same search, filters and kind), only
// placed by where it was taken instead of in a grid: a video by its map point
// (Edit details, GPS) or else its Area's town, a photo or phone video by the GPS
// point in its own file (photo-places reads them; sent for the photos a login may
// see) or its town. Items near
// each other on screen share one pin with a count; tapping it lists them.
// The map's code (Leaflet, static/leaflet.js) loads the first time a map is
// opened; its pictures come through this site (/map/tile/...).

import { coverAt, itemKind } from "./search.js";
import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { cardOf, refresh, setPlayList, thumbUrl } from "./library.js";
import { openPhotoView } from "./photos.js";
import { openScene } from "./video.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// on: the library is shown as a map; data: /api/map; pts: the results placed.
export const mp = { on: false, map: null, data: null, asking: null, tried: new Set(), itemsFor: null,
  pts: [], placedKey: "", fitKey: "", layer: null, cell: null, proj: null };

const PAGE_VERSION = (document.querySelector('meta[name="site-version"]') || {}).content || "";
const GAP = 58;  // px: items closer than this on screen share a pin (pins are 52)
const PANEL_STEP = 120;  // cards listed at a time in a pin's list

// ---- loading the map's code and the places -----------------------------------

let leaflet = null;
function loadLeaflet() {
  if (window.L) return Promise.resolve(window.L);
  if (!leaflet) leaflet = new Promise((ok, fail) => {
    const css = document.createElement("link");
    css.rel = "stylesheet";
    css.href = `/static/leaflet.css?v=${PAGE_VERSION}`;
    // (Before the site's own styles, so those win where both say something.)
    document.head.insertBefore(css, document.querySelector('link[rel="stylesheet"]'));
    const js = document.createElement("script");
    js.src = `/static/leaflet.js?v=${PAGE_VERSION}`;
    js.addEventListener("load", () => ok(window.L));
    js.addEventListener("error", () => { leaflet = null; js.remove(); fail(new Error("The map could not load.")); });
    document.head.append(js);
  });
  return leaflet;
}

async function loadPlaces() {
  if (mp.asking) return mp.asking;
  // (The items as they were when asked: if they are loaded again meanwhile, the
  // next drawing asks once more.)
  const items = state.items;
  mp.asking = api("/api/map").then(d => {
    mp.data = d;
    // Every area in the library now has its answer (placed, or not on the town
    // list): only an area seen after this asks again.
    for (const s of state.scenes.concat(state.items)) if (s.area) mp.tried.add(s.area);
    mp.itemsFor = items;
    // Photos still being gathered on the server: their points come a moment later.
    if (d.warming) setTimeout(() => { if (mp.on) loadPlaces().then(renderMap); }, 4000);
    return d;
  }).finally(() => { mp.asking = null; });
  return mp.asking;
}

// ---- where an item is ------------------------------------------------------------

/** [lat, lon, exact] for an item of the library, or null when nothing says where. */
export function placeOf(s, data) {
  if (!data) return null;
  if (Array.isArray(s.gps) && s.gps.length === 2) return [s.gps[0], s.gps[1], true];
  if (itemKind(s) === "photo") {
    const at = data.photos && data.photos[s.mid];
    if (at) return [at[0], at[1], true];
  }
  const town = s.area && data.towns && data.towns[s.area];
  return town ? [town[0], town[1], false] : null;
}

function thumbOf(s) {
  return itemKind(s) === "video" ? thumbUrl(s) : `/media/photo/${s.mid}/thumb${coverAt(s)}`;
}

// ---- showing it ----------------------------------------------------------------------

/** Grid or map: ``on`` shows the library as a map. (The address follows in refresh.) */
export function setMapView(on) {
  mp.on = !!on;
  document.body.classList.toggle("map-view", mp.on);
  $("#map-wrap").hidden = !mp.on;
  $("#grid").hidden = mp.on;
  for (const b of document.querySelectorAll("[data-libview]")) {
    const pressed = (b.dataset.libview === "map") === mp.on;
    b.classList.toggle("on", pressed);
    b.setAttribute("aria-pressed", String(pressed));
  }
  if (!mp.on) closePanel();
}

/** Draw the current results on the map (refresh calls this while it is shown). */
export async function renderMap() {
  if (!mp.on || state.home) return;
  fitHeight();
  try {
    await Promise.all([loadLeaflet(), mp.data ? null : loadPlaces()]);
  } catch (e) {
    $("#map-note").textContent = e.message || "The map could not load.";
    return;
  }
  if (!mp.on || state.home) return;
  // A video given an area since the places were asked for: ask again, once per area.
  // The photos, documents and recipes were loaded again since (something newly
  // shared with this login, new photos): their points are asked for again too.
  const fresh = state.results.filter(s => s.area && !(s.area in mp.data.towns) && !mp.tried.has(s.area));
  if (fresh.length || mp.itemsFor !== state.items) {
    for (const s of fresh) mp.tried.add(s.area);
    await loadPlaces();
    if (!mp.on || state.home) return;
  }
  makeMap();
  const pts = [];
  let approx = 0;
  for (const s of state.results) {
    const at = placeOf(s, mp.data);
    if (!at) continue;
    pts.push({ s, lat: at[0], lon: at[1], exact: at[2] });
    if (!at[2]) approx++;
  }
  mp.pts = pts;
  mp.proj = null;
  const total = state.results.length;
  const note = !total ? "" : !pts.length
    ? "Nothing here says where it was taken yet."
    : `${pts.length.toLocaleString()} of ${total.toLocaleString()} on the map`
      + (approx ? ` · ${approx.toLocaleString()} by town only` : "")
      + (pts.length < total && state.user && state.user.can_edit ? ". Give a video an Area (Edit details) to put it here." : "");
  $("#map-note").textContent = note;
  mp.map.invalidateSize();
  // Zoom to what is shown when the question changed (not when coming back to it).
  const key = pts.length + ":" + pts.slice(0, 50).map(p => p.s.id).join("|");
  if (key !== mp.fitKey) {
    mp.fitKey = key;
    closePanel();
    if (pts.length) {
      const b = window.L.latLngBounds(pts.map(p => [p.lat, p.lon]));
      mp.map.fitBounds(b, { padding: [40, 40], maxZoom: 12, animate: false });
    } else mp.map.setView([30, 0], 2, { animate: false });
  }
  draw();
}

function makeMap() {
  if (mp.map) return;
  const L = window.L;
  mp.map = L.map($("#map"), { worldCopyJump: true, minZoom: 2, maxZoom: 19, zoomSnap: 1 });
  if (mp.data.tiles) {
    L.tileLayer("/map/tile/{z}/{x}/{y}.png", { maxZoom: 19, attribution: mp.data.credit || "" }).addTo(mp.map);
  } else $("#map").classList.add("no-tiles");
  mp.layer = L.layerGroup().addTo(mp.map);
  mp.map.on("moveend", draw);
  mp.map.setView([30, 0], 2, { animate: false });
}

// Items near each other on screen share a pin. Going through them in the
// library's order, each one joins the first pin within GAP px of it, or starts a
// pin of its own where it is; so no two pins are closer than GAP and none
// covers another. A pin shows its first item's picture and how many it holds.
function draw() {
  if (!mp.map || !mp.on) return;
  const L = window.L, map = mp.map, z = map.getZoom();
  if (!mp.proj || mp.proj.z !== z) {
    mp.proj = { z, xy: mp.pts.map(p => map.project([p.lat, p.lon], z)) };
  }
  const view = map.getPixelBounds();
  const pad = GAP * 2;
  const near = new Map(), cells = [];  // near: grid square -> pins starting in it
  mp.pts.forEach((p, i) => {
    const xy = mp.proj.xy[i];
    if (xy.x < view.min.x - pad || xy.x > view.max.x + pad || xy.y < view.min.y - pad || xy.y > view.max.y + pad) return;
    const gx = Math.floor(xy.x / GAP), gy = Math.floor(xy.y / GAP);
    let c = null;
    for (let dx = -1; dx <= 1 && !c; dx++) for (let dy = -1; dy <= 1 && !c; dy++) {
      for (const d of near.get((gx + dx) + ":" + (gy + dy)) || []) {
        if (Math.abs(d.x - xy.x) < GAP && Math.abs(d.y - xy.y) < GAP) { c = d; break; }
      }
    }
    if (!c) {
      c = { items: [], x: xy.x, y: xy.y, exact: 0 };
      cells.push(c);
      const k = gx + ":" + gy;
      if (!near.has(k)) near.set(k, []);
      near.get(k).push(c);
    }
    c.items.push(p); if (p.exact) c.exact++;
  });
  mp.layer.clearLayers();
  for (const c of cells) {
    const n = c.items.length;
    const at = map.unproject([c.x, c.y], z);
    const first = c.items.find(p => p.exact) || c.items[0];
    const icon = L.divIcon({
      className: "mpin" + (c.exact ? "" : " approx"), iconSize: [52, 52],
      html: `<img src="${esc(thumbOf(first.s))}" alt="" loading="lazy" data-drop-broken>${n > 1 ? `<b>${n > 999 ? Math.round(n / 100) / 10 + "k" : n}</b>` : ""}`,
    });
    const title = n === 1 ? (first.s.title || "") : `${n} here`;
    const m = L.marker(at, { icon, title, keyboard: true, riseOnHover: true });
    m.on("click", () => openCell(c));
    mp.layer.addLayer(m);
  }
}

// ---- a pin's list -----------------------------------------------------------------

function openCell(c) {
  const items = c.items.map(p => p.s);
  if (items.length === 1) { openOne(items[0], items); return; }
  mp.cell = { items, shown: PANEL_STEP, bounds: window.L.latLngBounds(c.items.map(p => [p.lat, p.lon])) };
  renderPanel();
}

function openOne(s, among) {
  if (itemKind(s) === "video") {  // (a tape's video): Next goes through this pin's videos
    setPlayList(among.map(x => x.id), "in this place");
    openScene(s.id); return;
  }
  const same = among.filter(x => itemKind(x) === itemKind(s));
  openPhotoView(same, same.findIndex(x => x.id === s.id));
}

function renderPanel() {
  const c = mp.cell, panel = $("#map-panel");
  if (!c) { panel.hidden = true; panel.innerHTML = ""; return; }
  // (One town for all of them: say which.)
  const areas = new Set(c.items.map(s => s.area || ""));
  const where = areas.size === 1 ? [...areas][0].split(",")[0].trim() : "";
  const spot = c.bounds.getNorthEast().equals(c.bounds.getSouthWest());
  const canZoom = !spot && mp.map.getZoom() < mp.map.getMaxZoom();
  const list = c.items.slice(0, c.shown);
  panel.innerHTML = `<div class="mp-head"><b>${c.items.length.toLocaleString()} ${where ? `in or near ${esc(where)}` : "here"}</b>
      <span class="grow"></span>${canZoom ? `<button type="button" class="pillbtn" data-map-zoom>Zoom in</button>` : ""}
      <button type="button" class="icon" data-map-close aria-label="Close">&times;</button></div>
    <div class="grid mp-grid">${list.map(s => cardOf(s)).join("")}</div>
    ${c.items.length > list.length ? `<button type="button" class="pillbtn big grid-more" data-map-more>Show more (${list.length} of ${c.items.length})</button>` : ""}`;
  panel.hidden = false;
  panel.scrollTop = 0;
}

function closePanel() { mp.cell = null; renderPanel(); }

// The map fills the window below the filters (above the tab bar on a phone).
function fitHeight() {
  const wrap = $("#map-wrap");
  if (wrap.hidden) return;
  const top = wrap.getBoundingClientRect().top + window.scrollY;
  const bar = $("#tabbar");
  const below = bar && bar.offsetHeight && getComputedStyle(bar).display !== "none" ? bar.offsetHeight : 0;
  wrap.style.height = Math.max(320, window.innerHeight - top - below - 12) + "px";
  if (mp.map) mp.map.invalidateSize();
}

setup.push(() => {
  document.addEventListener("click", ev => {
    const t = ev.target.closest("[data-libview]");
    if (!t) return;
    const on = t.dataset.libview === "map";
    if (on === mp.on) return;
    setMapView(on); refresh(); window.scrollTo(0, 0);
  });
  // A pin's list: its cards open the video, or step through the pictures of that
  // pin (not the whole library); the buttons zoom in, show more, close.
  $("#map-panel").addEventListener("click", ev => {
    const t = ev.target.closest("[data-open],[data-open-item],[data-map-zoom],[data-map-close],[data-map-more]");
    if (!t || !mp.cell) return;
    if (t.dataset.open) {
      // Next goes through this pin's videos; the page's own handler opens it
      // (at the moment a search found, data-at, like any card).
      setPlayList(mp.cell.items.map(x => x.id), "in this place");
    } else if (t.dataset.openItem) {
      ev.preventDefault(); ev.stopPropagation();
      const s = mp.cell.items.find(x => x.id === t.dataset.openItem);
      if (s) openOne(s, mp.cell.items);
    } else if (t.hasAttribute("data-map-zoom")) {
      const b = mp.cell.bounds; closePanel();
      mp.map.fitBounds(b, { padding: [60, 60], maxZoom: 18 });
    } else if (t.hasAttribute("data-map-close")) closePanel();
    else if (t.hasAttribute("data-map-more")) { mp.cell.shown += PANEL_STEP; renderPanel(); }
  }, true);
  window.addEventListener("resize", () => { if (mp.on) fitHeight(); });
  // Escape closes a pin's list, unless something open over the map takes it
  // (looked at before anything else hears the key: the viewer closes on it too).
  document.addEventListener("keydown", ev => {
    if (ev.key === "Escape" && mp.cell && !document.querySelector('[role="dialog"]:not([hidden])')
        && $("#me-menu").hidden) closePanel();
  }, true);
});
