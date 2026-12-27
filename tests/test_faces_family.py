"""Details on a person and the family tree in faces.db."""

import pytest

from homevideo.faces.store import FaceStore


@pytest.fixture
def store(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        ids = {n: s.person_id(db, n, "t") for n in
               ("Kid", "Mum", "Dad", "Aunt", "Gran", "Cousin", "Rex", "Step")}
    return s, ids


def test_details_save_merge_and_undo(store):
    s, p = store
    batch = s.set_person_info(p["Mum"], {"born": "1967", "born_approx": True, "sex": "f",
                                         "full_name": "Mum Example"}, "ben")
    info = s.person_info(p["Mum"])
    assert info["born"] == "1967" and info["born_approx"] == 1 and info["sex"] == "F"
    assert s.birth_years() == {p["Mum"]: {"born": "1967", "approx": True}}
    with pytest.raises(ValueError):
        s.set_person_info(p["Mum"], {"born": "May 1967"}, "ben")
    s.set_person_info(p["Rex"], {"kind": "pet", "born": "2015"}, "ben")
    assert p["Rex"] not in s.birth_years()  # pets aren't aged like people
    # Someone set aside as not family is still a person with a birth year.
    mark = s.set_person_info(p["Mum"], {"kind": "friend"}, "ben")
    assert s.birth_years() == {p["Mum"]: {"born": "1967", "approx": True}}
    s.undo(mark, "ben")
    assert s.person_info(p["Mum"])["kind"] == "person"
    # A merged-away person's details fill in for the person they were merged into.
    s.set_person_info(p["Step"], {"nickname": "Stepper"}, "ben")
    s.merge_people(p["Step"], p["Dad"], "ben")
    assert s.person_info(p["Dad"])["nickname"] == "Stepper"
    assert s.undo(batch, "ben") == 1
    assert s.person_info(p["Mum"])["born"] == ""


def test_family_tree_derives_relatives(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    s.link("sibling", p["Mum"], p["Aunt"], "ben")  # no parents known yet
    s.link("parent", p["Mum"], p["Gran"], "ben")  # joins that same family
    s.link("child", p["Aunt"], p["Cousin"], "ben")
    s.set_person_info(p["Aunt"], {"sex": "F"}, "ben")
    kid = s.family_of(p["Kid"])
    assert {e["name"] for e in kid["parents"]} == {"Mum", "Dad"}
    assert [e["name"] for e in kid["grandparents"]] == ["Gran"]
    assert [(e["name"], e["sex"]) for e in kid["aunts_uncles"]] == [("Aunt", "F")]
    assert [e["name"] for e in kid["cousins"]] == ["Cousin"]
    mum = s.family_of(p["Mum"])
    assert [e["name"] for e in mum["partners"]] == ["Dad"]
    assert [e["name"] for e in mum["siblings"]] == ["Aunt"]
    assert [e["name"] for e in s.family_of(p["Gran"])["children"]] == ["Mum", "Aunt"]
    assert [e["name"] for e in s.family_of(p["Gran"])["grandchildren"]] == ["Kid", "Cousin"]
    with pytest.raises(ValueError):
        s.link("parent", p["Gran"], p["Kid"], "ben")  # her own grandchild
    with pytest.raises(ValueError):
        s.link("partner", p["Mum"], p["Dad"], "ben")  # already a couple


def test_what_is_said_with_a_new_link_is_kept_where_nothing_is_known(store):
    store, p = store
    ann, bob, kim = p["Mum"], p["Dad"], p["Kid"]
    store.set_person_info(kim, {"born": "1981"}, "ben")
    batch = store.link("partner", ann, bob, "ben",
                       about={"sex": "M", "born": "1950", "born_approx": True, "kind": "married"})
    info = store.person_info(bob)
    assert (info["sex"], info["born"], info["born_approx"]) == ("M", "1950", 1)
    assert store.family_of(ann)["partners"][0]["kind"] == "married"
    # What is known already stays; the rest is added.
    store.link("child", ann, kim, "ben", about={"sex": "F", "born": "1999"})
    assert (store.person_info(kim)["born"], store.person_info(kim)["sex"]) == ("1981", "F")
    with pytest.raises(ValueError):
        store.link("sibling", ann, bob, "ben", about={"sex": "X"})
    # One Undo takes back all of it.
    store.undo(batch, "ben")
    assert store.family_of(ann)["partners"] == [] and store.person_info(bob)["born"] == ""


def test_unlink_and_undo(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    batch = s.unlink(p["Kid"], p["Dad"], "ben")  # only Dad was wrong: Mum stays
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Mum"]
    assert s.family_of(p["Dad"])["children"] == []
    s.undo(batch, "ben")
    assert {e["name"] for e in s.family_of(p["Kid"])["parents"]} == {"Mum", "Dad"}
    first = s.link("sibling", p["Kid"], p["Step"], "ben", child_kind="step")
    later = s.unlink(p["Kid"], p["Step"], "ben")
    with pytest.raises(RuntimeError):
        s.undo(first, "ben")  # undo the later change first
    s.undo(later, "ben")
    s.undo(first, "ben")
    assert s.family_of(p["Kid"])["siblings"] == []


def test_detach_takes_someone_out_of_the_tree(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    s.link("parent", p["Mum"], p["Gran"], "ben")
    batch = s.detach(p["Mum"], "ben")  # as a child and as a parent
    tree_ids = {q["id"] for q in s.tree()["people"]}
    assert p["Mum"] not in tree_ids and p["Gran"] not in tree_ids  # Gran is left linked to nobody
    assert s.family_of(p["Gran"])["children"] == []
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Dad"]
    with pytest.raises(ValueError):
        s.detach(p["Mum"], "ben")  # nothing left to take off
    assert s.undo(batch, "ben") == 2
    assert {e["name"] for e in s.family_of(p["Kid"])["parents"]} == {"Mum", "Dad"}
    assert [e["name"] for e in s.family_of(p["Mum"])["parents"]] == ["Gran"]


def test_taking_one_parent_off_keeps_the_other_and_the_brothers_and_sisters(store):
    s, p = store
    for kid in ("Kid", "Cousin"):
        s.link("child", p["Mum"], p[kid], "ben", with_id=p["Dad"], child_kind="adopted")
    batch = s.unlink(p["Kid"], p["Dad"], "ben")
    kid = s.family_of(p["Kid"])
    assert [(e["name"], e["child_kind"]) for e in kid["parents"]] == [("Mum", "adopted")]
    assert [(e["name"], e["half"]) for e in kid["siblings"]] == [("Cousin", False)]
    assert {e["name"] for e in s.family_of(p["Cousin"])["parents"]} == {"Mum", "Dad"}
    s.link("parent", p["Kid"], p["Step"], "ben")  # the right father takes the free place
    assert {e["name"] for e in s.family_of(p["Kid"])["parents"]} == {"Mum", "Step"}
    with pytest.raises(RuntimeError):
        s.undo(batch, "ben")  # not under what was built on it


def test_someone_only_in_the_tree_goes_altogether_and_undo_brings_them_back(store):
    s, p = store
    with s.connect(write=True) as db:
        typo = s.person_id(db, "Jon Typo", "ben")
    s.link("child", p["Mum"], typo, "ben")
    s.set_person_info(typo, {"born": "1967", "nickname": "Jonny"}, "ben")
    batch = s.detach(typo, "ben", forget=True)
    assert s.named_person(typo) is None and typo not in s.birth_years()
    assert "Jon Typo" not in {q["name"] for q in s.people()}
    assert s.set_aside() == {}  # not a group someone set aside
    [change] = s.changes(limit=1)
    assert change["what"] == ("Took Jon Typo off the site (nothing else used the name); "
                              "Took Jon Typo off Mum in the family tree")
    assert change["people"] == ["Mum", "Jon Typo"] and change["tree"]
    # What was said of them earlier still says whom it was about.
    assert "Jon Typo" in s.changes(limit=5)[-1]["what"]
    s.undo(batch, "ben")
    assert s.named_person(typo)["name"] == "Jon Typo"
    assert s.person_info(typo)["nickname"] == "Jonny" and s.birth_years()[typo]["born"] == "1967"
    assert [e["name"] for e in s.family_of(typo)["parents"]] == ["Mum"]
    # The name typed again since is someone new: Undo doesn't make two of them.
    batch = s.detach(typo, "ben", forget=True)
    with s.connect(write=True) as db:
        assert s.person_id(db, "Jon Typo", "ben") != typo
    with pytest.raises(RuntimeError):
        s.undo(batch, "ben")


def test_someone_with_a_face_keeps_their_name_whatever_is_asked(store):
    s, p = store
    face, _ = s.add_face("/x/a.jpg", (0.1, 0.1, 0.3, 0.4), "ben", name="Kid")
    s.link("child", p["Mum"], p["Kid"], "ben")
    s.detach(p["Kid"], "ben", forget=True)
    assert s.face(face)["name"] == "Kid"
    # Nor someone whose face was said to be another's since: an Undo gives it back.
    s.link("child", p["Mum"], p["Aunt"], "ben")
    s.assign(face, "Aunt", "ben")
    moved = s.assign(face, "Kid", "ben")
    s.detach(p["Aunt"], "ben", forget=True)
    s.undo(moved, "ben")
    assert s.face(face)["name"] == "Aunt"
    # And someone another person was merged into is known by more than the tree.
    s.merge_people(p["Step"], p["Dad"], "ben")
    s.link("child", p["Dad"], p["Cousin"], "ben")
    s.detach(p["Dad"], "ben", forget=True)
    assert s.named_person(p["Step"])["name"] == "Dad"


def test_forgetting_one_of_two_people_of_a_name_gives_the_other_the_name_back(store):
    s, p = store
    twin, _ = s.new_person("Mum", "ben", "1920")
    s.link("child", p["Gran"], twin, "ben")
    assert s.named_person(p["Mum"])["name"] != "Mum"
    batch = s.detach(twin, "ben", forget=True)
    assert s.named_person(p["Mum"])["name"] == "Mum"
    s.undo(batch, "ben")
    assert s.named_person(twin)["name"] == "Mum (b. 1920)"


def test_saying_again_how_two_people_are_related(store):
    s, p = store
    s.link("sibling", p["Mum"], p["Kid"], "ben")  # her son, really
    batch = s.change_link("child", p["Mum"], p["Kid"], "ben")
    mum = s.family_of(p["Mum"])
    assert mum["siblings"] == [] and [e["name"] for e in mum["children"]] == ["Kid"]
    s.undo(batch, "ben")
    assert [e["name"] for e in s.family_of(p["Mum"])["siblings"]] == ["Kid"]
    s.change_link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    assert {e["name"] for e in s.family_of(p["Kid"])["parents"]} == {"Mum", "Dad"}
    # How a child belongs is said without taking anything off.
    with pytest.raises(ValueError):
        s.change_link("parent", p["Kid"], p["Mum"], "ben")
    s.change_link("parent", p["Kid"], p["Mum"], "ben", child_kind="adopted")
    assert [e["child_kind"] for e in s.family_of(p["Kid"])["parents"]] == ["adopted"] * 2
    # Someone who isn't linked has nothing to change; an unknown word changes nothing.
    for action, other in (("child", "Gran"), ("friend", "Kid")):
        with pytest.raises(ValueError):
            s.change_link(action, p["Mum"], p[other], "ben")
    assert {e["name"] for e in s.family_of(p["Kid"])["parents"]} == {"Mum", "Dad"}


def test_a_generation_the_wrong_way_round_is_turned(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Step"])  # Step is Kid's child
    s.change_link("child", p["Kid"], p["Step"], "ben")
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Mum"]
    assert [e["name"] for e in s.family_of(p["Kid"])["children"]] == ["Step"]
    assert s.family_of(p["Step"])["partners"] == []  # no couple of a grandmother and him
    # A couple someone said something about is not undone in passing.
    s.link("child", p["Aunt"], p["Cousin"], "ben", with_id=p["Dad"])
    fam = s.family_of(p["Aunt"])["partners"][0]["family"]
    s.set_family(fam, "ben", kind="married")
    with pytest.raises(ValueError):
        s.change_link("child", p["Cousin"], p["Dad"], "ben")
    assert {e["name"] for e in s.family_of(p["Cousin"])["parents"]} == {"Aunt", "Dad"}


def test_wrong_extra_generation_fixed_by_unlink_then_merge(store):
    # A placeholder father, and the real one added by mistake as his parent.
    s, p = store
    s.link("parent", p["Kid"], p["Step"], "ben")  # "Unknown" father
    s.link("parent", p["Step"], p["Dad"], "ben")  # the real father, one row too high
    with pytest.raises(ValueError):
        s.merge_people(p["Step"], p["Dad"], "ben")  # he'd be his own father
    s.unlink(p["Dad"], p["Step"], "ben")
    s.merge_people(p["Step"], p["Dad"], "ben")
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Dad"]
    assert s.family_of(p["Dad"])["parents"] == []


def test_gedcom(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    fam = s.family_of(p["Mum"])["partners"][0]["family"]
    s.set_family(fam, "ben", kind="married", since="1978-06-01")
    s.set_person_info(p["Mum"], {"sex": "F", "born": "1967-05", "born_approx": 1,
                                 "full_name": "Mum Q Example"}, "ben")
    s.set_person_info(p["Rex"], {"kind": "pet"}, "ben")
    s.link("child", p["Kid"], p["Rex"], "ben")
    ged = s.gedcom()
    assert "1 NAME Mum Q /Example/" in ged and "2 DATE ABT MAY 1967" in ged
    assert f"1 WIFE @I{p['Mum']}@" in ged and f"1 HUSB @I{p['Dad']}@" in ged
    assert "2 DATE 1 JUN 1978" in ged and "Rex" not in ged
    assert ged.startswith("0 HEAD") and ged.rstrip().endswith("0 TRLR")


def test_undoing_a_couple_waits_for_children_added_since(store):
    s, p = store
    couple = s.link("partner", p["Mum"], p["Dad"], "ben")
    child = s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    with pytest.raises(RuntimeError):
        s.undo(couple, "ben")  # the child would lose their parents
    s.undo(child, "ben")
    s.undo(couple, "ben")
    assert s.family_of(p["Mum"])["partners"] == []
    # A new couple never takes over the old family's number (and its members).
    s.link("partner", p["Aunt"], p["Gran"], "ben")
    assert s.family_of(p["Kid"])["parents"] == []


def test_unknown_other_parent_and_no_cycles_through_siblings(store):
    s, p = store
    s.link("partner", p["Mum"], p["Dad"], "ben")
    s.link("child", p["Mum"], p["Kid"], "ben")  # other parent: nobody known
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Mum"]
    assert s.family_of(p["Kid"])["siblings"] == []
    # Aunt and Gran are siblings; Gran's child Cousin can't become Aunt's parent,
    # since that would make Cousin Gran's parent too.
    s.link("sibling", p["Aunt"], p["Gran"], "ben")
    s.link("child", p["Gran"], p["Cousin"], "ben")
    with pytest.raises(ValueError):
        s.link("parent", p["Aunt"], p["Cousin"], "ben")
    # Step joins Cousin as partner; their child can't be Gran (Cousin's parent).
    s.link("partner", p["Cousin"], p["Step"], "ben")
    with pytest.raises(ValueError):
        s.link("child", p["Step"], p["Gran"], "ben", with_id=p["Cousin"])


def test_half_siblings_only_when_one_parent_differs(store):
    s, p = store
    for kid in ("Kid", "Cousin"):  # parents entered one by one
        s.link("parent", p[kid], p["Mum"], "ben")
        s.link("parent", p[kid], p["Dad"], "ben")
    sib = s.family_of(p["Kid"])["siblings"]
    assert [(e["name"], e["half"]) for e in sib] == [("Cousin", False)]
    s.link("child", p["Mum"], p["Step"], "ben", with_id=p["Gran"])
    half = {e["name"]: e["half"] for e in s.family_of(p["Kid"])["siblings"]}
    assert half == {"Cousin": False, "Step": True}


def test_undo_never_brings_back_a_cycle(store):
    s, p = store
    s.link("parent", p["Kid"], p["Mum"], "ben")
    removed = s.unlink(p["Kid"], p["Mum"], "ben")
    s.link("parent", p["Mum"], p["Kid"], "ben")  # now the other way round
    with pytest.raises(RuntimeError):
        s.undo(removed, "ben")
    assert [e["name"] for e in s.family_of(p["Mum"])["parents"]] == ["Kid"]
    assert s.family_of(p["Kid"])["parents"] == []


def test_adding_a_parent_keeps_how_the_child_belongs(store):
    s, p = store
    s.link("sibling", p["Kid"], p["Cousin"], "ben")  # no parents known
    s.link("parent", p["Kid"], p["Mum"], "ben", child_kind="adopted")
    parents = s.family_of(p["Kid"])["parents"]
    assert [(e["name"], e["child_kind"]) for e in parents] == [("Mum", "adopted")]
    # A step-parent doesn't join the family of an adoptive parent.
    s.link("parent", p["Kid"], p["Step"], "ben", child_kind="step")
    kinds = {e["name"]: e["child_kind"] for e in s.family_of(p["Kid"])["parents"]}
    assert kinds == {"Mum": "adopted", "Step": "step"}
    assert "2 PEDI adopted" in s.gedcom()


def test_undo_never_gives_a_family_three_parents(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    removed = s.unlink(p["Mum"], p["Dad"], "ben")  # Dad leaves the couple
    s.link("parent", p["Kid"], p["Step"], "ben")  # takes the free place
    with pytest.raises(RuntimeError):
        s.undo(removed, "ben")
    assert {e["name"] for e in s.family_of(p["Kid"])["parents"]} == {"Mum", "Step"}
    s.gedcom()


def test_new_couple_leaves_earlier_children_alone_and_merges_stay_acyclic(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben")  # other parent unknown
    s.link("child", p["Mum"], p["Cousin"], "ben", with_id=p["Dad"])
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Mum"]
    s.link("partner", p["Mum"], p["Step"], "ben")
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Mum"]
    with pytest.raises(ValueError):
        s.merge_people(p["Mum"], p["Kid"], "ben")  # own parent
    assert [e["name"] for e in s.family_of(p["Kid"])["parents"]] == ["Mum"]


def test_merged_relative_keeps_the_survivors_sex(store):
    s, p = store
    s.set_person_info(p["Mum"], {"sex": "F"}, "ben")
    s.set_person_info(p["Step"], {"sex": "M"}, "ben")  # created after Mum
    s.link("child", p["Step"], p["Kid"], "ben")
    s.merge_people(p["Step"], p["Mum"], "ben")
    assert [(e["name"], e["sex"]) for e in s.family_of(p["Kid"])["parents"]] == [("Mum", "F")]


def test_partners_are_not_exported_as_married_and_survivor_kind_wins(store):
    s, p = store
    s.link("partner", p["Mum"], p["Dad"], "ben")
    fam = s.family_of(p["Mum"])["partners"][0]["family"]
    s.set_family(fam, "ben", kind="partners", since="2000")
    ged = s.gedcom()
    assert "MARR" not in ged and "1 NOTE Together since 2000" in ged
    s.set_person_info(p["Rex"], {"kind": "pet"}, "ben")
    s.set_person_info(p["Kid"], {"kind": "person", "born": "1990"}, "ben")
    s.merge_people(p["Rex"], p["Kid"], "ben")
    assert s.person_info(p["Kid"])["kind"] == "person"
    assert p["Kid"] in s.birth_years()


def test_undoing_a_merge_never_gives_a_family_three_parents(store):
    s, p = store
    s.link("parent", p["Kid"], p["Mum"], "ben")
    s.link("parent", p["Kid"], p["Step"], "ben")  # same family: two parents
    merge = s.merge_people(p["Step"], p["Mum"], "ben")  # one person now
    s.link("parent", p["Kid"], p["Dad"], "ben")  # so there is room for Dad
    with pytest.raises(RuntimeError):
        s.undo(merge, "ben")
    # Nothing changed: Step is still merged into Mum, and Kid has two parents.
    assert {e["name"] for e in s.family_of(p["Kid"])["parents"]} == {"Mum", "Dad"}


def test_a_replacement_parent_does_not_inherit_the_old_marriage(store):
    s, p = store
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    with s.connect() as db:
        fid = db.execute("SELECT id FROM family").fetchone()[0]
    s.set_family(fid, "ben", kind="married", since="1978", until="1999")
    s.unlink(p["Mum"], p["Dad"], "ben")  # Dad leaves the couple
    batch = s.link("parent", p["Kid"], p["Step"], "ben")  # Step takes the open place
    with s.connect() as db:
        row = db.execute("SELECT kind, since, until FROM family WHERE id = ?",
                         (fid,)).fetchone()
    assert tuple(row) == ("", "", "")
    s.undo(batch, "ben")  # undo puts the marriage back
    with s.connect() as db:
        row = db.execute("SELECT kind, since, until FROM family WHERE id = ?",
                         (fid,)).fetchone()
    assert tuple(row) == ("married", "1978", "1999")


def test_family_edits_leave_the_face_cache_alone(store):
    s, p = store
    before = s.version()
    s.link("child", p["Mum"], p["Kid"], "ben", with_id=p["Dad"])
    s.set_person_info(p["Mum"], {"born": "1967"}, "ben")
    s.change_link("sibling", p["Mum"], p["Kid"], "ben")
    s.detach(p["Kid"], "ben")
    assert s.version() == before


def test_divorced_and_separated_couples(store):
    s, _ = store
    with s.connect(write=True) as db:
        walt, eve, zoe = (s.person_id(db, n, "ben") for n in ("Walt", "Eve", "Zoe"))
    s.link("partner", walt, eve, "ben")
    s.link("partner", walt, zoe, "ben")
    exes = {e["name"]: e for e in s.family_of(walt)["partners"]}
    s.set_family(exes["Eve"]["family"], "ben", kind="divorced", since="1970", until="1975")
    s.set_family(exes["Zoe"]["family"], "ben", kind="separated")
    kinds = {e["name"]: e["kind"] for e in s.family_of(walt)["partners"]}
    assert kinds == {"Eve": "divorced", "Zoe": "separated"}
    ged = s.gedcom()
    assert "1 DIV\n2 DATE 1975" in ged and "1 NOTE Separated" in ged
    with pytest.raises(ValueError):
        s.set_family(exes["Eve"]["family"], "ben", kind="annulled")


def test_birth_and_other_names(store):
    s, p = store
    s.set_person_info(p["Mum"], {"full_name": "Mum  Example", "birth_name": "Mum Ann Maiden",
                                 "other_names": "Mum First-Husband;  mum first-husband; Mo"},
                      "ben")
    info = s.person_info(p["Mum"])
    assert info["full_name"] == "Mum Example"
    assert info["birth_name"] == "Mum Ann Maiden"
    assert info["other_names"] == "Mum First-Husband; Mo"  # tidied, once each
    assert s.aliases()["Mum"] == ["Mum Example", "Mum Ann Maiden", "Mum First-Husband", "Mo"]
    # A typed maiden or other name means her, unless it is someone's own name or
    # more than one person's.
    assert s.alias_of("mum ann maiden") == "Mum"
    assert s.alias_of("MUM FIRST-HUSBAND") == "Mum"
    assert s.alias_of("Mum") is None and s.alias_of("Nobody") is None
    s.set_person_info(p["Aunt"], {"other_names": "Mo"}, "ben")
    assert s.alias_of("Mo") is None
    s.link("child", p["Mum"], p["Kid"], "ben")
    ged = s.gedcom()
    assert "1 NAME Mum /Example/" in ged
    assert "1 NAME Mum Ann /Maiden/\n2 TYPE birth" in ged
    assert "1 NAME Mum /First-Husband/\n2 TYPE aka" in ged
    tree = {q["name"]: q for q in s.tree()["people"]}
    assert tree["Mum"]["birth_name"] == "Mum Ann Maiden"


def test_birth_name_columns_are_added_to_older_databases(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    FaceStore(path)
    db = sqlite3.connect(path)
    db.execute("ALTER TABLE person_info DROP COLUMN birth_name")
    db.execute("ALTER TABLE person_info DROP COLUMN other_names")
    db.commit()
    db.close()
    s = FaceStore(path)
    with s.connect(write=True) as db:
        pid = s.person_id(db, "Gran", "t")
    s.set_person_info(pid, {"birth_name": "Gran Born"}, "ben")
    assert s.person_info(pid)["birth_name"] == "Gran Born"


def test_first_middle_and_last_name_make_the_full_name(store):
    s, p = store
    s.set_person_info(p["Dad"], {"given_name": "Walter", "middle_name": "Lewis",
                                 "surname": "Example", "nickname": "Walt"}, "ben")
    info = s.person_info(p["Dad"])
    assert info["full_name"] == "Walter Lewis Example"
    s.set_person_info(p["Dad"], {"middle_name": ""}, "ben")
    assert s.person_info(p["Dad"])["full_name"] == "Walter Example"
    # A full name typed on its own (older details) is kept when no part is given.
    s.set_person_info(p["Mum"], {"full_name": "Mum Example"}, "ben")
    assert s.person_info(p["Mum"])["full_name"] == "Mum Example"
    s.link("child", p["Dad"], p["Kid"], "ben")
    ged = s.gedcom()
    assert "1 NAME Walter /Example/\n2 GIVN Walter\n2 SURN Example\n2 NICK Walt" in ged


def test_an_older_database_opened_read_only_still_reads_details(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    s = FaceStore(path)
    with s.connect(write=True) as db:
        pid = s.person_id(db, "Gran", "t")
    s.set_person_info(pid, {"born": "1931", "full_name": "Gran Old"}, "ben")
    db = sqlite3.connect(path)
    for col in ("birth_name", "other_names", "given_name", "middle_name", "surname"):
        db.execute(f"ALTER TABLE person_info DROP COLUMN {col}")
    db.commit()
    db.close()
    ro = FaceStore(path, read_only=True)
    assert ro.birth_years() == {pid: {"born": "1931", "approx": False}}
    assert ro.person_info(pid)["birth_name"] == ""
    assert ro.aliases() == {"Gran": ["Gran Old"]}
    assert ro.alias_of("gran old") == "Gran"


def test_who_a_login_is_among_people_of_one_first_name(store):
    s, p = store
    with s.connect(write=True) as db:
        p.update({n: s.person_id(db, n, "t") for n in ("Ben Calloway", "Ben Finch", "Ben Finch Jr", "Josephine Finch")})
    s.link("child", p["Mum"], p["Ben Calloway"], "ben")
    s.link("child", p["Ben Finch"], p["Ben Finch Jr"], "ben", with_id=p["Josephine Finch"])
    s.link("child", p["Ben Finch"], p["Kid"], "ben", with_id=p["Josephine Finch"])
    own = lambda *called: s.own_person(list(called), s.tree())
    # Nobody has a face yet: the one with the most relatives.
    assert own("Ben", "ben") == p["Ben Finch"]
    # The one the pictures are of, however few relatives they have here.
    s.add_face("/v/1.jpg", (0.1, 0.1, 0.3, 0.4), "ben", name="Ben Calloway")
    assert own("Ben", "ben") == p["Ben Calloway"]
    # A login that says the whole name means that person.
    assert own("ben  finch", "bf") == p["Ben Finch"]
    # ...also when the sign-in name is just the first name, the other's given name.
    s.set_person_info(p["Ben Calloway"], {"given_name": "Ben"}, "ben")
    assert own("Ben Finch", "ben") == p["Ben Finch"]
    assert own("Ben", "ben") == p["Ben Calloway"]
    # By nickname, and by the full name's first word.
    s.set_person_info(p["Josephine Finch"], {"nickname": "Posy"}, "ben")
    assert own("Posy", "pf") == p["Josephine Finch"]
    s.set_person_info(p["Mum"], {"full_name": "Rosa Calloway"}, "ben")
    assert own("Rosa", "rosa") == p["Mum"]
    # Not someone who has died, nor anyone for a name nobody has.
    s.set_person_info(p["Ben Calloway"], {"died": "1990"}, "ben")
    assert own("Ben", "ben") == p["Ben Finch"]
    assert own("Viewer", "") is None and own("", "") is None
