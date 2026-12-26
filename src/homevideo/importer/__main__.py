"""Import movies and TV, on the machine that has the site's list of them::

    python -m homevideo.importer run --config site.json --clamav DIR [--library DIR]
            [--quiet 22:30-08:00 [--quiet-from 2026-03-10]] [--keep-original-audio] [--once]
        put what people send with the site's Uploads page or into the drop folder in the
        library, one after the other, for as long as it runs (one at a time per uploads folder)

    python -m homevideo.importer soundtracks --config site.json "Title (Year)" [NAME ...]
        sort and name the soundtracks of a movie in the library; NAMEs are for its commentaries,
        in their order. Not once it has light versions: those belong to the exact file

    python -m homevideo.importer subtitles --config site.json "Title (Year)" [--look] [--was NAME ...]
        put the picture subtitles that were kept of a movie in as text (--look: only say which);
        NAME: what a track was called before, when it gets another name now

The config is the site's (serve --config): media-list, movies-root, tmdb-key,
uploads-root and downloads-root are read from it. --library is for a site that sees the movies' folder read only: the same
folder where it can be written.
"""

from __future__ import annotations

import argparse
import fcntl
import shutil
import sys
from pathlib import Path

from ..site.__main__ import ConfigError, config_args
from ..site.medialist import MediaList
from ..site.streams import FOLDER, Streams
from ..site.titlelookup import Lookup
from . import importer
from .checks import ClamAV, Quiet, log

FROM_SITE = ("media-list", "movies-root", "tmdb-key", "uploads-root", "downloads-root")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m homevideo.importer", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run", help="put what people send in the library")
    run.add_argument("--clamav", type=Path, metavar="DIR", required=True,
                     help="where ClamAV's virus definitions are kept (fetched when they are old)")
    run.add_argument("--quiet", metavar="HOURS", help="when to leave the disks alone, e.g. 22:30-08:00")
    run.add_argument("--quiet-from", metavar="DATE", help="work through the nights before this day")
    run.add_argument("--keep-original-audio", action="store_true",
                     help="keep DTS and TrueHD soundtracks, behind the copy that Apple's players can play")
    run.add_argument("--once", action="store_true", help="do what is there, whatever the hour, and end")
    st = sub.add_parser("soundtracks", help="sort and name the soundtracks of a movie in the library")
    st.add_argument("title", metavar="TITLE", help='such as "Casablanca (1942)"')
    st.add_argument("names", metavar="NAME", nargs="*")
    su = sub.add_parser("subtitles", help="put a movie's picture subtitles in as text")
    su.add_argument("title", metavar="TITLE", help='such as "Casablanca (1942)"')
    su.add_argument("--look", action="store_true", help="only say what would go in")
    su.add_argument("--was", action="append", default=[], metavar="NAME")
    for each in (run, st, su):
        each.add_argument("--config", type=Path, required=True, metavar="FILE", help="the site's config file")
        each.add_argument("--library", type=Path, metavar="DIR",
                          help="movies-root where it can be written, if the site's can't")
    args = p.parse_args(argv)

    site = argparse.ArgumentParser(allow_abbrev=False)
    for name in FROM_SITE:
        site.add_argument(f"--{name}", type=Path)
    try:
        site = site.parse_known_args(config_args(args.config))[0]
    except ConfigError as exc:
        p.error(str(exc))
    if not (site.media_list and site.movies_root and site.uploads_root):
        p.error("the config needs media-list, movies-root and uploads-root")
    for tool in ("ffmpeg", "ffprobe", "file", *(("clamscan", "freshclam") if args.command == "run" else ())):
        if not shutil.which(tool):
            p.error(f"{tool} isn't installed (or not in PATH)")
    key = site.tmdb_key.read_text().strip() if site.tmdb_key else ""
    media = MediaList(site.media_list, args.library or site.movies_root, Lookup(key))
    if args.command == "run":
        quiet = Quiet.read(args.quiet, args.quiet_from) if args.quiet and not args.once else None
        importer.set_up(site.uploads_root, media, ClamAV(args.clamav), quiet, args.keep_original_audio)
        with open(f"{site.media_list}.importer", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                print("another importer is running", file=sys.stderr)
                return 1
            log(f"started, looking at {site.uploads_root}")
            importer.run(args.once)
        return 0
    light = Streams(site.downloads_root / FOLDER) if site.downloads_root else None
    importer.set_up(site.uploads_root, media, keep_original_audio=True, light=light)
    try:
        if args.command == "soundtracks":
            importer.sort_soundtracks(args.title, args.names)
        else:
            importer.add_subtitles(args.title, args.look, args.was)
    except (ValueError, RuntimeError) as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
