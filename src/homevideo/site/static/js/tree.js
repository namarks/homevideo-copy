// tree.js: the family tree, picking a person, and people to place in the tree.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { coupleMark, coupleSays, partialDate, treeGroups, treeLinks, treeWithout } from "./search.js";
import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { inputs, syncAddress } from "./address.js";
import { closeSheet, openSheet } from "./account.js";
import {
  applyCrop, closePeople, cropAttr, dateShowFor, fmtPartial, initial, openPeople, plural, pp
} from "./people.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- family tree ----
// The whole tree drawn like genealogy software: one row per generation, couples
// side by side with a line between them, children hanging from the couple.
// Drag to move around, pinch / ctrl+scroll or the buttons to zoom, tap someone
// to open them or (editors) add a relative right there: "+" slots around the
// picked person, and a list of people the site knows who aren't placed yet.

const TW = 172, TH = 66, TGAP = 22, TROW = 136;
export const tr = { session: 0, data: null, pos: {}, x: 0, y: 0, k: 1, sel: null, w: 0, h: 0, side: null,
  focus: null, mode: "close", hidden: {} };

const yearOf = t => (t || "").slice(0, 4);
// On a tree card: "born Ellsworth" when the birth surname differs from today's.
const bornAs = p => {
  if (!p.birth_name || !p.name) return "";
  const last = t => t.trim().split(/\s+/).pop().toLowerCase();
  return last(p.birth_name) !== last(p.name) ? `born ${p.birth_name.trim().split(/\s+/).pop()}` : "";
};

const lifeYears = p => {
  const b = p.born ? `${p.born_approx ? "c. " : ""}${yearOf(p.born)}` : "";
  const d = p.died ? `${p.died_approx ? "c. " : ""}${yearOf(p.died)}` : "";
  return b || d ? `${b}${d ? `–${d}` : b ? "–" : ""}` : "";
};

// The tree is drawn around one person (the "focus"), the way genealogy apps
// do: their parents above them, grandparents above those, and so on, with
// the father's family to the left and the mother's to the right. Each
// person's brothers and sisters stand next to them on the outside, with
// partners beside them and children underneath. So a family always stays
// together, and someone's in-laws never end up among their brothers and
// sisters. A relative left out of the picture (an in-law's parents, a
// generation further up) is counted on the card as "+N", and tapping that
// draws the tree around that person instead.
//
// How far it reaches: ``up`` generations of ancestors, ``down`` generations
// below the focus person and their brothers and sisters, and ``side``
// generations below the parents' brothers and sisters (cousins); ancestors
// further up get their brothers and sisters without children. Infinity
// everywhere shows everyone related by blood or marriage.
//
// Works in "slots" (one card plus a gap) across and generations down. A
// block is a set of placed people plus, per generation, the leftmost and
// rightmost slot used, so blocks can be pushed next to each other without
// overlapping on any row.
function layoutFamily(data, focus, { up = 2, down = 2, side: sideDown = 1 } = {}) {
  const people = new Map(data.people.map(p => [p.id, p]));
  const asParent = new Map(), asChild = new Map();
  for (const f of data.families) {
    f.parents.forEach(p => (asParent.get(p) || asParent.set(p, []).get(p)).push(f));
    f.children.forEach(([c]) => (asChild.get(c) || asChild.set(c, []).get(c)).push(f));
  }
  if (!people.has(focus)) focus = data.people.length ? data.people[0].id : null;
  if (focus == null) return { pos: {}, hidden: {}, focus };
  const bornKey = id => (people.get(id) || {}).born || "9999";
  const byBorn = (a, b) => bornKey(a).localeCompare(bornKey(b));
  // The family someone was born into (else any family that raised them).
  const birthFamily = id => {
    const fs = asChild.get(id) || [];
    return fs.find(f => f.children.some(([c, k]) => c === id && (!k || k === "birth"))) || fs[0];
  };
  const ended = f => !!f.until || f.kind === "divorced" || f.kind === "separated";
  const isMale = id => (people.get(id) || {}).sex === "M";
  const isFemale = id => (people.get(id) || {}).sex === "F";
  const taken = new Set();
  const take = id => { if (taken.has(id) || !people.has(id)) return false; taken.add(id); return true; };

  const block = () => ({ at: new Map(), rows: new Map() });
  const put = (b, id, x, g) => {
    b.at.set(id, { x, g });
    const r = b.rows.get(g);
    if (r) { r[0] = Math.min(r[0], x); r[1] = Math.max(r[1], x); } else b.rows.set(g, [x, x]);
    return b;
  };
  const move = (b, dx) => {
    if (!dx) return b;
    for (const v of b.at.values()) v.x += dx;
    for (const r of b.rows.values()) { r[0] += dx; r[1] += dx; }
    return b;
  };
  const merge = (a, b) => { for (const [id, v] of b.at) put(a, id, v.x, v.g); return a; };
  /** How far right b must move to stand clear of a on every row they share. */
  const clearance = (a, b, gap, skip) => {
    let d = null;
    for (const [g, r] of b.rows) {
      const q = g !== skip && a.rows.get(g);
      if (q) d = Math.max(d == null ? -Infinity : d, q[1] + 1 + gap - r[0]);
    }
    return d;
  };
  const span = b => {
    let lo = Infinity, hi = -Infinity;
    for (const r of b.rows.values()) { lo = Math.min(lo, r[0]); hi = Math.max(hi, r[1]); }
    return [lo, hi];
  };
  /** b packed against the right of a: the closest it can be without overlapping. */
  const beside = (a, b, gap) => {
    if (!a.at.size) return merge(a, b);
    const d = clearance(a, b, gap);
    move(b, d != null ? d : span(a)[1] + 1 + gap - span(b)[0]);
    return merge(a, b);
  };
  // A little air between groups that are more than one person (a couple,
  // a family) so they read as groups; none between single brothers and sisters.
  const row = blocks => {
    const out = block();
    blocks.forEach((b, i) => beside(out, b, i && (b.at.size > 1 || blocks[i - 1].at.size > 1) ? 0.35 : 0));
    return out;
  };
  const meanX = (b, ids) => ids.reduce((s, id) => s + b.at.get(id).x, 0) / ids.length;

  /** Someone with their partners next to them and their children (and theirs) below. */
  function descendants(id, g, depth, side) {
    const b = block();
    const fams = asParent.get(id) || [];
    const partners = [];
    for (const f of fams) for (const q of f.parents) if (q !== id && !partners.includes(q) && take(q)) partners.push(q);
    // Partners on the outside (away from this person's own brothers and
    // sisters). With two, the second (an ended one, if any) stands on the
    // other side, so neither couple's line runs behind the other partner.
    const former = partners.filter(q => fams.some(f => f.parents.includes(q) && ended(f)));
    const ranked = [...partners.filter(q => !former.includes(q)), ...former];
    const inner = ranked.length > 1 ? [ranked[1]] : [];
    const outer = ranked.filter(q => !inner.includes(q));
    const order = side === "left" ? [...outer.reverse(), id, ...inner] : [...inner, id, ...outer];
    order.forEach((q, i) => put(b, q, i, g));
    if (depth <= 0) return b;
    // children: each couple's children together, in the couples' order across
    const famX = f => Math.min(...f.parents.map(q => order.indexOf(q)).filter(i => i >= 0));
    const kids = [];
    for (const f of [...fams].sort((a, c) => famX(a) - famX(c))) {
      for (const [c] of [...f.children].sort(([a], [c2]) => byBorn(a, c2))) if (take(c)) kids.push(c);
    }
    if (!kids.length) return b;
    const below = row(kids.map(c => descendants(c, g + 1, depth - 1, "right")));
    // the couple stands over the middle of their children
    move(below, (order.length - 1) / 2 - meanX(below, kids));
    return merge(b, below);
  }

  /**
   * Add someone's brothers and sisters (on ``side``) and parents (above,
   * then recursively their families) to ``core``, the block they are in.
   */
  function family(core, id, side, upLeft, level) {
    const f = birthFamily(id);
    if (!f || upLeft <= 0) return core;
    const g = core.at.get(id).g;
    // brothers and sisters, half ones too (a parent's children with someone else)
    const sibIds = new Set(f.children.map(([c]) => c));
    for (const q of f.parents) for (const h of asParent.get(q) || []) h.children.forEach(([c]) => sibIds.add(c));
    const sibs = [...sibIds].filter(c => c !== id && take(c)).sort(byBorn);
    const reach = level === 0 ? down : Math.max(0, sideDown - (level - 1));
    const sibBlock = where => s => descendants(s, g, reach, where);
    let r;
    if (side === "left") r = row([...sibs.map(sibBlock("left")), core]);
    else if (side === "right") r = row([core, ...sibs.map(sibBlock("right"))]);
    else if (core.rows.get(g)[1] > core.at.get(id).x) {
      // the focus person with a partner on their right: all the brothers and
      // sisters on the left, so none stands between them and their partner
      r = row([...sibs.map(sibBlock("left")), core]);
    } else {  // older ones to the left, younger to the right
      const me = bornKey(id);
      r = row([...sibs.filter(s => bornKey(s) < me).map(sibBlock("left")), core,
        ...sibs.filter(s => bornKey(s) >= me).map(sibBlock("right"))]);
    }
    const parents = f.parents.filter(take);
    if (!parents.length) return r;
    const mid = meanX(r, [id, ...sibs]);
    // Father on the left, mother on the right (or as entered).
    parents.sort((a, b) => (isFemale(a) || isMale(b) ? 1 : 0) - (isMale(a) || isFemale(b) ? 1 : 0));
    const pside = parents.length === 1 ? (side === "right" ? "right" : "left") : null;
    const parts = parents.length === 1
      ? [family(put(block(), parents[0], 0, g - 1), parents[0], pside, upLeft - 1, level + 1)]
      : [family(put(block(), parents[0], 0, g - 1), parents[0], "left", upLeft - 1, level + 1),
        family(put(block(), parents[1], 0, g - 1), parents[1], "right", upLeft - 1, level + 1)];
    if (parts.length === 2) {
      // side by side, as close as their own relatives above allow
      const [L, R] = parts;
      move(R, Math.max(L.at.get(parents[0]).x + 1 - R.at.get(parents[1]).x, clearance(L, R, 0.35, g - 1) ?? -Infinity));
    }
    const pmid = parts.length === 2
      ? (parts[0].at.get(parents[0]).x + parts[1].at.get(parents[1]).x) / 2 : parts[0].at.get(parents[0]).x;
    parts.forEach(p => move(p, mid - pmid));
    // Their brothers' and sisters' children (cousins) share rows with this
    // family. The father's side's cousins must end up left of it: this family
    // moves right under the couple (who stay side by side). Then the mother's
    // side moves out to the right if her cousins need the room.
    const leftPart = parts.length === 2 || pside === "left" ? parts[0] : null;
    const rightPart = parts.length === 2 ? parts[1] : pside === "right" ? parts[0] : null;
    if (leftPart) {
      const d = clearance(leftPart, r, 0.35);
      if (d != null && d > 0) move(r, d);
    }
    if (rightPart) {
      const d = clearance(r, rightPart, 0.35);
      if (d != null && d > 0) move(rightPart, d);
    }
    return parts.reduce(merge, r);
  }

  take(focus);
  const all = family(descendants(focus, 0, down, "center"), focus, "center", up, 0);
  // Other families that raised the focus person (adoptive, step, foster):
  // those parents too, off to the right with their own families above, so
  // tapping +N on someone always brings all their parents into view.
  if (up > 0) {
    for (const f of asChild.get(focus) || []) {
      if (f === birthFamily(focus)) continue;
      const ps = f.parents.filter(take);
      if (!ps.length) continue;
      beside(all, row(ps.map((q, i) => family(put(block(), q, 0, -1), q,
        ps.length === 2 && i === 0 ? "left" : "right", up - 1, 1))), 0.35);
    }
  }
  const [lo] = span(all);
  const top = Math.min(...all.rows.keys());
  const S = TW + TGAP, pos = {};
  for (const [id, v] of all.at) pos[id] = { x: (v.x - lo) * S + 20, y: (v.g - top) * TROW + 20 };
  // relatives not in the picture, per person shown
  const hidden = {};
  for (const id of all.at.keys()) {
    const rel = new Set();
    for (const f of asParent.get(id) || []) { f.parents.forEach(q => rel.add(q)); f.children.forEach(([c]) => rel.add(c)); }
    for (const f of asChild.get(id) || []) { f.parents.forEach(q => rel.add(q)); f.children.forEach(([c]) => rel.add(c)); }
    rel.delete(id);
    const n = [...rel].filter(q => !pos[q] && people.has(q)).length;
    if (n) hidden[id] = n;
  }
  return { pos, hidden, focus };
}

// ``couples`` (when given) is filled with every couple drawn side by side:
// {f, x, y} is the middle of the line between them, where their mark goes.
function treeSvg(data, pos, couples = null) {
  const out = [];
  const line = (x1, y1, x2, y2, dashed) =>
    out.push(`<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}"${dashed ? ` class="dash"` : ""}/>`);
  // Families whose lines to their children would overlap on one row get their
  // horizontal line a little higher each, so one family never reads as another's.
  const busLevel = new Map(), taken = [];
  for (const f of data.families) {
    const kids = f.children.filter(([c]) => pos[c]);
    if (!kids.length) continue;
    const ps = f.parents.filter(p => pos[p]);
    const xs = kids.map(([c]) => pos[c].x + TW / 2).concat(ps.map(p => pos[p].x + TW / 2));
    const top = Math.min(...kids.map(([c]) => pos[c].y)), lo = Math.min(...xs) - 6, hi = Math.max(...xs) + 6;
    let k = 0;
    while (k < 3 && taken.some(t => t.top === top && t.k === k && t.lo < hi && lo < t.hi)) k++;
    taken.push({ top, k, lo, hi }); busLevel.set(f, k);
  }
  for (const f of data.families) {
    const ps = f.parents.filter(p => pos[p]).sort((a, b) => pos[a].x - pos[b].x);
    const kids = f.children.filter(([c]) => pos[c]);
    // parents known but not drawn here (someone's in-laws): no stray line up
    if (f.parents.length && !ps.length) continue;
    let sx = null, sy = null;
    if (ps.length === 2) {
      const [a, b] = ps.map(p => pos[p]);
      const y = a.y + TH / 2;
      // Married: a double line. Ended (divorced, separated, or an "until" year): dashed.
      const ended = !!f.until || f.kind === "divorced" || f.kind === "separated";
      line(a.x + TW, y, b.x, b.y + TH / 2, ended);
      const double = f.kind === "married" || f.kind === "divorced";
      if (double) line(a.x + TW, y + 4, b.x, b.y + TH / 2 + 4, ended);
      sx = (a.x + TW + b.x) / 2; sy = y;
      if (couples) couples.push({ f, x: sx, y: (y + b.y + TH / 2) / 2 + (double ? 2 : 0) });
    } else if (ps.length === 1) {
      sx = pos[ps[0]].x + TW / 2; sy = pos[ps[0]].y + TH;
    }
    if (!kids.length) continue;
    const top = Math.min(...kids.map(([c]) => pos[c].y));
    const bus = top - 26 - 12 * (busLevel.get(f) || 0);
    const xs = kids.map(([c]) => pos[c].x + TW / 2);
    if (sx != null) { line(sx, sy, sx, bus); xs.push(sx); }
    line(Math.min(...xs), bus, Math.max(...xs), bus);
    for (const [c, kind] of kids) line(pos[c].x + TW / 2, bus, pos[c].x + TW / 2, pos[c].y, kind && kind !== "birth");
  }
  return out.join("");
}

function applyTreeView() {
  $("#tree-canvas").style.transform = `translate(${tr.x}px, ${tr.y}px) scale(${tr.k})`;
  // the dotted paper moves and grows with the tree
  const view = $("#tree-view");
  view.style.backgroundPosition = `${tr.x}px ${tr.y}px`;
  view.style.backgroundSize = `${22 * tr.k}px ${22 * tr.k}px`;
  const z = $("#tree-zoom");
  if (z && document.activeElement !== z) z.value = String(Math.round(tr.k * 100));
  drawTreeMini();
}

// Moves to a view, gliding there unless asked not to (or the device asks for less motion).
let tAnim = null;
const calm = () => window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
function stopTreeAnim() { if (tAnim) cancelAnimationFrame(tAnim); tAnim = null; }
function setTreeView(x, y, k, smooth) {
  stopTreeAnim();
  tr.goal = { x, y, k };
  if (!smooth || calm() || !tr.w) { tr.x = x; tr.y = y; tr.k = k; applyTreeView(); return; }
  const from = { x: tr.x, y: tr.y, k: tr.k }, t0 = performance.now(), ms = 380;
  const step = now => {
    const t = Math.min(1, (now - t0) / ms), e = 1 - Math.pow(1 - t, 3);
    tr.x = from.x + (x - from.x) * e; tr.y = from.y + (y - from.y) * e; tr.k = from.k + (k - from.k) * e;
    applyTreeView();
    tAnim = t < 1 ? requestAnimationFrame(step) : null;
  };
  tAnim = requestAnimationFrame(step);
}

function fitTree(smooth) {
  const r = $("#tree-view").getBoundingClientRect();
  if (!tr.w) return;
  // Keep clear of the "not in the tree yet" list when it's open on the left.
  const left = !$("#tree-side").hidden && window.innerWidth > 640 ? 270 : 0;
  const v = { width: r.width - left, height: r.height };
  // Small enough to see it all, but never so small names can't be read (a
  // big tree on a phone): then start at the top and let people drag.
  const k = Math.min(1.2, Math.max(0.5, Math.min((v.width - 40) / tr.w, (v.height - 40) / tr.h)));
  // Too big to see whole even then (Everyone, on a phone): keep the person the
  // tree is drawn around in view instead of the top-left corner.
  const p = tr.pos[tr.focus];
  const across = tr.w * k <= v.width ? (v.width - tr.w * k) / 2
    : p ? Math.min(10, Math.max(v.width - tr.w * k - 10, v.width / 2 - (p.x + TW / 2) * k)) : 10;
  const down = tr.h * k <= v.height ? Math.max(10, (v.height - tr.h * k) / 2)
    : p ? Math.min(10, Math.max(v.height - tr.h * k - 10, v.height / 2 - (p.y + TH / 2) * k)) : 10;
  setTreeView(left + across, down, k, smooth);
}

function zoomTree(f, cx, cy, smooth) {
  const v = $("#tree-view").getBoundingClientRect();
  if (cx == null) { cx = v.width / 2; cy = v.height / 2; }
  // from where a glide is heading, so quick presses add up
  const at = smooth && tAnim && tr.goal ? tr.goal : { x: tr.x, y: tr.y, k: tr.k };
  const k = Math.min(2.5, Math.max(0.2, at.k * f));
  setTreeView(cx - (cx - at.x) * (k / at.k), cy - (cy - at.y) * (k / at.k), k, smooth);
}

function panTree(dx, dy, smooth) {
  const at = smooth && tAnim && tr.goal ? tr.goal : { x: tr.x, y: tr.y, k: tr.k };
  setTreeView(at.x + dx, at.y + dy, at.k, smooth);
}

// A small map of the whole tree in the corner when it doesn't fit: the box
// is what's on screen; tap or drag on the map to go there.
function drawTreeMini() {
  const c = $("#tree-mini");
  if (!c) return;
  const v = $("#tree-view").getBoundingClientRect();
  const show = !!tr.w && $("#tree-side").hidden && !$("#tree").hidden && window.innerWidth > 640 &&
    (tr.w * tr.k > v.width + 40 || tr.h * tr.k > v.height + 40);
  c.hidden = !show;
  if (!show) return;
  const W = 190, H = 130, dpr = window.devicePixelRatio || 1;
  if (c.width !== W * dpr) { c.width = W * dpr; c.height = H * dpr; }
  const s = Math.min((W - 12) / tr.w, (H - 12) / tr.h), ox = (W - tr.w * s) / 2, oy = (H - tr.h * s) / 2;
  tr.mini = { s, ox, oy };
  const css = getComputedStyle(document.documentElement);
  const g = c.getContext("2d");
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, W, H);
  for (const [id, p] of Object.entries(tr.pos)) {
    g.fillStyle = +id === tr.focus ? (css.getPropertyValue("--text").trim() || "#222") : (css.getPropertyValue("--muted").trim() || "#999");
    g.globalAlpha = +id === tr.focus ? 1 : 0.55;
    g.fillRect(ox + p.x * s, oy + p.y * s, Math.max(2, TW * s), Math.max(2, TH * s));
  }
  g.globalAlpha = 1;
  g.strokeStyle = css.getPropertyValue("--accent").trim() || "#b5532a";
  g.lineWidth = 1.5;
  const x0 = Math.max(0, ox + (-tr.x / tr.k) * s), y0 = Math.max(0, oy + (-tr.y / tr.k) * s);
  const x1 = Math.min(W, ox + ((v.width - tr.x) / tr.k) * s), y1 = Math.min(H, oy + ((v.height - tr.y) / tr.k) * s);
  g.strokeRect(x0 + 0.75, y0 + 0.75, Math.max(4, x1 - x0 - 1.5), Math.max(4, y1 - y0 - 1.5));
}

// Who someone is to the person the tree is drawn around ("Ben's great-aunt"),
// worked out from the parent and couple links like genealogy sites do.
function treeKin() {
  if (tr.kin && tr.kin.data === tr.data) return tr.kin;
  const up = new Map(), part = new Map(), how = new Map(), add = (m, a, b) => (m.get(a) || m.set(a, new Set()).get(a)).add(b);
  for (const f of tr.data.families) {
    // Brothers and sisters with no parent known yet ("Phoebe is Josephine's
    // sister") share their family as a stand-in parent, so they and their
    // children still come out as siblings, nieces and nephews.
    const ups = f.parents.length ? f.parents : [`family:${f.id}`];
    // how a child belongs (adopted, step, foster), kept per link for the words
    for (const [c, kind] of f.children) for (const q of ups) {
      add(up, c, q);
      if (kind && kind !== "birth") how.set(`${c}>${q}`, kind);
    }
    for (const a of f.parents) for (const b of f.parents) if (a !== b) add(part, a, b);
  }
  tr.kin = { data: tr.data, up, part, how, anc: new Map() };
  return tr.kin;
}
// A path through a step or foster link makes the whole relationship step or
// foster ("stepbrother", "step-grandmother"); adopted only qualifies a
// parent or child, the way the person page words it.
const KIN_RANK = { "": 0, adopted: 1, foster: 2, step: 3 };
const worse = (a, b) => (KIN_RANK[a] >= KIN_RANK[b] ? a : b);
/** Ancestors of someone: node -> {d: generations up, k: "" | adopted | foster | step}. */
function ancestorsOf(id) {
  const kin = treeKin();
  if (kin.anc.has(id)) return kin.anc.get(id);
  const d = new Map([[id, { d: 0, k: "" }]]), q = [id];
  while (q.length) {
    const x = q.shift(), at = d.get(x);
    for (const p of kin.up.get(x) || []) {
      const k = worse(at.k, kin.how.get(`${x}>${p}`) || ""), was = d.get(p);
      if (!was) { d.set(p, { d: at.d + 1, k }); q.push(p); }
      else if (was.d === at.d + 1 && KIN_RANK[k] < KIN_RANK[was.k]) was.k = k;  // a birth path wins a tie
    }
  }
  kin.anc.set(id, d);
  return d;
}
const ORD = ["", "first", "second", "third", "fourth", "fifth", "sixth", "seventh", "eighth"];
// "a" generations up from one person to the nearest shared ancestor, "b" down from there to the other.
function bloodWord(a, b, sex, half, how = "") {
  const w = (m, f, n) => ({ M: m, F: f }[sex] || n);
  if (a + b === 1 && how) {
    const word = a === 0 ? w("son", "daughter", "child") : w("father", "mother", "parent");
    if (how === "step") return "step" + word;
    if (how === "foster") return "foster " + word;
    return (a === 0 ? "adopted " : "adoptive ") + word;
  }
  if (how === "step" || how === "foster") {
    const word = bloodWord(a, b, sex, false);
    if (how === "foster") return "foster " + word;
    return a === 1 && b === 1 ? "step" + w("brother", "sister", "sibling") : "step-" + word;
  }
  const greats = n => "great-".repeat(Math.max(0, n));
  if (a === 0) return b === 1 ? w("son", "daughter", "child") : greats(b - 2) + w("grandson", "granddaughter", "grandchild");
  if (b === 0) return a === 1 ? w("father", "mother", "parent") : greats(a - 2) + w("grandfather", "grandmother", "grandparent");
  if (a === 1 && b === 1) return (half ? "half-" : "") + w("brother", "sister", "brother or sister");
  if (a === 1) return (b === 2 ? "" : greats(b - 3) + "grand") + w("nephew", "niece", "niece or nephew");
  if (b === 1) return greats(a - 2) + w("uncle", "aunt", "aunt or uncle");
  const n = Math.min(a, b) - 1, r = Math.abs(a - b);
  const removed = r === 0 ? "" : r === 1 ? " once removed" : r === 2 ? " twice removed" : ` ${r} times removed`;
  return `${ORD[n] || `${n}th`} cousin${removed}`;
}
function bloodOf(from, to) {
  if (from === to) return null;
  const A = ancestorsOf(from), B = ancestorsOf(to);
  let best = null;
  for (const [x, ua] of A) {
    const ub = B.get(x);
    if (!ub) continue;
    const cand = { a: ua.d, b: ub.d, how: worse(ua.k, ub.k) };
    if (!best || cand.a + cand.b < best.a + best.b ||
      (cand.a + cand.b === best.a + best.b && KIN_RANK[cand.how] < KIN_RANK[best.how])) best = cand;
  }
  if (!best) return null;
  let half = false;
  if (best.a === 1 && best.b === 1) {
    const kin = treeKin(), pa = kin.up.get(from) || new Set(), pb = kin.up.get(to) || new Set();
    // half only when both have two known parents and share just one
    const real = set => [...set].filter(q => typeof q === "number");
    const ra = real(pa), rb = real(pb);
    half = ra.length === 2 && rb.length === 2 && ra.filter(q => rb.includes(q)).length === 1;
  }
  return { ...best, half };
}
// The couple two people make: "ex-" or "former " once it ended, and
// husband/wife only for a marriage (as on the person page).
function unionOf(a, b) {
  const fams = tr.data.families.filter(f => f.parents.includes(a) && f.parents.includes(b));
  const isEnded = f => f.kind === "divorced" || f.kind === "separated" || !!f.until;
  const fam = fams.find(f => !isEnded(f)) || fams[0] || {};
  const ended = !!fams.length && isEnded(fam);
  return { fam, ended, pre: ended ? (fam.kind === "separated" ? "former " : "ex-") : "" };
}
const spouseWord = (fam, sex) =>
  fam.kind === "married" || fam.kind === "divorced" ? ({ M: "husband", F: "wife" }[sex] || "spouse") : "partner";
// current couples before ended ones
const partnersByCurrent = (kin, id) => [...(kin.part.get(id) || [])].sort((x, y) => unionOf(id, x).ended - unionOf(id, y).ended);

function relationTo(focus, id, you = false) {
  if (focus == null || focus === id) return "";
  const people = new Map(tr.data.people.map(p => [p.id, p])), kin = treeKin();
  const P = people.get(id) || {}, F = people.get(focus) || {}, sex = P.sex;
  const own = name => (you && name === F.name ? "your" : `${(name || "Someone").split(/\s+/)[0]}'s`);
  const w = (m, f, n) => ({ M: m, F: f }[sex] || n);
  if ((kin.part.get(focus) || new Set()).has(id)) {
    const u = unionOf(focus, id);
    return `${own(F.name)} ${u.pre}${spouseWord(u.fam, sex)}`;
  }
  const b = bloodOf(focus, id);
  if (b) return `${own(F.name)} ${bloodWord(b.a, b.b, sex, b.half, b.how)}`;
  // married into the family: their partner is a relative
  for (const q of partnersByCurrent(kin, id)) {
    const r = bloodOf(focus, q);
    if (!r) continue;
    const u = unionOf(id, q), was = u.ended ? "former " : "";
    if (r.a === 1 && r.b === 1) return `${own(F.name)} ${was}${w("brother", "sister", "sibling")}-in-law`;
    if (r.a === 0 && r.b === 1) return `${own(F.name)} ${was}${w("son", "daughter", "child")}-in-law`;
    const Q = people.get(q) || {};
    return `${u.pre}${spouseWord(u.fam, sex)} of ${own(F.name)} ${bloodWord(r.a, r.b, Q.sex, r.half, r.how)}`;
  }
  // a relative of the focus person's partner
  for (const q of partnersByCurrent(kin, focus)) {
    const r = bloodOf(q, id);
    if (!r) continue;
    const was = unionOf(focus, q).ended ? "former " : "";
    if (r.a === 1 && r.b === 0) return `${own(F.name)} ${was}${w("father", "mother", "parent")}-in-law`;
    if (r.a === 1 && r.b === 1) return `${own(F.name)} ${was}${w("brother", "sister", "sibling")}-in-law`;
    if (r.a === 0 && r.b === 1) return `${own(F.name)} ${was}step${w("son", "daughter", "child")}`;
    return `${own((people.get(q) || {}).name)} ${bloodWord(r.a, r.b, sex, r.half, r.how)}`;
  }
  return "";
}

/** What someone is to whoever is signed in, as a sentence begins: "Your grandmother". */
function kinSays(id) {
  const d = tr.data;
  if (!d || d.me == null || !treePerson(d.me)) return "";
  const said = d.me === id ? "you" : relationTo(d.me, id, true);
  return said && said[0].toUpperCase() + said.slice(1);
}

/** The People page, as a family album: [{title, big, people: [{p, says}]}]. ``named``:
 * the People list. First the ones closest to whoever is signed in, then their parents'
 * sides of the family, a partner's family, and everyone who is no relative. Whom the
 * tree doesn't say is simply among the others. */
export function familyAlbum(named) {
  const d = tr.data, groups = new Map();
  const put = (key, title, p, id, near) => {
    if (!groups.has(key)) groups.set(key, { key, title, big: key === "close", people: [] });
    groups.get(key).people.push({ p, near, says: id == null ? "" : kinSays(id) });
  };
  const inTree = new Map(), called = new Map();
  for (const q of (d && d.people) || []) { inTree.set(q.id, q); if (q.name) called.set(q.name, q); }
  const me = d && inTree.has(d.me) ? d.me : null;
  const kin = d && treeKin(), partners = me == null ? [] : partnersByCurrent(kin, me);
  const first = id => ((inTree.get(id) || {}).name || "Someone").split(/\s+/)[0];
  const mine = me == null ? new Set() : new Set((treeGroups(d.people, d.families, me).find(g => g.mine) || { ids: [] }).ids);
  const parents = me == null ? [] : [...(kin.up.get(me) || [])].filter(id => inTree.has(id));
  // By blood, or married to someone who is: how near, and through whom.
  const through = (from, id) => bloodOf(from, id)
    || partnersByCurrent(kin, id).map(q => bloodOf(from, q)).find(Boolean);
  const place = (p, q) => {
    if (!q) return put("other", "Friends and others", p, null, 9);
    if (q.kind === "pet") return put("pets", "Pets", p, null, 9);
    if (me == null) return put("tree", "Family", p, null, 0);
    if (q.id === me) return put("close", "Closest to you", p, q.id, 0);
    const wed = partners.indexOf(q.id);
    if (wed >= 0 && !unionOf(me, q.id).ended) return put("close", "Closest to you", p, q.id, 1 + wed / 10);
    const own = bloodOf(me, q.id), b = own || through(me, q.id);
    if (b) {
      const late = own ? 0 : 0.5, far = b.a + b.b + late;
      if (b.b === 0 && b.a === 1) return put("close", "Closest to you", p, q.id, 2 + late);
      if (b.a === 0) return put("close", "Closest to you", p, q.id, 3 + b.b + late);
      if (b.a === 1 && b.b === 1 && own) return put("close", "Closest to you", p, q.id, 6);
      if (b.a === 2 && b.b === 0) return put("close", "Closest to you", p, q.id, 7 + late);
      if (b.a === 1) return put("sibs", "Your brothers' and sisters' families", p, q.id, far);
      // Further out: by which of your parents they are family through.
      const via = parents.map(x => [x, through(x, q.id)]).filter(([, r]) => r)
        .sort(([, r], [, t]) => r.a + r.b - t.a - t.b)[0];
      if (via) {
        const sex = (inTree.get(via[0]) || {}).sex, alone = parents.filter(x => inTree.get(x).sex === sex).length === 1;
        const title = alone && sex === "F" ? "Your mother's side" : alone && sex === "M" ? "Your father's side" : `${first(via[0])}'s side of the family`;
        return put(`side:${via[0]}`, title, p, q.id, far);
      }
      return put("more", "More of the family", p, q.id, far);
    }
    const by = partners.find(x => through(x, q.id));
    if (by != null) { const r = through(by, q.id); return put(`by:${by}`, `${first(by)}'s family`, p, q.id, r.a + r.b); }
    return mine.has(q.id) ? put("more", "More of the family", p, q.id, 20) : put("other", "Friends and others", p, null, 9);
  };
  for (const p of named) place(p, (p.id != null && inTree.get(p.id)) || called.get(p.name));
  const rank = g => ["close", "tree", "sibs"].includes(g.key) ? 0 : g.key.startsWith("side:") ? 1 : g.key.startsWith("by:") ? 2
    : { more: 3, pets: 4 }[g.key] || 5;
  const seen = p => (p.videos || 0) + (p.photos || 0);
  // (In the closest group by nearness; further out whoever has a picture comes first.)
  for (const g of groups.values()) g.people.sort((x, y) => (g.big ? 0 : !!y.p.cover - !!x.p.cover) || x.near - y.near || seen(y.p) - seen(x.p));
  return [...groups.values()].sort((x, y) => rank(x) - rank(y) || y.big - x.big || y.people.length - x.people.length);
}

/** The people closest to whoever is signed in, nearest first (none where that isn't known). */
export function closestTo(named) {
  if (!near.list || near.named !== named || near.data !== tr.data) {
    const close = familyAlbum(named).find(g => g.key === "close");
    near = { named, data: tr.data, list: close ? close.people.map(x => x.p) : [] };
  }
  return near.list;
}
let near = {};

/** The tree as it is now, for the People page's groups (null where there is none). */
export async function treeForPeople() {
  let d = null;
  try { d = await api("/api/family"); } catch (e) { /* (no groups then) */ }
  if (d) { tr.data = d; if (!$("#tree").hidden && !$("#tree-pop").hidden) tr.redrawLater = true; }
  return d;
}

// Age in whole years from two partial dates ("1960-02-09", "1930").
function yearsBetween(a, b) {
  const [ay, am = 0, ad = 0] = a.split("-").map(Number), [by, bm = 0, bd = 0] = b.split("-").map(Number);
  let n = by - ay;
  if (am && bm && (bm < am || (bm === am && ad && bd && bd < ad))) n--;
  return n;
}
function treeHoverHtml(p) {
  const today = new Date().toISOString().slice(0, 10);
  const about = x => (x ? "about " : "");
  const lines = [];
  const rel = relationTo(tr.focus, p.id);
  if (p.id === tr.focus) lines.push(`<span class="rel">The tree is drawn around ${esc(p.name.split(/\s+/)[0])}</span>`);
  else if (rel) lines.push(`<span class="rel">${esc(rel)}</span>`);
  if (p.born) {
    const age = !p.died && yearsBetween(p.born, today);
    // no age for someone surely gone whose death isn't filled in yet
    const rough = p.born_approx || p.born.length < 7 ? "about " : "";
    lines.push(`Born ${about(p.born_approx)}${esc(fmtPartial(p.born))}${age !== false && age >= 0 && age < 100 ? ` (${rough}age ${age})` : ""}`);
  }
  if (p.died) lines.push(`Died ${about(p.died_approx)}${esc(fmtPartial(p.died))}${p.born ? ` at ${yearsBetween(p.born, p.died)}` : ""}`);
  if (p.birth_name && p.birth_name !== p.name) lines.push(`Born ${esc(p.birth_name)}`);
  if (p.videos) lines.push(plural(p.videos, "video"));
  if (!p.born && !p.died) lines.push(`<span class="muted">No dates yet</span>`);
  return `<b>${esc(p.name || "Someone")}</b>${lines.map(l => `<div>${l}</div>`).join("")}`;
}
let tHoverTimer = null;
function showTreeHover(card) {
  const p = tr.data && tr.data.people.find(q => q.id === +card.dataset.tId), h = $("#tree-hover");
  if (!p) return;
  h.innerHTML = treeHoverHtml(p);
  h.hidden = false;
  const r = card.getBoundingClientRect(), hw = h.offsetWidth, hh = h.offsetHeight;
  let x = r.right + 10, y = r.top;
  if (x + hw > window.innerWidth - 8) x = r.left - hw - 10;
  if (x < 8) { x = Math.min(window.innerWidth - hw - 8, Math.max(8, r.left)); y = r.bottom + 8; }
  y = Math.max(8, Math.min(window.innerHeight - hh - 8, y));
  h.style.left = `${x}px`; h.style.top = `${y}px`;
}
function hideTreeHover() { clearTimeout(tHoverTimer); $("#tree-hover").hidden = true; }

async function loadTree() {
  try { tr.data = await api("/api/family"); }
  catch (e) { $("#tree-canvas").innerHTML = `<p class="muted tree-empty">${esc(e.message)}</p>`; tr.data = null; }
  if (tr.data && tr.data.warming) refreshTreeSoon();
}

// The tree comes first; faces and video counts follow once the site has
// worked them out (just after a restart). Ask again until they're there.
function refreshTreeSoon(tries = 0) {
  clearTimeout(tr.warmTimer);
  if (tries > 90) return;  // about 3 minutes: a cold start on a busy Mac
  tr.warmTimer = setTimeout(async () => {
    if ($("#tree").hidden) return;
    let d;
    try { d = await api("/api/family"); } catch { return refreshTreeSoon(tries + 1); }
    if (d.warming) return refreshTreeSoon(tries + 1);
    tr.data = d;
    if ($("#tree").hidden) return;
    if (!$("#tree-pop").hidden) { tr.redrawLater = true; return; }  // after the card closes
    // An empty tree shows the start form, maybe half filled in: only the
    // people-to-add panel has news then, so leave the form alone.
    if (!d.people.length) return renderTreeSide();
    renderTree(true);
  }, 2000);
}

function treeStartHtml() {
  const edit = state.user.can_edit;
  return `<div class="tree-empty"><h3>No family tree yet</h3>
      <p class="muted">Link two people to start it: parents, children and couples are stored, and everyone else (grandparents, cousins…) follows from them.</p>
      ${edit ? `<div class="pform">
        <label>Who ${pickHtml("t-start-a", "Name")}</label>
        <label>is the <select id="t-start-rel"><option value="parent">parent</option><option value="child">child</option>
          <option value="partner">partner or spouse</option><option value="sibling">brother or sister</option></select></label>
        <label>of ${pickHtml("t-start-b", "Someone on the videos")}</label>
        <button type="button" class="primary" data-t-start>Add</button></div>` : `<p class="muted">Someone who can edit can start it here or from anyone's page in People.</p>`}</div>`;
}

// ---- picking a person: type-ahead over everyone the site knows, with faces ----

const pickHtml = (id, placeholder, value = "") =>
  `<span class="tpick-wrap"><input id="${id}" class="tpick-in" placeholder="${esc(placeholder)}" value="${esc(value)}" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false"><span class="tpick" hidden role="listbox"></span></span>`;

/** Everyone known by name: people in the tree first, then the rest. */
function knownPeople(onlyTree) {
  const d = tr.data || { people: [], others: [] };
  const out = d.people.filter(p => p.name).map(p => ({ name: p.name, cover: p.cover, videos: p.videos, inTree: true }));
  if (!onlyTree) out.push(...(d.others || []).map(p => ({ ...p, inTree: false })),
    // (Someone said not to be family can still be linked: to their own family.)
    ...(d.aside || []).map(p => ({ ...p, inTree: false, friend: true })));
  return out;
}

function showPicks(input) {
  const box = input.parentElement.querySelector(".tpick");
  const q = input.value.trim().toLowerCase();
  const all = knownPeople(input.dataset.onlyTree === "1").filter(p => p.name !== input.dataset.not);
  const hits = (q ? all.filter(p => p.name.toLowerCase().includes(q)) : all)
    .sort((a, b) => (q ? (b.name.toLowerCase().startsWith(q) - a.name.toLowerCase().startsWith(q)) : 0)
      || (b.inTree - a.inTree) || (b.videos - a.videos))
    .slice(0, 8);
  const exact = all.some(p => p.name.toLowerCase() === q);
  const rows = hits.map(p => `<button type="button" class="tpick-row" role="option" data-t-pick="${esc(p.name)}">
        <span class="pimg small"${cropAttr(p.cover)}>${p.cover ? "" : `<b>${initial(p.name)}</b>`}</span>
        <span class="tpick-name">${esc(p.name)}</span><span class="muted small">${p.inTree ? "in the tree" : p.friend ? "not family" : p.videos ? plural(p.videos, "video") : ""}</span></button>`);
  if (q && !exact && input.dataset.onlyTree !== "1") rows.push(`<button type="button" class="tpick-row tpick-new" role="option" data-t-pick="${esc(input.value.trim())}"><span class="pimg small"><b>+</b></span><span class="tpick-name">“${esc(input.value.trim())}”</span><span class="muted small">someone new</span></button>`);
  box.innerHTML = rows.join("");
  box.hidden = !rows.length;
  input.setAttribute("aria-expanded", String(!box.hidden));
  box.querySelectorAll("[data-crop]").forEach(applyCrop);
}

function hidePicks(except) {
  document.querySelectorAll("#tree .tpick").forEach(b => {
    if (b.parentElement === except) return;
    b.hidden = true;
    b.parentElement.querySelector("input").setAttribute("aria-expanded", "false");
  });
}

// ---- people to place: named on the site, not in the tree yet ----

// What the tree still lacks, for editors: named people not placed in it yet,
// people in it with no birth date, and (to take the answer back) the people
// someone said are not family.
function treeGaps() {
  const d = tr.data || {};
  return { add: d.others || [], aside: d.aside || [],
    dates: (d.people || []).filter(p => p.name && p.kind !== "pet" && !p.born) };
}
const GAP_HINT = { add: "Tap someone to say whose family they are, or that they aren't family.",
  dates: "Tap someone to add when they were born.",
  aside: "Friends and neighbours, not offered for your tree. Tap one to link them to their own family, or bring them back." };

function renderTreeSide() {
  const side = $("#tree-side"), d = tr.data;
  const gaps = treeGaps();
  const edit = state.user.can_edit;
  const todo = gaps.add.length + gaps.dates.length;
  const any = todo + gaps.aside.length > 0;
  $("#tree-side-btn").hidden = !edit || !any;
  $("#tree-side-btn").textContent = todo ? `Tree gaps (${todo})` : "Tree gaps";
  // Open at first only while the tree is small and placing people is the job.
  if (tr.side === null && !(d && d.warming)) tr.side = edit && gaps.add.length > 0 && window.innerWidth > 900 && d.people.length < 15;
  side.hidden = !edit || !any || !tr.side;
  if (side.hidden) return;
  const tabs = [["add", "To add", gaps.add.length], ["dates", "No birth date", gaps.dates.length],
    ["aside", "Not family", gaps.aside.length]].filter(([, , n]) => n);
  if (!tabs.some(([k]) => k === tr.sideTab) || !gaps[tr.sideTab].length)
    tr.sideTab = (tabs.find(([, , n]) => n) || tabs[0])[0];
  $("#tree-side-tabs").innerHTML = tabs.map(([k, label, n]) =>
    `<button type="button" role="tab" class="ptab${tr.sideTab === k ? " on" : ""}" aria-selected="${tr.sideTab === k}" data-t-side-tab="${k}">${label} <em>${n}</em></button>`).join("");
  $("#tree-side-hint").textContent = GAP_HINT[tr.sideTab];
  const q = ($("#tree-side-q") && $("#tree-side-q").value.trim().toLowerCase()) || "";
  const list = gaps[tr.sideTab].filter(p => !q || p.name.toLowerCase().includes(q));
  const face = p => `<span class="pimg small"${cropAttr(p.cover)}>${p.cover ? "" : `<b>${initial(p.name)}</b>`}</span>`;
  const row = {
    add: p => `<div class="tside-row"><button type="button" class="tside-go" data-t-place="${esc(p.name)}">${face(p)}
          <span class="tpick-name">${esc(p.name)}</span><span class="muted small">${p.videos ? plural(p.videos, "video") : ""}</span></button>
        <button type="button" class="link small tside-x" data-t-notfamily="${esc(p.name)}" title="${esc(`${p.name} isn't family (a friend, a neighbour): don't offer them for the tree`)}">Not family</button></div>`,
    dates: p => `<div class="tside-row"><button type="button" class="tside-go" data-t-gap="${p.id}">${face(p)}
          <span class="tpick-name">${esc(p.name)}</span><span class="muted small">${p.died ? `died ${esc(p.died.slice(0, 4))}` : ""}</span></button></div>`,
    aside: p => `<div class="tside-row"><button type="button" class="tside-go" data-t-place="${esc(p.name)}">${face(p)}<span class="tpick-name">${esc(p.name)}</span><span></span></button>
        <button type="button" class="link small tside-x" data-t-family="${esc(p.name)}">Bring back</button></div>`,
  }[tr.sideTab];
  side.querySelector(".tside-list").innerHTML = list.map(row).join("")
    || `<p class="muted small tside-none">${q ? "Nobody by that name." : "Nobody here."}</p>`;
  side.querySelectorAll("[data-crop]").forEach(applyCrop);
}

/** Tapped in the list: say how this person is related to someone, in the tree or
 * not (two friends who are married start a tree of their own). */
function placePopFor(name) {
  const friend = (tr.data.aside || []).find(q => q.name === name);
  const p = (tr.data.others || []).find(q => q.name === name) || friend, pop = $("#tree-pop");
  if (!p) return;
  // (A friend is not offered whoever happens to be picked in your own tree.)
  const anchor = !friend && tr.sel && tr.data.people.find(q => q.id === tr.sel);
  pop.innerHTML = `<div class="tpop-head"><span class="pimg small"${cropAttr(p.cover)}>${p.cover ? "" : `<b>${initial(p.name)}</b>`}</span><b>${esc(p.name)}</b>
        <button type="button" class="icon small" data-t-close aria-label="Close">&times;</button></div>
      <div class="pform tpop-add">
        <label>is the <select id="t-place-rel">${[["child", "child"], ["parent", "parent"], ["partner", "partner or spouse"], ["sibling", "brother or sister"]]
          .map(([v, label]) => `<option value="${v}"${(friend ? "partner" : "child") === v ? " selected" : ""}>${label}</option>`).join("")}</select></label>
        <label>of ${pickHtml("t-place-of", "Someone", anchor ? anchor.name : "")}</label>
        <button type="button" class="primary" data-t-place-add="${esc(p.name)}">Add</button>
        <p class="muted small tpop-note">Anyone at all: two friends who are married get a tree of their own.</p></div>`;
  pop.querySelector("#t-place-of").dataset.not = p.name;
  pop.querySelectorAll("[data-crop]").forEach(applyCrop);
  pop.hidden = false;
  delete pop.dataset.id;
  if (!anchor) pop.querySelector("#t-place-of").focus();
}

/** "+" slots around the picked person, to add a relative in one tap. */
function treeSlotsHtml(id) {
  const p = tr.pos[id];
  if (!p || !state.user.can_edit) return "";
  const parents = tr.data.families.filter(f => f.children.some(([c]) => c === id)).reduce((n, f) => n + f.parents.length, 0);
  // One row under the card, in the gap between generations, so it never
  // covers anyone.
  const slots = [parents < 2 ? ["parent", "Parent"] : null, ["partner", "Partner"],
    ["child", "Child"], ["sibling", "Sibling"]].filter(Boolean);
  const w = 84, gap = 6, row = slots.length * w + (slots.length - 1) * gap;
  const x0 = p.x + TW / 2 - row / 2;
  return slots.map(([rel, label], i) =>
    `<button type="button" class="tslot" data-t-slot="${rel}" data-x="${x0 + i * (w + gap)}" data-y="${p.y + TH + 8}" title="Add ${label.toLowerCase()} of this person">+ ${label}</button>`).join("");
}

// ---- one person at a time: the tree on a phone ----------------------------------------
// A wide drawing on a narrow screen is mostly dragging. So a phone shows one person,
// large, with their parents over them and their partner, children, brothers and sisters
// under them; a tap goes to any of these. "Whole tree" is one tap away.

const narrow = matchMedia("(max-width: 640px)");
const oneAtATime = () => narrow.matches && !tr.whole;

function oneHtml(id) {
  const p = treePerson(id), edit = state.user.can_edit;
  const near = treeLinks(tr.data.families, id).map(l => ({ l, q: treePerson(l.id) })).filter(x => x.q);
  const face = q => `<span class="pimg"${cropAttr(q.cover)}>${q.cover ? "" : `<b>${initial(q.name)}</b>`}</span>`;
  const cap = t => t[0].toUpperCase() + t.slice(1);
  const card = ({ l, q }) => {
    const u = l.rel === "partner" ? unionOf(id, q.id) : null;
    return `<button type="button" class="one-card" data-t-focus="${q.id}">${face(q)}<b>${esc(q.name || "Someone")}</b>
      <span class="muted">${esc([cap(`${u ? u.pre : ""}${linkWord(l, q)}`), yearOf(q.born)].filter(Boolean).join(" · "))}</span></button>`;
  };
  const row = (rel, title, add, room = true) => {
    const list = near.filter(x => x.l.rel === rel);
    if (rel !== "parent") list.sort((x, y) => (x.q.born || "9999").localeCompare(y.q.born || "9999"));
    const more = edit && room ? `<button type="button" class="one-card one-add" data-t-slot="${rel}"><span class="pimg"><b>+</b></span><b>${add}</b></button>` : "";
    return list.length || more ? `<section class="one-row" data-one="${rel}"><h3>${title}</h3><div>${list.map(card).join("")}${more}</div></section>` : "";
  };
  const says = kinSays(id), born = [lifeYears(p), bornAs(p)].filter(Boolean).join(" · ");
  return `<div class="one">${row("parent", "Parents", "Add a parent", near.filter(x => x.l.rel === "parent").length < 2)}
    <div class="one-who">${face(p)}<h2>${esc(p.name || "Someone")}</h2>
      <p class="muted">${esc([says, born].filter(Boolean).join(" · "))}</p>
      <span class="tpop-btns"><button type="button" class="pillbtn big" data-one-open>Pictures and videos</button>
        ${edit ? `<button type="button" class="pillbtn big" data-t-id="${id}">Change</button>` : ""}</span></div>
    ${row("partner", "Partner", "Add a partner")}${row("child", "Children", "Add a child")}${row("sibling", "Brothers and sisters", "Add a brother or sister")}</div>`;
}

function renderOne() {
  const canvas = $("#tree-canvas"), p = treePerson(tr.focus);
  tr.w = 0; tr.pos = {}; tr.hidden = {};  // (nothing to drag or zoom)
  tr.sel = tr.focus;
  $("#tree-on").textContent = "";
  renderTreeWhich();
  canvas.style.transform = "";
  canvas.innerHTML = oneHtml(p.id);
  canvas.querySelectorAll("[data-crop]").forEach(applyCrop);
  $("#tree-names").innerHTML = tr.data.people.filter(q => q.name).map(q => `<option value="${esc(q.name)}">`).join("");
  if (tr.one !== p.id) { $("#tree-view").scrollTop = 0; canvas.firstElementChild.classList.add("fresh-one"); }
  tr.one = p.id;
}

function renderTree(keepView) {
  const d = tr.data, canvas = $("#tree-canvas");
  tr.redrawLater = false;  // this is the redraw
  closeTreePop(); hideTreeHover();
  if (!d) return;
  renderTreeSide();
  if (!d.people.length) {
    canvas.innerHTML = treeStartHtml(); tr.w = 0;
    canvas.style.transform = ""; $("#tree").classList.remove("one-at-a-time"); return;
  }
  if (tr.focus == null || !d.people.some(p => p.id === tr.focus)) tr.focus = defaultFocus();
  const one = oneAtATime();
  $("#tree").classList.toggle("one-at-a-time", one);
  $("#tree-whole").textContent = one ? "Whole tree" : "One at a time";
  if (one) return renderOne();
  const lay = layoutFamily(d, tr.focus, tr.mode === "all" ? { up: Infinity, down: Infinity, side: Infinity } : undefined);
  tr.pos = lay.pos; tr.hidden = lay.hidden; tr.focus = lay.focus;
  const pos = tr.pos;
  const focusP = d.people.find(p => p.id === tr.focus);
  $("#tree-on").textContent = focusP ? `${tr.mode === "all" ? "Everyone related to" : "Close family of"} ${focusP.name}` : "";
  renderTreeWhich();
  document.querySelectorAll("[data-t-mode]").forEach(b => b.classList.toggle("on", b.dataset.tMode === tr.mode));
  tr.w = Math.max(...Object.values(pos).map(p => p.x)) + TW + 20;
  tr.h = Math.max(...Object.values(pos).map(p => p.y)) + TH + 20;
  const couples = [];
  canvas.innerHTML = `<svg class="tree-lines" width="${tr.w}" height="${tr.h}" viewBox="0 0 ${tr.w} ${tr.h}">${treeSvg(d, pos, couples)}</svg>` +
    coupleMarksHtml(couples) +
    d.people.filter(p => pos[p.id]).map(p => `<button type="button" class="tcard${p.kind === "pet" ? " pet" : ""}${tr.sel === p.id ? " on" : ""}${tr.focus === p.id ? " focus" : ""}" data-t-id="${p.id}">
        <span class="pimg"${cropAttr(p.cover)}>${p.cover ? "" : `<b>${initial(p.name)}</b>`}</span>
        <span class="tname">${esc(p.name || "Someone")}</span>
        <span class="tyears muted">${esc([lifeYears(p) || (p.videos ? plural(p.videos, "video") : ""), bornAs(p)].filter(Boolean).join(" · "))}</span></button>`).join("") +
    // "+3": relatives of this person not drawn here; tap to draw the tree around them
    Object.entries(tr.hidden).map(([id, n]) => {
      const p = d.people.find(q => q.id === +id);
      return `<button type="button" class="tmore" data-t-focus="${id}" data-x="${pos[id].x + TW - 22}" data-y="${pos[id].y - 10}"
          title="${esc(`${plural(n, "more relative")} of ${p.name}: tap to show ${p.name}'s family`)}" aria-label="${esc(`Show ${p.name}'s family (${plural(n, "more relative")})`)}">+${n}</button>`;
    }).join("");
  if (tr.sel && pos[tr.sel]) canvas.insertAdjacentHTML("beforeend", treeSlotsHtml(tr.sel));
  canvas.querySelectorAll(".tcard").forEach(el => {
    const p = pos[el.dataset.tId];
    el.style.left = `${p.x}px`; el.style.top = `${p.y}px`;
  });
  canvas.querySelectorAll(".tslot, .tmore, .tknot").forEach(el => { el.style.left = `${el.dataset.x}px`; el.style.top = `${el.dataset.y}px`; });
  canvas.querySelectorAll("[data-crop]").forEach(applyCrop);
  $("#tree-names").innerHTML = d.people.filter(p => p.name).map(p => `<option value="${esc(p.name)}">`).join("");
  if (!keepView) viewFocus(); else applyTreeView();
  const fine = window.matchMedia && window.matchMedia("(pointer: fine)").matches;
  if (keepView || tr.sel) return;
  // (On a phone in a few words, for a few seconds: longer, and it covers the tree.)
  const says = !fine ? `${state.user.can_edit ? "Tap someone to see or change them. " : ""}Drag to move, pinch to zoom.`
    : `${state.user.can_edit ? "Tap someone to add relatives, fix a link or remove them, or the mark between a couple to say married or divorced. Tap +N to show that person's family."
      : "Tap +N on a card to show that person's family."} Drag to move; ⌘ or Ctrl + scroll to zoom; arrow keys, + − and 0 work too.`;
  $("#tree-msg").textContent = says;
  if (!fine) setTimeout(() => { if ($("#tree-msg").textContent === says) $("#tree-msg").textContent = ""; }, 6000);
}

// The trees there are: your own family's, and one for each family nobody has
// linked to it (a married couple of friends). Listed only when there are several.
function renderTreeWhich() {
  const d = tr.data, which = $("#tree-which");
  tr.groups = d && d.people.length ? treeGroups(d.people, d.families, defaultFocus()) : [];
  which.hidden = tr.groups.length < 2;
  if (which.hidden) return;
  which.innerHTML = tr.groups.map((g, i) =>
    `<option value="${i}">${esc(g.label)}${g.size > 2 ? ` (${g.size})` : ""}</option>`).join("");
  which.value = String(tr.groups.findIndex(g => g.ids.includes(tr.focus)));
}
const treeGroupOf = id => (tr.groups || []).findIndex(g => g.ids.includes(id));

// Whose family the tree is drawn around when opened from the menu: the person this
// login is (`me`: FaceStore.own_person), else whoever has the most relatives in
// the tree. (Not the last one looked at: that surprised people.)
function defaultFocus() {
  const ps = tr.data.people;
  if (ps.some(p => p.id === tr.data.me)) return tr.data.me;
  const links = new Map();
  for (const f of tr.data.families) for (const id of [...f.parents, ...f.children.map(([c]) => c)])
    links.set(id, (links.get(id) || 0) + f.parents.length + f.children.length - 1);
  const score = p => (links.get(p.id) || 0) * 10 + (p.videos || 0) / 1e3;
  return ps.reduce((best, p) => (!best || score(p) > score(best) ? p : best), null).id;
}

/** Draw the tree around someone. The
 * person tapped stays where they were and everyone glides to their new
 * place, so it's easy to follow who went where; then the view settles. */
function focusTree(id, keepSel) {
  const before = treeScreenPos();
  tr.focus = id;
  if (!keepSel) tr.sel = null;
  closeTreePop();
  renderTree(true);
  const was = before[id];
  if (was && tr.pos[id]) setTreeView(was.x - tr.pos[id].x * tr.k, was.y - tr.pos[id].y * tr.k, tr.k);
  glideFrom(before);
  viewFocus(true);
  syncAddress();
}

// Where each card is on screen now (before a redraw moves them).
function treeScreenPos() {
  const out = {};
  if (!tr.w) return out;
  for (const [id, p] of Object.entries(tr.pos)) out[id] = { x: tr.x + p.x * tr.k, y: tr.y + p.y * tr.k };
  return out;
}

// Cards that were on screen slide from where they were; new ones fade in.
function glideFrom(before) {
  const canvas = $("#tree-canvas");
  if (calm() || !Object.keys(before).length) return;
  canvas.classList.remove("glide");
  canvas.querySelectorAll(".tcard").forEach(el => {
    const was = before[el.dataset.tId], p = tr.pos[el.dataset.tId];
    if (!was || !p) { el.classList.add("fresh"); return; }
    const dx = (was.x - tr.x) / tr.k - p.x, dy = (was.y - tr.y) / tr.k - p.y;
    if (Math.abs(dx) + Math.abs(dy) > 1) el.style.transform = `translate(${dx}px, ${dy}px)`;
  });
  canvas.querySelectorAll(".tmore, .tslot, .tknot, .tree-lines").forEach(el => el.classList.add("fresh"));
  void canvas.offsetWidth;  // start from there
  canvas.classList.add("glide");
  requestAnimationFrame(() => {
    canvas.querySelectorAll(".tcard").forEach(el => { el.style.transform = ""; });
    canvas.querySelectorAll(".fresh").forEach(el => el.classList.remove("fresh"));
  });
  clearTimeout(tr.glideTimer);
  tr.glideTimer = setTimeout(() => canvas.classList.remove("glide"), 800);
}

// Open on the focus person at a size where names can be read; the whole
// picture only when it fits like that anyway.
function viewFocus(smooth) {
  if (!tr.w) return;
  const v = $("#tree-view").getBoundingClientRect(), p = tr.pos[tr.focus];
  if ((tr.w * 0.9 <= v.width - 40 && tr.h * 0.9 <= v.height - 40) || !p) return fitTree(smooth);
  const k = window.innerWidth < 640 ? 0.75 : 1;
  let y = v.height / 2 - (p.y + TH / 2) * k;
  // all the rows fit: show them all (grandparents too), across centred on the focus
  if (tr.h * k <= v.height - 20) y = Math.max(10, (v.height - tr.h * k) / 2);
  setTreeView(v.width / 2 - (p.x + TW / 2) * k, y, k, smooth);
}

/** Slide the tree just far enough that this person's card is clear of the gaps
 * list (on the left on a computer, the lower half on a phone) and of the card
 * panel on the right. */
function bringIntoView(id) {
  const p = tr.pos[id];
  if (!p) return;
  const v = $("#tree-view").getBoundingClientRect(), g = tAnim && tr.goal ? tr.goal : tr;
  const phone = window.innerWidth <= 640, side = !$("#tree-side").hidden;
  const pop = !phone && !$("#tree-pop").hidden ? $("#tree-pop").getBoundingClientRect().width + 24 : 0;
  const x0 = side && !phone ? 280 : 10, x1 = v.width - pop - 10;
  const y0 = 10, y1 = v.height * (side && phone ? 0.5 : 1) - 10;
  let x = g.x, y = g.y;
  const cx = p.x * g.k + x, cy = p.y * g.k + y, w = TW * g.k, h = TH * g.k;
  if (cx < x0 || x1 - x0 < w) x += x0 - cx; else if (cx + w > x1) x -= cx + w - x1;
  if (cy < y0 || y1 - y0 < h) y += y0 - cy; else if (cy + h > y1) y -= cy + h - y1;
  if (x !== g.x || y !== g.y) setTreeView(x, y, g.k, true);
}

export async function openTree(name) {
  const session = ++tr.session;
  closePeople();
  openSheet("#tree");
  $("#tree-msg").textContent = "";
  if (!tr.data) $("#tree-canvas").innerHTML = `<p class="muted tree-empty ploading">Loading the family tree…</p>`;
  // Whom it is drawn around is decided at once when the tree is already here,
  // so that whoever is tapped while the fresh copy loads stays chosen; with no
  // tree yet, when it arrives, unless something was tapped meanwhile.
  const around = () => {
    if (!name) { tr.focus = null; tr.sel = null; }  // from the menu: your own family
    renderTree();
    const p = name && tr.data && tr.data.people.find(q => q.name === name);
    if (p) { tr.sel = p.id; focusTree(p.id, true); }
  };
  const had = !!tr.data, taps = inputs;
  if (had) around();
  await loadTree();
  if ($("#tree").hidden) return;  // closed meanwhile
  // Asked for again meanwhile, someone else chosen, or drawn around them
  // already: only the fresh tree is new.
  // (Not under a card somebody opened meanwhile: then when that closes.)
  if (had && !$("#tree-pop").hidden) tr.redrawLater = true;
  else if (had || session !== tr.session || taps !== inputs) renderTree(true); else around();
  syncAddress();
}

// ---- the mark between a couple -------------------------------------------------
// A dashed line between two cards 22 px apart says little. So each couple has a
// small round mark on its line: two bars for married, one for partners, strokes
// through the line for a couple that ended (two for divorced), with "div." or
// "sep." written over it. Tapping it says it in words, and lets an editor change
// it right there.

const MARK_PATHS = {
  married: "M3 5.4h8M3 8.6h8",
  partners: "M3 7h8",
  divorced: "M2 7h10M4.6 10.6l2.2-7.2M7.6 10.6l2.2-7.2",
  ended: "M2 7h10M6 10.6l2.2-7.2",
  "": "M7 6.2a.8.8 0 1 0 0 1.6a.8.8 0 1 0 0-1.6",
};

function coupleNames(f) {
  return f.parents.map(q => tr.data.people.find(x => x.id === q)).map(q => (q && q.name) || "Someone");
}

function coupleMarksHtml(couples) {
  const edit = state.user.can_edit;
  return couples.map(({ f, x, y }) => {
    const mark = coupleMark(f), names = coupleNames(f);
    // (Nothing said about them: only someone who can say it gets a mark to tap.)
    if (!mark && !edit) return "";
    const says = `${names.join(" and ")}: ${coupleSays(f)}`;
    return `<button type="button" class="tknot${mark === "divorced" || mark === "ended" ? " ended" : ""}${mark ? "" : " unsaid"}" data-t-couple="${f.id}" data-x="${x - 10}" data-y="${y - 10}"
        title="${esc(says)}" aria-label="${esc(says + (edit ? ". Change" : ""))}"><svg viewBox="0 0 14 14" aria-hidden="true"><path d="${MARK_PATHS[mark]}"/></svg>${
          f.kind === "divorced" ? `<b aria-hidden="true">div.</b>` : f.kind === "separated" ? `<b aria-hidden="true">sep.</b>` : ""}</button>`;
  }).join("");
}

function couplePopFor(fid) {
  const f = tr.data.families.find(x => x.id === fid), pop = $("#tree-pop");
  if (!f) return;
  const names = coupleNames(f);
  const kinds = [["", "a couple"], ["married", "married"], ["partners", "partners"],
    ["divorced", "divorced"], ["separated", "separated"]];
  // The change is saved on one of the two: someone with a name.
  const named = f.parents.map(q => tr.data.people.find(x => x.id === q)).find(q => q && q.name);
  pop.innerHTML = `<div class="tpop-head"><b>${esc(names.join(" and "))}</b>
        <button type="button" class="icon small" data-t-close aria-label="Close">&times;</button></div>
      <p class="tpop-says">${esc(coupleSays(f)[0].toUpperCase() + coupleSays(f).slice(1))}.</p>
      ${state.user.can_edit && named ? `<div class="pform tpop-add tpop-couple">
        <label>They are <select id="t-c-kind">${kinds.map(([v, t]) => `<option value="${v}"${(f.kind || "") === v ? " selected" : ""}>${t}</option>`).join("")}</select></label>
        <span class="tpop-years"><label>Since <input id="t-c-since" value="${esc(f.since || "")}" placeholder="year" inputmode="numeric" autocomplete="off"></label>
        <label>Until <input id="t-c-until" value="${esc(f.until || "")}" placeholder="year" inputmode="numeric" autocomplete="off"></label></span>
        <button type="button" class="primary" data-t-couple-save="${f.id}" data-name="${esc(named.name)}">Save</button>
        <p class="muted small">A divorce or separation shows on the tree as a broken line marked "div." or "sep.". Undo puts it back.</p></div>` : ""}`;
  pop.hidden = false;
  pop.dataset.id = "";
  if ($("#t-c-kind")) $("#t-c-kind").focus();
}

/** To whoever's whole name is in this box. */
export function findInTree(box) {
  const p = tr.data && tr.data.people.find(q => q.name.toLowerCase() === box.value.trim().toLowerCase());
  if (!p) return;
  tr.sel = p.id; focusTree(p.id, true); treePopFor(p.id);
  box.value = ""; box.blur();
}

function closeTreePop() {
  $("#tree-pop").hidden = true; $("#tree-pop").innerHTML = "";
  if (tr.redrawLater) {  // faces came while it was open
    tr.redrawLater = false;
    if (tr.data && tr.data.people.length) renderTree(true); else renderTreeSide();  // keep a start form
  }
}

// "+ Parent" and its like: who, and what they are, on one small form. A word like "wife"
// says two things at once (she, and married), so nobody is asked for either.
const ADD_WORDS = {
  parent: [["", "parent"], ["F", "mother"], ["M", "father"]],
  child: [["", "child"], ["F", "daughter"], ["M", "son"]],
  sibling: [["", "brother or sister"], ["F", "sister"], ["M", "brother"]],
  partner: [["", "partner"], ["F:married", "wife"], ["M:married", "husband"], ["F:divorced", "ex-wife"], ["M:divorced", "ex-husband"]],
};

function addPopFor(id, rel) {
  const p = treePerson(id), pop = $("#tree-pop");
  if (!p) return;
  const partners = treeLinks(tr.data.families, id).filter(l => l.rel === "partner").map(l => treePerson(l.id)).filter(q => q && q.name);
  const title = { parent: "a parent", child: "a child", partner: "a partner", sibling: "a brother or sister" }[rel];
  pop.innerHTML = `<div class="tpop-head"><b>Add ${title} of ${esc(p.name)}</b>
        <button type="button" class="icon small" data-t-close aria-label="Close">&times;</button></div>
      <div class="pform tpop-add">
        <input type="hidden" id="t-rel" value="${rel}">
        <label>Their name ${pickHtml("t-name", "First and last name")}</label>
        <label>${esc(p.name)}'s <select id="t-word">${options(ADD_WORDS[rel], "")}</select></label>
        ${rel === "child" && partners.length ? `<label class="t-with">Other parent <select id="t-with">${partners.map(q =>
          `<option value="${esc(q.name)}"${partners.length === 1 ? " selected" : ""}>${esc(q.name)}</option>`).join("")}<option value=""${partners.length === 1 ? "" : " selected"}>someone else, or not known</option></select></label>` : ""}
        <label>Born, if you know <input id="t-new-born" placeholder="A year is enough" autocomplete="off" inputmode="numeric"></label>
        ${["parent", "child"].includes(rel) ? `<label class="t-how">By birth, or not <select id="t-how"><option value="">by birth, or not said</option>
          <option value="adopted">adopted</option><option value="step">step</option><option value="foster">foster</option></select></label>` : ""}
        <button type="button" class="primary" data-t-add>Add</button>
        <p class="muted small tpop-note" id="t-add-note">Everyone sees it on the tree at once. Undo takes it back.</p></div>`;
  pop.querySelector("#t-name").dataset.not = p.name;
  pop.hidden = false;
  pop.dataset.id = id;
  $("#t-name").focus();
}

function treePopFor(id, rel) {
  if (ADD_WORDS[rel]) return addPopFor(id, rel);
  const p = tr.data.people.find(q => q.id === id), pop = $("#tree-pop");
  if (!p) return;
  const admin = state.user.can_edit;  // any editor builds the tree
  const partners = tr.data.families.filter(f => f.parents.includes(id))
    .flatMap(f => f.parents.filter(q => q !== id)).map(q => tr.data.people.find(x => x.id === q)).filter(Boolean);
  pop.innerHTML = `<div class="tpop-head"><b>${esc(p.name)}</b> <span class="muted small">${esc([lifeYears(p), p.birth_name && p.birth_name !== p.name ? `born ${p.birth_name}` : ""].filter(Boolean).join(" · "))}</span>
        <button type="button" class="icon small" data-t-close aria-label="Close">&times;</button></div>
      <span class="tpop-btns"><button type="button" class="pillbtn" data-t-open>Open ${esc(p.name)}</button>
      ${tr.focus !== id ? `<button type="button" class="pillbtn" data-t-focus="${id}">Show ${esc(p.name)}'s family</button>` : ""}
      ${admin && p.name ? `<button type="button" class="pillbtn tpop-out" data-t-out>Remove from tree</button>` : ""}</span>
      ${admin && p.name ? `<div class="pform tpop-info">
        <label>Born <input id="t-born" value="${esc((p.born_approx ? "about " : "") + (p.born || ""))}" placeholder="1967, May 1967 or 5/17/1967" autocomplete="off"></label>
        <label>Died <input id="t-died" value="${esc((p.died_approx ? "about " : "") + (p.died || ""))}" placeholder="leave empty if living" autocomplete="off"></label>
        <button type="button" class="pillbtn" data-t-save-info>Save dates</button>
        <span class="muted small tpop-info-msg" role="status"></span></div>` : ""}
      ${admin ? treeFixHtml(p) : ""}
      ${admin ? `<div class="pform tpop-add">
        <label>Add <select id="t-rel"><option value="parent">a parent</option><option value="child">a child</option>
          <option value="partner">a partner or spouse</option><option value="sibling">a brother or sister</option></select></label>
        <label>Who ${pickHtml("t-name", "Type a name: someone on the videos, or someone new")}</label>
        <label class="t-how">How <select id="t-how"><option value="">—</option><option value="birth">by birth</option>
          <option value="adopted">adopted</option><option value="step">step</option><option value="foster">foster</option></select></label>
        ${partners.length ? `<label class="t-with">Other parent <select id="t-with"><option value="">nobody known</option>${partners.map(q =>
          `<option value="${esc(q.name)}"${partners.length === 1 ? " selected" : ""}>${esc(q.name)}</option>`).join("")}</select></label>` : ""}
        <button type="button" class="primary" data-t-add>Add</button></div>` : ""}`;
  pop.hidden = false;
  pop.dataset.id = id;
  pop.querySelectorAll("[data-crop]").forEach(applyCrop);
  if (rel === "born" && $("#t-born")) $("#t-born").focus();
  else if (rel && $("#t-rel")) { $("#t-rel").value = rel; $("#t-name").focus(); }
  syncTreePop();
}

// The id of the person the tree page was sent under exactly this name, if any:
// a request says who it means by id as well (the id decides on the server).
function treeId(name) {
  const d = tr.data || {};
  for (const list of [d.people, d.others, d.aside])
    for (const p of list || []) if (p.id != null && p.name === name) return p.id;
  return null;
}
const treeIds = body => {
  const out = { ...body };
  for (const k of ["name", "other", "with"]) if (out[k]) out[`${k}_id`] = treeId(out[k]);
  return out;
};

/** A details change made from the tree (dates on a card, "Not family"). */
async function treeInfo(name, fields, ok) {
  let res;
  try { res = await api("/api/people/info", { method: "POST", body: treeIds({ name, ...fields }) }); }
  catch (e) { $("#tree-msg").textContent = e.message; return false; }
  pp.dirty = true; pp.list = null;
  closeTreePop();
  await loadTree();
  renderTree(true);
  $("#tree-msg").innerHTML = `${esc(ok)}${res.batch ? ` <button type="button" class="link" data-t-undo="${esc(res.batch)}">Undo</button>` : ""}`;
  return true;
}

// Mistakes are easy to make while building a tree: say again how two people are
// related, take off one link, or take someone out of the tree altogether (below).
// Undo puts any of it back.
const REL_CHOICES = [["parent", "parent"], ["child", "child"], ["partner", "partner or spouse"], ["sibling", "brother or sister"]];
const HOW_CHOICES = [["", "—"], ["birth", "by birth"], ["adopted", "adopted"], ["step", "step"], ["foster", "foster"]];
const options = (choices, now) => choices.map(([v, t]) =>
  `<option value="${v}"${v === now ? " selected" : ""}>${t}</option>`).join("");
const treePerson = id => tr.data.people.find(q => q.id === id);

/** What the person at the other end of a link is, in a word: "father", "wife"... */
function linkWord(link, q) {
  const word = (m, f, n) => ({ M: m, F: f }[q.sex] || n);
  if (link.rel === "parent") return word("father", "mother", "parent");
  if (link.rel === "child") return word("son", "daughter", "child");
  if (link.rel === "sibling") return word("brother", "sister", "brother or sister");
  const f = tr.data.families.find(x => x.id === link.family) || {};
  return f.kind === "married" || f.kind === "divorced" ? word("husband", "wife", "spouse") : "partner";
}

function treeFixHtml(p) {
  const rows = treeLinks(tr.data.families, p.id).map(l => [l, treePerson(l.id)]).filter(([, q]) => q && q.name).map(([l, q]) => {
    const w = linkWord(l, q);
    // (Brothers and sisters follow from their parents: taking that off would take
    // them off the parents too, so it is only offered where no parent is known.)
    return `<div class="tlink"><span class="tlink-who"><span class="muted small">${esc(w)}</span> ${esc(q.name)}</span>
        <button type="button" class="link small" data-t-relink="${q.id}" aria-label="${esc(`Change how ${q.name} is related to ${p.name}`)}">Change</button>
        ${l.rel !== "sibling" || l.bare ? `<button type="button" class="pchip-x" data-t-unlink="${q.id}"
        title="${esc(`${q.name} is not ${p.name}'s ${w}`)}" aria-label="${esc(`Take off ${q.name} as ${p.name}'s ${w}`)}">×</button>` : ""}</div>`;
  });
  if (!rows.length) return "";
  return `<details class="tpop-fix"><summary>Fix a link</summary>
      <p class="muted small">Change says what someone really is to ${esc(p.name)}; × takes the link off.</p>
      <div class="tpop-links">${rows.join("")}</div></details>`;
}

/** "Change" beside a link: what are they really? Asked right under it. */
function relinkForm(button, id) {
  const p = treePerson(+$("#tree-pop").dataset.id), q = treePerson(id);
  const link = p && q && treeLinks(tr.data.families, p.id).find(l => l.id === id);
  document.querySelectorAll("#tree-pop .tpop-change").forEach(el => el.remove());
  if (!link) return;
  const others = treeLinks(tr.data.families, p.id).filter(l => l.rel === "partner" && l.id !== id).map(l => treePerson(l.id)).filter(x => x && x.name);
  button.closest(".tlink").insertAdjacentHTML("afterend", `<div class="pform tpop-add tpop-change" data-was="${link.rel}">
      <label>${esc(q.name)} is ${esc(p.name)}'s <select id="t-ch-rel">${options(REL_CHOICES, link.rel)}</select></label>
      <label class="t-how">How <select id="t-ch-how">${options(HOW_CHOICES, link.rel === "sibling" ? "" : link.how)}</select></label>
      ${others.length ? `<label class="t-with">Other parent <select id="t-ch-with"><option value="">nobody known</option>${others.map(x =>
        `<option value="${esc(x.name)}"${others.length === 1 ? " selected" : ""}>${esc(x.name)}</option>`).join("")}</select></label>` : ""}
      <button type="button" class="primary" data-t-change="${id}">Save</button></div>`);
  syncTreePop();
  $("#t-ch-rel").focus();
}

/** Asked before someone is taken out of the tree: what happens to them, and to
 * whoever is on the tree only through them. */
function removePopFor(id) {
  const p = treePerson(id), pop = $("#tree-pop");
  if (!p) return;
  const names = ids => {
    const all = ids.map(i => (treePerson(i) || {}).name || "Someone");
    const some = all.length > 4 ? [...all.slice(0, 3), `${all.length - 3} others`] : all;
    return some.length > 1 ? `${some.slice(0, -1).join(", ")} and ${some[some.length - 1]}` : some[0];
  };
  const { alone, apart } = treeWithout(tr.data.families, id);
  const says = [
    p.videos ? `${p.name} stays on the site: ${plural(p.videos, "video")} and every face keep the name.`
      : p.cover ? `${p.name} stays on the site: photos and faces keep the name.`
      : tr.data.warming ? "Videos, photos and faces with this name keep it."
      : `${p.name} is on no video or photo here, so the name goes from the site too, unless a document or recipe has it.`,
    alone.length ? `${names(alone)} ${alone.length > 1 ? "are" : "is"} on the tree only through ${p.name}, so ${alone.length > 1 ? "they leave" : "that card leaves"} it too.` : "",
    ...apart.map(g => `${names(g)} ${g.length > 1 ? "are" : "is"} no longer joined to the rest, and will be a tree apart.`),
  ].filter(Boolean);
  pop.innerHTML = `<div class="tpop-head"><b>Remove ${esc(p.name)} from the tree?</b>
        <button type="button" class="icon small" data-t-close aria-label="Close">&times;</button></div>
      ${says.map(t => `<p class="tpop-says">${esc(t)}</p>`).join("")}
      <span class="tpop-btns"><button type="button" class="primary" data-t-detach>Remove</button>
        <button type="button" class="pillbtn" data-t-id="${p.id}">Cancel</button></span>
      <p class="muted small tpop-note">Undo puts everything back.</p>`;
  pop.hidden = false;
  pop.dataset.id = id;
  pop.querySelector("[data-t-detach]").focus();
}

/** Whoever the tree was drawn around has left it (taken out, or on it only through
 * someone who was): draw it around the nearest of ``near`` who is still there. */
function refocus(near) {
  if (!tr.data) return false;
  if (tr.sel != null && !treePerson(tr.sel)) tr.sel = null;
  if (tr.focus == null || treePerson(tr.focus)) return false;
  tr.focus = near.find(treePerson) ?? null;
  return true;
}

function syncTreePop() {
  for (const rel of document.querySelectorAll("#t-rel, #t-ch-rel")) {
    const form = rel.closest(".pform"), how = form.querySelector(".t-how"), wi = form.querySelector(".t-with");
    if (how) how.hidden = !["parent", "child"].includes(rel.value);
    // (The other parent of someone who is their child already is added on the child's own card.)
    if (wi) wi.hidden = rel.value !== "child" || form.dataset.was === "child";
  }
}

/** A change to the tree's links. ``ok``: what to say once it is made (or a function
 * of the server's answer, asked when the tree is drawn afresh). ``show``: someone to
 * draw the tree around if they landed in another one. */
async function treeChange(body, ok, show = null) {
  if (tr.saving) return;
  // Say so at once: on a busy server saving and redrawing can take a moment.
  tr.saving = true;
  hidePicks();
  const buttons = [...document.querySelectorAll("#tree-pop button.primary, #tree button[data-t-start]")];
  buttons.forEach(b => { b.disabled = true; b.dataset.label = b.textContent; b.textContent = "Saving…"; });
  $("#tree-msg").textContent = "Saving…";
  let res;
  try { res = await api("/api/people/family", { method: "POST", body: treeIds(body) }); }
  catch (e) {
    $("#tree-msg").textContent = e.message;
    buttons.forEach(b => { b.disabled = false; b.textContent = b.dataset.label; });
    return;
  } finally { tr.saving = false; }
  pp.dirty = true; pp.list = null;
  const anchor = $("#tree-pop").dataset.id ? +$("#tree-pop").dataset.id : tr.sel;
  const before = anchor != null ? tr.hidden[anchor] || 0 : 0;
  const near = anchor != null && tr.data ? treeLinks(tr.data.families, anchor).map(l => l.id) : [];
  closeTreePop();
  await loadTree();
  const moved = refocus(near);
  renderTree(!moved);
  if (moved) syncAddress();
  // Added beyond what's drawn (a parent of the top row): draw around them.
  if (anchor != null && tr.pos[anchor] && (tr.hidden[anchor] || 0) > before) focusTree(anchor, true);
  // Placed in another tree than the one drawn (a friend's family): show it.
  const placed = show && tr.data && tr.data.people.find(q => q.name === show);
  if (placed && treeGroupOf(placed.id) !== treeGroupOf(tr.focus)) focusTree(placed.id);
  if (!tr.data) return;  // (it says itself that it could not be read)
  const said = typeof ok === "function" ? ok(res) : ok;
  $("#tree-msg").innerHTML = `${esc(said)}${res.batch ? ` <button type="button" class="link" data-t-undo="${esc(res.batch)}">Undo</button>` : ""}`;
}

/** After a link was taken off: what is still so, where that could surprise. */
function unlinkSays(p, q, link, kids) {
  const base = `${q.name} and ${p.name} are no longer linked.`;
  if (link.rel === "partner") return kids ? `${base} Their children stay with ${p.name}.` : base;
  if (link.rel !== "parent" && link.rel !== "child") return base;
  const [parent, child] = link.rel === "parent" ? [q, p] : [p, q];
  const other = treeLinks(tr.data.families, child.id).filter(l => l.rel === "parent")
    .find(l => tr.data.families.some(f => f.parents.includes(l.id) && f.parents.includes(parent.id)));
  const o = other && treePerson(other.id);
  return o ? `${base} ${parent.name} is still ${o.name}'s partner on the tree.` : base;
}

// Moving around, the way map and genealogy sites do: drag anywhere (on a card
// too) to move, pinch or ⌘/Ctrl + scroll to zoom where the pointer is, scroll
// or two fingers on a trackpad to move, double-click empty space to zoom in.
const tview = $("#tree-view");
const tpoints = new Map();
let tdrag = null;
setup.push(() => {
  tview.addEventListener("pointerdown", ev => {
    if (ev.target.closest(".tree-empty") || !tr.w) return;
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    // no text selection or picture dragging when a drag starts on a name
    if (ev.pointerType === "mouse") ev.preventDefault();
    stopTreeAnim(); hideTreeHover();
    tpoints.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    tdrag = { moved: 0, x: tr.x, y: tr.y, start: { x: ev.clientX, y: ev.clientY }, k: tr.k, dist: null };
    if (tpoints.size === 2) {
      const [a, b] = [...tpoints.values()];
      tdrag.dist = Math.hypot(a.x - b.x, a.y - b.y); tdrag.mid = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    }
  });
  tview.addEventListener("pointermove", ev => {
    if (!tdrag || !tpoints.has(ev.pointerId)) return;
    tpoints.set(ev.pointerId, { x: ev.clientX, y: ev.clientY });
    if (tpoints.size === 2 && tdrag.dist) {
      const [a, b] = [...tpoints.values()], r = tview.getBoundingClientRect();
      const f = Math.hypot(a.x - b.x, a.y - b.y) / tdrag.dist;
      zoomTree(tdrag.k * f / tr.k, tdrag.mid.x - r.left, tdrag.mid.y - r.top);
      tdrag.moved = 99; return;
    }
    const dx = ev.clientX - tdrag.start.x, dy = ev.clientY - tdrag.start.y;
    tdrag.moved = Math.max(tdrag.moved, Math.abs(dx) + Math.abs(dy));
    if (tdrag.moved > 4) {
      if (!tview.hasPointerCapture(ev.pointerId)) tview.setPointerCapture(ev.pointerId);
      tview.classList.add("dragging");
      tr.x = tdrag.x + dx; tr.y = tdrag.y + dy; applyTreeView();
    }
  });
});
const tEnd = ev => {
  tpoints.delete(ev.pointerId);
  if (!tpoints.size) { tview.classList.remove("dragging"); setTimeout(() => { tdrag = null; }, 0); }
};
setup.push(() => {
  tview.addEventListener("pointerup", tEnd);
  tview.addEventListener("pointercancel", tEnd);
});
// Safari sends a trackpad pinch as gesture events, not ctrl + scroll.
let tGesture = null;
setup.push(() => {
  tview.addEventListener("gesturestart", ev => { ev.preventDefault(); stopTreeAnim(); tGesture = tr.k; });
  tview.addEventListener("gesturechange", ev => {
    if (tGesture == null || !tr.w) return;
    ev.preventDefault();
    const r = tview.getBoundingClientRect();
    zoomTree(tGesture * ev.scale / tr.k, ev.clientX - r.left, ev.clientY - r.top);
  });
  tview.addEventListener("gestureend", ev => { ev.preventDefault(); tGesture = null; });
  tview.addEventListener("wheel", ev => {
    if (!tr.w) return;
    ev.preventDefault();
    stopTreeAnim(); hideTreeHover();
    const r = tview.getBoundingClientRect();
    const unit = ev.deltaMode === 1 ? 16 : ev.deltaMode === 2 ? r.height : 1;
    let dx = ev.deltaX * unit, dy = ev.deltaY * unit;
    if (ev.ctrlKey || ev.metaKey) {
      // a pinch (ctrl) or ⌘/Ctrl + mouse wheel; a wheel notch is about 25%
      if (tGesture != null) return;
      zoomTree(Math.exp(-Math.max(-45, Math.min(45, dy)) / 200), ev.clientX - r.left, ev.clientY - r.top);
      return;
    }
    if (ev.shiftKey && !dx) { dx = dy; dy = 0; }  // shift + wheel: sideways
    tr.x -= dx; tr.y -= dy; applyTreeView();
  }, { passive: false });
  tview.addEventListener("dblclick", ev => {
    if (!tr.w || ev.target.closest("button, .tree-empty")) return;
    const r = tview.getBoundingClientRect();
    zoomTree(ev.shiftKey ? 1 / 1.6 : 1.6, ev.clientX - r.left, ev.clientY - r.top, true);
  });
  // A card's quick facts when the mouse rests on it.
  tview.addEventListener("pointerover", ev => {
    const card = ev.target.closest(".tcard");
    if (ev.pointerType !== "mouse" || !card || (tdrag && tdrag.moved > 4)) return;
    clearTimeout(tHoverTimer);
    tHoverTimer = setTimeout(() => { if (!tdrag && !$("#tree").hidden && card.isConnected) showTreeHover(card); }, 350);
  });
  tview.addEventListener("pointerout", ev => {
    const card = ev.target.closest(".tcard");
    if (card && !card.contains(ev.relatedTarget)) hideTreeHover();
  });
});
// The map in the corner: tap or drag to look there.
const mini = $("#tree-mini");
let miniDrag = false;
const miniGo = ev => {
  if (!tr.mini) return;
  const r = mini.getBoundingClientRect(), v = tview.getBoundingClientRect();
  const cx = (ev.clientX - r.left - tr.mini.ox) / tr.mini.s, cy = (ev.clientY - r.top - tr.mini.oy) / tr.mini.s;
  setTreeView(v.width / 2 - cx * tr.k, v.height / 2 - cy * tr.k, tr.k, ev.type === "pointerdown");
};
setup.push(() => {
  mini.addEventListener("pointerdown", ev => { ev.preventDefault(); miniDrag = true; mini.setPointerCapture(ev.pointerId); miniGo(ev); });
  mini.addEventListener("pointermove", ev => { if (miniDrag) miniGo(ev); });
  mini.addEventListener("pointerup", () => { miniDrag = false; });
  mini.addEventListener("pointercancel", () => { miniDrag = false; });
  $("#tree-zoom").addEventListener("input", ev => zoomTree(+ev.target.value / 100 / tr.k));
  // Keys while the tree is open (not while typing): arrows move, + and − zoom,
  // 0 shows it all, C goes back to the focus person, H to your own family.
  window.addEventListener("keydown", ev => {
    if ($("#tree").hidden || !tr.w || ev.metaKey || ev.ctrlKey || ev.altKey) return;
    if (/INPUT|TEXTAREA|SELECT/.test(ev.target.tagName) || ev.target.isContentEditable) return;
    const step = ev.shiftKey ? 360 : 120;
    const keys = {
      ArrowLeft: () => panTree(step, 0, true), ArrowRight: () => panTree(-step, 0, true),
      ArrowUp: () => panTree(0, step, true), ArrowDown: () => panTree(0, -step, true),
      "+": () => zoomTree(1.25, null, null, true), "=": () => zoomTree(1.25, null, null, true),
      "-": () => zoomTree(0.8, null, null, true), _: () => zoomTree(0.8, null, null, true),
      0: () => fitTree(true), c: () => viewFocus(true), C: () => viewFocus(true),
      h: () => $("#tree-me").click(), H: () => $("#tree-me").click(),
    };
    const run = keys[ev.key];
    if (!run) return;
    ev.preventDefault(); ev.stopPropagation();
    hideTreeHover(); run();
  }, true);

  $("#tree-open").addEventListener("click", () => openTree());
  $("#tree-close").addEventListener("click", () => { closeTreePop(); closeSheet("#tree"); });
  $("#tree-in").addEventListener("click", () => zoomTree(1.25, null, null, true));
  $("#tree-out").addEventListener("click", () => zoomTree(0.8, null, null, true));
  $("#tree-fit").addEventListener("click", () => fitTree(true));
  $("#tree-recenter").addEventListener("click", () => viewFocus(true));
  $("#tree-whole").addEventListener("click", () => { tr.whole = !tr.whole; tr.sel = null; tr.one = null; closeTreePop(); renderTree(); });
  narrow.addEventListener("change", () => { if (!$("#tree").hidden && tr.data) { tr.one = null; renderTree(); } });
  $("#tree-me").addEventListener("click", () => focusTree(defaultFocus()));
  $("#tree-which").addEventListener("change", ev => {
    const g = (tr.groups || [])[+ev.target.value];
    if (g) focusTree(g.rep);
    ev.target.blur();  // (the tree's keys work again)
  });
  $("#tree-find").addEventListener("change", ev => findInTree(ev.target));
  $("#tree").addEventListener("change", ev => { if (ev.target.id === "t-rel" || ev.target.id === "t-ch-rel") syncTreePop(); });
  // A partly known date: show the calendar, the month and year, or just the year.
  document.addEventListener("change", ev => {
    const id = ev.target.dataset && ev.target.dataset.datePrec;
    if (id) dateShowFor(id);
  });
  $("#tree").addEventListener("input", ev => {
    if (ev.target.classList.contains("tpick-in")) showPicks(ev.target);
    else if (ev.target.id === "tree-side-q") renderTreeSide();
  });
  $("#tree").addEventListener("focusin", ev => {
    if (ev.target.classList.contains("tpick-in")) { hidePicks(ev.target.parentElement); showPicks(ev.target); }
  });
  // Not on a button of the card or a form: closing the list then would move the button away
  // before the click lands, and the tap would do nothing. The button closes it.
  $("#tree").addEventListener("pointerdown", ev => {
    if (!ev.target.closest(".tpick-wrap") && !ev.target.closest(".pform button, .tree-pop button")) hidePicks();
  });
  $("#tree").addEventListener("keydown", ev => {
    if (ev.key === "Escape") {
      ev.stopImmediatePropagation();
      if (!$("#tree-pop").hidden) closeTreePop(); else closeSheet("#tree");
    } else if (ev.key === "Enter" && (ev.target.id === "t-born" || ev.target.id === "t-died")) {
      ev.preventDefault();
      document.querySelector("#tree-pop [data-t-save-info]").click();
    } else if (ev.key === "Enter" && (ev.target.id === "t-c-since" || ev.target.id === "t-c-until")) {
      ev.preventDefault();
      document.querySelector("#tree-pop [data-t-couple-save]").click();
    } else if (ev.key === "Enter" && ev.target.classList.contains("tpick-in")) {
      ev.preventDefault();
      const first = ev.target.parentElement.querySelector(".tpick:not([hidden]) .tpick-row");
      if (first && first.dataset.tPick.toLowerCase() !== ev.target.value.trim().toLowerCase()) first.click();
      else { hidePicks(); ev.target.closest(".pform").querySelector(".primary").click(); }
    }
  });
  $("#tree").addEventListener("click", async ev => {
    const t = ev.target.closest("button");
    if (!t) return;
    const ds = t.dataset;
    if (ds.tPick !== undefined) {
      const input = t.closest(".tpick-wrap").querySelector("input");
      input.value = ds.tPick; hidePicks();
      return;
    }
    if (ds.oneOpen !== undefined) {
      const p = treePerson(tr.focus);
      closeSheet("#tree");
      openPeople({ name: p.name }, p.id);
    } else if (ds.tId) {
      if (tdrag && tdrag.moved > 4) return;  // the end of a drag, not a tap
      tr.sel = +ds.tId;
      renderTree(true);
      treePopFor(+ds.tId);
    } else if (ds.tCouple) {
      if (tdrag && tdrag.moved > 4) return;
      couplePopFor(+ds.tCouple);
    } else if (ds.tCoupleSave) {
      const f = tr.data.families.find(x => x.id === +ds.tCoupleSave);
      const now = { kind: $("#t-c-kind").value, since: $("#t-c-since").value.trim(), until: $("#t-c-until").value.trim() };
      await treeChange({ name: ds.name, action: "couple", family: f.id, ...now },
        `${coupleNames(f).join(" and ")}: ${coupleSays({ ...f, ...now })}`);
    } else if (ds.tFocus) {
      if (tdrag && tdrag.moved > 4) return;
      focusTree(+ds.tFocus);
    } else if (ds.tMode) {
      const before = treeScreenPos();
      tr.mode = ds.tMode; renderTree(true); glideFrom(before); viewFocus(true);
    } else if (ds.tSlot) {
      if (tdrag && tdrag.moved > 4) return;
      treePopFor(tr.sel, ds.tSlot);
    } else if (t.id === "tree-side-btn") {
      tr.side = !tr.side; renderTreeSide();
    } else if (ds.tSideTab) {
      tr.sideTab = ds.tSideTab; renderTreeSide();
    } else if (ds.tNotfamily) {
      await treeInfo(ds.tNotfamily, { kind: "friend" }, `${ds.tNotfamily} won't be offered for the tree.`);
    } else if (ds.tFamily) {
      await treeInfo(ds.tFamily, { kind: "person" }, `${ds.tFamily} is offered for the tree again.`);
    } else if (ds.tGap) {
      tr.sel = +ds.tGap;
      if (tr.pos[tr.sel]) renderTree(true); else focusTree(tr.sel, true);  // (not drawn in Close family: draw around them)
      treePopFor(tr.sel, "born");
      bringIntoView(tr.sel);
    } else if (ds.tSaveInfo !== undefined) {
      const p = tr.data.people.find(q => q.id === +$("#tree-pop").dataset.id);
      const born = partialDate($("#t-born").value), died = partialDate($("#t-died").value);
      const bad = !born ? "#t-born" : !died ? "#t-died" : null;
      if (bad) {
        document.querySelector("#tree-pop .tpop-info-msg").textContent = "A date is a year, a month and year, or a day: 1967, May 1967, 5/17/1967.";
        $(bad).focus(); return;
      }
      await treeInfo(p.name, { born: born.date, born_approx: born.about, died: died.date, died_approx: died.about }, `Saved ${p.name}'s dates.`);
    } else if (ds.tPlace) {
      placePopFor(ds.tPlace);
    } else if (ds.tPlaceAdd) {
      const of = $("#t-place-of").value.trim(), rel = $("#t-place-rel").value;
      if (!of) { $("#t-place-of").focus(); return; }
      const words = { parent: "a parent", child: "a child", partner: "a partner", sibling: "a brother or sister" }[rel];
      // Someone the site has never heard of can only be the "other" of a change:
      // say the same thing from the side of the person being placed.
      const known = knownPeople(false).some(p => p.name.toLowerCase() === of.toLowerCase());
      const turned = { parent: "child", child: "parent", partner: "partner", sibling: "sibling" }[rel];
      await treeChange(known ? { name: of, action: rel, other: ds.tPlaceAdd } : { name: ds.tPlaceAdd, action: turned, other: of },
        `Added ${ds.tPlaceAdd} as ${words} of ${of}`, ds.tPlaceAdd);
    } else if (ds.tRelink !== undefined) {
      relinkForm(t, +ds.tRelink);
    } else if (ds.tChange !== undefined) {
      const p = treePerson(+$("#tree-pop").dataset.id), q = treePerson(+ds.tChange), to = $("#t-ch-rel").value;
      const body = { name: p.name, action: "change", other: q.name, to };
      if (["parent", "child"].includes(to)) body.child_kind = $("#t-ch-how").value;
      if (to === "child" && $("#t-ch-with") && !$("#t-ch-with").closest("label").hidden && $("#t-ch-with").value) body.with = $("#t-ch-with").value;
      await treeChange(body, `${q.name} is now ${p.name}'s ${REL_CHOICES.find(([v]) => v === to)[1]}.`);
    } else if (ds.tUnlink !== undefined) {
      const p = treePerson(+$("#tree-pop").dataset.id), q = treePerson(+ds.tUnlink);
      const link = treeLinks(tr.data.families, p.id).find(l => l.id === q.id);
      const kids = (tr.data.families.find(f => f.id === link.family) || { children: [] }).children.length;
      await treeChange({ name: p.name, action: "remove", other: q.name }, () => unlinkSays(p, q, link, kids));
    } else if (ds.tOut !== undefined) {
      removePopFor(+$("#tree-pop").dataset.id);
    } else if (ds.tDetach !== undefined) {
      const p = treePerson(+$("#tree-pop").dataset.id);
      await treeChange({ name: p.name, action: "detach" }, res => res.gone
        ? `${p.name} is off the tree and off the site: nothing else used the name.`
        : `${p.name} is off the tree. Videos, photos and faces keep the name.`);
    } else if (ds.tClose !== undefined) closeTreePop();
    else if (ds.tOpen !== undefined) {
      const p = tr.data.people.find(q => q.id === +$("#tree-pop").dataset.id);
      closeTreePop(); closeSheet("#tree");
      openPeople({ name: p.name });
    } else if (ds.tAdd !== undefined) {
      const p = tr.data.people.find(q => q.id === +$("#tree-pop").dataset.id);
      const rel = $("#t-rel").value, other = $("#t-name").value.trim();
      if (!other) { $("#t-name").focus(); return; }
      const body = { name: p.name, action: rel, other };
      if (["parent", "child"].includes(rel)) body.child_kind = $("#t-how").value;
      if (rel === "child" && $("#t-with") && $("#t-with").value) body.with = $("#t-with").value;
      let words = { parent: "a parent", child: "a child", partner: "a partner", sibling: "a brother or sister" }[rel];
      if ($("#t-word")) {
        const born = partialDate($("#t-new-born").value), [sex, kind] = $("#t-word").value.split(":");
        if (!born) { $("#t-add-note").textContent = "A date is a year, a month and year, or a day: 1967, May 1967, 5/17/1967."; $("#t-new-born").focus(); return; }
        body.about = { sex, kind: kind || "", born: born.date, born_approx: born.about };
        if (sex) words = ADD_WORDS[rel].find(([v]) => v === $("#t-word").value)[1];
      }
      await treeChange(body, /^a /.test(words) ? `Added ${other} as ${words} of ${p.name}` : `Added ${other} as ${p.name}'s ${words}`);
    } else if (ds.tStart !== undefined) {
      const a = $("#t-start-a").value.trim(), b = $("#t-start-b").value.trim(), rel = $("#t-start-rel").value;
      if (!a || !b) return;
      await treeChange({ name: b, action: rel, other: a }, `Added ${a} as the ${rel === "sibling" ? "brother or sister" : rel} of ${b}`);
    } else if (ds.tUndo) {
      try { await api("/api/faces/undo", { method: "POST", body: { batch: ds.tUndo } }); }
      catch (e) { $("#tree-msg").textContent = e.message; return; }
      pp.dirty = true; pp.list = null;
      await loadTree(); renderTree(true);
      $("#tree-msg").textContent = "Undone.";
    }
  });
  window.addEventListener("resize", () => { if (!$("#tree").hidden && tr.w && !tr.sel) viewFocus(); });
});
