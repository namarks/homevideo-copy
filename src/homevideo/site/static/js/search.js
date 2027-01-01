// search.js: reading a search and matching items against it. Pure functions and
// the small shared tables; no page needed, so tests load this file with Node.
// One of the page's files (browser modules, no build step): main.js loads them all.

import { CIRCLE, MINE, isMine, listed, mineAs } from "./owners.js";

// ---- search parsing (pure) -----------------------------------------------------

export const STOP = new Set(["and", "with", "the", "a", "an", "in", "at", "of", "on", "from",
  "during", "show", "me", "find", "video", "videos", "scene", "scenes", "clip", "clips",
  "movie", "movies", "all", "any", "for", "to", "&", "+",
  // Little words of a sentence ("a dog running around with a ball while we were ..."),
  // which say nothing about what is in a video.
  "around", "by", "when", "while", "where", "who", "is", "are", "was", "were", "being", "doing",
  "my", "our", "his", "her", "their", "he", "she", "they", "we", "i", "it", "some", "that", "this"]);
export const OCCASION_WORDS = { bday: "Birthday", "b-day": "Birthday", xmas: "Christmas",
  bride: "Wedding", groom: "Wedding" };
export const ACTIVITY_WORDS = { swim: "Swimming", pool: "Swimming", boat: "Boating",
  canoe: "Boating", kayak: "Boating", ski: "Snow", skiing: "Snow", sledding: "Snow",
  sled: "Snow", piano: "Music", recital: "Music", concert: "Music", sport: "Sports",
  ocean: "Beach" };
// Of those, the ones that say more than the activity does: "piano" looks for a piano, and
// takes whatever else is Music only after what mentions one.
const CLOSER = new Set(["canoe", "kayak", "ski", "skiing", "sled", "sledding", "piano", "recital", "concert"]);
/** {word: the activity that counts for it too} for the parsed parts of a search, as the
 * filter ``wider``. (Not for a word in quotes: that has to be there.) */
export const widerOf = parts => new Map(parts.filter(p => p.wider && !parts.some(q => q.quoted && q.value === p.value))
  .map(p => [p.value, p.wider]));
export const DECADE_WORDS = { fifties: "1950s", sixties: "1960s", seventies: "1970s",
  eighties: "1980s", nineties: "1990s", aughts: "2000s" };
export const SEASONS = { spring: "Spring", summer: "Summer", fall: "Fall", autumn: "Fall",
  winter: "Winter" };
export const SEASON_MONTHS = { Spring: [3, 4, 5], Summer: [6, 7, 8], Fall: [9, 10, 11],
  Winter: [12, 1, 2] };
export const STATUS_WORDS = { undated: "Date unknown", unnamed: "No names yet",
  commented: "Has comments", edited: "Edited" };
// What kind of thing: the one library holds videos, photos and (later) more.
export const KIND_LABELS = { video: "Videos", photo: "Photos", document: "Documents", recipe: "Recipes" };
// Kinds kept out of the photo-and-video grid until asked for (their button, Type, or the word).
export const APART_KINDS = ["document", "recipe"];
export const KIND_WORDS = { video: "Videos", videos: "Videos", clip: "Videos", clips: "Videos",
  movie: "Videos", movies: "Videos", photo: "Photos", photos: "Photos", picture: "Photos",
  pictures: "Photos", pic: "Photos", pics: "Photos", document: "Documents",
  documents: "Documents", doc: "Documents", docs: "Documents", recipe: "Recipes",
  recipes: "Recipes" };

export function padTape(s) { return s.replace(/^\d+/, d => d.padStart(2, "0")); }
export function norm(s) { return String(s || "").toLowerCase().replace(/[’']s$/, "").replace(/[’']/g, ""); }

const FAR_MORE = 10;  // times as many videos and photos: who a first name means

/** vocab: {people:[names], often: Map of name to how many things they are in, aliases:{alias: name},
 * occasions:[], activities:[], tapes:[]} */
export function parseQuery(text, vocab) {
  const tokens = [];
  const re = /"([^"]+)"|(\S+)/g;
  let m;
  while ((m = re.exec(text))) {
    const raw = m[1] !== undefined ? m[1] : m[2];
    tokens.push({ raw, word: norm(raw.replace(/^[,.;:!?()]+|[,.;:!?()]+$/g, "")),
      quoted: m[1] !== undefined, start: m.index, end: m.index + m[0].length });
  }
  const people = vocab.people || [];
  const fullNames = new Map(people.map(p => [norm(p).replace(/\s+/g, " "), p]));
  // A first name two people have means the one who is in far more here, or nobody.
  const firstNames = new Map(), often = p => vocab.often?.get(p) || 1;
  for (const p of [...people].sort((a, b) => often(b) - often(a))) {
    const first = norm(p.split(/\s+/)[0]), top = firstNames.get(first);
    if (!firstNames.has(first)) firstNames.set(first, p);
    else if (top && top !== p && often(top) < FAR_MORE * often(p)) firstNames.set(first, null);
  }
  // What someone is called ("Pop", "Mary Ann"): said on their page, or in the site's own list.
  for (const [alias, name] of Object.entries(vocab.aliases || {})) {
    const key = norm(alias).replace(/\s+/g, " ");
    if (!people.includes(name) || fullNames.has(key)) continue;
    (key.includes(" ") ? fullNames : firstNames).set(key, name);
  }
  const byLower = list => new Map((list || []).map(v => [norm(v), v]));
  const occasions = byLower(vocab.occasions), activities = byLower(vocab.activities);
  const tapes = byLower(vocab.tapes);
  const kinds = new Set(vocab.kinds || []);
  const areas = new Map();
  for (const a of vocab.areas || []) {
    areas.set(norm(a).replace(/\s+/g, " "), a);
    const town = norm(a.split(",")[0]).trim();
    if (town && !areas.has(town)) areas.set(town, a);
  }
  const found = [];
  const add = (kind, value, from, to, label) => found.push({ kind, value,
    label: label || value, start: tokens[from].start, end: tokens[to].end });
  const plural = (map, w) => map.get(w) || (w.endsWith("s") ? map.get(w.slice(0, -1)) : undefined);

  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i], w = t.word;
    if (!w) continue;
    if (t.quoted) { add("text", w, i, i, `“${t.raw}”`); found[found.length - 1].quoted = true; continue; }
    // People: full names (up to 3 words), first names, aliases.
    let matched = false;
    for (let n = Math.min(3, tokens.length - i); n >= 2 && !matched; n--) {
      const phrase = tokens.slice(i, i + n).map(x => x.word).join(" ");
      if (fullNames.has(phrase)) {
        add("people", fullNames.get(phrase), i, i + n - 1); i += n - 1; matched = true;
      }
    }
    // Areas: "Pasadena, California" by its full name or its first part ("pasadena").
    for (let n = Math.min(4, tokens.length - i); n >= 1 && !matched; n--) {
      const phrase = tokens.slice(i, i + n).map(x => x.word.replace(/,$/, "")).join(" ");
      const full = tokens.slice(i, i + n).map(x => x.word).join(" ");
      const hit = areas.get(full) || areas.get(phrase);
      if (hit && !fullNames.has(phrase) && !firstNames.get(phrase)) {
        add("areas", hit, i, i + n - 1); i += n - 1; matched = true;
      }
    }
    if (matched) continue;
    if (fullNames.has(w)) { add("people", fullNames.get(w), i, i); continue; }
    if (firstNames.get(w)) { add("people", firstNames.get(w), i, i); continue; }
    // Tapes: "tape 13", "tape13", "t13", "vhs 2", "vhs".
    if ((w === "tape" || w === "tapes") && tokens[i + 1]) {
      const next = tokens[i + 1].word;
      const vhs = next === "vhs" && tokens[i + 2] ? tapes.get("vhs " + tokens[i + 2].word) : null;
      if (vhs) { add("tapes", vhs, i, i + 2); i += 2; continue; }
      const tape = tapes.get(next) || tapes.get(padTape(next));
      if (tape) { add("tapes", tape, i, i + 1); i++; continue; }
    }
    let tm = /^(?:tape|t)(\d+[a-z]?)$/.exec(w);
    if (tm) {
      const tape = tapes.get(tm[1]) || tapes.get(padTape(tm[1]));
      if (tape) { add("tapes", tape, i, i); continue; }
    }
    if (w === "vhs") {
      const next = tokens[i + 1] && tapes.get("vhs " + tokens[i + 1].word);
      if (next) { add("tapes", next, i, i + 1); i++; continue; }
      const all = [...tapes.values()].filter(v => /^vhs/i.test(v));
      if (all.length) { all.forEach(v => add("tapes", v, i, i)); continue; }
    }
    // Occasions and activities, in the data's own words or a synonym.
    const occ = plural(occasions, w) || (OCCASION_WORDS[w] && occasions.get(norm(OCCASION_WORDS[w])));
    if (occ) { add("occasions", occ, i, i); continue; }
    const act = plural(activities, w) || (ACTIVITY_WORDS[w] && activities.get(norm(ACTIVITY_WORDS[w])));
    if (act && CLOSER.has(w)) { add("text", w, i, i); found[found.length - 1].wider = act; continue; }
    if (act) { add("activities", act, i, i); continue; }
    // Dates.
    let dm = /^(19|20)(\d)0s$/.exec(w);
    if (dm) { add("decades", `${dm[1]}${dm[2]}0s`, i, i); continue; }
    dm = /^(\d)0s$/.exec(w);
    if (dm) { const d = +dm[1]; add("decades", `${d >= 3 ? 19 : 20}${d}0s`, i, i); continue; }
    if (DECADE_WORDS[w]) { add("decades", DECADE_WORDS[w], i, i); continue; }
    if (/^(19[3-9]\d|20[0-3]\d)$/.test(w)) { add("years", w, i, i); continue; }
    dm = /^(19\d\d|20\d\d)[-–](19\d\d|20\d\d)$/.exec(w);
    if (dm && +dm[1] <= +dm[2] && +dm[2] - +dm[1] < 40) {
      for (let y = +dm[1]; y <= +dm[2]; y++) add("years", String(y), i, i, `${dm[1]}–${dm[2]}`);
      continue;
    }
    if (SEASONS[w]) { add("seasons", SEASONS[w], i, i); continue; }
    if (STATUS_WORDS[w]) { add("status", STATUS_WORDS[w], i, i); continue; }
    // "photos of josephine": a kind, once there is more than one kind to tell apart.
    if (kinds.size > 1 && KIND_WORDS[w] && kinds.has(KIND_WORDS[w])) {
      add("kinds", KIND_WORDS[w], i, i); continue;
    }
    if (STOP.has(w)) continue;
    // A unique beginning of someone's first name ("gil" while typing "Gilbert").
    if (w.length >= 3 && /^[a-z]+$/.test(w)) {
      const hits = new Set();
      for (const [first, name] of firstNames) if (name && first.startsWith(w)) hits.add(name);
      if (hits.size === 1) { add("people", [...hits][0], i, i); continue; }
    }
    add("text", w, i, i, `“${t.raw.replace(/^[,.;:!?()]+|[,.;:!?()]+$/g, "")}”`);
  }
  return found;
}

export const FACETS = [
  ["kinds", "Type"], ["people", "People"], ["occasions", "Occasion"], ["activities", "Activity"],
  ["topics", "Topic"], ["areas", "Area"], ["decades", "Decade"], ["years", "Year"], ["seasons", "Season"], ["days", "Days"], ["tapes", "Tape"],
  ["albums", "Album"], ["mine", "My things"], ["shared", "Who can see it"], ["status", "Still needed"],
];

// Who else can see things (an admin's page only; ``on``): the other logins that can sign
// in, and whether they see shared photos at all. The server decides (site/access.py);
// this only says it in lists and counts.
export const SHARING = { on: false, logins: [], photos: false };
export function setSharing(d, me) {
  SHARING.on = !!d;
  SHARING.photos = !!(d && d.photos_family);
  SHARING.logins = d ? d.logins.filter(u => u.username !== me && !u.disabled) : [];
}
export const SHARED = ["Everyone", "Chosen people", "Not shared"];
/** What another login keeps private: the keeper sees it, and cannot share it. */
export const THEIRS = "Private to someone else";
/** Whom an item is shared with, by its rule: one of SHARED, or THEIRS. */
export function sharedWith(s) {
  if (s.owner && !isMine(s) && s.owner.level === "private") return THEIRS;
  const level = s.owner ? s.owner.level : s.visibility ? s.visibility.level : itemKind(s) === "video" ? "family" : "";
  return level === "family" ? SHARED[0] : level === "logins" ? SHARED[1] : SHARED[2];
}
/** Those of them who can be shared with: not the ones who have movies and TV shows only. */
export const family = () => SHARING.logins.filter(u => !u.movies_only);
/** "Vera and Walt": who can sign in for movies and TV shows, and sees nothing that is shared. */
export const moviesOnly = () => listed(SHARING.logins.filter(u => u.movies_only).map(u => u.display_name));
/** Whether this login sees it. */
export function seesIt(u, s) {
  if (u.movies_only) return false;
  const rule = s.visibility;
  if (s.owner)
    return [s.owner.login, CIRCLE.keeper].includes(u.username) || s.owner.level === "family" || ((rule || s.owner).logins || []).includes(u.username);
  if (itemKind(s) === "photo" && !u.is_admin && !SHARING.photos) return false;
  return rule ? rule.level === "family" || rule.logins.includes(u.username) : itemKind(s) === "video" || !!u.is_admin;
}
/** Where a thing is in this login's My things, one of MINE, or "" when it isn't there.
 * Private is whatever nobody else sees, however it got here: what someone added and kept
 * (which the keeper sees too), and for an admin also what is nobody's and was never shared. */
export function mineOf(s) {
  if (s.owner) return isMine(s) ? mineAs(s) : "";
  if (!SHARING.on) return "";  // (they see it because it was shared with them)
  // (A video from the tapes is the family's, also before anyone else can sign in.)
  const familys = itemKind(s) === "video" && sharedWith(s) === SHARED[0];
  if (!familys && !SHARING.logins.some(u => seesIt(u, s))) return MINE[0];
  return s.visibility && s.visibility.level !== "private" ? MINE[1] : "";
}
/** Who sees what nobody added here and was never shared, in a sentence for an admin: only
 * they do, unless someone else manages the site too. */
export function neverShared() {
  const too = SHARING.logins.filter(u => u.is_admin).map(u => u.display_name);
  return too.length ? `Photos and documents that were here already and were never shared with anyone are seen by everyone who manages the site: ${listed(["you", ...too])}.`
    : "That is also so for every photo and document here that was never shared with anyone.";
}
/** The filter that shows what this login sees (two people may share a name). */
export function seenBy(u) {
  const twice = SHARING.logins.filter(o => o.display_name === u.display_name).length > 1;
  return `${u.display_name}${twice ? ` (${u.username})` : ""} can see it`;
}

// Favourites and albums (GET /api/collections): the ones each item is in, by item
// key, so "Album" is a filter like any other (and part of the address).
export const FAVORITES = "Favorites";
export const ALBUMS_OF = new Map();
export function keyOf(s) { return s.key || `scene:${s.id}`; }

// Photo clutter (serve --photo-classes, admins): kinds of photo the library
// leaves out until asked. Filed "Essential" (or not filed yet) always shows.
export const CLUTTER = [["Duplicates", "repeats"], ["Screenshots", "screenshots"],
  ["Documents & receipts", "documents"], ["Other", "other clutter"]];
export const CLUTTER_KEYS = CLUTTER.map(([k]) => k);

/** Whether the grid shows this item while the categories in ``hidden`` are hidden. */
export function photoShown(s, hidden) {
  return (s.kind || "video") !== "photo" || !s.cls || !hidden.has(s.cls);
}

export function naturalKey(s) {
  return String(s).split(/(\d+)/).map(p => (/^\d+$/.test(p) ? p.padStart(6, "0") : p.toLowerCase())).join("");
}

export function itemKind(s) { return s.kind || "video"; }
/** What a person would call it. A video from a phone or camera is kept with the
 * photos (``clip`` on a photo row: same viewer, same sharing), but it is a video. */
export function typeOf(s) { return s.clip ? "video" : itemKind(s); }
/** What a browser tells the site of itself when it asks for a video (?plays=):
 * "mov" and "hevc" when it plays those, "big" when its screen's longer side is
 * at least 1200 px (wider than any phone). */
export function playsOf(mov, hevc, screenLong) {
  return [mov ? "mov" : "", hevc ? "hevc" : "", screenLong >= 1200 ? "big" : ""].filter(Boolean);
}

/** What a video's picture address ends in: the frame it is of (``cover_ms``). The
 * frame can move when its faces are found elsewhere; asked for by its time, the
 * picture on screen is always the one the face boxes sent with that time are on. */
export function coverAt(s) { return s && s.clip && s.cover_ms != null ? `?t=${s.cover_ms}` : ""; }

/** {full name: the short form for a card}: the first name, or the full name when
 * someone else in the list has the same first name. */
export function shortNamesOf(names) {
  const first = n => String(n).trim().split(/\s+/)[0];
  const count = new Map();
  for (const n of names) count.set(first(n).toLowerCase(), (count.get(first(n).toLowerCase()) || 0) + 1);
  return new Map(names.map(n => [n, count.get(first(n).toLowerCase()) > 1 ? n : first(n)]));
}

export function sceneSeason(s) {
  if (!s.date || s.date.length < 7 || s.date_precision === "year" || s.date_precision === "guess") return null;
  const month = +s.date.slice(5, 7);
  return Object.keys(SEASON_MONTHS).find(k => SEASON_MONTHS[k].includes(month)) || null;
}

// Everyone on it: its People list, and names its faces carry (a face named by
// the face scan or on a Help label page may not be on the People list yet).
export function scenePeople(s) {
  if (!s.on_faces || !s.on_faces.length) return s.people;
  if (!s._ppl) {
    const seen = new Set(s.people.map(norm));
    s._ppl = s.people.concat(s.on_faces.filter(n => !seen.has(norm(n)) && seen.add(norm(n))));
  }
  return s._ppl;
}

/** An article (articles.js) said to be about nothing in particular. */
export const OTHER_TOPIC = "Other stories";

export function sceneValues(s, kind) {
  switch (kind) {
    case "kinds": return [KIND_LABELS[typeOf(s)] || typeOf(s)];
    case "people": return scenePeople(s);
    case "occasions": return s.occasions;
    case "activities": return s.activities;
    case "topics": { const a = s.article; return a ? [...new Set([a.series, a.subject].filter(Boolean))].concat(a.series || a.subject ? [] : [OTHER_TOPIC]) : []; }
    case "areas": return s.area ? [s.area] : [];
    case "decades": return s.decade ? [s.decade] : [];
    case "years": return s.year ? [String(s.year)] : [];
    case "seasons": { const v = sceneSeason(s); return v ? [v] : []; }
    case "days": return /^\d{4}-\d{2}-\d{2}/.test(String(s.date || "")) ? [s.date.slice(0, 10)] : [];
    case "tapes": return s.tape ? [s.tape] : [];
    case "albums": return ALBUMS_OF.get(keyOf(s)) || [];
    case "mine": return [mineOf(s)].filter(Boolean);
    case "shared": return SHARING.on ? [sharedWith(s), ...SHARING.logins.filter(u => seesIt(u, s)).map(seenBy)] : [];
    case "status": {
      if (itemKind(s) !== "video") return [];  // about labelling the tape videos
      const out = [];
      if (!s.year) out.push("Date unknown");
      else if (s.approximate) out.push("Date approximate");
      if (!s.people.length) out.push("No names yet");
      if ((s.comments || []).length) out.push("Has comments");
      if ((s.edited || []).length) out.push("Edited");
      if (s.blank) out.push("Blank or noise");
      return out;
    }
  }
  return [];
}

// The other forms of a word: "running" also finds "runs" and "ran". The site looks up
// what was said and shown the same way (words.py: keep the two in step).
const PAST = { __proto__: null, ran: "run", swam: "swim", sang: "sing", sung: "sing", rode: "ride", ridden: "ride",
  drove: "drive", threw: "throw", thrown: "throw", caught: "catch", ate: "eat", eaten: "eat",
  fell: "fall", held: "hold", slept: "sleep", danced: "dance", blew: "blow", gave: "give", took: "take" };
// (Words that only look like a form of another.)
const WHOLE = new Set(["evening", "morning", "wedding", "during", "ceiling", "something", "nothing",
  "anything", "everything", "hundred", "sacred", "naked", "wicked"]);

/** Every form of a word worth finding with it, itself first; [] for what has none
 * (a phrase, a number, a short word). */
export function wordForms(term) {
  const word = String(term);
  if (!/^[a-z]{3,}$/.test(word) || WHOLE.has(word)) return [];
  const verb = b => {
    if (b.endsWith("e")) return [b, `${b}s`, `${b}d`, `${b.slice(0, -1)}ing`];
    const long = /[^aeiou][aeiou][bdgklmnprtv]$/.test(b) ? b + b.slice(-1) : b;  // run, running
    return [b, /(?:[sxz]|ch|sh)$/.test(b) ? `${b}es` : `${b}s`, `${long}ed`, `${long}ing`];
  };
  const cut = word.length > 5 && word.endsWith("ing") ? word.slice(0, -3)
    : word.length > 4 && word.endsWith("ed") ? word.slice(0, -2) : "";
  let bases = [PAST[word] || word];
  if (!PAST[word] && cut && /[aeiouy]/.test(cut))
    bases = /(ss|ll|zz)$/.test(cut) ? [cut] : /(.)\1$/.test(cut) ? [cut.slice(0, -1)] : [cut, `${cut}e`];
  else if (!PAST[word] && word.length > 3 && /[^s]s$/.test(word)) bases = [word.slice(0, -1)];
  const past = Object.keys(PAST).filter(p => bases.includes(PAST[p]));
  return [...new Set([word, ...bases.flatMap(verb), ...past])];
}

const FORMS = new Map();
function formsRe(term) {
  if (!FORMS.has(term)) {
    const forms = wordForms(term);
    FORMS.set(term, forms.length ? new RegExp(`\\b(?:${forms.join("|")})\\b`) : null);
  }
  return FORMS.get(term);
}

export function haystack(s) {
  if (!s._hay) {
    s._hay = [s.title, s.description, s.setting, s.location, s.area || "", scenePeople(s).join(" "),
      s.occasions.join(" "), s.activities.join(" "), s.tape ? `tape ${s.tape}` : "",
      (s.comments || []).map(c => c.text).join(" "),
      // Documents: where they came from and their notes ("harbor gazette", "blue folder").
      // Photos: what the family wrote under them.
      s.source || "", s.notes || "", s.caption || ""].join(" \n ").toLowerCase();
  }
  return s._hay;
}

// What was said in a video and what a photo shows (GET /api/search): for each
// word looked up, the ids it was found in and the moment. The search's own text
// match counts them, so they combine with every filter.
export const DEEP = new Map();

// The videos found by what the words of this search mean together, without holding them
// (GET /api/moments): {ids, words}, set by deep.js. Each of those words counts as found there.
export const ALIKE = { ids: new Set(), words: new Set() };

// The documents whose typed text holds this search (GET /api/moments, "written"): {items:
// where, by id, words}, set by deep.js. Each of those words counts as found there.
export const WRITTEN = { items: new Map(), words: new Set() };

/** Whether the search finds this document only by what is written in it, not by its title,
 * its notes or who is in it. (Shown under a heading of their own, library.js.) */
export const onlyWritten = (s, text) => WRITTEN.items.has(s.id) && text.some(t => !told(s, t));

// The photos that look like what was typed (GET /api/moments, "looks"), set by deep.js:
// {ids: their place, the nearest first, words, typed: the occasions and activities that were
// typed}. All of those count as found there: nobody says of a photo what goes on in it.
export const LOOKS = { ids: new Map(), words: new Set(), typed: {} };
const looksIt = (s, kind, want) => LOOKS.ids.has(s.id) && !!LOOKS.typed[kind] && [...want].every(v => LOOKS.typed[kind].has(v));

/** What a picture would show, of what was typed: all but the names, the years and whatever
 * else was understood as a filter; "" when nothing is left, or something is in quotes. */
export function lookOf(typed, parts) {
  if (parts.some(p => p.quoted) || !parts.some(p => SHOWN.has(p.kind))) return "";
  let out = "", from = 0;
  for (const p of parts.filter(p => !SHOWN.has(p.kind)).sort((a, b) => a.start - b.start)) {
    if (p.start > from) out += `${typed.slice(from, p.start)} `;
    from = Math.max(from, p.end);
  }
  const words = (out + typed.slice(from)).trim().split(/\s+/);
  while (words.length && LINKS.has(words[0].toLowerCase())) words.shift();
  while (words.length && LINKS.has(words[words.length - 1].toLowerCase())) words.pop();
  return words.join(" ");
}
const SHOWN = new Set(["text", "occasions", "activities"]);
const LINKS = new Set(["and", "with", "of", "in", "at", "on", "from", "for", "by", "the", "a", "an", "&", ","]);

export const textMatch = (s, term) => told(s, term) || (LOOKS.words.has(term) && LOOKS.ids.has(s.id)) || (WRITTEN.words.has(term) && WRITTEN.items.has(s.id));
function told(s, term) {
  if (ALIKE.words.has(term) && ALIKE.ids.has(s.id)) return true;
  const hay = haystack(s);
  if (hay.includes(term)) return true;
  if (term.length > 3 && term.endsWith("s") && hay.includes(term.slice(0, -1))) return true;
  const forms = formsRe(term);
  if (forms && forms.test(hay)) return true;
  const deep = DEEP.get(term);
  return !!deep && deep.has(s.id);
}
// A word of the search, or the activity that counts for it.
const holds = (s, term, filters) => textMatch(s, term)
  || (!!filters.wider && filters.wider.has(term) && sceneValues(s, "activities").includes(filters.wider.get(term)));

/** Whether a search is worth asking for moments: words that come together with each other
 * or with people, or one that only a few of the things it finds may really show. */
export const wantsMoments = (words, people) => words.length > 0 && (words.length + people.length > 1 || CLOSER.has(words[0]));

/** filters: {kind: Set(values)}, text: [terms]. People must all appear; other kinds: any. */
// Days as a filter: "2019-07-20..2019-07-23" is a stretch of time (a trip),
// "1992..1995" a stretch of years, and "12-24" that day of any year. Something dated
// only to a month or a year is in a stretch of years, but of no day.
function inDays(s, day, want) {
  if (/^\d{4}(\.\.\d{4})?$/.test(want)) return s.year >= +want.slice(0, 4) && s.year <= +want.slice(-4);
  if (!day || (s.date_precision && s.date_precision !== "day")) return false;
  if (/^\d{2}-\d{2}$/.test(want)) return day.slice(5) === want && !s.approximate;
  const [a, b = a] = String(want).split("..");
  return day >= a && day <= b;
}

export function matches(s, filters, text, skip) {
  for (const [kind] of FACETS) {
    if (kind === skip) continue;
    const want = filters[kind];
    if (!want || !want.size || looksIt(s, kind, want)) continue;
    // (An album is its exact name: "Christmas" and "Christmas's" are two albums,
    // and the forgiving spelling of a person's name would make them one.)
    if (kind === "albums") {
      const inside = sceneValues(s, kind);
      if (![...want].some(v => inside.includes(v))) return false;
      continue;
    }
    if (kind === "days") {
      const [day] = sceneValues(s, kind);
      if (![...want].some(v => inDays(s, day, v))) return false;
      continue;
    }
    const have = sceneValues(s, kind).map(norm);
    if (kind === "people") {
      for (const v of want) if (!have.includes(norm(v))) return false;
    } else if (![...want].some(v => have.includes(norm(v)))) return false;
  }
  for (const term of text) if (!holds(s, term, filters)) return false;
  return true;
}

/** What a search shows first, when that is not simply everything that fits it: ``{best,
 * rest, loose}`` (best: groups, the best one first; the page sorts inside each), or null.
 *
 * Little holds every word (loose): the things that fit all the rest it says (who, where,
 * which occasion), those holding most of the words first, and of those the videos where
 * the words and the people come together in one shot. Enough holds every word, or it says
 * nothing else: the videos that have it all in one shot, then the others. What is seen goes
 * before what is only said: someone who says "run" is seldom running. Before all of these,
 * whichever way: the videos where what happens is nearest in meaning (moments with
 * ``like``), one by one.
 *
 * ``words``: the parsed text parts ([{value, quoted}]); one in quotes has to be there.
 * ``moments``: each video's best moment, by id (GET /api/moments). */
export function nearly(pool, filters, words, found, moments = new Map()) {
  const free = words.filter(w => !w.quoted).map(w => w.value);
  const must = words.filter(w => w.quoted).map(w => w.value);
  if (!free.length) return null;
  const loose = found < NEAR_UNDER && ["people", "occasions", "activities", "areas"].some(k => filters[k] && filters[k].size);
  const who = filters.people ? filters.people.size : 0;
  const alike = !must.length && [...moments.values()].some(m => m.like);
  const whole = m => !!m && m.words >= words.length && m.shot.length >= who;
  // (What holds the words themselves goes before what only has the activity counted for one.)
  const wider = !!filters.wider && free.some(t => filters.wider.has(t)), together = alike || [...moments.values()].some(whole);
  if (!loose && !together && !wider) return null;
  const tiers = new Map(), rest = [];
  for (const s of pool) {
    if (!matches(s, filters, loose ? must : must.concat(free))) continue;
    const m = moments.get(s.id), near = alike && !!m && !!m.like, own = free.filter(t => textMatch(s, t)).length;
    const n = loose ? free.filter(t => holds(s, t, filters)).length : near || whole(m) || (wider && own === free.length) ? free.length : 0;
    if (!n && !near) { rest.push(s); continue; }
    const fit = near ? 1e6 * (1 + m.like) : (n + own) * 5000 + (m ? m.words * 1000 + (m.kind === "seen" ? 100 : 0) + m.shot.length * 10 + m.here.length : 0);
    if (!tiers.has(fit)) tiers.set(fit, []);
    tiers.get(fit).push(s);
  }
  if (!loose && (!tiers.size || (!together && !rest.length))) return null;
  return { best: [...tiers.keys()].sort((a, b) => b - a).map(fit => tiers.get(fit)), rest, loose, alike };
}
const NEAR_UNDER = 12;  // fewer finds than this: what nearly fits is shown as well

export const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

/** The day of "2026-03-03 08:30:00+00" in words, as it is written: that is what the clock read
 * where it was taken, whatever its "+00" says. (As a moment, it would be the day before or
 * after on a computer in another part of the world.) "" when it isn't a day. */
export function writtenDay(iso, how) {
  const m = /^(\d{4})-(\d\d)-(\d\d)/.exec(iso || "");
  return m ? new Date(+m[1], +m[2] - 1, +m[3], 12).toLocaleDateString(undefined, how) : "";
}

/** A light row from /api/items as a grid item, with the fields scenes have. */
export function itemRow(r) {
  const date = r.date ? String(r.date).slice(0, 10) : "";
  const year = /^\d{4}/.test(date) ? +date.slice(0, 4) : null;
  let label = date.length >= 10 ? `${MONTHS[+date.slice(5, 7) - 1]} ${+date.slice(8, 10)}, ${date.slice(0, 4)}`
    : date.length === 7 ? `${MONTHS[+date.slice(5, 7) - 1]} ${date.slice(0, 4)}` : (year ? String(year) : "Date unknown");
  if (year && r.approximate) label = `About ${label}`;
  return { ...r, id: r.key, mid: r.id, title: r.title || "", description: r.description || (r.article ? [r.article.deck, r.article.summary, r.article.paper].filter(Boolean).join(" ") : ""), setting: "",
    location: "", area: r.area || null, people: r.people || [], occasions: [], activities: [],
    tape: null, comments: [], edited: [], blank: false, duration: 0, date: date || null,
    taken_at: r.date, year, decade: year ? `${Math.floor(year / 10) * 10}s` : null,
    date_precision: date.length >= 10 ? "day" : date.length === 7 ? "month" : "year",
    approximate: !!r.approximate, date_label: label };
}

// ---- a couple in the family tree, in words and as a mark (pure) ---------------

/** Which mark the tree draws between a couple: "married" (two bars), "partners"
 * (one bar), "divorced" (two strokes through the line), "ended" (one stroke:
 * separated, or a couple with an "until" year) or "" (nothing said yet). */
export function coupleMark(f) {
  if (f.kind === "divorced") return "divorced";
  if (f.kind === "separated" || f.until) return "ended";
  return f.kind === "married" || f.kind === "partners" ? f.kind : "";
}

/** A couple's state in words: "married since 1978", "married 1978, divorced
 * 1991", "a couple" when nothing was said. Years only. */
export function coupleSays(f) {
  const year = v => (/^\d{4}/.exec(String(v || "")) || [""])[0];
  const since = year(f.since), until = year(f.until);
  if (f.kind === "divorced") return [since && `married ${since}`, until ? `divorced ${until}` : "divorced"].filter(Boolean).join(", ");
  if (f.kind === "separated") return [since && `together from ${since}`, until ? `separated ${until}` : "separated"].filter(Boolean).join(", ");
  const base = f.kind === "married" ? "married" : f.kind === "partners" ? "partners" : "a couple";
  if (since && until) return `${base} ${since} to ${until}`;
  return since ? `${base} since ${since}` : until ? `${base} until ${until}` : base;
}

// ---- the separate trees: families nobody has linked to each other (pure) ------

/** The trees among ``people`` ([{id, name}]) and ``families`` ([{id, parents,
 * children: [[id, kind]]}]): each group of people linked to one another, as
 * {ids, size, rep, label, mine}. ``rep`` is whom to draw it around; ``mine`` is the
 * person this login's own family is drawn around ("My family", listed first).
 * A friend's family is called by its couple ("Paul & Nina Frost"), "and family"
 * when there are more of them. */
export function treeGroups(people, families, mine = null) {
  const names = new Map(people.map(p => [p.id, p.name || "Someone"]));
  const root = new Map();
  const find = id => { let r = id; while (root.get(r) !== r) r = root.get(r); root.set(id, r); return r; };
  const members = f => [...f.parents, ...f.children.map(([c]) => c)].filter(id => names.has(id));
  for (const f of families) {
    const ids = members(f);
    for (const id of ids) if (!root.has(id)) root.set(id, id);
    for (const id of ids.slice(1)) root.set(find(id), find(ids[0]));
  }
  const groups = new Map();
  for (const id of root.keys()) {
    const r = find(id);
    if (!groups.has(r)) groups.set(r, { ids: [], fams: [] });
    groups.get(r).ids.push(id);
  }
  for (const f of families) { const ids = members(f); if (ids.length) groups.get(find(ids[0])).fams.push(f); }
  const said = ids => {
    const all = ids.map(id => names.get(id)), words = all.map(n => n.split(/\s+/));
    const last = words[0][words[0].length - 1];
    // A couple of one surname is said once: "Paul & Nina Frost".
    if (all.length === 2 && words.every(w => w.length > 1 && w[w.length - 1] === last))
      return `${words[0].slice(0, -1).join(" ")} & ${all[1]}`;
    return all.join(" & ");
  };
  const out = [...groups.values()].map(g => {
    const ids = g.ids.sort((a, b) => a - b);
    // Called by its largest family: the couple, else one parent, else a child.
    const top = [...g.fams].sort((a, b) => members(b).length - members(a).length || a.id - b.id)[0];
    const heads = top.parents.filter(id => names.has(id)).slice(0, 2);
    const first = heads.length ? heads : members(top).slice(0, 1);
    const own = mine != null && ids.includes(mine);
    return { ids, size: ids.length, rep: own ? mine : first[0], mine: own,
      label: own ? "My family" : said(first) + (ids.length > first.length ? " and family" : "") };
  });
  return out.sort((a, b) => b.mine - a.mine || b.size - a.size || a.label.localeCompare(b.label) || a.rep - b.rep);
}

/** The people someone is directly linked to on the tree, each once: their parents,
 * partners, children, and the brothers and sisters of the same family. Each: {id,
 * rel: "parent" | "partner" | "child" | "sibling" (what they are to ``id``), family,
 * how: how the child of the link belongs ("adopted"...), bare: a brother or sister
 * with no parent known (then being that is a link of its own)}. */
export function treeLinks(families, id) {
  const out = [], seen = new Set([id]);
  const add = (who, rel, f, how = "", bare = false) => {
    if (!seen.has(who)) { seen.add(who); out.push({ id: who, rel, family: f.id, how, bare }); }
  };
  const how = (f, c) => (f.children.find(([x]) => x === c) || [])[1] || "";
  const born = families.filter(f => f.children.some(([c]) => c === id));
  for (const f of born) f.parents.forEach(q => add(q, "parent", f, how(f, id)));
  const own = families.filter(f => f.parents.includes(id));
  for (const f of own) f.parents.forEach(q => add(q, "partner", f));
  for (const f of own) f.children.forEach(([c, k]) => add(c, "child", f, k || ""));
  for (const f of born) f.children.forEach(([c, k]) => add(c, "sibling", f, k || "", !f.parents.length));
  return out;
}

/** What taking someone out of the tree does to everyone else in it: ``alone``, the
 * people linked to nobody but them (who leave the tree with them), and ``apart``, the
 * groups no longer joined to the largest one (each a tree of its own from then on). */
export function treeWithout(families, id) {
  const near = fs => {
    const m = new Map();
    for (const f of fs) {
      const ids = [...f.parents, ...f.children.map(([c]) => c)];
      if (ids.length > 1) for (const a of ids) { if (!m.has(a)) m.set(a, new Set()); ids.forEach(b => m.get(a).add(b)); }
    }
    return m;
  };
  const reach = (m, from) => {
    const seen = new Set([from]), todo = [from];
    while (todo.length) for (const b of m.get(todo.pop()) || []) if (!seen.has(b)) { seen.add(b); todo.push(b); }
    return seen;
  };
  const before = reach(near(families), id);
  const left = near(families.map(f => ({ ...f, parents: f.parents.filter(q => q !== id),
    children: f.children.filter(([c]) => c !== id) })));
  const alone = [], groups = [], done = new Set([id]);
  for (const who of before) {
    if (done.has(who)) continue;
    if (!left.has(who)) { alone.push(who); continue; }
    const group = [...reach(left, who)];
    group.forEach(x => done.add(x));
    groups.push(group);
  }
  return { alone, apart: groups.sort((a, b) => b.length - a.length).slice(1) };
}

// ---- Home's rows: how many cards, and where an arrow takes the row (pure) ----

/** How many whole cards fit in a Home row ``width`` px wide, none narrower than
 * ``min`` (never fewer than two). */
export function cardsAcross(width, gap = 12, min = 200) {
  return Math.max(2, Math.floor((width + gap) / (min + gap)));
}

/** Where a row should be after one press. ``starts`` and ``sizes``: where each
 * card begins (from the row's start) and how wide it is; ``at``: where the row
 * is now; ``width``: how much it shows. Forward: the first card that isn't whole
 * in view moves to the start. Back: as far back as still shows the card just
 * before the present first one. Always a card's start: none is cut on the left. */
export function stepTo(starts, sizes, at, width, dir) {
  if (!starts.length) return 0;
  if (dir > 0) {
    const i = starts.findIndex((x, k) => x + sizes[k] > at + width + 1);
    return i < 0 ? at : starts[i];
  }
  let first = starts.findIndex(x => x >= at - 1);  // the first card whole in view
  if (first < 0) first = starts.length - 1;
  if (first === 0) return 0;
  const end = starts[first - 1] + sizes[first - 1];  // the card before it ends here
  return starts[starts.findIndex(x => end - x <= width + 1)];
}

/** Who a face in a video could be, most likely first, ``most`` at the most:
 * {hint, names: [{name, note}]}. The site's own suggestion (``hint``), the name the
 * face has now, the people already in this video (its People and the names on its
 * faces, ``onFaces``), then the people most often on this tape and on the videos at
 * large. Never a pet, nor someone born after the video was filmed (three years'
 * grace for an estimated date; a placeholder date says nothing), wherever the name
 * came from: only the name the face already has is kept as it is. ``known`` is the
 * People list's named people ({name, pet, born}); a name it lacks is let through. */
export function faceNames({ suggest = null, current = null, scene, onFaces = [], scenes = [], known = [], most = 9 }) {
  const key = name => name.toLowerCase();
  const who = new Map(known.map(p => [key(p.name), p]));
  const year = scene.year && scene.date_precision !== "guess" ? scene.year + (scene.approximate ? 3 : 0) : null;
  const fits = name => {
    const p = who.get(key(name));
    return !p || !(p.pet || (year && p.born && +p.born > year));
  };
  const tape = new Map(), all = new Map();
  for (const o of scenes) for (const p of o.people) {
    all.set(p, (all.get(p) || 0) + 1);
    if (o.tape === scene.tape) tape.set(p, (tape.get(p) || 0) + 1);
  }
  const others = [...all.keys()]
    .sort((a, b) => (tape.get(b) || 0) - (tape.get(a) || 0) || all.get(b) - all.get(a) || a.localeCompare(b));
  const hint = suggest && !current && fits(suggest) ? suggest : null;
  const names = [], seen = new Set();
  const add = (name, note, always = false) => {
    if (!name || seen.has(key(name)) || names.length >= most || !(always || fits(name))) return;
    seen.add(key(name));
    const p = who.get(key(name));
    names.push({ name, note, id: p && Number.isInteger(p.id) ? p.id : null });
  };
  add(hint, "looks like them");
  add(current, "", true);
  scene.people.forEach(p => add(p, "in this video"));
  onFaces.forEach(p => add(p, "in this video"));
  others.forEach(p => add(p, tape.get(p) ? "on this tape" : ""));
  return { hint, names };
}

/** Videos, photos and documents dated this day of the year (the exact day known,
 * in an earlier year), or within three days of it when the day itself has nothing:
 * {list, exact}. A few from each year, videos first, so one holiday's 80 photos
 * don't fill the row. */
export function onThisDay(all, today, perYearMost = 3, most = 18) {
  const dated = all.filter(x => x.year && !x.approximate && x.date_precision === "day"
    && /^\d{4}-\d{2}-\d{2}/.test(String(x.date || "")) && x.year < today.getFullYear());
  const dayOf = (m, d) => Math.round((Date.UTC(2000, m - 1, d) - Date.UTC(2000, 0, 1)) / 864e5);
  const now = dayOf(today.getMonth() + 1, today.getDate());
  const gap = x => {
    const d = Math.abs(dayOf(+x.date.slice(5, 7), +x.date.slice(8, 10)) - now);
    return Math.min(d, 366 - d);
  };
  let list = dated.filter(x => gap(x) === 0), exact = true;
  if (!list.length) { list = dated.filter(x => gap(x) <= 3); exact = false; }
  const video = x => itemKind(x) === "video" ? 0 : 1;
  list.sort((a, b) => a.year - b.year || video(a) - video(b) || gap(a) - gap(b));
  const perYear = new Map(), out = [];
  for (const x of list) {
    const n = perYear.get(x.year) || 0;
    if (n < perYearMost) { perYear.set(x.year, n + 1); out.push(x); }
  }
  return { list: out.slice(0, most), exact };
}

/** What kind of place an address is. A change of place is a new step for Back;
 * a change inside one (the tree drawn around someone else, the next photo) is not. */
/** A date as a family member types it, as the site keeps it: a year ("1967"), a
 * month ("1967-05") or a day ("1967-05-17"). Reads 1967, 1967-5-17, 5/17/1967
 * (month first), 5/1967, May 1967, May 17, 1967 and 17 May 1967; "about", "around",
 * "c." or "~" in front sets ``about``. {date: "", about: false} for nothing typed;
 * null when it can't be read. */
export function partialDate(text) {
  let t = String(text || "").trim().toLowerCase();
  if (!t) return { date: "", about: false };
  const about = /^(about|around|approx\.?|circa|ca?\.?|~)\s*/.exec(t);
  if (about) t = t.slice(about[0].length);
  const pad = n => String(n).padStart(2, "0");
  const make = (y, m, d) => {
    y = +y; m = m == null ? null : +m; d = d == null ? null : +d;
    if (!(y >= 1000 && y <= 2999) || (m != null && !(m >= 1 && m <= 12))) return null;
    if (d != null && (!(d >= 1) || d > new Date(y, m, 0).getDate())) return null;
    return { date: `${y}${m != null ? "-" + pad(m) : ""}${d != null ? "-" + pad(d) : ""}`, about: !!about };
  };
  const months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
  const month = w => { const i = months.indexOf(w.slice(0, 3)); return i < 0 || (w.length > 3 && !"january february march april may june july august september october november december".split(" ")[i].startsWith(w.replace(/\.$/, ""))) ? null : i + 1; };
  let m;
  if ((m = /^(\d{4})$/.exec(t))) return make(m[1]);
  if ((m = /^(\d{4})-(\d{1,2})(?:-(\d{1,2}))?$/.exec(t))) return make(m[1], m[2], m[3]);
  if ((m = /^(\d{1,2})[/.](\d{1,2})[/.](\d{4})$/.exec(t))) return make(m[3], m[1], m[2]);
  if ((m = /^(\d{1,2})[/.](\d{4})$/.exec(t))) return make(m[2], m[1]);
  if ((m = /^([a-z]+)\.?,?\s+(\d{4})$/.exec(t)) && month(m[1])) return make(m[2], month(m[1]));
  if ((m = /^([a-z]+)\.?\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})$/.exec(t)) && month(m[1])) return make(m[3], month(m[1]), m[2]);
  if ((m = /^(\d{1,2})(?:st|nd|rd|th)?\.?\s+([a-z]+)\.?,?\s+(\d{4})$/.exec(t)) && month(m[2])) return make(m[3], month(m[2]), m[1]);
  return null;
}

/** The Manage page's tabs, as an address names them (``view``): one place. */
export const MANAGE_TABS = ["sharing", "logins", "server"];

export function sigOf(p) {
  // Home, or the library (asked for by name, a search or any filter) behind it.
  // (The library as a map is a place of its own: Back goes from the map to the grid.)
  // (So are one's own things: they have a tab of their own.)
  // (And one album, or stack of documents: Back goes from it to where it was picked.)
  const base = p.has("map") ? "map" : p.has("mine") ? "mine" : p.getAll("albums").length === 1 ? "album:" + p.get("albums")
    : p.has("lib") || p.get("q") || FACETS.some(([k]) => p.has(k)) ? "library" : "home";
  const place = MANAGE_TABS.includes(p.get("view")) ? "manage" : p.get("view") === "changes" ? "changes" : p.get("view") === "extras" ? "extras" : p.get("view") === "help" ? "help" : ["add", "deleted", "who-sees", "who-am-i"].includes(p.get("view")) ? p.get("view") : p.has("tree") ? "tree" : p.has("tape") ? "tape:" + p.get("tape")
    : p.has("person") ? "person:" + p.get("person") : p.has("group") ? "group:" + p.get("group")
    : p.get("view") === "loose" ? "loose" : ["people", "faces"].includes(p.get("view")) ? p.get("view")
    // (A movie's page, and something playing on it: Back closes the player first.)
    : p.has("movie") ? "movie:" + p.get("movie") + (p.has("play") ? "|play" : "")
    // (Another season of a show is the same place.)
    : p.has("show") ? "show:" + p.get("show") + (p.has("play") ? "|play" : "")
    : p.get("view") === "movies" ? "movies" : p.get("view") === "tv" ? "tv" : p.get("view") === "discs" ? "discs" : base;
  return place + (p.has("item") ? "|item" : "") + (p.has("sees") ? "|sees" : "") + (p.has("addto") ? "|addto" : "") + (p.has("filters") ? "|filters" : "");
}

/** The episode after ``episode`` in a show's ``episodes`` (in order, as the server gives
 * them), or null: specials follow specials, and one in the same file was seen with it. */
export function episodeAfter(episodes, episode) {
  const file = e => e.shares || e.id;
  return episodes.slice(episodes.findIndex(e => e.id === episode.id) + 1)
    .find(e => !e.season === !episode.season && file(e) !== file(episode)) || null;
}

/** Where someone stopped in something that plays, as the server keeps it (seconds;
 * ``watched`` by the server's own rule, store.watched). */
export function spotOf(at, of) {
  const position = Math.round(at), duration = Math.round(of);
  return { position, duration, updated_at: Date.now() / 1000,
    watched: duration - position <= Math.min(15, duration * 0.05) || position >= duration * 0.97 };
}

// What a movie file's codecs are called in a browser's own words. A kind that is not
// here is simply tried, and so is every container (the file's ``playable`` is about
// Apple TV: some browsers play what it can't).
const VIDEO_AS = [[/^(h\.?264|x264|avc)/, "avc1.640028"], [/^(h\.?265|x265|hevc)/, "hvc1.1.6.L120.90"],
  [/^av1/, "av01.0.08M.08"], [/^vp9/, "vp09.00.40.08"]];
const AUDIO_AS = [[/^(eac3|e-ac-3)/, "ec-3"], [/^(ac3|ac-3)/, "ac-3"], [/^aac/, "mp4a.40.2"], [/^alac/, "alac"],
  [/^dts/, "dtsc"], [/^truehd/, "mlpa"], [/^opus/, "opus"], [/^flac/, "flac"]];

/** What keeps a browser (``canPlay``: its canPlayType) from playing a movie's file:
 * "picture", "sound", or "" when nothing should. */
export function playsHere(file, canPlay) {
  const lacks = (kinds, codec, type) => {
    const known = kinds.find(([re]) => re.test(String(codec || "").trim().toLowerCase()));
    return !!known && !canPlay(`${type}/mp4; codecs="${type === "video" && file.hdr && known[1].startsWith("hvc1") ? "hvc1.2.4.L120.90" : known[1]}"`);
  };
  return lacks(VIDEO_AS, file.video, "video") ? "picture" : lacks(AUDIO_AS, file.audio, "audio") ? "sound" : "";
}

/** Which address of a movie's stream (``stream`` in /api/media/movie/<id>) a browser can
 * play (``can(type)``): the HEVC versions, else the H.264 one, else "". */
export function streamFor(stream, can) {
  if (!stream || stream.state !== "ready") return "";
  const fits = list => list.length > 0 && can(`video/mp4; codecs="${list[0].codecs}"`);
  return fits(stream.qualities) ? stream.src
    : stream.compatible_src && fits(stream.compatible) ? stream.compatible_src : "";
}

/** Which subtitles a film starts with: the number of the ones in the viewer's language
 * (``viewer``, as "en-US") when its soundtrack is in another, else the ones only for what
 * is said in another language than the film's, else -1. ``words``: its subtitles as
 * [{lang, forced}]. */
export function subtitlesFor(sound, words, viewer) {
  const mine = forced => words.findIndex(w => !!w.forced === forced && langOf(w.lang) === langOf(viewer));
  if (!langOf(viewer)) return -1;
  const full = langOf(sound) && langOf(sound) !== langOf(viewer) ? mine(false) : -1;
  return full >= 0 ? full : mine(true);
}

/** "fr" for "fr-CA", "fra" and "fre" (what a disc's file says). */
function langOf(tag) {
  try { return Intl.getCanonicalLocales(String(tag || ""))[0].split("-")[0].replace("und", ""); } catch { return ""; }
}

/** The film's own sound among a browser's ``tracks`` ([{label, kind}]): the one called
 * ``name`` (what the stream says is its own), else the first marked as the main one, else
 * the first, and a commentary only when there is nothing else. */
export function filmSound(tracks, name) {
  const own = t => !["commentary", "descriptions", "alternative"].includes(t.kind);
  const quiet = t => !/\bcommentary\b/i.test(t.label || "");
  for (const fits of [t => name && t.label === name, t => t.kind === "main" && quiet(t),
    t => own(t) && quiet(t), quiet]) {
    const n = tracks.findIndex(fits);
    if (n >= 0) return n;
  }
  return 0;
}

/** Whether a browser's subtitles are only for the parts in another language: Safari may
 * say so, else their name does, or the stream's ``rows`` ([{name, forced}]). */
export function isForced(track, rows) {
  return track.kind === "forced" || /\bforced\b/i.test(track.label || "")
    || (rows || []).some(r => r.forced && r.name === track.label);
}

/** Whether a disc (discs.js) is what was typed: every word in its title, year, disc or season. */
export function discMatches(d, q) {
  const plain = t => String(t).normalize("NFD").replace(/[\u0300-\u036f'’]/g, "").toLowerCase();
  const all = plain([d.title, d.year || "", d.disc, d.season != null ? `season ${d.season}` : ""].join(" "));
  return plain(q).split(/\s+/).every(w => all.includes(w));
}

// ---- files chosen for the library (uploads.js) ------------------------------------

const VIDEO_FILE = /\.(mkv|mp4|m4v|mov|avi|ts|m2ts|webm)$/i;
const ROW_WORDS = [["bloopers", /\b(bloopers?|outtakes?|gag reel)\b/i], ["deleted", /\b(deleted|alternate|extended) (scenes?|ending)\b/i],
  ["trailers", /\b(trailers?|teasers?|tv spots?)\b/i], ["documentaries", /\b(documentary|making of|behind the scenes|featurettes?|interviews?)\b/i]];

/** The season and episodes a file's name says ("S01E02", "S01E02E03", "1x02"), or null. */
export function episodeOf(name) {
  const m = /(?:^|[^a-z0-9])s(\d{1,2})[ ._-]?e(\d{1,3})((?:[ ._-]?e\d{1,3})*)(?!\d)/i.exec(name);
  if (m) return { season: +m[1], episodes: [+m[2], ...(m[3].match(/\d+/g) || []).map(Number)] };
  const x = /(?:^|[^a-z0-9])(\d{1,2})x(\d{2,3})(?!\d)/i.exec(name);
  return x ? { season: +x[1], episodes: [+x[2]] } : null;
}

/** What an upload says about its episodes: ["S3 E2 · High Water", ...], a few of many. ``names``:
 * the show's episodes ([{season, episode, title}]), once they are known. */
export function episodeLines(files, names = []) {
  const title = (season, episode) => (names.find(e => e.season === season && e.episode === episode) || {}).title;
  const lines = files.filter(f => f.part === "episode").map(f => {
    const code = f.season ? `S${f.season} ${f.episodes.map(e => `E${e}`).join(" & ")}` : `Special ${f.episodes.join(" & ")}`;
    return [code, f.episodes.map(e => title(f.season, e)).filter(Boolean).join(" / ")].filter(Boolean).join(" · ");
  });
  return lines.length > 5 ? [...lines.slice(0, 4), `and ${lines.length - 4} more`] : lines;
}

/** What chosen files look like: {kind, name, files}. ``chosen``: [{path, size}], the path as
 * the folder picker gives it. ``name``: what to search for. The biggest file is the movie,
 * the others its disc's extras; files that say an episode are a show's. */
export function uploadPlan(chosen) {
  const files = chosen.map((f, at) => ({ at, size: f.size, name: f.path.split("/").pop(), folders: f.path.split("/").slice(0, -1) }))
    .filter(f => VIDEO_FILE.test(f.name) && !f.name.startsWith(".") && f.size > 0)
    .sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
  if (!files.length) return { kind: "movie", name: "", files: [] };
  const inside = files.filter(f => !f.folders.some(d => /^extras$/i.test(d)));
  const main = (inside.length ? inside : files).reduce((a, b) => b.size > a.size ? b : a);
  const kind = files.some(f => episodeOf(f.name)) ? "tv" : "movie";
  const folder = main.folders.find(d => !/^(season|disc|disk)\b/i.test(d));
  const row = f => {
    const stem = f.name.replace(VIDEO_FILE, "");
    // (A name that only counts says nothing: it stays to be named.)
    const title = /^\W*(extra|title|t)?[ _-]*\d*\W*$/i.test(stem) ? "" : stem.replace(/_/g, " ").trim();
    return { title, row: (ROW_WORDS.find(([, words]) => words.test(title)) || ["more"])[0] };
  };
  const out = files.map(f => ({ at: f.at, name: f.name, size: f.size, ...(kind === "tv"
    ? { part: "episode", season: null, episodes: [], ...episodeOf(f.name) }
    : f === main ? { part: "movie" } : { part: "extra", ...row(f) }) }));
  return { kind, name: folder || main.name, files: kind === "tv" ? out : out.sort((a, b) => (b.part === "movie") - (a.part === "movie")) };
}
