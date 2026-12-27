"""Movies and TV for the site and the TV app, without Jellyfin.

Every title (names, years, descriptions, posters and the file on disk) is on the
site's own list (homevideo.site.medialist). This module reads it and says whether
Apple TV can play each file as it is.

Files are expected to arrive Apple TV-ready (MP4/MOV with H.264 or HEVC and
AAC, AC-3 or E-AC-3 audio); the importer (homevideo.importer) converts them.
A file that isn't is still listed, marked ``playable: false``, so the app
can say why instead of failing.

Ids: ``m<number>`` for a movie, ``s<number>`` for a series, ``e<number>`` for an
episode (the list's numbers) and ``x<movie's number>-<...>`` for one of a movie's disc
extras (homevideo.site.extras).
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
from pathlib import Path

from .extras import DiscExtras, movie_of

PLAYABLE_CONTAINERS = {".mp4", ".m4v", ".mov"}
PLAYABLE_VIDEO = {"h264", "x264", "avc", "hevc", "h265", "x265"}
PLAYABLE_AUDIO = {"aac", "ac3", "eac3", "e-ac-3", "ac-3", "alac", "mp3", "", None}


def _codec(value) -> str | None:
    return value.strip().lower() if isinstance(value, str) else value


def playability(path: str, info: dict | None) -> tuple[bool, str | None]:
    """(playable, reason if not) for a file and its ``mediaInfo`` (``medialist.ABOUT_FILE``)."""
    if Path(path).suffix.lower() not in PLAYABLE_CONTAINERS:
        return False, f"{Path(path).suffix.lstrip('.').upper() or 'This'} files can't play on Apple TV yet"
    info = info or {}
    video = _codec(info.get("videoCodec"))
    if video and video not in PLAYABLE_VIDEO:
        return False, f"{info.get('videoCodec')} video can't play on Apple TV yet"
    if video in ("h264", "x264", "avc") and (info.get("videoBitDepth") or 8) > 8:
        return False, "10-bit H.264 can't play on Apple TV yet"
    audio = _codec(info.get("audioCodec"))
    if audio not in PLAYABLE_AUDIO:
        return False, f"{info.get('audioCodec')} audio can't play on Apple TV yet"
    return True, None


def _image_kinds(images: list[dict] | None) -> list[str]:
    return [i["coverType"] for i in images or [] if i.get("coverType") in ("poster", "fanart")]


class MediaLibrary:
    """Movies and series, reloaded from the site's own list (a ``MediaList``) at most once
    a minute."""

    def __init__(self, own, art_cache: Path | None = None, max_age: float = 60):
        self.own = own
        self.art_cache = Path(art_cache) if art_cache else None
        self.max_age = max_age
        self._lock = threading.Lock()
        self._loaded = 0.0
        self.movies: dict[str, dict] = {}
        self.series: dict[str, dict] = {}
        self.episodes: dict[str, dict] = {}
        self.error: str | None = None
        # Phone copies for offline viewing (homevideo.site.downloads), with
        # serve --downloads-root.
        self.downloads = None
        # Light versions to stream (homevideo.site.streams), in the same place.
        self.streams = None
        self.disc = DiscExtras(self.art_cache)

    # ---- loading -------------------------------------------------------------

    def refresh(self, force: bool = False) -> None:
        if not force and time.monotonic() - self._loaded < self.max_age and self._loaded:
            return
        if not self._lock.acquire(blocking=not self._loaded):
            return  # another request is reloading; keep serving what we have
        try:
            movies, series, episodes = {}, {}, {}
            errors = []
            try:
                for m in self.own.movies():
                    item = self._movie(m)
                    if item:
                        movies[item["id"]] = item
            except Exception as exc:  # keep the last good list
                errors.append(f"The list of movies: {exc}")
                movies = self.movies
            try:
                for s in self.own.shows():
                    show, eps = self._series(s)
                    if show:
                        series[show["id"]] = show
                        episodes.update(eps)
            except Exception as exc:
                errors.append(f"The list of shows: {exc}")
                series, episodes = self.series, self.episodes
            self.movies, self.series, self.episodes = movies, series, episodes
            self.error = "; ".join(errors) or None
            self._loaded = time.monotonic()
        finally:
            self._lock.release()

    @staticmethod
    def _file(f: dict) -> dict:
        path, info = f["path"], f["mediaInfo"]
        ok, why = playability(path, info)
        return {"_path": path, "size": f["size"], "container": Path(path).suffix.lstrip(".").lower(),
                "video": info.get("videoCodec"), "audio": info.get("audioCodec"),
                "resolution": info.get("resolution"), "hdr": info.get("videoDynamicRangeType") or None,
                "playable": ok, "why_not": why}

    def _movie(self, m: dict) -> dict | None:
        f = m.get("movieFile")
        if not f:
            return None
        ratings = m.get("ratings") or {}
        score = (ratings.get("tmdb") or ratings.get("imdb") or {}).get("value") if isinstance(ratings, dict) else None
        return {"id": f"m{m['id']}", "kind": "movie", "title": m.get("title") or "",
                "sort_title": m.get("sortTitle") or (m.get("title") or "").lower(),
                "year": m.get("year"), "overview": m.get("overview") or "",
                "genres": m.get("genres") or [], "runtime": (m.get("runtime") or 0) * 60,
                "certification": m.get("certification"), "rating": score,
                "added": f.get("dateAdded") or m.get("added"),
                "art": _image_kinds(m.get("images")), "file": self._file(f), "_art": ("radarr", m["id"]),
                "_number": m.get("tmdbId")}

    def _series(self, s: dict) -> tuple[dict | None, dict[str, dict]]:
        sid = s["id"]
        known, found = self.own.episodes(sid)
        files = {f["id"]: f for f in found}
        eps: dict[str, dict] = {}
        first: dict[int, str] = {}  # the first episode in each file
        for e in known:
            f = files.get(e["episodeFileId"])
            if not f:
                continue
            eid = f"e{e['id']}"
            eps[eid] = {"id": eid, "kind": "episode", "series": f"s{sid}",
                        "series_title": s.get("title") or "",
                        "season": e["seasonNumber"], "episode": e["episodeNumber"],
                        "title": e.get("title") or "", "overview": e.get("overview") or "",
                        "air_date": e.get("airDate"),
                        "runtime": (e.get("runtime") or s.get("runtime") or 0) * 60,
                        "added": f.get("dateAdded"), "file": self._file(f), "_art": ("sonarr", sid)}
            # Two episodes in one file: the second says whose file it is.
            if first.setdefault(f["id"], eid) != eid:
                eps[eid]["shares"] = first[f["id"]]
        if not eps:
            return None, {}
        seasons = sorted({e["season"] for e in eps.values()})
        show = {"id": f"s{sid}", "kind": "series", "title": s.get("title") or "",
                "sort_title": s.get("sortTitle") or (s.get("title") or "").lower(),
                "year": s.get("year"), "overview": s.get("overview") or "",
                "genres": s.get("genres") or [], "certification": s.get("certification"),
                "rating": (s.get("ratings") or {}).get("value"),
                "added": max((e["added"] or "" for e in eps.values()), default=None),
                "seasons": seasons, "episode_count": len(eps),
                "art": _image_kinds(s.get("images")), "_art": ("sonarr", sid), "_number": s.get("tvdbId"),
                # How many episodes each season has in all, here or not.
                "_seasons": {x.get("seasonNumber"): (x.get("statistics") or {}).get("totalEpisodeCount")
                             for x in s.get("seasons") or []}}
        return show, eps

    # ---- what isn't here yet (for uploads) ----------------------------------

    def search(self, kind: str, title: str, year: int | None) -> list[dict]:
        """What a name could be, best first, with the ``id`` of one that is on the list."""
        if kind == "movie":
            found, have, number = self.own.lookup.movies(title, year), self.own.movies(), "tmdbId"
        else:
            found, have, number = self.own.lookup.shows(title), self.own.shows(), "tvdbId"
        ids = {x[number]: x["id"] for x in have}
        return [f | {"id": ids.get(f[number])} for f in found]

    def known_shows(self) -> list[dict]:
        """Every show on the list, also one that has no episode here yet."""
        return self.own.shows()

    def known_episodes(self, show_id: int) -> list[dict]:
        """A show's episodes, here or not."""
        return self.own.episodes(show_id)[0]

    # ---- lookups -----------------------------------------------------------

    def item(self, item_id: str) -> dict | None:
        self.refresh()
        if movie_of(item_id):
            return next((x for x in self.extras_of(movie_of(item_id)) if x["id"] == item_id), None)
        return self.movies.get(item_id) or self.episodes.get(item_id) or self.series.get(item_id)

    def extras_of(self, movie_id: str) -> list[dict]:
        self.refresh()
        movie = self.movies.get(movie_id)
        return self.disc.of(movie) if movie else []

    def episodes_of(self, series_id: str) -> list[dict]:
        self.refresh()
        return sorted((e for e in self.episodes.values() if e["series"] == series_id),
                      key=lambda e: (e["season"] or 0, e["episode"] or 0))

    def art(self, item_id: str, kind: str) -> bytes | None:
        """A poster or fanart image, fetched once and kept."""
        item = self.item(item_id)
        if item and item["kind"] == "episode":
            item = self.series.get(item["series"])
        if not item or kind not in ("poster", "fanart"):
            return None
        # (The pictures are still named after Radarr and Sonarr, which kept this list once, so
        # that none has to be fetched again.)
        source, owner = item["_art"]
        cached = self.art_cache / f"{source}-{owner}-{kind}.jpg" if self.art_cache else None
        if cached and cached.is_file():
            return cached.read_bytes()
        try:
            data = self.own.cover("movie" if source == "radarr" else "show", owner, kind)
        except Exception:
            return None
        if data is None:
            return None
        if cached:
            # A temporary file per request: two requests for the same uncached
            # picture can overlap, and a shared name would let one rename the
            # other's file away (or expose a half-written image).
            cached.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=cached.parent, prefix=cached.name, suffix=".part")
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(data)
                os.replace(tmp, cached)
            except OSError:
                Path(tmp).unlink(missing_ok=True)
        return data


def up_next(episodes: list[dict], progress: dict[str, dict]) -> dict | None:
    """The episode of a series to go on with (``episodes`` as ``episodes_of`` has them):
    the one watched last when it isn't finished, else the one after it (None after the
    last). A series nobody started begins with its first season, not its specials."""
    started = [e for e in episodes if e["id"] in progress]
    if not started:
        return next((e for e in episodes if e["season"]), episodes[0] if episodes else None)
    last = max(started, key=lambda e: progress[e["id"]]["updated_at"])
    if not progress[last["id"]]["watched"]:
        return last
    # (Specials follow specials. The rest of a file that was watched is watched too.)
    file = last.get("shares") or last["id"]
    return next((e for e in episodes[episodes.index(last) + 1:]
                 if bool(e["season"]) == bool(last["season"]) and e.get("shares") != file), None)


def public(item: dict, progress: dict | None = None) -> dict:
    """An item as the app sees it: no server paths, with this login's progress."""
    out = {k: v for k, v in item.items() if not k.startswith("_")}
    if "file" in out:
        out["file"] = {k: v for k, v in out["file"].items() if not k.startswith("_")}
    if progress:
        out["progress"] = progress
    return out
