"""The big lists the page starts with, as the browser may keep them (Plumbing.send_kept),
and the page that names its scripts."""

import json
import re

from test_site import _client, lib  # noqa: F401  (fixture)
from test_site_albums import _post
from test_site_visibility import _login, site  # noqa: F401  (fixture)

LISTS = ("library", "items", "people", "collections")


def _ask(call, base, name, who=None, tag=None):
    query = f"?as={who}" if who else ""
    return call(f"{base}/api/{name}{query}", headers={"If-None-Match": tag} if tag else None)


def test_a_list_is_kept_for_the_login_it_is_for(site):  # noqa: F811
    base, _, _ = site
    ben = _login(base, "ben")
    _ask(ben, base, "people")  # (who is on the stills: the library names them once that is known)
    for name in LISTS:
        status, headers, body = _ask(ben, base, name, "ben")
        assert (status, headers["Cache-Control"]) == (200, "private, no-cache"), name
        assert "generated_at" not in json.loads(body)
        # The same again: nothing is sent.
        status, again, nothing = _ask(ben, base, name, "ben", headers["ETag"])
        assert (status, nothing, again["ETag"]) == (304, b"", headers["ETag"]), name
        # Asked for by nobody's name, or by another login's: never kept.
        for who in (None, "walt"):
            status, headers, body = _ask(ben, base, name, who, headers["ETag"] if who else None)
            assert (status, headers["Cache-Control"], headers["ETag"]) == (200, "no-store", None), name
            assert body


def test_another_login_is_never_told_still_the_same(site):  # noqa: F811
    base, _, ids = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    tag = _ask(ben, base, "items", "ben")[1]["ETag"]
    status, _, body = _ask(walt, base, "items", "ben", tag)
    assert status == 200 and f"photo:{ids['josephine.jpg']}" not in body.decode()
    status, headers, _ = _ask(walt, base, "items", "walt", tag)
    assert status == 200 and headers["ETag"] != tag
    # Signed out: nothing, whatever the browser says it has.
    assert _ask(_client(), base, "items", "ben", tag)[0] == 401


def test_a_change_is_sent_at_once(site):  # noqa: F811
    base, _, _ = site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    kept = {n: _ask(walt, base, n, "walt")[1]["ETag"] for n in ("library", "collections")}
    assert _post(walt, base + "/api/favorites", {"item": "scene:13:2", "on": True})[0] == 200
    status, _, body = _ask(walt, base, "collections", "walt", kept["collections"])
    assert status == 200 and json.loads(body)["favorites"] == ["scene:13:2"]
    # A video made private is gone from the next answer of a login that had it.
    assert _post(ben, base + "/api/visibility", {"items": ["scene:13:1"], "level": "private"})[0] == 200
    status, _, body = _ask(walt, base, "library", "walt", kept["library"])
    assert status == 200 and [s["id"] for s in json.loads(body)["scenes"]] == ["13:2"]


def test_photos_still_being_gathered_are_not_kept(site, monkeypatch):  # noqa: F811
    base, app, _ = site
    ben = _login(base, "ben")
    monkeypatch.setattr(app, "items_payload", lambda: {"items": [], "warming": True})
    _, headers, _ = _ask(ben, base, "items", "ben")
    assert (headers["Cache-Control"], headers["ETag"]) == ("no-store", None)


def test_signing_out_clears_what_was_kept(site):  # noqa: F811
    base, _, _ = site
    ben = _login(base, "ben")
    status, headers, _ = ben(base + "/api/logout", "POST", {})
    assert (status, headers["Clear-Site-Data"]) == (200, '"cache"')


def test_the_page_names_all_its_scripts(site):  # noqa: F811
    base, _, _ = site
    page = _client()(base + "/")[2].decode()
    named = re.findall(r'<link rel="modulepreload" href="(/static/v/[^"]+\.js)">', page)
    assert "<!-- scripts -->" not in page and len(named) == len(set(named)) > 10
    status, headers, _ = _client()(base + named[0])
    assert status == 200 and "immutable" in headers["Cache-Control"]
