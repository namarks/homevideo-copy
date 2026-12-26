"""The list of movies and TV shows, kept by the site itself (``serve --media-list FILE``).

One SQLite file says what each title is and which file it plays; the videos are in
``Movies/`` and ``TV/`` of one folder (``--movies-root``). The site reads it, the program
that imports discs and files adds to it (both on the machine that has the file: SQLite
isn't for network shares), and nothing else needs to run.

Until now Radarr and Sonarr kept this list. ``copy_from`` takes theirs over with the same
numbers, because a title's number is what everything else hangs on: how far somebody
watched, the light versions, who may see it, an extra's id. Titles that are added here
start at ``FIRST_OWN``, so no number is ever used for two things. What is known about a
title is kept as those two name it (``ABOUT``), which is also what ``MediaLibrary`` reads.
"""

from __future__ import annotations

import contextlib
import fcntl
import filecmp
import json
import os
import shutil
import sqlite3
import subprocess
import time
from pathlib import Path

from .photos import _tool
from .titlelookup import Lookup, picture

MOVIES, TV = "Movies", "TV"
FIRST_OWN = {"movie": 1001, "show": 1001, "episode": 100_001}
ABOUT = ("title", "sortTitle", "year", "overview", "genres", "runtime", "certification",
         "ratings", "originalLanguage", "images")
ABOUT_EPISODE = ("title", "overview", "airDate", "runtime")
ABOUT_FILE = ("videoCodec", "videoBitDepth", "videoDynamicRangeType", "resolution", "audioCodec")
SCHEMA = """
CREATE TABLE IF NOT EXISTS file (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    path TEXT NOT NULL UNIQUE,          -- below the folder of --movies-root
    size INTEGER NOT NULL,
    added TEXT NOT NULL,                -- when it came into the library, UTC
    about TEXT NOT NULL                 -- ABOUT_FILE
);
CREATE TABLE IF NOT EXISTS movie (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb INTEGER NOT NULL UNIQUE,
    folder TEXT NOT NULL UNIQUE,
    added TEXT NOT NULL,
    about TEXT NOT NULL,                -- ABOUT
    file INTEGER REFERENCES file(id) ON DELETE SET NULL
);
CREATE TABLE IF NOT EXISTS show (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tvdb INTEGER NOT NULL UNIQUE,
    folder TEXT NOT NULL UNIQUE,
    added TEXT NOT NULL,
    about TEXT NOT NULL                 -- ABOUT
);
CREATE TABLE IF NOT EXISTS episode (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    show INTEGER NOT NULL REFERENCES show(id) ON DELETE CASCADE,
    tvdb INTEGER,
    season INTEGER NOT NULL,
    number INTEGER NOT NULL,
    about TEXT NOT NULL,                -- ABOUT_EPISODE
    file INTEGER REFERENCES file(id) ON DELETE SET NULL     -- (two episodes can share one)
);
CREATE INDEX IF NOT EXISTS episode_show ON episode(show, season, number);
"""


class ListError(RuntimeError):
    """Why something can't be put on the list, for a person to read."""


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _about(source: dict, fields: tuple) -> str:
    return json.dumps({k: source[k] for k in fields if source.get(k) is not None}, ensure_ascii=False)


def safe_name(name: str) -> str:
    """A title as a folder or file name on any computer in the house."""
    name = "".join(c for c in name if c.isprintable() and c not in '\\/:*?"<>|').strip(" .")
    return name[:150] or "Untitled"


def title_and_year(about: dict) -> str:
    return f"{about['title']} ({about['year']})" if about.get("year") else about["title"]


# ffprobe's names for what Radarr and Sonarr call something else.
VIDEO = {"hevc": "h265", "mpeg2video": "MPEG2", "vc1": "VC1", "av1": "AV1"}


def describe(path: Path) -> dict:
    """What is in a video file (``ABOUT_FILE``)."""
    tool = _tool("ffprobe")
    if not tool:
        raise ListError("ffprobe isn't installed")
    try:
        done = subprocess.run([tool, "-v", "error", "-print_format", "json", "-show_streams", str(path)],
                              capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=120, check=True)
        streams = json.loads(done.stdout or "{}").get("streams") or []
    except (OSError, subprocess.SubprocessError, ValueError) as exc:
        raise ListError(f"{path.name} can't be read ({type(exc).__name__})") from None
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    if video is None:
        raise ListError(f"{path.name} has no picture in it")
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    first = next((s for s in audio if (s.get("disposition") or {}).get("default")), audio[0] if audio else {})
    shades = str(video.get("pix_fmt") or "")
    dolby = any("DOVI" in str(d.get("side_data_type")) for d in video.get("side_data_list") or [])
    hdr = {"smpte2084": "HDR10", "arib-std-b67": "HLG"}.get(video.get("color_transfer"), "")
    codec = video.get("codec_name") or ""
    return {"videoCodec": VIDEO.get(codec, codec),
            "videoBitDepth": 12 if "p12" in shades else 10 if "p10" in shades else 8,
            "videoDynamicRangeType": " ".join(x for x in ("DV" if dolby else "", hdr) if x),
            "resolution": f"{video.get('width')}x{video.get('height')}",
            "audioCodec": (first.get("codec_name") or "").upper()}


class MediaList:
    """The list in ``db``, of the videos below ``root``. Safe to use from several threads
    and programs at once: every call opens the file for itself."""

    def __init__(self, db: Path, root: Path, lookup: Lookup | None = None):
        self.db, self.root, self.lookup = Path(db), Path(root).absolute(), lookup or Lookup()
        with self._open() as con:
            con.execute("PRAGMA journal_mode=WAL")
            con.executescript(SCHEMA)
            with con:
                self._number_from(con, FIRST_OWN)

    @contextlib.contextmanager
    def _open(self):
        con = sqlite3.connect(self.db, timeout=30)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA foreign_keys=ON")
            yield con
        finally:
            con.close()

    @contextlib.contextmanager
    def _change(self):
        """A change that happens whole or not at all, one program at a time."""
        with self._open() as con:
            con.execute("BEGIN IMMEDIATE")
            with con:
                yield con

    @contextlib.contextmanager
    def _own_change(self):
        """A title or a video of its own: from now on the list can't be filled from Radarr and
        Sonarr again (``copy_from``), which would lose it."""
        with self._change() as con:
            con.execute("PRAGMA user_version=1")
            yield con

    @contextlib.contextmanager
    def _placing(self):
        """One video at a time goes into the library, whichever program brings it: from the
        look whether it is there already until the list knows of it. (Not the database's own
        lock: a big film can take minutes to copy, and the site goes on reading.)"""
        with open(f"{self.db}.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    @staticmethod
    def _number_from(con, first: dict[str, int]) -> None:
        for table, number in first.items():
            row = con.execute("SELECT seq FROM sqlite_sequence WHERE name=?", (table,)).fetchone()
            if row is None:
                con.execute("INSERT INTO sqlite_sequence(name, seq) VALUES(?, ?)", (table, number - 1))
            elif row["seq"] < number - 1:
                con.execute("UPDATE sqlite_sequence SET seq=? WHERE name=?", (number - 1, table))

    # ---- reading (as Radarr and Sonarr answer, for MediaLibrary) -------------------------

    def _file(self, row) -> dict:
        return {"id": row["file"], "path": str(self.root / row["path"]), "size": row["size"],
                "dateAdded": row["file_added"], "mediaInfo": json.loads(row["file_about"])}

    _WITH_FILE = "SELECT t.*, f.path, f.size, f.added AS file_added, f.about AS file_about " \
                 "FROM {} t LEFT JOIN file f ON f.id = t.file "

    def _movie(self, row) -> dict:
        return {**json.loads(row["about"]), "id": row["id"], "tmdbId": row["tmdb"], "added": row["added"],
                "path": str(self.root / row["folder"]), "hasFile": row["path"] is not None,
                "movieFile": self._file(row) if row["path"] is not None else None}

    def movies(self) -> list[dict]:
        with self._open() as con:
            return [self._movie(r) for r in con.execute(self._WITH_FILE.format("movie") + "ORDER BY t.id")]

    def movie(self, movie_id: int) -> dict | None:
        with self._open() as con:
            row = con.execute(self._WITH_FILE.format("movie") + "WHERE t.id=?", (movie_id,)).fetchone()
        return self._movie(row) if row else None

    def shows(self) -> list[dict]:
        with self._open() as con:
            counts: dict[int, dict[int, int]] = {}
            for r in con.execute("SELECT show, season, COUNT(*) AS n FROM episode GROUP BY show, season"):
                counts.setdefault(r["show"], {})[r["season"]] = r["n"]
            return [{**json.loads(r["about"]), "id": r["id"], "tvdbId": r["tvdb"], "added": r["added"],
                     "path": str(self.root / r["folder"]),
                     "seasons": [{"seasonNumber": s, "statistics": {"totalEpisodeCount": n}}
                                 for s, n in sorted(counts.get(r["id"], {}).items())]}
                    for r in con.execute("SELECT * FROM show ORDER BY id")]

    def episodes(self, show_id: int) -> tuple[list[dict], list[dict]]:
        """(a show's episodes, here or not; the files they are in)."""
        with self._open() as con:
            rows = con.execute(self._WITH_FILE.format("episode") + "WHERE t.show=? ORDER BY t.season, t.number",
                               (show_id,)).fetchall()
        files = {r["file"]: self._file(r) for r in rows if r["path"] is not None}
        return [{**json.loads(r["about"]), "id": r["id"], "tvdbId": r["tvdb"], "seasonNumber": r["season"],
                 "episodeNumber": r["number"], "hasFile": r["path"] is not None,
                 "episodeFileId": r["file"] or 0} for r in rows], list(files.values())

    def cover(self, kind: str, title_id: int, which: str) -> bytes | None:
        """A title's poster or fanart, from where its source keeps it."""
        with self._open() as con:
            row = con.execute(f"SELECT about FROM {'movie' if kind == 'movie' else 'show'} WHERE id=?",
                              (title_id,)).fetchone()
        images = json.loads(row["about"]).get("images") or [] if row else []
        return picture(next((i.get("remoteUrl") for i in images if i.get("coverType") == which), None))

    # ---- adding ------------------------------------------------------------------------

    @staticmethod
    def _folder(top: str, about: dict, number: str) -> str:
        """A folder of its own for a title, its number in it, as the ones that Radarr and
        Sonarr made (two films can have one name and year)."""
        return f"{top}/{safe_name(title_and_year(about))} [{number}]"

    def add_movie(self, tmdb: int) -> dict:
        """The movie with this TMDB number, put on the list (still without a file) if need be."""
        with self._open() as con:
            row = con.execute("SELECT id FROM movie WHERE tmdb=?", (tmdb,)).fetchone()
        if row:
            return self.movie(row["id"])
        about = self.lookup.movie(tmdb)
        if about is None:
            raise ListError("there is no movie with this number any more")
        with self._own_change() as con:
            row = con.execute("SELECT id FROM movie WHERE tmdb=?", (tmdb,)).fetchone()
            new = row["id"] if row else con.execute(
                "INSERT INTO movie(tmdb, folder, added, about) VALUES(?, ?, ?, ?)",
                (tmdb, self._folder(MOVIES, about, f"tmdbid-{tmdb}"), _now(), _about(about, ABOUT))).lastrowid
        return self.movie(new)

    def add_show(self, tvdb: int) -> dict:
        """The show with this TVDB number and all its episodes, put on the list if need be."""
        with self._open() as con:
            row = con.execute("SELECT id FROM show WHERE tvdb=?", (tvdb,)).fetchone()
        if not row:
            found = self.lookup.show(tvdb)
            if found is None:
                raise ListError("there is no show with this number any more")
            with self._own_change() as con:
                row = con.execute("SELECT id FROM show WHERE tvdb=?", (tvdb,)).fetchone()
                if not row:
                    new = con.execute("INSERT INTO show(tvdb, folder, added, about) VALUES(?, ?, ?, ?)",
                                      (tvdb, self._folder(TV, found[0], f"tvdbid-{tvdb}"), _now(),
                                       _about(found[0], ABOUT))).lastrowid
                    self._episodes(con, new, found[1])
        return next(s for s in self.shows() if s["tvdbId"] == tvdb)

    def _place(self, made: Path, rel: str) -> dict:
        """Move a finished video to its place, which then has all of it or nothing. What is
        in it (read first: one that can't be read doesn't go into the library)."""
        dest = self.root / rel
        if not (self.root / rel.split("/")[0]).is_dir():
            raise ListError("the library's folder can't be reached")
        if dest.exists():
            # (An earlier try that was cut off just before the list was told. Every byte is
            # compared: a big film takes minutes, but this happens once in a blue moon.)
            if made.exists() and not filecmp.cmp(made, dest, shallow=False):
                raise ListError(f"there is another {dest.name} in the library's folder already")
            about = describe(dest)
            made.unlink(missing_ok=True)
            return about
        about = describe(made)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(made, dest)
        except OSError:
            if not made.is_file():
                raise
            part = dest.with_name(f".{dest.name}.part")  # (from another disk or share)
            shutil.copyfile(made, part)
            if part.stat().st_size != made.stat().st_size:
                part.unlink(missing_ok=True)
                raise ListError(f"{dest.name} didn't arrive whole in the library") from None
            os.replace(part, dest)
            made.unlink()
        return about

    def _keep_file(self, con, rel: str, about: dict) -> int:
        size = (self.root / rel).stat().st_size
        con.execute("INSERT INTO file(path, size, added, about) VALUES(?, ?, ?, ?) "
                    "ON CONFLICT(path) DO UPDATE SET size=excluded.size, about=excluded.about",
                    (rel, size, _now(), _about(about, ABOUT_FILE)))
        return con.execute("SELECT id FROM file WHERE path=?", (rel,)).fetchone()["id"]

    def put_movie(self, movie_id: int, made: Path) -> dict:
        """Move a finished video into the library as this movie."""
        with self._placing():
            return self._put_movie(movie_id, made)

    def _put_movie(self, movie_id: int, made: Path) -> dict:
        movie = self.movie(movie_id)
        if movie is None:
            raise ListError("this movie isn't on the list")
        if movie["hasFile"]:
            raise ListError(f"{movie['title']} is in the library already")
        folder = str(Path(movie["path"]).relative_to(self.root))
        rel = f"{folder}/{safe_name(title_and_year(movie))}{made.suffix.lower()}"
        about = self._place(made, rel)
        with self._own_change() as con:
            con.execute("UPDATE movie SET file=? WHERE id=?", (self._keep_file(con, rel, about), movie_id))
        return self.movie(movie_id)

    def put_episodes(self, show_id: int, season: int, numbers: list[int], made: Path) -> list[int]:
        """Move a finished video into the library as these episodes (mostly one); their ids."""
        with self._placing():
            return self._put_episodes(show_id, season, numbers, made)

    def _put_episodes(self, show_id: int, season: int, numbers: list[int], made: Path) -> list[int]:
        show = next((s for s in self.shows() if s["id"] == show_id), None)
        if show is None:
            raise ListError("this show isn't on the list")
        have = {e["episodeNumber"]: e for e in self.episodes(show_id)[0] if e["seasonNumber"] == season}
        if not numbers or any(n not in have for n in numbers):
            raise ListError(f"{show['title']} has no such episode in season {season}")
        if any(have[n]["hasFile"] for n in numbers):
            raise ListError(f"this episode of {show['title']} is in the library already")
        folder = str(Path(show["path"]).relative_to(self.root))
        name = f"{safe_name(show['title'])} - S{season:02d}" + "".join(f"E{n:02d}" for n in numbers)
        rel = f"{folder}/{'Specials' if season == 0 else f'Season {season:02d}'}/{name}{made.suffix.lower()}"
        about = self._place(made, rel)
        ids = [have[n]["id"] for n in numbers]
        with self._own_change() as con:
            file = self._keep_file(con, rel, about)
            con.executemany("UPDATE episode SET file=? WHERE id=?", [(file, i) for i in ids])
        return ids

    def look_again(self, path: Path) -> None:
        """A video in the library was changed (its soundtracks, its subtitles)."""
        rel = str(Path(path).relative_to(self.root))
        about = describe(Path(path))
        with self._change() as con:
            if con.execute("SELECT 1 FROM file WHERE path=?", (rel,)).fetchone():
                self._keep_file(con, rel, about)

    # ---- keeping it true ---------------------------------------------------------------

    def _episodes(self, con, show_id: int, found: list[dict]) -> None:
        """Bring a show's episodes in line with its source. An episode keeps its number here
        (TVDB can move it to another place in the show); one that is gone from the source
        goes too, unless there is a video of it."""
        rows = con.execute("SELECT * FROM episode WHERE show=?", (show_id,)).fetchall()
        by_tvdb = {r["tvdb"]: r["id"] for r in rows if r["tvdb"]}
        by_place = {(r["season"], r["number"]): r["id"] for r in rows if not r["tvdb"]}
        seen = set()
        for e in found:
            place = (e["seasonNumber"], e["episodeNumber"])
            old = by_tvdb.get(e.get("tvdbId")) or by_place.get(place)
            values = (e.get("tvdbId"), *place, _about(e, ABOUT_EPISODE))
            if old and old not in seen:
                con.execute("UPDATE episode SET tvdb=?, season=?, number=?, about=? WHERE id=?", (*values, old))
                seen.add(old)
            else:
                seen.add(con.execute("INSERT INTO episode(tvdb, season, number, about, show) VALUES(?, ?, ?, ?, ?)",
                                     (*values, show_id)).lastrowid)
        con.executemany("DELETE FROM episode WHERE id=? AND file IS NULL",
                        [(r["id"],) for r in rows if r["id"] not in seen])

    def refresh(self) -> dict:
        """Ask the sources again (new episodes, better descriptions) and look whether the
        videos are all still there: {looked_up, failed: [...], gone: [...]}."""
        report: dict = {"looked_up": 0, "failed": [], "gone": []}
        for movie in self.movies() if self.lookup.key else []:
            try:
                about = self.lookup.movie(movie["tmdbId"])
            except OSError as exc:
                report["failed"].append(f"{movie['title']}: {exc}")
                continue
            if about:
                with self._change() as con:
                    con.execute("UPDATE movie SET about=? WHERE id=?", (_about(about, ABOUT), movie["id"]))
                report["looked_up"] += 1
        for show in self.shows():
            try:
                found = self.lookup.show(show["tvdbId"])
            except OSError as exc:
                report["failed"].append(f"{show['title']}: {exc}")
                continue
            if found and found[1]:
                with self._change() as con:
                    con.execute("UPDATE show SET about=? WHERE id=?", (_about(found[0], ABOUT), show["id"]))
                    self._episodes(con, show["id"], found[1])
                report["looked_up"] += 1
        try:
            report["gone"] = self.forget_missing()
        except OSError as exc:
            report["failed"].append(f"the videos can't be looked at: {exc.strerror}")
        return report

    def forget_missing(self) -> list[str]:
        """Take videos off the list that somebody deleted; their paths. When a whole kind
        seems to be gone it is the network share that is, and nothing is forgotten."""
        with self._open() as con:
            rows = con.execute("SELECT id, path FROM file").fetchall()
        def there(row) -> bool:
            try:
                (self.root / row["path"]).stat()
            except FileNotFoundError:
                return False
            return True

        gone = []
        for top in (MOVIES, TV):
            mine = [r for r in rows if r["path"].startswith(f"{top}/")]
            missing = [r for r in mine if not there(r)]
            still = [r for r in mine if r not in missing]
            # (Asked again at the end: the share can go away while this looks.)
            if still and there(still[0]) and there(still[-1]):
                gone += [r for r in missing if not there(r)]
        with self._change() as con:
            con.executemany("DELETE FROM file WHERE id=?", [(r["id"],) for r in gone])
        return [r["path"] for r in gone]

    # ---- taking over from Radarr and Sonarr ------------------------------------------------

    def copy_from(self, media) -> dict:
        """Fill the list with what the Radarr and Sonarr of ``media`` (a ``MediaLibrary``) have,
        under the same numbers. Can be done again until something is added here."""
        def below(path) -> str:
            local = media.local_path(path)
            try:
                return str(local.relative_to(self.root))
            except (AttributeError, ValueError):
                raise ListError(f"{path} isn't in {self.root}") from None

        def keep(con, f: dict) -> int:
            return con.execute("INSERT INTO file(path, size, added, about) VALUES(?, ?, ?, ?)",
                               (below(f["path"]), f.get("size") or 0, f.get("dateAdded") or _now(),
                                _about(f.get("mediaInfo") or {}, ABOUT_FILE))).lastrowid

        movies = media.radarr.get("movie") if media.radarr else []
        shows = [(s, media.sonarr.get(f"episode?seriesId={s['id']}"), media.sonarr.get(f"episodefile?seriesId={s['id']}"))
                 for s in (media.sonarr.get("series") if media.sonarr else [])]
        with self._change() as con:
            if con.execute("PRAGMA user_version").fetchone()[0]:
                raise ListError("something was added to this list already, so it can't be filled again")
            for table in ("episode", "show", "movie", "file"):
                con.execute(f"DELETE FROM {table}")
            for m in movies:
                file = m.get("movieFile") if m.get("hasFile") else None
                con.execute("INSERT INTO movie(id, tmdb, folder, added, about, file) VALUES(?, ?, ?, ?, ?, ?)",
                            (m["id"], m["tmdbId"], below(m["path"]), m.get("added") or _now(), _about(m, ABOUT),
                             keep(con, file) if file else None))
            for s, episodes, files in shows:
                con.execute("INSERT INTO show(id, tvdb, folder, added, about) VALUES(?, ?, ?, ?, ?)",
                            (s["id"], s["tvdbId"], below(s["path"]), s.get("added") or _now(), _about(s, ABOUT)))
                kept = {f["id"]: keep(con, f) for f in files}
                for e in episodes:
                    con.execute("INSERT INTO episode(id, show, tvdb, season, number, about, file) VALUES(?, ?, ?, ?, ?, ?, ?)",
                                (e["id"], s["id"], e.get("tvdbId") or None, e["seasonNumber"], e["episodeNumber"],
                                 _about(e, ABOUT_EPISODE), kept.get(e.get("episodeFileId"))))
            self._number_from(con, FIRST_OWN)
        return {"movies": len(movies), "shows": len(shows), "episodes": sum(len(e) for _, e, _ in shows)}


def differences(one, other) -> list[str]:
    """What two ``MediaLibrary``s say differently about any title, as lines to read."""
    out = []
    for library in (one, other):
        library.refresh(force=True)
        if library.error:
            out.append(library.error)
    for kind in ("movies", "series", "episodes"):
        a, b = getattr(one, kind), getattr(other, kind)
        out += [f"{i} ({a[i]['title']}) is missing" for i in a if i not in b]
        out += [f"{i} ({b[i]['title']}) is new" for i in b if i not in a]
        for i in sorted(set(a) & set(b)):
            out += [f"{i} ({a[i]['title']}): {k} is {b[i].get(k)!r}, was {a[i].get(k)!r}"
                    for k in sorted(set(a[i]) | set(b[i])) if a[i].get(k) != b[i].get(k)]
    return out
