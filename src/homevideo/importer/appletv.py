"""How a video becomes a file that Apple's players, a TV included, can play.

MP4 with H.264 or HEVC video, AAC, AC-3 or E-AC-3 sound, text subtitles, and its index in front.

  - The video is copied as it is, HEVC under the name Apple wants (hvc1; dvh1 for Dolby Vision
    profile 5, which has no HDR10 below it). What those players can't decode (a DVD's MPEG-2,
    VC-1, H.264 High 10) isn't `playable` in the plan, and `convert_args` makes good H.264 of it.
  - AAC, AC-3 and E-AC-3 sound is copied. Anything else becomes E-AC-3 (7.1 is folded to 5.1)
    or, up to two channels, AAC. With KEEP_ORIGINAL_AUDIO the original stays too, behind it.
  - Text subtitles go in as text. Pictures can't: `save_image_subs` keeps them beside the
    uploads, and reading.py makes text of them.

`plan` says what to do with a file, `ffmpeg_args` is the command for it, `verify` looks at
what came out.
"""
from __future__ import annotations

import functools
import json
import statistics
import struct
import subprocess
from collections.abc import Collection
from pathlib import Path

KEEP_ORIGINAL_AUDIO = False  # (both of these: importer.set_up)
IMAGE_SUBS_DIR = Path("image-subs")
CRF = "17"  # how good the H.264 is
LONGEST = 4 * 3600  # seconds for one ffmpeg over a whole film

PLAYABLE_AUDIO = {"aac", "ac3", "eac3"}
TEXT_SUBS = {"subrip", "ass", "ssa", "webvtt", "mov_text", "text"}
IMAGE_SUBS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub"}

# ISO 639-1 and English names -> ISO 639-2/B (what MP4 language tags use).
LANGS = {
    "en": "eng", "eng": "eng", "english": "eng", "de": "ger", "ger": "ger", "deu": "ger",
    "german": "ger", "fr": "fre", "fre": "fre", "fra": "fre", "french": "fre",
    "es": "spa", "spa": "spa", "spanish": "spa", "esp": "spa", "it": "ita", "ita": "ita",
    "italian": "ita", "pt": "por", "por": "por", "portuguese": "por", "pob": "por",
    "nl": "dut", "dut": "dut", "nld": "dut", "dutch": "dut", "pl": "pol", "pol": "pol",
    "polish": "pol", "ru": "rus", "rus": "rus", "russian": "rus", "ja": "jpn", "jpn": "jpn",
    "japanese": "jpn", "zh": "chi", "chi": "chi", "zho": "chi", "chinese": "chi",
    "ko": "kor", "kor": "kor", "korean": "kor", "sv": "swe", "swe": "swe", "swedish": "swe",
    "da": "dan", "dan": "dan", "danish": "dan", "no": "nor", "nor": "nor", "nob": "nor",
    "norwegian": "nor", "fi": "fin", "fin": "fin", "finnish": "fin", "he": "heb",
    "heb": "heb", "hebrew": "heb", "ar": "ara", "ara": "ara", "arabic": "ara",
    "hin": "hin", "hindi": "hin", "tr": "tur", "tur": "tur", "turkish": "tur",
    "el": "gre", "gre": "gre", "ell": "gre", "greek": "gre", "cs": "cze", "cze": "cze",
    "ces": "cze", "czech": "cze", "hu": "hun", "hun": "hun", "hungarian": "hun",
    "ro": "rum", "rum": "rum", "ron": "rum", "romanian": "rum", "uk": "ukr", "ukr": "ukr",
    "ukrainian": "ukr", "vi": "vie", "vie": "vie", "vietnamese": "vie", "th": "tha",
    "tha": "tha", "thai": "tha", "id": "ind", "ind": "ind", "indonesian": "ind",
}


def probe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format",
         "-show_streams", str(path)], capture_output=True, text=True, timeout=300)
    if out.returncode != 0:
        raise ValueError(f"ffprobe could not read {path.name}: {out.stderr.strip()[:200]}")
    return json.loads(out.stdout)


def moov_first(path: Path) -> bool:
    """True if the MP4/MOV 'moov' box comes before 'mdat' (faststart)."""
    with path.open("rb") as f:
        pos, size = 0, path.stat().st_size
        while pos < size:
            f.seek(pos)
            head = f.read(16)
            if len(head) < 8:
                return False
            box_size, kind = struct.unpack(">I4s", head[:8])
            if box_size == 1:
                box_size = struct.unpack(">Q", head[8:16])[0]
            elif box_size == 0:
                box_size = size - pos
            if kind == b"moov":
                return True
            if kind == b"mdat":
                return False
            if box_size < 8:
                return False
            pos += box_size
    return False


def dovi_profile(stream: dict) -> int | None:
    for sd in stream.get("side_data_list", []) or []:
        if "DOVI" in (sd.get("side_data_type") or ""):
            return int(sd.get("dv_profile", -1))
    return None


def lang_of(track: Path) -> str | None:
    """The language of a file that `save_image_subs` wrote, such as 01.3.fre.forced.sup."""
    return next((LANGS[t] for t in reversed(track.name.lower().split(".")) if t in LANGS), None)


def perhaps_twice(info: dict) -> list[tuple[int, int]]:
    """Pairs of soundtracks that may well be the same sound: (one that Apple TV can't play, or
    that is inside another; the one that would do). `soundtracks.copies` listens to them."""
    auds = [s for s in info["streams"] if s.get("codec_type") == "audio"]
    lang = {a["index"]: (a.get("tags") or {}).get("language") for a in auds}
    pairs = []
    for n, a in enumerate(auds):
        # A Blu-ray's DTS-HD track is followed by the plain DTS inside it.
        before = auds[n - 1] if n else {}
        if a.get("codec_name") == before.get("codec_name") == "dts" and lang[a["index"]] == lang[before["index"]] \
                and (before.get("profile") or "").startswith("DTS-HD") and not (a.get("profile") or "").startswith("DTS-HD"):
            pairs.append((a["index"], before["index"]))
        # Beside a TrueHD track there is mostly an AC-3 one. (Only for surround: beside a mono or
        # stereo soundtrack, a playable track in the same language may well be a commentary.)
        if a.get("codec_name") not in PLAYABLE_AUDIO and int(a.get("channels") or 2) >= 6:
            pairs += [(a["index"], b["index"]) for b in auds if b.get("codec_name") in PLAYABLE_AUDIO
                      and lang[b["index"]] == lang[a["index"]] and int(b.get("channels") or 2) >= 6]
    return pairs


def plan(info: dict, same: Collection[tuple[int, int]] = ()) -> dict:
    """What to do with a video, from what `probe` says about it. ``same``: the pairs of
    `perhaps_twice` that are the same sound; without that, every soundtrack stays."""
    streams = info.get("streams", [])
    v = next(s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic"))
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    subs = [s for s in streams if s.get("codec_type") == "subtitle"]
    codec, prof, pix = v.get("codec_name"), v.get("profile") or "", v.get("pix_fmt") or ""
    vtag, playable, notes = None, False, []
    if codec == "h264":
        vtag, playable = "avc1", not ("10" in prof or "4:2:2" in prof or "4:4:4" in prof or "10le" in pix)
    elif codec == "hevc":
        playable = prof in ("Main", "Main 10") and pix in ("yuv420p", "yuv420p10le")
        dolby = dovi_profile(v)
        vtag = "dvh1" if dolby == 5 else "hvc1"
        if dolby == 7:
            notes.append("Dolby Vision profile 7 (two layers): an Apple TV may play only the HDR10 in it, or nothing")
    if not playable:
        notes.append(f"{codec} video ({prof or 'no profile'}, {pix}) becomes H.264")

    audio_plan = []  # (stream index, "copy" | "eac3" | "aac" | "keep", channels, lang)
    kind = {a["index"]: a.get("codec_name") for a in auds}
    for a in auds:
        codec, ch = a.get("codec_name"), int(a.get("channels") or 2)
        lang = (a.get("tags") or {}).get("language")
        stand_ins = {kind[b] for x, b in same if x == a["index"]}
        if "dts" in stand_ins:  # (it is inside the DTS-HD one before it)
            continue
        if codec in PLAYABLE_AUDIO:
            audio_plan.append((a["index"], "copy", ch, lang))
            continue
        if not stand_ins:
            audio_plan.append((a["index"], "eac3" if ch > 2 else "aac", ch, lang))
        if KEEP_ORIGINAL_AUDIO:
            audio_plan.append((a["index"], "keep", ch, lang))
    # Apple's Audio menu leaves AC-3 soundtracks out (tried in the iPhone simulator, December
    # 2026), so with more than one soundtrack an AC-3 one could never be chosen, or gone back to.
    ac3 = {a["index"] for a in auds if a.get("codec_name") == "ac3"}
    if len(audio_plan) > 1:
        audio_plan = [(idx, ("eac3" if ch > 2 else "aac") if how == "copy" and idx in ac3 else how, ch, lang)
                      for idx, how, ch, lang in audio_plan]
    if not auds:
        notes.append("no sound")

    text_subs = [s for s in subs if s.get("codec_name") in TEXT_SUBS]
    image_subs = [s for s in subs if s.get("codec_name") in IMAGE_SUBS]
    if len(text_subs) + len(image_subs) < len(subs):
        notes.append(f"{len(subs) - len(text_subs) - len(image_subs)} subtitle tracks of an unknown kind left out")
    return {"video": v, "vtag": vtag, "playable": playable, "audio": audio_plan,
            "ac3": [i for i, how, _, _ in audio_plan if how in ("eac3", "aac") and i in ac3],
            "text_subs": text_subs, "image_subs": image_subs, "notes": notes,
            "duration": float(info.get("format", {}).get("duration") or 0)}


def plan_again(info: dict) -> dict:
    """The same for a video that was made here before: each soundtrack stays, once. (`plan` would
    make another copy of a DTS one that has its playable copy beside it.)"""
    p = plan(info)
    how = {idx: how for idx, how, _, _ in p["audio"] if idx in p["ac3"]}
    p["audio"] = [(s["index"], how.get(s["index"], "copy" if s.get("codec_name") in PLAYABLE_AUDIO else "keep"),
                   int(s.get("channels") or 2), (s.get("tags") or {}).get("language"))
                  for s in info["streams"] if s.get("codec_type") == "audio"]
    return p


def text_names(p: dict) -> dict[int, str]:
    """The names that a plan's text subtitles have already. (ffmpeg's own word for all of them isn't one.)"""
    called = {s["index"]: (s.get("tags") or {}).get("handler_name") for s in p["text_subs"]}
    return {index: name for index, name in called.items() if name and name != "SubtitleHandler"}


def shown_to_all(s: dict, name: str = "") -> bool:
    """Whether text subtitles are the few that everybody sees who hears the film in their language.
    (An MP4's own mark for it doesn't come back from ffprobe, so the name that went in with it counts.)"""
    return bool((s.get("disposition") or {}).get("forced")) or "(forced)" in name


def save_image_subs(video: Path, p: dict, item_name: str) -> list[Path]:
    """Copy image subtitle tracks out before the MKV goes away. Raises if that fails."""
    args, outs = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(video)], []
    for i, s in enumerate(p["image_subs"]):
        lang = (s.get("tags") or {}).get("language") or "und"
        forced = ".forced" if s.get("disposition", {}).get("forced") else ""
        d = IMAGE_SUBS_DIR / item_name
        d.mkdir(parents=True, exist_ok=True)
        ext = "sup" if s["codec_name"] == "hdmv_pgs_subtitle" else "mks"
        out = d / f"{video.stem}.{i}.{lang}{forced}.{ext}"
        args += ["-map", f"0:{s['index']}", "-c", "copy", "-f", "sup" if ext == "sup" else "matroska", str(out)]
        outs.append(out)
    # (one pass for all of them: a disc has a dozen, in a file of tens of GB)
    r = subprocess.run(args, capture_output=True, text=True, timeout=LONGEST)
    if r.returncode != 0:
        raise RuntimeError(f"couldn't save the picture subtitles: {r.stderr.strip()[-300:]}")
    return outs


# How every MP4 is laid out: the index first, and sound and picture in half-second blocks.
# ffmpeg's own way, a scrap per frame, made a 22 GB Blu-ray remux that an iPhone could
# scrub but never play (it read on and on for a place to start), with a 32 MB index.
LAYOUT = ["-movflags", "+faststart", "-chunk_duration", "500000"]


# How many samples a packet of sound can hold.
PACKETS = (40, 80, 160, 256, 512, 768, 1024, 1536, 2048, 4096)


def packet_samples(video: Path, index: int) -> tuple[int, int] | None:
    """(samples in each packet of a soundtrack, samples in a second), or None if its
    packets aren't all alike."""
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", str(index), "-read_intervals", "%+30",
                        "-show_entries", "stream=sample_rate:packet=pts_time", "-of", "json", str(video)],
                       capture_output=True, text=True, timeout=300)
    try:
        info = json.loads(r.stdout)
        rate = int(info["streams"][0]["sample_rate"])
        at = [float(x["pts_time"]) for x in info["packets"]]
        n = min(len(at) // 3, 400)  # (the middle one of many stretches: a gap spoils only a few)
        each = statistics.median((b - a) * rate / n for a, b in zip(at, at[n:]))
    except (ValueError, KeyError, IndexError, ZeroDivisionError, statistics.StatisticsError):
        return None
    near = min(PACKETS, key=lambda n: abs(n - each))
    return (near, rate) if len(at) >= 50 and abs(near - each) < near * 0.01 else None


@functools.lru_cache
def counts_first() -> bool:
    """Whether this ffmpeg has to be told to count in the new time base before it works out a
    time (8 and later: without that, whole milliseconds come out again)."""
    return "prescale" in subprocess.run(["ffmpeg", "-hide_banner", "-h", "bsf=setts"], capture_output=True, text=True, timeout=60).stdout


def even_timing(samples: int, rate: int | None = None) -> str:
    """Matroska keeps times in whole milliseconds, so copied packets come out some a little
    longer and some a little shorter, and MP4 then lists every one by itself: with a few
    lossless soundtracks that made an index of 58 MB, and Apple's player never started. Each
    packet is put right after the one before, unless its own time is 20 ms or more away (a gap
    in the sound), so that it can't drift from the picture. ``rate``: for a copied track,
    whose times aren't counted in samples yet."""
    real, after = "round(PTS*TB*SR)", f"PREV_OUTPTS+{samples}"
    ts = f"if(eq(N,0),{real},if(lt(abs({real}-({after})),SR/50),{after},{real}))"
    return f"setts=ts='{ts}':duration={samples}" + (f":time_base=1/{rate}{':prescale=1' if counts_first() else ''}" if rate else "")


def old_colors(v: dict) -> tuple[str, str, str] | None:
    """What an old video means by not naming its colors: (primaries, transfer, matrix). Apple's player
    takes it for HD's, a little too strong. Whatever names at least its matrix knows better."""
    if v.get("color_space", "unknown") != "unknown" or not 0 < v.get("height", 0) <= 576:
        return None
    old = "bt470bg" if v["height"] == 576 else "smpte170m"
    return old, "smpte170m", old


def ffmpeg_args(video: Path, p: dict, out: Path) -> list[str]:
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y"]
    for idx in p["ac3"]:  # (or ffmpeg squeezes loud and quiet together while it decodes)
        args += [f"-drc_scale:{idx}", "0"]
    args += ["-i", str(video)]
    read = p.get("read") or []  # (reading.Track: subtitles that were pictures)
    for t in read:
        args += ["-i", str(t.file)]
    args += ["-map", f"0:{p['video']['index']}", "-c:v", "copy"]
    if p["vtag"]:
        args += ["-tag:v", p["vtag"]]
    if p.get("colors"):  # (for a new file: in the MP4, and in H.264 that is only copied)
        args += [x for name, c in zip(("-color_primaries", "-color_trc", "-colorspace"), p["colors"]) for x in (name, c)]
        if p["video"].get("codec_name") == "h264":
            one, two, three = ({"bt470bg": 5, "smpte170m": 6}[c] for c in p["colors"])
            args += ["-bsf:v", f"h264_metadata=colour_primaries={one}:transfer_characteristics={two}:matrix_coefficients={three}"]
    out_a = 0
    for idx, how, ch, lang in p["audio"]:
        args += ["-map", f"0:{idx}"]
        if how == "copy" or how == "keep":
            args += [f"-c:a:{out_a}", "copy"]
        elif how == "eac3":
            args += [f"-c:a:{out_a}", "eac3", f"-b:a:{out_a}", "640k"]
            if ch > 6:
                args += [f"-ac:a:{out_a}", "6"]
        else:
            args += [f"-c:a:{out_a}", "aac", f"-b:a:{out_a}", "192k"]
        packets = {"eac3": (1536,), "aac": (1024,)}.get(how) or packet_samples(video, idx)
        if packets:
            args += [f"-bsf:a:{out_a}", even_timing(*packets)]
        name, commentary, _ = p["names"][out_a] if p.get("names") else (None, False, None)
        args += [f"-disposition:a:{out_a}", "default" if out_a == 0 else "comment" if commentary else "0"]
        if name:
            args += [f"-metadata:s:a:{out_a}", f"handler_name={name}"]
        out_a += 1
    out_s = 0
    for n, t in enumerate(read, start=1):
        args += ["-map", f"{n}:0", f"-c:s:{out_s}", "mov_text", f"-metadata:s:s:{out_s}", f"language={t.lang}",
                 f"-metadata:s:s:{out_s}", f"handler_name={t.name}",
                 f"-disposition:s:{out_s}", "forced" if t.forced else "hearing_impaired" if t.sdh else "0"]
        out_s += 1
    for s in p["text_subs"]:
        name = p.get("text_names", {}).get(s["index"], "")
        if name:
            args += [f"-metadata:s:s:{out_s}", f"handler_name={name}"]
        args += ["-map", f"0:{s['index']}", f"-c:s:{out_s}", "mov_text",
                 f"-disposition:s:{out_s}", "forced" if shown_to_all(s, name) else "hearing_impaired" if " SDH" in name else "0"]
        out_s += 1
    if p.get("names") or p.get("text_names") or read:  # (room in the index for soundtracks.mark, which takes it out again)
        args += ["-metadata", "comment=" + "." * 4000]
    args += ["-map_metadata", "0", "-map_chapters", "0", *LAYOUT,
             "-strict", "experimental", "-f", "mp4", str(out)]
    return args


def verify(out: Path, p: dict) -> None:
    info = probe(out)
    st = info.get("streams", [])
    got = {t: sum(1 for s in st if s.get("codec_type") == t) for t in ("video", "audio", "subtitle")}
    want_a = len(p["audio"])
    want_s = len(p["text_subs"]) + len(p.get("read") or [])
    if got["video"] < 1 or got["audio"] != want_a or got["subtitle"] != want_s:
        raise RuntimeError(f"stream count mismatch: got {got}, wanted 1 video, {want_a} audio, {want_s} subtitle")
    dur = float(info.get("format", {}).get("duration") or 0)
    if p["duration"] and abs(dur - p["duration"]) > max(2.0, p["duration"] * 0.002):
        raise RuntimeError(f"duration changed: {p['duration']:.1f}s -> {dur:.1f}s")
    for s in st:
        if s.get("codec_type") == "audio" and s.get("codec_name") not in PLAYABLE_AUDIO and not KEEP_ORIGINAL_AUDIO:
            raise RuntimeError(f"unplayable audio {s.get('codec_name')} left in output")
    if not moov_first(out):
        raise RuntimeError("moov is not at the front")


def film_on_a_dvd(src: Path, v: dict, length: float) -> bool:
    """An American DVD says 29.97 pictures a second, but a film on it has its own 23.976, some
    marked to be shown a little longer. Counted at five places: a video shot at 29.97 isn't one."""
    if v.get("codec_name") != "mpeg2video" or v.get("r_frame_rate") != "30000/1001" or length < 60:
        return False
    for n in range(5):
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", str(v["index"]), "-read_intervals",
                            f"{length * (n + 0.5) / 5:.1f}%+10", "-show_entries", "packet=pts_time", "-of", "csv=p=0", str(src)],
                           capture_output=True, text=True, timeout=300)
        at = sorted(float(x.strip(",")) for x in r.stdout.split() if x.strip(",") != "N/A")
        if len(at) < 100 or abs((len(at) - 1) / (at[-1] - at[0]) - 24000 / 1001) > 0.6:
            return False
    return True


def convert_args(src: Path, p: dict, out: Path) -> list[str]:
    """appletv's command with the video converted instead of copied."""
    v, colors = p["video"], old_colors(p["video"])
    args = ffmpeg_args(src, p | {"vtag": "avc1", "colors": colors}, out)
    dvd = v.get("codec_name") == "mpeg2video" and v["height"] <= 576
    steps = [] if v.get("field_order", "progressive") in ("progressive", "unknown") \
        else ["bwdif=mode=send_frame:deint=interlaced"]
    if film_on_a_dvd(src, v, p["duration"]):
        steps.append("fps=24000/1001:round=near")  # (or every fourth picture is shown twice)
    steps.append("format=yuv420p")
    if colors:  # (ffmpeg 8 goes by what the pictures say, not by the options for the file)
        steps.append("setparams=color_primaries={}:color_trc={}:colorspace={}".format(*colors))
    at = args.index("-c:v")
    # (sync-lookahead=0 and one thread to read with: 20 to 36 MB less for a Blu-ray, the same file to the byte)
    args[at:at + 2] = ["-c:v", "libx264", "-preset", "slow" if dvd else "fast", "-crf", CRF, "-x264-params", "sync-lookahead=0",
                       "-vf", ",".join(steps)]
    first = args.index("-i")
    args[first:first] = ["-threads:v", "1"]
    return args


def repeated_audio(src: Path, info: dict) -> set[int]:
    """Audio tracks that are, byte for byte, one before them in the same language
    (a disc gives every extra as many tracks as the movie, all the same sound)."""
    r = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(src), "-map", "0:a", "-c", "copy",
                        "-f", "streamhash", "-hash", "md5", "-"], capture_output=True, text=True, timeout=LONGEST)
    sums = [line.split("=")[1] for line in r.stdout.splitlines() if "=" in line]
    audio = [s for s in info["streams"] if s["codec_type"] == "audio"]
    if r.returncode or len(sums) != len(audio):
        return set()
    seen, again = set(), set()
    for s, md5 in zip(audio, sums):
        key = (md5, (s.get("tags") or {}).get("language"))
        if key in seen:
            again.add(s["index"])
        seen.add(key)
    return again
