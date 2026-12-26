"""People given by id in what a login sends: beside a field that names a person
the same field with ``_id`` says who is meant, and the id decides (the page's
copy of a name can be an old one)."""

import json

from test_site import _client, lib, server  # noqa: F401  (fixtures)
from test_site_faces import _login, _people, site  # noqa: F401  (fixture)
from test_site_people_links import _admin, _person
from test_site_shared_names import _list, _named

from homevideo.site.web.common import NO_PERSON, names_by_id


def test_names_filled_in_from_ids():
    called = {1: "Ann", 2: "Bob (b. 1950)"}
    body = {"name": "Flora", "name_id": 1, "other": "Bob", "other_id": 2, "with_id": None,
            "people": ["Bob", "Greta", "old Ann"], "people_ids": [2, None, 1],
            "changes": {"new_id": 2, "rows": [{"person_id": 1}]}, "id": 7, "ids": [3, 4]}
    assert names_by_id(body, called.get) is None
    # The id decides, the id fields are gone, and nothing else is touched.
    assert body == {"name": "Ann", "other": "Bob (b. 1950)", "people": ["Bob (b. 1950)", "Greta", "Ann"],
                    "changes": {"new": "Bob (b. 1950)", "rows": [{"person": "Ann"}]},
                    "id": 7, "ids": [3, 4]}
    assert names_by_id({"name_id": 9}, called.get) == NO_PERSON
    assert names_by_id({"people": ["x"], "people_ids": [9]}, called.get) == NO_PERSON
    assert names_by_id({"deep": [{"name_id": 9}]}, called.get) == NO_PERSON
    for wrong in ("1", 1.0, True, [1], {}):
        assert names_by_id({"name_id": wrong}, called.get) == "a person's id is a number"
        assert names_by_id({"people": ["x"], "people_ids": [wrong]}, called.get) == "a person's id is a number"
    for names, ids in ((["a"], [1, 2]), (["a", "b"], [1]), (None, [1]), ("a", [1]), (["a"], 1)):
        body = {"people_ids": ids} if names is None else {"people": names, "people_ids": ids}
        assert "one id (or null) for each name" in names_by_id(body, called.get)


def test_a_person_by_id_whatever_the_page_calls_them(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Buster"})
    ben(base + "/api/people/assign", "POST", {"ids": [other], "name": "Bob"})
    buster, bob = _person(faces, "Buster"), _person(faces, "Bob")

    # Renamed in another window: this page still calls him Buster, and means him.
    ben(base + "/api/people/rename", "POST", {"name": "Buster", "new": "Grandpa"})
    res = json.loads(ben(base + "/api/people/info", "POST",
                         {"name": "Buster", "name_id": buster, "born": "1926"})[2])
    assert res["info"]["born"] == "1926" and faces.person_info(buster)["born"] == "1926"
    # With no name at all, and for the other people of a change.
    carl = json.loads(ben(base + "/api/people/new", "POST", {"name": "Carl"})[2])["id"]
    assert ben(base + "/api/people/family", "POST",
               {"name_id": buster, "action": "child", "other_id": carl})[0] == 200
    tree = json.loads(ben(base + f"/api/person?id={carl}")[2])
    assert [p["name"] for p in tree["family"]["parents"]] == ["Grandpa"]
    assert ben(base + "/api/people/rename", "POST",
               {"name": "Buster", "name_id": buster, "new": "Gilbert E"})[0] == 200
    assert _named(ben, base)["Gilbert E"] == buster
    # A People list: each entry is who its id says, a typed name beside them.
    status, _, body = ben(base + "/api/scenes/13%3A1", "PATCH",
                          {"people": ["Buster", "Imogen", "Robert"], "people_ids": [buster, None, bob]})
    res = json.loads(body)
    assert status == 200 and res["people"] == ["Gilbert E", "Imogen", "Bob"]
    assert res["people_ids"] == [buster, None, bob]
    assert _list(tmp_path, faces, "13:1") == (["Gilbert E", "Imogen", "Bob"], [buster, None, bob])
    # Sharing his photos, his visibility and a merge, all by id.
    status, _, body = ben(base + "/api/photo-people", "POST", {"name_id": bob, "on": True})
    assert status == 200 and json.loads(body)["share_people"] == ["Bob"]
    res = json.loads(ben(base + "/api/person-visibility", "POST",
                         {"name_id": bob, "level": "private"})[2])
    assert res["rule"]["level"] == "private"
    assert ben(base + "/api/person-visibility", "POST", {"name_id": bob, "level": None})[0] == 200
    status, _, body = ben(base + "/api/people/rename", "POST", {"name_id": bob, "new_id": buster})
    res = json.loads(body)
    assert status == 200, body
    assert res["name"] == "Gilbert E" and "Bob" not in _named(ben, base)
    # Someone merged away is the person they became.
    res = json.loads(ben(base + "/api/people/info", "POST", {"name_id": bob, "nickname": "Bo"})[2])
    assert res["name"] == "Gilbert E" and faces.person_info(buster)["nickname"] == "Bo"


def test_an_id_that_is_nobody_or_nobody_this_login_may_see(site, tmp_path):
    base, faces, found, other = site
    ben = _admin(base, tmp_path)
    walt = _login(base, "walt")
    ben(base + "/api/people/assign", "POST", {"ids": [found], "name": "Zelda Quince"})
    zelda = _person(faces, "Zelda Quince")
    ben(base + "/api/person-visibility", "POST", {"name_id": zelda, "level": "private"})
    before = faces.person_info(zelda)

    def asked(call, pid):
        return [call(base + path, method, body)[::2] for path, method, body in (
            ("/api/people/info", "POST", {"name_id": pid, "born": "1931"}),
            ("/api/people/info", "POST", {"name": "Gilbert", "name_id": pid, "born": "1931"}),
            ("/api/people/family", "POST", {"name": "Gilbert", "action": "partner", "other_id": pid}),
            ("/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"], "people_ids": [pid]}),
            ("/api/people/assign", "POST", {"ids": [other], "name_id": pid}))]
    # Her id is answered exactly as an id nobody has.
    hers, nobodys = asked(walt, zelda), asked(walt, 99999)
    assert all(status == 404 for status, _ in hers)
    assert [json.loads(b) for _, b in hers] == [json.loads(b) for _, b in nobodys]
    assert faces.person_info(zelda) == before and _people(walt, base) == ["Gilbert"]
    # An id is a whole number; a list of ids goes with its names.
    assert ben(base + "/api/people/info", "POST", {"name_id": "7", "born": "1931"})[0] == 400
    assert ben(base + "/api/scenes/13%3A1", "PATCH", {"people": ["Gilbert"], "people_ids": []})[0] == 400
    # A null id is no id: the name is what was typed.
    assert ben(base + "/api/people/info", "POST",
               {"name": "Zelda Quince", "name_id": None, "born": "1931"})[0] == 200


def test_a_site_without_faces_knows_nobody_by_id(server):  # noqa: F811
    call = _client()
    call(server + "/api/login", "POST", {"username": "ben", "password": "testpassword"})
    # Its People lists are typed names: with no id, as ever; no id is anyone's.
    status, _, body = call(server + "/api/scenes/13%3A1", "PATCH",
                           {"people": ["Gilbert", "Imogen"], "people_ids": [None, None]})
    assert status == 200 and json.loads(body)["people"] == ["Gilbert", "Imogen"]
    assert call(server + "/api/scenes/13%3A1", "PATCH",
                {"people": ["Gilbert"], "people_ids": [1]})[0] == 404
