"""Home's rows are paged, not dragged: whole cards only, and an arrow at each end
that has more (a row that only moves by its scroll bar is hard to
use, and Home sat in a narrow column on a wide screen)."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parents[1] / "src/homevideo/site/static"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_a_row_shows_whole_cards_and_an_arrow_moves_it_by_whole_cards():
    script = """
const {cardsAcross, stepTo} = await import(process.argv[1]);
// Twelve cards of 220 px, 12 px apart, in a row that shows 940 px (four of them).
const starts = Array.from({length: 12}, (_, i) => i * 232), sizes = starts.map(() => 220);
const end = 12 * 232 - 12 - 940;  // as far as the row goes
const walk = [0];
for (let i = 0; i < 4; i++) walk.push(Math.min(end, stepTo(starts, sizes, walk.at(-1), 940, 1)));
const back = [end];
for (let i = 0; i < 4; i++) back.push(stepTo(starts, sizes, back.at(-1), 940, -1));
// Faces of different widths, the row stopped between two of them.
const fs = [0, 100, 180, 300, 420, 500], fw = [90, 70, 110, 110, 70, 90];
console.log(JSON.stringify({
  across: [1860, 1460, 1010, 670, 366, 100].map(w => cardsAcross(w)),
  faces: cardsAcross(1010, 14, 92),
  fills: [1860, 1010, 670].map(w => { const n = cardsAcross(w); return (w - (n - 1) * 12) / n >= 200; }),
  walk, back,
  none: [stepTo([], [], 0, 500, 1), stepTo([0], [220], 0, 500, 1), stepTo([0], [220], 0, 500, -1)],
  odd: [stepTo(fs, fw, 0, 250, 1), stepTo(fs, fw, 240, 250, -1), stepTo(fs, fw, 340, 250, -1)],
}));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(STATIC / "js/search.js")],
                         capture_output=True, text=True, check=True)
    out = json.loads(res.stdout)
    assert out["across"] == [8, 6, 4, 3, 2, 2]  # never fewer than two
    assert out["faces"] == 9
    assert out["fills"] == [True, True, True]  # and none narrower than 200 px
    # Forward: a page of four at a time, then what is left; never past the end.
    assert out["walk"] == [0, 928, 1832, 1832, 1832]
    # Back from the end: every stop is a card's start, a page at a time, down to 0.
    assert out["back"] == [1832, 928, 0, 0, 0]
    assert all(x % 232 == 0 for x in out["back"][1:])
    assert out["none"] == [0, 0, 0]
    # Forward from 0 (250 px shows two whole faces): the third moves to the start.
    # Back from between two faces: the page ends with the face before the first
    # whole one in view.
    assert out["odd"] == [180, 100, 180]


def test_home_rows_have_no_scroll_bar_and_home_uses_the_whole_width():
    css = (STATIC / "app.css").read_text()
    home = next(line for line in css.splitlines() if line.startswith(".homepage {"))
    assert "max-width" not in home
    row = css[css.index(".hrow {"):css.index(".hrow .hcard")]
    assert "scrollbar-width: none" in row and "var(--hn" in row
    assert ".hrow::-webkit-scrollbar, .hfaces::-webkit-scrollbar { display: none; }" in css
    js = (STATIC / "js/home.js").read_text()
    assert 'data-home-step="-1"' in js and 'data-home-step="1"' in js
