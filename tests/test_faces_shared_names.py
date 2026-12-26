"""Two people may have one name (homevideo.faces.labels): each is told apart by a
label, worked out again whenever who shares the name, or what is known of them,
changes; a bare shared name means nobody in particular."""

import pytest

from homevideo.faces.labels import NAME_MAX, AmbiguousName
from homevideo.faces.store import FaceStore


def _names(store):
    with store.connect() as db:
        return {r["id"]: (r["name"], r["plain_name"]) for r in db.execute(
            "SELECT id, name, plain_name FROM person WHERE name <> '' AND merged_into IS NULL")}


@pytest.fixture
def store(tmp_path):
    store = FaceStore(tmp_path / "faces.db")
    with store.connect(write=True) as db:
        store.person_id(db, "Oscar Calloway", "ben")
        store.person_id(db, "Grandpa", "ben")
    return store


def test_someone_else_of_the_name_is_told_apart(store):
    # Nearly everyone: the label is the name, and nothing else is kept.
    assert _names(store) == {1: ("Oscar Calloway", ""), 2: ("Grandpa", "")}
    son, batch = store.new_person("Oscar Calloway", "ben")
    # Neither goes by the bare name now: it means nobody in particular.
    assert _names(store) == {1: ("Oscar Calloway (1)", "Oscar Calloway"), 2: ("Grandpa", ""),
                             son: ("Oscar Calloway (2)", "Oscar Calloway")}
    with store.connect(write=True) as db:
        with pytest.raises(AmbiguousName) as err:
            store.person_id(db, "oscar  calloway", "ben")
        assert [p["name"] for p in err.value.people] == ["Oscar Calloway (1)", "Oscar Calloway (2)"]
        assert "(1)" not in str(err.value)  # who may hear of whom is the site's to say
        assert store.person_id(db, "Oscar Calloway", "ben", create=False) is None
        assert store.person_id(db, "oscar calloway (2)", "ben") == son
    with pytest.raises(AmbiguousName):
        store.assign([], "Oscar Calloway", "ben")
    assert store.several("Oscar Calloway") == [{"id": 1, "name": "Oscar Calloway (1)"},
                                               {"id": son, "name": "Oscar Calloway (2)"}]
    assert store.several("Oscar Calloway (2)") == [] and store.several("Grandpa") == []
    assert store.plain_names() == {1: "Oscar Calloway", son: "Oscar Calloway"}
    # A birth year says who is who; the one without is still told apart by place.
    born = store.set_person_info(son, {"born": "1978-06-01"}, "ben")
    assert _names(store)[son] == ("Oscar Calloway (b. 1978)", "Oscar Calloway")
    assert _names(store)[1] == ("Oscar Calloway (1)", "Oscar Calloway")
    store.set_person_info(1, {"born": "1920"}, "ben")
    assert _names(store)[1] == ("Oscar Calloway (b. 1920)", "Oscar Calloway")
    assert [h["born"] for h in store.holders("Oscar Calloway")] == ["1920", "1978-06-01"]
    # The same year tells nobody apart.
    same = store.set_person_info(1, {"born": "1978"}, "ben")
    assert [n for n, _ in _names(store).values()] == ["Oscar Calloway (1)", "Grandpa", "Oscar Calloway (2)"]
    store.undo(same, "ben")
    assert _names(store)[1][0] == "Oscar Calloway (b. 1920)"
    # Every label they went by is still a name of theirs (for who may see them).
    assert store.names_of([1]) == {"Oscar Calloway", "Oscar Calloway (1)", "Oscar Calloway (b. 1920)"}
    assert "Oscar Calloway (b. 1920)" not in store.names_of([son])
    # Undo takes the birth year, then the person, away: the name is one person's again.
    store.undo(born, "ben")
    assert _names(store)[son][0] == "Oscar Calloway (2)"
    store.undo(batch, "ben")
    assert _names(store) == {1: ("Oscar Calloway", ""), 2: ("Grandpa", "")}


def test_a_new_person_with_a_birth_date_and_a_free_name(store):
    pid, batch = store.new_person("Kate Calloway", "ben", born="1950")
    assert _names(store)[pid] == ("Kate Calloway", "") and store.person_info(pid)["born"] == "1950"
    assert not store.person_info(pid)["born_approx"]
    store.undo(batch, "ben")
    assert pid not in _names(store) and store.person_info(pid)["born"] == ""
    # A guessed birth year stays a guess ("about 1950"), and no date is no guess.
    pid, _ = store.new_person("Kate Calloway", "ben", born="1950", born_approx=True)
    info = store.person_info(pid)
    assert _names(store)[pid][0] == "Kate Calloway" and (info["born"], info["born_approx"]) == ("1950", 1)
    pid, _ = store.new_person("Peg Calloway", "ben", born_approx=True)
    assert not store.person_info(pid)["born_approx"]
    with pytest.raises(ValueError):
        store.new_person("Kate Calloway", "ben", born="in May")
    with pytest.raises(ValueError):
        store.new_person("  ", "ben")


def test_renaming_onto_a_name_someone_has(store):
    # As before: a name another person has means that person (a merge)...
    merged = store.rename_person(2, "Oscar Calloway", "ben")
    assert _names(store) == {1: ("Oscar Calloway", "")}
    store.undo(merged, "ben")
    # ...unless they are told to be two people.
    apart = store.rename_person(2, "Oscar Calloway", "ben", apart=True)
    assert _names(store) == {1: ("Oscar Calloway (1)", "Oscar Calloway"),
                             2: ("Oscar Calloway (2)", "Oscar Calloway")}
    # Whom a third would be merged into is not for the store to guess.
    with store.connect(write=True) as db:
        third = store.person_id(db, "Ossie", "ben")
    with pytest.raises(AmbiguousName):
        store.rename_person(third, "Oscar Calloway", "ben")
    # Their own name spelled another way is no question of whom, though.
    again = store.rename_person(2, "Oscar  CALLOWAY", "ben")
    assert _names(store)[2] == ("Oscar CALLOWAY (2)", "Oscar CALLOWAY")
    store.undo(again, "ben")
    assert _names(store)[2] == ("Oscar Calloway (2)", "Oscar Calloway")
    store.rename_person(third, "Oscar Calloway (1)", "ben")  # the label says whom
    assert third not in _names(store) and store.named_person(third)["id"] == 1
    # Undo of the rename: the old name back, and the other alone with theirs.
    store.undo(apart, "ben")
    assert _names(store) == {1: ("Oscar Calloway", ""), 2: ("Grandpa", "")}


def test_leaving_a_shared_name_and_coming_back(store):
    son, _ = store.new_person("Oscar Calloway", "ben", born="1978")
    assert _names(store)[1] == ("Oscar Calloway (1)", "Oscar Calloway")
    away = store.rename_person(son, "Ossie Calloway", "ben")
    assert _names(store) == {1: ("Oscar Calloway", ""), 2: ("Grandpa", ""),
                             son: ("Ossie Calloway", "")}
    # Taking that back shares the name again (it was shared when they left it).
    store.undo(away, "ben")
    assert _names(store)[son] == ("Oscar Calloway (b. 1978)", "Oscar Calloway")
    assert _names(store)[1] == ("Oscar Calloway (1)", "Oscar Calloway")
    # The two are one person after all: the survivor is the only one of the name.
    merged = store.merge_people(son, 1, "ben")
    assert _names(store) == {1: ("Oscar Calloway", ""), 2: ("Grandpa", "")}
    with store.connect() as db:  # the label merged away still means the survivor
        assert store.person_id(db, "Oscar Calloway (b. 1978)", "ben", create=False) == 1
    store.undo(merged, "ben")
    assert _names(store)[son] == ("Oscar Calloway (b. 1978)", "Oscar Calloway")
    assert _names(store)[1] == ("Oscar Calloway (1)", "Oscar Calloway")


def test_a_name_that_was_one_persons_alone_has_to_be_free_again(store):
    batch = store.rename_person(2, "Buster", "ben")
    with store.connect(write=True) as db:
        store.person_id(db, "Grandpa", "ben")  # someone else took the old name
    with pytest.raises(RuntimeError, match="someone else is called Grandpa"):
        store.undo(batch, "ben")


def test_the_bare_name_someone_had_stays_a_name_of_theirs(store):
    # Oscar Calloway got his name with no rename (a face was named): nothing but the
    # label kept when a namesake came says what was written "Oscar Calloway" was his.
    son, _ = store.new_person("Oscar Calloway", "ben")
    store.rename_person(1, "Buster", "ben")
    assert _names(store) == {1: ("Buster", ""), 2: ("Grandpa", ""), son: ("Oscar Calloway", "")}
    assert "Oscar Calloway" not in store.names_of([1])  # (the son's own name now)
    store.rename_person(son, "Greta", "ben")
    assert "Oscar Calloway" in store.names_of([1])  # nobody's now: still his


def test_a_name_theirs_alone_is_not_free_while_others_share_it(store):
    # Grandpa is Greta now, and two others are called Grandpa since: neither goes
    # by the bare name, but it is not free for him to come back to.
    renamed = store.rename_person(2, "Greta", "ben")
    first, _ = store.new_person("Grandpa", "ben")
    second, _ = store.new_person("Grandpa", "ben")
    before = _names(store)
    assert before[first][0] == "Grandpa (1)" and before[second][0] == "Grandpa (2)"
    with pytest.raises(RuntimeError, match="someone else is called Grandpa now"):
        store.undo(renamed, "ben")
    assert _names(store) == before


def test_a_label_is_never_longer_than_a_name_may_be(store):
    from homevideo.site.web.common import NAME_MAX as taken_by_the_site, name_fault
    assert taken_by_the_site == NAME_MAX
    # Too long to tell two people apart within what a name may be: not shared.
    long = "N" * NAME_MAX
    store.rename_person(1, long, "ben")
    with pytest.raises(ValueError, match="too long for more than one person"):
        store.new_person(long, "ben")
    with pytest.raises(ValueError, match="too long for more than one person"):
        store.rename_person(2, long, "ben", apart=True)
    assert _names(store) == {1: (long, ""), 2: ("Grandpa", "")}
    # Room for a place but not for a birth year: told apart by place, and the
    # year can still be set.
    name = "N" * (NAME_MAX - 4)
    store.rename_person(1, name, "ben")
    other, _ = store.new_person(name, "ben", "1978")
    store.set_person_info(1, {"born": "1920"}, "ben")
    labels = [n for n, _ in _names(store).values()]
    assert labels == [f"{name} (1)", "Grandpa", f"{name} (2)"]
    assert all(name_fault({"name": n}) is None for n in labels)
    # A shorter name has room for the year.
    store.rename_person(1, "Buster", "ben")
    store.rename_person(other, "Buster", "ben", apart=True)
    assert [n for n, _ in _names(store).values()] == ["Buster (b. 1920)", "Grandpa", "Buster (b. 1978)"]


def test_a_name_merged_into_someone_is_still_theirs(store):
    store.merge_people(1, 2, "ben")  # "Oscar Calloway" now means Grandpa
    with pytest.raises(ValueError, match="merged into someone else"):
        store.new_person("Oscar Calloway", "ben")
    with store.connect(write=True) as db:
        other = store.person_id(db, "Ossie", "ben")
    with pytest.raises(ValueError, match="merged into someone else"):
        store.rename_person(other, "Oscar Calloway", "ben", apart=True)


def test_a_database_from_before_shared_names(tmp_path):
    """An old file gets the column on first open, and reads the same."""
    import sqlite3
    path = tmp_path / "old.db"
    store = FaceStore(path)
    with store.connect(write=True) as db:
        store.person_id(db, "Josephine", "ben")
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE person DROP COLUMN plain_name")
    raw.execute("DROP TABLE person_label")
    raw.commit()
    raw.close()
    old = FaceStore(path, read_only=True)
    assert old.plain_names() == {} and old.names_of([1]) == {"Josephine"}
    assert _names(FaceStore(path)) == {1: ("Josephine", "")}
