"""Everything in the library that is not a tape video or a photo: documents,
recipes, movies and series, plus favourites, albums and where a login stopped.

One part of ``App`` (homevideo.site.app): ``self`` is the App.
"""

from __future__ import annotations

import time
from pathlib import Path

from ..store import name_key


class Items:
    """Documents, recipes, movies and series, albums."""

    def items_payload(self) -> dict:
        """GET /api/items: everything in the library that isn't a tape video, as
        light rows for the one grid (photos now; documents and other kinds later),
        only what this login may see. A row: key ("photo:<id>"), kind, id, date,
        people (confirmed names only, except for admins), w, h, and who sees it
        (`Viewer.who_sees`); admins also get candidate and area (the town it was taken near, when known); a
        suggested title (serve --titles) as ``title``. Documents: key "doc:<id>", title, date, approximate,
        people, source, files (how many), and ``article`` for a newspaper article
        (`homevideo.site.articles`). ``warming``: photos are still being
        gathered, ask again shortly."""
        if self.movies_only():
            return {"items": [], "movies_only": True}
        items = self.visible_items() + self.visible_recipes()
        out = {"items": items}
        if self.photos_on():
            if not self.photos.ready():  # first build still going: ask again shortly
                self.photos.catalog(wait=False)
                out["warming"] = True
                return out
            acc = self.access()
            admin = acc is None or acc.admin
            share_keys = set(self.share_people()) if admin else None
            # Highlights (serve --photo-classes): admins only; the other logins see
            # just what was shared with them, all of it.
            classes = self.photos.classes if admin else None
            if classes is not None:
                from ..photos import PhotoClasses
                overrides = self.store.photo_highlights()
            # Where a photo was taken (photo-places): admins only, like the GPS
            # point and the town in its info panel.
            towns = self.store.photo_towns() if admin else {}
            captions = self.store.photo_captions()
            who = self.people_index()
            for p in self.visible_photos():
                row = {"key": f"photo:{p['id']}", "kind": "photo", "id": p["id"],
                       **self.photo_when(p), "w": p["w"], "h": p["h"],
                       "people": list(dict.fromkeys(
                           f["name"] for f in p["faces"] if f["name"] and (admin or f["locked"])))}
                row["people_ids"] = self.person_ids(row["people"], who)
                colour = self.photos.colours.get(p["id"])
                if colour:
                    row["c"] = colour
                if p.get("live"):
                    row["live"] = True
                if p.get("clip"):
                    row["clip"] = True
                    row["cover_ms"] = p["cover_ms"]
                if p["id"] in captions:
                    row["caption"] = captions[p["id"]]
                title = self.photo_title(p["id"])
                if title:
                    row["title"] = title
                row.update(self.who_sees(row["key"]))
                if admin:
                    row["candidate"] = "owner" not in row and self.photos.is_candidate(p, share_keys)
                    if p["id"] in towns:
                        row["area"] = towns[p["id"]]
                    if classes is not None:
                        entry = classes.get(p["id"])
                        row["cls"] = PhotoClasses.effective(entry, overrides.get(p["id"]))
                        sim = self.visible_similar(classes, p["id"])
                        if sim and sim[0] == p["id"]:
                            row["similar"] = len(sim) - 1
                items.append(row)
        return out

    # ---- documents and other family items (homevideo.site.items) -----------

    def family_item_visible(self, item: dict) -> bool:
        acc = self.access()
        return acc is None or acc.can_see(item["key"])

    def item_row(self, item: dict) -> dict:
        row = {"key": item["key"], "kind": item["kind"], "id": item["id"],
               "title": item["title"], "date": item["date"],
               "approximate": item["approximate"], "people": self.seen(item["people"]),
               "place": item["place"], "source": item["source"], "notes": item["notes"],
               "files": [{"n": f["n"], "mime": f["mime"], "bytes": f["bytes"],
                          "name": Path(f["path"]).name} for f in item["files"]]}
        if self.faces is not None:
            row["people_ids"] = self.person_ids(row["people"])
        if "article" in item:
            row["article"] = item["article"]
        if "scan_of" in item and self.family_item_visible({"key": f"doc:{item['scan_of']}"}):
            row["scan_of"] = item["scan_of"]
        return row | self.who_sees(item["key"])

    def visible_documents(self) -> list[dict]:
        """The documents this login may see, as they are kept (`item_row`: as it is sent them)."""
        return [] if self.items is None else [i for i in self.listed_items() if self.family_item_visible(i)]

    def visible_items(self, name: str | None = None) -> list[dict]:
        """Documents (and later other kinds) this login may see, as rows (of
        ``name``, when given)."""
        if self.items is None or self.is_hidden(name):
            return []
        key = name_key(name) if name else None
        return [self.item_row(i) for i in self.listed_items()
                if self.family_item_visible(i)
                and (key is None or any(name_key(p) == key for p in i["people"]))]

    # ---- recipes (homevideo.site.recipes) ---------------------------------------

    def visible_recipes(self, name: str | None = None) -> list[dict]:
        """Recipes this login may see, as grid rows (from ``name``, when given)."""
        if self.recipes is None or self.is_hidden(name):
            return []
        acc = self.access()
        key = name_key(name) if name else None
        out = []
        for slug, (folder, recipe) in self.recipes.catalog().items():
            if acc is not None and not acc.can_see(f"recipe:{slug}"):
                continue
            row = self.recipes.row(slug, folder, recipe)
            if key is not None and not any(name_key(p) == key for p in row["people"]):
                continue
            row["people"] = self.seen(row["people"])
            if self.faces is not None:
                row["people_ids"] = self.person_ids(row["people"])
            out.append(row | self.who_sees(row["key"]))
        return out

    def recipe_out(self, recipe: dict) -> dict:
        """A whole recipe as this login is sent it: an author it may not see is
        left out (the recipe itself stays as shared as its own rule says)."""
        if not self.hidden_people() or not recipe.get("author"):
            return recipe
        a = recipe["author"]
        authors = a if isinstance(a, list) else [a]
        keep = [x for x in authors
                if not self.is_hidden(x.get("name") if isinstance(x, dict) else str(x))]
        out = dict(recipe)
        if keep:
            out["author"] = keep if isinstance(a, list) else keep[0]
        else:
            out.pop("author", None)
        return out

    def recipe_for(self, slug: str) -> bool:
        """Whether there is such a recipe and this login may see it."""
        if self.recipes is None or self.recipes.get(slug) is None:
            return False
        acc = self.access()
        return acc is None or acc.can_see(f"recipe:{slug}")

    def item_for(self, item_id: int) -> dict | None:
        """The item, or None when there is none or this login may not see it."""
        if self.items is None:
            return None
        item = next(iter(self.listed_items(item_id)), None)
        return item if item is not None and self.family_item_visible(item) else None

    def listed_items(self, item_id: int | None = None) -> list[dict]:
        """Every item the site serves (`Items.listed`; ``item_id``: that one only), its
        People as they read today: each known person under the name they go by now
        (`Names.named`). The one place the site reads items from."""
        now = self.people_index()["now"]
        return [self.item_named(i, now) for i in self.items.listed(item_id)]

    def item_named(self, item: dict, now: dict | None = None) -> dict:
        """An item from the store with its People as they read today."""
        ids = item.get("people_ids")
        out = {k: v for k, v in item.items() if k != "people_ids"}
        if ids:
            out["people"] = self.named(item["people"], ids, now)
        return out

    def set_item(self, item_id: int, changes: dict, user: str) -> dict:
        """Change an item (`Store.update_item`): a People list is kept with who
        its names are. Returns the item as it reads now."""
        changes = dict(changes)
        if isinstance(changes.get("people"), list):
            changes["people_ids"] = self.person_ids(changes["people"])
        return self.item_named(self.store.update_item(item_id, changes, user))

    # ---- movies and TV ----------------------------------------------------

    def can_watch_media(self, user: dict) -> bool:
        """Movies and TV shows, in the apps and (once they are on the page) on the website:
        what an admin said for this login, else whether serve --media-logins has it."""
        if not self.media:
            return False
        if user.get("can_watch") is not None:
            return bool(user["can_watch"])
        return self.media_logins is None or user["username"] in self.media_logins

    def movies_flags(self, user: dict) -> dict:
        """What /api/library says about movies and TV: whether this login may watch them
        at all (``movies``: the apps too), whether the page has its Movies and TV shows
        for it (``movies_page``: admins only until one opens them to everyone who may watch;
        always for a login that has nothing else here)
        and, for admins, whether it is open (``movies_for_all``) and whether they can
        send movies and TV to the library (``uploads``), and how many titles others asked
        for since this admin last looked (``requests_new``)."""
        can, for_all = self.can_watch_media(user), self.store.setting("movies_for_all") == "1"
        flags = {"movies": can, "movies_page": can and (for_all or bool(user.get("is_admin"))
                                                            or bool(user.get("movies_only")))}
        return flags | ({"movies_for_all": for_all, "uploads": self.can_upload(user),
                         "requests_new": self.store.new_requests(user["username"]) if can else 0}
                        if user.get("is_admin") else {})

    def media_payload(self, user: dict) -> dict:
        from ..extras import movie_of
        from ..media import public, up_next
        self.media.refresh()
        prog = self.visible_progress(user)
        movies = [public(m, prog.get(m["id"])) for m in self.media.movies.values()
                  if self.media_visible(m["id"])]
        series = []
        for s in self.media.series.values():
            if not self.media_visible(s["id"]):
                continue
            every = self.media.episodes_of(s["id"])
            eps = [e for e in every if self.media_visible(e["id"])]
            if not eps:
                continue
            started = [(prog[e["id"]]["updated_at"], e) for e in eps if e["id"] in prog]
            latest = max(started, key=lambda t: t[0])[1] if started else None
            summary = public(s, prog.get(latest["id"]) if latest else None)
            if len(eps) != len(every):  # counts and seasons of what this login may see
                summary.update(episode_count=len(eps),
                               seasons=sorted({e["season"] for e in eps}),
                               added=max((e["added"] or "" for e in eps), default=None))
            follows = up_next(eps, prog)
            series.append(summary | {"last_episode": latest and latest["id"],
                                     "next": follows and public(follows, prog.get(follows["id"]))})
        # Started but not finished, newest first: the app's "Continue Watching".
        unfinished = sorted(((p["updated_at"], item) for item, p in prog.items()
                             if not p["watched"] and p["position"] > 10
                             and not movie_of(item)  # (an extra waits on its movie's page)
                             and self.media.item(item) is not None
                             and self.media_visible(item)), reverse=True)
        return {"movies": movies, "series": series,
                "continue": [public(self.media.item(i), prog[i]) for _, i in unfinished[:20]],
                "error": self.media.error, "generated_at": time.time()}

    def series_payload(self, user: dict, series_id: str) -> dict | None:
        """GET /api/media/series/<id>: a series with the episodes this login may see and
        the one to go on with (``next``: its id); None when there is nothing to see."""
        from ..media import public, up_next
        show = self.media.item(series_id)
        if not show or show["kind"] != "series" or not self.media_visible(series_id):
            return None
        prog = self.visible_progress(user)
        eps = [e for e in self.media.episodes_of(series_id) if self.media_visible(e["id"])]
        if not eps:
            return None
        summary = public(show)
        follows = up_next(eps, prog)
        summary.update(episode_count=len(eps), seasons=sorted({e["season"] for e in eps}),
                       next=follows and follows["id"])
        episodes, first = [public(e, prog.get(e["id"])) for e in eps], {}
        for e in episodes:  # (of the episodes in one file, the first this login may see)
            whose = e.pop("shares", None) or e["id"]
            if first.setdefault(whose, e["id"]) != e["id"]:
                e["shares"] = first[whose]
        return {"series": summary, "episodes": episodes}

    def movie_payload(self, user: dict, movie_id: str) -> dict | None:
        """GET /api/media/movie/<id>: a movie with its disc's extras and its chapters
        (each has a picture at /media/still/<extra id>/0 or /media/still/<movie id>/<n>),
        the movie and each extra with its ``stream``; None for one this login may not see."""
        from ..media import public
        movie = self.media.item(movie_id)
        if not movie or movie["kind"] != "movie" or not self.media_visible(movie_id):
            return None
        prog = self.visible_progress(user)
        return {"movie": public(movie, prog.get(movie_id)), "stream": self.stream_state(movie_id),
                "extras": [public(x, prog.get(x["id"])) | {"stream": self.stream_state(x["id"])}
                           for x in self.named_extras(movie_id)],
                "chapters": [{"n": n, **c} for n, c in enumerate(self.media.disc.chapters(movie))]}

    def named_extras(self, movie_id: str, extras: list[dict] | None = None) -> list[dict]:
        """A movie's extras this login may see, under the names given on the site,
        in the page's order. ``extras``: what the library says they are, when that is
        known already."""
        from ..extras import ROWS
        names = self.store.extra_names()
        out = []
        for x in self.media.extras_of(movie_id) if extras is None else extras:
            if not self.media_visible(x["id"]):  # (one extra can have a rule of its own)
                continue
            given = names.get(x["id"])
            if given:
                x = x | {"title": given["title"] or x["title"], "row": given["row"] or x["row"],
                         "named": bool(given["title"]) or x["named"]}
            out.append(x)
        return sorted(out, key=lambda x: ROWS.index(x["row"]))  # (stable: the listing's order)

    def extras_payload(self) -> dict:
        """GET /api/media/extras (admins): every movie that has extras, those with
        some still to name first, and how many that is in all."""
        from ..media import public
        self.media.refresh()
        movies = []
        for m in sorted(self.media.movies.values(), key=lambda m: m["sort_title"]):
            extras = [public(x) for x in self.named_extras(m["id"])] if self.media_visible(m["id"]) else []
            if extras:
                movies.append({"id": m["id"], "title": m["title"], "year": m["year"], "extras": extras,
                               "to_name": sum(not x["named"] for x in extras)})
        movies.sort(key=lambda m: not m["to_name"])
        return {"movies": movies, "to_name": sum(m["to_name"] for m in movies)}

    def name_extras(self, rows, username: str) -> None:
        """Name extras and choose their rows (admins); ValueError, and nothing
        changed, when any of it can't be kept."""
        from ..extras import ROWS, movie_of
        if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
            raise ValueError("say which extras to name")
        changes = []
        for r in rows:
            item, title, row = str(r.get("id") or ""), r.get("title"), r.get("row")
            if not movie_of(item) or not self.media_visible(item) or not self.media.item(item):
                raise ValueError("no such extra")
            if title is not None and not isinstance(title, str):
                raise ValueError("a name is a line of words")
            if row is not None and row not in ROWS:
                raise ValueError("no such row")
            changes.append((item, " ".join((title or "").split()), row))
        self.store.set_extra_names(changes, username)

    def still(self, item_id: str, n: int):
        """A picture of an extra, an episode or a movie's chapter (a file), if this login may see it."""
        item = self.media.item(item_id) if self.media_visible(item_id) else None
        return self.media.disc.picture(item, n) if item else None

    def download_state(self, item_id: str, start: bool = False,
                       quality: str | None = None) -> dict | None:
        """What a phone should fetch to keep a movie or episode offline
        (homevideo.site.downloads), each choice with the address to fetch it
        at; None for one this login may not see. ValueError for a ``quality``
        not offered for it."""
        item = self.media.item(item_id) if self.media else None
        if not item or "file" not in item or item["kind"] == "extra" \
                or not self.media_visible(item_id):
            return None
        from ..downloads import ORIGINAL, Downloads
        downloads = self.media.downloads or Downloads(None)
        data = downloads.state(item, start=start, quality=quality)
        data["src"] = (f"/media/download/{item_id}" if data["use"] == "copy"
                       else f"/media/file/{item_id}")
        for opt in data["options"]:
            q = opt["quality"]
            opt["src"] = (f"/media/file/{item_id}" if q == ORIGINAL
                          else f"/media/download/{item_id}" + ("" if q == "1080" else f"?quality={q}"))
        return data

    def download_file(self, item_id: str, quality: str = "1080"):
        item = self.media.item(item_id) if self.media else None
        if not item or "file" not in item or not self.media_visible(item_id) \
                or not self.media.downloads:
            return None
        return self.media.downloads.ready_copy(item, quality)

    def stream_state(self, item_id: str) -> dict | None:
        """GET /api/media/<id>/stream: how a player can show a movie or episode; None
        for one this login may not see. ``state`` is "ready" or "none" (no light
        versions, or not yet: play the original). ``src``: HEVC versions, changing with
        the connection; ``compatible_src``: H.264, for a player without HEVC (None
        when there is none). Each of ``qualities`` has the address that keeps to it."""
        item = self.media.item(item_id) if self.media else None
        if not item or "file" not in item or not self.media_visible(item_id):
            return None
        size, secs = item["file"].get("size"), item.get("runtime") or 0
        found = self.media.streams.describe(item) if self.media.streams else None
        if found:
            key, listing = found
            secs = listing["secs"]
        out = {"state": "ready" if found else "none",
               "original": {"src": f"/media/file/{item_id}", "playable": bool(item["file"].get("playable")),
                            "why_not": item["file"].get("why_not"),
                            "kbps": int(size * 8 / secs / 1000) if size and secs else None}}
        if found:
            at = f"/media/stream/{item_id}/{key}"
            out |= {"src": f"{at}/master.m3u8",
                    "compatible_src": f"{at}/compatible.m3u8" if listing["compatible"] else None,
                    "qualities": [q | {"src": f"{at}/only-{q['quality']}.m3u8"}
                                  for q in listing["qualities"]],
                    **{k: listing[k] for k in ("compatible", "hdr", "secs", "audio", "subtitles")}}
        return out

    def stream_file(self, item_id: str, key: str, name: str):
        """(path, content type) of a file of a stream this login may see, or None."""
        item = self.media.item(item_id) if self.media and self.media.streams else None
        if not item or not self.media_visible(item_id):
            return None
        return self.media.streams.file(item.get("shares") or item_id, key, name)

    def media_visible(self, item_id: str, item: dict | None = None) -> bool:
        """A movie, series, episode or extra this login may see (an episode follows
        its series too, an extra its movie). ``item``: what the library says of it,
        when that is known already."""
        from ..extras import movie_of
        acc = self.access()
        if acc is None:
            return True
        if not acc.media(item_id):
            return False
        if movie_of(item_id):
            return acc.media(movie_of(item_id))
        item = item or (self.media.item(item_id) if self.media else None)
        return not (item and item.get("series")) or acc.media(item["series"])

    # ---- favourites and albums -----------------------------------------------

    def key_visible(self, key: str) -> bool:
        """Whether there is such an item ("scene:<id>", "photo:<id>", "doc:<id>",
        "recipe:<name>") and this login may see it."""
        kind, _, rest = str(key).partition(":")
        if kind == "scene":
            return self.visible_scene(rest) is not None
        if kind == "photo":
            return rest.isascii() and rest.isdigit() and self.photo_for(int(rest)) is not None
        if kind == "doc":
            return rest.isascii() and rest.isdigit() and self.item_for(int(rest)) is not None
        if kind == "recipe":
            return self.recipe_for(rest)
        return False

    def visible_keys(self, keys, docs=None) -> list[str]:
        """Those of these items that this login may see (`key_visible`, for many at once:
        the documents are listed one time, not for each). ``docs``: `document_keys`, for
        a caller with several lists."""
        keys = [str(k) for k in keys]
        if docs is None:
            docs = self.document_keys() if any(k.startswith("doc:") for k in keys) else ()
        return [k for k in keys if (k in docs if k.startswith("doc:") else self.key_visible(k))]

    def document_keys(self) -> set[str]:
        """The keys of the documents this login may see."""
        return {f"doc:{i['id']}" for i in self.visible_documents()}

    def album_out(self, album: dict, user: dict, names: dict | None = None, docs=None) -> dict | None:
        """The album as this login is sent it: only the items it may see. None when
        there is nothing of it for this login (no item it may see, and not theirs
        to look after): not even its name is sent then."""
        items = self.visible_keys(album["items"], docs)
        mine = album["created_by"] == user["username"] or bool(user.get("is_admin"))
        if not items and not mine:
            return None
        if names is None:
            names = {u["username"]: u["display_name"] for u in self.store.users()}
        return {"id": album["id"], "title": album["title"], "description": album["description"],
                "by": names.get(album["created_by"], album["created_by"]),
                "items": items, "mine": mine}

    def collections(self, user: dict) -> dict:
        """GET /api/collections: this login's favourites and the albums, each with
        the keys of the items this login may see."""
        if user.get("movies_only"):
            return {"favorites": [], "albums": [], "movies_only": True}
        names = {u["username"]: u["display_name"] for u in self.store.users()}
        docs = self.document_keys()  # (once, for all of them)
        albums = [a for a in (self.album_out(x, user, names, docs) for x in self.store.albums()) if a]
        return {"favorites": self.visible_keys(self.store.favorites(user["username"]), docs), "albums": albums}

    def item_visible(self, item: str) -> bool:
        """A progress item (scene:<id>, or a movie/episode id) this login may see."""
        if item.startswith("scene:"):
            return self.scene_visible(item[6:])
        return self.media_visible(item)

    def visible_progress(self, user: dict) -> dict:
        return {k: v for k, v in self.store.progress(user["username"]).items()
                if self.item_visible(k)}
