"""How a couple is (or was) together shows on the tree, and is said there.
A dashed line between two cards 22 px apart was easy to miss, and the setting sat on a
person's page under Edit, in "Add a relative"."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).parents[1] / "src/homevideo/site/static"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_a_couple_in_words_and_as_a_mark():
    script = """
const {coupleMark, coupleSays} = await import(process.argv[1]);
const cases = [
  {kind: ""}, {kind: "married"}, {kind: "partners"}, {kind: "divorced"}, {kind: "separated"},
  {kind: "married", since: "1978"}, {kind: "married", since: "1978-06-01", until: "1991"},
  {kind: "divorced", since: "1978", until: "1991"}, {kind: "divorced", until: "1991-04"},
  {kind: "separated", since: "1990"}, {kind: "partners", until: "2010"}, {kind: "", since: "1971"},
];
console.log(JSON.stringify(cases.map(f => [coupleMark(f), coupleSays(f)])));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(STATIC / "js/search.js")],
                         capture_output=True, text=True, check=True)
    assert json.loads(res.stdout) == [
        ["", "a couple"], ["married", "married"], ["partners", "partners"],
        ["divorced", "divorced"], ["ended", "separated"],
        ["married", "married since 1978"],
        ["ended", "married 1978 to 1991"],  # an "until" year: it ended
        ["divorced", "married 1978, divorced 1991"], ["divorced", "divorced 1991"],
        ["ended", "together from 1990, separated"], ["ended", "partners until 2010"],
        ["", "a couple since 1971"],
    ]


def test_the_tree_has_a_mark_for_every_kind_of_couple_and_says_div():
    js = (STATIC / "js/tree.js").read_text()
    paths = js[js.index("const MARK_PATHS = {"):js.index("function coupleNames")]
    for mark in ("married", "partners", "divorced", "ended", '""'):
        assert f"{mark}:" in paths
    assert ">div.</b>" in js and ">sep.</b>" in js
    # The mark is a button the tree's own handler answers, and saving goes the
    # way a person's page saves a couple.
    assert 'data-t-couple="${f.id}"' in js and 'action: "couple"' in js
