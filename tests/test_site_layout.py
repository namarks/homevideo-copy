"""How the site's code is laid out: ``App`` and the request handler are each one
class written in several files (homevideo/site/app, homevideo/site/web)."""

import ast
from pathlib import Path

import pytest

from homevideo.site.app import App
from homevideo.site.web import Handler, make_handler

SITE = Path(__file__).resolve().parents[1] / "src" / "homevideo" / "site"


@pytest.mark.parametrize("folder, whole, shared", [("app", App, "base"), ("web", Handler, "common")])
def test_a_name_is_written_in_one_part_only(folder, whole, shared):
    """Two parts with the same method: the later one would be hidden, silently.
    (Read from the files: tests set some of App's numbers on the class itself.)"""
    where, parts = {}, {c.__name__ for c in whole.__mro__}
    for file in sorted((SITE / folder).glob("*.py")):
        if file.stem == shared:
            continue
        for part in ast.parse(file.read_text()).body:
            if not isinstance(part, ast.ClassDef):
                continue
            assert part.name in parts, f"{folder}/{file.name}: {part.name} is not part of {whole.__name__}"
            parts.discard(part.name)
            for member in part.body:
                names = [member.name] if isinstance(member, (ast.FunctionDef, ast.ClassDef)) else \
                    [t.id for t in getattr(member, "targets", []) if isinstance(t, ast.Name)]
                for name in names:
                    assert name not in where, f"{name} is in {where[name]} and in {file.name}"
                    where[name] = file.name
    assert len(where) > 40 and parts <= {"BaseHTTPRequestHandler", "StreamRequestHandler",
                                         "BaseRequestHandler", "object"}


def test_the_parts_do_not_import_each_other():
    """They meet through ``self``; only what they share (base, common) is imported."""
    for folder, shared in (("app", "base"), ("web", "common")):
        for file in sorted((SITE / folder).glob("*.py")):
            if file.name == "__init__.py":
                continue
            for node in ast.walk(ast.parse(file.read_text())):
                if isinstance(node, ast.ImportFrom) and node.level == 1:
                    assert node.module == shared and file.stem != shared, \
                        f"{folder}/{file.name} imports .{node.module}"


def test_each_handler_has_its_own_app():
    one, two = make_handler("a"), make_handler("b")
    assert one.app == "a" and two.app == "b" and issubclass(one, Handler)


def test_the_site_code_uses_only_names_it_has():
    """A method moved to another file without its imports fails here, not when
    somebody opens the page that calls it."""
    checker = pytest.importorskip("pyflakes.checker")
    messages = pytest.importorskip("pyflakes.messages")
    wrong = []
    for file in [SITE / "server.py", *sorted((SITE / "app").glob("*.py")),
                 *sorted((SITE / "web").glob("*.py"))]:
        found = checker.Checker(ast.parse(file.read_text()), filename=str(file)).messages
        wrong += [str(m) for m in found if isinstance(m, messages.UndefinedName)]
    assert not wrong, "\n".join(wrong)
