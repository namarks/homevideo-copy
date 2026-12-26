"""The discs that go into the library one by one, and the titles people ask for.

A disc's state is worked out each time it is asked for, from the library (Radarr and
Sonarr) and from what is on its way there (homevideo.site.uploads):

    library   in the library
    on_way    being sent, checked or converted
    copied    copied from the disc, not sent yet (an admin's word)
    todo      not yet
    copy      a second copy of another disc: nothing to do (an admin's word)

The library knows movies and episodes, not discs. A season's disc is in the library once
every episode of the season is. Of a disc with only extras on it nothing can be said, so
an admin ticks it by hand (``state`` ``library``), as they can any other.

A request is a note to the admins and starts nothing. It is over when the movie is in the
library; one for a show when an admin says so, because the library can't tell whether
what is there is what was meant.

``import_discs`` puts a whole list on the site at once, from a JSON file::

    {"title": "The top shelf",
     "discs": [{"title": "The Long Picnic", "year": 1950, "kind": "movie", "what": "main",
                "number": 77, "season": null, "disc": "Disc 1", "format": "DVD",
                "place": "Page 1, top", "about": "", "note": "", "state": null,
                "picture": "01.jpg"}]}

Only ``title`` is needed; ``picture`` is a JPEG beside the file.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .uploads import _clean, _norm, _whole

KINDS = ("movie", "tv")
WHATS = ("main", "extras")
STATES = ("copied", "library", "copy")
TITLE = "discs_title"  # the setting with the list's name
WORDS = {"title": 200, "disc": 60, "format": 40, "place": 100, "about": 500, "note": 500}
PICTURE_MAX = 500_000


def disc_fields(data: dict, whole: bool = True) -> dict:
    """The fields of a disc in ``data``, checked. ``whole``: a new disc, so what isn't
    said gets its default; else only what is there."""
    out = {}
    for field, most in WORDS.items():
        if field in data or whole:
            if not isinstance(data.get(field) or "", str):
                raise ValueError(f"{field} is a line of words")
            out[field] = _clean(data.get(field) or "", most)
    if "title" in out and not out["title"]:
        raise ValueError("a disc needs a title")
    for field, choices, usual in (("kind", KINDS, "movie"), ("what", WHATS, "main"), ("state", STATES, None)):
        if field in data or whole:
            out[field] = data.get(field) or usual
            if out[field] is not None and out[field] not in choices:
                raise ValueError(f"{field} is one of {', '.join(choices)}")
    for field, least, most in (("year", 1870, 2200), ("season", 0, 99), ("number", 1, 10 ** 9)):
        if field in data or whole:
            out[field] = data.get(field)
            if out[field] is not None and not _whole(out[field], least, most):
                raise ValueError(f"{field} is a number")
    return out


def same(a: dict, b: dict) -> bool:
    """Whether two are the same movie or show: by number when both have one, else by
    title and year (a year apart is the same: databases don't agree on premieres)."""
    if a["kind"] != b["kind"]:
        return False
    if a.get("number") and b.get("number"):
        return a["number"] == b["number"]
    return _norm(a["title"]) == _norm(b["title"]) and \
        (not a.get("year") or not b.get("year") or abs(a["year"] - b["year"]) <= 1)


def find(row: dict, among: list[dict]) -> dict | None:
    """The one of ``among`` that is this movie or show. None too when it could be
    several (a remake, and no year to tell them apart)."""
    hits = [x for x in among if same(row, x)]
    exact = [x for x in hits if x.get("number") and x["number"] == row.get("number")] \
        or [x for x in hits if row.get("year") and x.get("year") == row["year"]] or hits
    return exact[0] if len(exact) == 1 else None


def wanted(request: dict, disc: dict) -> bool:
    """Whether this disc has what somebody asked for (of a show: that season, when the
    request names one)."""
    return disc["what"] == "main" and disc["state"] != "copy" and same(request, disc) \
        and (None in (season_of(disc), season_of(request)) or season_of(disc) == season_of(request))


def season_note(disc: dict) -> str:
    """The note of a request made from a disc."""
    return "" if disc["season"] is None else f"Season {disc['season']}"


def season_of(row: dict) -> int | None:
    """The season a disc is of, or the one a request names (its note is ``season_note``)."""
    named = re.fullmatch(r"season (\d{1,2})", (row.get("note") or "").strip(), re.I) \
        if row["kind"] == "tv" and "people" in row else None
    return int(named[1]) if named else row.get("season")


def coming(row: dict, uploads: list[dict]) -> bool:
    """Whether this disc (or the movie or show somebody asked for) is on its way."""
    for up in uploads:
        # (A stopped one goes nowhere until somebody sees to it, on Uploads.)
        if up["stage"] in ("added", "stopped") or not up.get("match"):
            continue
        if not same(row, {"kind": up["kind"], "title": up["match"].get("title") or "",
                          "year": up["match"].get("year"), "number": up["match"].get("id")}):
            continue
        if row["kind"] == "tv":
            if season_of(row) is None or any(f.get("season") == season_of(row) for f in up["files"]):
                return True
        elif any(f.get("part") == "movie" for f in up["files"]) == (row.get("what") != "extras"):
            return True
    return False


def disc_state(disc: dict, item: dict | None, uploads: list[dict]) -> dict:
    """{state, item: the movie or show in the library, have, total: a season's episodes}."""
    out = {"state": "todo", "item": item and item["id"]}
    if disc["state"] == "copy":
        return out | {"state": "copy"}
    there = disc["state"] == "library"
    if disc["kind"] == "tv":
        if item and disc["season"] is not None:
            have, total = item["have"].get(disc["season"], 0), item["total"].get(disc["season"])
            out |= {"have": have, "total": total}
            there = there or disc["what"] == "main" and bool(total) and have >= total
    elif disc["what"] == "main":
        there = there or item is not None
    if there:
        return out | {"state": "library"}
    if coming(disc, uploads):
        return out | {"state": "on_way"}
    return out | {"state": disc["state"] or "todo"}


def request_state(row: dict, item: dict | None, disc: dict | None, uploads: list[dict]) -> str:
    """library | on_way | on_disc (one of the discs has it) | asked | no."""
    if row["outcome"] == "added" or (row["kind"] == "movie" and item):
        return "library"
    if row["outcome"] == "no":
        return "no"
    if coming(row, uploads):
        return "on_way"
    return "on_disc" if disc else "asked"


def import_discs(store, path: Path, username: str, dry_run: bool = False) -> int:
    """Put the list in ``path`` on a site that has none yet; how many discs it has."""
    path = Path(path)
    data = json.loads(path.read_text("utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("discs"), list) or not data["discs"]:
        raise ValueError("the file has no list of discs")
    rows = []
    for n, disc in enumerate(data["discs"], 1):
        if not isinstance(disc, dict):
            raise ValueError(f"disc {n} is not an object")
        try:
            row = disc_fields(disc)
        except ValueError as exc:
            raise ValueError(f"disc {n}: {exc}") from None
        if disc.get("picture"):
            row["picture"] = (path.parent / Path(str(disc["picture"])).name).read_bytes()
            if not row["picture"].startswith(b"\xff\xd8\xff") or len(row["picture"]) > PICTURE_MAX:
                raise ValueError(f"disc {n}: its picture is not a JPEG, or is too big")
        rows.append(row)
    if not dry_run:
        store.add_discs(rows, username, first=True)
        if data.get("title"):
            store.set_setting(TITLE, _clean(data["title"], 60))
    return len(rows)

