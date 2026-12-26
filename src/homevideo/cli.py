"""Split digitized home-video tapes into clips with metadata.

``homevideo split TAPE [TAPE ...]`` cuts one or a few tapes.
``homevideo batch TAPES_DIR -o OUT`` runs a whole archive, resumably.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .detect import Scene, detect_scenes, merge_short_scenes
from .probe import ProbeResult, probe
from .split import MODES, clip_extension, cut_clip, resolve_mode

CSV_FIELDS = [
    "index",
    "file",
    "start",
    "end",
    "duration",
    "start_timecode",
    "end_timecode",
    "recorded_at",
    "recorded_at_source",
    "ocr_text",
    "recorded_at_confidence",
    "recorded_at_seconds",
    "date_readings",
    "event",
    "title",
    "description",
    "location",
    "people",
]


@dataclass
class ClipRecord:
    index: int
    file: str | None
    start: float
    end: float
    duration: float
    start_timecode: str
    end_timecode: str
    # Wall-clock recording time, when the source can tell us. Null for now on
    # most digitized tapes; see README for how this gets filled in later.
    recorded_at: str | None = None
    # Where recorded_at came from: "dv-timestamp" (stamped in the DV stream),
    # "on-screen" (read off the picture) or "manual". Null when unknown.
    recorded_at_source: str | None = None
    # Date-time stamped in the DV stream at the start of the clip, as found.
    # On tapes digitized from analog this is the capture clock, not the
    # shooting date, so it only becomes recorded_at when it predates the file.
    dv_timestamp: str | None = None
    # Still frames of this clip, relative to the tape's output folder.
    keyframes: list[str] = field(default_factory=list)


def seconds_to_timecode(seconds: float) -> str:
    """Format seconds as HH:MM:SS.mmm."""
    ms = round(seconds * 1000)
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d}.{ms:03d}"


def build_records(scenes: list[Scene], stem: str, ext: str | None) -> list[ClipRecord]:
    records = []
    for i, scene in enumerate(scenes, start=1):
        records.append(
            ClipRecord(
                index=i,
                file=f"{stem}_clip{i:03d}{ext}" if ext else None,
                start=round(scene.start, 3),
                end=round(scene.end, 3),
                duration=round(scene.duration, 3),
                start_timecode=seconds_to_timecode(scene.start),
                end_timecode=seconds_to_timecode(scene.end),
            )
        )
    return records


def write_sidecars(
    out_dir: Path,
    info: ProbeResult,
    mode: str,
    args: argparse.Namespace,
    records: list[ClipRecord],
    extra: dict | None = None,
) -> None:
    manifest = {
        "tool": f"homevideo {__version__}",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": {
            "file": info.path.name,
            "path": str(info.path.resolve()),
            "duration": round(info.duration, 3),
            "video_codec": info.video_codec,
            "fps": info.fps,
            "width": info.width,
            "height": info.height,
            "has_audio": info.has_audio,
            "creation_time": info.creation_time,
            "timecode": info.timecode,
            "tags": info.tags,
        },
        "settings": {
            "mode": mode,
            "threshold": args.threshold,
            "min_clip_seconds": args.min_clip_seconds,
        },
        "clips": [asdict(r) for r in records],
    }
    manifest.update(extra or {})
    # Replace the files in one step so a reader never sees half a manifest.
    tmp = out_dir / "clips.json.part"
    tmp.write_text(json.dumps(manifest, indent=2) + "\n")
    tmp.replace(out_dir / "clips.json")
    write_csv(out_dir, manifest["clips"])


def write_csv(out_dir: Path, clips: list[dict]) -> None:
    """clips.csv: the clips list, flat. Fields a clip lacks are left empty."""
    tmp = out_dir / "clips.csv.part"
    with tmp.open("w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for clip in clips:
            row = {
                k: json.dumps(clip[k]) if isinstance(clip.get(k), (list, dict)) else clip.get(k)
                for k in CSV_FIELDS
            }
            if isinstance(clip.get("people"), list):
                row["people"] = ", ".join(clip["people"])
            writer.writerow(row)
    tmp.replace(out_dir / "clips.csv")


def check_output_owner(out_dir: Path, source: Path) -> None:
    """Refuse to write into a folder that holds another tape's clips."""
    manifest = out_dir / "clips.json"
    if not manifest.exists():
        return
    try:
        owner = json.loads(manifest.read_text())["source"]["path"]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError(f"{out_dir} has an unreadable clips.json; move it aside first")
    if Path(owner) != source.resolve():
        raise RuntimeError(f"{out_dir} already holds clips from {owner}; use a different --out")


def find_stem_collisions(inputs: list[Path]) -> set[Path]:
    """Inputs whose output folder name would clash with another input's."""
    by_stem: dict[str, set[Path]] = {}
    for path in inputs:
        by_stem.setdefault(path.stem, set()).add(path.resolve())
    return {p for paths in by_stem.values() if len(paths) > 1 for p in paths}


def process_tape(source: Path, args: argparse.Namespace) -> Path:
    info = probe(source)
    if info.video_codec is None:
        raise RuntimeError(f"{source} has no video stream")
    mode = resolve_mode(args.mode, info)
    out_dir = Path(args.out) / source.stem
    check_output_owner(out_dir, source)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"[{source.name}] {info.video_codec}, {info.duration:.1f}s, mode={mode}")
    scenes = detect_scenes(source, threshold=args.threshold)
    if not scenes:  # no cuts found: the whole tape is one clip
        scenes = [Scene(0.0, info.duration)]
    scenes = merge_short_scenes(scenes, args.min_clip_seconds)
    # Detection can stop a frame short of the container duration; keep the tail.
    if info.duration > scenes[-1].end:
        scenes[-1] = Scene(scenes[-1].start, info.duration)
    print(f"[{source.name}] {len(scenes)} clip(s)")

    ext = None if args.dry_run else clip_extension(mode, source)
    records = build_records(scenes, source.stem, ext)

    if not args.dry_run:
        for rec in records:
            dest = out_dir / rec.file
            cut_clip(
                source,
                dest,
                rec.start,
                rec.end,
                mode,
                metadata={
                    "title": f"{source.stem} clip {rec.index}",
                    "comment": f"From {source.name} at {rec.start_timecode}-{rec.end_timecode}",
                },
                crf=args.crf,
            )
            print(f"  {rec.file}  {rec.start_timecode} -> {rec.end_timecode}")

    write_sidecars(out_dir, info, mode, args, records)
    return out_dir


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="homevideo", description=__doc__)
    parser.add_argument("--version", action="version", version=f"homevideo {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sp = sub.add_parser("split", help="split tapes into scene clips + metadata sidecars")
    sp.add_argument("inputs", nargs="+", type=Path, help="digitized tape files")
    sp.add_argument("-o", "--out", default="clips", help="output folder (default: ./clips)")
    sp.add_argument(
        "--mode",
        choices=MODES,
        default="auto",
        help="copy = no re-encode; reencode = H.264 MP4; auto = copy for DV-style "
        "intra-only sources, reencode otherwise (default)",
    )
    sp.add_argument(
        "--threshold",
        type=float,
        default=27.0,
        help="scene-change sensitivity; lower finds more cuts (default: 27)",
    )
    sp.add_argument(
        "--min-clip-seconds",
        type=float,
        default=2.0,
        help="merge clips shorter than this into the more similar neighbour (default: 2)",
    )
    sp.add_argument("--crf", type=int, default=18, help="x264 quality for reencode (default: 18)")
    sp.add_argument(
        "--dry-run",
        action="store_true",
        help="detect scenes and write clips.json/csv without cutting files",
    )

    bp = sub.add_parser(
        "batch",
        help="index and cut a whole folder of tapes; safe to stop and re-run",
    )
    bp.add_argument("inputs", nargs="+", type=Path, help="tape files or folders of tapes")
    bp.add_argument("-o", "--out", required=True, type=Path,
                    help="output folder, outside the tape folder")
    bp.add_argument("--stages", default="index,clips",
                    help="comma-separated: index (cut lists, stills, contact sheets, DV dates) "
                    "and/or clips (cut the video). Default: index,clips")
    bp.add_argument("--mode", choices=("copy", "reencode"), default="reencode",
                    help="reencode = H.264 MP4 viewing copies (default); copy = lossless")
    bp.add_argument("--threshold", type=float, default=27.0)
    bp.add_argument("--min-clip-seconds", type=float, default=2.0)
    bp.add_argument("--crf", type=int, default=18)
    bp.add_argument("--preset", default="medium", help="x264 preset (default: medium)")
    bp.add_argument("--clips-out", type=Path, default=None,
                    help="write clip files (and a copy of the sidecars) under this folder "
                    "instead of --out, e.g. a network share; cut lists and stills stay in --out")
    bp.add_argument("--skip-unindexed", action="store_true",
                    help="clips stage: pass over tapes whose index is not finished yet")
    bp.add_argument("--jobs", type=int, default=2,
                    help="tapes indexed at once, and clips cut at once (default: 2)")

    dp = sub.add_parser("dates", help="read on-screen camcorder dates from an existing batch index")
    dp.add_argument("inputs", nargs="+", type=Path, help="indexed tape output folders")
    dp.add_argument("--out", type=Path, help="write sidecars under OTHER_ROOT/<tape> instead")
    dp.add_argument("--sample-interval", type=float, default=5.0,
                    help="seconds between OCR samples (default: 5; smaller catches briefer overlays)")

    cp = sub.add_parser("score", help="check a cut list against hand-timed reference events")
    cp.add_argument("clips", type=Path, help="a clips.json")
    cp.add_argument("reference", type=Path, help="reference events, e.g. reference/example.events.json")
    cp.add_argument("--tolerance", type=float, default=None,
                    help="seconds a cut may be off (default: the reference file's value)")

    ep = sub.add_parser("events", help="copy events.json (titles, descriptions) onto the clips")
    ep.add_argument("tape_dirs", nargs="+", type=Path, help="tape output folders")

    vp = sub.add_parser("move-clips",
                        help="move edge clips to the neighbouring event (from the family site)")
    vp.add_argument("out_root", type=Path, help="the batch output folder")
    vp.add_argument("--moves", type=Path, default=None, metavar="FILE",
                    help="moves from `python -m homevideo.site export-clip-moves`")
    vp.add_argument("--faces", type=Path, default=None, metavar="DB",
                    help="faces.db: move the clip's faces and face tracks with it")
    vp.add_argument("--media-root", type=Path, default=None,
                    help="where the scene videos are, as the family site sees them")
    vp.add_argument("--record", type=Path, default=None, metavar="FILE",
                    help="write what changed here (needed to undo)")
    vp.add_argument("--undo", type=Path, default=None, metavar="RECORD",
                    help="put back the moves a --record file lists")
    vp.add_argument("--dry-run", action="store_true", help="say what would move, change nothing")

    tp = sub.add_parser("tag", help="write dates, titles and descriptions into the clip files")
    tp.add_argument("tape_dirs", nargs="+", type=Path, help="tape output folders")

    mp = sub.add_parser("merge-dates",
                        help="copy dates from a `dates --out` export into the live sidecars")
    mp.add_argument("export_root", type=Path, help="folder given to `homevideo dates --out`")
    mp.add_argument("out_root", type=Path, help="the batch output folder")

    kp = sub.add_parser("catalog", help="write one readable page listing every tape's events")
    kp.add_argument("out_root", type=Path, help="the batch output folder")
    kp.add_argument("-o", "--dest", type=Path, default=None,
                    help="markdown file to write (default: OUT/catalog.md, plus a .csv beside it)")

    pp = sub.add_parser("people", help="read who is in each clip from Immich's face recognition")
    pp.add_argument("out_root", type=Path, help="the batch output folder")
    pp.add_argument("--immich", default="http://localhost:2283", help="Immich server URL")
    pp.add_argument("--key-file", type=Path, default=None,
                    help="file holding an Immich API key (never printed)")
    pp.add_argument("--faces-db", type=Path, default=None, metavar="FILE",
                    help="read names from this faces database (homevideo faces import) "
                         "instead of Immich")
    pp.add_argument("--dry-run", action="store_true",
                    help="report what would be written, change no clips")
    pp.add_argument("--dump", type=Path, default=None, metavar="FILE",
                    help="also write the names found per clip as JSON (for comparing sources)")
    pp.add_argument("--library", default="Tape keyframes",
                    help="name of the Immich external library that holds the stills")
    pp.add_argument("--exclude", action="append", default=[], metavar="NAME",
                    help="a person's name never to write onto clips (repeatable); names listed "
                         "in OUT/people-exclude.txt are left off as well")

    sc = sub.add_parser("scenes", help="join each event's clips into one scene video + XMP sidecar")
    sc.add_argument("out_root", type=Path, help="the batch output folder")
    sc.add_argument("--dest", type=Path, required=True,
                    help="folder for the scene videos (one subfolder per tape)")
    sc.add_argument("--tape", action="append", default=None, metavar="NAME",
                    help="only this tape (repeatable), e.g. --tape 07")
    sc.add_argument("--dry-run", action="store_true",
                    help="plan and report, write nothing")
    sc.add_argument("--undated-span", default=None, metavar="START:END",
                    help="give tapes nothing else can date a placeholder date spread over "
                         "this span in tape order, e.g. 1990-01-01:1999-12-31 "
                         "(tagged Date/Undated and Date/Approximate)")
    sc.add_argument("--edits", type=Path, default=None, metavar="FILE",
                    help="the family's edits (python -m homevideo.site export-edits): titles, "
                         "descriptions, people, occasions and dates that override the pipeline's")
    sc.add_argument("--face-regions", default=None, metavar="WxH",
                    help="also write a whole-frame face region per person into each "
                         "sidecar, for a frame of this size as Immich stores it "
                         "(e.g. 640x480), so Immich lists the people on the scene")
    sc.add_argument("--skip-faces", type=Path, default=None, metavar="FILE",
                    help="with --face-regions: JSON mapping a scene file name to the "
                         "people to leave out of its regions (already found by Immich)")

    ep = sub.add_parser("estimates",
                        help="record reviewed date estimates for undated scenes in clips.json")
    ep.add_argument("out_root", type=Path, help="the batch output folder")
    ep.add_argument("--file", type=Path, required=True, metavar="FILE",
                    help="JSON {\"tape\": {\"scene\": {\"date\", \"between\": [low, high], "
                         "\"basis\", \"confidence\"}}}; a tape in the file has its set replaced")
    ep.add_argument("--dry-run", action="store_true", help="check and report, write nothing")

    tr = sub.add_parser("trim",
                        help="leave a stray fragment at a clip's start or end out of its scene")
    tr.add_argument("tape_dir", type=Path, help="a tape's output folder (holds clips.json)")
    tr.add_argument("--clip", type=int, required=True, metavar="N", help="clip number")
    tr.add_argument("--from", dest="start", type=float, default=None, metavar="SECONDS",
                    help="where the clip's own footage begins, seconds into the clip file "
                         "(must be a keyframe)")
    tr.add_argument("--to", dest="end", type=float, default=None, metavar="SECONDS",
                    help="where the clip's own footage ends, seconds into the clip file")
    tr.add_argument("--reason", default=None, help="what the left-out part is")
    tr.add_argument("--clear", action="store_true", help="use the whole clip again")
    tr.add_argument("--dry-run", action="store_true", help="check and report, write nothing")

    fp = sub.add_parser("faces", help="faces without Immich: export, import, check, stats")
    fsub = fp.add_subparsers(dest="faces_command", required=True)
    fe = fsub.add_parser("export-immich",
                         help="read-only snapshot of Immich's people, faces and fingerprints")
    fe.add_argument("--out", type=Path, required=True, help="SQLite file to write")
    fe.add_argument("--container", default="immich_postgres", help="Immich database container")
    fe.add_argument("--env-file", type=Path, default=None,
                    help="Immich's .env (for DB_USERNAME / DB_DATABASE_NAME)")
    fe.add_argument("--db-user", default=None)
    fe.add_argument("--db-name", default=None)
    fe.add_argument("--docker", default="docker", help="docker command")
    fi = fsub.add_parser("import", help="build the faces database from an Immich snapshot")
    fi.add_argument("snapshot", type=Path, help="file written by export-immich")
    fi.add_argument("--db", type=Path, required=True, help="faces database to create")
    fi.add_argument("--hand-records", type=Path, nargs="*", default=[], metavar="JSON",
                    help="merge undo records whose faces were placed by hand (locked)")
    fi.add_argument("--map", action="append", default=[], metavar="IMMICH_PREFIX=LOCAL",
                    help="where this machine reads files Immich knew under a prefix "
                         "(repeatable), e.g. /mnt/tape-keyframes=/path/to/OUT")
    fi.add_argument("--alias", action="append", default=[], metavar="OLD=NEW",
                    help="a name in the hand records that was later folded into NEW "
                         "(repeatable), e.g. 'Dad=Walt Calloway'")
    fi.add_argument("--replace", action="store_true",
                    help="rebuild an existing database (refused if it holds name changes)")
    fi.add_argument("--report", type=Path, default=None, help="where to write the JSON report")
    fc = fsub.add_parser("check", help="compare the native engine with Immich on a sample")
    fc.add_argument("snapshot", type=Path, help="file written by export-immich")
    fc.add_argument("--models", type=Path, required=True,
                    help="folder with buffalo_l (det_10g.onnx, w600k_r50.onnx)")
    fc.add_argument("--upload-root", type=Path, required=True,
                    help="Immich's UPLOAD_LOCATION on this machine (holds thumbs/)")
    fc.add_argument("--container-root", default="/data",
                    help="where Immich's container sees UPLOAD_LOCATION")
    fc.add_argument("--sample", type=int, default=300, help="pictures to try")
    fc.add_argument("--provider", action="append", default=None,
                    choices=("auto", "cpu", "coreml"),
                    help="run with this onnxruntime provider (repeatable, to compare)")
    fc.add_argument("--report", type=Path, default=None)
    fl = fsub.add_parser("locate-video",
                         help="put Immich's video faces on the frame they came from")
    fl.add_argument("--db", type=Path, required=True, help="faces database")
    fl.add_argument("--models", type=Path, default=None,
                    help="folder with buffalo_l (det_10g.onnx, w600k_r50.onnx)")
    fl.add_argument("--record", type=Path, required=True,
                    help="JSON file listing every change with its old values (for --undo)")
    fl.add_argument("--seconds", type=float, default=120.0,
                    help="how far into each video to look (default 120)")
    fl.add_argument("--min-match", type=float, default=0.6,
                    help="lowest fingerprint cosine that counts as the same face (default 0.6)")
    fl.add_argument("--media", default=None, metavar="LIKE",
                    help="only videos whose path matches this SQL LIKE pattern")
    fl.add_argument("--limit", type=int, default=None, help="only this many videos")
    fl.add_argument("--provider", default="auto", choices=("auto", "cpu", "coreml"))
    fl.add_argument("--dry-run", action="store_true", help="write the record, change nothing")
    fl.add_argument("--undo", type=Path, default=None, metavar="RECORD",
                    help="put back the faces a record changed")
    fsc = fsub.add_parser("scan", help="look at videos about once a second: faces (and "
                                       "bodies) with fingerprints, saved per video; resumable")
    fsc.add_argument("videos", nargs="+", help="video files, folders, or .txt lists of files")
    fsc.add_argument("--models", type=Path, required=True,
                     help="folder holding buffalo_l/ (and adaface/, yolox/, osnet/)")
    fsc.add_argument("--out", type=Path, required=True, help="folder for <video>.npz/.json")
    fsc.add_argument("--fps", type=float, default=1.0, help="frames looked at per second (1)")
    fsc.add_argument("--threshold", type=float, default=0.5, help="face detection threshold")
    fsc.add_argument("--adaface", action="store_true", help="also fingerprint with AdaFace")
    fsc.add_argument("--bodies", action="store_true",
                     help="also find people (YOLOX) and fingerprint their clothes (OSNet)")
    fsc.add_argument("--body-threshold", type=float, default=0.4)
    fsc.add_argument("--jobs", type=int, default=1, help="videos at a time")
    fsc.add_argument("--threads", type=int, default=0, help="onnxruntime threads per job")
    fsc.add_argument("--provider", default="cpu", choices=("auto", "cpu", "coreml"))
    fsc.add_argument("--window", default=None, metavar="HH:MM-HH:MM",
                     help="only start videos inside this local time window, e.g. 08:00-22:00")
    fsc.add_argument("--limit", type=int, default=None)
    ftr = fsub.add_parser("tracks", help="tracks within shots and people per video, from a scan")
    ftr.add_argument("scan", type=Path, help="folder written by `faces scan`")
    ftr.add_argument("--out", type=Path, required=True)
    ftr.add_argument("--key", action="append", default=None, help="only this video key")
    ftr.add_argument("--cut", type=float, default=0.45, help="histogram distance for a new shot")
    ftr.add_argument("--min-frames", type=int, default=2)
    fcl = fsub.add_parser("cluster", help="group people across videos and name them "
                                          "(reads the faces database, changes nothing)")
    fcl.add_argument("tracks", type=Path, help="folder written by `faces tracks`")
    fcl.add_argument("--db", type=Path, required=True)
    fcl.add_argument("--out", type=Path, required=True, help="names JSON (or eval JSON)")
    fcl.add_argument("--cluster-cos", type=float, default=0.50)
    fcl.add_argument("--auto-cos", type=float, default=0.55)
    fcl.add_argument("--suggest-cos", type=float, default=0.40)
    fcl.add_argument("--margin", type=float, default=0.08)
    fcl.add_argument("--eval", action="store_true",
                     help="score the guesses against names already on the videos")
    fcl.add_argument("--out-root", type=Path, default=None,
                     help="the batch output folder (clips.json): faces named on keyframe "
                          "stills count as faces on the scene video")
    fcl.add_argument("--db-out-root", default=None,
                     help="the batch output folder as the faces database names it "
                          "(default: --out-root)")
    fcl.add_argument("--video-map", action="append", default=[], metavar="OLD=NEW",
                     help="video paths starting OLD are NEW... in the database")
    fcl.add_argument("--births", type=Path, default=None,
                     help='JSON {"name": birth year} (adds to / overrides the family '
                          "details in the database)")
    fcm = fsub.add_parser("compare-models", help="buffalo_l vs AdaFace on named tape faces")
    fcm.add_argument("--db", type=Path, required=True)
    fcm.add_argument("--models", type=Path, required=True,
                     help="folder holding buffalo_l/ and adaface/")
    fcm.add_argument("--out", type=Path, required=True)
    fcm.add_argument("--media-like", action="append", default=None, metavar="LIKE",
                     help="media paths to use (SQL LIKE; default tape keyframes + scenes)")
    fcm.add_argument("--max-per-person", type=int, default=60)
    fcm.add_argument("--provider", default="cpu", choices=("auto", "cpu", "coreml"))
    fit = fsub.add_parser("import-tracks", help="put tracks and their names into the faces "
                                                "database (backs it up first; --undo RECORD)")
    fit.add_argument("tracks", type=Path, nargs="?", help="folder written by `faces tracks`")
    fit.add_argument("--db", type=Path, required=True)
    fit.add_argument("--names", type=Path, default=None, help="names JSON from `faces cluster`")
    fit.add_argument("--record", type=Path, required=True,
                     help="JSON listing what was added (for --undo)")
    fit.add_argument("--video-map", action="append", default=[], metavar="OLD=NEW")
    fit.add_argument("--dry-run", action="store_true")
    fit.add_argument("--undo", action="store_true", help="take back the run in --record")
    fsh = fsub.add_parser("sheets", help="contact sheets of the people found per video")
    fsh.add_argument("tracks", type=Path, help="folder written by `faces tracks`")
    fsh.add_argument("--out", type=Path, required=True)
    fsh.add_argument("--names", type=Path, default=None, help="names JSON from `faces cluster`")
    fsh.add_argument("--key", action="append", default=None)
    fsh.add_argument("--groups", type=int, default=0, metavar="N",
                     help="instead: one row per group seen across videos, the N with the most "
                     "screen time that nobody is sure of (needs --names)")
    fsh.add_argument("--named", action="store_true",
                     help="with --groups: include groups that already have a name")
    fnp = fsub.add_parser("add-photos", help="add new photos from photo folders to the faces "
                                            "database and find and name their faces (no Immich)")
    fnp.add_argument("--db", type=Path, required=True, help="faces database")
    fnp.add_argument("--root", action="append", required=True, metavar="DIR[=LIBRARY]",
                     help="photo folder to look in (repeatable), with the library name the "
                          "database uses for it")
    fnp.add_argument("--models", type=Path, default=None,
                     help="folder with buffalo_l (det_10g.onnx, w600k_r50.onnx)")
    fnp.add_argument("--record", type=Path, required=True,
                     help="JSON listing what the run added (for --undo)")
    fnp.add_argument("--threshold", type=float, default=0.7,
                     help="face detection threshold (0.7, as Immich)")
    fnp.add_argument("--min-cos", type=float, default=0.5,
                     help="fingerprint cosine that counts as the same person (0.5, as Immich)")
    fnp.add_argument("--min-faces", type=int, default=3,
                     help="faces of one person that must agree before a name is given (3)")
    fnp.add_argument("--provider", default="cpu", choices=("auto", "cpu", "coreml"))
    fnp.add_argument("--window", default=None, metavar="HH:MM-HH:MM",
                     help="stop when the local time leaves this window, e.g. 08:00-22:00")
    fnp.add_argument("--limit", type=int, default=None, help="only this many new files")
    fnp.add_argument("--folder-state", type=Path, default=None, metavar="JSON",
                     help="remember each folder's modification time; next run lists only "
                          "folders that changed (fast daily runs over SMB)")
    fnp.add_argument("--no-faces", action="store_true", help="only add the media rows")
    fnp.add_argument("--dry-run", action="store_true",
                     help="find files and faces, write only the record")
    fnp.add_argument("--undo", action="store_true", help="take back the run in --record")
    fgr = fsub.add_parser("group", help="put faces nobody has placed into unnamed look-alike "
                          "groups, so each person is named once (needed without Immich)")
    fgr.add_argument("--db", type=Path, required=True, help="faces database")
    fgr.add_argument("--record", type=Path, required=True,
                     help="JSON listing what the run did (for --undo)")
    fgr.add_argument("--min-cos", type=float, default=0.5,
                     help="fingerprint cosine that counts as the same person (0.5, as Immich)")
    fgr.add_argument("--min-faces", type=int, default=3,
                     help="smallest group to make, and faces that must agree to join one (3)")
    fgr.add_argument("--dry-run", action="store_true", help="count only, write only the record")
    fgr.add_argument("--undo", action="store_true", help="take back the run in --record")
    fso = fsub.add_parser("sort-photos", help="sort photos added since the last sort into the "
                          "site's photo classes (repeats, screenshots, documents, things)")
    fso.add_argument("--db", type=Path, required=True, help="faces database (only read)")
    fso.add_argument("--classes", type=Path, required=True,
                     help="the site's photo classes JSON (serve --photo-classes); updated")
    fso.add_argument("--state", type=Path, required=True,
                     help=".npz with the CLIP vectors of sorted photos and the classifier")
    fso.add_argument("--model", type=Path, default=None,
                     help="CLIP ViT-B-32 picture model (visual.onnx)")
    fso.add_argument("--window", default=None, metavar="HH:MM-HH:MM",
                     help="stop when the local time leaves this window, e.g. 08:00-21:00")
    fso.add_argument("--limit", type=int, default=None, help="only this many new photos")
    fso.add_argument("--dry-run", action="store_true", help="print what it would decide")
    fs = fsub.add_parser("stats", help="counts in a faces database")
    fs.add_argument("--db", type=Path, required=True)
    fg = fsub.add_parser("gedcom", help="write the family tree as GEDCOM (Ancestry-style software)")
    fg.add_argument("--db", type=Path, required=True)
    fg.add_argument("-o", "--out", type=Path, required=True, help="the .ged file to write")
    fa = fsub.add_parser("ancestry", help="bring a tree exported from Ancestry (GEDCOM or its "
                         "zip) into the family tree; a dry run unless --apply")
    fa.add_argument("gedcom", type=Path, help="the .ged file, or the .zip Ancestry downloads")
    fa.add_argument("--db", type=Path, required=True)
    fa.add_argument("--apply", action="store_true",
                    help="write (backs faces.db up first); without it nothing is written")
    fa.add_argument("--match", action="append", default=[], metavar="ANCESTRY=SITE",
                    help="pair an Ancestry person (@I..@ id or full name) with a site person "
                         "(id or name)")
    fa.add_argument("--new", action="append", default=[], metavar="ANCESTRY",
                    help="add this Ancestry person as a new person even if a site person "
                         "could be them")
    fa.add_argument("--skip", action="append", default=[], metavar="ANCESTRY",
                    help="leave this Ancestry person out")
    fa.add_argument("--user", default="ancestry", help="who the changes are recorded as")
    fa.add_argument("--record", type=Path, default=None,
                    help="write the full report (batch, ids, media list) as JSON")
    fa.add_argument("--undo", type=Path, default=None, metavar="RECORD",
                    help="take back the import in this record")

    return parser


def run_faces(args) -> int:
    if args.faces_command == "export-immich":
        from .faces.immich_export import run as export

        return export(args.out, args.container, args.env_file, args.db_user, args.db_name,
                      args.docker)
    if args.faces_command == "import":
        from .faces.importer import run as do_import

        return do_import(args.snapshot, args.db, args.hand_records, args.map, args.replace,
                         args.report, args.alias)
    if args.faces_command == "check":
        from .faces.check import run as check

        return check(args.snapshot, args.models, args.upload_root, args.container_root,
                     args.sample, args.provider, report_file=args.report)
    if args.faces_command == "locate-video":
        from .faces.locate import run as locate

        if not args.undo and not args.models:
            print("error: give --models (or --undo RECORD)")
            return 2
        return locate(args.db, args.models, args.record, args.seconds, args.min_match,
                      args.media, args.limit, args.dry_run, args.provider, args.undo)
    if args.faces_command == "scan":
        from .faces.scan import run as scan

        return scan(args.videos, args.models, args.out, args.fps, args.threshold, args.adaface,
                    args.bodies, args.body_threshold, args.jobs, args.threads, args.provider,
                    args.window, args.limit)
    if args.faces_command == "tracks":
        from .faces.tracks import run as tracks

        return tracks(args.scan, args.out, args.key, args.cut, args.min_frames)
    if args.faces_command == "cluster":
        from .faces.cluster import run as cluster

        return cluster(args.tracks, args.db, args.out, args.cluster_cos, args.auto_cos,
                       args.suggest_cos, args.margin, args.eval, args.out_root,
                       args.db_out_root, dict(m.split("=", 1) for m in args.video_map),
                       births=json.loads(args.births.read_text()) if args.births else None)
    if args.faces_command == "compare-models":
        from .faces.compare import run as compare

        return compare(args.db, args.models, args.out, args.media_like, args.max_per_person,
                       args.provider)
    if args.faces_command == "import-tracks":
        from .faces import track_import

        if args.undo:
            return track_import.undo(args.db, args.record)
        if not args.tracks:
            print("error: give the tracks folder (or --undo)")
            return 2
        return track_import.run(args.tracks, args.names, args.db, args.record, args.dry_run,
                                video_map=dict(m.split("=", 1) for m in args.video_map))
    if args.faces_command == "sheets":
        from .faces.review import run as sheets
        from .faces.review import run_groups

        if args.groups:
            if not args.names:
                print("error: --groups needs --names (from `faces cluster`)")
                return 2
            return run_groups(args.tracks, args.out, args.names, args.groups,
                              named=args.named)
        return sheets(args.tracks, args.out, args.key, args.names)
    if args.faces_command == "group":
        from .faces import group

        if args.undo:
            return group.undo(args.db, args.record)
        return group.run(args.db, args.record, min_cos=args.min_cos,
                         min_faces=args.min_faces, dry_run=args.dry_run)
    if args.faces_command == "add-photos":
        from .faces import new_photos

        if args.undo:
            return new_photos.undo(args.db, args.record)
        return new_photos.run(args.db, args.models, args.root, args.record,
                              threshold=args.threshold, min_cos=args.min_cos,
                              min_faces=args.min_faces, provider=args.provider,
                              limit=args.limit, window=args.window, dry_run=args.dry_run,
                              no_faces=args.no_faces, folder_state=args.folder_state)
    if args.faces_command == "sort-photos":
        from .faces import sort_photos

        return sort_photos.run(args.db, args.classes, args.state, args.model, limit=args.limit,
                               window=args.window, dry_run=args.dry_run)
    if args.faces_command == "stats":
        from .faces.store import FaceStore

        if not args.db.expanduser().exists():
            print(f"error: no faces database at {args.db}")
            return 1
        print(json.dumps(FaceStore(args.db).stats(), indent=2))
        return 0
    if args.faces_command == "ancestry":
        from .faces.ancestry import import_tree, summary, write_record
        from .faces.store import FaceStore

        if not args.db.expanduser().exists():
            print(f"error: no faces database at {args.db}")
            return 1
        if args.undo:
            rec = json.loads(args.undo.expanduser().read_text(encoding="utf-8"))
            n = FaceStore(args.db).undo(rec["batch"], args.user)
            print(f"undid {n} changes from batch {rec['batch']}")
            return 0
        report = import_tree(args.db, args.gedcom, user=args.user, apply=args.apply,
                             match_pairs=args.match, new=args.new, skip=args.skip)
        print(summary(report))
        if args.record:
            write_record(args.record, report)
            print(f"report written to {args.record}")
        return 0
    if args.faces_command == "gedcom":
        from .faces.store import FaceStore

        if not args.db.expanduser().exists():
            print(f"error: no faces database at {args.db}")
            return 1
        text = FaceStore(args.db).gedcom()
        args.out.expanduser().write_text(text, encoding="utf-8")
        print(f"wrote {args.out} ({text.count(' INDI')} people, {text.count(' FAM' + chr(10))} families)")
        return 0
    return 2


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "dates":
        from .dates import run

        return run(args.inputs, args.out, args.sample_interval)
    if args.command == "trim":
        from .trim import run as record_trim

        return record_trim(args.tape_dir, args.clip, args.start, args.end, args.reason,
                           args.clear, args.dry_run)
    if args.command == "estimates":
        from .estimates import run as record_estimates

        return record_estimates(args.out_root, args.file, args.dry_run)
    if args.command == "scenes":
        from .scenes import parse_size, parse_span
        from .scenes import run as build_scenes

        try:
            span = parse_span(args.undated_span) if args.undated_span else None
        except ValueError as exc:
            print(f"error: --undated-span: {exc}", flush=True)
            return 2
        try:
            size = parse_size(args.face_regions) if args.face_regions else None
        except ValueError as exc:
            print(f"error: --face-regions: {exc}", flush=True)
            return 2
        skip = None
        if args.skip_faces:
            if not size:
                print("error: --skip-faces needs --face-regions", flush=True)
                return 2
            try:
                skip = json.loads(args.skip_faces.read_text())
            except (OSError, ValueError) as exc:
                print(f"error: --skip-faces: {exc}", flush=True)
                return 2
            if not isinstance(skip, dict) or not all(
                    isinstance(v, list) and all(isinstance(n, str) for n in v)
                    for v in skip.values()):
                print("error: --skip-faces: expected {\"scene file\": [\"name\", ...]}",
                      flush=True)
                return 2
        return build_scenes(args.out_root, args.dest, args.tape, args.dry_run, span,
                            size, skip, args.edits)
    if args.command == "faces":
        return run_faces(args)
    if args.command == "people":
        from .people import run as read_people

        if not args.faces_db and not args.key_file:
            print("error: give --key-file (Immich) or --faces-db", flush=True)
            return 2
        return read_people(args.out_root, args.immich, args.key_file, args.library,
                           args.exclude, args.faces_db, args.dry_run, args.dump)
    if args.command == "catalog":
        from .catalog import run as write_catalog

        return write_catalog(args.out_root, args.dest)
    if args.command == "merge-dates":
        from .datemerge import run as merge_dates

        return merge_dates(args.export_root, args.out_root)
    if args.command == "tag":
        from .tagging import tag_tape

        failures = 0
        for tape_dir in args.tape_dirs:
            try:
                retagged, total = tag_tape(tape_dir)
                print(f"[{tape_dir.name}] {retagged} of {total} clip files retagged", flush=True)
            except (RuntimeError, OSError, ValueError, KeyError) as exc:
                failures += 1
                print(f"[{tape_dir.name}] error: {exc}", file=sys.stderr)
        return 1 if failures else 0
    if args.command == "move-clips":
        from .clipmoves import apply_moves, undo_moves
        from .recut import describe, is_recut

        if args.undo and args.dry_run:
            print("error: --undo has no dry run; read the record file to see what it puts back",
                  file=sys.stderr)
            return 2
        if args.undo:
            record = json.loads(args.undo.read_text())
            try:
                n = undo_moves(record, args.faces)
            except RuntimeError as exc:
                print(f"error: {exc}", file=sys.stderr)
                return 2
            # Retired: running the batch again or undoing twice needs a new record.
            record["undone_at"] = time.time()
            tmp = Path(str(args.undo) + ".part")
            tmp.write_text(json.dumps(record, indent=2) + "\n")
            tmp.replace(args.undo)
            print(f"{n} changes undone; run `homevideo scenes` to join the videos again")
            return 0
        if not args.moves:
            print("error: give --moves FILE or --undo RECORD", file=sys.stderr)
            return 2
        moves = json.loads(args.moves.read_text()).get("moves") or []
        try:
            record = apply_moves(args.out_root, moves, args.faces, args.media_root, args.dry_run,
                                 args.record)
        except (ValueError, OSError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        if record.get("earlier"):
            print(f"{record['earlier']} moves already in {args.record} kept")
        for entry in record["moves"][record.get("earlier", 0):]:
            said = describe(entry) if is_recut(entry) else (
                f"clip {entry['clip']}: scene {entry['from_scene']} -> {entry['to_scene']}")
            print(f"[{entry['tape']}] {said}"
                  + (f", {sum('face' in f for f in entry['faces'])} faces" if entry["faces"] else ""))
        for entry in record["skipped"]:
            said = describe(entry) if is_recut(entry) else f"clip {entry.get('clip')}"
            print(f"[{entry.get('tape')}] {said} skipped: {entry['why']}")
        return 0
    if args.command == "events":
        from .events import apply_events

        failures = 0
        for tape_dir in args.tape_dirs:
            try:
                print(f"[{tape_dir.name}] {apply_events(tape_dir)} events applied")
            except (RuntimeError, OSError, ValueError) as exc:
                failures += 1
                print(f"[{tape_dir.name}] error: {exc}", file=sys.stderr)
        return 1 if failures else 0
    if args.command == "score":
        from .score import run

        return run(args.clips, args.reference, args.tolerance)
    if args.command == "batch":
        from .batch import STAGES, BatchOptions, run_batch

        stages = tuple(s.strip() for s in args.stages.split(",") if s.strip())
        unknown = [s for s in stages if s not in STAGES]
        if unknown:
            print(f"unknown stage(s): {unknown}; choose from {STAGES}", file=sys.stderr)
            return 2
        try:
            return run_batch(
                args.inputs,
                BatchOptions(
                    out=args.out, mode=args.mode, threshold=args.threshold,
                    min_clip_seconds=args.min_clip_seconds, crf=args.crf,
                    preset=args.preset, jobs=args.jobs, stages=stages,
                    clips_out=args.clips_out, skip_unindexed=args.skip_unindexed,
                ),
            )
        except RuntimeError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    failures = 0
    collisions = find_stem_collisions(args.inputs)
    for source in args.inputs:
        if source.resolve() in collisions:
            failures += 1
            print(
                f"[{source.name}] error: another input has the same name "
                f"({source.stem}); split them with separate --out folders",
                file=sys.stderr,
            )
            continue
        try:
            out_dir = process_tape(source, args)
            print(f"[{source.name}] wrote {out_dir}")
        except Exception as exc:  # keep going on a batch of tapes
            failures += 1
            print(f"[{source.name}] error: {exc}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
