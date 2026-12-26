# homevideo

Tools for turning raw digitized home-video tapes (one big file per tape) into
separate, tagged clips, and a family web site to watch them, name the people in
them and fix their dates. New here? [docs/getting-started.md](docs/getting-started.md)
goes from tapes to a running site, step by step.

## What it does today

`homevideo split` takes one or more tape files and, for each:

1. Probes it with `ffprobe` (codec, frame rate, container tags such as
   `creation_time` and `timecode`).
2. Finds scene boundaries with [PySceneDetect](https://www.scenedetect.com/)'s
   content detector, which catches the hard cut a camcorder makes each time
   recording stops and restarts. Clips shorter than `--min-clip-seconds` are
   merged into whichever neighbour they look more like (across the weaker
   cut), so a brief opening shot stays with its own recording.
3. Cuts each scene into its own file with `ffmpeg`:
   - **DV and other intra-only sources** (`dvvideo`, MJPEG, FFV1, ProRes, …) are
     stream-copied: no re-encode, no quality loss, frame-exact cuts.
   - **Long-GOP sources** (MPEG-2, H.264) are re-encoded to H.264/AAC MP4
     (CRF 18, deinterlaced) so the cuts are frame-exact.
   - Override with `--mode copy` or `--mode reencode`.
4. Writes sidecars next to the clips:
   - `clips.json`: source metadata, settings used, and one entry per clip.
   - `clips.csv`: the same clip list, for a spreadsheet.

Each clip also gets `title` and `comment` tags naming the tape and time range.

## Install

Needs Python 3.10+ and ffmpeg on `PATH` (`brew install ffmpeg`,
`apt install ffmpeg`).

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
```

Extras: `faces` (the face engine: onnxruntime, numpy, scipy; the models are a
separate download, see the getting-started guide), `heic` (iPhone HEIC photos
on any system; macOS's `sips` also reads them) and `ocr` (macOS only: Apple
Vision for dates burned into the picture).

## Use

```sh
# Split one tape into ./clips/<tape name>/
homevideo split ~/Videos/tape01.avi

# A whole folder, to a chosen output folder
homevideo split /Volumes/video/raw/*.avi -o /Volumes/video/clips

# Preview the cut list without writing clips
homevideo split tape01.avi --dry-run

# More sensitive cut detection (default 27; lower finds more cuts)
homevideo split tape01.avi --threshold 20
```

Output for `tape01.avi`:

```
clips/tape01/
  tape01_clip001.avi
  tape01_clip002.avi
  ...
  clips.json
  clips.csv
```

## Run the whole archive

`homevideo batch` works through a folder of tapes in two stages and can be
stopped and re-run at any point; it skips what is already done.

```bash
homevideo batch /path/to/tapes -o /path/to/output --jobs 4 --preset fast
```

- **index** (no video is cut): the cut list for each tape (`clips.json`,
  `clips.csv`), still frames of every clip in `keyframes/`, labelled contact
  sheets in `sheets/`, and the recording timestamp a DV camcorder stamps into
  the stream, when the tape has one.
- **clips**: an H.264/AAC MP4 of every clip (`--mode copy` for lossless DV).
  Two mono audio tracks are joined into one stereo track.

`--clips-out FOLDER` sends the clip files, with a copy of the sidecars, to a
different folder such as a network share, while cut lists and stills stay in
`-o`. Each clip is encoded on the local disk and copied over when complete.

`--stages index` or `--stages clips` runs one stage. `--skip-unindexed` lets a
clips run work beside an index run, taking only the tapes that are ready. `batch-status.json` in the
output folder shows progress per tape. The output folder must be outside the
tape folder; the tapes are only ever read.

## Dates and titles inside the clip files

`homevideo tag OUT/<tape>` copies each clip's date, title and description from
`clips.json` into the clip file's own tags, so Immich, Apple Photos, Plex or
Synology Photos sort and label the clips correctly. Streams are copied, not
re-encoded, and clips whose tags are already current are skipped. Run it again
whenever dates or titles change.

## Recording dates

`homevideo batch` fills dates from trustworthy embedded DV timestamps. For
analog transfers whose date appears in the picture, run the offline Apple
Vision pass on **indexed output folders**, not on raw tapes:

```sh
# macOS only; parsing and the rest of homevideo still work on Linux
pip install -e ".[ocr]"
homevideo dates /path/to/output/tape01 /path/to/output/tape02

# Review sidecars separately without changing the indexed folders
homevideo dates /path/to/output/tape01 --out /path/to/date-review

# Denser sampling for very brief overlays (minimum 0.5 seconds)
homevideo dates /path/to/output/tape01 --out /path/to/date-review --sample-interval 1
```

The command seeks through each source with ffmpeg, reading paired frames half
a second apart every five seconds, plus samples near clip edges. Adjacent
samples share a decoder; reduced input probing and single-thread decoding
limit extra reads over SMB.
It uses enlarged lower-half crops, then the full picture as a fallback. Frames
stay in memory; no stills or footage are written. Brief overlays between sample
pairs can be missed, and moving or outlined text can defeat OCR. Two separate
frames must agree on the calendar date before it is accepted. This is evidence
of repeatability, not proof that OCR is correct.

- `recorded_at`: an ISO date, or local date-time when a clock is read. No timezone
  is guessed. English month names and ISO dates require four-digit years;
  ambiguous numeric dates and digit substitutions are not guessed. Invalid
  calendar dates, years before 1980, and years after `source.creation_time` are
  rejected. Missing/invalid creation time stops the pass rather than dropping
  the upper bound.
- `recorded_at_source`: `on-screen` for a confirmed date inside the clip;
  `on-screen-inherited` when carrying the most recent confirmed earlier day on
  the same tape. Inheritance does not copy a clock time. It is an assumption:
  an unseen date change can make it wrong. `manual` and `dv-timestamp` records
  remain untouched; an authoritative clip without OCR resets inheritance.
- `ocr_text`: raw recognized text (joined in reading order), from the first
  accepted frame or the earlier frame that supplied an inherited date.
- `recorded_at_confidence`: minimum Vision confidence among confirmed readings,
  or half the supplying frame's confidence for inheritance. These are heuristic
  scores in [0, 1], **not calibrated probabilities**.
- `recorded_at_seconds`: source-tape time of the supplying OCR frame, on the
  half-second sampling grid (within approximately one source frame).
- `date_readings`: confirmed readings with their date, tape seconds, raw text,
  and OCR confidence. If several dates occur inside one clip, its first
  confirmed reading supplies `recorded_at`; its last supplies later inheritance.
  All confirmed dates remain in this evidence list; this command does not split
  clips on date changes.

The pass preserves other manifest fields and rewrites JSON and CSV using
same-directory temporary files and atomic replacement per file. JSON remains
the canonical record; the pair is not a filesystem transaction, so interruption
between replacements can require rerunning to synchronize CSV. In-place runs
refuse a manifest changed during scanning, but should still run **after batch
finishes**, not concurrently. Use `--out` while batch is active. Output inside
source storage or `/Volumes` is refused, including resolved directory symlinks.

`--out` writes only `OTHER_ROOT/<tape>/clips.json` and `clips.csv`; it does not
copy clips, keyframes, or sheets. Existing relative media references still
refer to the original indexed folder, so this is a metadata review export, not
a self-contained tape folder. Re-running refreshes OCR-derived values. A Vision
failure raises an error and leaves sidecars untouched; it is never silently
interpreted as a picture with no date.

## The family site

`python -m homevideo.site` is the web app the family browses and labels the
library with: videos, photos, documents and recipes in one grid, People with
face naming, a family tree, and a "Help label" queue. It is standard-library
Python and one plain JavaScript page; nothing to build.

Try it on a made-up library (no footage needed; it makes its own test video
with ffmpeg):

```sh
python -m homevideo.site demo /tmp/family-demo
# open http://127.0.0.1:8811 and sign in as ben (admin), walt (editor)
# or guest (view only); the command prints the password
```

On real output it is `python -m homevideo.site serve OUT --db site.db` plus the
switches for faces, photos, documents and recipes (`serve --help`).
[docs/site-design.md](docs/site-design.md) is the map of how it is put
together and what a change must touch; [AGENTS.md](AGENTS.md) describes every
feature.

## Working on this repo

See [AGENTS.md](AGENTS.md) for conventions, the `clips.json` schema, and the
roadmap.

## Tests

```sh
pytest
```

Tests build small synthetic DV and H.264 "tapes" with ffmpeg, so no sample
footage is needed.

One test drives the site in a real browser and is skipped when node or
Playwright is missing. To run it:

```sh
npm install --no-save playwright && npx playwright install chromium
pytest -q tests/test_site_browser.py
```
