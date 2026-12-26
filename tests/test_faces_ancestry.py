"""Importing an Ancestry GEDCOM export into the faces.db family tree."""

import sqlite3
import zipfile

import pytest

from homevideo.faces import ancestry
from homevideo.faces.store import FaceStore

GED = """﻿0 HEAD
1 SOUR Ancestry.com Family Trees
2 _TREE Benjamin Calloway Family Tree
3 RIN 12345678
1 GEDC
2 VERS 5.5.1
1 CHAR UTF-8
0 @I1@ INDI
1 NAME Benjamin /Calloway/
2 GIVN Benjamin
2 SURN Calloway
1 SEX M
1 BIRT
2 DATE 1990
2 PLAC Pasadena, Los Angeles, California, USA
1 FAMC @F1@
0 @I2@ INDI
1 NAME Walter Q /Calloway/
1 SEX M
1 BIRT
2 DATE 1964
1 FAMS @F1@
1 FAMC @F2@
0 @I3@ INDI
1 NAME Josephine Ruth /Ellsworth/
1 NAME Josephine Ruth /Calloway/
2 TYPE married
1 NAME Jo /Calloway/
2 TYPE aka
1 SEX F
1 BIRT
2 DATE 1966
1 FAMS @F1@
1 FAMC @F3@
0 @I4@ INDI
1 NAME Gilbert /Ellsworth/
1 SEX M
1 BIRT
2 DATE 9 OCT 1930
2 PLAC Ohio
1 DEAT
2 DATE 2001
1 FAMS @F3@
1 OBJE @O1@
0 @I5@ INDI
1 NAME Imogen Lorna /Ellsworth/
1 SEX F
1 BIRT
2 DATE 1934
1 DEAT
2 DATE 2012
1 FAMS @F3@
1 SOUR @S1@
2 PAGE Year: 1940
0 @I6@ INDI
1 NAME Phoebe /Ellsworth/
1 SEX F
1 BIRT
2 DATE 1969
1 FAMC @F3@
0 @I7@ INDI
1 NAME Edward Lee /Calloway/
1 SEX M
1 BIRT
2 DATE 1925
1 DEAT
2 DATE 1991
1 FAMS @F2@
0 @I8@ INDI
1 NAME Harriet /Vesper/
1 SEX F
1 BIRT
2 DATE abt 1928
1 DEAT
2 DATE 2005
1 FAMS @F2@
0 @I9@ INDI
1 NAME /Ellsworth/
1 SEX M
1 FAMS @F4@
0 @I10@ INDI
1 NAME Paul /Ellsworth/
1 SEX M
1 BIRT
2 DATE 1961
1 FAMC @F3@
0 @I11@ INDI
1 NAME Ivy /Calloway/
1 SEX F
1 BIRT
2 DATE 1994
1 FAMC @F1@
0 @F1@ FAM
1 HUSB @I2@
1 WIFE @I3@
1 CHIL @I1@
1 CHIL @I11@
0 @F2@ FAM
1 HUSB @I7@
1 WIFE @I8@
1 MARR
2 DATE 1951
1 CHIL @I2@
0 @F3@ FAM
1 HUSB @I4@
1 WIFE @I5@
1 CHIL @I6@
1 CHIL @I3@
1 CHIL @I10@
0 @F4@ FAM
1 HUSB @I9@
1 CHIL @I4@
0 @S1@ SOUR
1 TITL 1940 United States Federal Census
0 @O1@ OBJE
1 FILE https://example.invalid/media/abc.jpg
2 FORM jpg
2 TITL Gilbert on a bicycle
0 TRLR
"""


@pytest.fixture
def site(tmp_path):
    """The tree as the site has it: Ben's parents and Josephine's family, short names."""
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        p = {n: s.person_id(db, n, "t") for n in
             ("Ben Calloway", "Walt Calloway", "Josephine Calloway", "Gilbert", "Imogen", "Phoebe Ellsworth",
              "Tabitha Finch", "Walt Baxter")}
    s.link("child", p["Walt Calloway"], p["Ben Calloway"], "ben", with_id=p["Josephine Calloway"])
    s.link("parent", p["Josephine Calloway"], p["Gilbert"], "ben")
    s.link("parent", p["Josephine Calloway"], p["Imogen"], "ben")
    s.link("sibling", p["Josephine Calloway"], p["Phoebe Ellsworth"], "ben")
    s.set_person_info(p["Josephine Calloway"], {"born": "1965"}, "ben")  # a conflict
    ged = tmp_path / "tree.ged"
    ged.write_text(GED, encoding="utf-8")
    return s, p, ged, tmp_path


def test_dates():
    assert ancestry.gedcom_date("5 Aug 1880") == ("1880-08-05", False)
    assert ancestry.gedcom_date("abt 1870") == ("1870", True)
    assert ancestry.gedcom_date("About 1965") == ("1965", True)
    assert ancestry.gedcom_date("Feb 1860") == ("1860-02", False)
    assert ancestry.gedcom_date("BET 1900 AND 1905") == ("1900", True)
    assert ancestry.gedcom_date("Living") == ("", False)


def test_dry_run_matches_by_name_and_relationship_and_writes_nothing(site):
    s, p, ged, _ = site
    before = s.tree()
    report = ancestry.import_tree(s.path, ged, user="ben")
    assert report["dry_run"]
    got = {m["xref"]: m["id"] for m in report["matched"]}
    assert got["@I1@"] == p["Ben Calloway"]
    assert got["@I2@"] == p["Walt Calloway"]  # not Walt Baxter
    assert got["@I3@"] == p["Josephine Calloway"]  # mother of Ben, married name
    assert got["@I4@"] == p["Gilbert"] and got["@I5@"] == p["Imogen"]
    assert got["@I6@"] == p["Phoebe Ellsworth"]
    assert {n["xref"] for n in report["new"]} == {"@I7@", "@I8@", "@I9@", "@I10@", "@I11@"}
    assert any("1965" in c and "1966" in c for c in report["conflicts"])
    assert s.tree() == before  # nothing written
    assert report["media"][0]["title"] == "Gilbert on a bicycle"
    text = ancestry.summary(report)
    assert "Josephine Ruth Ellsworth (1966-Living)  =  Josephine Calloway" in text


def test_apply_fills_links_and_undoes(site, tmp_path):
    s, p, ged, _ = site
    zpath = tmp_path / "export.zip"
    with zipfile.ZipFile(zpath, "w") as z:
        z.writestr("Benjamin Calloway Family Tree.ged", GED)
    report = ancestry.import_tree(s.path, zpath, user="ben", apply=True)
    assert (tmp_path / report["backup"].split("/")[-1]).exists()
    gilbert = s.person_info(p["Gilbert"])
    assert gilbert["full_name"] == "Gilbert Ellsworth" and gilbert["born"] == "1930-10-09"
    assert gilbert["died"] == "2001" and "born in Ohio" in gilbert["notes"]
    assert "1940 United States Federal Census" in s.person_info(p["Imogen"])["notes"]
    assert s.person_info(p["Josephine Calloway"])["born"] == "1965"  # the site's kept
    josephine = s.person_info(p["Josephine Calloway"])
    # Ancestry files her under her maiden name: that's her birth name, not her full name.
    assert josephine["birth_name"] == "Josephine Ruth Ellsworth"
    assert josephine["full_name"] == "Josephine Ruth Calloway" and josephine["surname"] == "Calloway"
    assert josephine["other_names"] == "Jo Calloway"
    assert s.alias_of("Josephine Ruth Ellsworth") == "Josephine Calloway"
    # Imogen shares Gilbert's surname: a married name, so no birth name is guessed.
    assert s.person_info(p["Imogen"])["birth_name"] == ""
    fam = s.family_of(p["Walt Calloway"])
    assert {x["name"] for x in fam["parents"]} == {"Edward Lee Calloway", "Harriet Vesper"}
    assert {x["name"] for x in s.family_of(p["Gilbert"])["parents"]} == {"Unknown Ellsworth"}
    # Nobody got a second copy, and Josephine's family kept its two parents.
    names = [x["name"] for x in s.tree()["people"]]
    assert len(names) == len(set(names))
    assert {x["name"] for x in s.family_of(p["Josephine Calloway"])["parents"]} == {"Gilbert", "Imogen"}
    assert {x["name"] for x in s.family_of(p["Josephine Calloway"])["siblings"]} == {
        "Phoebe Ellsworth", "Paul Ellsworth"}
    # Running it again changes nothing new.
    again = ancestry.import_tree(s.path, ged, user="ben")
    assert not again["new"] and not again["links"]
    # One undo takes all of it back, new people included.
    s.undo(report["batch"], "ben")
    assert s.person_info(p["Gilbert"])["full_name"] == ""
    assert not s.family_of(p["Walt Calloway"])["parents"]
    named = {x["name"] for x in s.people()}
    assert "Edward Lee Calloway" not in named


def test_ambiguous_people_are_held_and_overrides_decide(site):
    s, p, ged, _ = site
    # Two site people could be Edward Lee Calloway, and no relationship says which.
    with s.connect(write=True) as db:
        a = s.person_id(db, "Edward Calloway", "t")
        b = s.person_id(db, "Ed L Calloway", "t")
    report = ancestry.import_tree(s.path, ged)
    held = {h["xref"]: {c["id"] for c in h["could_be"]} for h in report["held"]}
    assert held.get("@I7@") == {a, b}
    assert "@I7@" not in {n["xref"] for n in report["new"]}
    assert not any("Edward Lee Calloway" in line for line in report["links"])
    report = ancestry.import_tree(s.path, ged, match_pairs=[f"Edward Lee Calloway={b}"])
    assert {m["xref"]: m["id"] for m in report["matched"]}["@I7@"] == b
    report = ancestry.import_tree(s.path, ged, new=["@I7@"])
    assert "@I7@" in {n["xref"] for n in report["new"]}
    # The relationship pairs Phoebe even with a second Phoebe on the site.
    with s.connect(write=True) as db:
        s.person_id(db, "Phoebe J Ellsworth", "t")
    report = ancestry.import_tree(s.path, ged)
    assert {m["xref"]: m["id"] for m in report["matched"]}["@I6@"] == p["Phoebe Ellsworth"]


def test_undone_match_is_not_reused(site):
    s, p, ged, _ = site
    with s.connect(write=True) as db:
        a = s.person_id(db, "Edward Calloway", "t")
        s.person_id(db, "Ed L Calloway", "t")
    report = ancestry.import_tree(s.path, ged, apply=True, match_pairs=[f"Edward Lee Calloway={a}"])
    again = ancestry.import_tree(s.path, ged)
    assert {m["xref"]: m["how"] for m in again["matched"]}["@I7@"] == "earlier import"
    s.undo(report["batch"], "ben")
    again = ancestry.import_tree(s.path, ged)
    assert "@I7@" in {h["xref"] for h in again["held"]}


GED_HALF = """0 HEAD
0 @I1@ INDI
1 NAME Mary /Smith/
0 @I2@ INDI
1 NAME Alice /Smith/
0 @I3@ INDI
1 NAME Bob /Smith/
0 @I4@ INDI
1 NAME John /Jones/
0 @I5@ INDI
1 NAME David /Brown/
0 @F1@ FAM
1 HUSB @I4@
1 WIFE @I1@
1 CHIL @I2@
0 @F2@ FAM
1 HUSB @I5@
1 WIFE @I1@
1 CHIL @I3@
0 TRLR
"""


def test_a_new_parent_never_becomes_parent_of_other_children(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        p = {n: s.person_id(db, n, "t") for n in ("Mary Smith", "Alice Smith", "Bob Smith")}
    s.link("child", p["Mary Smith"], p["Alice Smith"], "ben")
    s.link("child", p["Mary Smith"], p["Bob Smith"], "ben")
    ged = tmp_path / "half.ged"
    ged.write_text(GED_HALF, encoding="utf-8")
    report = ancestry.import_tree(s.path, ged, apply=True)
    assert not report["conflicts"]
    assert {x["name"] for x in s.family_of(p["Alice Smith"])["parents"]} == {"Mary Smith",
                                                                             "John Jones"}
    assert {x["name"] for x in s.family_of(p["Bob Smith"])["parents"]} == {"Mary Smith",
                                                                           "David Brown"}


def test_divorce_and_other_trees(site):
    s, p, ged, tmp_path = site
    text = GED.replace("1 MARR\n2 DATE 1951\n", "1 MARR\n2 DATE 1951\n1 DIV\n2 DATE 1965\n")
    ged.write_text(text, encoding="utf-8")
    ancestry.import_tree(s.path, ged, apply=True)
    fid = s.family_of(p["Walt Calloway"])["parents"][0]["family"]
    fam = next(f for f in s.tree()["families"] if f["id"] == fid)
    assert (fam["kind"], fam["since"], fam["until"]) == ("divorced", "1951", "1965")
    # Another tree reusing @I1@ for someone else is never matched by that id.
    other = tmp_path / "other.ged"
    other.write_text("0 HEAD\n1 _TREE Other\n2 RIN 1\n0 @I1@ INDI\n1 NAME Mary /Jones/\n"
                     "1 BIRT\n2 DATE 1965\n0 TRLR\n", encoding="utf-8")
    report = ancestry.import_tree(s.path, other)
    assert [n["xref"] for n in report["new"]] == ["@I1@"]


def test_parentless_siblings_and_skips(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        p = {n: s.person_id(db, n, "t") for n in ("Alice Smith", "Bob Smith", "Ann Smith",
                                                  "Al Smith", "Bea Brown", "Bert Brown",
                                                  "John Smith", "Bobby Jones")}
    s.link("child", p["Ann Smith"], p["Alice Smith"], "ben", with_id=p["Al Smith"])
    s.link("child", p["Bea Brown"], p["Bob Smith"], "ben", with_id=p["Bert Brown"])
    s.link("child", p["John Smith"], p["Bobby Jones"], "ben")
    ged = tmp_path / "sibs.ged"
    ged.write_text("""0 HEAD
0 @I1@ INDI
1 NAME Alice /Smith/
0 @I2@ INDI
1 NAME Bob /Smith/
0 @I3@ INDI
1 NAME John /Smith/
0 @I4@ INDI
1 NAME Robert /Brown/
0 @F1@ FAM
1 CHIL @I1@
1 CHIL @I2@
0 @F2@ FAM
1 HUSB @I3@
1 CHIL @I4@
0 TRLR
""", encoding="utf-8")
    report = ancestry.import_tree(s.path, ged, apply=True, skip=["John Smith"])
    assert {x["name"] for x in s.family_of(p["Bob Smith"])["parents"]} == {"Bea Brown",
                                                                           "Bert Brown"}
    assert "Alice Smith" in {x["name"] for x in s.family_of(p["Bob Smith"])["siblings"]}
    # Skipped John can't vouch for Robert being his son Bobby.
    assert "@I4@" not in {m["xref"] for m in report["matched"]}
    assert report["skipped"] == ["John Smith"]


def test_nobody_gets_three_parents(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        p = {n: s.person_id(db, n, "t") for n in ("Alice Smith", "Mary Smith")}
    s.link("child", p["Mary Smith"], p["Alice Smith"], "ben")
    ged = tmp_path / "three.ged"
    ged.write_text("""0 HEAD
0 @I1@ INDI
1 NAME Alice /Smith/
0 @I2@ INDI
1 NAME John /Jones/
0 @I3@ INDI
1 NAME David /Brown/
0 @F1@ FAM
1 HUSB @I2@
1 WIFE @I3@
1 CHIL @I1@
0 TRLR
""", encoding="utf-8")
    report = ancestry.import_tree(s.path, ged, apply=True)
    assert {x["name"] for x in s.family_of(p["Alice Smith"])["parents"]} == {"Mary Smith"}
    assert any("Alice Smith" in c for c in report["conflicts"])


def test_baptism_is_not_birth_and_child_kinds_fill(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        p = {n: s.person_id(db, n, "t") for n in ("Alice Smith", "Mary Smith")}
    s.link("child", p["Mary Smith"], p["Alice Smith"], "ben")
    s.set_person_info(p["Alice Smith"], {"born": "1900"}, "ben")
    ged = tmp_path / "bap.ged"
    ged.write_text("""0 HEAD
0 @I1@ INDI
1 NAME Alice /Smith/
1 CHR
2 DATE 1905
2 PLAC Elm Falls
1 FAMC @F1@
2 PEDI adopted
0 @I2@ INDI
1 NAME Mary /Smith/
0 @F1@ FAM
1 WIFE @I2@
1 CHIL @I1@
0 TRLR
""", encoding="utf-8")
    report = ancestry.import_tree(s.path, ged, apply=True)
    assert {m["xref"] for m in report["matched"]} == {"@I1@", "@I2@"}
    info = s.person_info(p["Alice Smith"])
    assert info["born"] == "1900" and "baptized 1905 in Elm Falls" in info["notes"]
    assert s.family_of(p["Alice Smith"])["parents"][0]["child_kind"] == "adopted"


GED_NAMES = """0 HEAD
1 SOUR Ancestry.com Family Trees
2 _TREE T
3 RIN 5
0 @I1@ INDI
1 NAME Alice Mae /Smith/
2 TYPE birth
2 _MARNM Jones
1 SEX F
1 FAMS @F1@
0 @I2@ INDI
1 NAME John /Jones/
1 SEX M
1 FAMS @F1@
0 @F1@ FAM
1 HUSB @I2@
1 WIFE @I1@
"""


def test_birth_and_other_names_fill_blanks_only(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        alice, john = (s.person_id(db, n, "t") for n in ("Alice Jones", "John Jones"))
    s.link("partner", alice, john, "ben")
    s.set_person_info(john, {"other_names": "Jonty J"}, "ben")
    ged = tmp_path / "t.ged"
    ged.write_text(GED_NAMES.replace("John /Jones/", "John /Jones/\n1 NAME Jock /Jones/\n2 TYPE aka"))
    report = ancestry.import_tree(s.path, ged, user="ben", apply=True)
    info = s.person_info(alice)
    assert info["birth_name"] == "Alice Mae Smith"  # explicit TYPE birth
    # Her name now: given/middle from Ancestry, last name the site's (not Smith).
    assert (info["given_name"], info["middle_name"], info["surname"]) == ("Alice", "Mae",
                                                                          "Jones")
    assert info["full_name"] == "Alice Mae Jones"
    assert info["other_names"] == ""  # the _MARNM name is her full name now
    assert s.person_info(john)["other_names"] == "Jonty J"  # typed value kept
    assert any("Jock Jones" in c for c in report["conflicts"])
    # A typed birth name is never replaced either.
    s.undo(report["batch"], "ben")
    s.set_person_info(alice, {"birth_name": "Alice Brown"}, "ben")
    report = ancestry.import_tree(s.path, ged, user="ben", apply=True)
    assert s.person_info(alice)["birth_name"] == "Alice Brown"
    assert any("birth name" in c for c in report["conflicts"])


def test_site_birth_name_helps_matching(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        s.person_id(db, "Ann Lee", "t")
        ann = s.person_id(db, "Ann", "t")
    s.set_person_info(ann, {"birth_name": "Ann Smith"}, "ben")
    ged = tmp_path / "t.ged"
    ged.write_text("0 HEAD\n0 @I1@ INDI\n1 NAME Ann /Smith/\n")
    report = ancestry.import_tree(s.path, ged, user="ben")
    assert [m["id"] for m in report["matched"]] == [ann]


def test_replacement_parent_does_not_inherit_old_marriage(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        mary, john, kid = (s.person_id(db, n, "t") for n in ("Mary Smith", "John Smith",
                                                             "Kid Smith"))
    s.link("child", mary, kid, "ben", with_id=john)
    with s.connect(write=True) as db:
        fid = s._families(db, mary, "parent")[0]
        db.execute("UPDATE family SET kind = 'married', since = '1975' WHERE id = ?", (fid,))
        db.execute("DELETE FROM family_member WHERE family_id = ? AND person_id = ?",
                   (fid, john))
    ged = tmp_path / "t.ged"
    ged.write_text("""0 HEAD
0 @I1@ INDI
1 NAME Mary /Smith/
0 @I2@ INDI
1 NAME David /Brown/
0 @I3@ INDI
1 NAME Kid /Smith/
0 @F1@ FAM
1 HUSB @I2@
1 WIFE @I1@
1 CHIL @I3@
1 MARR
2 DATE 1990
""")
    ancestry.import_tree(s.path, ged, user="ben", apply=True)
    with s.connect() as db:
        row = db.execute("SELECT kind, since FROM family WHERE id = ?", (fid,)).fetchone()
        assert set(s._people(db, fid, "parent")) == {mary, s.person_id(db, "David Brown", "t")}
    assert (row["kind"], row["since"]) == ("married", "1990")


def test_name_parts_and_nicknames(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        mary, pete = (s.person_id(db, n, "t") for n in ("Molly Tolliver", "Pete Calloway"))
    s.set_person_info(pete, {"full_name": "Peter Lloyd Calloway"}, "ben")
    ged = tmp_path / "t.ged"
    ged.write_text("""0 HEAD
0 @I1@ INDI
1 NAME Mary "Molly" /Tolliver/
0 @I2@ INDI
1 NAME Peter L. /Calloway/ III
2 NICK Pete
""", encoding="utf-8")
    report = ancestry.import_tree(s.path, ged, user="ben", apply=True)
    m = s.person_info(mary)
    assert (m["given_name"], m["surname"], m["nickname"]) == ("Mary", "Tolliver", "Molly")
    assert m["full_name"] == "Mary Tolliver"
    found = s.person_info(pete)
    # A full name typed on the site is kept; the parts aren't forced onto it.
    assert found["full_name"] == "Peter Lloyd Calloway" and found["given_name"] == ""
    assert found["nickname"] == "Pete"
    assert any("Peter L. Calloway" in c for c in report["conflicts"])


def test_marriage_dates_fill_blanks_on_married_couples(site):
    s, p, ged, _ = site
    ged.write_text(GED.replace("1 MARR\n2 DATE 1951\n", "1 MARR\n"), encoding="utf-8")
    ancestry.import_tree(s.path, ged, apply=True)
    fid = s.family_of(p["Walt Calloway"])["parents"][0]["family"]
    fam = next(f for f in s.tree()["families"] if f["id"] == fid)
    assert (fam["kind"], fam["since"]) == ("married", "")
    ged.write_text(GED, encoding="utf-8")
    report = ancestry.import_tree(s.path, ged, apply=True)
    fam = next(f for f in s.tree()["families"] if f["id"] == fid)
    assert (fam["kind"], fam["since"]) == ("married", "1951")
    assert any("since 1951" in link for link in report["links"])
    # An undated divorce is a divorce; the site's kind is kept when it differs.
    s.set_family(fid, "ben", kind="partners")
    ged.write_text(GED.replace("1 MARR\n2 DATE 1951\n", "1 MARR\n1 DIV\n"), encoding="utf-8")
    report = ancestry.import_tree(s.path, ged, apply=True)
    assert any("site says partners" in c for c in report["conflicts"])


def test_remembered_match_needs_a_fitting_birth_year(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    ged = tmp_path / "t.ged"
    head = "0 HEAD\n1 SOUR Ancestry\n2 _TREE T\n3 RIN 9\n0 @I1@ INDI\n1 NAME John /Smith/\n"
    ged.write_text(head + "1 BIRT\n2 DATE 1900\n")
    first = ancestry.import_tree(s.path, ged, user="ben", apply=True)
    ged.write_text(head + "1 BIRT\n2 DATE 1965\n")
    again = ancestry.import_tree(s.path, ged, user="ben")
    assert not any(m["how"] == "earlier import" for m in again["matched"])
    assert first["new"][0]["id"] not in [m["id"] for m in again["matched"]]


def test_new_names_stay_unique_however_often_imported(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    ged = tmp_path / "t.ged"
    ged.write_text("0 HEAD\n0 @I1@ INDI\n1 NAME /Smith/\n")
    names = [ancestry.import_tree(s.path, ged, user="ben", apply=True)["new"][0]["name"]
             for _ in range(4)]
    assert names == ["Unknown Smith", "Unknown Smith (I1)", "Unknown Smith (I1 2)",
                     "Unknown Smith (I1 3)"]


def test_dry_run_on_an_older_faces_db(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    with s.connect(write=True) as db:
        josephine = s.person_id(db, "Josephine Calloway", "t")
    con = sqlite3.connect(s.path)  # as made before the newer name columns
    for col in ("birth_name", "other_names", "given_name", "middle_name", "surname"):
        con.execute(f"ALTER TABLE person_info DROP COLUMN {col}")
    con.commit()
    con.close()
    ged = tmp_path / "t.ged"
    ged.write_text("0 HEAD\n0 @I1@ INDI\n1 NAME Josephine Ruth /Ellsworth/\n"
                   "1 NAME Jo /Calloway/\n2 TYPE aka\n")
    report = ancestry.import_tree(FaceStore(s.path, read_only=True).path, ged)
    assert report["dry_run"] and report["matched"][0]["id"] == josephine
    con = sqlite3.connect(s.path)
    cols = {r[1] for r in con.execute("PRAGMA table_info(person_info)")}
    con.close()
    assert "birth_name" not in cols  # the real file was left as it was


def test_remembered_unnamed_person_needs_the_same_surname(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    ged = tmp_path / "t.ged"
    head = "0 HEAD\n1 SOUR Ancestry\n2 _TREE T\n3 RIN 9\n0 @I1@ INDI\n"
    ged.write_text(head + "1 NAME /Smith/\n")
    ancestry.import_tree(s.path, ged, user="ben", apply=True)
    ged.write_text(head + "1 NAME /Jones/\n")
    again = ancestry.import_tree(s.path, ged, user="ben")
    assert not any(m["how"] == "earlier import" for m in again["matched"])
    ged.write_text(head + "1 NAME /Smith/\n")
    same = ancestry.import_tree(s.path, ged, user="ben")
    assert [m["how"] for m in same["matched"]] == ["earlier import"]
    # Once named, "Unknown Smith" is still the same person: Mary Smith fits, Mary Jones not.
    ged.write_text(head + "1 NAME Mary /Smith/\n")
    assert [m["how"] for m in ancestry.import_tree(s.path, ged)["matched"]] == ["earlier import"]
    ged.write_text(head + "1 NAME Mary /Jones/\n")
    assert not any(m["how"] == "earlier import"
                   for m in ancestry.import_tree(s.path, ged)["matched"])


def test_new_places_and_sources_join_the_notes(tmp_path):
    s = FaceStore(tmp_path / "faces.db")
    ged = tmp_path / "t.ged"
    head = ("0 HEAD\n1 SOUR Ancestry\n2 _TREE T\n3 RIN 9\n0 @S1@ SOUR\n1 TITL Death register\n"
            "0 @I1@ INDI\n1 NAME John /Smith/\n1 BIRT\n2 DATE 1900\n2 PLAC Elm Falls\n")
    ged.write_text(head)
    pid = ancestry.import_tree(s.path, ged, user="ben", apply=True)["new"][0]["id"]
    ged.write_text(head + "1 DEAT\n2 DATE 1975\n2 PLAC Boise\n1 SOUR @S1@\n")
    ancestry.import_tree(s.path, ged, user="ben", apply=True)
    notes = s.person_info(pid)["notes"]
    assert notes.count("born in Elm Falls") == 1
    assert "died in Boise" in notes and "Death register" in notes
    # Nothing new: the notes stay as they are.
    ancestry.import_tree(s.path, ged, user="ben", apply=True)
    assert s.person_info(pid)["notes"] == notes
