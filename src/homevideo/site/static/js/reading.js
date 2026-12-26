// reading.js: how a document is laid out to read: its words split into languages, pages and notes.
// Pure (no page needed): tests/test_site_reading.py runs it with Node.
//
// A typed transcription or translation is a PDF (or text file) with headings on lines of
// their own: "Summary", "English translation", "Italian transcription", "Translator's notes".
// "[page 2]" (or "[p. 2]") in it says which page of the scan the words after
// it are on. Without marks the words simply stand beside all the pages.

const HEADS = [
  ["summary", /^summary$/i],
  ["words", /^(?:([\p{L}]+) )?(translation|transcription)(?: \([^)]*\))?$/iu],
  ["notes", /^(?:translator|transcriber)['’]s notes$/i],
];
const PAGE = /\[(?:page|p\.|página|pagina|seite)\s*(\d{1,4})\]/gi;

const paras = text => text.split("\n").map(x => x.trim()).filter(Boolean);

/** The pages of some words: [{page, paras}], page null for words before (or without) a mark. */
export function pagesOf(text) {
  const out = [];
  let from = 0, page = null;
  const put = to => { const list = paras(text.slice(from, to)); if (list.length || page != null) out.push({ page, paras: list }); };
  for (const m of text.matchAll(PAGE)) { put(m.index); page = +m[1]; from = m.index + m[0].length; }
  put(text.length);
  // (What stands above the first mark, such as a date or a remark, belongs to that page.)
  if (out.length > 1 && out[0].page == null) { out[1].paras.unshift(...out[0].paras); out.shift(); }
  return out;
}

/** A typed file's words under their headings: {summary, parts, notes}, or null when it has
 * no translation or transcription. parts: [{label, pages}], the translation first. */
export function wordsOf(text) {
  const found = [];
  for (const line of String(text || "").split("\n")) {
    const t = line.trim();
    let head = null;
    for (const [kind, rx] of HEADS) {
      const m = rx.exec(t);
      // (Each heading counts once, and a summary only above the words: further down it is part of them.)
      if (!m || found.some(f => f.key === t.toLowerCase()) || (kind === "summary" && found.length)) continue;
      head = { kind, key: t.toLowerCase(), lang: m[1] || "", translated: /^translation$/i.test(m[2] || ""), lines: [] };
    }
    if (head) found.push(head); else if (found.length) found[found.length - 1].lines.push(line);
  }
  const words = found.filter(f => f.kind === "words");
  if (!words.length) return null;
  const of = kind => (found.find(f => f.kind === kind) || { lines: [] }).lines.join("\n");
  const title = x => x && x[0].toUpperCase() + x.slice(1);
  return {
    summary: paras(of("summary")).join(" "),
    parts: words.sort((a, b) => b.translated - a.translated)
      .map(f => ({ label: title(f.lang) || (f.translated ? "Translation" : "Original"), pages: pagesOf(f.lines.join("\n")) })),
    notes: paras(of("notes")).map(p => p.replace(/^[•*-]\s*/, "")),
  };
}

/** A document's notes: lines such as "From: a pen friend" at the top as facts, a "Summary:"
 * as the summary, who is mentioned as a list, and whatever else there is. */
export function notesOf(notes) {
  const facts = [], people = [], rest = [];
  let summary = "", top = true;
  for (const line of String(notes || "").split("\n")) {
    const m = /^(\p{Lu}[\p{L} ]{1,24}): (.+)$/u.exec(line.trim());
    if (m && m[1] === "Summary" && !summary) { summary = m[2]; top = false; continue; }
    if (top && m && m[1] === "People mentioned") {
      for (const p of m[2].split(/;(?![^(]*\))/)) {
        const [, name, who] = /^\s*(.*?)\s*(?:\((.*)\))?\s*$/.exec(p);
        if (name) people.push({ name, who: who || "" });
      }
    } else if (top && m) facts.push([m[1], m[2]]);
    else { if (line.trim()) top = false; rest.push(line); }
  }
  return { facts, people, summary, rest: rest.join("\n").trim() };
}

/** The rows of the reading page: each some pages of the scan beside the words on them.
 * ``count``: how many pages the scan has; ``pages``: of one language (``pagesOf``). */
export function rowsOf(count, pages) {
  const all = Array.from({ length: count }, (_, i) => i + 1);
  if (!pages || !pages.length) return all.map(p => ({ scan: [p], paras: [] }));
  if (pages.length === 1 && pages[0].page == null) return [{ scan: all, paras: pages[0].paras }];
  // (Marks that only go up may leave pages out: those go with the words that began before them.)
  const last = i => (pages[i + 1] ? pages[i + 1].page - 1 : count);
  if (pages.every((p, i) => p.page != null && (!i || p.page > pages[i - 1].page))) {
    return pages.map(({ page, paras: list }, i) => ({ scan: all.slice(i ? page - 1 : 0, Math.max(last(i), 0)), page, paras: list }));
  }
  // (In the order of the words: a folded sheet is often scanned out of order. A page nobody
  // typed follows, and words on a page the scan doesn't have stand alone.)
  const seen = new Set();
  const rows = pages.map(({ page, paras: list }) => {
    const here = page != null && page <= count && !seen.has(page) ? [page] : [];
    here.forEach(p => seen.add(p));
    return { scan: here, page, paras: list };
  });
  return rows.concat(all.filter(p => !seen.has(p)).map(p => ({ scan: [p], page: p, paras: [] })));
}
