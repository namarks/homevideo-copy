// help.js: Help label and the family questions.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { $, enc, esc, state } from "./core.js";
import { placeInput } from "./places.js";
import { api } from "./session.js";
import { openPeople } from "./people.js";
import { faceRowHtml, fillFaceRows } from "./cast.js";
import { fmtDur, refresh, replaceScene, thumbUrl, uniqueNames } from "./library.js";
import { closeScene } from "./video.js";
import { fromTape, tapeKey } from "./layout.js";

// What this file does once every file is loaded: main.js runs these, file by
// file in page order, so a step may use anything from any file.
const setup = [];
export default function init() { for (const run of setup) run(); }

// ---- help label: one event at a time, for what is missing ----

export const MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July",
  "August", "September", "October", "November", "December"];
export const lab = { session: 0, queue: [], index: 0, done: 0, current: null };

// "Nobody to name" (one answer for everyone) and this login's skips live on the
// server, so they hold on every device.
export function setMarks(m) {
  state.nobody = new Set((m && m.nobody) || []);
  state.skips = new Set((m && m.skipped) || []);
}
export async function mark(body) {
  setMarks(await api("/api/label-marks", { method: "POST", body }));
}
function skippedKey() { return `skipped:${state.user ? state.user.username : ""}`; }
// Skips an older version of the page kept in this browser move to the server once.
export async function moveOldSkips() {
  let old = [];
  try { old = JSON.parse(localStorage.getItem(skippedKey()) || "[]"); } catch (e) { /* private mode */ }
  if (!Array.isArray(old) || !old.length || !state.user.can_edit) return;
  try {
    await mark({ kind: "skip", scenes: old.filter(x => typeof x === "string").slice(0, 2000) });
    localStorage.removeItem(skippedKey());
    updateHelpCount();
  } catch (e) { /* try again next time */ }
}

function needs(s) {
  return {
    date: !s.year || (s.approximate && !s.edited.includes("date")),
    unknownDate: !s.year,
    people: !s.people.length && !state.nobody.has(s.id),
    place: !s.area && !s.gps && !s.edited.includes("location"),
  };
}

/** The other videos of this one's tape that say nothing about where they were. */
function tapeNoPlace(s) {
  return s.tape ? state.scenes.filter(x => x.tape === s.tape && x.id !== s.id && !x.blank && needs(x).place) : [];
}

/** "The same town for the rest of the tape": a tick box under an Area box, when
 * other videos of the tape have no place yet (a tape is often one trip). */
export function tapePlaceHtml(s) {
  const n = tapeNoPlace(s).length;
  return n ? `<label class="tape-place"><input type="checkbox" name="tape_place"> Same town for the ${n === 1 ? "other video" : `other ${n} videos`} on tape ${esc(s.tape)} with no place yet</label>` : "";
}

/** After a video's place was saved: give its town to the rest of its tape when
 * the box was ticked. Answers how many videos got it. */
export async function tapePlace(form, id) {
  const s = state.byId.get(id);
  if (!form.tape_place || !form.tape_place.checked || !s || !s.area) return 0;
  const r = await api(`/api/tapes/${enc(s.tape)}/area`, { method: "POST", body: { area: s.area } });
  r.scenes.forEach(replaceScene);
  return r.scenes.length;
}

export function labelQueue(focus) {
  const skip = state.skips;
  const rank = s => {
    const n = needs(s);
    // Unknown dates first, then rough estimates, then better ones.
    if (focus === "dates") return n.date ? (n.unknownDate ? 0 : s.date_confidence === "low" ? 1 : 2) : null;
    if (focus === "people") return n.people ? 0 : null;
    if (focus === "places") return n.place ? 0 : null;
    // "Anything missing" leaves places out: almost every event lacks one,
    // and they have their own list.
    if (!(n.date || n.people)) return null;
    return n.unknownDate ? 0 : n.people ? 1 : 2;
  };
  // Tape order inside each rank: events next to each other are often the same day.
  return state.scenes.filter(s => !s.blank && !skip.has(s.id) && rank(s) !== null)
    .sort((a, b) => rank(a) - rank(b) || (tapeKey(a) < tapeKey(b) ? -1 : 1))
    .map(s => s.id);
}

export function updateHelpCount() {
  const n = labelQueue("all").length;
  $("#help-count").textContent = n ? n.toLocaleString() : "";
}

// ---- family questions: a few answers that date whole tapes ----------------
// Shown first in Help label. Answers are only stored (with who and when);
// the tapes work turns them into dates, so nothing here changes a video.

const qs = { list: [], answers: {}, order: [], at: 0, saved: 0 };

async function loadQuestions() {
  if (!state.questionsOn) return;
  try {
    const data = await api("/api/questions");
    qs.list = data.questions; qs.answers = data.answers;
  } catch (e) { qs.list = []; }
}

function openQuestions() {
  // Unanswered first, then the rest so an answer can still be changed.
  const open = qs.list.filter(q => !qs.answers[q.id]);
  qs.order = [...open, ...qs.list.filter(q => qs.answers[q.id])].map(q => q.id);
  qs.at = 0; qs.saved = 0;
  renderQuestion();
}

function answerField(q, prev) {
  const kind = q.answer.toLowerCase();
  const value = prev && !prev.dont_know ? prev.answer : "";
  if (kind.startsWith("choice")) {
    const choices = kind.slice(kind.indexOf(":") + 1).split("/").map(c => c.trim()).filter(Boolean);
    return `<div class="chips">${choices.map(c => `<button type="button" class="bigchip${value.toLowerCase() === c ? " on" : ""}" data-q-choice="${esc(c)}">${esc(c)}</button>`).join("")}</div>
        <input name="answer" type="hidden" value="${esc(value)}">`;
  }
  if (kind === "year") {
    return `<input name="answer" class="q-answer" inputmode="numeric" pattern="(19|20)[0-9]{2}" maxlength="4" placeholder="Year, e.g. 1998" value="${esc(value)}" autocomplete="off">`;
  }
  const hint = kind.includes("grade") ? "A year (e.g. 1998) or a grade (e.g. 3rd grade)" : "Your answer";
  return `<input name="answer" class="q-answer" maxlength="200" placeholder="${esc(hint)}" value="${esc(value)}" autocomplete="off">`;
}

function renderQuestion() {
  const q = qs.list.find(x => x.id === qs.order[qs.at]);
  $("#label-progress").textContent = q ? `· Question ${qs.at + 1} of ${qs.order.length}` : "";
  if (!q) {
    $("#label-body").innerHTML = `<div class="label-done"><h2>That's all the questions 🎉</h2>
        <p>${qs.saved ? "Thank you! Your answers help put a date on whole tapes at once." : "Nothing more to ask right now."}</p>
        <p><button type="button" class="primary big" id="q-go-on">Go on to dates and names ›</button></p></div>`;
    return;
  }
  const s = q.anchor && state.byId.get(q.anchor);
  lab.current = s || null;
  const prev = qs.answers[q.id];
  const prevLine = prev ? `<p class="q-prev">${esc(prev.by_name)} answered${prev.dont_know ? " “don't know”" : ` <b>${esc(prev.answer || "—")}</b>`}${prev.note ? `: “${esc(prev.note)}”` : ""}. You can change it.</p>` : "";
  const frames = s && s.frames.length ? pick(s.frames.map((f, i) => i), 6) : [];
  const also = q.also.map(id => state.byId.get(id)).filter(Boolean);
  $("#label-body").innerHTML = `
      <div class="player">
        ${s ? `<video id="label-video" controls playsinline preload="metadata" poster="${thumbUrl(s)}" src="/media/video/${enc(s.id)}"></video>
        <div class="peek-bar" id="peek-bar" hidden></div>
        <div class="label-frames">${frames.map(i => `<button type="button" class="lf" data-label-seek="${s.frames[i][0]}" title="Jump to ${fmtDur(s.frames[i][0])}"><img loading="lazy" src="/media/frame/${enc(s.id)}/${i}" alt=""><small>${fmtDur(s.frames[i][0])}</small></button>`).join("")}</div>
        <h2 class="label-title">${esc(s.title)}</h2>
        ` : ""}
        ${also.length ? `<details class="label-about"${matchMedia("(max-width: 800px)").matches ? "" : " open"}><summary>More from the same occasion</summary><div class="nbs">${also.map(x => `
          <button type="button" class="nb" data-peek="${esc(x.id)}" data-where="same occasion" title="Watch it here">
            <img loading="lazy" src="${thumbUrl(x)}" alt=""><span><b>${esc(x.title)}</b>
            <span class="muted">Tape ${esc(x.tape)}</span></span></button>`).join("")}</div></details>` : ""}
      </div>
      <form class="info label-form question-form" id="question-form" data-q="${esc(q.id)}">
        <section class="need">
          <h3>A question for the family</h3>
          <p class="q-ask">${esc(q.ask)}</p>
          ${q.guess ? `<p class="muted small">Our guess so far: ${esc(q.guess)}</p>` : ""}
          ${prevLine}
          ${answerField(q, prev)}
          <textarea name="note" rows="2" maxlength="4000" placeholder="Anything else you remember (optional)">${esc(prev && prev.note ? prev.note : "")}</textarea>
          <p class="login-error" id="q-error" role="alert"></p>
        </section>
        <div class="label-actions">
          <button type="button" class="link" id="q-back"${qs.at ? "" : " hidden"}>‹ Back</button>
          <span class="grow"></span>
          <button type="button" class="pillbtn big" id="q-dont-know">Don't know</button>
          <button type="button" class="pillbtn big" id="q-skip">Skip</button>
          <button type="submit" class="primary">Save &amp; next ›</button>
        </div>
      </form>`;
  $("#label-body").scrollTop = 0;
}

async function saveAnswer(form, dontKnow = false) {
  const body = { answer: dontKnow ? "" : form.answer.value.trim(), note: form.note.value.trim(), dont_know: dontKnow };
  if (!dontKnow && !body.answer && !body.note) {
    $("#q-error").textContent = "Write an answer, or tap “Don't know”.";
    return;
  }
  try { qs.answers = (await api(`/api/questions/${enc(form.dataset.q)}`, { method: "POST", body })).answers; }
  catch (e) { $("#q-error").textContent = e.message; return; }
  qs.saved++;
  qs.at++;
  renderQuestion();
}

export async function openLabeler(ev) {
  const session = ++lab.session;  // (closed, or opened again, while it loads: stop)
  closeScene(false);
  $("#labeler").hidden = false;
  document.body.classList.add("noscroll");
  if (ev && ev.currentTarget && ev.currentTarget.id === "help-open") {
    // Open questions come first, each time Help label is opened.
    await loadQuestions();
    if (session !== lab.session) return;
    if (qs.list.some(q => !qs.answers[q.id])) $("#label-focus").value = "questions";
    else if ($("#label-focus").value === "questions") $("#label-focus").value = "all";
  }
  if ($("#label-focus").value === "faces") {  // (they are looked through where people are)
    $("#label-focus").value = "all";
    closeLabeler();
    openPeople(undefined, null, "unknown");
    return;
  }
  if ($("#label-focus").value === "questions") {
    if (!qs.list.length) await loadQuestions();
    if (session !== lab.session) return;
    openQuestions();
    return;
  }
  lab.queue = labelQueue($("#label-focus").value);
  lab.index = 0;
  renderLabel();
}

/** Help label at one video (the one Home asks about), whatever it was last used for. */
export function labelVideo(id) {
  $("#label-focus").value = "all";
  openLabeler();
  const at = lab.queue.indexOf(id);
  if (at > 0) { lab.index = at; renderLabel(); }
}

function closeLabeler() {
  const v = document.querySelector("#label-video");
  if (v) { v.pause(); v.removeAttribute("src"); v.load(); }
  lab.session++;
  $("#labeler").hidden = true;
  document.body.classList.remove("noscroll");
  refresh(); updateHelpCount();
}

const SOURCE_WORDS = {
  "dv-timestamp": "the camera's own date stamp",
  "on-screen": "the date shown on screen in this video",
  "on-screen-event": "a date shown on screen in another clip of this event",
  "on-screen-described": "a date visible in the picture",
  "on-screen-inherited": "an on-screen date from earlier on the tape (a guess)",
  "manual": "someone in the family",
};

/** One line on how sure the date is, and why. */
function dateReason(s) {
  if (s.edited.includes("date")) return "Someone in the family set this date.";
  if (s.date_source) return `From ${SOURCE_WORDS[s.date_source] || s.date_source.replace(/-/g, " ")}.`;
  const range = s.date_between && s.date_between[0] && s.date_between[1] && s.date_between[0] !== s.date_between[1]
    ? ` Somewhere between ${fmtDay(s.date_between[0])} and ${fmtDay(s.date_between[1])}.` : "";
  if (!s.date_basis) return range.trim();
  const sure = s.date_confidence ? ` (${s.date_confidence} confidence)` : "";
  return `Estimated from ${s.date_basis}${sure}.${range}`;
}

function fmtDay(d) {
  const [y, m, day] = String(d).slice(0, 10).split("-");
  if (!m) return y;
  return `${MONTH_NAMES[+m - 1].slice(0, 3)}${day ? " " + +day : ""}, ${y}`;
}

function knownBox(s) {
  const rows = [];
  const when = s.year && s.date_precision !== "guess" ? esc(s.date_label) : "Not known";
  rows.push(`<dt>When</dt><dd><b>${when}</b><div class="muted">${esc(dateReason(s))}</div></dd>`);
  rows.push(`<dt>Who</dt><dd>${s.people.length ? esc(s.people.join(", ")) : '<span class="muted">Nobody recognised yet</span>'}</dd>`);
  const where = [s.area, s.edited.includes("location") ? s.location : "", s.setting].filter(Boolean);
  rows.push(`<dt>Where</dt><dd>${where.length ? esc(where.join(" · ")) : '<span class="muted">Not known</span>'}</dd>`);
  const tags = [...s.occasions, ...s.activities];
  if (tags.length) rows.push(`<dt>Tags</dt><dd>${esc(tags.join(", "))}</dd>`);
  const pos = s.source && s.source.start ? `, ${esc(s.source.start)} into the tape` : "";
  if (fromTape(s)) rows.push(`<dt>Tape</dt><dd>${esc(s.tape)}, event ${s.scene}${pos} · ${fmtDur(s.duration)}</dd>`);
  if (s.comments && s.comments.length) {
    rows.push(`<dt>Notes</dt><dd>${s.comments.map(c => `<div>“${esc(c.text)}” <span class="muted">— ${esc(c.display_name || c.username)}</span></div>`).join("")}</dd>`);
  }
  return `<section class="known"><h3>What we know so far</h3><dl>${rows.join("")}</dl></section>`;
}

/** The events around this one on the same tape, and the nearest ones with a real date. */
function neighbours(s) {
  const same = state.scenes.filter(x => x.tape === s.tape).sort((a, b) => a.first_clip - b.first_clip);
  const i = same.findIndex(x => x.id === s.id);
  const near = [];
  for (let j = i - 1, n = 0; j >= 0 && n < 3; j--) if (!same[j].blank) { near.unshift(same[j]); n++; }
  const after = [];
  for (let j = i + 1, n = 0; j < same.length && n < 3; j++) if (!same[j].blank) { after.push(same[j]); n++; }
  const dated = x => x.year && !x.approximate;
  const firmBefore = same.slice(0, i).reverse().find(dated);
  const firmAfter = same.slice(i + 1).find(dated);
  const row = (x, where) => `
      <button type="button" class="nb" data-peek="${esc(x.id)}" data-where="${esc(where)}" title="Watch it here">
        <img loading="lazy" src="${thumbUrl(x)}" alt="">
        <span><b>${esc(x.title)}</b>
          <span class="muted">${esc(where)} · ${esc(x.year && x.date_precision !== "guess" ? x.date_label : "date unknown")}${x.approximate && x.year && x.date_precision !== "guess" ? " (guess)" : ""}</span>
          ${x.people.length ? `<span class="who">${esc(x.people.join(", "))}</span>` : ""}</span>
      </button>`;
  const dist = x => { const d = same.indexOf(x) - i; return d < 0 ? `${-d} event${d === -1 ? "" : "s"} before` : `${d} event${d === 1 ? "" : "s"} after`; };
  const firm = [];
  if (firmBefore && !near.includes(firmBefore)) firm.push(row(firmBefore, dist(firmBefore)));
  if (firmAfter && !after.includes(firmAfter)) firm.push(row(firmAfter, dist(firmAfter)));
  return `<section class="around">
      <h3>Around it on tape ${esc(s.tape)}</h3>
      <p class="muted small">Tapes were filmed in order, so the events next to this one are usually from about the same time. Tap one to watch it here.</p>
      <div class="nbs">${near.map(x => row(x, dist(x))).join("") || '<p class="muted small">Nothing before it.</p>'}
        <div class="nb here"><span><b>▶ This one</b></span></div>
        ${after.map(x => row(x, dist(x))).join("") || '<p class="muted small">Nothing after it.</p>'}</div>
      ${firm.length ? `<h4>Nearest events on this tape with a known date</h4><div class="nbs">${firm.join("")}</div>`
        : (!firmBefore && !firmAfter ? '<p class="muted small">Nothing on this tape has a known date yet.</p>' : "")}
    </section>`;
}

function topPeople() {
  const counts = new Map();
  for (const s of state.scenes) for (const p of s.people) counts.set(p, (counts.get(p) || 0) + 1);
  return [...counts.entries()].sort((a, b) => b[1] - a[1]).map(e => e[0]);
}

function renderLabel() {
  const id = lab.queue[lab.index];
  const s = id && state.byId.get(id);
  lab.current = s || null;
  $("#label-progress").textContent = s
    ? `· ${lab.index + 1} of ${lab.queue.length}${lab.done ? ` · ${lab.done} saved this time` : ""}` : "";
  if (!s) {
    $("#label-body").innerHTML = `<div class="label-done"><h2>All done here 🎉</h2>
        <p>${lab.done ? `You filled in ${lab.done} event${lab.done === 1 ? "" : "s"}. Thank you!` : "Nothing left in this list."}</p>
        <p><button type="button" class="link" id="label-unskip">Show the ones I skipped again</button></p></div>`;
    return;
  }
  const n = needs(s);
  const year = s.year || "";
  const month = s.year && s.date && s.date.length >= 7 && s.date_precision !== "year" ? +s.date.slice(5, 7) : "";
  const guessNote = !s.year || s.date_precision === "guess" ? "We don't know when this was filmed."
    : s.approximate ? `Our best guess is <b>${esc(s.date_label)}</b>. Is that close?` : `Filmed <b>${esc(s.date_label)}</b>.`;
  const center = s.year || (() => {
    const same = state.scenes.filter(x => x.tape === s.tape && x.year);
    return same.length ? same[0].year : 1995;
  })();
  const years = [];
  for (let y = center - 3; y <= center + 3; y++) years.push(y);
  const people = topPeople();
  const occ = ["Birthday", "Christmas", "Thanksgiving", "Easter", "Halloween", "Wedding", "Graduation", "Vacation"];
  const frames = s.frames.length ? pick(s.frames.map((f, i) => i), 6) : [];
  $("#label-body").innerHTML = `
      <div class="player">
        <video id="label-video" controls playsinline preload="metadata" poster="${thumbUrl(s)}" src="/media/video/${enc(s.id)}"></video>
        <div class="peek-bar" id="peek-bar" hidden></div>
        <div class="label-frames">${frames.map(i => `<button type="button" class="lf" data-label-seek="${s.frames[i][0]}" title="Jump to ${fmtDur(s.frames[i][0])}"><img loading="lazy" src="/media/frame/${enc(s.id)}/${i}" alt=""><small>${fmtDur(s.frames[i][0])}</small></button>`).join("")}</div>
        <h2 class="label-title">${esc(s.title)}</h2>
        <details class="label-about"${matchMedia("(max-width: 800px)").matches ? "" : " open"}>
          <summary>What we know, and the videos around it</summary>
          <p class="small">${esc(s.description)}</p>
          ${knownBox(s)}
          ${fromTape(s) ? neighbours(s) : ""}
        </details>
      </div>
      <form class="info label-form" id="label-form" data-focus="${esc($("#label-focus").value)}">
        <section class="s-dates${n.date ? " need" : ""}">
          <h3>When was this?</h3>
          <p class="small">${guessNote}</p>
          ${s.year && s.approximate && s.date_precision !== "guess" ? `<button type="button" class="bigchip" id="label-confirm">Yes, that's about right</button>` : ""}
          <div class="chips">${years.map(y => `<button type="button" class="bigchip${y === year ? " on" : ""}" data-year="${y}">${y}</button>`).join("")}
            <input name="year" type="number" min="1940" max="2030" placeholder="Other year" value="${year}" class="year-in"></div>
          <div class="row-in">
            <select name="month"><option value="">Month? (not sure)</option>${MONTH_NAMES.map((m, i) => `<option value="${i + 1}"${i + 1 === month ? " selected" : ""}>${m}</option>`).join("")}</select>
            <input name="day" type="number" min="1" max="31" placeholder="Day" class="day-in">
          </div>
          <p class="hint">A year is plenty. Add a day only if you know the exact date.</p>
        </section>
        <section class="s-people${n.people ? " need" : ""}">
          <h3>Who's in it?</h3>
          <div class="chips">${people.map(p => `<button type="button" class="bigchip${s.people.includes(p) ? " on" : ""}" data-person="${esc(p)}">${esc(p)}</button>`).join("")}</div>
          <div class="add-person"><input id="label-person" list="label-people" placeholder="Someone else" autocomplete="off"><button type="button" id="label-person-add">Add</button></div>
          <datalist id="label-people">${uniqueNames(people, state.vocab.names).map(p => `<option value="${esc(p)}">`).join("")}</datalist>
          ${faceRowHtml(s, "label")}
          ${s.people.length ? "" : `<p class="nobody-line"><button type="button" class="pillbtn${state.nobody.has(s.id) ? " on" : ""}" id="label-nobody">${state.nobody.has(s.id) ? "✓ Nobody to name (tap to take back)" : "Nobody to name in this one"}</button></p>`}
        </section>
        <section class="s-places${n.place ? " need" : ""}">
          <h3>Where was it?</h3>
          <div class="two-eq">
            ${placeInput(s.area, "Town or area, e.g. Springfield, Illinois")}
            <input name="spot" placeholder="Spot, e.g. Grandma's house" value="${esc(s.edited.includes("location") ? s.location : "")}">
          </div>
          ${tapePlaceHtml(s)}
        </section>
        <section>
          <h3>What was the occasion?</h3>
          <div class="chips">${occ.map(o => `<button type="button" class="bigchip${s.occasions.includes(o) ? " on" : ""}" data-occ="${esc(o)}">${esc(o)}</button>`).join("")}</div>
        </section>
        <section>
          <h3>Anything you remember?</h3>
          <textarea name="note" rows="2" placeholder="Who filmed it, what was happening, a funny story…"></textarea>
        </section>
        <p class="edit-error" id="label-error" role="alert"></p>
        <div class="label-actions">
          <button type="button" class="link" id="label-back"${lab.index ? "" : " disabled"}>‹ Back</button>
          <span class="grow"></span>
          <button type="button" class="pillbtn big" id="label-skip">Skip</button>
          <button type="submit" class="primary">Save &amp; next ›</button>
        </div>
      </form>`;
  fillFaceRows();
}

function pick(list, n) {
  if (list.length <= n) return list;
  return Array.from({ length: n }, (_, k) => list[Math.floor((k + 0.5) * list.length / n)]);
}

/** Save what was filled in and go to the next video. ``answered``: something was
 * already saved for this video (e.g. "Nobody to name"), so it counts as done. */
async function saveLabel(form, answered = false) {
  const s = lab.current;
  const body = {};
  const year = form.year.value.trim();
  const month = form.month.value;
  const day = form.day.value.trim();
  if (form.dataset.confirmed && !form.dataset.dateTouched) {
    body.date = s.date_precision === "year" || !s.date ? String(s.year) : s.date.slice(0, s.date_precision === "day" ? 10 : 7);
    body.date_approximate = true;
  } else if (year && form.dataset.dateTouched) {
    let date = year;
    if (month) date += "-" + String(month).padStart(2, "0");
    if (month && day) date += "-" + String(day).padStart(2, "0");
    const exact = !!(month && day);
    if (date !== (s.date_precision === "guess" ? "" : s.date) || exact === s.approximate) {
      body.date = date; body.date_approximate = !exact;
    }
  }
  const people = [...form.querySelectorAll("[data-person].on")].map(b => b.dataset.person);
  const extra = form.querySelector("#label-person").value.trim();
  if (extra && !people.some(p => p.toLowerCase() === extra.toLowerCase())) people.push(extra);
  // (The same names in another order are not a change.)
  if (people.length !== s.people.length || !people.every(p => s.people.includes(p))) body.people = people;
  const area = form.area.value.trim();
  if (area !== (s.area || "")) body.area = area;
  const spot = form.spot.value.trim();
  if (spot) body.location = spot;
  const occ = [...form.querySelectorAll("[data-occ].on")].map(b => b.dataset.occ);
  const keep = s.occasions.filter(o => !form.querySelector(`[data-occ="${CSS.escape(o)}"]`));
  const allOcc = [...keep, ...occ];
  if (allOcc.join("|") !== s.occasions.join("|")) body.occasions = allOcc;
  const note = form.note.value.trim();
  try {
    if (Object.keys(body).length) {
      const updated = await api(`/api/scenes/${enc(s.id)}`, { method: "PATCH", body });
      replaceScene(updated);
    }
    if (note) {
      const r = await api(`/api/scenes/${enc(s.id)}/comments`, { method: "POST", body: { text: note } });
      state.byId.get(s.id).comments = r.comments; state.byId.get(s.id)._hay = null;
    }
    const rest = await tapePlace(form, s.id);
    if (rest) {  // the videos still ahead that this answered leave the list
      const still = new Set(labelQueue($("#label-focus").value));
      lab.queue = lab.queue.filter((id, i) => i <= lab.index || still.has(id));
      updateHelpCount();
    }
    if (Object.keys(body).length || note || answered || rest) lab.done += 1 + rest;
    nextLabel();
  } catch (e) {
    $("#label-error").textContent = e.message;
    const nb = $("#label-nobody");  // the answer itself was saved: show it
    if (nb && answered) { nb.disabled = false; nb.classList.add("on"); nb.textContent = "✓ Nobody to name (tap to take back)"; }
  }
}

function nextLabel() {
  const v = document.querySelector("#label-video");
  if (v) v.pause();
  lab.index++;
  renderLabel();
  $("#label-body").scrollTop = 0;
}

setup.push(() => {
  $("#help-open").addEventListener("click", openLabeler);
  $("#label-close").addEventListener("click", closeLabeler);
  $("#label-focus").addEventListener("change", openLabeler);
});
function peek(id, where) {
  const v = $("#label-video"), bar = $("#peek-bar"), s = lab.current;
  const x = id && state.byId.get(id);
  v.pause();
  if (x) {
    v.poster = thumbUrl(x); v.src = `/media/video/${enc(x.id)}`;
    bar.innerHTML = `<span>Watching <b>${esc(x.title)}</b> <span class="muted">(${esc(where)}, ${esc(x.date_label)})</span></span>
        <button type="button" class="pillbtn" data-peek-back>Back to this event</button>`;
    bar.hidden = false;
    v.play().catch(() => {});
  } else {
    v.poster = thumbUrl(s); v.src = `/media/video/${enc(s.id)}`;
    bar.hidden = true;
  }
  document.querySelectorAll(".nb[data-peek]").forEach(b => b.classList.toggle("on", b.dataset.peek === id));
  v.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

setup.push(() => {
  $("#labeler").addEventListener("click", ev => {
    const t = ev.target.closest("button");
    if (!t) return;
    if (t.dataset.labelSeek !== undefined) {
      if (!$("#peek-bar").hidden) peek(null);
      const v = $("#label-video");
      const go = () => { v.currentTime = +t.dataset.labelSeek; v.play().catch(() => {}); };
      if (v.readyState >= 1) go(); else v.addEventListener("loadedmetadata", go, { once: true });
      return;
    }
    if (t.dataset.qChoice !== undefined) {
      t.closest("form").answer.value = t.dataset.qChoice;
      t.parentElement.querySelectorAll("[data-q-choice]").forEach(b => b.classList.toggle("on", b === t));
      return;
    }
    if (t.id === "q-dont-know") { saveAnswer(t.closest("form"), true); return; }
    if (t.id === "q-skip") { qs.at++; renderQuestion(); return; }
    if (t.id === "q-back") { qs.at = Math.max(0, qs.at - 1); renderQuestion(); return; }
    if (t.id === "q-go-on") { $("#label-focus").value = "all"; openLabeler(); return; }
    if (t.dataset.peek) { peek(t.dataset.peek, t.dataset.where); return; }
    if (t.dataset.peekBack !== undefined) { peek(null); return; }
    if (t.dataset.year) {
      $("#label-form").year.value = t.dataset.year;
      $("#label-form").dataset.dateTouched = "1";
      document.querySelectorAll("[data-year]").forEach(b => b.classList.toggle("on", b === t));
    } else if (t.dataset.person || t.dataset.occ) {
      t.classList.toggle("on");
    } else if (t.id === "label-person-add") {
      const input = $("#label-person");
      const name = input.value.trim();
      if (!name) return;
      const known = [...document.querySelectorAll("[data-person]")].find(b => b.dataset.person.toLowerCase() === name.toLowerCase());
      if (known) known.classList.add("on");
      else t.closest("section").querySelector(".chips").insertAdjacentHTML("beforeend",
        `<button type="button" class="bigchip on" data-person="${esc(name)}">${esc(name)}</button>`);
      input.value = "";
    } else if (t.id === "label-skip") {
      const id = lab.current.id;
      state.skips.add(id); nextLabel();
      mark({ kind: "skip", scenes: [id] }).catch(() => {});
    } else if (t.id === "label-nobody") {
      // One answer for everyone; tap again (after Back) to take it back.
      const id = lab.current.id, on = !state.nobody.has(id);
      t.disabled = true;
      mark({ kind: "nobody", scenes: [id], on }).then(() => {
        // Whatever else was filled in (a date, a note) is saved along with the answer.
        if (on) return saveLabel($("#label-form"), true);
        t.disabled = false; t.classList.remove("on"); t.textContent = "Nobody to name in this one";
      }).catch(e => { t.disabled = false; $("#label-error").textContent = e.message; });
    } else if (t.id === "label-back") {
      lab.index = Math.max(0, lab.index - 1); renderLabel();
    } else if (t.id === "label-confirm") {
      // Mark the guess as right; it's saved with everything else on Save & next.
      const form = $("#label-form");
      const on = !t.classList.contains("on");
      t.classList.toggle("on", on);
      if (on) form.dataset.confirmed = "1"; else delete form.dataset.confirmed;
      t.textContent = on ? "✓ Yes, that's about right" : "Yes, that's about right";
    } else if (t.id === "label-unskip") {
      mark({ kind: "skip", clear: true }).then(() => openLabeler()).catch(() => {});
    }
  });
  $("#labeler").addEventListener("submit", ev => {
    if (ev.target.id === "label-form") { ev.preventDefault(); saveLabel(ev.target); }
    if (ev.target.id === "question-form") { ev.preventDefault(); saveAnswer(ev.target); }
  });
  $("#labeler").addEventListener("input", ev => {
    if (["year", "month", "day"].includes(ev.target.name)) ev.target.form.dataset.dateTouched = "1";
  });
  $("#labeler").addEventListener("keydown", ev => {
    if (ev.target.id === "label-person" && ev.key === "Enter") { ev.preventDefault(); $("#label-person-add").click(); }
  });
});
