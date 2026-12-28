"""Things that belong to someone: the owner alone chooses who else sees them, and what
they keep private is seen by them and the keeper of the server, nobody else."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site.access import Access
from homevideo.site.store import Store


def _share(call, base, **body):
    code, _, out = call(f"{base}/api/visibility", "POST", body)
    return code, json.loads(out)


def _keys(call, base):
    return {i["key"]: i for i in _get(call, f"{base}/api/items")[1]["items"]}


def test_owner_rules():
    owners = {"photo:1": "walt", "photo:2": "ben", "photo:3": "walt"}
    rules = {"photo:3": {"level": "logins", "logins": ["flora", "walt"]}}

    def access(name, admin=False):
        return Access(rules, {"username": name, "is_admin": admin}, owners, "ben")
    walt, ben, vera, flora = access("walt"), access("ben", True), access("vera", True), access("flora")
    assert walt.photo(1) and ben.photo(1)  # private: its owner and the keeper
    assert not vera.photo(1) and not flora.photo(1)  # not even another admin
    assert ben.photo(2) and not walt.photo(2) and not vera.photo(2)
    assert flora.photo(3) and ben.photo(3) and not vera.photo(3)
    assert vera.photo(4)  # nobody's: as before
    assert walt.may_share("photo:1") and not ben.may_share("photo:1")
    assert ben.may_share("photo:4") and not walt.may_share("photo:4")
    assert walt.rule("photo:1") == {"level": "private", "logins": ["walt"]}
    assert ben.rule("photo:1") is None
    assert not Access(rules, None, owners, None).photo(1)


def test_private_is_for_the_owner_and_the_keeper(site):  # noqa: F811
    base, app, ids = site
    app.store.set_user("vera", "Vera", "testpassword")
    app.store.update_user("vera", is_admin=True)
    walt, ben, vera, flora = (_login(base, n) for n in ("walt", "ben", "vera", "flora"))
    mid = ids["josephine.jpg"]
    key = f"photo:{mid}"
    assert _get(walt, f"{base}/api/library")[1]["photos"] is False
    app.store.set_visibility(key, "family", [], "ben")
    app.store.set_owner([key], "walt")  # and private, whatever it was before
    # (Photos are not on for the family: what is one's own does not wait for that.)
    assert list(_keys(walt, base)) == [key]
    assert _keys(walt, base)[key]["owner"] == {"login": "walt", "name": "Walt", "level": "private"}
    assert _keys(walt, base)[key]["visibility"] == {"level": "private", "logins": ["walt"]}
    seen = _keys(ben, base)[key]  # the keeper sees it, and whose it is
    assert seen["owner"]["login"] == "walt" and "visibility" not in seen
    assert seen["candidate"] is False
    only_me = _get(ben, f"{base}/api/photos?show=private")[1]["photos"]
    assert mid not in [p["id"] for p in only_me]  # ("Only me" would not be true)
    assert key not in _keys(vera, base) and _keys(flora, base) == {}
    for call, code in ((walt, 200), (ben, 200), (vera, 404), (flora, 404)):
        for url in (f"/media/photo/{mid}/thumb", f"/api/photo/{mid}"):
            assert call(base + url)[0] == code
    # The other admin is not told of it anywhere either.
    assert _get(vera, f"{base}/api/photos?show=private")[1]["total"] == 0
    assert mid not in [p["id"] for p in _get(vera, f"{base}/api/photos")[1]["photos"]]
    assert "Some Friend" not in json.dumps(_get(vera, f"{base}/api/people")[1])


def test_only_the_owner_shares(site):  # noqa: F811
    base, app, ids = site
    app.store.set_user("vera", "Vera", "testpassword")
    app.store.update_user("vera", is_admin=True)
    walt, ben, vera, flora = (_login(base, n) for n in ("walt", "ben", "vera", "flora"))
    mine, other = f"photo:{ids['josephine.jpg']}", f"photo:{ids['tabitha.jpg']}"
    assert _share(flora, base, items=[mine], level="family")[0] == 403  # owns nothing
    app.store.set_owner([mine], "walt")
    # Not an admin, not even the keeper, and neither to share it nor to reset it.
    for level in ("family", "private", None):
        assert _share(ben, base, items=[mine], level=level)[0] == 403
        assert _share(ben, base, items=[other, mine], level=level)[0] == 403
        assert _share(vera, base, items=[mine], level=level)[0] == 404
    assert app.store.visibility() == {}
    # Its owner may, with what is theirs and nothing else.
    assert _share(walt, base, items=[mine, other], level="family")[0] == 404
    assert _share(walt, base, items=["scene:13:1"], level="private")[0] == 403
    code, out = _share(walt, base, items=[mine], level="logins", logins=["flora"])
    assert code == 200 and out["rules"] == {mine: {"level": "logins", "logins": ["flora", "walt"]}}
    row = _keys(flora, base)[mine]["owner"]  # (and when, for Home's "New from the family")
    assert row == {"login": "walt", "name": "Walt", "level": "logins", "since": app.store.visibility()[mine]["at"]}
    assert "since" not in _keys(walt, base)[mine]["owner"]
    assert "visibility" not in _keys(flora, base)[mine]
    assert mine not in _keys(vera, base)
    code, back = _share(walt, base, undo=out["undo"])
    assert code == 200 and back["rules"] == {mine: {"level": "private", "logins": ["walt"]}}
    assert _keys(flora, base) == {}
    # Back to no rule is private too, never "admins".
    assert _share(walt, base, items=[mine], level="family")[0] == 200
    assert mine in _keys(flora, base) and mine in _keys(vera, base)
    assert mine not in _get(ben, f"{base}/api/visibility")[1]["rules"]
    # Another admin it is shared with is told of the others, for Manage's counts.
    assert _share(walt, base, items=[mine], level="logins", logins=["flora", "vera"])[0] == 200
    assert _keys(vera, base)[mine]["owner"]["logins"] == ["flora", "vera", "walt"]
    assert "logins" not in _keys(flora, base)[mine]["owner"]
    assert _share(walt, base, items=[mine], level=None)[0] == 200
    assert _keys(flora, base) == {} and mine not in _keys(vera, base)


def test_an_undo_does_not_reach_what_became_someones(site):  # noqa: F811
    base, app, ids = site
    ben, photo = _login(base, "ben"), f"photo:{ids['tabitha.jpg']}"
    _, out = _share(ben, base, items=[photo], level="family")
    _, out = _share(ben, base, items=[photo, "scene:13:1"], level="private")
    app.store.set_owner([photo], "walt")
    assert _share(ben, base, undo=out["undo"])[1]["rules"] == {"scene:13:1": None}
    assert photo not in app.store.visibility()


def test_who_is_told_of_the_others(site):  # noqa: F811
    base, app, ids = site
    walt = _login(base, "walt")
    assert "circle" not in _get(walt, f"{base}/api/library")[1]
    app.store.set_owner([f"photo:{ids['tabitha.jpg']}"], "walt")
    lib = _get(walt, f"{base}/api/library")[1]  # noqa: F811
    assert lib["circle"]["keeper"] == "ben" and "sharing" not in lib
    assert {"username": "flora", "display_name": "Flora"} in lib["circle"]["logins"]
    assert "circle" not in _get(_login(base, "flora"), f"{base}/api/library")[1]


def test_the_keeper_stays_the_same(tmp_path):
    store = Store(tmp_path / "site.db")
    assert store.keeper() is None
    for name in ("abe", "ben", "walt"):
        store.set_user(name, name.title(), "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_owner(["photo:1"], "walt")
    store.update_user("abe", is_admin=True)  # an older login, an admin later
    assert store.keeper() == "ben"
    store.update_user("ben", is_admin=False)
    assert store.keeper() == "ben"
    assert Store(tmp_path / "site.db").owners() == {"photo:1": "walt"}
    for wrong in (["scene:1:1"], ["person:3"]):
        with pytest.raises(ValueError):
            store.set_owner(wrong, "walt")
    with pytest.raises(ValueError):
        store.set_owner(["photo:2"], "nobody")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_the_page_names_everyone_who_sees_a_private_thing():
    """Wherever the page says "private" it names the keeper too, and nobody it leaves
    out of the words sees the thing: not even another admin."""
    script = """
const js = process.argv[1];
const {setCircle, whoSees, sharedWithMe, onlySee, onlyYou, everyone, seenWith, mayShare, keeperToo, manySee} = await import(js + "/owners.js");
const {seesIt, sharedWith, setSharing, mineOf, neverShared, THEIRS} = await import(js + "/search.js");
const logins = [["ben", "Ben Calloway"], ["walt", "Walt Calloway"], ["flora", "Flora Calloway"], ["vera", "Vera Holt"]]
  .map(([username, display_name]) => ({username, display_name}));
const circle = {keeper: "ben", logins};
const thing = (level, me, picked = []) => ({kind: "photo", owner: {login: "walt", name: "Walt Calloway", level, ...(["ben", "vera"].includes(me) ? {logins: picked} : {})},
  ...(me === "walt" ? {visibility: {level, logins: picked}} : {})});
const say = (me, level, picked) => { setCircle(circle, me); const w = whoSees(thing(level, me, picked)); return [w.dark, w.title, w.note]; };
const out = {
  mine: say("walt", "private"), some: say("walt", "logins", ["walt", "flora"]), all: say("walt", "family"),
  keeper: say("ben", "private"), keeperSome: say("ben", "logins", ["walt", "flora"]), other: say("flora", "logins"), admin: say("vera", "logins", ["flora", "walt", "vera"]),
};
// Home's "New from the family": what someone chose to show this login, not what the keeper sees anyway.
const told = (me, level, picked) => { setCircle(circle, me); return sharedWithMe(thing(level, me, picked)); };
out.told = [told("flora", "family"), told("flora", "logins"), told("ben", "family"), told("ben", "logins", ["walt", "ben"]), told("vera", "logins", ["walt", "vera"]),
  told("ben", "logins", ["walt", "flora"]), told("ben", "private"), told("walt", "family")];
setCircle(circle, "walt");
out.words = [onlyYou(), everyone(), seenWith(["vera"]), mayShare(thing("private", "walt"), false)];
setCircle(circle, "ben");
out.bens = [onlyYou(), mayShare(thing("private", "ben"), true), mayShare({kind: "photo"}, true)];
setSharing({logins: logins.map(u => ({...u, is_admin: ["ben", "vera"].includes(u.username)})), photos_family: false}, "ben");
out.sees = Object.fromEntries([["private", []], ["logins", ["walt", "flora"]], ["family", []]].map(([level, picked]) =>
  [level, logins.map(u => ({...u, is_admin: u.username === "vera" || u.username === "ben"})).filter(u => seesIt(u, thing(level, "ben", picked))).map(u => u.username)]));
out.filed = [sharedWith(thing("private", "ben")) === THEIRS, sharedWith(thing("family", "ben"))];
// My things: private is what nobody else sees, however it got here.
const plainly = (kind, rule) => ({...(kind ? {kind} : {}), ...(rule ? {visibility: {level: rule, logins: ["ben", ...(rule === "logins" ? ["flora"] : [])]}} : {})});
const filed = () => [thing("private", "ben"), thing("family", "ben"), {owner: {login: "ben", level: "private"}}, plainly("photo"), plainly("document"), plainly("document", "logins"),
  plainly("photo", "family"), plainly(""), plainly("", "private")].map(mineOf);
const mayAlso = {logins: logins.map(u => ({...u, is_admin: u.username === "ben"})), photos_family: false};
setSharing(mayAlso, "ben"); out.my = filed(); out.never = [neverShared()];
setSharing({...mayAlso, photos_family: true}, "ben"); out.myOn = filed();
setSharing({logins: logins.map(u => ({...u, is_admin: ["ben", "vera"].includes(u.username)})), photos_family: false}, "ben"); out.myTwo = filed(); out.never.push(neverShared());
setSharing(null, "walt"); setCircle(circle, "walt"); out.walts = [thing("private", "walt"), thing("family", "walt"), plainly(""), plainly("photo")].map(mineOf);
// Another admin, sharing many at once: their own things, and ones that are nobody's.
setCircle(circle, "vera");
const own = {owner: {login: "vera", level: "private"}}, plain = {kind: "photo"};
const many = (level, logins, ...list) => manySee({level, logins}, list);
out.only = [[own], [plain], [own, plain], []].map(onlySee);
out.many = [many("private", [], own), many("logins", ["walt"], own), many("private", [], plain), many("private", [], own, plain),
  many("logins", ["flora", "walt"], plain), many("logins", ["ben"], own), many("family", [], own), keeperToo({level: "private", logins: []}, [plain])];
setCircle(circle, "ben");
out.many.push(manySee({level: "private", logins: []}, [{owner: {login: "ben", level: "private"}}]));
console.log(JSON.stringify(out));
"""
    js = Path(__file__).parents[1] / "src/homevideo/site/static/js"
    out = json.loads(subprocess.run(["node", "--input-type=module", "-e", script, str(js)], text=True,
                                    capture_output=True, check=True).stdout)
    assert out["told"] == [True] * 5 + [False] * 3
    only, shared = "Private", "Shared by me"
    assert out["my"] == ["", "", only, only, only, shared, only, "", only]  # (photos are not on: nobody sees that one yet)
    assert out["myOn"] == ["", "", only, only, only, shared, shared, "", only]
    assert out["myTwo"] == ["", "", only, "", "", shared, shared, "", only]  # what another admin sees is not private
    assert "That is also so" in out["never"][0] and out["never"][1].endswith("manages the site: you and Vera Holt.")
    # What is nobody's and only another admin sees, the keeper doesn't see either.
    assert out["only"] == ["only you and Ben", "only you", "only you (and Ben, for what you added yourself)", "only you and Ben"]
    assert out["walts"] == [only, shared, "", ""]
    assert out["mine"] == [True, "Private: only you and Ben", ""]
    assert out["some"] == [False, "You, Flora and Ben", "Nobody else sees this"]
    assert out["all"] == [False, "Everyone in the family sees this", "Flora, Vera and Ben"]
    assert out["keeper"][:2] == [True, "Private: only Walt and you"]
    assert "Only Walt can share it" in out["keeper"][2]
    assert out["keeperSome"][:2] == [False, "Walt shared this with Flora"]
    assert out["other"] == [False, "Walt shared this with you", ""]
    assert out["admin"] == [False, "Walt shared this with you and Flora", ""]
    assert out["words"] == ["only you and Ben", "Flora, Vera and Ben", "Vera and Ben", True]
    assert out["bens"] == ["only you", False, True]
    assert out["sees"] == {"private": ["ben", "walt"], "logins": ["ben", "walt", "flora"],
                           "family": ["ben", "walt", "flora", "vera"]}
    assert out["filed"] == [True, "Everyone"]
    assert out["many"] == [
        "Only you and Ben", "Only you, Walt and Ben", "Only you", "Only you (and Ben, for what you added yourself)",
        "Only you, Flora and Walt", "Only you and Ben", "Everyone in the family", "", "Only you"]
