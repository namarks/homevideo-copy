"""What the parts of the request handler share: where the page's files are, the
site's default name, and the checks on the names a request carries.
"""

from __future__ import annotations

import time
from pathlib import Path

from ...faces.labels import NAME_MAX  # letters of a person's name (a label is one too)
from ..version import code_commit


# The site's name on every page and the iPhone home screen, the family's name
# in the welcome message and who to ask for a new welcome link. Admins can
# change them from the site (settings "site_title", "site_short", "site_family",
# "site_contact"), no restart needed. Left blank, the family name gives the
# title ("Smith" -> "Smith Family Library").
DEFAULT_TITLE = "Family Library"
DEFAULT_SHORT = "Family Library"


def site_words(setting) -> dict[str, str]:
    """The site's own words, from its settings (``setting(key)`` -> value or None):
    what the page shows for each of its __SITE_...__ marks, unescaped."""
    family = setting("site_family") or ""
    contact = setting("site_contact") or ""
    return {"TITLE": setting("site_title") or (f"{family} {DEFAULT_TITLE}" if family else DEFAULT_TITLE),
            "SHORT": setting("site_short") or DEFAULT_SHORT,
            # (What an admin typed, for the settings form: a blank title keeps
            # following the family name.)
            "TITLE_SET": setting("site_title") or "", "SHORT_SET": setting("site_short") or "",
            "FAMILY": family, "CONTACT": contact,
            "WHOSE": f"the {family} family's" if family else "your family's",
            "ASK": contact or "whoever invited you"}

STATIC = Path(__file__).parent.parent / "static"
STARTED = time.time()
# The commit the running Python code was loaded from (the checkout may move on
# under a running server: page files are read from disk, Python is not).
RUNNING_COMMIT = code_commit()
COOKIE = "homevideo_session"
# Earlier names of the session cookie. Still read, and still set beside the new
# one, so apps built before the rename (which look for this name in the sign-in
# answer) and browsers signed in before it keep working. Drop once none is left.
OLD_COOKIES = ("family_session",)
CHUNK = 256 * 1024


SLOW = 1.5  # seconds: requests slower than this are logged


def me(user: dict) -> dict:
    """What the app is told about the signed-in login."""
    return {"username": user["username"], "display_name": user["display_name"],
            "can_edit": bool(user["can_edit"]), "is_admin": bool(user.get("is_admin")),
            "movies_only": bool(user.get("movies_only")),
            "asked_who": user.get("person_id") is not None}


NAME_FIELDS = ("name", "new", "other", "with", "person")
NAME_LISTS = ("people", "names")
NAME_REFUSED = "That name can't be used here."


def named_values(data: dict, depth: int = 0):
    """Every value a request body carries where a person is named: the fields that
    name someone (``NAME_FIELDS``, ``NAME_LISTS``), also inside lists and objects
    within it. A new field that names a person belongs in one of the two."""
    for key, value in data.items():
        if key in NAME_FIELDS:
            yield value
        elif key in NAME_LISTS and not isinstance(value, list):
            yield value
        if isinstance(value, list):
            for v in value:
                if isinstance(v, dict):
                    if depth < 3:
                        yield from named_values(v, depth + 1)
                elif key in NAME_LISTS:
                    yield v
        elif isinstance(value, dict) and depth < 3:
            yield from named_values(value, depth + 1)


NO_PERSON = "no such person"


def names_by_id(data: dict, named, depth: int = 0) -> str | None:
    """Fill in the names of the people a request body gives by id, and return
    what is wrong with them, if anything. Beside a field that names a person
    (``NAME_FIELDS``) the same field with ``_id`` says who is meant
    (``name_id``, ``new_id``, ``other_id``...), and beside a list of names
    (``NAME_LISTS``) a list of ids as long, None where a name is only typed
    (``people_ids``). The id decides: the field is set to what ``named(id)``
    says that person is called now, whatever name came with it (the page's copy
    of a name can be an old one). ``named`` answers None for nobody, and for
    someone this login may not see: ``NO_PERSON`` either way."""
    for key in list(data):
        value = data[key]
        if key.endswith("_id") and key[:-3] in NAME_FIELDS:
            del data[key]  # (the handler is handed names, as ever)
            if value is None:
                continue
            if not isinstance(value, int) or isinstance(value, bool):
                return "a person's id is a number"
            name = named(value)
            if name is None:
                return NO_PERSON
            data[key[:-3]] = name
            continue
        if key.endswith("_ids") and key[:-4] in NAME_LISTS:
            del data[key]
            if value is None:
                continue
            names = data.get(key[:-4])
            if not (isinstance(value, list) and isinstance(names, list)
                    and len(value) == len(names)):
                return f"{key} goes with {key[:-4]}: one id (or null) for each name"
            for i, pid in enumerate(value):
                if pid is None:
                    continue
                if not isinstance(pid, int) or isinstance(pid, bool):
                    return "a person's id is a number"
                name = named(pid)
                if name is None:
                    return NO_PERSON
                names[i] = name
            continue
        inner = [value] if isinstance(value, dict) else value if isinstance(value, list) else []
        for v in inner if depth < 3 else []:
            fault = names_by_id(v, named, depth + 1) if isinstance(v, dict) else None
            if fault:
                return fault
    return None


def typed_names(data: dict) -> list[str]:
    """Every person's name a request body carries (see ``named_values``)."""
    return [v for v in named_values(data) if isinstance(v, str)]


def name_fault(data: dict) -> str | None:
    """What is wrong with the names a request body carries, if anything. A name is
    text (or null) of at most ``NAME_MAX`` letters, spaces tidied: nothing a handler
    would have to turn into text or cut short first, so the name that is checked
    here is the very name the handler goes on to use."""
    for value in named_values(data):
        if value is None:
            continue
        if not isinstance(value, str):
            return "a name must be text"
        if len(" ".join(value.split())) > NAME_MAX:
            return f"a name can be {NAME_MAX} letters at most"
    return None
