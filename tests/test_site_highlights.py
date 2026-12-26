"""Highlights: the classifier's file (serve --photo-classes) decides which photos the
grid shows first for admins; an admin's choice for one photo beats it; the other
logins never see any of it."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from test_site import lib  # noqa: F401  (fixture)
from test_site_visibility import _get, _login, site  # noqa: F401  (fixture)

from homevideo.site.photos import PhotoClasses


def _write(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data))
    st = path.stat()  # make sure a rewrite looks changed
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))


def test_classes_file_reload_and_effective(tmp_path):
    f = tmp_path / "classes.json"
    _write(f, {"1": {"cat": "Essential", "why": "photo", "group": 1, "best": True},
               "2": {"cat": "Duplicates", "why": "similar", "group": 1, "best": False},
               "3": {"cat": "Screenshots", "why": "png", "group": None, "best": True},
               "4": {"cat": "Nonsense"}, "x": {"cat": "Other"}, "_meta": {"made": "today"}})
    pc = PhotoClasses(f)
    assert pc.get(1)["cat"] == "Essential" and pc.get(4) is None and pc.get(99) is None
    assert pc.similar(2) == [1, 2] and pc.similar(1) == [1, 2] and pc.similar(3) == []
    eff = PhotoClasses.effective
    assert eff(None, None) == "Essential"  # not sorted yet: a highlight
    assert eff(pc.get(3), None) == "Screenshots"
    assert eff(pc.get(3), True) == "Essential"
    assert eff(pc.get(1), False) == "Other" and eff(pc.get(2), False) == "Duplicates"
    # A new run lands without a restart; a broken file keeps the old answers.
    _write(f, {"1": {"cat": "Other", "why": "thing"}})
    pc._checked = 0
    assert pc.get(1)["cat"] == "Other" and pc.get(2) is None
    f.write_text("{not json")
    pc._checked = 0
    assert pc.get(1)["cat"] == "Other"


def test_grid_and_override(site, tmp_path):  # noqa: F811
    base, app, ids = site
    j, g, t = ids["josephine.jpg"], ids["guess.jpg"], ids["tabitha.jpg"]
    f = tmp_path / "classes.json"
    _write(f, {str(j): {"cat": "Essential", "why": "photo", "group": j, "best": True},
               str(g): {"cat": "Duplicates", "why": "similar", "group": j, "best": False},
               str(t): {"cat": "Documents & receipts", "why": "doc", "group": None, "best": True}})
    app.photos.classes = PhotoClasses(f)
    app.photos.catalog()  # built, so /api/items answers at once
    ben, walt = _login(base, "ben"), _login(base, "walt")
    rows = {r["id"]: r for r in _get(ben, base + "/api/items")[1]["items"] if r["kind"] == "photo"}
    assert {i: r["cls"] for i, r in rows.items()} == {j: "Essential", g: "Duplicates",
                                                      t: "Documents & receipts"}
    assert rows[j]["similar"] == 1 and "similar" not in rows[g]
    info = _get(ben, base + f"/api/photo/{g}")[1]["cls"]
    assert info == {"cat": "Duplicates", "auto": "Duplicates", "why": "similar",
                    "override": None, "similar": [j, g]}
    # Put the document in Highlights, take the kept one out, then undo that.
    status, _, body = ben(base + "/api/photo-class", "POST", {"ids": [t], "highlight": True})
    assert status == 200 and json.loads(body)["classes"][str(t)]["cat"] == "Essential"
    ben(base + "/api/photo-class", "POST", {"ids": [j], "highlight": False})
    rows = {r["id"]: r for r in _get(ben, base + "/api/items")[1]["items"] if r["kind"] == "photo"}
    assert rows[t]["cls"] == "Essential" and rows[j]["cls"] == "Other"
    ben(base + "/api/photo-class", "POST", {"ids": [j], "highlight": None})
    assert _get(ben, base + f"/api/photo/{j}")[1]["cls"]["override"] is None
    hist = app.store._db().execute(
        "SELECT media_id, highlight FROM photo_highlight_history ORDER BY id").fetchall()
    assert [tuple(r) for r in hist] == [(t, 1), (j, 0), (j, None)]
    # Bad asks, and nobody else may.
    assert ben(base + "/api/photo-class", "POST", {"ids": [999999], "highlight": True})[0] == 404
    assert ben(base + "/api/photo-class", "POST", {"ids": [j], "highlight": "yes"})[0] == 400
    assert ben(base + "/api/photo-class", "POST", {"ids": [True], "highlight": True})[0] == 400
    assert walt(base + "/api/photo-class", "POST", {"ids": [j], "highlight": True})[0] == 403
    # Shared with Walt: he sees the photo but nothing about Highlights.
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{g}"], "level": "family"})
    ben(base + "/api/photo-settings", "POST", {"family": True})
    srows = [r for r in _get(walt, base + "/api/items")[1]["items"] if r["kind"] == "photo"]
    assert [r["id"] for r in srows] == [g] and "cls" not in srows[0]
    assert "cls" not in _get(walt, base + f"/api/photo/{g}")[1]


def test_no_classes_file_means_no_highlights(site):  # noqa: F811
    base, app, ids = site
    app.photos.catalog()
    ben = _login(base, "ben")
    rows = [r for r in _get(ben, base + "/api/items")[1]["items"] if r["kind"] == "photo"]
    assert rows and all("cls" not in r for r in rows)
    assert "cls" not in _get(ben, base + f"/api/photo/{ids['josephine.jpg']}")[1]
    assert ben(base + "/api/photo-class", "POST",
               {"ids": [ids["josephine.jpg"]], "highlight": True})[0] == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_clutter_filter_in_the_browser():
    app_js = Path(__file__).resolve().parents[1] / "src/homevideo/site/static/js/search.js"
    script = """
    const m = await import(process.argv[1]);
    const p = cls => ({kind: "photo", cls});
    const all = new Set(m.CLUTTER_KEYS);
    const out = {
      def: [p("Essential"), p("Duplicates"), p(undefined), {kind: "video"}].map(s => m.photoShown(s, all)),
      some: [p("Duplicates"), p("Screenshots")].map(s => m.photoShown(s, new Set(["Screenshots"]))),
    };
    console.log(JSON.stringify(out));
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script, str(app_js)], capture_output=True, text=True,
                         timeout=30, check=False)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["def"] == [True, False, True, True]
    assert out["some"] == [True, False]


def test_another_admins_private_photo_stays_hidden(site, tmp_path):  # noqa: F811
    base, app, ids = site
    j, g = ids["josephine.jpg"], ids["guess.jpg"]
    f = tmp_path / "classes.json"
    _write(f, {str(j): {"cat": "Essential", "why": "", "group": j, "best": True},
               str(g): {"cat": "Duplicates", "why": "similar", "group": j, "best": False}})
    app.photos.classes = PhotoClasses(f)
    app.photos.catalog()
    app.store.update_user("flora", is_admin=True)
    ben, flora = _login(base, "ben"), _login(base, "flora")
    ben(base + "/api/visibility", "POST", {"items": [f"photo:{j}"], "level": "private"})
    # Flora (also an admin) can't see Ben's private shot: not in the group, not changeable.
    assert flora(base + "/api/photo-class", "POST", {"ids": [j], "highlight": False})[0] == 404
    assert _get(flora, base + f"/api/photo/{g}")[1]["cls"]["similar"] == []
    rows = {r["id"]: r for r in _get(flora, base + "/api/items")[1]["items"] if r["kind"] == "photo"}
    assert j not in rows and "similar" not in rows[g]
    # Ben still sees the whole group.
    assert _get(ben, base + f"/api/photo/{g}")[1]["cls"]["similar"] == [j, g]


def test_page_scripts_fit_together():
    """The page's scripts are browser modules (static/js). A name declared twice in
    one file, or imported from a file that does not export it, stops the whole page
    from loading, so both are checked here as well as in the browser walk. And
    core.js stays the file everything else can lean on: it imports search.js only,
    which imports owners.js only, which imports nothing (a file that used them while it loads would otherwise
    find them not ready)."""
    import re
    from collections import Counter
    from pathlib import Path
    folder = Path(__file__).parent.parent / "src/homevideo/site/static/js"
    files = {f.stem: f.read_text() for f in sorted(folder.glob("*.js"))}
    assert "main" in files and len(files) > 10
    declared = r"^(?:export )?(?:async )?(?:function|const|let) ([A-Za-z0-9_$]+)"
    exports, imports = {}, {}
    for name, text in files.items():
        names = Counter(re.findall(declared, text, re.M))
        assert [n for n, c in names.items() if c > 1] == [], name
        exports[name] = set(re.findall(
            r"^export (?:async )?(?:function|const|let) ([A-Za-z0-9_$]+)", text, re.M))
        if re.search(r"^export default ", text, re.M):
            exports[name].add("default")
        imports[name], local = {}, []
        for found in re.finditer(r'^import (\{[^}]*\}|\w+) from "\./(\w+)\.js";', text, re.M):
            what, source = found.groups()
            wanted = ["default"] if not what.startswith("{") else \
                [w.strip() for w in what.strip("{}").split(",") if w.strip()]
            imports[name].setdefault(source, []).extend(wanted)
            local += wanted if what.startswith("{") else [what]
        # (Every import is one of these two shapes, so none is missed above.)
        assert len(re.findall(r"^import ", text, re.M)) == \
            len(re.findall(r'^import (\{[^}]*\}|\w+) from "\./\w+\.js";', text, re.M)), name
        # (Nothing imported twice, or under a name the file declares itself.)
        assert len(set(names) | set(local)) == len(names) + len(local), name
    for name, sources in imports.items():
        for source, wanted in sources.items():
            assert source in files, f"{name}.js imports {source}.js"
            missing = [w for w in wanted if w not in exports[source]]
            assert missing == [], f"{name}.js imports {missing} that {source}.js does not export"
    assert imports["owners"] == {} and set(imports["search"]) <= {"owners"} and set(imports["core"]) <= {"search"}
