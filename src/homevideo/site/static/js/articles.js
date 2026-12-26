// articles.js: articles somebody wrote for the papers: a series in its order, what one is about, its own text.
// Pure (no page needed): tests/test_site_articles.py runs it with Node.
//
// An article is a document with ``article`` ({paper, page, author, deck, subject, summary,
// series, part, award, warning, links}: site/articles.py). Everything else about it is as
// with any document: it stands in a stack (stacks.js), is found and opens the same way.

const byDate = (a, b) => (a.date || "9999").localeCompare(b.date || "9999") || (a.article.part || 0) - (b.article.part || 0) || a.mid - b.mid;
const byPart = (a, b) => (a.article.part || 999) - (b.article.part || 999) || byDate(a, b);

/** The stories of a series, in its order, whoever wrote them. */
export const seriesOf = (items, series) => (series ? items.filter(x => x.article && x.article.series === series).sort(byPart) : []);

/** An article's text file: the story, and the captions of what was printed with it. */
export function articleText(text) {
  const [story, captions = ""] = String(text || "").split(/^[ \t]*pictures in the paper[ \t]*$/im);
  return { story: story.trim(), captions: captions.split("\n").map(x => x.trim()).filter(Boolean) };
}
