"""``python -m homevideo.site``: serve the family video site, manage logins.

    python -m homevideo.site serve OUT --db site.db [--media-root DIR]
        [--host 0.0.0.0] [--port 8790] [--exclude-tape '#1'] [--aliases FILE] [--secure-cookies]
        [--places places.tsv] [--faces faces.db [--faces-root DIR]] [--questions FILE]
        [--photos-root DIR ... [--photo-cache DIR] [--immich-thumbs DIR] [--photo-classes FILE]
         [--versions-root DIR]]
        [--titles FILE] [--map-tiles URL|off [--map-credit HTML]]
    python -m homevideo.site export-answers --db site.db [-o answers.json]
    python -m homevideo.site fetch-places -o places.tsv
        (one-time download of world towns from GeoNames, for "Where was it?" suggestions)
    python -m homevideo.site user --db site.db USERNAME "Display Name"
        (password read from stdin, one line; never from the command line)
    python -m homevideo.site users --db site.db
    python -m homevideo.site invite --db site.db USERNAME --url https://example.org
        (prints a one-time welcome link; the person chooses their own password)
    python -m homevideo.site admin --db site.db USERNAME [--off]
    python -m homevideo.site export-edits --db site.db [--faces faces.db] [-o edits.json]
        (--faces: People by the names people go by today, see link-people)
    python -m homevideo.site link-people --db site.db --faces faces.db --record FILE [--apply]
        (say who each name already on the videos' and documents' People and on the
        photo share list is, by person id; a dry run unless --apply; --undo RECORD
        takes a run back)
    python -m homevideo.site export-visibility --db site.db [-o private-scenes.json]
    python -m homevideo.site import-items --db site.db --dir FOLDER --person NAME [--dry-run]
    python -m homevideo.site import-articles --db site.db --dir FOLDER [--dry-run]
    python -m homevideo.site export-clip-moves --db site.db [-o moves.json]
        (clips waiting to move to the neighbouring video, and videos to start or end
        somewhere else or be split, for homevideo move-clips)
    python -m homevideo.site prebuild-photos --faces faces.db --photos-root DIR ...
        --photo-cache DIR [--jobs 2] [--window 08:00-21:00] [--min-free-gb 15] [--limit N]
        [--thumbs-only] [--clips [--versions-root DIR]]
        (the site's own large picture + thumbnail of every photo, so serve needs no
        --immich-thumbs; resumable, daytime only with --window. --clips: instead, the
        copies of every phone video for playing, made, moved into the versions folder
        and written down in faces.db as that video's versions; a copy of an HDR video
        left in HDR colours by an ffmpeg that could do no better is made again)
    python -m homevideo.site make-streams --config site.json [ITEM ...] [--window 09:00-19:00]
        (light versions of movies for phones, browsers and TVs elsewhere, into the
        downloads folder of the site's config: every movie without one, newest first,
        one at a time, or just the items named, like m12; resumable, safe while the
        site runs; starts none outside --window)
    python -m homevideo.site name-soundtracks --config site.json ITEM NAME ...
        (what a player calls the soundtracks of that movie's light versions, in their
        order; without names, lists them)
    python -m homevideo.site photo-places --db site.db --faces faces.db --photos-root DIR ...
        --places places.tsv [--window 08:00-21:00] [--limit N] [--again]
        (where each photo was taken, read once from its file, for the Area filter)
    python -m homevideo.site import-words --db site.db FILE ... [--dry-run]
        (what was said in videos and what photos show, for the search: homevideo.site.words)
    python -m homevideo.site gather --config site.json [--speech DIR] [--looking DIR]
        [--only READER ...]
        (what every tool found in the videos, photos and documents, brought into one
        record, understanding.db beside site.db: homevideo.site.understanding; safe
        while the site runs, writes only what changed)
    python -m homevideo.site move-paths --move OLD=NEW ... [--faces faces.db] [--db site.db]
        [--photo-cache DIR] [--json FILE ...] [--dry-run]
        (after folders moved, with the site stopped: the stored full paths under OLD
        become NEW and cached pictures and copies take the names the new paths give
        them; the same command with each pair turned round puts it back)
    python -m homevideo.site backup --db site.db [--faces faces.db] [--file FILE ...]
        --dest FOLDER [--keep-days 14] [--keep-months 12]
        (dated, checked copies of the databases in FOLDER, which must exist: a NAS share;
        safe while the site runs; understanding.db beside site.db goes along)
"""

from __future__ import annotations

import argparse
import getpass
import json
import sqlite3
import sys
import threading
import time
from pathlib import Path

from .library import Library
from .places import Places, fetch
from .server import App, serve
from .store import Store
from .understanding import VERSIONS, beside


class ConfigError(ValueError):
    pass


def edits_for_pipeline(store: Store, faces_db: Path | None = None) -> dict:
    """`export-edits`: every video's current edits, People as plain names. A list
    that says who its names are (person ids, `Store.current_edits`) reads by the
    names those people go by today when the faces database is given, and as it
    was written without it (said once on stderr: a rename since is then missed)."""
    from .app.names import names_now, read_people
    now = None
    if faces_db is not None:
        from ..faces.store import FaceStore
        now = read_people(FaceStore(faces_db, read_only=True))["now"]
    out, by_id = {}, 0
    for sid, fields in store.current_edits().items():
        ids = fields.get("people_ids")
        fields = {k: v for k, v in fields.items() if k != "people_ids"}
        if ids and fields.get("people"):
            by_id += 1
            if now is not None:
                fields["people"] = names_now(fields["people"], ids, now)
        out[sid] = fields
    if by_id and now is None:
        print(f"{by_id} People lists say who their names are; pass --faces so that people "
              "renamed since are exported under their names of today", file=sys.stderr)
    return out


def link_people(store: Store, args, parser) -> int:
    """`link-people`: see `Store.link_people`."""
    if args.undo:
        try:
            record = json.loads(args.undo.read_text())
        except (OSError, ValueError) as exc:
            print(f"cannot read {args.undo}: {exc}", file=sys.stderr)
            return 1
        if record.get("db") != str(args.db.resolve()) or not record.get("applied"):
            print("that record is not of a run that wrote to this database", file=sys.stderr)
            return 1
        if record.get("undone_at"):
            print("that run was already taken back", file=sys.stderr)
            return 1
        done = store.unlink_people(record)
        record["undone_at"] = time.time()
        try:
            args.undo.write_text(json.dumps(record, indent=1) + "\n")
        except OSError as exc:
            # (Taken back all the same; asked again, it finds nothing left to take back.)
            print(f"could not note in {args.undo} that the run was taken back: {exc}",
                  file=sys.stderr)
        print(f"taken back: {done['lists']} names on videos' People lists, {done['items']} names "
              f"on documents, {done['share']} names on the photo share list and "
              f"{done['marks']} face-given marks are typed text again")
        return 0
    if args.faces is None:
        parser.error("link-people needs --faces")
    if args.apply and args.record is None:
        parser.error("--apply needs --record FILE (what the run did, for --undo)")
    if args.record is not None and args.record.exists():
        parser.error(f"{args.record} is there already: a record belongs to one run")
    from ..faces.store import FaceStore
    from .app.names import read_people
    ids = read_people(FaceStore(args.faces, read_only=True))["ids"]

    def keep(report: dict) -> None:
        """Put the run on file: before it writes, so there is no run without the
        record that takes it back (a new file: a record belongs to one run)."""
        report.update(db=str(args.db.resolve()), faces=str(args.faces.resolve()),
                      applied=bool(args.apply), at=time.time())
        with open(args.record, "x") as out:
            out.write(json.dumps(report, indent=1) + "\n")
    try:
        report = store.link_people(ids, apply=args.apply, record=keep)
        if args.record is not None and not args.apply:
            keep(report)
    except OSError as exc:
        print(f"cannot write the record {args.record}: {exc}; nothing was changed",
              file=sys.stderr)
        return 1
    lists = len({edit for edit, _, _ in report["lists"]})
    people = {row[-1] for kind in ("lists", "marks", "items", "share") for row in report[kind]}
    print(f"{'linked' if args.apply else 'would link'}: {len(report['lists'])} names on "
          f"{lists} People lists (the lists of today and the ones before them), "
          f"{len(report['items'])} names on documents, "
          f"{len(report['share'])} names on the photo share list and "
          f"{len(report['marks'])} face-given marks, to {len(people)} "
          f"people; {report['already']} names said who they are already")
    typed = sorted(report["typed"].items(), key=lambda kv: (-kv[1], kv[0]))
    if typed:
        print(f"left as typed text ({len(typed)} names nobody in the faces database has):")
        for name, count in typed:
            print(f"  {name}: {count}")
    if not args.apply:
        print("nothing was changed (a dry run: add --apply)")
    return 0


def own_list(args):
    """The site's own list of movies and TV (``--media-list``)."""
    from .medialist import MediaList
    from .titlelookup import Lookup
    if not args.movies_root:
        raise SystemExit("error: --media-list needs --movies-root")
    return MediaList(args.media_list, args.movies_root,
                     Lookup(args.tmdb_key.read_text() if args.tmdb_key else ""))


def fill_media_list(serve_args, args) -> int:
    from .media import MediaLibrary
    from .medialist import ListError, differences
    if not (serve_args.radarr or serve_args.sonarr):
        print("the config needs radarr or sonarr, to copy from", file=sys.stderr)
        return 2
    serve_args.media_list, serve_args.movies_root = args.media_list, args.movies_root
    own = own_list(serve_args)
    serve_args.media_list = None
    theirs = media_library(serve_args)
    try:
        counts = own.copy_from(theirs)
    except (ListError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(", ".join(f"{n} {what}" for what, n in counts.items()))
    found = differences(theirs, MediaLibrary(None, None, {}, own=own))
    print("\n".join(found) if found else "both lists say the same about every title")
    return 1 if found else 0


def refresh_media_list(serve_args, args) -> int:
    if not serve_args.media_list:
        print("the config needs media-list", file=sys.stderr)
        return 2
    report = own_list(serve_args).refresh()
    print(f"{report['looked_up']} titles looked up again")
    for path in report["gone"]:
        print(f"no longer there: {path}")
    for line in report["failed"]:
        print(line, file=sys.stderr)
    return 1 if report["failed"] else 0


def media_library(args):
    """The movies and TV of ``serve``'s options, with their streams."""
    from .media import Arr, MediaLibrary
    key = lambda f: f.read_text().strip() if f else ""
    paths = dict(m.split("=", 1) for m in args.media_path)
    media = MediaLibrary(Arr(args.radarr, key(args.radarr_key)) if args.radarr else None,
                         Arr(args.sonarr, key(args.sonarr_key)) if args.sonarr else None,
                         {k: Path(v) for k, v in paths.items()}, args.art_cache,
                         own=own_list(args) if args.media_list else None)
    if args.downloads_root:
        from .streams import FOLDER, Streams
        media.streams = Streams(args.downloads_root / FOLDER)
    return media


def streams_library(serve_args):
    """The movies with their streams folder, or the exit code when that can't be."""
    if not (serve_args.media_list or serve_args.radarr or serve_args.sonarr) or not serve_args.downloads_root:
        print("the config needs media-list (or radarr or sonarr), and downloads-root", file=sys.stderr)
        return 2
    if not serve_args.downloads_root.is_dir():
        print(f"{serve_args.downloads_root} can't be reached (is the NAS mounted?)", file=sys.stderr)
        return 1
    return media_library(serve_args)


def name_soundtracks(serve_args, args) -> int:
    from .streams import StreamError
    media = streams_library(serve_args)
    if isinstance(media, int):
        return media
    media.refresh(force=True)
    item = media.item(args.item)
    found = media.streams.describe(item) if item else None
    if not found:
        print(f"error: {args.item} has no light versions", file=sys.stderr)
        return 1
    try:
        if args.names:
            media.streams.name_soundtracks(item, args.names)
    except (StreamError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    for n, track in enumerate(media.streams.describe(item)[1]["audio"], 1):
        print(f"{n}. {track['name']} ({track['language'] or 'no language'})"
              + (", the main one" if track["default"] else ""))
    return 0


def make_streams(serve_args, args) -> int:
    from .streams import StreamError, make_all
    media = streams_library(serve_args)
    if isinstance(media, int):
        return media
    try:
        counts = make_all(media, media.streams, args.items, args.window,
                          say=lambda line: print(line, flush=True))
    except (StreamError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if media.error:
        print(media.error, file=sys.stderr)
    print("made {made}, already there {ready}, failed {failed}, left for later {left}".format(**counts))
    return 1 if counts["failed"] or media.error else 0


def gather_understanding(serve_args, args) -> int:
    from .understanding import gather
    for folder in (args.speech, args.looking):
        if folder and not folder.is_dir():
            print(f"error: {folder} is not there", file=sys.stderr)
            return 2
    try:
        counts = gather(serve_args, speech=args.speech, looking=args.looking, only=args.only)
    except (OSError, ValueError, sqlite3.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(", ".join(f"{what}: {n:,}" for what, n in counts.items()))
    return 0


def config_args(path: Path) -> list[str]:
    """A serve config file as the command-line words it stands for.

    The file is JSON, one key per ``serve`` option with dashes or underscores
    ({"out_root": "...", "db": "...", "faces": "...", "photos-root": ["...", "..."],
    "secure-cookies": true}): a list repeats the option, true sets a switch, false
    or null leaves it out. ``~`` in a value is the home folder. Options given on
    the command line as well win (for a repeatable one, they are added)."""
    try:
        data = json.loads(Path(path).expanduser().read_text())
    except (OSError, ValueError) as exc:
        raise ConfigError(f"can't read the config file {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: the config file must be one JSON object")
    home = lambda v: str(Path(v).expanduser()) if isinstance(v, str) and v.startswith("~") else str(v)
    words: list[str] = []
    for key, value in data.items():
        name = str(key).replace("_", "-")
        if name in ("out-root", "config") or value is None or value is False:
            continue
        if value is True:
            words.append(f"--{name}")
            continue
        for one in value if isinstance(value, list) else [value]:
            if isinstance(one, (dict, list)) or isinstance(one, bool):
                raise ConfigError(f"{path}: {key} must be text, a number or a list of them")
            words += [f"--{name}", home(one)]
    out = data.get("out_root", data.get("out-root"))
    return ([home(out)] if out else []) + words


def with_config(argv: list[str]) -> list[str]:
    """``serve --config FILE ...``: the file's options first, so the command line's
    own come later and win."""
    if not argv or argv[0] != "serve":
        return argv
    rest = argv[1:]
    for i, word in enumerate(rest):
        if word == "--config" and i + 1 < len(rest):
            path, rest = rest[i + 1], rest[:i] + rest[i + 2:]
            break
        if word.startswith("--config="):
            path, rest = word.split("=", 1)[1], rest[:i] + rest[i + 1:]
            break
    else:
        return argv
    from_file = config_args(Path(path))
    # A folder named on the command line replaces the file's (one positional).
    if from_file and not from_file[0].startswith("--") and _has_positional(rest):
        from_file = from_file[1:]
    return ["serve"] + from_file + rest


def _has_positional(words: list[str]) -> bool:
    """Whether serve's words name the output folder themselves."""
    switches = {"--secure-cookies", "--family-backed-up"}
    i = 0
    while i < len(words):
        word = words[i]
        if not word.startswith("--"):
            return True
        i += 1 if word in switches or "=" in word else 2
    return False


def main(argv: list[str] | None = None) -> int:
    try:
        argv = with_config(list(sys.argv[1:] if argv is None else argv))
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    p = argparse.ArgumentParser(prog="python -m homevideo.site")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("serve", help="run the web app")
    s.add_argument("out_root", type=Path, help="pipeline output root (OUT/<tape>/clips.json)")
    s.add_argument("--config", type=Path, metavar="FILE",
                   help="JSON file of these options ({\"out_root\": ..., \"db\": ..., "
                        "\"photos-root\": [...]}), so a long command line lives in one "
                        "file; options given here as well win")
    s.add_argument("--db", type=Path, required=True)
    s.add_argument("--media-root", type=Path,
                   help="folder holding <tape>/<scene file>; default: each manifest's scenes_dir")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8790)
    s.add_argument("--exclude-tape", action="append", default=[])
    s.add_argument("--aliases", type=Path,
                   help='JSON {"Fee": "Phoebe Ellsworth"}: other names the search knows')
    s.add_argument("--secure-cookies", action="store_true",
                   help="mark the session cookie Secure (serving over https)")
    s.add_argument("--public-url",
                   help="address the family uses (https://...), for welcome links")

    s.add_argument("--places", type=Path,
                   help="town list from fetch-places, for typo-proof place suggestions")
    s.add_argument("--faces", type=Path,
                   help="faces database (homevideo.faces): tap a face on a still to name it")
    s.add_argument("--faces-root", type=Path,
                   help="where the faces database finds OUT (default: the OUT given here)")
    s.add_argument("--questions", type=Path,
                   help="family questions (JSON) shown first in Help label")
    s.add_argument("--media-list", type=Path, metavar="FILE",
                   help="the site's own list of movies and TV (made when it isn't there): turns on "
                        "movies and TV without Radarr and Sonarr (needs --movies-root)")
    s.add_argument("--movies-root", type=Path, metavar="DIR",
                   help="folder with Movies and TV in it, for --media-list")
    s.add_argument("--tmdb-key", type=Path, metavar="FILE",
                   help="file holding a key of TMDB, for --media-list to look movies up")
    s.add_argument("--radarr", metavar="URL", help="Radarr, for movies (e.g. http://127.0.0.1:7878)")
    s.add_argument("--radarr-key", type=Path, metavar="FILE", help="file holding Radarr's API key")
    s.add_argument("--sonarr", metavar="URL", help="Sonarr, for TV")
    s.add_argument("--sonarr-key", type=Path, metavar="FILE", help="file holding Sonarr's API key")
    s.add_argument("--media-path", action="append", default=[], metavar="ARR=LOCAL",
                   help="where a folder Radarr/Sonarr name is mounted here, e.g. /media=/Volumes/media")
    s.add_argument("--media-logins", help="comma-separated logins that may watch movies and TV, until an admin "
                   "says so for a login on the Manage page (default: all)")
    s.add_argument("--art-cache", type=Path, help="folder to keep posters in")
    s.add_argument("--downloads-root", type=Path, metavar="DIR",
                   help="where phone copies of big movies and episodes are kept for offline "
                        "viewing (made on request); without it phones only get files small "
                        "enough to keep as they are")
    s.add_argument("--uploads-root", type=Path, metavar="DIR",
                   help="folder shared with the program that imports movies and TV: turns on "
                        "Uploads for admins (needs --media-list, --radarr or --sonarr)")
    s.add_argument("--photos-root", type=Path, action="append", default=[], metavar="DIR",
                   help="folder of photo originals the faces database knows (repeatable); "
                        "turns on Photos (needs --faces). A photo with no rule is for admins only")
    s.add_argument("--photo-cache", type=Path, metavar="DIR",
                   help="where photo JPEGs are kept once made (default: photo-cache beside --db)")
    s.add_argument("--versions-root", type=Path, metavar="DIR",
                   help="where the playback copies of phone videos are kept, e.g. a folder on "
                        "the NAS outside the photo folders (default: in --photo-cache)")
    s.add_argument("--items-root", type=Path, action="append", default=[], metavar="DIR",
                   help="folder holding documents (and later other family items) imported "
                        "with import-items; files are only served from these (repeatable)")
    s.add_argument("--family-root", type=Path, metavar="DIR",
                   help="folder where what the family adds from the website is kept, one folder "
                        "in it per login (needs --faces); turns on Add for every login that "
                        "may edit. Must exist: it is never made here")
    s.add_argument("--family-logins", metavar="LOGIN,...",
                   help="comma-separated logins that Add is on for, to try it before the others "
                        "see it (default: every login that may edit)")
    s.add_argument("--family-backed-up", action="store_true",
                   help="there is a second copy of --family-root somewhere: Add stops "
                        "telling people to keep their own")
    s.add_argument("--icloud-root", type=Path, metavar="DIR",
                   help="folder on this computer (not on shared storage) for the iCloud sign-ins of "
                        "who has their photos copied every day (homevideo.site.icloud). Needs "
                        "--family-root, --icloud-python and --icloud-logins; off without it")
    s.add_argument("--icloud-python", type=Path, metavar="FILE",
                   help="the Python that has icloudpd's library (site/icloud-requirements.txt)")
    s.add_argument("--icloud-logins", metavar="LOGIN,...",
                   help="comma-separated logins that may have it; nobody else sees that it exists. "
                        "The sign-in of one that is taken out is ended and deleted")
    s.add_argument("--icloud-hours", default="9-21", metavar="FROM-TO",
                   help="the hours of the day in which photos are copied (default: %(default)s)")
    s.add_argument("--recipes-root", type=Path, action="append", default=[], metavar="DIR",
                   help="folder of recipe folders (python -m homevideo.recipes); read only. "
                        "A recipe with no rule is for admins only")
    s.add_argument("--immich-thumbs", type=Path, metavar="DIR",
                   help="Immich's thumbs folder: grid thumbnails Immich already made are "
                        "used as they are (much faster than making them)")
    s.add_argument("--photo-classes", type=Path, metavar="FILE",
                   help="classifier output (JSON, media id -> category): for admins the grid "
                        "leaves out repeats, screenshots, documents and other clutter until asked")
    s.add_argument("--titles", type=Path, metavar="FILE",
                   help="suggested titles for videos and photos (JSON, homevideo.site.titles); "
                        "a title typed on the site still wins; read again when it changes")
    s.add_argument("--meaning", metavar="URL",
                   help="Ollama on this computer (http://127.0.0.1:11434): the search also finds "
                        "what means about the same in the descriptions of the videos "
                        "(homevideo.site.meaning). What is typed there goes to that address")
    s.add_argument("--meaning-model", metavar="NAME", help="its embedding model (default: a small Gemma)")
    s.add_argument("--looks", type=Path, metavar="DIR",
                   help="the search also finds photos by what is in the picture: the folder with the half of "
                        "the CLIP model that reads words (homevideo.faces.clip_words); needs --photo-vectors")
    s.add_argument("--photo-vectors", type=Path, metavar="FILE", help="the state file of faces sort-photos")
    s.add_argument("--looks-python", metavar="PYTHON",
                   help="a Python with numpy and onnxruntime for --looks (default: the one this runs in)")
    s.add_argument("--map-tiles", metavar="URL", default=None,
                   help="where the library's map gets its pictures, with {z}/{x}/{y} "
                        "(default: OpenStreetMap's); fetched by the site and kept in "
                        "--photo-cache/map-tiles; 'off': a map with no pictures")
    s.add_argument("--map-credit", metavar="HTML",
                   help="the credit line those map pictures ask for (default: OpenStreetMap's)")
    fp = sub.add_parser("fetch-places", help="download the town list (GeoNames, CC BY 4.0)")
    fp.add_argument("-o", "--output", type=Path, required=True)

    u = sub.add_parser("user", help="add a login or change its password (password on stdin)")
    u.add_argument("--db", type=Path, required=True)
    u.add_argument("username")
    u.add_argument("display_name")
    u.add_argument("--view-only", action="store_true", help="may watch and comment, not edit")
    u.add_argument("--no-password", action="store_true",
                   help="create the login without a password; send a welcome link instead")

    inv = sub.add_parser("invite", help="print a one-time welcome link for a login")
    inv.add_argument("--db", type=Path, required=True)
    inv.add_argument("username")
    inv.add_argument("--url", required=True, help="the site's address, e.g. https://example.org")
    inv.add_argument("--days", type=float, default=14, help="link lifetime (default 14 days)")

    ad = sub.add_parser("admin", help="let a login manage the others (or --off to stop)")
    ad.add_argument("--db", type=Path, required=True)
    ad.add_argument("username")
    ad.add_argument("--off", action="store_true")

    ls = sub.add_parser("users", help="list logins")
    ls.add_argument("--db", type=Path, required=True)

    ex = sub.add_parser("export-edits", help="current edits as JSON, for the pipeline")
    ex.add_argument("--db", type=Path, required=True)
    ex.add_argument("--faces", type=Path,
                    help="the faces database: People lists that say who their names are "
                         "are exported under the names those people go by today")
    ex.add_argument("-o", "--output", type=Path)

    lp = sub.add_parser("link-people",
                        help="say who the names already on the videos' People lists are "
                             "(person ids from the faces database); a dry run unless --apply")
    lp.add_argument("--db", type=Path, required=True)
    lp.add_argument("--faces", type=Path, help="the faces database (not needed for --undo)")
    lp.add_argument("--record", type=Path,
                    help="where to write what the run did (needed with --apply), for --undo")
    lp.add_argument("--apply", action="store_true", help="write (without it nothing changes)")
    lp.add_argument("--undo", type=Path, metavar="RECORD",
                    help="take back the run this record is of")

    ev = sub.add_parser("export-visibility",
                        help="scene ids not shared with every login (JSON list)")
    ev.add_argument("--db", type=Path, required=True)
    ev.add_argument("-o", "--output", type=Path)

    ea = sub.add_parser("export-answers",
                        help="answers to the family questions, every one with who and when")
    ea.add_argument("--db", type=Path, required=True)
    ea.add_argument("-o", "--output", type=Path)

    ii = sub.add_parser("import-items",
                        help="add every document under a folder as an item (originals stay "
                             "where they are; a file already imported is skipped)")
    ii.add_argument("--db", type=Path, required=True)
    ii.add_argument("--dir", type=Path, required=True,
                    help="the folder (it must sit under a serve --items-root)")
    ii.add_argument("--kind", default="document", choices=["document"])
    ii.add_argument("--person", action="append", default=[],
                    help="a person the items are about, as the site names them (repeatable)")
    ii.add_argument("--source", default="", help="where they came from (folders are added)")
    ii.add_argument("--user", default="import", help="who is recorded as adding them")
    ii.add_argument("--dry-run", action="store_true")

    ia = sub.add_parser("import-articles",
                        help="add the newspaper articles in a folder, each to read on its own "
                             "(homevideo.site.articles)")
    ia.add_argument("--db", type=Path, required=True)
    ia.add_argument("--dir", type=Path, required=True,
                    help="the folder with articles.json (it must sit under a serve --items-root)")
    ia.add_argument("--user", default="import", help="who is recorded as adding them")
    ia.add_argument("--dry-run", action="store_true")

    iw = sub.add_parser("import-words",
                        help="keep what was said in videos and what photos show, for the search")
    iw.add_argument("--db", type=Path, required=True)
    iw.add_argument("files", type=Path, nargs="+", metavar="FILE",
                    help="words files (see homevideo.site.words)")
    iw.add_argument("--dry-run", action="store_true")

    ids = sub.add_parser("import-discs",
                         help="put a list of discs on the Discs and requests page (homevideo.site.discs)")
    ids.add_argument("--db", type=Path, required=True)
    ids.add_argument("file", type=Path, help="the list (JSON), its pictures beside it")
    ids.add_argument("--user", default="import", help="who is recorded as adding them")
    ids.add_argument("--dry-run", action="store_true")

    em = sub.add_parser("export-clip-moves",
                        help="clips to move and videos to cut otherwise (homevideo move-clips)")
    em.add_argument("--db", type=Path, required=True)
    em.add_argument("-o", "--output", type=Path)

    pb = sub.add_parser("prebuild-photos",
                        help="make the site's own picture of every photo ahead of time")
    pb.add_argument("--faces", type=Path, required=True)
    pb.add_argument("--photos-root", type=Path, action="append", required=True, metavar="DIR")
    pb.add_argument("--photo-cache", type=Path, required=True, metavar="DIR")
    pb.add_argument("--versions-root", type=Path, metavar="DIR",
                    help="with --clips: keep the copies here (as serve --versions-root); ones "
                         "made earlier in --photo-cache are moved over")
    pb.add_argument("--jobs", type=int, default=2)
    pb.add_argument("--window", metavar="HH:MM-HH:MM",
                    help="start no new photo outside these local hours (the NAS stays quiet)")
    pb.add_argument("--min-free-gb", type=float, default=15.0)
    pb.add_argument("--limit", type=int)
    pb.add_argument("--thumbs-only", action="store_true",
                    help="only thumbnails (~40 KB each); large pictures are made when opened")
    pb.add_argument("--clips", action="store_true",
                    help="instead of pictures: the playback copy of every phone or camera video")

    ms = sub.add_parser("make-streams",
                        help="make the light versions of movies and episodes that players stream")
    ms.add_argument("items", nargs="*", metavar="ITEM",
                    help="just these, like m12 or e34 (default: every movie, episode and extra without one)")
    ms.add_argument("--config", type=Path, required=True, metavar="FILE",
                    help="the site's config file (serve --config)")
    ms.add_argument("--window", help="local hours it may start one in, e.g. 09:00-19:00")
    ns = sub.add_parser("name-soundtracks",
                        help="name the soundtracks of a movie's light versions")
    ns.add_argument("item", metavar="ITEM", help="like m12")
    ns.add_argument("names", nargs="*", metavar="NAME",
                    help="one for each, in their order (default: list them)")
    ns.add_argument("--config", type=Path, required=True, metavar="FILE",
                    help="the site's config file (serve --config)")
    fl = sub.add_parser("fill-media-list",
                        help="copy Radarr's and Sonarr's titles, with their numbers, into the site's own "
                             "list, and compare the two")
    fl.add_argument("--config", type=Path, required=True, metavar="FILE",
                    help="the site's config file, with radarr and sonarr in it")
    fl.add_argument("--media-list", type=Path, required=True, metavar="FILE", help="the list to fill")
    fl.add_argument("--movies-root", type=Path, required=True, metavar="DIR",
                    help="folder with Movies and TV in it")
    rl = sub.add_parser("refresh-media-list",
                        help="look every title on the site's own list up again: new episodes, better "
                             "descriptions, videos that are gone")
    rl.add_argument("--config", type=Path, required=True, metavar="FILE",
                    help="the site's config file (serve --config)")
    ga = sub.add_parser("gather",
                        help="bring what every tool found into one record, understanding.db")
    ga.add_argument("--config", type=Path, required=True, metavar="FILE",
                    help="the site's config file (serve --config)")
    ga.add_argument("--speech", type=Path, metavar="DIR", help="homevideo.transcribe's work folder")
    ga.add_argument("--looking", type=Path, metavar="DIR", help="homevideo.describe's work folder")
    ga.add_argument("--only", action="append", default=[], choices=list(VERSIONS),
                    help="just this one (sheets and dates come together); repeatable")
    pp = sub.add_parser("photo-places",
                        help="read where each photo was taken from its file, for the Area filter")
    pp.add_argument("--db", type=Path, required=True)
    pp.add_argument("--faces", type=Path, required=True)
    pp.add_argument("--photos-root", type=Path, action="append", required=True, metavar="DIR")
    pp.add_argument("--places", type=Path, required=True, help="the town list (fetch-places)")
    pp.add_argument("--window", metavar="HH:MM-HH:MM",
                    help="read no photo outside these local hours (the NAS stays quiet)")
    pp.add_argument("--limit", type=int)
    pp.add_argument("--again", action="store_true",
                    help="read no files: work out the towns of the kept GPS points afresh")

    bk = sub.add_parser("backup",
                        help="dated, checked copies of the databases in another folder")
    bk.add_argument("--db", type=Path, required=True)
    bk.add_argument("--faces", type=Path, help="the faces database, copied the same way")
    bk.add_argument("--media-list", type=Path, help="the site's own list of movies and TV, copied the same way")
    bk.add_argument("--file", type=Path, action="append", default=[],
                    help="a plain file to copy along (aliases, questions); repeatable")
    bk.add_argument("--dest", type=Path, required=True,
                    help="folder for the copies; it must already exist")
    bk.add_argument("--keep-days", type=int, default=14, help="newest runs to keep")
    bk.add_argument("--keep-months", type=int, default=12,
                    help="months to keep one run of (each month's first)")

    mv = sub.add_parser("move-paths",
                        help="after moving folders: rewrite stored paths, rename cached files")
    mv.add_argument("--move", action="append", required=True, metavar="OLD=NEW",
                    help="a folder's old and new full path; repeatable")
    mv.add_argument("--faces", type=Path, help="faces.db (media and media_version paths)")
    mv.add_argument("--db", type=Path, help="site.db (document file paths)")
    mv.add_argument("--photo-cache", type=Path, metavar="DIR",
                    help="the site's cache, whose files are named after the paths")
    mv.add_argument("--json", type=Path, action="append", default=[], metavar="FILE",
                    help="a JSON file whose path strings move too (clips.json); repeatable")
    mv.add_argument("--dry-run", action="store_true", help="count only, change nothing")

    dm = sub.add_parser("demo", help="a made-up family library to try the site on")
    dm.add_argument("folder", type=Path, help="where to build it (made once, then reused)")
    dm.add_argument("--host", default="127.0.0.1")
    dm.add_argument("--port", type=int, default=8811)
    dm.add_argument("--build-only", action="store_true", help="make the library and stop")

    args = p.parse_args(argv)
    on_config = {"make-streams": make_streams, "name-soundtracks": name_soundtracks,
                 "gather": gather_understanding, "fill-media-list": fill_media_list,
                 "refresh-media-list": refresh_media_list}
    if args.command in on_config:
        run = on_config[args.command]
        try:
            return run(p.parse_args(with_config(["serve", "--config", str(args.config)])), args)
        except ConfigError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    if args.command == "demo":
        from . import demo
        try:
            root = demo.build(args.folder)
        except demo.DemoError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if args.build_only:
            print(f"demo library ready in {root}")
            return 0
        names = ", ".join(f"{login} ({'admin' if admin else 'editor' if edit else 'view only'})"
                          for login, _, edit, admin in demo.LOGINS)
        print(f"Family site demo on http://{args.host}:{args.port}/\n"
              f"logins: {names}; password for all: {demo.PASSWORD}", flush=True)
        serve(demo.demo_app(root), args.host, args.port)
        return 0
    if args.command == "backup":
        from .backup import BackupError, backup
        try:
            record = beside(args.db)
            report = backup([args.db] + ([args.faces] if args.faces else [])
                            + ([args.media_list] if args.media_list else [])
                            + ([record] if record.is_file() else []), args.dest,
                            files=args.file, keep_days=args.keep_days,
                            keep_months=args.keep_months)
        except (BackupError, OSError, sqlite3.Error) as exc:
            print(f"backup failed: {exc}", file=sys.stderr)
            return 1
        for copy in report["copies"]:
            print(f"copied {copy['file']} ({copy['bytes']:,} bytes)")
        for name in report["removed"]:
            print(f"removed old copy {name}")
        return 0
    if args.command == "prebuild-photos":
        from ..faces.store import FaceStore
        from .photos import Photos, parse_window
        window = args.window
        if window:
            try:
                parse_window(window)
            except ValueError:
                p.error("--window looks like 08:00-21:00")
        photos = Photos(FaceStore(args.faces), args.photos_root, args.photo_cache,
                        versions_root=args.versions_root)
        if args.clips:
            counts = photos.prebuild_clips(window=window, min_free=args.min_free_gb * 1e9,
                                           limit=args.limit, log=lambda m: print(m, flush=True))
            done = counts["made"] + counts["moved"] + counts["recorded"] + counts["remade"]
            return 0 if not counts["failed"] or done else 1
        counts = photos.prebuild(jobs=args.jobs, window=window, min_free=args.min_free_gb * 1e9,
                                 limit=args.limit, log=lambda m: print(m, flush=True),
                                 sizes=("thumb",) if args.thumbs_only else ("large", "thumb"))
        return 0 if not counts["failed"] or counts["made"] else 1
    if args.command == "photo-places":
        import tempfile

        from ..faces.store import FaceStore
        from .photos import Photos, parse_window, read_places
        if args.window:
            try:
                parse_window(args.window)
            except ValueError:
                p.error("--window looks like 08:00-21:00")
        # (No picture is made, so the cache folder is never written.)
        photos = Photos(FaceStore(args.faces, read_only=True), args.photos_root,
                        Path(tempfile.gettempdir()))
        counts = read_places(photos, Store(args.db), Places(args.places), window=args.window,
                             limit=args.limit, again=args.again,
                             log=lambda m: print(m, flush=True))
        return 0 if counts["read"] or not counts["unreachable"] else 1
    if args.command == "move-paths":
        from .move_paths import move_paths, parse_moves
        try:
            moves = parse_moves(args.move)
        except ValueError as exc:
            p.error(str(exc))
        if args.faces is None and args.db is None and not args.json:
            p.error("name at least one of --faces, --db, --json")
        try:
            counts = move_paths(moves, faces_db=args.faces, site_db=args.db,
                                cache_dir=args.photo_cache, json_files=args.json,
                                dry_run=args.dry_run)
        except ValueError as exc:
            print(f"nothing changed: {exc}", file=sys.stderr)
            return 1
        for key, n in counts.items():
            print(f"{key}: {n}")
        print("dry run: nothing changed" if args.dry_run else "done")
        return 0
    if args.command == "fetch-places":
        print(f"{fetch(args.output)} places written to {args.output}")
        return 0
    store = Store(args.db)
    if args.command == "serve":
        library = Library(args.out_root, args.media_root, args.exclude_tape)
        library.refresh()
        aliases = json.loads(args.aliases.read_text()) if args.aliases else {}
        faces = None
        if args.faces:
            from ..faces.store import FaceStore
            faces = FaceStore(args.faces)
        media = None
        if args.media_list or args.radarr or args.sonarr:
            media = media_library(args)
            if args.downloads_root:
                from .downloads import Downloads
                media.downloads = Downloads(args.downloads_root, streams=media.streams)
        uploads = None
        if args.uploads_root:
            if media is None:
                p.error("--uploads-root needs --media-list, --radarr or --sonarr")
            from .uploads import Uploads
            uploads = Uploads(args.uploads_root)
        photos = None
        # (What the family adds is served like any other photo or document.)
        family = [args.family_root.expanduser().resolve()] if args.family_root else []
        if args.photos_root or family:
            if faces is None:
                p.error("--photos-root and --family-root need --faces")
            from .photos import Photos
            photos = Photos(faces, [*args.photos_root, *family],
                            args.photo_cache or args.db.parent / "photo-cache",
                            immich_thumbs=args.immich_thumbs, versions_root=args.versions_root)
            if args.photo_classes:
                from .photos import PhotoClasses
                photos.classes = PhotoClasses(args.photo_classes)
        items = None
        if args.items_root or family:
            from .items import Items
            items = Items(store, [*args.items_root, *family],
                          args.photo_cache or args.db.parent / "photo-cache")
        added = None
        if family:
            from .added import Added
            first = ({n.strip().lower() for n in args.family_logins.split(",") if n.strip()}
                     if args.family_logins else None)
            added = Added(family[0], store, faces, photos, backed_up=args.family_backed_up,
                          logins=first, items=items)
            threading.Thread(target=added.keep_tidy, daemon=True).start()
        icloud = None
        if args.icloud_root:
            if not (added and args.icloud_python) or args.icloud_logins is None:
                p.error("--icloud-root needs --family-root, --icloud-python and --icloud-logins")
            from .icloud import ICloud, hours
            try:
                icloud = ICloud(args.icloud_root, args.icloud_python, added,
                                {n.strip().lower() for n in args.icloud_logins.split(",") if n.strip()},
                                hours(args.icloud_hours))
            except ValueError as exc:
                p.error(str(exc))
            threading.Thread(target=icloud.keep_copying, daemon=True).start()
        recipes = None
        if args.recipes_root:
            from .recipes import Recipes
            recipes = Recipes(args.recipes_root,
                              args.photo_cache or args.db.parent / "photo-cache")
        logins = ({n.strip().lower() for n in args.media_logins.split(",") if n.strip()}
                  if args.media_logins else None)
        titles = None
        if args.titles:
            from .titles import Titles
            titles = Titles(args.titles)
        tiles = None
        if (args.map_tiles or "").lower() != "off":
            from .maptiles import DEFAULT_CREDIT, DEFAULT_TILES, Tiles
            try:
                tiles = Tiles(args.map_tiles or DEFAULT_TILES,
                              (args.photo_cache or args.db.parent / "photo-cache") / "map-tiles",
                              args.map_credit or (DEFAULT_CREDIT if not args.map_tiles else ""))
            except ValueError as exc:
                p.error(str(exc))
        meaning = None
        if args.meaning:
            from .meaning import MODEL, NAME, Meaning
            meaning = Meaning(args.db.parent / NAME, args.meaning, args.meaning_model or MODEL)
        looks = None
        if args.looks:
            if not args.photo_vectors:
                p.error("--looks needs --photo-vectors")
            from .looks import Looks
            looks = Looks(args.looks, args.photo_vectors, args.looks_python)
        serve(App(library, store, secure_cookies=args.secure_cookies, aliases=aliases,
                  public_url=args.public_url, places=Places(args.places),
                  faces=faces, faces_root=args.faces_root, questions=args.questions,
                  media=media, media_logins=logins, photos=photos, items=items,
                  recipes=recipes, titles=titles, tiles=tiles, uploads=uploads,
                  added=added, meaning=meaning, looks=looks, icloud=icloud),
              args.host, args.port)
        return 0
    if args.command == "user" and args.no_password:
        try:
            name = store.add_user(args.username, args.display_name, not args.view_only)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"login {name} added; send a welcome link with `invite`")
        return 0
    if args.command == "invite":
        try:
            token = store.new_invite(args.username.lower(), "command line", args.days)
        except (KeyError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"{args.url.rstrip('/')}/#welcome={token}")
        return 0
    if args.command == "admin":
        try:
            store.update_user(args.username.lower(), is_admin=not args.off)
        except KeyError:
            print(f"error: no login {args.username}", file=sys.stderr)
            return 2
        print(f"{args.username.lower()} is {'no longer ' if args.off else ''}an admin")
        return 0
    if args.command == "user":
        if sys.stdin.isatty():
            password = getpass.getpass("Password: ")
        else:
            password = sys.stdin.readline().rstrip("\n")
        if len(password) < 8:
            print("error: password must be at least 8 characters", file=sys.stderr)
            return 2
        store.set_user(args.username, args.display_name, password, not args.view_only)
        print(f"login {args.username.lower()} saved")
        return 0
    if args.command == "users":
        for user in store.users():
            flags = ["edit" if user["can_edit"] else "view"]
            flags += ["admin"] * bool(user["is_admin"]) + ["off"] * bool(user["disabled"])
            flags += ["no password yet"] * (not user["has_password"])
            print(f"{user['username']}\t{user['display_name']}\t{', '.join(flags)}")
        return 0
    if args.command == "export-answers":
        text = json.dumps(store.answers(history=True), indent=2, sort_keys=True) + "\n"
        if args.output:
            args.output.write_text(text)
        else:
            sys.stdout.write(text)
        return 0
    if args.command == "export-visibility":
        hidden = sorted(item[6:] for item, rule in store.visibility().items()
                        if item.startswith("scene:") and rule["level"] != "family")
        text = json.dumps(hidden, indent=2) + "\n"
        if args.output:
            args.output.write_text(text)
        else:
            sys.stdout.write(text)
        return 0
    if args.command == "import-discs":
        from .discs import import_discs
        try:
            n = import_discs(store, args.file, args.user, args.dry_run)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(f"{n} discs {'to add' if args.dry_run else 'added'}")
        return 0
    if args.command == "import-items":
        from .items import import_dir
        if not args.dir.is_dir():
            p.error(f"{args.dir} is not a folder")
        report = import_dir(store, args.dir, kind=args.kind, people=args.person,
                            username=args.user, source_prefix=args.source,
                            dry_run=args.dry_run)
        for e in report["added"]:
            print(f"{'would add' if args.dry_run else 'added'}: {e['file']}"
                  f"{' (' + e['date'] + ')' if e['date'] else ''}")
        for f in report["skipped"]:
            print(f"already there: {f}")
        for f in report["unsupported"]:
            print(f"left out (not a PDF or picture): {f}")
        print(f"{len(report['added'])} {'to add' if args.dry_run else 'added'}, "
              f"{len(report['skipped'])} already there, {len(report['unsupported'])} left out")
        return 0
    if args.command == "import-articles":
        from .articles import import_articles
        try:
            report = import_articles(store, args.dir, args.user, args.dry_run)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        for how in ("added", "joined", "changed"):
            for title in report[how]:
                print(f"{how}: {title}")
        print(f"{'would have ' if args.dry_run else ''}{len(report['added'])} added, {len(report['joined'])} put with a "
              f"document that was there, {len(report['changed'])} changed, {report['same']} as they were")
        return 0
    if args.command == "import-words":
        from .words import import_words, read_records
        total = {"kept": 0, "rows": 0, "unknown": [], "bad": []}
        for path in args.files:
            try:
                records = read_records(path)
            except (OSError, ValueError) as exc:
                p.error(f"{path}: {exc}")
            report = import_words(store, records, dry_run=args.dry_run)
            for k in total:
                total[k] += report[k]
        for line in total["bad"]:
            print(f"left out: {line}")
        print(f"{total['kept']} items {'to keep' if args.dry_run else 'kept'} "
              f"({total['rows']} moments and descriptions), {len(total['bad'])} left out")
        return 0
    if args.command == "export-clip-moves":
        from .app.recuts import to_make
        moves = [{k: m[k] for k in ("id", "tape", "clip", "from_scene", "to_scene", "username")}
                 for m in store.clip_moves()] + to_make(store)
        text = json.dumps({"moves": moves}, indent=2, sort_keys=True) + "\n"
        if args.output:
            args.output.write_text(text)
        else:
            sys.stdout.write(text)
        return 0
    if args.command == "link-people":
        return link_people(store, args, p)
    if args.command == "export-edits":
        text = json.dumps(edits_for_pipeline(store, args.faces), indent=2, sort_keys=True) + "\n"
        if args.output:
            args.output.write_text(text)
        else:
            sys.stdout.write(text)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
