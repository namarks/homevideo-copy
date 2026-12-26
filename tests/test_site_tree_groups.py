"""The separate trees on the Family trees page: your own family's, and one for each
family nobody has linked to it (a married couple of friends). ``treeGroups`` in
static/js/search.js works them out; the browser test walks the page."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "src/homevideo/site/static"


def groups(people, families, mine=None):
    script = """
const {treeGroups} = await import(process.argv[1]);
const [people, families, mine] = JSON.parse(process.argv[2]);
console.log(JSON.stringify(treeGroups(people, families, mine)));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(STATIC / "js/search.js"),
                          json.dumps([people, families, mine])],
                         capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


def person(pid, name):
    return {"id": pid, "name": name}


def fam(fid, parents, children=()):
    return {"id": fid, "kind": "", "parents": list(parents), "children": [[c, ""] for c in children]}


PEOPLE = [person(1, "Walt Calloway"), person(2, "Josephine Calloway"), person(3, "Ben Calloway"),
          person(4, "Tabitha Finch"), person(5, "Paul Frost"), person(6, "Nina Frost"),
          person(7, "Lou Coach"), person(8, "Pat Neighbor"), person(9, "Kim Coach"),
          person(10, "Ann"), person(11, "Bo")]
FAMILIES = [fam(1, [1, 2], [3]), fam(2, [3, 4]), fam(3, [5, 6]), fam(4, [7, 8], [9]), fam(5, [], [10, 11])]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_each_family_nobody_linked_is_a_tree_of_its_own():
    got = groups(PEOPLE, FAMILIES, mine=3)
    assert [(g["label"], g["size"], g["rep"], g["mine"]) for g in got] == [
        ("My family", 4, 3, True),  # the login's own, first, drawn around them
        ("Lou Coach & Pat Neighbor and family", 3, 7, False),
        ("Ann and family", 2, 10, False),  # two siblings, no parent known
        ("Paul & Nina Frost", 2, 5, False),  # one surname is said once
    ]
    assert got[0]["ids"] == [1, 2, 3, 4]
    assert sorted(i for g in got for i in g["ids"]) == list(range(1, 12))


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_one_family_is_one_tree_and_people_the_login_may_not_see_are_left_out():
    assert [g["label"] for g in groups(PEOPLE[:4], FAMILIES[:2], mine=1)] == ["My family"]
    assert groups([], [], None) == []
    # A family row can name someone the tree did not send (never happens after the
    # server's own filter, but the page must not trip over it).
    got = groups(PEOPLE[:3], [fam(1, [1, 2], [3]), fam(2, [3, 4])], mine=None)
    assert [(g["label"], g["ids"]) for g in got] == [("Walt & Josephine Calloway and family", [1, 2, 3])]
    # Someone with no name yet still has a place.
    got = groups([person(1, None), person(2, "Bea Lee")], [fam(1, [1, 2])])
    assert got[0]["label"] == "Someone & Bea Lee"


def pure(call, *args):
    script = f"""
const m = await import(process.argv[1]);
console.log(JSON.stringify(m.{call}(...JSON.parse(process.argv[2]))));
"""
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(STATIC / "js/search.js"),
                          json.dumps(args)], capture_output=True, text=True, check=True)
    return json.loads(res.stdout)


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_links_of_one_person_each_once_with_what_the_other_is():
    families = [fam(1, [1, 2], [3, 10]), fam(2, [3, 4], [5]), fam(3, [], [4, 6])]
    families[1]["children"] = [[5, "adopted"]]
    assert [(e["id"], e["rel"], e["how"], e["bare"]) for e in pure("treeLinks", families, 3)] == [
        (1, "parent", "", False), (2, "parent", "", False), (4, "partner", "", False),
        (5, "child", "adopted", False), (10, "sibling", "", False)]
    # A brother or sister with no parent known is a link of its own.
    assert [(e["id"], e["rel"], e["bare"]) for e in pure("treeLinks", families, 6)] == [(4, "sibling", True)]
    assert pure("treeLinks", families, 99) == []


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_what_taking_someone_out_does_to_the_others():
    # 1 + 2 have 3; 3 + 4 have 5; 4's brother is 6 (no parents known); 7 + 8 are friends.
    families = [fam(1, [1, 2], [3]), fam(2, [3, 4], [5]), fam(3, [], [4, 6]), fam(4, [7, 8])]
    assert pure("treeWithout", families, 5) == {"alone": [], "apart": []}  # added by accident
    # Without 3 the grandparents are a tree apart from 4, 5 and 6.
    gone = pure("treeWithout", families, 3)
    assert gone["alone"] == [] and [sorted(g) for g in gone["apart"]] == [[1, 2]]
    assert pure("treeWithout", families, 4) == {"alone": [6], "apart": []}  # linked to nobody else
    assert pure("treeWithout", families, 7) == {"alone": [8], "apart": []}
    assert pure("treeWithout", families, 99) == {"alone": [], "apart": []}
