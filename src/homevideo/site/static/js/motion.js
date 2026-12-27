// motion.js: how things arrive, leave and change places. Nothing here says anything new.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// A picture that is opened grows from where it was tapped, and goes back there when it is
// closed. A picture still on its way has its own colour in its place (``data-c``, worked
// out by the server) and comes in softly. Whoever asked their device for less movement
// gets none of it.

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

const less = matchMedia("(prefers-reduced-motion: reduce)");
const EASE = "cubic-bezier(.2, .8, .2, 1)", GROW = 300, SHRINK = 240, COMES = 220;
const LATE = 150;  // a picture there sooner than this (ms) was kept from before: it just stands there

// ---- pictures arriving -------------------------------------------------------------

const since = new WeakMap();  // picture -> when it was put on the page

function prepare(el, now) {
  for (const img of el.tagName === "IMG" ? [el] : el.getElementsByTagName("img")) {
    if (img.dataset.c) img.style.backgroundColor = `#${img.dataset.c}`;  // (the page allows no inline styles)
    if (img.loading === "lazy") since.set(img, now);
  }
}

setup.push(() => {
  new MutationObserver(list => {
    const now = performance.now();
    for (const m of list) for (const n of m.addedNodes) if (n.nodeType === 1) prepare(n, now);
  }).observe(document.body, { childList: true, subtree: true });
  document.addEventListener("load", ev => {
    const at = since.get(ev.target);
    if (at === undefined) return;
    since.delete(ev.target);
    if (performance.now() - at > LATE && !less.matches) ev.target.animate([{ opacity: 0 }, { opacity: 1 }], { duration: COMES, easing: "ease-out" });
  }, true);
});

// ---- a picture that is opened, and closed again ----------------------------------------

const OPENS = "[data-open],[data-open-item],[data-home-scene],[data-home-item],[data-around],[data-next]";
// The picture of the last thing tapped that opens, as it stood then: what opens may draw
// the row it was in afresh (Next up) before it is asked where to grow from.
let tapped = null;  // {src, shape, from, round, at}

const pictureIn = el => (el.closest(".hero") || el).querySelector(".hero-pic, img");
const inView = r => r.width > 8 && r.height > 8 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
/** The attribute that gives a photo's place its colour while the picture is on its way. */
export const inColour = x => (/^[0-9a-f]{3}$/.test(x.c || "") ? ` data-c="${x.c}"` : "");

/** Where a picture of this shape (width to height) stands in a box, whole. */
export function fitIn(box, shape) {
  const w = Math.min(box.width, box.height * shape), h = w / shape;
  return { left: box.left + (box.width - w) / 2, top: box.top + (box.height - h) / 2, width: w, height: h };
}
const css = (r, round) => ({ left: `${r.left}px`, top: `${r.top}px`, width: `${r.width}px`, height: `${r.height}px`, borderRadius: round });

function fly(el, from, to, rounds, time, done) {
  el.className = "fly";
  Object.assign(el.style, css(to, rounds[1]));
  document.body.append(el);
  const end = () => { el.remove(); if (done) done(); };
  el.animate([css(from, rounds[0]), css(to, rounds[1])], { duration: time, easing: EASE }).finished.then(end, end);
}

/** What was tapped grows into ``box`` (an element), where ``shown`` (the large picture) then stands. */
export function growInto(box, shown) {
  const was = tapped;
  tapped = null;
  if (!was || less.matches || performance.now() - was.at > 700) return;
  const room = box.getBoundingClientRect();
  if (!room.width || !room.height) return;
  const copy = new Image();
  copy.src = was.src;
  copy.alt = "";
  // (Not there twice: the large one shows when this has arrived.)
  shown.style.opacity = "0";
  fly(copy, was.from, fitIn(room, was.shape), [was.round, "0px"], GROW, () => { shown.style.opacity = ""; });
}

/** The large picture (an <img> or a <video>) goes back to its place on the page under it,
 * when that is in view. Called before what shows it is closed. */
export function shrinkTo(shown, selector) {
  if (less.matches || !shown) return;
  const from = shown.closest("#scene, #photo-view");
  const back = [...document.querySelectorAll(selector)].map(pictureIn).find(i => i && !from.contains(i) && inView(i.getBoundingClientRect()));
  const video = shown.tagName === "VIDEO", w = video ? shown.videoWidth : shown.naturalWidth, h = video ? shown.videoHeight : shown.naturalHeight;
  if (!back || !w || !h) return;
  let copy;
  if (video) {
    copy = document.createElement("canvas");
    copy.width = Math.min(w, 960); copy.height = Math.round(copy.width * h / w);
    try { copy.getContext("2d").drawImage(shown, 0, 0, copy.width, copy.height); } catch (e) { return; }
  } else { copy = new Image(); copy.src = shown.currentSrc || shown.src; copy.alt = ""; }
  fly(copy, fitIn(shown.getBoundingClientRect(), w / h), back.getBoundingClientRect(), ["0px", getComputedStyle(back.parentElement).borderRadius], SHRINK);
}

setup.push(() => {
  document.addEventListener("click", ev => {
    const el = ev.target.closest && ev.target.closest(OPENS), img = el && pictureIn(el);
    const from = img && img.naturalWidth ? img.getBoundingClientRect() : null;
    tapped = from && inView(from) ? { src: img.currentSrc || img.src, shape: img.naturalWidth / img.naturalHeight, from,
      round: getComputedStyle(img.parentElement).borderRadius, at: performance.now() } : null;
  }, true);
});
