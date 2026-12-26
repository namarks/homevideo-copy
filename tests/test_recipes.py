import json

import pytest

from homevideo import recipes as R
from homevideo.recipes.__main__ import main

PAGE = """<html><head>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"WebSite","name":"x"}</script>
<script type="application/ld+json">
{"@context": "https://schema.org", "@graph": [
  {"@type": "WebPage", "name": "page"},
  {"@type": ["Recipe", "NewsArticle"], "name": "Plum Cake &amp;amp; Cream",
   "description": "<p>A <b>soft</b> cake.</p>",
   "author": [{"@type": "Person", "name": "Jane Cook"}],
   "image": [{"@type": "ImageObject", "url": "https://example.com/cake.jpg"}, "https://example.com/cake.jpg"],
   "recipeYield": ["8", "8 slices"],
   "prepTime": "PT20M", "cookTime": "PT50M",
   "recipeCategory": "Dessert", "keywords": "cake, plums,cake",
   "recipeIngredient": ["2 cups flour", "3 plums, sliced &frac12; inch"],
   "recipeInstructions": [
     {"@type": "HowToSection", "name": "Cake", "itemListElement": [
        {"@type": "HowToStep", "text": "Heat the oven."},
        {"@type": "HowToStep", "name": "Batter", "text": "Mix it all."}]},
     {"@type": "HowToStep", "text": "Bake 50 minutes."}],
   "aggregateRating": {"ratingValue": "4.8"},
   "video": {"name": "v"}}
]}
</script></head><body></body></html>"""


def test_from_html_finds_recipe_in_graph_and_cleans_it():
    r = R.from_html(PAGE, url="https://example.com/cake", today="2026-12-13")
    assert r["@type"] == "Recipe" and r["@context"] == "https://schema.org"
    assert r["name"] == "Plum Cake & Cream"
    assert r["description"] == "A soft cake."
    assert r["author"] == {"@type": "Person", "name": "Jane Cook"}
    assert r["url"] == "https://example.com/cake"
    assert r["image"] == ["https://example.com/cake.jpg"]
    assert r["recipeYield"] == ["8", "8 slices"]
    assert r["keywords"] == "cake, plums"
    assert r["recipeIngredient"] == ["2 cups flour", "3 plums, sliced ½ inch"]
    sec, step = r["recipeInstructions"]
    assert sec["@type"] == "HowToSection" and sec["name"] == "Cake"
    assert [s["text"] for s in sec["itemListElement"]] == ["Heat the oven.", "Mix it all."]
    assert sec["itemListElement"][1]["name"] == "Batter"
    assert step == {"@type": "HowToStep", "text": "Bake 50 minutes."}
    assert "aggregateRating" not in r and "video" not in r
    assert r["dateCreated"] == "2026-12-13"
    assert list(r) == [k for k in R.KEEP if k in r]


def test_instructions_as_one_text_block():
    r = R.normalize({"@type": "Recipe", "name": "X",
                     "recipeInstructions": "1. Mix flour. 2. Add eggs. 3. Bake."})
    assert [s["text"] for s in r["recipeInstructions"]] == ["Mix flour.", "Add eggs.", "Bake."]
    r = R.normalize({"@type": "Recipe", "name": "X",
                     "recipeInstructions": "<p>Mix.</p><p>Bake.</p>"})
    assert [s["text"] for s in r["recipeInstructions"]] == ["Mix.", "Bake."]
    # Numbers inside sentences are not step numbers.
    r = R.normalize({"@type": "Recipe", "name": "X",
                     "recipeInstructions": "Heat oven to 350. Mix and bake 2. Cool."})
    assert [s["text"] for s in r["recipeInstructions"]] == ["Heat oven to 350. Mix and bake 2. Cool."]
    r = R.normalize({"@type": "Recipe", "name": "X",
                     "recipeInstructions": "1. Heat to 350. 2. Bake 10. 3. Cool."})
    assert [s["text"] for s in r["recipeInstructions"]] == ["Heat to 350.", "Bake 10.", "Cool."]


def test_no_recipe_on_page():
    with pytest.raises(R.RecipeError):
        R.from_html("<html><script type='application/ld+json'>{bad json</script></html>")


CARD = """Grandma Imogen's Plum Cake
From: Imogen Calloway
Serves: 8
Bake: 50 min at 350
Prep time: 1 1/2 hours

Ingredients:
- 2 cups flour
* 3 plums
1.5 cups milk
0.5 tsp salt

Steps:
1. Heat the oven.
2) Mix and bake.

Notes:
Best on the second day.
"""


def test_from_text_card():
    r = R.from_text(CARD, today="2026-12-13")
    assert r["name"] == "Grandma Imogen's Plum Cake"
    assert r["author"] == {"@type": "Person", "name": "Imogen Calloway"}
    assert r["recipeYield"] == "8"
    assert r["prepTime"] == "PT1H30M"
    assert r["description"] == "Bake: 50 min at 350"
    assert r["recipeIngredient"] == ["2 cups flour", "3 plums", "1.5 cups milk", "0.5 tsp salt"]
    assert [s["text"] for s in r["recipeInstructions"]] == ["Heat the oven.", "Mix and bake."]
    assert r["comment"] == "Best on the second day."


def test_duration():
    assert R.duration("45 minutes") == "PT45M"
    assert R.duration("1 hr 15 min") == "PT1H15M"
    assert R.duration("2 hours") == "PT2H"
    assert R.duration("PT10M") == "PT10M"
    assert R.duration("overnight") is None


def test_save_load_and_markdown(tmp_path):
    r = R.from_text(CARD, today="2026-12-13")
    folder = R.save(tmp_path, r, files=[("card.jpg", b"\xff\xd8jpeg")])
    assert folder.name == "grandma-imogens-plum-cake"
    saved = json.loads((folder / "recipe.json").read_text())
    assert saved["image"] == ["card.jpg"]
    assert (folder / "card.jpg").read_bytes() == b"\xff\xd8jpeg"
    md = (folder / "recipe.md").read_text()
    assert md.startswith("# Grandma Imogen's Plum Cake")
    assert "- 2 cups flour" in md and "2. Mix and bake." in md and "Prep: 1 hr 30 min" in md
    assert "![](card.jpg)" in md
    # a second recipe of the same name gets its own folder
    second = R.save(tmp_path, r)
    assert second.name == "grandma-imogens-plum-cake-2"
    assert [f.name for f, _ in R.load_all(tmp_path)] == [folder.name, second.name]
    assert R.problems(tmp_path) == []


def test_save_keeps_app_extensions_but_not_other_extras(tmp_path):
    r = dict(R.from_text(CARD, today="2026-12-13"))
    r["x-structured"] = {"source": "planner", "planner_id": "abc"}
    r["aggregateRating"] = {"ratingValue": 5}
    saved = json.loads((R.save(tmp_path, r) / "recipe.json").read_text())
    assert saved["x-structured"] == {"source": "planner", "planner_id": "abc"}
    assert "aggregateRating" not in saved
    page = {"@type": "Recipe", "name": "Soup", "x-structured": {"planner_id": "x"}}
    assert "x-structured" not in R.normalize(page)


def test_save_refuses_non_pictures_and_paths(tmp_path):
    r = R.from_text(CARD)
    with pytest.raises(R.RecipeError):
        R.save(tmp_path, r, files=[("evil.sh", b"x")])
    folder = R.save(tmp_path, r, files=[("../../up.jpg", b"x")])
    assert (folder / "up.jpg").exists() and not (tmp_path.parent / "up.jpg").exists()


def test_problems(tmp_path):
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "recipe.json").write_text("{nope")
    (tmp_path / "empty").mkdir()
    R.save(tmp_path, {"@type": "Recipe", "name": "Bare", "image": ["gone.jpg"]})
    issues = R.problems(tmp_path)
    assert any(i.startswith("broken:") for i in issues)
    assert "empty: no recipe.json" in issues
    assert "bare: picture gone.jpg is missing" in issues
    assert "bare: no ingredients" in issues and "bare: no steps" in issues
    assert [r["name"] for _, r in R.load_all(tmp_path)] == ["Bare"]


def test_cli_text_and_page(tmp_path, capsys):
    card = tmp_path / "card.txt"
    card.write_text(CARD)
    scan = tmp_path / "scan.JPG"
    scan.write_bytes(b"\xff\xd8")
    root = tmp_path / "Recipes"
    assert main(["text", str(card), "--root", str(root), "--scan", str(scan),
                 "--author", "Imogen"]) == 0
    saved = json.loads((root / "grandma-imogens-plum-cake" / "recipe.json").read_text())
    assert saved["author"]["name"] == "Imogen" and saved["image"] == ["card.jpg"]
    page = tmp_path / "p.html"
    page.write_text(PAGE)
    assert main(["page", str(page), "--root", str(root), "--dry-run"]) == 0
    assert '"Plum Cake & Cream"' in capsys.readouterr().out
    assert not (root / "plum-cake-cream").exists()
    assert main(["list", "--root", str(root)]) == 0
    assert "Grandma Imogen's Plum Cake\tImogen" in capsys.readouterr().out
    assert main(["check", "--root", str(root)]) == 0
