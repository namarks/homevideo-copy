// photos.js: photos and recipes: the viewer (with a document in it: documents.js), its details, tagging, who can see what.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { growInto, shrinkTo } from "./motion.js";
import { APART_KINDS, coverAt, itemKind, keyOf, mineOf, norm, photoShown, playsOf, scenePeople, writtenDay } from "./search.js";
import { $, enc, esc, state, typingIn } from "./core.js";
import { api } from "./session.js";
import { cropFace } from "./cast.js";
import { fmtDur, refresh, renderGrid, shortName, thumbUrl, uniqueNames } from "./library.js";
import { syncAddress } from "./address.js";
import { closeSheet, openSheet } from "./account.js";
import { fmtPartial, initial, openPeople, plural, pp } from "./people.js";
import { paintWords, words, wordsHtml } from "./captions.js";
import { whenHtml } from "./when.js";
import { albumHtml, collectHtml, favHtml, stackDoor, stacksWith } from "./albums.js";
import { secondScans } from "./stacks.js";
import { MINE, isMine, onlySee, ownerName } from "./owners.js";
import { whoBadge, whoHtml } from "./mine.js";
import { notInTitle, ratioOf } from "./layout.js";
import { around, dayOf } from "./moments.js";
import { leaveDocument, renderDocument } from "./documents.js";
import { chaptersOf, companyOf, photoScore, picksOf, stillNear, videoScore } from "./chapters.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- photos and who can see what ----
// Photos come from the server already filtered to what this login may see.
// Admins also get each item's rule ("visibility") and pick who sees it.

const VIS_LABEL = { private: "Only me", logins: "Chosen logins", family: "Family" };
export const ph = { list: [], data: null, person: "", show: "all", sel: new Set(), picking: false,
  view: null, logins: null, session: 0 };

async function visLogins() {
  if (!ph.logins) ph.logins = (await api("/api/visibility")).logins;
  return ph.logins;
}

// An admin's "Who can see this" control for items ("scene:<id>", "photo:<id>").
// ``open``: what no rule means for this kind (Family for videos, Only me for photos).
export function visControl(items, rule, open) {
  const level = rule ? rule.level : "";
  const def = open ? "Everyone (default)" : "Only admins (not shared)";
  const chosen = rule && rule.level === "logins" ? rule.logins : [];
  return `<span class="vis" data-vis-items="${esc(items.join("\n"))}">
      <select data-vis-level aria-label="Who can see this">
        <option value=""${level ? "" : " selected"}>${def}</option>
        <option value="family"${level === "family" ? " selected" : ""}>Family (every login)</option>
        <option value="logins"${level === "logins" ? " selected" : ""}>Chosen logins…</option>
        <option value="private"${level === "private" ? " selected" : ""}>Only me</option>
      </select>
      <span class="vis-logins" data-vis-chosen="${esc(chosen.join(","))}"${level === "logins" ? "" : " hidden"}></span></span>`;
}

// An admin's "Who can see this person" control. A person is for everyone until
// an admin says otherwise; then the other logins get no name, face, page or
// place in the tree for them (the videos and photos they are in stay).
export function personVisControl(name, rule, id = null) {
  const level = rule ? rule.level : "";
  const chosen = rule && rule.level === "logins" ? rule.logins : [];
  return `<span class="vis" data-vis-person="${esc(name)}"${id != null ? ` data-vis-person-id="${id}"` : ""}>
      <select data-vis-level aria-label="Who can see ${esc(name)}">
        <option value=""${level ? "" : " selected"}>Everyone (default)</option>
        <option value="logins"${level === "logins" ? " selected" : ""}>Chosen logins…</option>
        <option value="private"${level === "private" ? " selected" : ""}>Only me</option>
      </select>
      <span class="vis-logins" data-vis-chosen="${esc(chosen.join(","))}"${level === "logins" ? "" : " hidden"}></span></span>`;
}
export const personVisMark = rule => rule && state.user.is_admin
  ? ` <i class="pvis-mark" title="${rule.level === "logins" ? "Only chosen logins see them" : "Only you see them"}">${rule.level === "logins" ? "👥" : "🔒"}</i>` : "";

async function fillVisLogins(box) {
  const span = box.querySelector(".vis-logins");
  const chosen = new Set((span.dataset.visChosen || "").split(",").filter(Boolean));
  const logins = await visLogins();
  span.innerHTML = logins.filter(u => u.username !== state.user.username && !u.movies_only).map(u =>
    `<label class="check small"><input type="checkbox" value="${esc(u.username)}"${chosen.has(u.username) ? " checked" : ""}> ${esc(u.display_name)}</label>`).join("")
    + ` <button type="button" class="pillbtn" data-vis-save>Save</button>`;
}

setup.push(() => {
  // A control that opens on "Chosen logins" shows who is chosen (and Save) at
  // once, without first switching to another level.
  new MutationObserver(() => {
    for (const span of document.querySelectorAll(".vis-logins:not([hidden]):empty:not([data-filling])")) {
      span.dataset.filling = "1";
      fillVisLogins(span.closest(".vis")).finally(() => delete span.dataset.filling);
    }
  }).observe(document.body, { childList: true, subtree: true });
});

async function saveVis(box, level) {
  const logins = [...box.querySelectorAll(".vis-logins input:checked")].map(i => i.value);
  if (box.dataset.visPerson != null) {  // a person, not an item
    const name = box.dataset.visPerson;
    const r = await api("/api/person-visibility", { method: "POST", body: { name, name_id: +box.dataset.visPersonId || null, level: level || null, logins } });
    if (pp.data && pp.who && pp.who.name === name) pp.data.visibility = r.rule;
    const row = pp.list && pp.list.named.find(p => p.name === name);
    if (row) row.visibility = r.rule;
    return r.rule;
  }
  const items = box.dataset.visItems.split("\n").filter(Boolean);
  const r = await api("/api/visibility", { method: "POST",
    body: { items, level: level || null, logins } });
  return r.rules;
}

/** Items have new rules ({"photo:3": rule or null}): say so wherever the page holds them.
 *  (`api` does this with the `rules` in the answer to any change.) */
export function putRules(rules) {
  for (const s of state.scenes) if (`scene:${s.id}` in rules) s.visibility = rules[`scene:${s.id}`];
  // The same photo or document can sit in the photo grid, the library, a
  // person's page and the viewer.
  for (const list of [ph.list, ph.view && ph.view.list, pp.data && pp.data.photos,
    pp.data && pp.data.items, pp.data && pp.data.recipes, state.items])
    for (const p of list || []) if (photoKey(p) in rules) {
      p.visibility = rules[photoKey(p)];
      if (p.owner) p.owner = { ...p.owner, level: p.visibility.level };
    }
}

setup.push(() => {
  document.addEventListener("change", async ev => {
    const sel = ev.target.closest && ev.target.closest("[data-vis-level]");
    if (!sel) return;
    const box = sel.closest(".vis");
    const span = box.querySelector(".vis-logins");
    if (sel.value === "logins") { span.hidden = false; fillVisLogins(box); return; }
    span.hidden = true;
    try {
      await saveVis(box, sel.value);
      visSaved(box);
    } catch (e) { alertMsg(box, e.message); }
  });
  document.addEventListener("click", async ev => {
    const btn = ev.target.closest && ev.target.closest("[data-vis-save]");
    if (!btn) return;
    const box = btn.closest(".vis");
    try { await saveVis(box, "logins"); visSaved(box); } catch (e) { alertMsg(box, e.message); }
  });
});

function alertMsg(box, text) {
  let m = box.querySelector(".vis-msg");
  if (!m) { m = document.createElement("span"); m.className = "vis-msg small"; box.appendChild(m); }
  m.textContent = text;
}

function visSaved(box) {
  if (box.closest(".ph-bar")) {  // a bulk change in the Photos sheet
    ph.sel.clear(); ph.picking = false;
    $("#photos-msg").textContent = "Saved.";
    return loadPhotos(true);
  }
  if (box.dataset.visPerson != null) {  // their page: the mark by the name follows
    const mark = $("#people-body .phead h2 .pvis-mark"), h2 = $("#people-body .phead h2");
    if (mark) mark.remove();
    if (h2 && pp.data && pp.data.visibility) h2.insertAdjacentHTML("beforeend", personVisMark(pp.data.visibility));
    const rule = pp.data && pp.data.visibility;
    alertMsg(box, !rule ? "Saved. Everyone sees them again."
      : rule.level === "logins" ? "Saved. Only the chosen logins see them now." : "Saved. Only you see them now.");
    return;
  }
  alertMsg(box, "Saved.");
  if (!$("#photos").hidden) renderPhotos();
  if (box.closest("#photo-view")) renderPhotoView();
  renderGrid();
}

/** The mark on a card: who sees it, for its owner, and for admins on what is nobody's. */
export function visBadge(s, open) {
  if (s.owner) return whoBadge(s);
  if (!state.user.is_admin) return "";
  const rule = s.visibility;
  if (open && mineOf(s) === MINE[0]) return `<i class="vbadge private" title="Private: ${esc(onlySee([s]))}">🔒</i>`;
  if (!rule) return open ? "" : `<i class="vbadge none" title="Not shared">•</i>`;
  const icon = { private: "🔒", logins: "👥", family: "🏠" }[rule.level] || "";
  return `<i class="vbadge ${esc(rule.level)}" title="${esc(VIS_LABEL[rule.level] || "")}">${icon}</i>`;
}

export const photoKey = p => p.key || `photo:${p.id}`;
export function recipeUrl(s, size) { return `/media/recipe/${encodeURIComponent(s.mid)}/${size}`; }
const photoUrl = (p, size = "thumb") => `/media/photo/${p.mid || p.id}/${size}${coverAt(p)}`;
const photoDate = p => {
  if (!p.taken_at) return "";
  // (Said by the family: a year, a month or a day, and maybe only about right.)
  if (p.taken_at.length <= 10) return (p.approximate ? "about " : "") + fmtPartial(p.taken_at);
  return writtenDay(p.taken_at, { year: "numeric", month: "short", day: "numeric" }) || p.taken_at.slice(0, 10);
};

async function openPhotos(person) {
  openSheet("#photos");
  ph.person = person || ""; ph.sel.clear(); ph.picking = false;
  $("#photos-msg").textContent = "";
  $("#photos-body").innerHTML = `<p class="muted ploading">Loading photos…</p>`;
  await loadPhotos(true);
}

async function loadPhotos(reset) {
  const session = reset ? ++ph.session : ph.session;
  const q = new URLSearchParams({ offset: reset ? 0 : ph.list.length, limit: 120 });
  if (ph.person) q.set("person", ph.person);
  if (state.user.is_admin) q.set("show", ph.show);
  try {
    const d = await api("/api/photos?" + q);
    if (session !== ph.session) return;
    ph.data = d;
    ph.list = reset ? d.photos : ph.list.concat(d.photos);
    renderPhotos();
  } catch (e) { $("#photos-body").innerHTML = `<p class="muted">${esc(e.message)}</p>`; }
}

function renderPhotos() {
  const d = ph.data, admin = state.user.is_admin;
  if (!d) return;
  $("#photos-title").textContent = ph.person ? `Photos of ${ph.person}` : "Photos";
  const people = d.people.map(p => `<option value="${esc(p.name)}"${p.name === ph.person ? " selected" : ""}>${esc(p.name)} (${p.count})</option>`).join("");
  const tabs = admin ? `<div class="ph-tabs" role="tablist">${[["all", "All"], ["review", `To review (${d.review_count || 0})`], ["shared", "Shared"], ["private", "Only me"]].map(([k, label]) =>
      `<button type="button" role="tab" class="pillbtn${ph.show === k ? " on" : ""}" aria-selected="${ph.show === k}" data-ph-show="${k}">${esc(label)}</button>`).join("")}</div>` : "";
  const settings = admin ? `<details class="ph-settings"${d.share_people && d.share_people.length ? "" : " open"}><summary>Sharing settings</summary>
        <p class="small">Photos are only yours until you share them. <b>To review</b> suggests photos where a person confirmed the face of someone below (Apple Photos names or a name given by hand; computer guesses never count).</p>
        <div class="ph-share">${(d.share_people || []).map(n => `<span class="chip small">${esc(n)} <button type="button" data-ph-unshare="${esc(n)}" aria-label="Stop suggesting ${esc(n)}">×</button></span>`).join("") || `<span class="muted small">Nobody yet.</span>`}
          <span class="pmove"><input id="ph-add" list="ph-names" placeholder="Suggest photos of…" autocomplete="off"><button type="button" class="pillbtn" data-ph-addshare>Add</button></span>
          <datalist id="ph-names">${d.people.map(p => `<option value="${esc(p.name)}">`).join("")}</datalist></div>
        <label class="check"><input type="checkbox" data-ph-family${d.family_on ? " checked" : ""}> Show shared photos to the other logins</label>
        <p class="muted small">${d.family_on ? "On: the other logins see the photos shared with them, and nothing else." : "Off: nobody else sees any of these photos, even ones you shared, until you turn this on. Photos someone added themselves are not affected: they choose who sees those."}</p></details>` : "";
  const n = ph.sel.size;
  const bar = admin ? `<div class="ph-bar">
        <button type="button" class="pillbtn${ph.picking ? " on" : ""}" data-ph-pick>${ph.picking ? "Done picking" : "Pick photos"}</button>
        ${ph.picking ? `<b>${n} picked</b> <button type="button" class="link small" data-ph-all>Pick all shown</button> · <button type="button" class="link small" data-ph-none>Clear</button>
          ${n ? visControl([...ph.sel].map(id => `photo:${id}`), null, false) : ""}` : ""}</div>` : "";
  const cells = ph.list.map(p => {
    const on = ph.sel.has(p.id);
    return `<button type="button" class="ph-cell${on ? " on" : ""}" data-ph-id="${p.id}" aria-pressed="${on}" title="${esc([photoDate(p), ...p.people].filter(Boolean).join(" · "))}">
        <img loading="lazy" decoding="async" src="${photoUrl(p)}" alt="">${p.clip ? `<i class="ph-live" title="Video">▶</i>` : p.live ? `<i class="ph-live" title="Live Photo">◉</i>` : ""}${visBadge(p, false)}${admin && p.candidate && !p.visibility ? `<i class="ph-cand" title="Suggested">★</i>` : ""}${on ? `<i class="ph-check">✓</i>` : ""}</button>`;
  }).join("");
  const empty = admin && ph.show === "review"
    ? (d.share_people && d.share_people.length ? "Nothing left to review." : "Add people under Sharing settings to get suggestions.")
    : "No photos here.";
  $("#photos-body").innerHTML = `${settings}${tabs}
      <div class="ph-head"><select id="photos-person" aria-label="Whose photos"><option value="">Everyone (${d.total})</option>${people}</select>
        <span class="muted small">${plural(d.total, "photo")}</span></div>
      ${bar}
      <div class="ph-grid">${cells || `<p class="muted">${empty}</p>`}</div>
      ${ph.list.length < d.total ? `<button type="button" class="pillbtn big pmore" data-ph-more>Show more (${ph.list.length} of ${d.total})</button>` : ""}`;
  if (ph.picking && n) {
    const box = $("#photos-body .ph-bar .vis");
    if (box) box.querySelector("select").value = "";
  }
}

setup.push(() => {
  $("#photos-body").addEventListener("change", ev => {
    if (ev.target.id === "photos-person") { ph.person = ev.target.value; ph.sel.clear(); loadPhotos(true); }
    if (ev.target.matches("[data-ph-family]")) {
      api("/api/photo-settings", { method: "POST", body: { family: ev.target.checked } })
        .then(() => loadPhotos(true)).catch(e => { $("#photos-msg").textContent = e.message; });
    }
  });

  $("#photos-body").addEventListener("click", async ev => {
    const t = ev.target.closest("button");
    if (!t) return;
    if (t.dataset.phShow) { ph.show = t.dataset.phShow; ph.sel.clear(); return loadPhotos(true); }
    if (t.hasAttribute("data-ph-more")) return loadPhotos(false);
    if (t.hasAttribute("data-ph-pick")) { ph.picking = !ph.picking; if (!ph.picking) ph.sel.clear(); return renderPhotos(); }
    if (t.hasAttribute("data-ph-all")) { ph.list.forEach(p => { if (!p.owner) ph.sel.add(p.id); }); return renderPhotos(); }
    if (t.hasAttribute("data-ph-none")) { ph.sel.clear(); return renderPhotos(); }
    if (t.dataset.phUnshare || t.hasAttribute("data-ph-addshare")) {
      const name = t.dataset.phUnshare || $("#ph-add").value.trim();
      if (!name) return;
      try {
        await api("/api/photo-people", { method: "POST", body: { name, on: !t.dataset.phUnshare } });
        return loadPhotos(true);
      } catch (e) { $("#photos-msg").textContent = e.message; return; }
    }
    if (t.dataset.phId) {
      const id = +t.dataset.phId, p = ph.list.find(x => x.id === id);
      // (Something somebody added has its own "Who can see this?", for its owner alone.)
      $("#photos-msg").textContent = ph.picking && p.owner ? isMine(p) ? "You added this one yourself: stop picking and open it to choose who sees it." : `Only ${ownerName(p)} can share this one.` : "";
      if (ph.picking && p.owner) return undefined;
      if (ph.picking) { ph.sel.has(id) ? ph.sel.delete(id) : ph.sel.add(id); return renderPhotos(); }
      return openPhotoView(ph.list, ph.list.findIndex(p => p.id === id));
    }
  });

  $("#photos-close").addEventListener("click", () => { ph.session++; closeSheet("#photos"); });
  $("#photos-open").addEventListener("click", () => openPhotos());
});

// One photo, big, with who's in it.
export function openPhotoView(list, index) {
  if (index < 0) return;
  state.wantItem = null;  // a picture is open: none is waited for any more
  ph.view = { list, index };
  $("#photo-view").hidden = false;
  renderPhotoView();
  if (list[index].kind !== "document" && list[index].kind !== "recipe") growInto($(".pv-stage"), $("#pv-img"));
  $("#photo-view").focus();
  syncAddress();
}

// The thumbnail (already in the browser from the grid) shows at once; the big
// picture replaces it once it has arrived, so the viewer is never empty.
function showBig(small, big) {
  const img = $("#pv-img");
  img.dataset.want = big;
  img.src = small;
  $("#pv-load").textContent = "Loading…";
  const pre = new Image();
  pre.onload = () => {
    if (img.dataset.want !== big) return;
    img.src = big; $("#pv-load").textContent = "";
  };
  pre.onerror = () => {
    if (img.dataset.want === big) $("#pv-load").textContent = "The full-size picture couldn't be loaded.";
  };
  pre.src = big;
}

function renderPhotoView() {
  const v = ph.view;
  if (!v) return;
  const p = v.list[v.index];
  $("#photo-view").classList.toggle("recipe-mode", p.kind === "recipe");
  $("#photo-view").classList.toggle("doc-mode", p.kind === "document");
  $("#photo-view").classList.toggle("photo-mode", !APART_KINDS.includes(p.kind));
  $("#photo-view").setAttribute("aria-label", p.kind === "document" ? "Document" : "Photo");
  $("#photo-view").setAttribute("aria-modal", String(p.kind !== "document"));
  $("#doc-page").hidden = p.kind !== "document";
  if (p.kind !== "document") leaveDocument();
  $("#pv-top").innerHTML = ""; drawDay(p);
  $("#pv-panel").setAttribute("aria-label", "Photo info");
  if (p.kind === "document") { $("#pv-info").hidden = true; setLive(null); renderPhotoInfo(null); pvSteps(v); return renderDocument(v, p); }
  if (p.kind === "recipe") return renderRecipeView(v, p);
  showBig(photoUrl(p, "thumb"), photoUrl(p, "large"));
  setLive(p);
  endTag();
  words.edit = false;
  paintAbout(v, p);
  $("#pv-info").hidden = false;
  pvInfo.hi = null;
  renderPhotoInfo(p);
  const mid = p.mid || p.id;
  photoInfo(p).then(info => {
    if (!isCurrentPhoto(mid)) return;
    // (Opened from somewhere its row does not say what the family wrote.)
    if (info.family_caption && !p.caption && !words.edit) { p.caption = info.family_caption; paintWords(p); paintMeta(p); }
  }).catch(() => {});
}

// What stands around the picture: a line saying what it is and one saying when, where
// and who the first doesn't name (the rest, faces, albums and who can see it, is in
// Details); where it stands in its day or list, and whether there is a next one.
function paintAbout(v, p) {
  $("#pv-cap").innerHTML = `${whoHtml(p)}<div class="pv-words" id="pv-words">${wordsHtml(p)}</div>
      <p class="pv-meta" id="pv-meta">${metaHtml(p)}</p>`;
  const day = pvDay.list, i = day.findIndex(x => photoKey(x) === photoKey(p));
  $("#pv-top").innerHTML = `<span id="pv-pos">${day.length ? `${i + 1} of ${day.length} from this day` : `${v.index + 1} of ${v.list.length}`}</span>${favHtml(photoKey(p))}`;
  pvSteps(v);
}

function metaHtml(p) {
  const who = notInTitle(p.people || [], p.caption || p.title).map(n => `<button type="button" class="link" data-pv-person="${esc(n)}">${esc(shortName(n))}</button>`);
  return [esc(photoDate(p)), esc(p.area || ""), who.length ? `with ${who.join(", ")}` : ""].filter(Boolean).join(" · ");
}
/** The picture that is open says again who sees it (its owner just changed that). */
export function repaintPhoto() { if (ph.view) renderPhotoView(); }
/** The library's rows are new ones (they were ``before``): the picture or document that
 * is open follows, unless something is being typed there. One this login may no longer
 * see closes. */
export function followItems(before) {
  const v = ph.view;
  if (!v) return;
  // (By key: a list from a person's page or the sharing review holds rows of another form.
  // Those stay, but for the ones that are different now.)
  const rows = list => new Map(list.map(x => [photoKey(x), x]));
  const old = rows(before), now = rows(state.items), key = photoKey(v.list[v.index]);
  const changed = k => old.has(k) && now.has(k) && JSON.stringify(old.get(k)) !== JSON.stringify(now.get(k));
  const gone = k => old.has(k) && !now.has(k);
  if (gone(key)) return closePhotoView();
  // (Neither Next nor the strip of the day leads to one that is gone.)
  const fewer = [...v.list, ...pvDay.list].some(x => gone(photoKey(x)));
  v.index -= v.list.slice(0, v.index).filter(x => gone(photoKey(x))).length;
  v.list = v.list.filter(x => !gone(photoKey(x))).map(x => (changed(photoKey(x)) ? now.get(photoKey(x)) : x));
  if (!changed(key) && !fewer) return;
  const p = v.list[v.index], media = x => JSON.stringify([x.clip, x.live, x.cover_ms]);
  const typing = words.edit || typingIn("#photo-view");
  if (!typing && (APART_KINDS.includes(p.kind) || changed(key) && media(old.get(key)) !== media(p))) return renderPhotoView();
  // (A photo or a phone's video stays as it is, and plays on: only what is said around it changes.)
  drawDay(p); pvSteps(v);
  if (typing) return;
  paintAbout(v, p);
  if (changed(key)) renderPhotoInfo(p);
}
export function paintMeta(p) { if ($("#pv-meta")) $("#pv-meta").innerHTML = metaHtml(p); }

// The strip under a photo: that day's others, as many as fit side by side, around
// the one shown. One the list doesn't have goes on through the day instead.
const pvDay = { list: [], p: null, n: 0 };
function drawDay(p) {
  const el = $("#pv-day");
  pvDay.p = p;
  pvDay.list = APART_KINDS.includes(p.kind) ? [] : dayOf(p, ph.view.list, state.items.filter(x => photoShown(x, state.hideCls) || photoKey(x) === photoKey(p)), photoKey);
  el.hidden = !pvDay.list.length;
  pvDay.n = 0;
  fitDay();
}
function fitDay() {
  const el = $("#pv-day"), day = pvDay.list, n = Math.max(3, Math.min(25, Math.floor(el.parentElement.clientWidth / 56)));
  if (!day.length || n === pvDay.n) return;
  pvDay.n = n;
  const at = day.findIndex(x => photoKey(x) === photoKey(pvDay.p)), [from, to] = around(day.length, at, n);
  el.innerHTML = day.slice(from, to).map((x, i) => `<button type="button" class="${from + i === at ? "now" : ""}" data-pv-day="${from + i}" aria-label="Photo ${from + i + 1} of ${day.length}"${
    from + i === at ? ` aria-current="true"` : ""}><img src="${photoUrl(x)}" alt="" loading="lazy" decoding="async"></button>`).join("");
}
setup.push(() => {
  new ResizeObserver(() => { if (ph.view) fitDay(); }).observe($(".pv-fig"));
  $("#pv-day").addEventListener("click", ev => {
    const t = ev.target.closest("[data-pv-day]");
    if (!t || !ph.view) return;
    const x = pvDay.list[+t.dataset.pvDay], i = ph.view.list.findIndex(y => photoKey(y) === photoKey(x));
    openPhotoView(...(i >= 0 ? [ph.view.list, i] : [pvDay.list, +t.dataset.pvDay]));
  });
  // A finger drawn across the photo turns to the next or the one before.
  const stage = $(".pv-stage");
  let from = null;
  stage.addEventListener("pointerdown", ev => {
    from = ev.pointerType === "touch" && ev.isPrimary && !pvTag.drawing && !ev.target.closest("video, button") ? { x: ev.clientX, y: ev.clientY, at: ev.timeStamp } : null;
  });
  stage.addEventListener("pointercancel", () => { from = null; });
  stage.addEventListener("pointerup", ev => {
    if (!from || ev.timeStamp - from.at > 600) return;
    const x = ev.clientX - from.x, y = ev.clientY - from.y;
    from = null;
    if (Math.abs(x) > 50 && Math.abs(x) > 2 * Math.abs(y)) $(x < 0 ? "#pv-next" : "#pv-prev").click();
  });
});

// One round face per named person (their biggest face in the photo), then the
// faces nobody has named. ``faces``: {id?, name, box?, guess?}. With ``edit``
// (a login that may edit): a computer's guess and an unnamed face open "Who is
// this?", and "Tag someone" puts a person on the photo with a box drawn by hand.
function facesHtml(faces, edit = false) {
  const best = new Map(), unnamed = [];
  for (const f of faces) {
    if (!f.name) { unnamed.push(f); continue; }
    const key = edit && f.guess && f.id != null ? `?${f.id}` : f.name;
    const had = best.get(key);
    const area = f.box ? (f.box[2] - f.box[0]) * (f.box[3] - f.box[1]) : 0;
    if (!had || area > had.area) best.set(key, { ...f, area });
  }
  const boxAttr = f => f.box ? ` data-box="${esc(JSON.stringify(f.box))}"` : "";
  const people = [...best.values()].map(f => edit && f.guess && f.id != null
    ? `<button type="button" class="pv-face guess" data-pv-tag-face="${f.id}" data-guess="${esc(f.name)}"${boxAttr(f)} title="The computer's guess: is this ${esc(f.name)}?">
          <span class="pv-fimg"><b>${initial(f.name)}</b></span><span class="pv-fname">${esc(f.name)} ?</span></button>`
    : `<button type="button" class="pv-face" data-pv-person="${esc(f.name)}"${boxAttr(f)} title="${esc(f.name)}: their photos and videos">
          <span class="pv-fimg"><b>${initial(f.name)}</b></span><span class="pv-fname">${esc(f.name)}${f.guess ? " ?" : ""}</span></button>`).join("");
  if (!edit)
    return people + (unnamed.length ? `<span class="pv-unnamed muted small">${unnamed.length} face${unnamed.length > 1 ? "s" : ""} not named yet</span>` : "");
  const who = unnamed.filter(f => f.id != null).map(f =>
    `<button type="button" class="pv-face who" data-pv-tag-face="${f.id}"${boxAttr(f)} title="Who is this?">
        <span class="pv-fimg"><b>?</b></span><span class="pv-fname">Who?</span></button>`).join("");
  const add = `<button type="button" class="pv-face pv-add" data-pv-tag-add title="Draw a box around someone on the photo and name them">
        <span class="pv-fimg"><b>+</b></span><span class="pv-fname">Tag someone</span></button>`;
  return people + who + add;
}

// ---- tagging people on a photo: name a face that was found, fix a guess, or
// drag a box around someone no face was found for (far away, turned away).
const pvTag = { face: null, box: null, at: null, drawing: false, start: null, el: null, lockHi: null };
const canTag = p => !!(state.user.can_edit && p && !APART_KINDS.includes(p.kind));

function endTag() {
  clipAside(false);
  pvTag.face = null; pvTag.box = null; pvTag.at = null; pvTag.drawing = false; pvTag.start = null;
  if (pvTag.lockHi) { pvTag.lockHi = null; pvInfo.hi = null; drawPhotoBoxes(); }
  if (pvTag.el) { pvTag.el.remove(); pvTag.el = null; }
  $(".pv-stage").classList.remove("drawing");
  if ($("#pv-tagbox")) $("#pv-tagbox").innerHTML = "";
}

function tagForm(question, guess) {
  const names = uniqueNames(state.vocab.names, ((pp.list && pp.list.named) || []).map(x => x.name));
  $("#pv-tagbox").innerHTML = `<form class="pv-tag" id="pv-tag">
        <span class="pv-tag-q">${esc(question)}</span>
        ${guess ? `<button type="button" class="pillbtn small" data-tag-name="${esc(guess)}">Yes, ${esc(guess)}</button>
          <button type="button" class="pillbtn small" data-tag-not>Not ${esc(guess)}</button>
          <span class="muted small">or</span>` : ""}
        <input id="pv-tag-name" list="pv-tag-names" placeholder="${guess ? "Someone else" : "Type a name"}" autocomplete="off" maxlength="80" aria-label="Name">
        <button type="submit" class="pillbtn small">Save</button>
        <button type="button" class="link small" data-tag-cancel>Cancel</button>
        <datalist id="pv-tag-names">${names.map(n => `<option value="${esc(n)}">`).join("")}</datalist>
        <p class="edit-error" id="pv-tag-error" role="alert"></p></form>`;
  $("#pv-tagbox").scrollIntoView({ block: "nearest" });
  if (!guess) $("#pv-tag-name").focus({ preventScroll: true });
}

function startDraw() {
  endTag();
  clipAside(true);  // a video: the box is drawn on its picture, not on the player
  pvTag.drawing = true;
  $(".pv-stage").classList.add("drawing");
  $("#pv-tagbox").innerHTML = `<div class="pv-tag"><span class="pv-tag-q">Drag a box around them on the photo.</span>
      <button type="button" class="link small" data-tag-cancel>Cancel</button></div>`;
  $("#pv-tagbox").scrollIntoView({ block: "nearest" });
}

// Where the picture is inside the image element (object-fit: contain).
function picRect() {
  const img = $("#pv-img"), r = img.getBoundingClientRect();
  if (!img.naturalWidth) return null;
  const k = Math.min(r.width / img.naturalWidth, r.height / img.naturalHeight);
  const w = img.naturalWidth * k, h = img.naturalHeight * k;
  return { left: r.left + (r.width - w) / 2, top: r.top + (r.height - h) / 2, w, h,
    offX: img.offsetLeft + (r.width - w) / 2, offY: img.offsetTop + (r.height - h) / 2 };
}
const clamp01 = v => Math.min(1, Math.max(0, v));

function drawTo(ev) {
  const g = picRect(), a = pvTag.start;
  if (!g || !a) return null;
  const x = clamp01((ev.clientX - g.left) / g.w), y = clamp01((ev.clientY - g.top) / g.h);
  const box = [Math.min(a[0], x), Math.min(a[1], y), Math.max(a[0], x), Math.max(a[1], y)];
  Object.assign(pvTag.el.style, { left: `${g.offX + box[0] * g.w}px`, top: `${g.offY + box[1] * g.h}px`,
    width: `${(box[2] - box[0]) * g.w}px`, height: `${(box[3] - box[1]) * g.h}px` });
  return box;
}

setup.push(() => {
  $(".pv-stage").addEventListener("pointerdown", ev => {
    if (!pvTag.drawing) return;
    const g = picRect();
    if (!g) return;
    ev.preventDefault();
    pvTag.start = [clamp01((ev.clientX - g.left) / g.w), clamp01((ev.clientY - g.top) / g.h)];
    // (On a video: the frame the picture under the box is of. A box is that frame's.)
    const p = ph.view && ph.view.list[ph.view.index];
    pvTag.at = p && p.clip && p.cover_ms != null ? p.cover_ms : null;
    if (!pvTag.el) {
      pvTag.el = document.createElement("div");
      pvTag.el.className = "pv-box drawn";
      $(".pv-stage").appendChild(pvTag.el);
    }
    $(".pv-stage").setPointerCapture(ev.pointerId);
    drawTo(ev);
  });
  $(".pv-stage").addEventListener("pointermove", ev => { if (pvTag.drawing && pvTag.start) drawTo(ev); });
  $(".pv-stage").addEventListener("pointerup", ev => {
    if (!pvTag.drawing || !pvTag.start) return;
    const box = drawTo(ev);
    pvTag.start = null;
    if (!box || box[2] - box[0] < 0.01 || box[3] - box[1] < 0.01) return;  // a click: try again
    pvTag.drawing = false;
    pvTag.box = box;
    $(".pv-stage").classList.remove("drawing");
    tagForm("Who is this?");
  });
});

async function saveTag(name) {
  const v = ph.view, p = v && v.list[v.index];
  if (!p) return;
  const mid = p.mid || p.id;
  const body = pvTag.box ? { box: pvTag.box.map(x => Math.round(x * 10000) / 10000), name } : { face: pvTag.face, name };
  // A box on a video belongs to the frame it was drawn on: the one on screen
  // when the drawing began, wherever the video's picture has moved to since.
  if (pvTag.box && p.clip && pvTag.at != null) body.at = pvTag.at;
  try {
    const out = await api(`/api/photo/${mid}/faces`, { method: "POST", body });
    if (!isCurrentPhoto(mid)) return;
    showTagged(p, out.info);
    if (name && !state.vocab.people.includes(out.info.faces.find(f => f.id === out.face)?.name || name))
      { state.vocab.people.push(name); state.vocab.names = uniqueNames(state.vocab.names, [name]); }
    $("#pv-tagbox").innerHTML = `<div class="pv-tag"><span class="pv-tag-q">Saved.</span>
        <button type="button" class="link small" data-tag-undo="${esc(out.batch)}">Undo</button></div>`;
  } catch (e) {
    const err = $("#pv-tag-error");
    if (err) err.textContent = e.message;
  }
}

// The photo's faces as they are now: the row under it, the panel, the boxes,
// and the names on its grid card.
function showTagged(p, info) {
  const mid = p.mid || p.id;
  pvInfo.cache.set(`${state.user.username}:${mid}`, info);
  const named = [...new Set(info.faces.filter(f => f.name && (state.user.is_admin || !f.guess)).map(f => f.name))];
  // The same photo's library row (the viewer may hold a person page's copy):
  // new names, and a search text built afresh.
  p.people = named; p._hay = null;
  for (const s of state.items) if (s !== p && itemKind(s) === "photo" && s.mid === mid) { s.people = [...named]; s._hay = null; }
  refresh(false);  // the grid behind the viewer follows
  if (pvTag.el) { pvTag.el.remove(); pvTag.el = null; }
  pvTag.box = null; pvTag.at = null; pvTag.face = null; pvTag.lockHi = null; pvInfo.hi = null;
  coverMoved(p, info);
  clipAside(false);  // the tagging is over (saved or undone): a video has Play again
  paintMeta(p);
  renderPhotoInfo(p);
}

setup.push(() => {
  $("#photo-view").addEventListener("click", async ev => {
    const t = ev.target;
    const face = t.closest("[data-pv-tag-face]");
    if (face) {
      endTag();
      clipAside(true);  // (the face's box is on the video's picture)
      pvTag.face = Number(face.dataset.pvTagFace);
      hiFace(face);  // its box stays on the photo while it's named
      pvTag.lockHi = pvInfo.hi;
      const guess = face.dataset.guess;
      tagForm(guess ? `Is this ${guess}?` : "Who is this?", guess);
      return;
    }
    if (t.closest("[data-pv-tag-add]")) return startDraw();
    if (t.closest("[data-tag-cancel]")) return endTag();
    const yes = t.closest("[data-tag-name]");
    if (yes) return saveTag(yes.dataset.tagName);
    if (t.closest("[data-tag-not]")) return saveTag(null);
    const undo = t.closest("[data-tag-undo]");
    if (undo) {
      const v = ph.view, p = v && v.list[v.index];
      if (!p) return;
      const mid = p.mid || p.id;
      try {
        await api("/api/faces/undo", { method: "POST", body: { batch: undo.dataset.tagUndo } });
        // (Details asked for before the undo may still be on their way, with the tag in them:
        // they come first, then the ones that count.)
        const key = `${state.user.username}:${mid}`;
        if (pvPending.has(key)) await pvPending.get(key).catch(() => {});
        pvInfo.cache.delete(key);
        const info = await photoInfo(p);
        if (!isCurrentPhoto(mid)) return;
        showTagged(p, info);
        $("#pv-tagbox").innerHTML = `<div class="pv-tag"><span class="pv-tag-q">Undone.</span></div>`;
      } catch (e) {
        $("#pv-tagbox").innerHTML = `<div class="pv-tag"><span class="edit-error">${esc(e.message)}</span></div>`;
      }
    }
  });
  $("#photo-view").addEventListener("submit", ev => {
    if (ev.target.id !== "pv-tag") return;
    ev.preventDefault();
    const name = $("#pv-tag-name").value.trim();
    if (!name) { $("#pv-tag-error").textContent = "Type a name first."; return; }
    saveTag(name);
  });
});

// ---- Live Photos: the few seconds the iPhone kept around the picture. Press and
// hold the photo (or tap LIVE) to play them, as on the phone; let go and the
// picture is back. The clip comes through its photo, so it follows its sharing.
const pvLive = { mid: null, timer: null, holding: false, play: 0 };

function setLive(p) {
  const vid = $("#pv-live"), btn = $("#pv-live-btn");
  setClip(p);
  stopLive();
  clearTimeout(pvLive.timer); pvLive.holding = false;
  const live = !!(p && p.live && !APART_KINDS.includes(p.kind));
  btn.hidden = !live;
  $(".pv-stage").classList.toggle("has-live", live);
  if (!live) { pvLive.mid = null; vid.removeAttribute("src"); vid.load(); return; }
  pvLive.mid = p.mid || p.id;
  vid.muted = false;
  vid.preload = "metadata";  // asks for it now, so the first press plays at once
  vid.src = `/media/photo/${pvLive.mid}/live`;
  placeLiveBtn();
}

// ---- a video from a phone or camera: its picture with Play on it; the site
// plays its own copy of the video, which is made the first time anyone asks (the
// phone's file is one most browsers can't play), so the first play can take a
// moment and says so.
const pvClip = { mid: null, ask: 0, timer: null, at: 0 };

function setClip(p) {
  const vid = $("#pv-clip"), btn = $("#pv-clip-btn");
  pvClip.ask++; clearTimeout(pvClip.timer);
  vid.pause(); vid.hidden = true; vid.removeAttribute("src"); vid.load();
  const clip = !!(p && p.clip && !APART_KINDS.includes(p.kind));
  pvClip.mid = clip ? (p.mid || p.id) : null;
  btn.hidden = !clip; btn.disabled = false;
  $(".pv-stage").classList.toggle("has-clip", clip);
}

// Naming a face on a video happens on its picture: the frame the faces were found
// on and a drawn box is kept for. So while someone is being tagged the player is
// put away (stopped), and Play too, which would sit on the picture. Play is back
// when the tagging ends, however it ends: cancelled (endTag), saved or undone
// (showTagged), or another photo opened.
function clipAside(on) {
  if (!pvClip.mid) return;
  const vid = $("#pv-clip"), btn = $("#pv-clip-btn");
  if (on) {
    pvClip.ask++; clearTimeout(pvClip.timer);
    vid.pause(); vid.hidden = true;
    btn.hidden = true; btn.disabled = false;
    $("#pv-load").textContent = "";
  } else if (vid.hidden) btn.hidden = false;
}

// What the browser says of itself, for choosing a video's version: "mov" (it
// plays the QuickTime file a phone makes), "hevc", and "big" (a screen wider than
// a phone's, where the 1080p copy shows more than the small one).
function canPlay() {
  const v = document.createElement("video"), yes = t => { try { return !!v.canPlayType(t); } catch (e) { return false; } };
  return playsOf(yes("video/quicktime"), yes('video/mp4; codecs="hvc1.1.6.L123.B0"'), Math.max(screen.width, screen.height));
}

/** Play the open video, from ``at`` seconds on. */
export function playClip(at = 0) {
  const mid = pvClip.mid, ask = ++pvClip.ask;
  pvClip.at = at;
  if (!mid) return;
  const vid = $("#pv-clip"), btn = $("#pv-clip-btn"), say = t => { $("#pv-load").textContent = t; };
  btn.disabled = true;
  const again = () => {
    if (ask !== pvClip.ask) return;
    // (What this browser plays decides the version it is sent: the original as
    // it is where it can, else the copy any browser plays. An original that
    // then would not play is not asked for again.)
    const plays = pvClip.plain === mid ? "" : canPlay().join(",");
    api(`/api/photo/${mid}/clip${plays ? `?plays=${plays}` : ""}`).then(r => {
      if (ask !== pvClip.ask) return;
      if (r.state === "ready") {
        say(""); btn.hidden = true;
        pvClip.version = r.version || "play";
        vid.src = r.src || `/media/photo/${mid}/clip`; vid.hidden = false;
        const go = vid.play();
        if (go && go.catch) go.catch(() => {});  // (the controls are there to press)
        vid.focus();
      } else if (r.state === "making") {
        say("Getting this video ready to play. The first time takes a moment.");
        pvClip.timer = setTimeout(again, 2000);
      } else {
        say("This video can't be played right now."); btn.disabled = false;
      }
    }).catch(() => { if (ask === pvClip.ask) { say("This video can't be played right now."); btn.disabled = false; } });
  };
  again();
}

setup.push(() => {
  $("#pv-clip-btn").addEventListener("click", ev => { ev.stopPropagation(); playClip(); });
  $("#pv-clip").addEventListener("loadedmetadata", () => { if (pvClip.at) $("#pv-clip").currentTime = pvClip.at; });
  $("#pv-clip").addEventListener("error", () => {
    if (!pvClip.mid || !$("#pv-clip").getAttribute("src")) return;
    if (pvClip.version === "original" && pvClip.plain !== pvClip.mid) {
      pvClip.plain = pvClip.mid;  // this browser can't after all: the copy instead
      return playClip(pvClip.at);
    }
    $("#pv-clip").hidden = true; $("#pv-clip-btn").hidden = false; $("#pv-clip-btn").disabled = false;
    $("#pv-load").textContent = "This video can't be played right now.";
  });
});

// LIVE sits on the picture's own corner (object-fit: contain leaves bars around it).
function placeLiveBtn() {
  const btn = $("#pv-live-btn");
  if (btn.hidden) return;
  const g = picRect();
  Object.assign(btn.style, g ? { left: `${g.offX + 10}px`, top: `${g.offY + 10}px` } : { left: "", top: "" });
}

function playLive() {
  const vid = $("#pv-live");
  if (!pvLive.mid || pvTag.drawing) return;
  const ask = ++pvLive.play;  // a later stop or play makes this one stale
  vid.hidden = false;
  vid.muted = false;
  $("#pv-live-btn").classList.add("playing");
  try { vid.currentTime = 0; } catch (e) { /* not loaded yet */ }
  const go = vid.play();
  if (go && go.catch) go.catch(err => {
    // Only a browser refusing sound gets a silent retry; a stop before it started
    // (AbortError) or a newer play leaves it be.
    if (ask !== pvLive.play || !err || err.name !== "NotAllowedError") return;
    vid.muted = true;
    vid.play().catch(() => { if (ask === pvLive.play) stopLive(); });
  });
}

function stopLive() {
  const vid = $("#pv-live");
  pvLive.play++;
  vid.pause(); vid.hidden = true;
  $("#pv-live-btn").classList.remove("playing");
}

setup.push(() => {
  $("#pv-live").addEventListener("ended", stopLive);
  $("#pv-live").addEventListener("error", () => {
    if (!pvLive.mid) return;
    stopLive();
    $("#pv-live-btn").hidden = true;  // no motion after all (file gone, can't be made)
  });
  $("#pv-live-btn").addEventListener("click", ev => {
    ev.stopPropagation();
    if ($("#pv-live").hidden) playLive(); else stopLive();
  });
  $(".pv-stage").addEventListener("pointerdown", ev => {
    if (!pvLive.mid || pvTag.drawing || ev.button !== 0 || ev.target.closest("#pv-live-btn")) return;
    clearTimeout(pvLive.timer);
    pvLive.timer = setTimeout(() => { pvLive.holding = true; playLive(); }, 250);
  });
});
const letGo = () => {
  clearTimeout(pvLive.timer);
  if (pvLive.holding) { pvLive.holding = false; stopLive(); }
};
setup.push(() => {
  for (const name of ["pointerup", "pointercancel", "pointerleave"])
    $(".pv-stage").addEventListener(name, letGo);
  $(".pv-stage").addEventListener("contextmenu", ev => { if (pvLive.mid) ev.preventDefault(); });
});

// Crop each face out of the photo: the thumbnail at once, the big picture when it's in.
function paintFaces(root, p) {
  root.querySelectorAll(".pv-face[data-box]").forEach(b => {
    const box = JSON.parse(b.dataset.box), div = b.querySelector(".pv-fimg");
    const painted = () => { div.classList.add("painted"); };
    cropFace(div, photoUrl(p, "thumb"), box, () => {
      painted();
      cropFace(div, photoUrl(p, "large"), box, painted);
    });
  });
}

// The photo's details (cached per login: another login may see less).
/** Earlier and later, where there is one. A button that was just pressed and
 * has nowhere further to go hands the keys back to the viewer (a disabled
 * button hears none, so Escape and the arrows would stop working). */
function pvSteps(v) {
  for (const [sel, off] of [["#pv-prev", v.index === 0], ["#pv-next", v.index >= v.list.length - 1]]) {
    const b = $(sel);
    if (off && document.activeElement === b) $("#photo-view").focus();
    b.disabled = off;
  }
}

// A request still on its way is shared (the caption and the panel both ask),
// so the server reads the photo's file once; a failed one is forgotten.
export const pvPending = new Map();
// A video's picture is the frame its faces sit on (``cover_ms``), and that can
// move when faces are found elsewhere. The details say which frame their boxes
// are on: when it is not the one this row knew, the row (and the same video's
// library rows) takes the new time, so its picture is asked for by it and the
// viewer shows it. Boxes are then never cut from, or drawn over, another frame.
function coverMoved(p, info) {
  if (!p.clip || info.cover_ms == null || info.cover_ms === p.cover_ms) return;
  const mid = p.mid || p.id;
  p.cover_ms = info.cover_ms;
  for (const s of state.items) if (s !== p && itemKind(s) === "photo" && s.mid === mid) s.cover_ms = info.cover_ms;
  if (isCurrentPhoto(mid)) {
    // Tagging under way (a box being drawn, a face being named) was on the
    // picture that just left: it ends here, and the page says so.
    const busy = pvTag.drawing || pvTag.box || pvTag.face != null;
    if (busy) endTag();
    showBig(photoUrl(p, "thumb"), photoUrl(p, "large"));
    if (busy && $("#pv-tagbox")) $("#pv-tagbox").innerHTML = `<div class="pv-tag"><span class="pv-tag-q" role="status">This video's picture has changed. Start again on the new one.</span></div>`;
  }
  refresh(false);  // the card in the grid behind follows
}

async function photoInfo(p) {
  const mid = p.mid || p.id;
  const key = `${state.user.username}:${mid}`;
  // (A video's details are asked for at each look, not kept: they say which frame
  // its picture is now.)
  const info = p.clip ? null : pvInfo.cache.get(key);
  if (info) return info;
  if (pvPending.has(key)) return pvPending.get(key);
  const ask = api(`/api/photo/${mid}`).then(got => {
    if (pvInfo.cache.size > 300) pvInfo.cache.clear();
    pvInfo.cache.set(key, got);
    coverMoved(p, got);
    return got;
  }).finally(() => pvPending.delete(key));
  pvPending.set(key, ask);
  return ask;
}

// ---- the photo's info panel (the "i" button): what its file says, who is in it
// (with their boxes on the picture) and, for admins, where it was taken.
// Open by default on a wide screen (the details were easy to miss), closed on
// a phone; after that it stays as the person left it.
const pvSaved = localStorage.getItem("pvInfo");
export const pvInfo = { open: pvSaved ? pvSaved === "1" : matchMedia("(min-width: 1100px)").matches,
  cache: new Map(), faces: [], hi: null };

function setInfoOpen(open) {
  const v = ph.view, p = v && v.list[v.index];
  if (!open) endTag();  // tagging lives in Details
  pvInfo.open = open;
  localStorage.setItem("pvInfo", open ? "1" : "0");
  renderPhotoInfo(p);
}

/** The details of the photo on screen, drawn again. */
export function paintInfo() { return renderPhotoInfo(ph.view && ph.view.list[ph.view.index]); }

async function renderPhotoInfo(p) {
  const show = pvInfo.open && p && !APART_KINDS.includes(p.kind);  // photos only
  $("#photo-view").classList.toggle("info-open", !!show);
  $("#pv-info").setAttribute("aria-pressed", String(!!show));
  $("#pv-panel").hidden = !show;
  pvInfo.faces = [];
  drawPhotoBoxes();
  if (!show) return;
  const mid = p.mid || p.id;
  let info;
  if (!pvInfo.cache.has(`${state.user.username}:${mid}`))
    $("#pv-panel").innerHTML = `<p class="muted">Loading details…</p>`;
  try {
    info = await photoInfo(p);
  } catch (e) {
    if (isCurrentPhoto(mid)) $("#pv-panel").innerHTML = `<p class="muted">Details couldn't be loaded.</p>`;
    return;
  }
  if (!isCurrentPhoto(mid) || !pvInfo.open) return;
  const tagbox = $("#pv-tagbox");  // a tagging form in progress outlives the redraw
  $("#pv-panel").innerHTML = photoInfoHtml(info, p);
  if (tagbox && tagbox.childElementCount && $("#pv-tagbox")) $("#pv-tagbox").replaceWith(tagbox);
  paintFaces($("#pv-panel"), p);
  pvInfo.faces = info.faces || [];
  drawPhotoBoxes();
}

// Photo and document ids come from different databases, so a late photo answer
// must also check that a photo (not a document or recipe) is still on screen.
export function isCurrentPhoto(mid) {
  const v = ph.view;
  const p = v && v.list[v.index];
  return !!p && !APART_KINDS.includes(p.kind) && (p.mid || p.id) === mid;
}

// One version of a video in words: "Original · HEVC · 1920 × 1080 · HDR · 35.2 MB".
function versionLine(v) {
  const names = { original: "Original", play: "Copy for any browser", "play-1080": "1080p copy" };
  const codec = { hevc: "HEVC", h264: "H.264" }[v.codec] || (v.codec || "").toUpperCase();
  return [names[v.kind] || v.kind, codec, v.w && v.h ? `${v.w} × ${v.h}` : "", v.hdr ? "HDR" : "", fmtBytes(v.bytes)].filter(Boolean).join(" · ");
}

function fmtBytes(n) {
  if (!n) return "";
  return n >= 1e9 ? `${(n / 1e9).toFixed(1)} GB` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`;
}

// "2026-12-05T12:30:20.250-08:00" (or a row's "2026-12-05 12:30:20+00") as the clock read where it was taken.
function fmtTaken(iso) {
  const m = /^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?/.exec(iso || "");
  if (!m) return null;
  const d = new Date(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +(m[6] || 0));
  const day = writtenDay(iso, { weekday: "long", year: "numeric", month: "long", day: "numeric" });
  const time = d.toLocaleTimeString(undefined, { hour: "numeric", minute: "2-digit" });
  const off = /([+-]\d\d:\d\d)$/.exec(iso);
  return { day, time: off ? `${time} (UTC${off[1]})` : time };
}

function photoInfoHtml(info, p) {
  const out = [];
  const taken = fmtTaken(info.taken) || (info.clip ? fmtTaken(p.taken_at) : null);
  out.push(whenHtml(info, p, taken ? `<p>${esc(taken.day)}</p><p class="muted">${esc(taken.time)}</p>` : ""));
  if (info.gps) {
    const { lat, lon } = info.gps;
    const near = info.place ? (info.place.km > 3 ? `Near ${info.place.name}` : info.place.name) : "";
    const maps = `https://maps.apple.com/?ll=${lat},${lon}&q=${encodeURIComponent(near || "Photo")}`;
    out.push(`<h3>Place</h3>${near ? `<p>${esc(near)}</p>` : ""}
        <p class="muted">${lat.toFixed(5)}, ${lon.toFixed(5)}${info.gps.alt != null ? ` · ${Math.round(info.gps.alt)} m up` : ""}</p>
        <p><a href="${esc(maps)}" target="_blank" rel="noopener">Open in Maps</a></p>`);
  }
  const faces = info.faces || [];
  if (faces.length || canTag(p)) {
    out.push(`<h3>People</h3><div class="pv-people">${facesHtml(faces, canTag(p))}</div>
        ${canTag(p) ? `<div class="pv-tagbox" id="pv-tagbox"></div>` : ""}
        ${faces.some(f => f.guess) ? `<p class="muted">"?" means the computer guessed and nobody has checked.</p>` : ""}`);
  }
  const settings = [info.aperture, info.shutter, info.iso ? `ISO ${info.iso}` : "", info.focal,
    info.flash ? "Flash" : ""].filter(Boolean);
  if (info.camera || info.lens || settings.length) {
    out.push(`<h3>Camera</h3>${info.camera ? `<p>${esc(info.camera)}</p>` : ""}
        ${info.lens ? `<p class="muted">${esc(info.lens)}</p>` : ""}
        ${settings.length ? `<p class="muted">${esc(settings.join(" · "))}</p>` : ""}`);
  }
  if (info.caption && info.caption !== (info.family_caption || ""))
    out.push(`<h3>${info.family_caption ? "Caption in the file" : "Caption"}</h3><p>${esc(info.caption)}</p>`);
  if (info.keywords && info.keywords.length)
    out.push(`<h3>Keywords</h3><div class="chips">${info.keywords.map(k => `<span class="kw">${esc(k)}</span>`).join("")}</div>`);
  if (state.user.can_edit) out.push(`<h3>Albums</h3>${albumHtml(photoKey(p))}`);
  if (state.user.is_admin && !p.owner) out.push(`<h3>Who can see this</h3><div class="pv-vis left">${visControl([photoKey(p)], p.visibility, false)}</div>`);
  if (info.cls) out.push(highlightHtml(info.cls, p));
  const mp = info.w && info.h ? `${info.clip ? "Video · " : `${(info.w * info.h / 1e6).toFixed(1)} MP · `}${info.w} × ${info.h}` : (info.clip ? "Video" : "");
  const file = [mp, fmtBytes(info.bytes)].filter(Boolean).join(" · ");
  out.push(`<h3>File</h3><p>${esc(info.file || "")}</p>${file ? `<p class="muted">${esc(file)}</p>` : ""}
      ${info.library ? `<p class="muted">${esc(info.library)}</p>` : ""}
      ${info.software ? `<p class="muted">${esc(info.software)}</p>` : ""}`);
  if (info.versions && info.versions.length)
    out.push(`<h3>Versions kept</h3>${info.versions.map(v => `<p class="muted" data-pv-version="${esc(v.kind)}">${esc(versionLine(v))}</p>`).join("")}`);
  return out.join("");
}

// Admins: does the grid show this photo or leave it out as clutter, why, a button to change that, and its
// similar shots (the kept one first) to step through.
const CLS_LABEL = { "Essential": "Shown with your photos", "Duplicates": "Left out: a repeat of a similar shot",
  "Screenshots": "Left out: a screenshot", "Documents & receipts": "Left out: a document or receipt",
  "Other": "Left out: a photo of a thing" };
function highlightHtml(c, p) {
  const inHl = c.cat === "Essential";
  const chosen = c.override === true || c.override === false;
  const said = !chosen
    ? (c.auto ? "Sorted by the computer" : "Not sorted yet, so it counts as a highlight")
    : `You chose to ${c.override ? "show" : "leave out"} this one${c.auto && c.auto !== c.cat ? ` (the computer said: ${(CLS_LABEL[c.auto] || c.auto).toLowerCase()})` : ""}`;
  const sim = c.similar || [];
  const mid = p.mid || p.id;
  const thumbs = sim.length ? `<div class="pv-similar">${sim.map((id, i) =>
      `<button type="button" class="pv-sim${id === mid ? " on" : ""}" data-pv-similar="${id}" data-pv-group="${sim.join(",")}" title="${i === 0 ? "The one shown" : "Similar shot"}"><img loading="lazy" src="/media/photo/${id}/thumb" alt="">${i === 0 ? `<i>★</i>` : ""}</button>`).join("")}</div>` : "";
  return `<h3>In the library</h3><p>${esc(CLS_LABEL[c.cat] || c.cat)}</p>
      <p class="muted small">${esc(said)}${c.why && !chosen ? ` · ${esc(c.why)}` : ""}</p>
      <p><button type="button" class="pillbtn small" data-pv-hl="${inHl ? "0" : "1"}">${inHl ? "Leave this one out" : "Show this one"}</button>
      ${chosen ? `<button type="button" class="link small" data-pv-hl="auto">Let the computer decide</button>` : ""}</p>
      ${sim.length ? `<p class="muted small">${sim.length} similar shots · ★ is the one shown</p>${thumbs}` : ""}
      <p class="edit-error" id="pv-hl-error" role="alert"></p>`;
}

async function setHighlight(p, value) {
  const mid = p.mid || p.id;
  try {
    const d = await api("/api/photo-class", { method: "POST", body: { ids: [mid], highlight: value } });
    const c = d.classes[String(mid)];
    for (const s of state.items) if (itemKind(s) === "photo" && s.mid === mid) s.cls = c.cat;
    p.cls = c.cat;
    for (const [k, info] of pvInfo.cache) if (k.endsWith(`:${mid}`)) info.cls = c;
    refresh(false);  // the grid behind the viewer follows
    renderPhotoInfo(p);
  } catch (e) { const el = $("#pv-hl-error"); if (el) el.textContent = e.message; }
}

// Boxes over the picture where it is drawn (object-fit: contain leaves bars).
function drawPhotoBoxes() {
  const img = $("#pv-img"), layer = $("#pv-boxes");
  // No boxes while browsing: only the face being pointed at (or named) gets one.
  const faces = pvInfo.hi ? [pvInfo.hi] : [];
  layer.hidden = !faces.length || !img.naturalWidth;
  if (layer.hidden) { layer.innerHTML = ""; return; }
  const W = img.clientWidth, H = img.clientHeight;
  const k = Math.min(W / img.naturalWidth, H / img.naturalHeight);
  const w = img.naturalWidth * k, h = img.naturalHeight * k;
  const x0 = (W - w) / 2, y0 = (H - h) / 2;
  layer.innerHTML = "";
  for (const f of faces) {  // positions set through the DOM: the CSP allows no style=""
    if (!f.box) continue;  // (on another frame of a video than its picture)
    const [x1, y1, x2, y2] = f.box;
    const box = document.createElement("div");
    box.className = ["pv-box", f.name ? "" : "unnamed", f.guess ? "guess" : ""].join(" ").trim();
    Object.assign(box.style, { left: `${x0 + x1 * w}px`, top: `${y0 + y1 * h}px`,
      width: `${(x2 - x1) * w}px`, height: `${(y2 - y1) * h}px` });
    const label = document.createElement("span");
    label.textContent = f.name_shown ? f.name : f.name ? f.name + (f.guess ? " ?" : "") : "Who?";
    box.appendChild(label);
    layer.appendChild(box);
  }
}
// Point at a face under the photo (or in Details) to see where it is on the photo.
function hiFace(b) {
  if (!b && pvTag.lockHi) { pvInfo.hi = pvTag.lockHi; drawPhotoBoxes(); return; }  // the face being named
  pvInfo.hi = b && b.dataset.box ? { box: JSON.parse(b.dataset.box), name: b.querySelector(".pv-fname").textContent,
    guess: false, name_shown: true } : null;
  drawPhotoBoxes();
}
setup.push(() => {
  $("#photo-view").addEventListener("pointerover", ev => {
    const b = ev.target.closest(".pv-face[data-box]");
    if (b && pvInfo.hi?.el !== b) { hiFace(b); if (pvInfo.hi) pvInfo.hi.el = b; }
  });
  $("#photo-view").addEventListener("pointerout", ev => {
    const b = ev.target.closest(".pv-face[data-box]");
    if (b && !b.contains(ev.relatedTarget)) hiFace(null);
  });
  $("#photo-view").addEventListener("focusin", ev => { const b = ev.target.closest(".pv-face[data-box]"); if (b) hiFace(b); });
  $("#photo-view").addEventListener("focusout", ev => { if (ev.target.closest(".pv-face[data-box]")) hiFace(null); });
  $("#pv-img").addEventListener("load", () => { drawPhotoBoxes(); placeLiveBtn(); });
  if (typeof ResizeObserver !== "undefined")  // Details opening or closing resizes the photo
    new ResizeObserver(() => { if (ph.view) placeLiveBtn(); }).observe($("#pv-img"));
  window.addEventListener("resize", () => { if (ph.view) { drawPhotoBoxes(); placeLiveBtn(); } });
  $("#pv-info").addEventListener("click", () => setInfoOpen(!pvInfo.open));
  $("#pv-panel").addEventListener("click", ev => {
    const b = ev.target.closest("[data-pv-person]");
    if (b) { closePhotoView(); openPeople({ name: b.dataset.pvPerson }); return; }
    const v = ph.view, p = v && v.list[v.index];
    const hl = ev.target.closest("[data-pv-hl]");
    if (hl && p) { setHighlight(p, hl.dataset.pvHl === "auto" ? null : hl.dataset.pvHl === "1"); return; }
    const sim = ev.target.closest("[data-pv-similar]");
    if (sim && p) {
      // Step through the group: every shot of it, even the ones left out.
      const ids = sim.dataset.pvGroup.split(",").map(Number), want = +sim.dataset.pvSimilar;
      const byMid = new Map(state.items.filter(s => itemKind(s) === "photo").map(s => [s.mid, s]));
      const list = ids.map(id => byMid.get(id)).filter(Boolean);
      const i = list.findIndex(s => s.mid === want);
      if (i >= 0) openPhotoView(list, i);
    }
  });
});

// A recipe, to cook from: who it came from, its pictures (card scans, the
// dish), ingredients, steps and notes, read from the recipe's own file.
const recipeCache = new Map();
function stepTexts(list) {
  const out = [];
  for (const st of list || []) {
    if (st["@type"] === "HowToSection") {
      out.push({ head: st.name || "" });
      for (const x of st.itemListElement || []) out.push({ text: x.text || x.name || "" });
    } else out.push({ text: typeof st === "string" ? st : (st.text || st.name || "") });
  }
  return out;
}
const isoMins = t => {
  const m = /^P(?:\d+D)?T?(?:(\d+)H)?(?:(\d+)M)?/i.exec(t || "");
  if (!m || !(m[1] || m[2])) return "";
  return [m[1] ? `${+m[1]} hr` : "", m[2] ? `${+m[2]} min` : ""].filter(Boolean).join(" ");
};
async function renderRecipeView(v, d) {
  $("#pv-info").hidden = true;  // no photo details for a recipe
  setLive(null);
  renderPhotoInfo(null);
  const img = $("#pv-img");
  img.removeAttribute("src"); img.dataset.want = ""; $("#pv-load").textContent = "";
  const admin = state.user.is_admin;
  // Reused briefly (stepping back and forth); the files can change underneath.
  const hit = recipeCache.get(d.mid);
  let r = hit && Date.now() - hit.at < 30000 ? hit.r : null;
  if (!r) {
    $("#pv-cap").innerHTML = `<b class="pv-title">${esc(d.title)}</b> <span class="muted">Loading…</span>`;
    try { r = await api(`/api/recipes/${encodeURIComponent(d.mid)}`); recipeCache.set(d.mid, { r, at: Date.now() }); }
    catch (e) { $("#pv-cap").innerHTML = `<b class="pv-title">${esc(d.title)}</b> <span class="muted">${esc(e.message)}</span>`; return; }
    if (!ph.view || ph.view.list[ph.view.index] !== d) return;  // moved on meanwhile
  }
  const list = x => (Array.isArray(x) ? x : x ? [x] : []);
  const names = a => list(a).map(x => (typeof x === "string" ? x : x.name)).filter(Boolean);
  // The recipe's own pictures, in order; shown as JPEGs the server makes (a
  // PDF or TIFF scan included), each linking to the original.
  const pics = list(r.image).filter(u => u.startsWith("/media/recipe/"));
  const facts = [
    ...d.people.map(n => `<button type="button" class="chip small" data-pv-person="${esc(n)}">From ${esc(n)}</button>`),
    ...(d.people.length ? [] : names(r.author).map(n => `<span>From ${esc(n)}</span>`)),
    ...names(r.recipeYield).slice(0, 1).map(y => `<span>Serves ${esc(y)}</span>`),
    ...[["prepTime", "Prep"], ["cookTime", "Cook"], ["totalTime", "Total"]]
      .filter(([k]) => isoMins(r[k])).map(([k, l]) => `<span>${l} ${esc(isoMins(r[k]))}</span>`),
  ].join(" · ");
  let n = 0;
  const steps = stepTexts(r.recipeInstructions).map(x => x.head !== undefined
    ? `<li class="rc-head">${esc(x.head)}</li>` : `<li><b>${++n}.</b> ${esc(x.text)}</li>`).join("");
  const notes = list(r.comment).map(c => (typeof c === "string" ? c : c.text || "")).filter(Boolean);
  let source = "";
  try { if (r.url) source = `<a href="${esc(new URL(r.url).href)}" target="_blank" rel="noopener noreferrer">${esc(new URL(r.url).hostname)}</a>`; } catch (e) { /* not a web address */ }
  $("#pv-cap").innerHTML = `<article class="recipe-sheet">${whoHtml(d)}
      <h2>${esc(r.name || d.title)}</h2>
      ${facts ? `<p class="rc-facts">${facts}</p>` : ""}
      <p class="rc-collect">${collectHtml(keyOf(d))}</p>
      ${r.description ? `<p class="rc-desc">${esc(r.description)}</p>` : ""}
      ${pics.length ? `<div class="rc-pics">${pics.map((u, i) => `<a href="${esc(u)}" target="_blank" rel="noopener" title="Open the original"><img loading="lazy" src="${recipeUrl(d, "large")}/${i}" alt=""></a>`).join("")}</div>` : ""}
      <div class="rc-cols">
        <section><h3>Ingredients</h3><ul class="rc-ing">${list(r.recipeIngredient).map(i => `<li>${esc(i)}</li>`).join("") || "<li class=muted>None written down yet</li>"}</ul></section>
        <section><h3>Steps</h3><ol class="rc-steps">${steps || "<li class=muted>None written down yet</li>"}</ol></section>
      </div>
      ${notes.length ? `<section><h3>Notes</h3>${notes.map(t => `<p class="rc-notes">${esc(t)}</p>`).join("")}</section>` : ""}
      ${source ? `<p class="muted small">Saved from ${source}</p>` : ""}
      ${admin && !d.owner ? `<div class="pv-vis"><span class="lbl">Who can see this</span>${visControl([d.key], d.visibility, false)}</div>` : ""}
      <p class="muted small">${v.index + 1} of ${v.list.length}</p></article>`;
  pvSteps(v);
}

export function closePhotoView() {
  const was = ph.view && ph.view.list[ph.view.index], id = was && CSS.escape(String(was.id));
  if (was && $("#photo-view").classList.contains("photo-mode"))
    shrinkTo($("#pv-img"), `[data-open-item="${id}"],[data-home-item="${id}"],[data-around][data-id="${id}"]`);
  setLive(null);
  $("#photo-view").hidden = true; $("#pv-img").removeAttribute("src");
  $("#photo-view").classList.remove("recipe-mode", "doc-mode", "photo-mode");
  $("#doc-page").hidden = true; leaveDocument();
  $("#pv-img").dataset.want = ""; $("#pv-load").textContent = ""; ph.view = null;
  $("#pv-boxes").innerHTML = ""; $("#pv-boxes").hidden = true;
  endTag();
  syncAddress();
}
setup.push(() => {
  $("#pv-close").addEventListener("click", closePhotoView);
  $("#pv-prev").addEventListener("click", () => { if (ph.view && ph.view.index > 0) { ph.view.index--; renderPhotoView(); syncAddress(); } });
  $("#pv-next").addEventListener("click", () => { if (ph.view && ph.view.index < ph.view.list.length - 1) { ph.view.index++; renderPhotoView(); syncAddress(); } });
  $("#photo-view").addEventListener("keydown", ev => {
    if (ev.target.closest("input, textarea, select")) return;  // typing in Edit details
    // (In a playing video the arrow keys and Space are the player's own.)
    if (ev.target.closest("video") && ev.key !== "Escape") return;
    if (ev.key === "Escape") closePhotoView();
    if (ev.key === "ArrowLeft") $("#pv-prev").click();
    if (ev.key === "ArrowRight") $("#pv-next").click();
    if ((ev.key === "i" || ev.key === "I") && !$("#pv-info").hidden) setInfoOpen(!pvInfo.open);
    if ((ev.key === "l" || ev.key === "L") && pvLive.mid) $("#pv-live-btn").click();
  });
  $("#pv-cap").addEventListener("click", ev => {
    const b = ev.target.closest("[data-pv-person]");
    if (b) { closePhotoView(); openPeople({ name: b.dataset.pvPerson }); }
  });
});

// Someone with no face on the videos: their largest face on their photos.
export function photoFace(d) {
  const key = norm(d.name);
  let best = null, area = 0;
  for (const p of d.photos || []) for (const f of p.faces || []) {
    if (!f.name || norm(f.name) !== key || !f.box) continue;
    const a = (f.box[2] - f.box[0]) * (f.box[3] - f.box[1]);
    if (a > area) { area = a; best = { photo: p.mid || p.id, box: f.box, size: "large" }; }
  }
  return best;
}

// A person's videos and photos on their page (only the ones this login may see), as
// the chapters of their life: a few pictures of each, and the rest one tap away in
// the library. Their documents and recipes wait closed at the end.
export function personChaptersHtml(d, vids, first) {
  const photos = d.photos || [], docs = d.items || [], recipes = d.recipes || [], shots = d.shots || {};
  // (Without the repeats and screenshots the library leaves out, so "See all" shows as many.)
  const left = new Set(state.items.filter(x => !photoShown(x, state.hideCls)).map(x => x.mid));
  const rows = vids.map(s => ({ s, year: s.year, key: s.date || "9999", people: scenePeople(s), score: videoScore(s, first, shots[s.id]), r: 4 / 3 }))
    .concat(photos.map((p, i) => ({ p, i, year: +String(p.taken_at || "").slice(0, 4) || null, key: String(p.taken_at || "9999").slice(0, 10),
      people: p.people, score: photoScore(p, d.name), r: ratioOf(p) })).filter(r => !left.has(r.p.mid || r.p.id)))
    .sort((a, b) => (a.key < b.key ? -1 : a.key > b.key ? 1 : 0));
  // (A video's picture is where they show best in it, not its cover, which may be of anyone.)
  const shotUrl = s => {
    const shot = shots[s.id], still = !shot ? null : shot.still != null ? shot.still : stillNear(s.frames, shot.ms);
    return !shot ? thumbUrl(s) : still != null ? `/media/frame/${enc(s.id)}/${still}` : `/media/vframe/${enc(s.id)}/${shot.ms}`;
  };
  const born = d.info && d.info.kind !== "pet" ? +String(d.info.born || "").slice(0, 4) || null : null;
  const wide = $("#people-body").clientWidth, n = Math.max(3, Math.min(7, Math.round((wide - (wide > 640 ? 170 : 0)) / 200)));
  const tile = r => {
    const words = r.s ? [r.s.title, r.s.date_label] : [r.p.caption || r.p.title, photoDate(r.p)], label = esc(words.filter(Boolean).join(", "));
    return `<button type="button" class="pch-pic" data-r="${Math.round(r.r * 1000) / 1000}" title="${label}" aria-label="${label}" ${r.s ? `data-p-go="${esc(r.s.id)}" data-t="0"` : `data-p-photo="${r.i}"`}>
        <img loading="lazy" decoding="async" src="${r.s ? shotUrl(r.s) : photoUrl(r.p)}" alt="" data-drop-broken>${r.s ? `<i>▶ ${fmtDur(r.s.duration)}</i>` : r.p.clip ? `<i>▶ Video</i>` : ""}</button>`;
  };
  const count = list => {
    const v = list.filter(r => r.s || r.p.clip).length, p = list.length - v;
    return [v && plural(v, "video"), p && plural(p, "photo")].filter(Boolean).join(", ");
  };
  const chapters = chaptersOf(rows, born).map(c => {
    const span = c.from ? c.from === c.to ? String(c.from) : `${c.from} – ${c.to}` : "";
    return `<section class="pch"><div class="pch-h"><h3>${esc(c.title)}</h3>${span && span !== c.title ? `<span class="muted small">${span}</span>` : ""}</div>
      <div><div class="pch-row">${picksOf(c.rows, n, r => r.score).map(tile).join("")}</div>
        ${c.rows.length <= n ? "" : c.from ? `<button type="button" class="link small" data-p-years="${c.from}..${c.to}">See all: ${count(c.rows)}</button>` : `<span class="muted small">${count(c.rows)}</span>`}</div></section>`;
  }).join("");
  const withThem = companyOf(rows, d.name).map(([name, times]) =>
    `<button type="button" class="pillbtn" data-p-with="${esc(name)}">${esc(shortName(name))} <small class="muted">${times.toLocaleString()}</small></button>`).join("");
  const page = (attr, pic, title, when) => `<button type="button" class="pvid ph-mini doc-mini" ${attr}>${pic
    ? `<img loading="lazy" src="${pic}" alt="" data-drop-broken>` : `<span class="recipe-blank">${esc(title)}</span>`}<span>${esc(title)}${when ? `<em>${esc(when)}</em>` : ""}</span></button>`;
  // (Hundreds of articles would bury the rest here: the stack they stand in is one tap away.)
  const wrote = stacksWith(docs.filter(p => p.article)), apart = new Set(wrote.flatMap(g => g.docs.map(x => x.key)));
  const again = secondScans(state.items), papersOf = docs.filter(p => !(p.article && apart.has(p.key)) && !again.has(p.id));
  const pages = papersOf.map(p => page(`data-p-doc="${docs.indexOf(p)}"`, `/media/item/${p.mid}/thumb`, p.title, p.date_label))
    .concat(recipes.map((p, i) => page(`data-p-recipe="${i}"`, p.pictures ? recipeUrl(p, "thumb") : "", p.title, "")));
  const papers = [papersOf.length && plural(papersOf.length, "document"), recipes.length && plural(recipes.length, "recipe")].filter(Boolean).join(", ");
  return { company: withThem ? `<div class="pwith"><span class="muted">With</span>${withThem}</div>` : "",
    html: `${wrote.length ? `<div class="wr-doors">${wrote.map(g => stackDoor(g)).join("")}</div>` : ""}${chapters ? `<div class="pchapters">${chapters}</div>` : ""}
      ${pages.length ? `<details class="pfacesbox" data-keep="papers"${rows.length ? "" : " open"}>
        <summary><span class="ph3-inline">${recipes.length ? papersOf.length ? "Documents and recipes" : "Recipes" : "Documents and family records"}</span> <span class="muted small">${papers}</span></summary>
        <div class="pvids">${pages.join("")}</div></details>` : ""}` };
}

setup.push(() => {
  $("#people-body").addEventListener("click", ev => {
    const t = ev.target.closest("[data-p-photo], [data-p-doc], [data-p-recipe]");
    if (!t || !pp.data) return;
    if (t.dataset.pDoc !== undefined) return openPhotoView(pp.data.items, +t.dataset.pDoc);
    if (t.dataset.pRecipe !== undefined) return openPhotoView(pp.data.recipes, +t.dataset.pRecipe);
    if (pp.data.photos) openPhotoView(pp.data.photos, +t.dataset.pPhoto);
  });
});
