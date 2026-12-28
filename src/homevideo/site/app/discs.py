"""Discs and requested titles (homevideo.site.discs): how each is getting on, as the
signed-in login may see it. One part of ``App`` (homevideo.site.app)."""

from __future__ import annotations

import time

from ..discs import TITLE, disc_fields, disc_state, find, request_state, same, season_note, wanted
from ..status import NO_ANSWER
from ..uploads import Refused, _clean

NOTE_MAX = 200


class Discs:
    """The Discs and requests page."""

    def can_see_discs(self, user: dict) -> bool:
        """Whoever has Movies and TV shows on the page."""
        return self.movies_flags(user)["movies_page"]

    def _shelf(self) -> tuple[list[dict], list[dict]]:
        """(the movies and shows this login may see, what is on its way to the library)."""
        self.media.refresh()
        shelf = [{"id": m["id"], "kind": "movie", "title": m["title"], "year": m["year"], "number": m["_number"]}
                 for m in self.media.movies.values() if self.media_visible(m["id"])]
        for s in self.media.series.values():
            if not self.media_visible(s["id"]):
                continue
            have: dict[int, int] = {}
            for e in self.media.episodes_of(s["id"]):
                if self.media_visible(e["id"]):
                    have[e["season"]] = have.get(e["season"], 0) + 1
            if have:
                shelf.append({"id": s["id"], "kind": "tv", "title": s["title"], "year": s["year"],
                              "number": s["_number"], "have": have, "total": s["_seasons"]})
        # (On a network share, which can hang: then nothing is said to be on its way.)
        found = self._asking({"discs": self.uploads.listed})["discs"] if self.uploads else []
        return shelf, found if found and found is not NO_ANSWER else []

    def discs_payload(self, user: dict) -> dict:
        """GET /api/discs: every disc and every request with its ``state``."""
        shelf, uploads = self._shelf()
        admin = bool(user.get("is_admin"))
        asked = self.store.title_requests()
        rows = self.store.discs()
        discs = []
        for d in rows:
            wish = next((r for r in asked if not r["outcome"] and wanted(r, d)), None)
            out = {k: v for k, v in d.items() if k not in ("number", "note", "state", "picture")}
            out |= disc_state(d, find(d, shelf), uploads) | {"picture": bool(d["picture"]),
                                                             "asked": wish["id"] if wish else None}
            if admin:
                out |= {"note": d["note"], "hand": d["state"]}
            discs.append(out)
        return {"title": self.store.setting(TITLE) or "The discs", "discs": discs,
                "requests": self._requests_out(asked, rows, shelf, uploads, user),
                "search": self.uploads is not None}

    def _requests_out(self, asked, discs, shelf, uploads, user: dict) -> list[dict]:
        # (A login that has movies and TV shows only is told of its own wishes, not who else is here.)
        names = {u["username"]: u["display_name"] for u in self.store.users()
                 if not user.get("movies_only") or u["username"] == user["username"]}
        out = []
        for r in asked:
            item = find(r, shelf)
            disc = next((d for d in discs if wanted(r, d)), None)
            out.append({**{k: r[k] for k in ("id", "kind", "title", "year", "note", "answer", "created_at", "outcome")},
                        "poster": bool(r["poster"]), "state": request_state(r, item, disc, uploads),
                        "item": item and item["id"], "disc": disc and disc["id"],
                        "disc_picture": bool(disc and disc["picture"]),
                        "have": sum(item["have"].values()) if item and r["kind"] == "tv" else None,
                        "people": [names.get(p, p) for p in r["people"]
                                   if p in names or not user.get("movies_only")], "mine": user["username"] in r["people"]})
        # Open ones first, the most wanted at the top; then what is in, the newest first.
        last = {"library": 1, "no": 2}
        return sorted(out, key=lambda r: (last.get(r["state"], 0),
                                          0 if r["state"] in last else -len(r["people"]), -r["id"]))

    def search_titles(self, kind: str, name: str) -> dict:
        """Which movie or show somebody means (``Uploads.search``); ``item`` only for one
        this login may see."""
        if self.uploads is None:
            raise Refused("there is no search here", 404)
        found = self.uploads.search(self.media, kind, name)
        for m in found["matches"]:
            if m["item"] and not self.media_visible(m["item"]):
                m["item"] = None
        return found

    def ask_for(self, data: dict, user: dict) -> int:
        """Ask for a title: {disc: one of the discs} or {kind, title, year, number, note}.
        Someone who asks for what is asked for already joins that request."""
        if data.get("disc") is not None:
            disc = next((d for d in self.store.discs() if d["id"] == data["disc"]), None)
            if disc is None:
                raise Refused("no such disc", 404)
            row = {k: disc[k] for k in ("kind", "title", "year", "number")}
            row["note"] = season_note(disc)
        else:
            row = {k: v for k, v in disc_fields(data).items() if k in ("kind", "title", "year", "number")}
            row["note"] = _clean(data.get("note"), NOTE_MAX)
        shelf, uploads = self._shelf()
        if row["kind"] == "movie" and find(row, shelf):
            raise Refused(f"{row['title']} is in the library already", 409)

        def there(asked: list[dict]) -> dict | None:
            alike = [r for r in asked if same(r, row)
                     and (row["kind"] == "movie" or r["note"].casefold() == row["note"].casefold())]
            for r in alike:
                if not r["outcome"]:
                    return r
                if r["outcome"] == "no":
                    raise Refused(f"{r['title']} was asked for before and can't be added"
                                  + (f": {r['answer']}" if r["answer"] else ""), 409)
            return None
        if row["number"] and self.uploads and not there(self.store.title_requests()):
            row["poster"] = self.uploads.poster(row["kind"], str(row["number"]))
        return self.store.ask_title(row, user["username"], there)

    def requests_seen(self, user: dict) -> None:
        self.store.set_setting(f"requests_seen:{user['username']}", str(time.time()))
