"""Recipes on the site: read from plain folders, admins only until shared, a
schema.org feed for apps, pictures served only from inside a recipe's folder."""

import json
import shutil
import subprocess
import threading
from http.server import ThreadingHTTPServer

import pytest
from test_site import _client, lib  # noqa: F401  (fixture)

from homevideo import recipes as R
from homevideo.site.recipes import Recipes
from homevideo.site.server import App, make_handler
from homevideo.site.store import Store

CAKE = """Plum Cake
From: Gilbert
Serves: 8

Ingredients:
- 2 cups flour
- 3 Damson plums

Steps:
1. Bake.
"""


def _jpeg(path):
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    "color=c=red:s=64x48", "-frames:v", "1", str(path)], check=True)


@pytest.fixture
def recipe_site(lib, tmp_path):  # noqa: F811
    store = Store(tmp_path / "site.db")
    store.set_user("ben", "Ben", "testpassword")
    store.update_user("ben", is_admin=True)
    store.set_user("walt", "Walt", "testpassword")
    root = tmp_path / "nas" / "Recipes"
    pic = b"\xff\xd8not really"
    if shutil.which("ffmpeg"):
        _jpeg(tmp_path / "card.jpg")
        pic = (tmp_path / "card.jpg").read_bytes()
    R.save(root, R.from_text(CAKE), files=[("card.jpg", pic)])
    soup = R.normalize({"@type": "Recipe", "name": "Web Soup", "image": "https://x.test/s.jpg",
                        "recipeIngredient": ["water"], "recipeInstructions": "Boil."})
    R.save(root, soup)
    # A secret beside the recipes and a picture name that tries to climb out.
    (root.parent / "secret.jpg").write_bytes(b"secret")
    bad = R.save(root, R.normalize({"@type": "Recipe", "name": "Sneaky"}))
    data = json.loads((bad / "recipe.json").read_text())
    data["image"] = ["../../secret.jpg", "../secret.jpg"]
    (bad / "recipe.json").write_text(json.dumps(data))
    (root / "not-a-recipe").mkdir()
    app = App(lib, store, recipes=Recipes([root], tmp_path / "cache"))
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(app))
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}", app
    httpd.shutdown()


def _login(base, name):
    call = _client()
    call(base + "/api/login", "POST", {"username": name, "password": "testpassword"})
    return call


def _json(call, url):
    status, _, body = call(url)
    return status, json.loads(body) if status == 200 else None


def test_recipes_are_admins_only_until_shared(recipe_site):
    base, app = recipe_site
    ben, walt = _login(base, "ben"), _login(base, "walt")
    assert _json(ben, base + "/api/library")[1]["items"] is True
    rows = {r["id"]: r for r in _json(ben, base + "/api/items")[1]["items"]}
    assert set(rows) == {"plum-cake", "web-soup", "sneaky"}
    cake = rows["plum-cake"]
    assert cake["key"] == "recipe:plum-cake" and cake["kind"] == "recipe"
    assert cake["title"] == "Plum Cake" and cake["people"] == ["Gilbert"]
    assert "Damson" in cake["description"] and cake["pictures"] == 1
    assert cake["visibility"] is None and rows["web-soup"]["pictures"] == 0
    # Whom it came from: on their page, even with no video or face.
    page = _json(ben, base + "/api/person?name=gilbert")
    assert page[0] == 200 and [r["id"] for r in page[1]["recipes"]] == ["plum-cake"]
    full = _json(ben, base + "/api/recipes/plum-cake")[1]
    assert full["@type"] == "Recipe" and full["image"] == ["/media/recipe/plum-cake/file/card.jpg"]
    assert full["recipeIngredient"] == ["2 cups flour", "3 Damson plums"]
    assert full["visibility"] is None
    assert ben(base + "/media/recipe/plum-cake/file/card.jpg")[0] == 200
    # Walt: nothing at all.
    assert _json(walt, base + "/api/library")[1]["items"] is False
    assert _json(walt, base + "/api/items")[1]["items"] == []
    assert _json(walt, base + "/api/recipes")[1] == {"recipes": []}
    assert walt(base + "/api/recipes/plum-cake")[0] == 404
    assert walt(base + "/media/recipe/plum-cake/file/card.jpg")[0] == 404
    assert walt(base + "/media/recipe/plum-cake/thumb")[0] == 404
    # Shared with the family.
    assert ben(base + "/api/visibility", "POST", {"items": ["recipe:plum-cake"],
                                                  "level": "family"})[0] == 200
    rows = _json(walt, base + "/api/items")[1]["items"]
    assert [r["id"] for r in rows] == ["plum-cake"] and "visibility" not in rows[0]
    feed = _json(walt, base + "/api/recipes")[1]["recipes"]
    assert [r["name"] for r in feed] == ["Plum Cake"]
    assert feed[0]["image"] == [f"{base}/media/recipe/plum-cake/file/card.jpg"]
    assert feed[0]["identifier"] == "recipe:plum-cake"
    assert "visibility" not in _json(walt, base + "/api/recipes/plum-cake")[1]
    assert ben(base + "/api/visibility", "POST", {"items": ["recipe:nope"],
                                                  "level": "family"})[0] == 404
    assert walt(base + "/api/recipes")[0] == 200


def test_pictures_stay_inside_the_recipe(recipe_site):
    base, app = recipe_site
    ben = _login(base, "ben")
    full = _json(ben, base + "/api/recipes/sneaky")[1]
    assert "image" not in full
    for path in ("/media/recipe/sneaky/file/..%2F..%2Fsecret.jpg",
                 "/media/recipe/sneaky/file/..%2Fsecret.jpg",
                 "/media/recipe/plum-cake/file/recipe.json",
                 "/media/recipe/..%2Fsecret.jpg/thumb",
                 "/media/recipe/sneaky/thumb"):
        assert ben(base + path)[0] == 404, path
    # A picture that links to another recipe's picture is not served.
    root = app.recipes.roots[0]
    (root / "web-soup" / "card.jpg").symlink_to(root / "plum-cake" / "card.jpg")
    data = json.loads((root / "web-soup" / "recipe.json").read_text())
    data["image"] = ["card.jpg"]
    (root / "web-soup" / "recipe.json").write_text(json.dumps(data))
    app.recipes.forget()
    assert "image" not in _json(ben, base + "/api/recipes/web-soup")[1]
    assert ben(base + "/media/recipe/web-soup/file/card.jpg")[0] == 404
    assert ben(base + "/media/recipe/web-soup/thumb")[0] == 404
    data["image"] = ["https://x.test/s.jpg"]
    (root / "web-soup" / "recipe.json").write_text(json.dumps(data))
    app.recipes.forget()
    # A web picture stays a web address; no local file to serve.
    soup = _json(ben, base + "/api/recipes/web-soup")[1]
    assert soup["image"] == ["https://x.test/s.jpg"]
    assert ben(base + "/media/recipe/web-soup/thumb")[0] == 404


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_recipe_picture_is_made_once(recipe_site):
    base, app = recipe_site
    ben = _login(base, "ben")
    status, headers, body = ben(base + "/media/recipe/plum-cake/thumb")
    assert status == 200 and body[:2] == b"\xff\xd8"
    first = app.recipes.picture("plum-cake", "thumb")
    assert first.exists() and app.recipes.picture("plum-cake", "thumb") == first
    assert ben(base + "/media/recipe/plum-cake/huge")[0] == 404
    assert ben(base + "/media/recipe/plum-cake/large/0")[1]["Content-Type"] == "image/jpeg"
    assert ben(base + "/media/recipe/plum-cake/large/1")[0] == 404
    assert ben(base + "/media/recipe/plum-cake/large/x")[0] == 404


def test_new_recipes_appear_after_a_rescan(recipe_site, tmp_path):
    base, app = recipe_site
    ben = _login(base, "ben")
    assert "plum-cake" in app.recipes.catalog()
    R.save(app.recipes.roots[0], R.from_text("Bread\nIngredients:\n- flour\nSteps:\n1. Bake."))
    assert "bread" not in app.recipes.catalog()  # reused for RESCAN seconds
    app.recipes.forget()
    assert "bread" in {r["id"] for r in _json(ben, base + "/api/items")[1]["items"]}
