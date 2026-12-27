// documents.js: a document open to read (`rd`): its pages beside their words, what is known about it, its details.
// One of the page's files (browser modules, no build step): main.js loads them all.
//
// It is the viewer (photos.js, `ph`) with a page of its own, under the search and beside
// the menu like a section. How the words are split up: reading.js.

import { itemRow, keyOf } from "./search.js";
import { $, esc, state } from "./core.js";
import { api } from "./session.js";
import { fileWord, noPicture, refresh, setScenes } from "./library.js";
import { openPeople, plural, pp } from "./people.js";
import { collectHtml, stackDoor, stackShown, stacksWith } from "./albums.js";
import { isMine } from "./owners.js";
import { whoHtml } from "./mine.js";
import { notesOf, pagesOf, rowsOf, wordsOf } from "./reading.js";
import { articleText, seriesOf } from "./articles.js";
import { laterThan, scansOf } from "./stacks.js";
import { closePhotoView, openPhotoView, ph, repaintPhoto, visControl } from "./photos.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ``doc``: the one drawn, ``read``: what was made of its files. How it is shown stays from
// one document to the next: ``lang`` (the label of a language), ``words`` (without the
// pages) and, on a phone, ``pages`` (the pages in place of the words). ``warned``: the articles
// shown after what is said before them.
const rd = { doc: null, read: null, lang: "", words: false, pages: false, files: new Map(), warned: new Set() };

/** Whether a document is open to read (it leaves the menu and the search in reach). */
export const docOpen = () => !$("#photo-view").hidden && $("#photo-view").classList.contains("doc-mode");

// The words and the number of pages of one file (kept per login: another may see less).
function fileOf(d, f) {
  const typed = f.mime === "application/pdf" || /^text\//.test(f.mime || "");
  if (!typed) return Promise.resolve({ text: "", pages: /^image\//.test(f.mime || "") ? 1 : 0 });
  const key = `${state.user.username}:${d.mid}:${f.n}`;
  if (!rd.files.has(key)) rd.files.set(key, api(`/api/items/${d.mid}/text/${f.n}`));
  return rd.files.get(key).catch(() => {  // (asked again the next time)
    rd.files.delete(key);
    return { text: "", pages: f.mime === "application/pdf" ? 1 : 0 };
  });
}

/** Draw the document ``d``, the ``v.index``-th of the list being looked through. */
export function renderDocument(v, d) {
  const again = rd.doc && rd.doc.id === d.id;  // (edited, or somebody else sees it now)
  const files = x => JSON.stringify(x.files || []), same = again && files(rd.doc) === files(d);
  rd.doc = d;
  document.body.classList.add("in-doc");
  if (same && rd.read) return draw();
  // (A file added to it meanwhile: what is there stays until the rest is read.)
  if (!again) rd.read = null;
  if ($("#doc-page").contains(document.activeElement)) $("#photo-view").focus();  // (its button is about to go)
  draw();
  if (!again) $("#photo-view").scrollTop = 0;
  Promise.all((d.files || []).map(f => fileOf(d, f))).then(files => {
    if (rd.doc !== d || !docOpen()) return;
    rd.read = readingOf(d, files);
    draw();
  });
}
/** The viewer shows something else, or closed. */
export function leaveDocument() {
  rd.doc = rd.read = null;
  $("#doc-page").innerHTML = "";
  document.body.classList.remove("in-doc");
}

function readingOf(d, files) {
  const story = d.article ? files.findIndex((f, i) => /^text\//.test(d.files[i].mime) && f.text.trim()) : -1;
  if (story >= 0) {
    // An article: its words are the text file; a file without words is a scan of the page it was on.
    const { story: text, captions } = articleText(files[story].text), scan = [];
    files.forEach((f, i) => { if (!f.text.trim()) for (let p = 1; p <= f.pages; p++) scan.push([d.files[i].n, p]); });
    return { scan, words: { summary: "", parts: [{ label: "Words", pages: pagesOf(text) }], notes: [] }, own: [], captions };
  }
  const typed = files.map(f => wordsOf(f.text)), all = typed.filter(Boolean), scan = [];
  // (Of two typed files, the one that says which page is which.)
  const words = all.sort((a, b) => b.parts[0].pages.length - a.parts[0].pages.length)[0] || null;
  // (Typed words are read as words, not as pictures of words, unless that is all there is.)
  const only = !files.some((f, i) => f.pages && !typed[i]);
  files.forEach((f, i) => { if (only || !typed[i]) for (let p = 1; p <= f.pages; p++) scan.push([d.files[i].n, p]); });
  const own = words ? "" : files.map(f => f.text).filter(Boolean).join("\n\n");
  return { scan, words, own: own.split("\n").map(x => x.trim()).filter(Boolean) };
}

const picture = (d, [n, p], i, count) => `<button type="button" class="rd-page" data-rd-look="${i}" aria-label="Page ${i + 1} of ${count}, larger"><img loading="${i ? "lazy" : "eager"}" decoding="async" src="/media/item/${d.mid}/page/${n}/${p}" alt="Page ${i + 1}"></button>
      <p class="rd-under">${count > 1 ? `Page ${i + 1} of ${count}. ` : ""}Tap to look closer.</p>`;
const para = p => `<p${/^\[[^\]]*\]/.test(p) && p.length < 240 ? ` class="rd-aside"` : ""}>${esc(p)}</p>`;
const seg = (label, cls, list) => `<div class="rd-seg ${cls}" role="group" aria-label="${label}">${list.map(([attr, on, text]) =>
  `<button type="button" ${attr} aria-pressed="${on}">${esc(text)}</button>`).join("")}</div>`;

function draw() {
  const d = rd.doc, v = ph.view, read = rd.read, art = d.article, el = $("#doc-page"), count = read ? read.scan.length : 0;
  const said = notesOf(d.notes), parts = read && read.words ? read.words.parts : [];
  const part = parts.find(p => p.label === rd.lang) || parts[0];
  // Without a typed translation: the document's own words, when its files have any.
  const pages = part ? part.pages : read && read.own.length ? [{ page: null, paras: read.own }] : null;
  const both = !!part && count > 0, either = !part && !!pages && count > 0;
  const words = !!pages && (!count || rd.words), hand = /handwritten/i.test(d.notes || "") ? "handwriting" : "pages";
  // (A note that has no "Summary:" says what it is in its first lines, when they are few.)
  const short = !said.summary && said.rest && said.rest.length <= 400;
  const lead = said.summary || (read && read.words && read.words.summary) || (short ? said.rest : "");
  const step = (by, off, text, name) => `<button type="button" class="pillbtn" data-rd-step="${by}"${off ? " disabled" : ""} aria-label="${name}">${text}</button>`;
  const language = cls => seg("Language", cls, parts.map(p => [`data-rd-lang="${esc(p.label)}"`, p === part, p.label]));
  const plain = noPicture(d) && !(read && pages) && d.files[0];
  // (Pages are numbered as they are read: a folded sheet is often scanned out of order.)
  const laid = rowsOf(count, both ? pages : null), order = laid.flatMap(r => r.scan), nth = p => (order.includes(p) ? order.indexOf(p) + 1 : p);
  const gate = art && art.warning && !rd.warned.has(d.id);
  const rows = !read ? "" : words
    ? `<div class="rd-only">${pages.map(p => p.paras.map(para).join("")).join("")}</div>`
    : laid.map(r => `<section class="rd-row">
        ${r.scan.length ? `<div class="rd-scan">${r.scan.map(p => picture(d, read.scan[p - 1], nth(p) - 1, count)).join("")}</div>` : ""}
        ${both ? `<div class="rd-words">${r.page ? `<h3>Page ${nth(r.page)}</h3>` : ""}${r.paras.map(para).join("") || `<p class="muted">Nothing typed for this page.</p>`}</div>` : ""}</section>`).join("");
  const notes = read && read.words ? read.words.notes : [];
  const extra = short || (art && art.summary) ? "" : said.rest;  // (an article says it above its words)
  el.className = `doc-page${both && !words ? " both" : ""}${both && rd.pages ? " show-pages" : ""}`;
  el.innerHTML = `<div class="rd-top"><button type="button" class="link" data-rd-close>‹ Back</button><span class="grow"></span>
      <span class="muted small rd-pos">${v.index + 1} of ${v.list.length}</span>${step(-1, v.index === 0, "‹", "The document before")}${step(1, v.index >= v.list.length - 1, "›", "The next document")}</div>
    ${art ? articleHead(d, art) : `<h2 id="doc-title">${esc(d.title)}</h2>
    <p class="muted rd-when">${esc([d.date_label, d.place, count > 1 ? plural(count, "page") : ""].filter(Boolean).join(" · "))}</p>
    ${lead ? `<p class="rd-lead">${esc(lead)}</p>` : ""}`}
    <div class="rd-acts">${collectHtml(keyOf(d))}${whoHtml(d)}</div>
    ${both && !gate ? `<div class="rd-switch">${parts.length > 1 ? language("rd-wide") : ""}
        ${seg("Show", "rd-wide", [[`data-rd-words=""`, !words, `Beside the ${hand}`], [`data-rd-words="1"`, words, "Just the words"]])}
        ${seg("Show", "rd-narrow", [...parts.map(p => [`data-rd-lang="${esc(p.label)}"`, p === part && !rd.pages, parts.length > 1 ? p.label : "Words"]), [`data-rd-pages`, rd.pages, hand[0].toUpperCase() + hand.slice(1)]])}</div>` : ""}
    ${either && !gate ? `<div class="rd-switch">${seg("Show", "", [[`data-rd-words=""`, !words, "Pages"], [`data-rd-words="1"`, words, "Just the words"]])}</div>` : ""}
    ${!both && parts.length > 1 ? `<div class="rd-switch">${language("")}</div>` : ""}
    ${gate ? `<div class="rd-warn"><p>${esc(art.warning)}</p><button type="button" class="pillbtn" data-rd-warned>Show the story</button></div>` : `<div class="rd-body">${read ? rows : `<p class="muted">Opening…</p>`}
      ${plain ? `<a class="doc-open" href="/media/item/${d.mid}/file/${plain.n}" target="_blank" rel="noopener"><span>${esc(fileWord(plain.name))}</span><b>Open the document</b></a>` : ""}</div>
    ${read && read.captions && read.captions.length ? `<section class="rd-captions"><h3>Pictures in the paper</h3><ul>${read.captions.map(c => `<li>${note(c)}</li>`).join("")}</ul></section>` : ""}`}
    ${art ? articleFoot(d, art) : ""}${stackFoot(d, v)}
    ${notes.length || said.people.length || d.people.length || extra ? `<div class="rd-foot">
      ${notes.length ? `<section><h3>Good to know</h3><ul>${notes.map(n => `<li>${note(n)}</li>`).join("")}</ul></section>` : ""}
      ${extra ? `<section><h3>Notes</h3><p class="rd-notes">${esc(extra)}</p></section>` : ""}
      ${said.people.length || d.people.length ? `<section><h3>People</h3>${d.people.length ? `<div class="chips">${d.people.map(n => `<button type="button" class="chip small" data-rd-person="${esc(n)}">${esc(n)}</button>`).join("")}</div>` : ""}
        ${said.people.length ? `<dl class="rd-people">${said.people.map(p => `<dt>${esc(p.name)}</dt>${p.who ? `<dd>${esc(p.who)}</dd>` : ""}`).join("")}</dl>` : ""}</section>` : ""}</div>` : ""}
    ${aboutHtml(d, said.facts)}`;
}
// "Harbor Town: a small port" with its first words, when they are few, to find it by.
const note = n => { const m = /^([^:.]{2,60}): (.+)$/s.exec(n); return m ? `<b>${esc(m[1])}:</b> ${esc(m[2])}` : esc(n); };

// An article as the paper had it: where it stood, the headline, the line under it, who wrote it.
function articleHead(d, art) {
  const parts = seriesOf(state.items, art.series), of = art.series && [art.part && parts.length > 1 ? `Part ${art.part} of ${parts.length} of` : "From", `“${art.series}”`].join(" ");
  const says = [art.summary, of && `${of}${art.award ? `, ${art.award}` : ""}.`].filter(Boolean);
  return `<div class="rd-article"><p class="rd-paper">${esc([art.paper, d.date_label, art.page && `Page ${art.page}`].filter(Boolean).join(" · "))}</p>
      <h2 id="doc-title">${esc(d.title)}</h2>
      ${art.deck ? `<p class="rd-deck">${esc(art.deck)}</p>` : ""}
      ${art.author ? `<p class="rd-by">By ${esc(art.author)}</p>` : ""}
      ${says.length || art.links ? `<div class="rd-says">${says.map(x => `<p>${esc(x)}</p>`).join("")}${(art.links || []).map(l =>
        `<p><a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.label)}</a></p>`).join("")}</div>` : ""}</div>`;
}
// After it: the next of its series.
function articleFoot(d, art) {
  const parts = seriesOf(state.items, art.series), next = parts[parts.findIndex(x => x.id === d.id) + 1];
  return next ? `<div class="rd-next"><button type="button" class="wr-door" data-rd-part="${esc(next.id)}"><span><small>Next in the series</small><b>${esc(next.title)}</b>${next.article.author ? `<small>By ${esc(next.article.author)}</small>` : ""}</span><span aria-hidden="true">›</span></button></div>` : "";
}

// After a document of a stack: the next of its letters, when it was opened from there, or
// the stack it stands in. And its other scan, when it was scanned twice.
function stackFoot(d, v) {
  const here = stackShown(), next = here && here.kind === "letters" && here.docs.some(x => x.id === d.id) && v.list[v.index + 1];
  const doors = stacksWith([d]).filter(s => !here || s.title !== here.title).map(s => stackDoor(s, "It belongs with"));
  if (next) doors.unshift(`<button type="button" class="wr-door" data-rd-step="1"><span><small>${esc(["The next letter", laterThan(d, next)].filter(Boolean).join(", "))}</small><b>${esc(next.title)}</b></span><span aria-hidden="true">›</span></button>`);
  for (const x of scansOf(state.items, d)) doors.push(`<button type="button" class="wr-door" data-rd-scan="${esc(x.id)}"><span><small>Scanned twice</small><b>See the other scan</b></span><span aria-hidden="true">›</span></button>`);
  return doors.length ? `<div class="rd-next">${doors.join("")}</div>` : "";
}

function aboutHtml(d, facts) {
  const admin = state.user.is_admin, files = d.files || [];
  const rows = [...facts, ...(d.source ? [["Where it came from", d.source]] : [])];
  return `<details class="rd-about"><summary>About this document</summary>
      ${files.length ? `<p class="rd-files">${files.map(f => `<a class="pillbtn" href="/media/item/${d.mid}/file/${f.n}" target="_blank" rel="noopener">${files.length > 1 ? esc(f.name) : "Open the file"}</a>`).join("")}</p>` : ""}
      ${rows.length ? `<dl class="rd-facts">${rows.map(([k, x]) => `<dt>${esc(k)}</dt><dd>${esc(x)}</dd>`).join("")}</dl>` : ""}
      ${admin && !d.owner ? `<h3>Who can see this</h3><div class="pv-vis left">${visControl([d.key], d.visibility, false)}</div>` : ""}
      ${admin || (d.owner && isMine(d)) ? `<h3>Edit details</h3>
        <form id="doc-form" class="edit">
          <label>Title <input name="title" value="${esc(d.title)}" maxlength="300" required></label>
          <label>Date <input name="date" value="${esc(d.date || "")}" placeholder="1954, 1954-08 or 1954-08-17"></label>
          <label class="check"><input type="checkbox" name="approximate"${d.approximate ? " checked" : ""}> About (not sure)</label>
          <label>People <input name="people" value="${esc(d.people.join(", "))}" placeholder="Names, with commas"></label>
          <label>Place <input name="place" value="${esc(d.place || "")}"></label>
          <label>Notes <textarea name="notes" rows="6">${esc(d.notes || "")}</textarea></label>
          <p class="edit-error" id="doc-error" role="alert"></p>
          <button type="submit" class="pillbtn">Save</button>
        </form>` : ""}</details>`;
}

/** Another look at the same document: what is being read stays where it was on the screen. */
function redraw(focus) {
  const about = $("#doc-page .rd-about").open, view = $("#photo-view"), y = view.scrollTop;
  draw();
  $("#doc-page .rd-about").open = about;
  view.scrollTop = y;
  const b = [...document.querySelectorAll(`#doc-page ${focus}`)].find(x => x.offsetParent);
  if (b) b.focus({ preventScroll: true });
}

setup.push(() => {
  const el = $("#doc-page"), look = $("#doc-look");
  el.addEventListener("click", ev => {
    const t = ev.target.closest("button");
    if (!t || !ph.view) return;
    const set = t.dataset;
    if (set.rdClose !== undefined) closePhotoView();
    else if (set.rdStep) $(set.rdStep === "1" ? "#pv-next" : "#pv-prev").click();
    else if (set.rdPerson) { closePhotoView(); openPeople({ name: set.rdPerson }); }
    else if (set.rdWarned !== undefined) { rd.warned.add(rd.doc.id); redraw("[data-rd-close]"); }
    else if (set.rdPart) { const parts = seriesOf(state.items, rd.doc.article.series); openPhotoView(parts, parts.findIndex(x => x.id === set.rdPart)); }
    else if (set.rdScan) openPhotoView([rd.doc, ...scansOf(state.items, rd.doc)], 1 + scansOf(state.items, rd.doc).findIndex(x => x.id === set.rdScan));
    else if (set.rdLang) { rd.lang = set.rdLang; rd.pages = false; redraw(`[data-rd-lang="${CSS.escape(rd.lang)}"]`); }
    // (A narrow screen has one switch for what a wide one has two for: they must agree when it is turned.)
    else if (set.rdWords !== undefined) { rd.words = !!set.rdWords; if (rd.words) rd.pages = false; redraw(`[data-rd-words="${set.rdWords}"]`); }
    else if (set.rdPages !== undefined) { rd.pages = true; rd.words = false; redraw("[data-rd-pages]"); }
    else if (set.rdLook) { look.querySelector("img").src = t.querySelector("img").src; look.showModal(); look.scrollTo(0, 0); }
  });
  // A page that can't be drawn here says so (its file can still be opened).
  el.addEventListener("error", ev => {
    const b = ev.target.closest && ev.target.closest(".rd-page");
    if (b) { b.disabled = true; b.textContent = "This page couldn't be shown. The file is under “About this document”."; }
  }, true);
  // A page as large as it was made; any tap or Escape goes back to the text.
  look.addEventListener("click", () => look.close());
  look.addEventListener("keydown", ev => ev.stopPropagation());
  $("#photo-view").addEventListener("submit", async ev => {
    if (ev.target.id !== "doc-form") return;
    ev.preventDefault();
    const v = ph.view, d = v && v.list[v.index];
    if (!d) return;
    const f = new FormData(ev.target);
    const body = { title: f.get("title"), date: f.get("date") || null,
      approximate: f.get("approximate") === "on", place: f.get("place") || null,
      notes: f.get("notes") || null,
      people: String(f.get("people") || "").split(",").map(x => x.trim()).filter(Boolean) };
    try {
      const r = await api(`/api/items/${d.mid}`, { method: "PATCH", body });
      const fresh = itemRow(r.item);
      for (const list of [v.list, state.items, pp.data && pp.data.items])
        for (let i = 0; list && i < list.length; i++) if (list[i].id === fresh.id) list[i] = fresh;
      setScenes(state.scenes); refresh(false); repaintPhoto();
    } catch (e) { $("#doc-error").textContent = e.message; }
  });
});
