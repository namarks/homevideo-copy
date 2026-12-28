"""Put what people send with the site's Uploads page, Slipcase or Finder into the library.

The site and this program share the uploads folder and the list of movies and TV
(site/medialist.py), and meet nowhere else; the docstring of site/uploads.py is the contract.
In short: a folder per upload, and where it is says who has it. ready/ is ours to take,
working/ is ours, stopped/ needs a person, added/ is done. Each hand-over is one rename.

A movie or show put into the drop folder with Finder becomes an upload here, once it stops
changing.

One upload at a time:
  check    read every file back and compare it with the sums made as it was sent; look at what
           it is (checks.py: its type, viruses; whether it is readable to its end); which title
  convert  a playable MP4 (appletv.py; video that Apple's players can't play, such as a DVD's,
           becomes H.264), without soundtracks that are exact copies of another
  add      the list takes the file, by TMDB or TVDB number and never by guessing from a name;
           a movie's extras go into its Extras folder (site/extras.py reads them)

Everything done is noted in state.json, so an upload carries on after a restart, or when a
person has answered. What a person sent is only deleted here, never where it came from.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path

from ..site.extras import ROWS, extra_id
from ..site.medialist import MOVIES, TV, ListError, MediaList, safe_name, title_and_year
from ..site.streams import Streams
from . import appletv, reading, soundtracks
from .checks import CHUNK, MIME_OK, PARTIAL_MARKERS, VIDEO_EXT, ClamAV, Quiet, files_of, log, mime, signature

# What `set_up` fills in.
UPLOADS = DROP = Path()
LIST: MediaList | None = None
VIRUSES: ClamAV | None = None
QUIET: Quiet | None = None
LIGHT: Streams | None = None

STAGED = "drop.json"  # where an upload's files were in the drop folder
UPLOAD_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
BEAT, GOOD_FOR = 300, 900  # seconds between two signs of life, and how long one lasts
SHORTEST = 0.6  # of a movie's running time, for a video to be the movie
SETTLED, LOOK_EVERY = 120, 60  # seconds without a change in the drop folder; between two looks
TELL_EVERY = 5  # seconds between two notes on how far a step is
LOCAL_COPY = "Everything arrived whole, so you can delete the copy it was sent from."


class Stop(Exception):
    """A person has to look at it. ``choices``: the titles it could be."""

    def __init__(self, message: str, choices: list[dict] | None = None):
        super().__init__(message)
        self.choices = choices


class BadVideo(Stop):
    """A file is no video that can be added, and sending it again as it is won't help. ``why``
    goes after its name."""

    def __init__(self, name: str, why: str, more: str = ""):
        super().__init__(f"{name} {why}{more}.")
        self.why = why


class Cancelled(Exception):
    pass


class Night(Exception):
    """The quiet hours have begun: carry on with it in the morning."""


def quiet_until() -> dt.datetime | None:
    return QUIET.over_at(dt.datetime.now()) if QUIET else None


# --------------------------------------------------------------- the folder ---

def read(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def write(path: Path, data: dict) -> None:
    part = path.with_name(f".{path.name}.part")
    part.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", "utf-8")
    os.replace(part, path)


def hand(folder: Path, stage: str) -> Path:
    to = UPLOADS / stage / folder.name
    os.rename(folder, to)
    return to


class Upload:
    """One upload while this program has it."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.up = read(folder / "upload.json")
        self.state = read(folder / "state.json")
        self.told = 0.0
        self.status: dict = {}

    @property
    def files(self) -> list[dict]:
        return self.up["files"]

    def path(self, f: dict) -> Path:
        return self.folder / "files" / Path(f["file"]).name

    def keep(self, **changes) -> None:
        self.state |= changes
        write(self.folder / "state.json", self.state)

    def between_files(self) -> None:
        """A good moment to stop for the night (state.json knows what is done)."""
        if quiet_until():
            raise Night

    def tell(self, step: str, message: str, progress: float = 0, item: str | None = None) -> None:
        """What the page shows. Also where a cancelled upload is noticed."""
        if (self.folder / "cancel").exists():
            raise Cancelled
        new = {"step": step, "message": message, "progress": int(progress), "item": item}
        if (new["step"], new["message"]) == (self.status.get("step"), self.status.get("message")) \
                and time.monotonic() - self.told < TELL_EVERY:
            return
        self.told, self.status = time.monotonic(), new
        write(self.folder / "status.json", new)


# -------------------------------------------------------------------- check ---

def read_back(u: Upload, n: int, done: int, total: int) -> None:
    """Compare the n-th file with the sums made of each piece as it was sent."""
    f, path = u.files[n], u.path(u.files[n])
    if path.stat().st_size != f["size"]:
        raise Stop(f"{f['name']} isn't whole on the server. Remove this one and send it again.")
    sums = path.with_suffix(".sums")
    if not sums.exists():  # (put there with Finder: nothing to compare with)
        return
    pieces = sums.read_text("ascii").splitlines()
    if sum(int(line.split()[0]) for line in pieces) < f["size"]:
        raise Stop(f"The server lost a part of its notes on {f['name']}, so it can't tell whether everything arrived whole. "
                   "Remove this one and send it again.")
    with path.open("rb") as data:
        for line in pieces:
            size, want = line.split()
            left, seen = int(size), hashlib.sha256()
            while left:
                block = data.read(min(left, CHUNK))
                if not block:
                    break
                seen.update(block)
                left -= len(block)
            if left or seen.hexdigest() != want:
                raise Stop(f"{f['name']} was damaged on the server. Remove this one and send it again.")
            u.tell("check", "Checking that everything arrived whole", 100 * (done + data.tell()) / total)
        if data.read(1):
            raise Stop(f"{f['name']} was damaged on the server. Remove this one and send it again.")


def reaches_its_end(path: Path, seconds: float, sound_will_do: bool = False) -> bool:
    """Whether there is picture close to where the file says it ends (a copy that was cut
    off still gives its full length). ``sound_will_do``: or sound, which goes on after the
    picture in some of a disc's extras."""
    r = subprocess.run(["ffprobe", "-v", "error", *([] if sound_will_do else ["-select_streams", "v:0"]), "-read_intervals",
                        f"{max(0.0, seconds - 60):.0f}", "-show_entries", "packet=codec_type,pts_time,dts_time", "-of", "csv=p=0",
                        str(path)], capture_output=True, text=True, timeout=900)
    times = [float(t) for line in r.stdout.splitlines() if line.startswith(("video", "audio"))
             for t in re.findall(r"\d+\.\d+", line)]
    return bool(times) and max(times) > seconds - max(10.0, seconds * 0.01)


def check_file(f: dict, path: Path) -> None:
    ext = path.suffix.lower()
    if path.is_symlink() or ext not in VIDEO_EXT or mime(path) not in MIME_OK[ext]:
        raise BadVideo(f["name"], "isn't the kind of video its name says")
    try:
        info = appletv.probe(path)
        seconds = float(info["format"]["duration"])
    except (ValueError, KeyError):
        raise BadVideo(f["name"], "can't be read as a video") from None
    if not any(s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")
               for s in info["streams"]):
        raise BadVideo(f["name"], "has no picture in it")
    if f["part"] != "extra" and seconds < 60:
        raise Stop(f"{f['name']} is only {seconds:.0f} seconds long.")
    if seconds > 60 and not reaches_its_end(path, seconds, sound_will_do=f["part"] == "extra"):
        raise BadVideo(f["name"], "stops partway", ", so it wasn't added. Remove this one and send it again "
                                                   "from the original")
    found = VIRUSES.scan(path) if VIRUSES else None
    if found:
        raise Stop(f"{f['name']} didn't pass the virus check ({found}).")


def check(u: Upload) -> None:
    done = u.state.setdefault("done", {})
    left = [n for n, f in enumerate(u.files) if f["file"] not in done]
    total, so_far, seen = sum(u.files[n]["size"] for n in left) or 1, 0, {}
    bad: dict[str, BadVideo] = {}
    for n in left:
        f, path = u.files[n], u.path(u.files[n])
        if f["file"] not in u.state.get("checked", []):
            u.between_files()
            u.tell("check", "Checking that everything arrived whole", 100 * so_far / total)
            if not path.exists():
                raise Stop(f"{f['name']} isn't on the server any more. Remove this one and send it again.")
            read_back(u, n, so_far, total)
            try:
                check_file(f, path)
            except BadVideo as e:
                # One bad extra doesn't hold up the rest. (Its sums say that the sender has it still;
                # what came from the drop folder is only here.)
                if f["part"] != "extra" or not path.with_suffix(".sums").exists():
                    raise
                bad[f["file"]] = e
                so_far += f["size"]
                continue
            u.keep(checked=[*u.state.get("checked", []), f["file"]])
        so_far += f["size"]
        sums = path.with_suffix(".sums")
        # An extra sent twice under two names is added once.
        same = (f["size"], sums.read_text("ascii")) if f["part"] == "extra" and sums.exists() else None
        if same and same in seen:
            u.keep(done=done | {f["file"]: None})
            done = u.state["done"]
            log(f"{f['name']}: the same as {seen[same]}")
        elif same:
            seen[same] = f["name"]
    if bad and len(bad) == len(u.files):
        raise next(iter(bad.values()))
    if bad:
        log("left out: " + " ".join(str(e) for e in bad.values()))
        u.keep(done=u.state["done"] | dict.fromkeys(bad),
               left_out=[f"{f['name']} ({bad[f['file']].why})" for f in u.files if f["file"] in bad])


# ----------------------------------------------------------- which title it is ---

def norm(title: str) -> str:
    return re.sub(r"[\W_]+", "", re.sub(r"^(the|a|an)\s", "", title.lower().replace("&", "and")))


def find_title(u: Upload) -> None:
    """Say which movie or show an upload from the drop folder is, if there is no doubt."""
    if u.up.get("match"):
        return
    kind, name = u.up["kind"], u.up.get("name") or u.files[0]["name"]
    title, year = read_title(name)
    number = "tmdbId" if kind == "movie" else "tvdbId"
    hits = LIST.lookup.movies(title, year) if kind == "movie" else LIST.lookup.shows(title)
    could = [{"id": h[number], "title": h["title"], "year": h.get("year") or None} for h in hits if h.get(number)]
    fits = [m for m in could if norm(m["title"]) == norm(title)
            and (year is None or (m["year"] and abs(m["year"] - year) <= 1))]
    best = [m for m in fits if m["year"] == year] or fits
    if len(best) != 1:
        thing = "movie" if kind == "movie" else "show"
        raise Stop(f"More than one {thing} has this name. Which one is it?" if fits else
                   f"No {thing} has exactly this name. Which one is it?", (best or could)[:3])
    u.up["match"] = best[0]
    write(u.folder / "upload.json", u.up)


def read_title(name: str) -> tuple[str, int | None]:
    """("The Long Picnic", 1950) from a file's or folder's name (as the site reads it)."""
    stem = Path(name).stem if Path(name).suffix.lower() in VIDEO_EXT else name
    stem = re.split(r"(?i)[ ._-]+(?:s\d{1,2}[ ._-]?e\d{1,3}|\d{1,2}x\d{2,3}|season[ ._-]?\d)", stem)[0]
    if " " not in stem.strip():
        stem = re.sub(r"[._]+", " ", stem)
    years = [m for m in re.finditer(r"(?<!\d)(19|20)\d\d(?!\d)", stem) if m.start() > 0]
    year = int(years[-1][0]) if years else None
    title = stem[:years[-1].start()] if years else stem
    return " ".join(title.strip(" ([-_.").split()), year


def on_the_list(u: Upload) -> dict:
    """The list's movie or show for this upload, put on it if need be."""
    match = u.up["match"]
    try:
        return LIST.add_movie(match["id"]) if u.up["kind"] == "movie" else LIST.add_show(match["id"])
    except ListError:
        raise Stop(f"{match['title']} can't be found any more. Which one is it?", []) from None


# ------------------------------------------------------------------ convert ---

def read_subtitles(u: Upload, f: dict, src: Path, p: dict, item: str, step: str, start: float) -> None:
    """Save the subtitles that are pictures, and have them read for the plan. Without them the video
    goes in all the same."""
    # (Every upload's files are called 01, 02 and so on, a second disc's too.)
    kind = {"extra": f"{item} extras/{safe_name(Path(f['name']).stem)} {u.folder.name}",
            "episode": f"{item}/S{f.get('season') or 0:02d}" + "".join(f"E{e:02d}" for e in f.get("episodes") or [])}.get(f["part"], item)
    saved = [appletv.IMAGE_SUBS_DIR / name for name in u.state.get("saved", {}).get(f["file"], [])]
    try:
        if not saved or not all(track.exists() for track in saved):
            saved = appletv.save_image_subs(src, p, kind)
            for track in saved:  # (text from an earlier disc of the same movie)
                for old in (track.with_suffix(".srt"), track.with_suffix(".forced.srt")):
                    if old.exists():
                        os.replace(old, old.with_name(f"{old.name}.before"))
            u.keep(saved=u.state.get("saved", {}) | {f["file"]: [str(t.relative_to(appletv.IMAGE_SUBS_DIR)) for t in saved]})
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        log(f"{f['name']}: {e}")
        u.keep(lost=True)
        return
    try:
        reading.fit(src, p, saved, lambda line: log(f"subtitles: {line}"),
                    lambda part: u.tell(step, "Reading the disc's subtitles", start))
    except (Cancelled, Night):
        raise
    except Exception as e:  # noqa: BLE001 (the pictures are kept: it can be done later)
        why = str(e) if isinstance(e, reading.NoMac) else f"{type(e).__name__}: {str(e)[:200]}"
        log(f"{f['name']}: subtitles not read: {why}")
        p["read"], p["text_names"] = [], {}
        if f["part"] != "extra":
            u.keep(pictures=True)


def copy_of(u: Upload, f: dict) -> Path:
    """Where the playable copy of a file is, until it moves into the library."""
    return u.path(f).with_suffix(".done.mp4")


def placed(u: Upload, f: dict, there: dict) -> bool:
    """Whether a video in the library is this upload's own, from a try that was cut off just
    before that was written down: then its copy has left this folder. ``there``: what the list
    says about the video. (That a try began isn't enough: another upload may have come first.)"""
    return u.state.get("placing") == [f["file"], there.get("size")] and not copy_of(u, f).exists()


def make_mp4(u: Upload, f: dict, item: str, step: str, message: str, start: float = 0, share: float = 100) -> Path:
    """The playable copy of one file, beside it. ``start``, ``share``: which part of the
    step's progress it is."""
    src = u.path(f)
    out = copy_of(u, f)
    if f["file"] in u.state.get("converted", []) and out.exists():
        return out
    part = src.with_suffix(".part.mp4")
    u.tell(step, message, start)
    info = appletv.probe(src)
    again = appletv.repeated_audio(src, info)
    left = info | {"streams": [s for s in info["streams"] if s["index"] not in again]}
    try:
        same = soundtracks.copies(src, left)
    except Exception as e:  # noqa: BLE001 (every soundtrack stays, then)
        log(f"{f['name']}: soundtracks not compared: {type(e).__name__}: {str(e)[:200]}")
        same = set()
    p = appletv.plan(left, same)
    for line in p["notes"]:
        log(f"{f['name']}: {line}")
    try:
        soundtracks.arrange(src, info, p, u.state.get("language"), lambda line: log(f"{f['name']}: {line}"))
    except Exception as e:  # noqa: BLE001 (worth a line in the log, but no reason to go without the movie)
        log(f"{f['name']}: soundtracks not sorted: {type(e).__name__}: {str(e)[:200]}")
    if p["image_subs"]:
        read_subtitles(u, f, src, p, item, step, start)
        u.tell(step, message, start)
    p["colors"] = appletv.old_colors(p["video"])
    args = (appletv.ffmpeg_args if p["playable"] else appletv.convert_args)(src, p, part)
    args[1:1] = ["-progress", "pipe:1", "-nostats"]
    with (u.folder / "ffmpeg.log").open("w+") as errors:
        run = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=errors, text=True)
        try:
            for line in run.stdout:
                at = re.match(r"out_time_us=(\d+)", line)
                if at and p["duration"]:
                    u.tell(step, message, start + share * min(1.0, int(at[1]) / 1e6 / p["duration"]))
            if run.wait() != 0:
                errors.seek(0)
                raise RuntimeError(f"ffmpeg: {errors.read()[-300:].strip()}")
            try:
                soundtracks.mark(part, p)
            except (RuntimeError, OSError, struct.error) as e:
                log(f"{f['name']}: soundtracks not marked: {e}")
            appletv.verify(part, p)
        except BaseException:
            run.kill()
            run.wait()
            part.unlink(missing_ok=True)
            raise
    os.replace(part, out)
    u.keep(converted=[*u.state.get("converted", []), f["file"]])
    return out


# ---------------------------------------------------------------------- add ---

def add_movie(u: Upload) -> str:
    movie = on_the_list(u)
    u.keep(language=(movie.get("originalLanguage") or {}).get("name"))
    title = title_and_year(movie)
    main = next((f for f in u.files if f["part"] == "movie"), None)
    done = u.state["done"]
    if main and main["file"] not in done:
        # The longest video on a disc is sent as the movie, but on a second disc that can be
        # an extra. (Not written down: another answer to "which movie?" can make it the movie.)
        minutes = float(appletv.probe(u.path(main))["format"]["duration"]) / 60
        if minutes < SHORTEST * (movie.get("runtime") or 0):
            if not movie.get("hasFile"):
                raise Stop(f"{main['name']} is {minutes:.0f} minutes long, but {title} is {movie['runtime']}, so this "
                           "looks like an extra. Send the movie first, then try this one again.")
            log(f"{main['name']}: {minutes:.0f} minutes, so an extra")
            main |= {"part": "extra", "row": "more"}
            main = None
    if main and main["file"] not in done:
        if movie.get("hasFile") and not placed(u, main, movie["movieFile"]):
            raise Stop(f"{title} is in the library already, so it wasn't added again. "
                       "To add only extras, remove this one and send it without the movie.")
        if not movie.get("hasFile"):
            u.between_files()
            made = make_mp4(u, main, title, "convert", "Making a copy that Apple TV can play")
            u.keep(placing=[main["file"], made.stat().st_size])
            u.tell("add", "Adding it to the library")
            movie = LIST.put_movie(movie["id"], made)
        u.keep(done=u.state["done"] | {main["file"]: movie["movieFile"]["path"]})
        u.path(main).unlink(missing_ok=True)
    if not movie.get("hasFile"):
        raise Stop(f"{title} isn't in the library yet, so its extras have nowhere to go. Send the movie first.")
    add_extras(u, movie, title)
    return f"m{movie['id']}"


def put(src: Path, dest: Path) -> None:
    """Copy to the library's share under a hidden name, then rename: whole or not at all."""
    part = dest.with_name(f".{dest.name}.part")
    try:
        shutil.copyfile(src, part)
        if part.stat().st_size != src.stat().st_size:
            raise RuntimeError("the copy is short")
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)


def describe(f: Path, title: str | None, row: str) -> dict:
    """An extra's line in extras.json."""
    info = appletv.probe(f)
    kind = {s["codec_type"]: s for s in reversed(info["streams"])}
    v, a = kind["video"], kind.get("audio") or {}
    return {"file": f.name, "title": title, "row": row,
            "seconds": round(float(info["format"]["duration"]), 1), "video": v["codec_name"],
            "audio": a.get("codec_name"), "resolution": f"{v['width']}x{v['height']}"}


def save_listing(folder: Path, rows: dict[str, dict]) -> None:
    write(folder / "extras.json", {"v": 1, "extras": list(rows.values())})


def add_extras(u: Upload, movie: dict, title: str) -> None:
    extras = [f for f in u.files if f["part"] == "extra"]
    if not extras:
        return
    folder = Path(movie["path"]) / "Extras"
    rows = {r["file"]: r for r in read(folder / "extras.json").get("extras", [])}
    for n, f in enumerate(extras):
        if f["file"] in u.state["done"]:
            continue
        u.between_files()
        message = f"The movie is in. Adding extra {n + 1} of {len(extras)}" \
            if any(x["part"] == "movie" for x in u.files) else f"Adding extra {n + 1} of {len(extras)}"
        made = make_mp4(u, f, title, "add", message, 100 * n / len(extras), 100 / len(extras))
        folder.mkdir(exist_ok=True)
        # (Chosen once: after a restart halfway through, it is the same name again.)
        names = u.state.get("names", {})
        if f["file"] not in names:
            stem = safe_name(Path(f["name"]).stem)
            free = (f"{stem}{more}.mp4" for more in ["", *(f" {i}" for i in range(2, 1000))])
            taken = {p.name for p in folder.iterdir()} | set(rows) | set(names.values())
            u.keep(names=names | {f["file"]: next(x for x in free if x not in taken)})
        dest = folder / u.state["names"][f["file"]]
        put(made, dest)
        rows[dest.name] = describe(dest, f.get("title"), f["row"] if f.get("row") in ROWS else "more")
        save_listing(folder, rows)
        u.keep(done=u.state["done"] | {f["file"]: str(dest)})
        made.unlink(missing_ok=True)
        u.path(f).unlink(missing_ok=True)


def episodes_of(show: dict) -> dict[tuple[int, int], dict]:
    return {(e["seasonNumber"], e["episodeNumber"]): e for e in LIST.episodes(show["id"])[0]}


def add_episodes(u: Upload) -> str:
    show = on_the_list(u)
    u.keep(language=(show.get("originalLanguage") or {}).get("name"))
    by_number = episodes_of(show)
    if any((f["season"], e) not in by_number for f in u.files for e in f["episodes"]):
        LIST.refresh()  # (a new season since the list last asked)
        by_number = episodes_of(show)
    videos = {v["id"]: v for v in LIST.episodes(show["id"])[1]}
    left = [f for f in u.files if f["file"] not in u.state["done"]]
    for f in left:  # (all of them first: nothing is half added for a typing mistake)
        for e in f["episodes"]:
            one = by_number.get((f["season"], e))
            if one is None:
                raise Stop(f"{show['title']} has no season {f['season']}, episode {e}, which is what "
                           f"{f['name']} is said to be. Remove this one and send it again with the right number.")
            if one.get("hasFile") and not placed(u, f, videos[one["episodeFileId"]]):
                raise Stop(f"Season {f['season']}, episode {e} of {show['title']} is in the library already. "
                           "Remove this one and send it again without that file.")
    for n, f in enumerate(u.files):
        if f["file"] in u.state["done"]:
            continue
        u.between_files()
        if not all(by_number[f["season"], e]["hasFile"] for e in f["episodes"]):
            message = f"Making episode {n + 1} of {len(u.files)} playable on Apple TV"
            made = make_mp4(u, f, title_and_year(show), "convert", message,
                            100 * n / len(u.files), 100 / len(u.files))
            u.keep(placing=[f["file"], made.stat().st_size])
            u.tell("add", f"Adding episode {n + 1} of {len(u.files)} to the library")
            LIST.put_episodes(show["id"], f["season"], f["episodes"], made)
        u.keep(done=u.state["done"] | {f["file"]: f"S{f['season']:02d}" + "".join(f"E{e:02d}" for e in f["episodes"])})
        u.path(f).unlink(missing_ok=True)
    return f"s{show['id']}"


# --------------------------------------------------------------------- loop ---

def process(folder: Path) -> None:
    """Take one upload as far as it goes. ``folder`` is in working/."""
    u = Upload(folder)
    name = (u.up.get("match") or {}).get("title") or u.up.get("name") or folder.name
    log(f"upload {folder.name}: {name}")
    try:
        u.tell("check", "Checking that everything arrived whole")
        check(u)
        find_title(u)
        item = add_movie(u) if u.up["kind"] == "movie" else add_episodes(u)
    except Cancelled:
        log(f"upload {folder.name}: cancelled")
        shutil.rmtree(hand(folder, "cancelled"), ignore_errors=True)
        return
    except Night:
        log(f"upload {folder.name}: goes on after the quiet hours")
        return
    except Stop as why:
        log(f"upload {folder.name}: needs a person: {why}")
        write(folder / "status.json", {"step": "check", "message": str(why), "choices": why.choices})
        hand(folder, "stopped")
        return
    except Exception as e:  # noqa: BLE001
        log(f"upload {folder.name}: ERROR: {type(e).__name__}: {e}")
        write(folder / "status.json", {"message": "Something went wrong while adding it. Try again; if it stops "
                                       f"here once more, ask Claude to look. ({type(e).__name__}: {str(e)[:200]})"})
        hand(folder, "stopped")
        return
    sent = all(u.path(f).with_suffix(".sums").exists() for f in u.files)
    words = ["Keep the copy it was sent from, because its subtitles couldn't be saved here."] if u.state.get("lost") else \
        [LOCAL_COPY if sent else "It's in the library."]
    if out := u.state.get("left_out"):
        if not u.state.get("lost"):
            words = [f"Keep the copy of {'that' if len(out) == 1 else 'those'}. The rest arrived whole, so you can "
                     "delete the copy it was sent from."]
        words.insert(0, f"Not added: {', '.join(out)}.")
    if u.state.get("pictures"):
        words.append("Subtitles that are pictures on the disc aren't on it yet.")
    shutil.rmtree(folder / "files", ignore_errors=True)
    (folder / "ffmpeg.log").unlink(missing_ok=True)
    write(folder / "status.json", {"step": "add", "progress": 100, "message": " ".join(words), "item": item})
    hand(folder, "added")
    log(f"upload {folder.name}: added as {item}")


def next_upload() -> Path | None:
    for stage in ("working", "ready"):  # (one that a restart cut off goes first)
        for folder in sorted((UPLOADS / stage).iterdir()):
            if UPLOAD_ID.match(folder.name) and read(folder / "upload.json").get("files"):
                try:
                    return folder if stage == "working" else hand(folder, "working")
                except FileNotFoundError:  # (cancelled just now)
                    continue
    return None


EPISODE = re.compile(r"(?i)(?:^|[^a-z0-9])s(\d{1,2})[ ._-]?e(\d{1,3})((?:[ ._-]?e\d{1,3})*)(?!\d)")
EPISODE_X = re.compile(r"(?i)(?:^|[^a-z0-9])(\d{1,2})x(\d{2,3})(?!\d)")


def episode_of(name: str) -> dict | None:
    m = EPISODE.search(name)
    if m:
        return {"season": int(m[1]), "episodes": [int(m[2]), *map(int, re.findall(r"\d+", m[3]))]}
    m = EPISODE_X.search(name)
    return {"season": int(m[1]), "episodes": [int(m[2])]} if m else None


def not_theirs(p: Path) -> bool:
    """What a Mac or the NAS puts beside people's files by itself (.DS_Store, @eaDir)."""
    return any(part.startswith(".") or part in ("@eaDir", "#recycle") for part in p.relative_to(DROP).parts)


def from_drop(item: Path) -> None:
    """Make an upload of something put into the drop folder."""
    videos = [p for p in files_of(item) if p.suffix.lower() in VIDEO_EXT
              and not not_theirs(p) and not p.is_symlink()]
    if not videos:
        return
    inside = [p for p in videos if "extras" not in [d.lower() for d in p.relative_to(item.parent).parts[:-1]]] or videos
    main = max(inside, key=lambda p: p.stat().st_size)
    tv = any(episode_of(p.name) for p in videos)
    if tv and not all(episode_of(p.name) for p in videos):
        # (The page can ask which episode a file is; a folder can't.)
        note(f"{item.name}, in the folder on the server, has files that don't say which episode they are. "
             "Choose it on this page instead, then delete it there.")
        return
    videos.sort(key=lambda p: (p != main, p.name.lower())) if not tv else videos.sort()
    folder = UPLOADS / "sending" / f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"
    (folder / "files").mkdir(parents=True)
    rows = []
    for n, p in enumerate(videos, 1):
        row = {"file": f"{n:02d}{p.suffix.lower()}", "name": p.name, "size": p.stat().st_size}
        row |= {"part": "episode", **episode_of(p.name)} if tv else {"part": "movie"} if p == main else \
            {"part": "extra", "title": None if re.fullmatch(r"(?i)\W*(extra|title|t)?[ _-]*\d*\W*", p.stem) else p.stem,
             "row": "more"}
        rows.append(row)
    write(folder / STAGED, {"item": item.name, "from": [str(p.relative_to(DROP)) for p in videos]})
    write(folder / "upload.json", {
        "v": 1, "kind": "tv" if tv else "movie", "match": None, "name": item.name, "by": None,
        "source": "the drop folder", "created": int(time.time()), "files": rows})
    bring(folder)


def bring(folder: Path) -> None:
    """Move an upload's files out of the drop folder, those that aren't in it yet, and hand it on."""
    staged, rows = read(folder / STAGED), read(folder / "upload.json").get("files") or []
    if not rows or len(rows) != len(staged.get("from") or []):
        return  # (cut off before anything was moved)
    for rel, row in zip(staged["from"], rows):
        to = folder / "files" / row["file"]
        if not to.exists():
            os.rename(DROP / rel, to)
    hand(folder, "ready")
    item = DROP / staged["item"]
    if item.is_dir() and all(not_theirs(p) for p in files_of(item)):
        shutil.rmtree(item, ignore_errors=True)
    log(f"drop folder: {item.name} is upload {folder.name}")


SEEN: dict[str, tuple[list, float]] = {}


def look_in_drop() -> None:
    for staged in sorted((UPLOADS / "sending").glob(f"*/{STAGED}")):  # (one that was cut off halfway)
        try:
            bring(staged.parent)
        except OSError as e:
            log(f"upload {staged.parent.name}: can't be brought in from the drop folder: {e}")
    if all(not_theirs(p) for p in DROP.iterdir()):
        note(None)
    for item in sorted(DROP.iterdir()):
        if item.name.startswith((".", "@", "#")) or any(
                p.name.lower().endswith(PARTIAL_MARKERS) for p in files_of(item)):
            continue
        now = signature(item)
        before = SEEN.get(item.name)
        if before is None or before[0] != now:
            SEEN[item.name] = (now, time.time())
        elif now and time.time() - before[1] >= SETTLED:
            from_drop(item)
            SEEN.pop(item.name, None)


NOTE: list[str | None] = [None]


def note(words: str | None) -> None:
    """Something for the page to say until the next look finds nothing wrong."""
    if NOTE[0] != words:
        NOTE[0] = words
        sign(dt.datetime.now() + dt.timedelta(seconds=GOOD_FOR), words)


def sign(until: dt.datetime, words: str | None) -> None:
    write(UPLOADS / "importer.json", {"until": int(until.timestamp()), "note": words})


def beat() -> None:
    """Signs of life for the page, also while something converts. One before the quiet
    hours says when it goes on, and then the disks are left alone until then."""
    while True:
        try:
            now = dt.datetime.now()
            until, words, rest = now + dt.timedelta(seconds=GOOD_FOR), NOTE[0], BEAT
            if back := quiet_until():
                until, rest = back + dt.timedelta(seconds=GOOD_FOR), max(60.0, (back - now).total_seconds() + 5)
                words = f"The server rests at night. It carries on with these at {back:%-I:%M %p}."
            sign(until, words)
        except OSError as e:
            log(f"can't write importer.json: {e}")
            rest = BEAT
        time.sleep(rest)


# --------------------------------------------------- titles that are in already ---

def sort_soundtracks(title: str, names: list[str]) -> None:
    """Put the soundtracks of a movie in the library in order and name them (soundtracks.py)."""
    movie = in_library(title)
    file = Path(movie["movieFile"]["path"])
    no_light_versions(f"m{movie['id']}", file)
    if soundtracks.sort_again(file, (movie.get("originalLanguage") or {}).get("name"), names):
        LIST.look_again(file)


def add_subtitles(title: str, look: bool, was: list[str]) -> None:
    """Read the picture subtitles kept of a movie in the library and its extras, and put them in.
    ``look``: only say what would go in. ``was``: what this called a track before, when it gets
    another name now."""
    movie = in_library(title)
    # (In the disc's order, as when the movie came in: the first of a language is its main one.)
    number = lambda p: [int(x) if x.isdecimal() else x for x in re.split(r"([0-9]+)", p.name)]  # noqa: E731
    here = lambda folder, stem="*": sorted((p for p in folder.glob(f"{stem}.*") if p.suffix in (".mks", ".sup")), key=number)  # noqa: E731
    todo = [(f"m{movie['id']}", Path(movie["movieFile"]["path"]), here(appletv.IMAGE_SUBS_DIR / title))]
    # An extra's pictures are under the name it was sent with; its upload knows what became of it.
    for folder in sorted((appletv.IMAGE_SUBS_DIR / f"{title} extras").glob("*")):
        done = read(UPLOADS / "added" / folder.name.rsplit(" ", 1)[-1] / "state.json").get("done", {})
        for sent, dest in done.items():
            if dest and here(folder, Path(sent).stem):
                name = Path(dest).name
                todo.append((extra_id(f"m{movie['id']}", name), Path(movie["path"]) / "Extras" / name, here(folder, Path(sent).stem)))
    todo = [(item, file, saved) for item, file, saved in todo if saved and file.exists()]
    if not look:
        for item, file, _ in todo:
            no_light_versions(item, file)
    for _, file, saved in todo:
        log(file.name)
        if reading.put_in(file, saved, look, was):
            LIST.look_again(file)


def no_light_versions(item: str, file: Path) -> None:
    """Stop before a video is changed whose light versions are there or being made: they are known
    by its size and time, and would be lost."""
    if LIGHT is None:
        return
    if not LIGHT.root.parent.is_dir():
        raise ValueError("the folder with the light versions can't be reached")
    folder = LIGHT.folder({"id": item, "file": {"_path": str(file)}})
    if folder and any(LIGHT.root.glob(f"{folder.name}*")):
        raise ValueError(f"{file.name} has light versions already, which belong to the exact file")


def in_library(title: str) -> dict:
    movie = next((m for m in LIST.movies() if title_and_year(m) == title and m["hasFile"]), None)
    if movie is None:
        raise ValueError(f"no movie called {title} is in the library")
    return movie


# ---------------------------------------------------------------------- running ---

def set_up(uploads: Path, media: MediaList, viruses: ClamAV | None = None, quiet: Quiet | None = None,
           keep_original_audio: bool = False, light: Streams | None = None) -> None:
    """``uploads`` is the site's --uploads-root. The drop folder and the pictures of subtitles are
    beside it."""
    global UPLOADS, DROP, LIST, VIRUSES, QUIET, LIGHT
    UPLOADS, DROP, LIST = uploads, uploads.parent / "Drop movies here", media
    VIRUSES, QUIET, LIGHT = viruses, quiet, light
    appletv.IMAGE_SUBS_DIR = uploads.parent / "image-subs"
    appletv.KEEP_ORIGINAL_AUDIO = keep_original_audio


def away() -> str | None:
    """What is missing to work with. (Nothing is ever made in the place of a share that isn't
    mounted: that would fill this machine's own disk.)"""
    if not UPLOADS.is_dir():
        return "the uploads folder isn't there"
    if not all(os.access(LIST.root / top, os.W_OK) for top in (MOVIES, TV)):
        return "the library's folder isn't there, or can't be written in"
    return None


def make_folders() -> None:
    DROP.mkdir(exist_ok=True)
    for stage in ("sending", "ready", "working", "stopped", "added", "cancelled"):
        (UPLOADS / stage).mkdir(exist_ok=True)


def step() -> bool:
    """Whatever is next, if anything: True when something was done."""
    look_in_drop()
    folder = next_upload()
    if folder is None:
        return False
    process(folder)
    return True


def code() -> list:
    """Changes when this program is updated."""
    return [(f.name, f.stat().st_mtime_ns) for d in ("importer", "site") for f in sorted(Path(__file__).parents[1].joinpath(d).glob("*.py"))]


def run(once: bool = False) -> None:
    """Do what is there and wait for more. Ends when its own code has changed, between two
    uploads: whatever keeps it running then starts the new one."""
    os.umask(0o002)
    started, missing = code(), None
    threading.Thread(target=beat, daemon=True).start()
    while code() == started:
        try:
            wrong = away()
            if wrong != missing:
                log(wrong or "everything is there again")
                missing = wrong
            if not wrong:
                make_folders()
                while not quiet_until() and step():
                    if code() != started:
                        return
        except Exception as e:  # noqa: BLE001
            log(f"ERROR in the uploads: {e}")
        if once:
            return
        time.sleep(LOOK_EVERY)
    log("updated: starting again")
