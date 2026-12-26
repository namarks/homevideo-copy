"""Light versions of movies and episodes, sent as an adaptive stream (HLS).

A movie from a disc is 20 GB and more: right for the TV at home, far too much for
a phone, a browser or a TV elsewhere. ``make-streams`` makes lighter versions of it
once, ahead of time: the picture at 1080p and 720p in HEVC (HDR kept as HDR), once
more at 720p in H.264 for a browser without HEVC, each soundtrack (AAC stereo) and
each text subtitle track on its own, and small pictures for scrubbing. The encoder is
slow and spends data where a scene needs it (a quality, not a rate). A player gets one
address, picks the version its connection carries, changes over in the middle when
that changes, and fetches only the soundtrack and subtitles chosen. The original is
never touched. A film no wider than a DVD's has the H.264 picture alone: every player has
that one, and at that size HEVC takes some ten times as long to save very little.

Each movie, episode and extra has a folder ``<item id>-<key>`` in the ``streams`` folder
inside the downloads folder (``serve --downloads-root``); the key changes with the
original's size and modification time, so a replaced file gets a new stream. (Two
episodes in one file have one, under the first's id.) In it::

    master.m3u8              1080p and 720p; only-1080.m3u8, only-720.m3u8: that one alone
    compatible.m3u8          the H.264 version, for a player without HEVC
    v1080.mp4 v720.mp4       the picture, with v1080.m3u8 and v720.m3u8
    c720.mp4 c720.m3u8       the H.264 picture (of a DVD: the only one, so every list has it)
    a0.mp4 a1.mp4 ...        the soundtracks, with a0.m3u8 ...
    s0.vtt s1.vtt ...        the subtitles, with s0.m3u8 ...
    frames.mp4 frames.m3u8   a small picture every two seconds
    stream.json              what is in it (``describe``)

A track is one file cut by byte ranges, not thousands of small files. A folder being
made ends in ``.part`` and only takes its name once whole. Everything here can be made
again from the originals.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from .downloads import MIN_FREE_BYTES, _width
from .extras import movie_of
from .photos import HDR_TRANSFERS, _tool, hdr_steps

FOLDER = "streams"
LISTING = "stream.json"
# What is made, best first. ``crf`` is the quality (lower is better); ``most`` caps what
# a busy scene may take, in kbit/s, so a connection that carries a version always does.
# Measured on a grainy 1080p film: x265 at 22 came to 6.3 Mbit/s and closer to the
# original than the Mac's hardware encoder with half as much again (VMAF 94.5, 94.1);
# all three together take about 2.7 times the film's length on a Mac mini.
VERSIONS = {
    "v1080": {"quality": "1080", "label": "High (1080p)", "width": 1920, "codec": "hevc",
              "crf": 22, "most": 12000},
    "v720": {"quality": "720", "label": "Smaller (720p)", "width": 1280, "codec": "hevc",
             "crf": 23, "most": 5000},
    "c720": {"quality": "720", "label": "720p", "width": 1280, "codec": "h264",
             "crf": 22, "most": 6000},
}
# The widest picture of a DVD (European, in square pixels). Measured on two at c720's
# quality: 0.7 and 0.9 Mbit/s (VMAF 92.1, 93.5) at 17 times playing speed, where v720 took
# 0.4 and 0.8 (94.0, 94.7) at 1.4 and 1.8 times.
DVD_WIDTH = 1024
AUDIO_KBPS = 160
SEGMENT = 6  # seconds
REPLACED_EVERY = 60  # seconds between two looks whether the original is still the same
FRAME_EVERY = 2  # seconds between two scrubbing pictures
FRAME_WIDTH = 320
STILL_SECS = 15 * 60  # a stream nobody wrote to for this long was left behind
DIR_NAME = re.compile(r"^([mex]\d+(?:-[0-9a-f]{8})?)-([0-9a-f]{12})$")
FILE_NAME = re.compile(r"^(master|compatible|only-1080|only-720|v1080|v720|c720|frames|[as]\d{1,2})\.(m3u8|mp4|vtt)$")
PLAIN = ["-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709"]
TYPES = {".m3u8": "application/vnd.apple.mpegurl", ".mp4": "video/mp4",
         ".vtt": "text/vtt; charset=utf-8"}
TEXT_SUBTITLES = {"mov_text", "subrip", "srt", "ass", "ssa", "webvtt", "text"}
# Soundtracks the import keeps beside a copy that plays (for a player that knows them).
KEPT_ORIGINALS = {"dts", "truehd", "mlp"}
LANGUAGES = {
    "ara": ("ar", "Arabic"), "chi": ("zh", "Chinese"), "zho": ("zh", "Chinese"),
    "cze": ("cs", "Czech"), "ces": ("cs", "Czech"), "dan": ("da", "Danish"),
    "dut": ("nl", "Dutch"), "nld": ("nl", "Dutch"), "eng": ("en", "English"),
    "fin": ("fi", "Finnish"), "fre": ("fr", "French"), "fra": ("fr", "French"),
    "ger": ("de", "German"), "deu": ("de", "German"), "gre": ("el", "Greek"),
    "ell": ("el", "Greek"), "heb": ("he", "Hebrew"), "hin": ("hi", "Hindi"),
    "hun": ("hu", "Hungarian"), "ita": ("it", "Italian"), "jpn": ("ja", "Japanese"),
    "kor": ("ko", "Korean"), "nor": ("no", "Norwegian"), "pol": ("pl", "Polish"),
    "por": ("pt", "Portuguese"), "rus": ("ru", "Russian"), "spa": ("es", "Spanish"),
    "swe": ("sv", "Swedish"), "tha": ("th", "Thai"), "tur": ("tr", "Turkish"),
}
# Tracks in one language that are for two parts of the world, by what their names say.
# Apple's menu shows most tracks by language only: "Spanish" twice without these.
REGIONS = {
    "es": (("419", r"latin|latino"), ("ES", r"spain|castilian|españa|castellano")),
    "pt": (("BR", r"brazil|brasil"), ("PT", r"portugal|european")),
    "fr": (("CA", r"canad|qu[eé]b"), ("FR", r"france|parisian|european")),
}
COMMENTARY = re.compile(r"\bcommentary\b", re.I)
# Subtitles that also tell about music and noises.
HARD_OF_HEARING = re.compile(r"\bSDH\b|hard of hearing|hearing.impaired", re.I)
# Subtitles only for what a film's own viewers need too: signs, words in another language.
# (An MP4 file seldom says it any other way than in the name: ffmpeg doesn't write its mark.)
FORCED = re.compile(r"(?<!non[- ])\bforced\b|\(signs\b", re.I)
# "English 5.1", "Français DTS-HD (7.1)": what the sound is like in the original.
SPEAKERS = re.compile(r"\W*\b(?:(?:DTS(?:-HD)?(?: MA)?|TrueHD|Dolby Digital|AC-?3)\W*)?[257]\.[01]\W*$", re.I)
# What tools write as a track's name when it has none.
NO_NAME = re.compile(r"^(sound|subtitle|video|core media \w+|text)\s*(handler|media handler)?$", re.I)


class StreamError(Exception):
    """Why a stream couldn't be made, in words."""


# ---- what is in the original --------------------------------------------------

def tracks(info: dict) -> dict:
    """ffprobe's answer as what a stream is made from: ``video`` (its index, width,
    height, transfer, whether its pixels are square and its frames may be interlaced,
    and how many seconds it lasts, which can be less than the sound),
    ``audio`` and ``subtitles`` (lists of {index, name, language,
    default, forced}), ``secs``, and ``late``: how many seconds after the file's start
    the picture begins."""
    streams = info.get("streams") or []
    fmt = info.get("format") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not (s.get("disposition") or {}).get("attached_pic")), None)
    secs = _seconds(fmt.get("duration"))
    if video is None or secs <= 0:
        raise StreamError("the original can't be read")
    sound = [s for s in streams if s.get("codec_type") == "audio" and s.get("channels")]
    # A DTS or TrueHD track is left out when each of that language has its playable copy.
    by_language: dict[tuple, int] = {}
    for s in sound:
        by_language[_language(s), s.get("codec_name") in KEPT_ORIGINALS] = \
            by_language.get((_language(s), s.get("codec_name") in KEPT_ORIGINALS), 0) + 1
    sound = [s for s in sound if s.get("codec_name") not in KEPT_ORIGINALS
             or by_language.get((_language(s), False), 0) < by_language[_language(s), True]]
    words = [s for s in streams if s.get("codec_type") == "subtitle"
             and s.get("codec_name") in TEXT_SUBTITLES]
    late = max(0.0, _seconds(video.get("start_time")) - _seconds(fmt.get("start_time")))
    # (an extra from a DVD is 720x480 with pixels that aren't square: "8:9")
    shape = re.fullmatch(r"([1-9]\d*):([1-9]\d*)", video.get("sample_aspect_ratio") or "", re.A)
    wide, tall = (int(n) for n in shape.groups()) if shape else (1, 1)
    if abs(wide - tall) * 50 < tall:  # (1035:1036: a height rounded to whole pixels)
        wide = tall = 1
    return {"video": {"index": video["index"], "width": (video.get("width") or 0) * wide // tall,
                      "height": video.get("height") or 0, "square": wide == tall,
                      "interlaced": video.get("field_order") != "progressive",
                      "transfer": video.get("color_transfer"),
                      "secs": _seconds(video.get("duration")) or secs - late},
            "audio": _named(sound, "Soundtrack"), "subtitles": _named(words, "Subtitles"),
            "secs": secs, "late": late}


def _seconds(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _language(stream: dict) -> str:
    return ((stream.get("tags") or {}).get("language") or "und").lower()


def _commentary(stream: dict) -> bool:
    tags = stream.get("tags") or {}
    return bool((stream.get("disposition") or {}).get("comment")
                or COMMENTARY.search(f"{tags.get('title')} {tags.get('handler_name')}"))


def _named(streams: list[dict], what: str) -> list[dict]:
    """Tracks of one kind with the names a menu shows, no two alike (a player may
    drop the second of two tracks with one name)."""
    out, used = [], set()
    # A film starts with its own sound, never a commentary. (No subtitles are the default:
    # MP4 files mark their first track so whether or not it should show.)
    chosen = None
    if what == "Soundtrack":
        films = [s for s in streams if not _commentary(s)] or streams
        chosen = next((s for s in films if (s.get("disposition") or {}).get("default")),
                      films[0] if films else None)
    for n, s in enumerate(streams, 1):
        code, spoken = LANGUAGES.get(_language(s), (None, None))
        if code is None and re.fullmatch(r"[a-z]{2}", _language(s)):
            code = _language(s)
        tags = s.get("tags") or {}
        given = " ".join(str(tags.get("title") or tags.get("handler_name") or "").split())
        given = re.sub(r'["\x00-\x1f]', "", given)
        if what == "Soundtrack":  # (here they are all stereo)
            given = SPEAKERS.sub("", given)
        if NO_NAME.match(given):
            given = ""
        if (s.get("disposition") or {}).get("hearing_impaired") and not HARD_OF_HEARING.search(given):
            given = f"{given or spoken or what} SDH"
        name = base = given or spoken or f"{what} {n}"
        again = 2
        while name in used:
            name, again = f"{base} ({again})", again + 1
        used.add(name)
        out.append({"index": s["index"], "name": name, "language": code,
                    "default": s is chosen,
                    "forced": bool((s.get("disposition") or {}).get("forced"))
                    or what == "Subtitles" and bool(FORCED.search(name))})
    return out


def versions(what: dict, ffmpeg: str | None = None) -> dict[str, dict]:
    """The pictures to make: none wider than the original, but always a 720p one, and
    for one of a DVD's size only that in H.264. An HDR film has no H.264 version when
    this ``ffmpeg`` can't bring it to ordinary colours (the HEVC ones stay HDR)."""
    width, transfer = what["video"]["width"], what["video"]["transfer"]
    plain = transfer not in HDR_TRANSFERS or hdr_steps(ffmpeg, transfer) is not None
    if width <= DVD_WIDTH and transfer not in HDR_TRANSFERS:
        return {"c720": VERSIONS["c720"]}
    return {name: v for name, v in VERSIONS.items()
            if (width > VERSIONS["v720"]["width"] or v["quality"] == "720")
            and (v["codec"] == "hevc" or plain)}


# ---- making one ---------------------------------------------------------------

def stream_command(ffmpeg: str, src: Path, out: Path, what: dict) -> list[str]:
    """The one ffmpeg command that makes every track of ``src``'s stream in ``out``
    (the original is read once)."""
    video, wanted, late = what["video"], versions(what, ffmpeg), what["late"]
    hdr = video["transfer"] in HDR_TRANSFERS
    steps = hdr_steps(ffmpeg, video["transfer"]) if hdr else None
    # Every track is a file of its own whose clock starts at 0, so they all start with
    # the picture: sound is cut or padded to it here.
    # An old extra is made into whole frames of square pixels, which every player shows
    # alike. (deint=interlaced: frames that aren't marked so pass as they are.)
    whole = "bwdif=mode=send_frame:deint=interlaced," if video["interlaced"] else ""
    square = "" if video["square"] else "scale=trunc(iw*sar/2)*2:ih:flags=lanczos,setsar=1,"
    graph = [f"[0:{video['index']}]setpts=PTS-STARTPTS,{whole}{square}split={len(wanted) + 1}"
             + "".join(f"[i{name}]" for name in wanted) + "[iframes]"]
    for name, v in wanted.items():
        colours = f"{steps[0]}," if steps and v["codec"] == "h264" else ""
        depth = "yuv420p10le" if v["codec"] == "hevc" else "yuv420p"
        graph.append(f"[i{name}]{colours}scale='min({v['width']},iw)':-2:flags=lanczos,"
                     f"format={depth}[{name}]")
    graph.append(f"[iframes]{f'{steps[0]},' if steps else ''}fps=1/{FRAME_EVERY},"
                 f"scale={FRAME_WIDTH}:-2,format=yuv420p[frames]")

    def hls(name: str, secs: int = SEGMENT) -> list[str]:
        return ["-map_metadata", "-1", "-map_chapters", "-1",
                "-f", "hls", "-hls_time", str(secs), "-hls_playlist_type", "vod",
                "-hls_segment_type", "fmp4", "-hls_flags", "single_file",
                "-hls_segment_options", "movflags=+negative_cts_offsets",
                "-hls_segment_filename", str(out / f"{name}.mp4"), str(out / f"{name}.m3u8")]

    cmd = [ffmpeg, "-nostdin", "-v", "error", "-y", "-progress", "pipe:1", "-i", str(src),
           "-filter_complex", ";".join(graph)]
    for name, v in wanted.items():
        cmd += ["-map", f"[{name}]"]
        if v["codec"] == "hevc":
            cmd += ["-c:v", "libx265", "-tag:v", "hvc1",
                    "-x265-params", "open-gop=0:level-idc=41:high-tier=0:log-level=error"]
            if hdr:
                cmd += ["-color_primaries", "bt2020", "-color_trc", video["transfer"],
                        "-colorspace", "bt2020nc"]
        else:
            cmd += ["-c:v", "libx264", "-profile:v", "high", *(PLAIN if steps else [])]
        # Whole pictures at the same moments in every version, so a player can change
        # over at any piece.
        cmd += ["-preset", "slow", "-crf", str(v["crf"]), "-maxrate", f"{v['most']}k",
                "-bufsize", f"{v['most'] * 2}k", "-forced-idr", "1",
                "-force_key_frames", "expr:gte(t,n_forced*2)", *hls(name)]
    cmd += ["-map", "[frames]", "-c:v", "libx264", "-g", "1", "-bf", "0", "-crf", "28",
            *(PLAIN if steps else []), *hls("frames", 1)]
    for n, a in enumerate(what["audio"]):
        cmd += ["-map", f"0:{a['index']}",
                "-af", f"asetpts=PTS-{late:.6f}/TB,aresample=48000:async=1:first_pts=0",
                "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-ac", "2", *hls(f"a{n}")]
    for n, s in enumerate(what["subtitles"]):
        cmd += ["-map", f"0:{s['index']}", "-c:s", "webvtt", "-f", "webvtt",
                str(out / f"s{n}.vtt")]
    return cmd


def start_at_zero(path: Path) -> None:
    """Drop the edit list from a track's start. ffmpeg writes one that would show the
    picture a few frames late in a player that follows it, and not in one that
    doesn't; every track here starts at 0 anyway. (The box keeps its size and only
    becomes free space, so nothing after it moves.)"""
    with open(path, "r+b") as f:
        head = f.read(65536)
        moof = head.find(b"moof")
        at = head.find(b"edts", 0, moof if moof > 0 else len(head))
        if at > 0:
            f.seek(at)
            f.write(b"free")


def _rates(playlist: str) -> tuple[int, int]:
    """(highest, average) bits a second of a track, from its playlist."""
    secs = [float(x) for x in re.findall(r"^#EXTINF:([\d.]+)", playlist, re.M)]
    size = [int(x) for x in re.findall(r"^#EXT-X-BYTERANGE:(\d+)", playlist, re.M)]
    if not secs or len(secs) != len(size) or not sum(secs):
        raise StreamError("a track came out without its pieces")
    # (a last piece of a fraction of a second says nothing about the rate)
    peak = max((b * 8 / s for b, s in zip(size, secs) if s >= 1), default=0)
    average = sum(size) * 8 / sum(secs)
    return int(max(peak, average)), int(average)


def _codec(path: Path) -> str:
    """The picture's format, profile and level as a playlist names them, from the
    file's start (its avcC or hvcC box)."""
    with open(path, "rb") as f:
        head = f.read(65536)
    at = head.find(b"avcC")
    if at > 0:
        return "avc1." + head[at + 5:at + 8].hex()
    at = head.find(b"hvcC")
    if at < 0:
        raise StreamError("the picture came out in another format")
    box = head[at + 4:at + 17]
    fits = int(f"{int.from_bytes(box[2:6], 'big'):032b}"[::-1], 2)
    parts = ["hvc1", ["", "A", "B", "C"][box[1] >> 6] + str(box[1] & 31), f"{fits:X}",
             ("H" if box[1] & 32 else "L") + str(box[12])]
    parts += [f"{b:X}" for b in box[6:12].rstrip(b"\0")]
    return ".".join(parts)


def _regional(track: dict) -> str | None:
    """"es-419" for "Spanish (Latin America)", else just the track's language."""
    code = track["language"]
    return next((f"{code}-{region}" for region, words in REGIONS.get(code, ())
                 if re.search(words, track["name"], re.I)), code)


def _track_lines(audio: list[dict], subtitles: list[dict]) -> list[str]:
    """A master playlist's lines for the soundtracks and subtitles."""
    # Apple's menu lists one AUTOSELECT subtitle track per language. The others are listed
    # when they aren't AUTOSELECT, by name when they don't say their language.
    main = {}
    for t in sorted((t for t in subtitles if not t["forced"] and not COMMENTARY.search(t["name"])),
                    key=lambda t: bool(HARD_OF_HEARING.search(t["name"]))):
        main.setdefault(_regional(t), t)
    lines = []
    for n, t in enumerate(audio):
        # A player may start with any soundtrack marked AUTOSELECT that is in the
        # viewer's language, which for a French film can be an English commentary:
        # only the film's own is. The others are in its menu all the same.
        flags = "DEFAULT=YES,AUTOSELECT=YES" if t["default"] else "DEFAULT=NO,AUTOSELECT=NO"
        lines.append("#EXT-X-MEDIA:TYPE=AUDIO,"
                     + _quoted(GROUP_ID="sound", NAME=t["name"], LANGUAGE=_regional(t))
                     + f',{flags},CHANNELS="2",URI="a{n}.m3u8"')
    for n, t in enumerate(subtitles):
        language, sdh = _regional(t), HARD_OF_HEARING.search(t["name"])
        alone = t["forced"] or main.get(language) is t
        flags = f"DEFAULT=NO,AUTOSELECT={'YES' if alone else 'NO'}" + (",FORCED=YES" if t["forced"] else "")
        if sdh:
            flags += ',CHARACTERISTICS="public.accessibility.describes-music-and-sound"'
        lines.append("#EXT-X-MEDIA:TYPE=SUBTITLES,"
                     + _quoted(GROUP_ID="words", NAME=t["name"], LANGUAGE=language if alone or sdh else None)
                     + f',{flags},URI="s{n}.m3u8"')
    return lines


def _quoted(**attributes) -> str:
    return ",".join(f'{k.replace("_", "-")}="{v}"' for k, v in attributes.items() if v is not None)


def write_playlists(folder: Path, what: dict, sizes: dict[str, tuple[int, int]]) -> dict:
    """The master playlists and stream.json for the tracks in ``folder``; ``sizes`` is
    the (width, height) of each picture made. Returns what stream.json holds."""
    late = f"{int(what['late'] // 60):02d}:{what['late'] % 60:06.3f}"
    for n, _ in enumerate(what["subtitles"]):
        vtt = folder / f"s{n}.vtt"
        # Which subtitle time the picture's first moment is.
        text = vtt.read_text("utf-8")
        vtt.write_text(text.replace(
            "WEBVTT", f"WEBVTT\nX-TIMESTAMP-MAP=MPEGTS:0,LOCAL:00:{late}", 1), "utf-8")
        whole = int(what["secs"]) + 1
        (folder / f"s{n}.m3u8").write_text(
            f"#EXTM3U\n#EXT-X-VERSION:7\n#EXT-X-TARGETDURATION:{whole}\n#EXT-X-MEDIA-SEQUENCE:0\n"
            f"#EXT-X-PLAYLIST-TYPE:VOD\n#EXTINF:{what['secs']:.3f},\ns{n}.vtt\n#EXT-X-ENDLIST\n")
    frames = folder / "frames.m3u8"
    listed = frames.read_text()
    frames.write_text(listed.replace("#EXT-X-PLAYLIST-TYPE:VOD",
                                     "#EXT-X-PLAYLIST-TYPE:VOD\n#EXT-X-I-FRAMES-ONLY", 1))
    sound = [_rates((folder / f"a{n}.m3u8").read_text()) for n, _ in enumerate(what["audio"])]
    sound_peak = max((p for p, _ in sound), default=0)
    sound_average = max((a for _, a in sound), default=0)

    head = ["#EXTM3U", "#EXT-X-VERSION:7", "#EXT-X-INDEPENDENT-SEGMENTS",
            *_track_lines(what["audio"], what["subtitles"])]
    colours = {"smpte2084": "PQ", "arib-std-b67": "HLG"}.get(what["video"]["transfer"], "SDR")
    qualities, lines = {"hevc": [], "h264": []}, {}
    for name in (n for n in VERSIONS if n in sizes):
        v, (w, h) = VERSIONS[name], sizes[name]
        peak, average = _rates((folder / f"{name}.m3u8").read_text())
        codecs = _codec(folder / f"{name}.mp4") + (",mp4a.40.2" if sound else "")
        lines[name] = (f"#EXT-X-STREAM-INF:BANDWIDTH={peak + sound_peak},"
                       f"AVERAGE-BANDWIDTH={average + sound_average},"
                       f'CODECS="{codecs}",RESOLUTION={w}x{h},'
                       f"VIDEO-RANGE={colours if v['codec'] == 'hevc' else 'SDR'}"
                       + (',AUDIO="sound"' if sound else "")
                       + (',SUBTITLES="words"' if what["subtitles"] else "")
                       + f",CLOSED-CAPTIONS=NONE\n{name}.m3u8")
        label = f"Smaller ({h}p)" if w <= DVD_WIDTH else v["label"]
        qualities[v["codec"]].append(
            {"quality": v["quality"], "label": label, "width": w, "height": h,
             "codecs": codecs, "kbps": (average + sound_average) // 1000})
    w, h = sizes["frames"]
    scrub = (f"#EXT-X-I-FRAME-STREAM-INF:BANDWIDTH={_rates(listed)[0]},"
             f'CODECS="{_codec(folder / "frames.mp4")}",RESOLUTION={w}x{h},URI="frames.m3u8"')
    plain_ones = [name for name in lines if VERSIONS[name]["codec"] == "h264"]
    best = [name for name in lines if name not in plain_ones] or plain_ones
    playlists = {"master": best, "compatible": plain_ones,
                 **{f"only-{VERSIONS[n]['quality']}": [n] for n in best}}
    for playlist, names in playlists.items():
        if names:
            (folder / f"{playlist}.m3u8").write_text(
                "\n".join([*head, *(lines[n] for n in names), scrub]) + "\n", "utf-8")
    plain = lambda rows: [{k: t[k] for k in ("name", "language", "default", "forced")} for t in rows]
    listing = {"v": 1, "secs": round(what["secs"], 3), "hdr": colours != "SDR",
               "qualities": qualities["hevc"] or qualities["h264"], "compatible": qualities["h264"],
               "audio": plain(what["audio"]), "subtitles": plain(what["subtitles"]),
               "bytes": sum(f.stat().st_size for f in folder.iterdir() if f.is_file())}
    (folder / LISTING).write_text(json.dumps(listing, ensure_ascii=False), "utf-8")
    return listing


def _replace(path: Path, text: str) -> None:
    """Write a file someone may be reading: it is the old one or the new one."""
    new = path.with_name(path.name + ".new")
    new.write_text(text, "utf-8")
    os.replace(new, path)


def _ffprobe(path: Path) -> dict:
    tool = _tool("ffprobe")
    if not tool:
        raise StreamError("ffprobe is not installed")
    try:
        done = subprocess.run([tool, "-v", "error", "-print_format", "json", "-show_streams",
                               "-show_format", str(path)], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
        return json.loads(done.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}


class Streams:
    """The streams folder: what is in it, and making what is missing."""

    def __init__(self, root: Path, min_free: int = MIN_FREE_BYTES):
        self.root = Path(root)
        self.min_free = min_free

    # ---- finding one ----------------------------------------------------------

    def folder(self, item: dict) -> Path | None:
        """Where ``item``'s stream is, or would be; None when its file can't be reached."""
        src = (item.get("file") or {}).get("_path")
        try:
            st = os.stat(src) if src else None
        except OSError:
            st = None
        if st is None:
            return None
        key = hashlib.sha1(f"{st.st_size}\0{int(st.st_mtime)}".encode()).hexdigest()[:12]
        return self.root / f"{item.get('shares') or item['id']}-{key}"

    def describe(self, item: dict) -> tuple[str, dict] | None:
        """(key, stream.json) of ``item``'s stream; None while there is none."""
        folder = self.folder(item)
        try:
            listing = json.loads((folder / LISTING).read_text("utf-8")) if folder else None
        except (OSError, ValueError):
            return None
        return (folder.name[-12:], listing) if isinstance(listing, dict) else None

    def one_version(self, item_id: str, key: str, quality: str) -> tuple[list[Path], str | None] | None:
        """The files that make up one version (HEVC, or H.264 where that is the only one)
        with the movie's main soundtrack, for a copy to keep, and that soundtrack's language
        as a file says it; None when there is no such version. ``key`` as in the folder's
        name (a phone copy's name has the same one)."""
        folder = self.root / f"{item_id}-{key}"
        try:
            listing = json.loads((folder / LISTING).read_text("utf-8"))
        except (OSError, ValueError):
            return None
        if not any(q["quality"] == quality for q in listing["qualities"]):
            return None
        main = next((n for n, a in enumerate(listing["audio"]) if a["default"]), 0)
        picture = next((folder / f"{name}.mp4" for name, v in VERSIONS.items()
                        if v["quality"] == quality and (folder / f"{name}.mp4").is_file()), None)
        if picture is None:
            return None
        files = [picture] + ([folder / f"a{main}.mp4"] if listing["audio"] else [])
        code = listing["audio"][main]["language"] if listing["audio"] else None
        spoken = next((long for long, (short, _) in LANGUAGES.items() if short == code), None)
        return (files, spoken) if all(f.is_file() for f in files) else None

    def name_soundtracks(self, item: dict, names: list[str]) -> list[str]:
        """Give the soundtracks of ``item``'s stream these names, in their order (a disc
        seldom says which is the film and which a commentary); returns the old ones."""
        found = self.describe(item)
        if not found:
            raise StreamError("it has no stream")
        folder, listing = self.folder(item), found[1]
        names = [" ".join(re.sub(r'["\x00-\x1f]', " ", n).split()) for n in names]
        if len(names) != len(listing["audio"]):
            raise StreamError(f"it has {len(listing['audio'])} soundtracks, not {len(names)}")
        if not all(names) or len(set(names)) != len(names):
            raise StreamError("every soundtrack needs a name of its own")
        old = [a["name"] for a in listing["audio"]]

        for a, name in zip(listing["audio"], names):
            a["name"] = name
        # All of the tracks' lines, as a stream made today has them.
        tracks = _track_lines(listing["audio"], listing["subtitles"])
        for playlist in [*folder.glob("only-*.m3u8"), folder / "master.m3u8", folder / "compatible.m3u8"]:
            if playlist.is_file():
                lines = playlist.read_text("utf-8").splitlines()
                at = next(n for n, line in enumerate(lines) if line.startswith("#EXT-X-MEDIA:"))
                rest = [line for line in lines[at:] if not line.startswith("#EXT-X-MEDIA:")]
                _replace(playlist, "\n".join([*lines[:at], *tracks, *rest]) + "\n")
        _replace(folder / LISTING, json.dumps(listing, ensure_ascii=False))
        return old

    def file(self, item_id: str, key: str, name: str) -> tuple[Path, str] | None:
        """(path, content type) of a file of a stream, by the names in its address."""
        if not DIR_NAME.match(f"{item_id}-{key}") or not FILE_NAME.match(name):
            return None
        path = self.root / f"{item_id}-{key}" / name
        return (path, TYPES[path.suffix]) if path.is_file() else None

    # ---- making them ----------------------------------------------------------

    @contextmanager
    def alone(self):
        """One maker at a time, whoever started it; StreamError when another runs."""
        self.root.mkdir(parents=True, exist_ok=True)
        # (on this machine's own disk: a network share may not know locks)
        name = hashlib.sha1(str(self.root.resolve()).encode()).hexdigest()[:12]
        with open(Path(tempfile.gettempdir()) / f"homevideo-streams-{name}.lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise StreamError("streams are already being made") from None
            for part in self.root.glob("*.part"):  # cut short last time
                if DIR_NAME.match(part.name[:-5]):
                    shutil.rmtree(part, ignore_errors=True)
            yield

    def making(self) -> list[str]:
        """The items being made right now, whoever makes them: a folder somebody still
        writes to. (Not by asking for ``alone``'s lock, which could turn a maker away.)"""
        out = []
        for part in self.root.glob("*.part"):
            found = DIR_NAME.match(part.name[:-5])
            try:
                if found and time.time() - max(f.stat().st_mtime for f in part.iterdir()) < STILL_SECS:
                    out.append(found[1])
            except (OSError, ValueError):  # (just finished, or nothing in it yet)
                continue
        return out

    def make(self, item: dict, progress=None) -> dict:
        """Make ``item``'s stream (inside ``alone``) and drop the one of an earlier
        file; what stream.json holds, or StreamError. ``progress(fraction)`` is
        called along the way."""
        ffmpeg = _tool("ffmpeg")
        if not ffmpeg:
            raise StreamError("ffmpeg is not installed")
        out = self.folder(item)
        if out is None:
            raise StreamError("the original can't be reached")
        src = Path(item["file"]["_path"])
        what = tracks(_ffprobe(src))
        wanted = versions(what, ffmpeg)
        kbps = sum(v["most"] for v in wanted.values()) + AUDIO_KBPS * len(what["audio"])
        if shutil.disk_usage(self.root).free < self.min_free + what["secs"] * kbps * 1000 / 8:
            raise StreamError("not enough free space")
        part = out.with_name(out.name + ".part")
        shutil.rmtree(part, ignore_errors=True)  # (left by a job that was stopped)
        part.mkdir(exist_ok=True)
        try:
            looked = time.monotonic()

            def watch(done: float) -> None:
                nonlocal looked
                if time.monotonic() - looked >= REPLACED_EVERY:
                    looked = time.monotonic()
                    if self.folder(item) not in (out, None):  # (None: out of reach for now)
                        raise StreamError("the original was replaced meanwhile")
                if progress:
                    progress(done)
            self._run(stream_command(ffmpeg, src, part, what), what["secs"], watch)
            for track in part.glob("*.mp4"):
                start_at_zero(track)
            sizes = {}
            for name in [*wanted, "frames"]:
                made = tracks(_ffprobe(part / f"{name}.mp4"))
                sizes[name] = made["video"]["width"], made["video"]["height"]
                missing = what["video"]["secs"] - made["secs"]
                if name != "frames" and abs(missing) > max(5, what["secs"] / 100):
                    raise StreamError(f"{name} came out {made['secs']:.0f} s long, "
                                      f"not {what['video']['secs']:.0f} s")
            listing = write_playlists(part, what, sizes)
            if self.folder(item) != out:
                raise StreamError("the original was replaced meanwhile")
            os.rename(part, out)
        except BaseException:
            shutil.rmtree(part, ignore_errors=True)
            raise
        for old in self.root.iterdir():
            found = DIR_NAME.match(old.name)
            if found and found[1] == (item.get("shares") or item["id"]) and old != out:
                shutil.rmtree(old, ignore_errors=True)
        return listing

    @staticmethod
    def _run(cmd: list[str], secs: float, progress) -> None:
        # (stderr to a file: a damaged film can fill a pipe nobody reads yet; "nice":
        # this takes hours and the site runs on the same machine)
        with tempfile.TemporaryFile("w+", errors="replace") as log:
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=log,
                                    stdin=subprocess.DEVNULL, text=True,
                                    preexec_fn=lambda: os.nice(10))
            try:
                for line in proc.stdout:
                    if progress and line.startswith("out_time_us="):
                        try:
                            progress(max(0.0, min(1.0, int(line.split("=", 1)[1]) / 1e6 / secs)))
                        except ValueError:
                            continue
                code = proc.wait()
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
            log.seek(0)
            err = log.read().strip().splitlines()
        if code != 0:
            raise StreamError("ffmpeg failed: " + (err or ["no reason given"])[-1])

    def drop_gone(self, known: set[str]) -> list[str]:
        """Remove the streams of items that are no longer in the library. An extra goes
        with its movie, or by itself when the movie still has others (with none at all,
        its folder may only be out of reach). Without a single movie, or a single
        episode, that whole half of the library is only missing: its streams stay."""
        gone = []
        halves = {item_id[0] for item_id in known}
        with_extras = {movie_of(item_id) for item_id in known}
        for folder in self.root.iterdir():
            found = DIR_NAME.match(folder.name)
            movie = movie_of(found[1]) if found else None
            if found and (movie or found[1])[0] not in halves:
                continue
            if found and found[1] not in known and (movie not in known or movie in with_extras):
                shutil.rmtree(folder, ignore_errors=True)
                gone.append(found[1])
        return gone


def make_all(media, streams: Streams, only: list[str] | None = None, window: str | None = None,
             say=print, clock=time.localtime) -> dict:
    """``make-streams``: the movies without a stream, one after the other, newest first,
    then the episodes of the series, newest series first, then the extras of the movies'
    discs; first all of these that are of a DVD's size, which take minutes, then the
    others, which take hours (or just the items ``only`` names, in that order). Starts
    none outside ``window``. Counts.

    It runs for hours, and a new version of the site may be checked out under it
    (scripts/deploy-site.sh doesn't wait for it): import nothing for the first time
    once it is making something."""
    from .photos import in_window, parse_window
    span = parse_window(window) if window else None

    def listed() -> list[dict]:
        media.refresh(force=True)
        if only:
            found = [media.item(i) for i in only]
            if None in found:
                raise StreamError(f"no such item: {only[found.index(None)]}")
            return found
        movies = sorted(media.movies.values(), key=lambda m: m.get("added") or "", reverse=True)
        shows = sorted(media.series.values(), key=lambda s: s.get("added") or "", reverse=True)
        episodes = [e for s in shows for e in media.episodes_of(s["id"])]
        every = movies + [e for e in episodes if not e.get("shares")] \
            + [x for m in movies for x in media.extras_of(m["id"])]
        return sorted(every, key=lambda i: (_width(i["file"].get("resolution")) or DVD_WIDTH + 1) > DVD_WIDTH)

    counts = {"made": 0, "ready": 0, "failed": 0, "left": 0}
    todo = listed()
    with streams.alone():
        # (an empty library is more likely a mistake, such as a Radarr that was set up
        # again, than wanted, and these took hours to make)
        if not only and todo and not media.error:
            for item_id in streams.drop_gone({i["id"] for i in todo}):
                say(f"{item_id}: no longer in the library, its stream is removed")
        settled = {i["id"] for i in todo if streams.describe(i)}  # nothing more to do
        counts["ready"] = len(settled)
        while waiting := [i for i in todo if i["id"] not in settled]:
            if not in_window(span, clock()):
                counts["left"] = len(waiting)
                break
            item = waiting[0]
            settled.add(item["id"])
            if streams.describe(item):  # (the NAS may have missed the first look)
                counts["ready"] += 1
                continue
            _make_one(item, streams, counts, say)
            # A movie that came in meanwhile goes before the others of its size. What
            # this look misses stays on the list: a folder may be out of reach for once.
            if not only:
                now = listed()
                seen = {i["id"] for i in now}
                todo = now + [i for i in todo if i["id"] not in seen]
    return counts


def _make_one(item: dict, streams: Streams, counts: dict, say) -> None:
    began, told = time.monotonic(), 0.0

    def progress(done: float):
        nonlocal told
        if done - told >= 0.1:
            told = done
            say(f"{item['id']}: {done:.0%}")
    say(f"{item['id']}: making {item['title']}")
    try:
        listing = streams.make(item, progress)
    except (StreamError, OSError) as exc:
        counts["failed"] += 1
        say(f"{item['id']}: {exc}")
        return
    counts["made"] += 1
    took = time.monotonic() - began
    say(f"{item['id']}: done in {took / 60:.1f} min ({listing['secs'] / max(took, 1):.1f}x), "
        f"{listing['bytes'] / 1e9:.2f} GB")
