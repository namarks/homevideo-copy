"""Place names for the "Where was it?" box: suggestions as you type, typos forgiven.

Two sources, searched together:

* places the family already used on the site (from the edits), shown first;
* an optional offline list of world cities, built once by ``fetch-places`` from
  GeoNames (cities of 15,000+ people; data CC BY 4.0, https://www.geonames.org).
  Nothing is looked up online while people type.

Matching is by shared letter triples, then ranked by how alike the words are
(``difflib``), with a nudge for bigger cities, so "san frnaciso" still finds
"San Francisco, CA".
"""

from __future__ import annotations

import csv
import io
import math
import re
import unicodedata
import urllib.request
import zipfile
from collections import Counter
from difflib import SequenceMatcher
from pathlib import Path

GEONAMES = "https://download.geonames.org/export/dump/"


def norm(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


def _grams(text: str) -> set[str]:
    padded = f"  {text} "
    return {padded[i:i + 3] for i in range(len(padded) - 2)}


# ---- building the list -------------------------------------------------------

def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "homevideo-site"})
    with urllib.request.urlopen(req, timeout=120) as r:
        return r.read()


def build(cities: str, countries: str, out: Path, admin1: str = "") -> int:
    """Write the place list (TSV: name, lat, lon, population) from GeoNames files.

    US towns read "Town, State" (full state name, as the family types it); the rest
    read "Town, Country".
    """
    states = {}
    for line in admin1.splitlines():
        cols = line.split("\t")
        if len(cols) > 1 and cols[0].startswith("US."):
            states[cols[0][3:]] = cols[1]
    country_names = {}
    for line in countries.splitlines():
        if line.startswith("#") or not line.strip():
            continue
        cols = line.split("\t")
        if len(cols) > 4:
            country_names[cols[0]] = cols[4]
    rows = []
    for line in cities.splitlines():
        cols = line.split("\t")
        if len(cols) < 15:
            continue
        name, lat, lon, cc, admin1, pop = cols[1], cols[4], cols[5], cols[8], cols[10], cols[14]
        if cc == "US" and admin1:
            label = f"{name}, {states.get(admin1, admin1)}"
        else:
            label = f"{name}, {country_names.get(cc, cc)}"
        rows.append((label, lat, lon, pop or "0"))
    rows.sort(key=lambda r: -int(r[3]))
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="") as fh:
        w = csv.writer(fh, delimiter="\t", lineterminator="\n")
        w.writerow(["name", "lat", "lon", "population"])
        w.writerows(rows)
    return len(rows)


def fetch(out: Path) -> int:
    """Download GeoNames' cities15000 list and write it as a place list."""
    with zipfile.ZipFile(io.BytesIO(_get(GEONAMES + "cities15000.zip"))) as z:
        cities = z.read("cities15000.txt").decode("utf-8")
    countries = _get(GEONAMES + "countryInfo.txt").decode("utf-8")
    admin1 = _get(GEONAMES + "admin1CodesASCII.txt").decode("utf-8")
    return build(cities, countries, out, admin1)


# ---- searching ---------------------------------------------------------------

class Places:
    def __init__(self, path: Path | None = None):
        self.names: list[str] = []
        self.coords: list[tuple[float, float]] = []
        self.pop: list[int] = []
        self._norm: list[str] = []
        self._town: list[str] = []
        self._index: dict[str, list[int]] = {}
        self._by_norm: dict[str, int] | None = None  # (built on the first locate)
        self._by_town: dict[str, list[int]] = {}
        if path:
            self._load(Path(path))

    def _load(self, path: Path) -> None:
        with path.open(newline="") as fh:
            for row in csv.DictReader(fh, delimiter="\t"):
                self._add(row["name"], (float(row["lat"]), float(row["lon"])),
                          int(row["population"] or 0))

    def _add(self, name: str, coords, pop: int) -> None:
        i = len(self.names)
        self.names.append(name)
        self.coords.append(coords)
        self.pop.append(pop)
        self._norm.append(norm(name))
        self._town.append(norm(name.split(",")[0]))
        for g in _grams(self._town[i]):
            self._index.setdefault(g, []).append(i)

    def __len__(self) -> int:
        return len(self.names)

    @staticmethod
    def _score(q: str, town: str, full: str) -> float:
        if full.startswith(q) or town.startswith(q):
            return 1.0 + min(len(q), len(town)) / max(len(town), 1) * 0.1
        town_part = q.split(" ")[: max(1, len(town.split(" ")))]
        a = SequenceMatcher(None, q, full[:len(q) + 2]).ratio()
        b = SequenceMatcher(None, " ".join(town_part), town).ratio()
        return max(a, b)

    def search(self, query: str, used: dict[str, int] | None = None,
               limit: int = 8) -> list[dict]:
        q = norm(query)
        if len(q) < 2:
            return []
        out: dict[str, dict] = {}
        for name, count in (used or {}).items():
            n = norm(name)
            score = self._score(q, norm(name.split(",")[0]), n)
            if score >= 0.6:
                out[n] = {"name": name, "used": count, "score": score + 0.5}
        hits = Counter()
        for g in _grams(q.split(" ")[0] if len(q.split(" ")[0]) >= 3 else q):
            for i in self._index.get(g, ()):
                hits[i] += 1
        for g in _grams(q):
            for i in self._index.get(g, ()):
                hits[i] += 1
        for i, _ in hits.most_common(400):
            score = self._score(q, self._town[i], self._norm[i])
            if score < 0.6:
                continue
            score += 0.04 * math.log10(max(self.pop[i], 10))
            key = self._norm[i]
            if key in out:
                out[key].setdefault("lat", self.coords[i][0])
                out[key].setdefault("lon", self.coords[i][1])
                continue
            out[key] = {"name": self.names[i], "lat": self.coords[i][0],
                        "lon": self.coords[i][1], "used": 0, "score": score}
        ranked = sorted(out.values(), key=lambda r: -r["score"])[:limit]
        for r in ranked:
            r.pop("score")
        return ranked

    def locate(self, name: str) -> tuple[float, float] | None:
        """Where a place name is, for the map: the town on the list it names
        ("Carmel, California" as the list writes it, or a town and the start of
        its state or country, "Carmel, CA" too when only one Carmel's region starts
        so), else a bare town name's biggest namesake. None when the list has no
        such town (a spot typed by hand, "Grandma's house")."""
        if not self.names or not name:
            return None
        if self._by_norm is None:
            by_norm: dict[str, int] = {}
            by_town: dict[str, list[int]] = {}
            for i, (full, town) in enumerate(zip(self._norm, self._town)):
                by_norm.setdefault(full, i)
                by_town.setdefault(town, []).append(i)
            self._by_norm, self._by_town = by_norm, by_town
        n = norm(name)
        if n in self._by_norm:
            return self.coords[self._by_norm[n]]
        town, _, region = (norm(x) for x in name.partition(","))
        hits = [i for i in self._by_town.get(town, ())
                if not region or _region_fits(region, self._norm[i][len(town):].strip())]
        if not hits:
            return None
        return self.coords[max(hits, key=lambda i: self.pop[i])]

    def nearest(self, lat: float, lon: float, within_km: float = 40.0) -> dict | None:
        """The closest town on the list to a GPS point, {"name", "km"}, when one is
        within ``within_km`` (the list holds towns of 15,000+ people)."""
        best, best_km = None, within_km
        span = within_km / 111.0 + 0.01  # degrees of latitude to look at
        for i, (a, b) in enumerate(self.coords):
            if abs(a - lat) > span:
                continue
            km = _km(lat, lon, a, b)
            if km <= best_km:
                best, best_km = i, km
        return None if best is None else {"name": self.names[best], "km": round(best_km, 1)}


# Two-letter US state codes, so "Carmel, CA" finds "Carmel, California".
US_STATES = dict(zip(
    "al ak az ar ca co ct de dc fl ga hi id il in ia ks ky la me md ma mi mn ms mo mt ne nv nh"
    " nj nm ny nc nd oh ok or pa ri sc sd tn tx ut vt va wa wv wi wy".split(),
    ["alabama", "alaska", "arizona", "arkansas", "california", "colorado", "connecticut",
     "delaware", "district of columbia", "florida", "georgia", "hawaii", "idaho", "illinois",
     "indiana", "iowa", "kansas", "kentucky", "louisiana", "maine", "maryland",
     "massachusetts", "michigan", "minnesota", "mississippi", "missouri", "montana",
     "nebraska", "nevada", "new hampshire", "new jersey", "new mexico", "new york",
     "north carolina", "north dakota", "ohio", "oklahoma", "oregon", "pennsylvania",
     "rhode island", "south carolina", "south dakota", "tennessee", "texas", "utah",
     "vermont", "virginia", "washington", "west virginia", "wisconsin", "wyoming"]))


def _region_fits(typed: str, listed: str) -> bool:
    """Whether a typed state or country ("ca", "calif", "usa") names the list's."""
    typed = US_STATES.get(typed, typed)
    return listed.startswith(typed) or (typed in ("us", "usa", "united states")
                                        and listed in US_STATES.values())


def _km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    h = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.asin(min(1.0, math.sqrt(h)))
