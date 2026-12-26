"""What a movie or a TV show is: its name, year, description, pictures and episodes.

Movies come from TMDB (https://www.themoviedb.org), which wants a free key of one's own
(``serve --tmdb-key FILE``) and this said wherever the site credits its sources: "This
product uses the TMDB API but is not endorsed or certified by TMDB." Shows come from
skyhook.sonarr.tv, by TheTVDB's numbers, which are the ones discs and files go by.

The answers name their fields as Radarr and Sonarr name them (``MediaList`` keeps them so,
beside what it copied from those two).
"""

from __future__ import annotations

import json
import re
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

TMDB = "https://api.themoviedb.org/3/"
TMDB_PICTURES = "https://image.tmdb.org/t/p/original"
SHOWS = "https://skyhook.sonarr.tv/v1/tvdb/"
PICTURE_HOSTS = {"image.tmdb.org", "artworks.thetvdb.com"}
ANSWER_MAX = 30 * 1024 ** 2
PICTURE_MAX = 25 * 1024 ** 2
MOST = 10  # how many movies a search looks at closely
COUNTRY = "US"  # whose age ratings are shown
# The languages films are mostly made in, by the codes the two sources use.
LANGUAGES = {
    "en": "English", "eng": "English", "fr": "French", "fra": "French", "fre": "French",
    "de": "German", "deu": "German", "ger": "German", "es": "Spanish", "spa": "Spanish",
    "it": "Italian", "ita": "Italian", "ja": "Japanese", "jpn": "Japanese", "ko": "Korean",
    "kor": "Korean", "zh": "Chinese", "zho": "Chinese", "chi": "Chinese", "cn": "Chinese",
    "pt": "Portuguese", "por": "Portuguese", "ru": "Russian", "rus": "Russian", "sv": "Swedish",
    "swe": "Swedish", "da": "Danish", "dan": "Danish", "no": "Norwegian", "nor": "Norwegian",
    "fi": "Finnish", "fin": "Finnish", "nl": "Dutch", "nld": "Dutch", "dut": "Dutch",
    "pl": "Polish", "pol": "Polish", "he": "Hebrew", "heb": "Hebrew", "hi": "Hindi",
    "hin": "Hindi", "ar": "Arabic", "ara": "Arabic", "tr": "Turkish", "tur": "Turkish",
    "cs": "Czech", "ces": "Czech", "cze": "Czech", "hu": "Hungarian", "hun": "Hungarian",
    "el": "Greek", "ell": "Greek", "gre": "Greek"}


class LookupFailed(OSError):
    """The source didn't answer, or not with something usable. Never has the key in it."""


def sort_title(title: str) -> str:
    plain = "".join(c for c in unicodedata.normalize("NFKD", title) if not unicodedata.combining(c))
    plain = re.sub(r"[^\w\s-]", "", plain.lower())  # ("Ann's" beside "Anns")
    return re.sub(r"^(the|a|an)\s+(?=\S)", "", " ".join(plain.split())) or title.lower()


def _year(date) -> int | None:
    return int(date[:4]) if isinstance(date, str) and re.match(r"\d{4}", date) else None


def _language(code) -> dict | None:
    return {"name": LANGUAGES.get(code, code)} if isinstance(code, str) and code else None


def fetch(url: str, headers: dict | None = None, most: int = ANSWER_MAX, timeout: float = 15) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "homevideo", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(most + 1)
    if len(data) > most:
        raise ValueError("far too long")
    return data


def picture(url: str | None) -> bytes | None:
    """A poster or a background, from the two places the sources keep them."""
    where = urllib.parse.urlsplit(url or "")
    if where.scheme != "https" or where.hostname not in PICTURE_HOSTS:
        return None
    try:
        data = fetch(url, most=PICTURE_MAX, timeout=30)
    except (OSError, ValueError):
        return None
    return data if data[:3] == b"\xff\xd8\xff" else None


class Lookup:
    """``key``: TMDB's, either of the two kinds it gives out. Without one there are only shows."""

    def __init__(self, key: str = ""):
        self.key = key.strip()

    # ---- movies ----------------------------------------------------------------

    def _tmdb(self, path: str, **query) -> dict | None:
        """TMDB's answer; None when it has no such thing."""
        if not self.key:
            raise LookupFailed("movies can't be looked up without a TMDB key")
        headers = {}
        if self.key.startswith("eyJ"):  # (the long one, a "read access token")
            headers["Authorization"] = f"Bearer {self.key}"
        else:
            query["api_key"] = self.key
        return self._json(f"{TMDB}{path}?{urllib.parse.urlencode(query)}", "TMDB", headers)

    @staticmethod
    def _json(url: str, who: str, headers: dict | None = None):
        try:
            return json.loads(fetch(url, headers))
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise LookupFailed(f"{who} answered {exc.code}") from None
        except (OSError, ValueError) as exc:
            # (Not the exception's own words: they could have the address in them.)
            raise LookupFailed(f"{who} can't be reached ({type(exc).__name__})") from None

    def movie(self, number: int) -> dict | None:
        """Everything about the movie with this TMDB number; None when there is none."""
        m = self._tmdb(f"movie/{int(number)}", append_to_response="release_dates")
        if not m or not m.get("title"):
            return None
        ratings = [d for c in (m.get("release_dates") or {}).get("results") or []
                   if c.get("iso_3166_1") == COUNTRY for d in c.get("release_dates") or []
                   if d.get("certification")]
        # (The cinema's own first: a disc can have an unrated version of the film.)
        ratings.sort(key=lambda d: (d.get("type") != 3, d.get("release_date") or ""))
        return {"tmdbId": m["id"], "title": m["title"], "sortTitle": sort_title(m["title"]),
                "year": _year(m.get("release_date")), "overview": m.get("overview") or "",
                "genres": [g["name"] for g in m.get("genres") or [] if g.get("name")],
                "runtime": m.get("runtime") or 0,
                "certification": ratings[0]["certification"] if ratings else None,
                "ratings": {"tmdb": {"value": m["vote_average"]}} if m.get("vote_average") else {},
                "originalLanguage": _language(m.get("original_language")),
                "images": [{"coverType": kind, "remoteUrl": TMDB_PICTURES + m[key]}
                           for kind, key in (("poster", "poster_path"), ("fanart", "backdrop_path")) if m.get(key)]}

    def movies(self, title: str, year: int | None = None) -> list[dict]:
        """The movies a name could be, TMDB's best first."""
        numbers: list[int] = []
        # (With the year, then without: people and discs can be a year off.)
        for more in ([{"year": year}, {}] if year else [{}]):
            found = self._tmdb("search/movie", query=title, include_adult="false", **more) or {}
            numbers += [m["id"] for m in found.get("results") or [] if m.get("id") and m["id"] not in numbers]
        with ThreadPoolExecutor(5) as pool:
            return [m for m in pool.map(self.movie, numbers[:MOST]) if m]

    # ---- shows -----------------------------------------------------------------

    @staticmethod
    def _about(s: dict) -> dict:
        rating = (s.get("rating") or {}).get("value")
        try:
            rating = float(rating)
        except (TypeError, ValueError):
            rating = None
        return {"tvdbId": s["tvdbId"], "title": s["title"], "sortTitle": sort_title(s["title"]),
                "year": _year(s.get("firstAired")), "overview": s.get("overview") or "",
                "genres": s.get("genres") or [], "runtime": s.get("runtime") or 0,
                "certification": s.get("contentRating"),
                "ratings": {"value": rating} if rating else {},
                "originalLanguage": _language(s.get("originalLanguage")),
                "images": [{"coverType": i["coverType"].lower(), "remoteUrl": i["url"]}
                           for i in s.get("images") or [] if i.get("coverType") in ("Poster", "Fanart") and i.get("url")]}

    def show(self, number: int) -> tuple[dict, list[dict]] | None:
        """(the show with this TVDB number, its episodes); None when there is none."""
        s = self._json(f"{SHOWS}shows/en/{int(number)}", "the list of episodes")
        if not s or not s.get("title"):
            return None
        episodes = [{"tvdbId": e.get("tvdbId"), "seasonNumber": e["seasonNumber"], "episodeNumber": e["episodeNumber"],
                     "title": e.get("title") or "", "overview": e.get("overview") or "",
                     "airDate": e.get("airDate"), "runtime": e.get("runtime") or 0}
                    for e in s.get("episodes") or []
                    if isinstance(e.get("seasonNumber"), int) and isinstance(e.get("episodeNumber"), int)]
        return self._about({"tvdbId": number, **s}), episodes

    def shows(self, title: str) -> list[dict]:
        """The shows a name could be, best first."""
        found = self._json(f"{SHOWS}search/en/?{urllib.parse.urlencode({'term': title.lower()})}", "the list of shows")
        return [self._about(s) for s in found if s.get("tvdbId") and s.get("title")] if isinstance(found, list) else []
