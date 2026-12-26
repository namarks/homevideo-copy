"""Family recipes kept as plain files that any app can read.

The master copy of every recipe is a folder on the NAS, not a database inside an
app, so no recipe app can lock the family in:

    Recipes/
      grandma-imogens-plum-cake/
        recipe.json      schema.org Recipe (JSON-LD): the format recipe websites
                         publish and Mealie, Tandoor, Paprika and most apps import
        recipe.md        the same recipe as readable text, made from recipe.json
        photo.jpg        pictures named in recipe.json "image"
        card-1.jpg       scans of the handwritten card, also in "image"

``recipe.json`` holds only schema.org properties, so an app that knows the
standard reads all of it. The family details map onto them: who the recipe came
from is ``author`` (a Person), a website it was saved from is ``url``, notes are
``comment``. Picture files are named relative to the recipe's folder.

Importers: ``from_html`` (a recipe web page: its JSON-LD), ``from_text`` (a
typed or transcribed card in a simple text layout). ``save`` writes the folder;
``load_all`` reads them back for the family site or a feed.
"""

from __future__ import annotations

import datetime
import html
import json
import os
import re
import tempfile
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

RECIPE_FILE = "recipe.json"
TEXT_FILE = "recipe.md"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".tif", ".tiff", ".pdf"}

# Properties a saved recipe keeps, in this order (anything else from a web page,
# such as ratings, video and publisher, is dropped).
KEEP = ["@context", "@type", "name", "description", "author", "url", "datePublished",
        "dateCreated", "dateModified", "image", "recipeYield", "prepTime", "cookTime",
        "totalTime", "recipeCategory", "recipeCuisine", "keywords", "suitableForDiet",
        "recipeIngredient", "recipeInstructions", "nutrition", "comment"]

# Apps' own detail that schema.org has no place for, kept when a recipe that
# already has it is saved (never taken from a web page). A meal-planning app writes
# "x-structured": ingredient amounts, units and shopping categories, step
# minutes and kinds, and its recipe id.
EXTENSIONS = ["x-structured"]


class RecipeError(ValueError):
    pass


# ---------------------------------------------------------------- text helpers

_TAG = re.compile(r"<[^>]+>")
_SPACE = re.compile(r"\s+")


def clean(value) -> str:
    """Plain text: HTML tags dropped, entities decoded (twice: some sites double
    encode), runs of white space made one space."""
    if value is None:
        return ""
    text = str(value)
    for _ in range(2):
        text = html.unescape(text)
    text = _TAG.sub(" ", text)
    return _SPACE.sub(" ", text).strip()


def slugify(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    text = re.sub(r"[^a-zA-Z0-9]+", "-", text.replace("'", "")).strip("-").lower()
    return text[:60].strip("-") or "recipe"


def _texts(value) -> list[str]:
    """A string, a list of strings, or objects with a name/text: as clean strings."""
    if value is None:
        return []
    if isinstance(value, (str, int, float)):
        return [clean(value)] if clean(value) else []
    if isinstance(value, dict):
        return _texts(value.get("name") or value.get("text") or value.get("@value"))
    out = []
    for v in value:
        out.extend(_texts(v))
    return out


# --------------------------------------------------------- JSON-LD from a page

class _LdScripts(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[str] = []
        self._buf: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "script" and (dict(attrs).get("type") or "").strip().lower() == "application/ld+json":
            self._buf = []

    def handle_data(self, data):
        if self._buf is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._buf is not None:
            self.blocks.append("".join(self._buf))
            self._buf = None


def _is_recipe(node) -> bool:
    if not isinstance(node, dict):
        return False
    kind = node.get("@type")
    kinds = kind if isinstance(kind, list) else [kind]
    return any(isinstance(k, str) and k.split("/")[-1] == "Recipe" for k in kinds)


def _walk(node):
    if isinstance(node, list):
        for n in node:
            yield from _walk(n)
    elif isinstance(node, dict):
        yield node
        for key in ("@graph", "mainEntity", "mainEntityOfPage", "itemListElement", "item"):
            if key in node:
                yield from _walk(node[key])


def find_recipe(page: str) -> dict | None:
    """The first schema.org Recipe in a page's JSON-LD blocks, or None."""
    parser = _LdScripts()
    parser.feed(page)
    for block in parser.blocks:
        try:
            data = json.loads(block.strip().rstrip(";"), strict=False)
        except json.JSONDecodeError:
            continue
        for node in _walk(data):
            if _is_recipe(node):
                return node
    return None


# ------------------------------------------------------------- normalizing

def _steps(value) -> list:
    """recipeInstructions in any shape a site uses -> a list of HowToStep, with
    HowToSection kept where the site grouped steps ("For the frosting")."""
    if value is None:
        return []
    if isinstance(value, str):
        # One block of text: split on line breaks, or on numbered steps.
        text = html.unescape(html.unescape(value))
        parts = re.split(r"<br\s*/?>|</p>|</li>|\n+", text)
        if len(parts) == 1:
            parts = _numbered(clean(text)) or parts
        return [{"@type": "HowToStep", "text": t} for t in (clean(p) for p in parts) if t]
    if isinstance(value, dict):
        kind = value.get("@type")
        kind = kind[0] if isinstance(kind, list) and kind else kind
        if kind == "HowToSection":
            steps = _steps(value.get("itemListElement"))
            if not steps:
                return []
            section = {"@type": "HowToSection", "itemListElement": steps}
            if clean(value.get("name")):
                section["name"] = clean(value.get("name"))
            return [section]
        text = clean(value.get("text") or value.get("name") or value.get("description"))
        if not text:
            return []
        step = {"@type": "HowToStep", "text": text}
        if clean(value.get("name")) and clean(value.get("name")) != text \
                and not text.startswith(clean(value.get("name"))):
            step["name"] = clean(value.get("name"))
        return [step]
    out = []
    for v in value:
        out.extend(_steps(v))
    return out


def _numbered(text: str) -> list[str] | None:
    """"1. Mix. 2. Bake." -> the steps, only when the text is a real numbered list
    (starts with 1 and counts up); "Heat oven to 350. Mix." is left alone."""
    marks = [m for m in re.finditer(r"(?:^|(?<=\s))(\d{1,2})[.)]\s+", text)]
    if not marks or marks[0].start() != 0 or marks[0].group(1) != "1":
        return None
    picked = [marks[0]]  # 1, then the next "2.", "3." ... in order
    for m in marks[1:]:
        if int(m.group(1)) == len(picked) + 1:
            picked.append(m)
    if len(picked) < 2:
        return None
    ends = [m.start() for m in picked[1:]] + [len(text)]
    return [text[m.end():e] for m, e in zip(picked, ends)]


def _people(value) -> list[dict]:
    out = []
    items = value if isinstance(value, list) else [value]
    for a in items:
        if isinstance(a, dict):
            name = clean(a.get("name"))
            kind = a.get("@type") if a.get("@type") in ("Person", "Organization") else "Person"
        else:
            name, kind = clean(a), "Person"
        if name:
            out.append({"@type": kind, "name": name})
    return out


def _image_urls(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value.strip()] if value.strip() else []
    if isinstance(value, dict):
        return _image_urls(value.get("url") or value.get("contentUrl"))
    out = []
    for v in value:
        out.extend(u for u in _image_urls(v) if u not in out)
    return out


def normalize(node: dict, *, url: str | None = None, today: str | None = None) -> dict:
    """A clean recipe in the saved shape: schema.org properties only, text without
    HTML, ingredients a list of lines, steps HowToStep/HowToSection objects."""
    if not isinstance(node, dict):
        raise RecipeError("not a recipe object")
    name = clean(node.get("name") or node.get("headline"))
    if not name:
        raise RecipeError("the recipe has no name")
    r: dict = {"@context": "https://schema.org", "@type": "Recipe", "name": name}
    if clean(node.get("description")):
        r["description"] = clean(node.get("description"))
    authors = _people(node.get("author"))
    if authors:
        r["author"] = authors[0] if len(authors) == 1 else authors
    if url or isinstance(node.get("url"), str):
        r["url"] = url or node["url"]
    for key in ("datePublished", "dateCreated", "dateModified", "prepTime", "cookTime",
                "totalTime"):
        if isinstance(node.get(key), str) and node[key].strip():
            r[key] = node[key].strip()
    r.setdefault("dateCreated", today or datetime.date.today().isoformat())
    images = _image_urls(node.get("image"))
    if images:
        r["image"] = images
    yields = _texts(node.get("recipeYield"))
    if yields:
        r["recipeYield"] = yields[0] if len(yields) == 1 else yields
    for key in ("recipeCategory", "recipeCuisine", "suitableForDiet"):
        vals = [v for v in _texts(node.get(key)) if v]
        if vals:
            r[key] = vals[0] if len(vals) == 1 else vals
    kw = node.get("keywords")
    kws = [k.strip() for k in (kw.split(",") if isinstance(kw, str) else _texts(kw)) if k.strip()]
    if kws:
        r["keywords"] = ", ".join(dict.fromkeys(clean(k) for k in kws))
    ingredients = _texts(node.get("recipeIngredient") or node.get("ingredients"))
    r["recipeIngredient"] = ingredients
    r["recipeInstructions"] = _steps(node.get("recipeInstructions"))
    if isinstance(node.get("nutrition"), dict):
        n = {k: clean(v) for k, v in node["nutrition"].items()
             if isinstance(v, (str, int, float)) and clean(v)}
        if any(k != "@type" for k in n):
            n["@type"] = "NutritionInformation"
            r["nutrition"] = n
    comments = _texts(node.get("comment"))
    if comments and isinstance(node.get("comment"), str):
        r["comment"] = comments[0]
    elif isinstance(node.get("comment"), list):
        r["comment"] = [c for c in node["comment"] if isinstance(c, (str, dict))]
    elif isinstance(node.get("comment"), dict):
        r["comment"] = node["comment"]
    return {k: r[k] for k in KEEP if k in r}


def from_html(page: str, url: str | None = None, **kw) -> dict:
    node = find_recipe(page)
    if node is None:
        raise RecipeError("no schema.org Recipe found on the page")
    return normalize(node, url=url, **kw)


# ---------------------------------------------------- typed / transcribed cards

_HEADINGS = {
    "ingredients": "ingredients", "ingredient": "ingredients",
    "steps": "steps", "directions": "steps", "instructions": "steps", "method": "steps",
    "notes": "notes", "note": "notes",
}
_FIELDS = {
    "from": "author", "by": "author", "author": "author",
    "serves": "yield", "makes": "yield", "yield": "yield", "servings": "yield",
    "category": "category", "cuisine": "cuisine", "tags": "keywords", "keywords": "keywords",
    "prep": "prep", "prep time": "prep", "cook": "cook", "cook time": "cook",
    "total": "total", "total time": "total", "time": "total", "source": "url", "url": "url",
    "date": "date", "description": "description",
}


def duration(text: str) -> str | None:
    """"1 hr 15 min", "45 minutes", "1 1/2 hours" -> ISO 8601 (PT1H15M)."""
    t = text.lower().strip()
    if re.fullmatch(r"p(t?\d+[hms])+|pt?\d+[hms]?", t, re.I):
        return text.upper()
    hours = minutes = 0.0
    found = False
    for num, unit in re.findall(r"(\d+(?:\.\d+)?(?:\s+\d/\d|/\d)?)\s*(h|hr|hrs|hour|hours|m|min|mins|minute|minutes)\b", t):
        parts = num.split()
        value = 0.0
        for p in parts:
            if "/" in p:
                a, b = p.split("/")
                value += float(a) / float(b)
            else:
                value += float(p)
        if unit.startswith("h"):
            hours += value
        else:
            minutes += value
        found = True
    if not found:
        return None
    total = round(hours * 60 + minutes)
    h, m = divmod(total, 60)
    return "PT" + (f"{h}H" if h else "") + (f"{m}M" if m or not h else "")


def from_text(text: str, *, today: str | None = None) -> dict:
    """A recipe typed in this simple layout (headings and fields are optional):

        Grandma Imogen's Plum Cake
        From: Imogen Calloway
        Serves: 8
        Bake: 50 min              (unknown fields go in the description)

        Ingredients:
        - 2 cups flour
        3 plums, sliced

        Steps:
        1. Heat the oven to 350F.
        2. Mix ...

        Notes:
        Best on the second day.
    """
    lines = [ln.rstrip() for ln in text.replace("\r\n", "\n").split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    if not lines:
        raise RecipeError("empty recipe text")
    name = lines[0].strip().lstrip("#").strip()
    fields: dict[str, str] = {}
    extra: list[str] = []
    section = None
    sections: dict[str, list[str]] = {"ingredients": [], "steps": [], "notes": [], "intro": []}
    for raw in lines[1:]:
        line = raw.strip()
        if not line:
            continue
        head = line.lstrip("#").strip().rstrip(":").strip().lower()
        if head in _HEADINGS and (line.endswith(":") or raw.lstrip().startswith("#")
                                  or line.lower() == head):
            section = _HEADINGS[head]
            continue
        m = re.match(r"([A-Za-z ]{2,20}):\s*(.+)$", line)
        if section is None and m:
            key = m.group(1).strip().lower()
            if key in _HEADINGS:  # "Notes: one line"
                sections[_HEADINGS[key]].append(m.group(2))
                continue
            if key in _FIELDS:
                fields[_FIELDS[key]] = m.group(2).strip()
            else:
                extra.append(line)
            continue
        sections[section or "intro"].append(line)

    def item(line: str) -> str:
        return re.sub(r"^(?:[-*•]\s*|\d+[.)]\s+)", "", line).strip()

    r: dict = {"@context": "https://schema.org", "@type": "Recipe", "name": name}
    description = " ".join([fields.get("description", "")] + sections["intro"] + extra).strip()
    if description:
        r["description"] = description
    if fields.get("author"):
        r["author"] = {"@type": "Person", "name": fields["author"]}
    if fields.get("url"):
        r["url"] = fields["url"]
    if fields.get("date"):
        r["datePublished"] = fields["date"]
    r["dateCreated"] = today or datetime.date.today().isoformat()
    if fields.get("yield"):
        r["recipeYield"] = fields["yield"]
    for key, prop in (("prep", "prepTime"), ("cook", "cookTime"), ("total", "totalTime")):
        if fields.get(key) and duration(fields[key]):
            r[prop] = duration(fields[key])
    if fields.get("category"):
        r["recipeCategory"] = fields["category"]
    if fields.get("cuisine"):
        r["recipeCuisine"] = fields["cuisine"]
    if fields.get("keywords"):
        r["keywords"] = fields["keywords"]
    r["recipeIngredient"] = [item(x) for x in sections["ingredients"] if item(x)]
    r["recipeInstructions"] = [{"@type": "HowToStep", "text": item(x)}
                               for x in sections["steps"] if item(x)]
    if sections["notes"]:
        r["comment"] = " ".join(sections["notes"])
    return {k: r[k] for k in KEEP if k in r}


# ------------------------------------------------------------------ the folder

def _write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _names(value) -> list[str]:
    return [p["name"] if isinstance(p, dict) else str(p)
            for p in (value if isinstance(value, list) else [value]) if p]


def _minutes(iso: str) -> str:
    m = re.fullmatch(r"P(?:\d+D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:\d+S)?", iso or "", re.I)
    if not m or not (m.group(1) or m.group(2)):
        return iso
    h, mi = int(m.group(1) or 0), int(m.group(2) or 0)
    return " ".join(x for x in (f"{h} hr" if h else "", f"{mi} min" if mi else "") if x)


def to_markdown(r: dict) -> str:
    """The recipe as readable text, for anyone opening the folder without an app."""
    out = [f"# {r['name']}", ""]
    meta = []
    if r.get("author"):
        meta.append("From: " + ", ".join(_names(r["author"])))
    if r.get("recipeYield"):
        meta.append("Serves: " + ", ".join(_names(r["recipeYield"])))
    for key, label in (("prepTime", "Prep"), ("cookTime", "Cook"), ("totalTime", "Total")):
        if r.get(key):
            meta.append(f"{label}: {_minutes(r[key])}")
    if r.get("url"):
        meta.append(f"Source: {r['url']}")
    if meta:
        out += [m + "  " for m in meta] + [""]
    if r.get("description"):
        out += [r["description"], ""]
    if r.get("image"):
        out += [f"![]({img})" for img in r["image"] if "://" not in img] + [""]
    if r.get("recipeIngredient"):
        out += ["## Ingredients", ""] + [f"- {i}" for i in r["recipeIngredient"]] + [""]
    if r.get("recipeInstructions"):
        out += ["## Steps", ""]
        n = 0
        for step in r["recipeInstructions"]:
            if step.get("@type") == "HowToSection":
                out += ["", f"### {step.get('name', '')}".rstrip(), ""]
                subs = step.get("itemListElement", [])
            else:
                subs = [step]
            for s in subs:
                n += 1
                out.append(f"{n}. {s.get('text', '')}")
        out.append("")
    if r.get("comment"):
        notes = r["comment"] if isinstance(r["comment"], list) else [r["comment"]]
        out += ["## Notes", ""] + [n if isinstance(n, str) else clean(n.get("text")) for n in notes] + [""]
    return "\n".join(out).rstrip() + "\n"


def save(root: Path, recipe: dict, *, files: list[tuple[str, bytes]] = (),
         slug: str | None = None, replace: bool = False) -> Path:
    """Write a recipe folder under ``root``: recipe.json, recipe.md and the given
    picture files (name, bytes). Picture names go into ``image`` ahead of any web
    image URLs. A new recipe whose folder name is taken gets -2, -3 ...; with
    ``replace`` the named folder is rewritten in place."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    base = slug or slugify(recipe["name"])
    folder = root / base
    if not replace:
        n = 2
        while folder.exists():
            folder = root / f"{base}-{n}"
            n += 1
    folder.mkdir(parents=True, exist_ok=True)
    recipe = dict(recipe)
    local = []
    for name, data in files:
        safe = Path(name).name
        if Path(safe).suffix.lower() not in IMAGE_EXTS:
            raise RecipeError(f"not a picture file: {name}")
        _write(folder / safe, data)
        local.append(safe)
    if local:
        web = [i for i in _image_urls(recipe.get("image")) if i not in local]
        recipe["image"] = list(dict.fromkeys(local + web))
    recipe = {k: recipe[k] for k in KEEP + EXTENSIONS if k in recipe}
    _write(folder / RECIPE_FILE, (json.dumps(recipe, indent=2, ensure_ascii=False) + "\n").encode())
    _write(folder / TEXT_FILE, to_markdown(recipe).encode())
    return folder


def load(folder: Path) -> dict:
    data = json.loads((Path(folder) / RECIPE_FILE).read_text())
    if not _is_recipe(data) or not data.get("name"):
        raise RecipeError(f"{folder}: recipe.json is not a schema.org Recipe with a name")
    return data


def load_all(root: Path) -> list[tuple[Path, dict]]:
    """Every recipe folder under root (one level), sorted by name. A folder whose
    recipe.json is unreadable is skipped (``check`` lists those)."""
    out = []
    root = Path(root)
    if not root.is_dir():
        return out
    for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
        try:
            out.append((folder, load(folder)))
        except (OSError, ValueError):
            continue
    return sorted(out, key=lambda fr: fr[1]["name"].lower())


def problems(root: Path) -> list[str]:
    """What's wrong in the folder: unreadable recipe.json, pictures named but
    missing, recipes with no ingredients or steps."""
    issues = []
    for folder in sorted(p for p in Path(root).iterdir() if p.is_dir() and not p.name.startswith(".")):
        try:
            r = load(folder)
        except FileNotFoundError:
            issues.append(f"{folder.name}: no {RECIPE_FILE}")
            continue
        except (OSError, ValueError) as e:
            issues.append(f"{folder.name}: {e}")
            continue
        for img in _image_urls(r.get("image")):
            if "://" not in img and not (folder / img).is_file():
                issues.append(f"{folder.name}: picture {img} is missing")
        if not r.get("recipeIngredient"):
            issues.append(f"{folder.name}: no ingredients")
        if not r.get("recipeInstructions"):
            issues.append(f"{folder.name}: no steps")
    return issues
