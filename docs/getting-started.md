# Getting started: from tapes to a family site

This walks through the whole path once, on macOS or Linux: digitized tapes
become dated clips, clips become one video per family event, and a small web
site lets the family watch, name people and fix dates. Every step can be
stopped and run again; nothing ever writes to the tape files.

You need one file per digitized tape (DV `.mov`/`.avi`, MPEG-2 or H.264), a
machine with a few hundred GB free for the output, and an evening.

## 1. Install

Python 3.10 or newer and ffmpeg:

```sh
brew install ffmpeg exiftool          # macOS
sudo apt install ffmpeg exiftool      # Debian/Ubuntu
```

Then, in a checkout of this repo:

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[faces,heic]"
```

- `faces`: onnxruntime, numpy and scipy for the face engine (step 6).
- `heic`: reads iPhone photos (HEIC) on any system. On a Mac `sips` does it too.
- `ocr` (macOS only): Apple Vision for reading dates burned into the picture.

Try the site on a made-up library before touching your own (it makes its own
test video, no footage needed):

```sh
python -m homevideo.site demo /tmp/family-demo
# open http://127.0.0.1:8811; the command prints the logins and password
```

## 2. Tapes to clips

```sh
homevideo batch /path/to/tapes -o ~/homevideo-out --jobs 4
```

For each tape this finds every camera cut, writes `clips.json`/`clips.csv`,
still frames and contact sheets, reads the date a DV camcorder stamps into the
stream when there is one, and then cuts one H.264 file per clip. Put the clips
somewhere else (a NAS share) with `--clips-out`; keep them lossless with
`--mode copy`. `batch-status.json` in the output folder shows progress. See
the [README](../README.md) for every option.

## 3. Dates

- **DV timestamps** are read in step 2. On analog transfers they are the
  capture date, so they are only used when clearly older than the file.
- **Dates burned into the picture** (macOS): `pip install -e ".[ocr]"`, then
  `homevideo dates ~/homevideo-out/<tape>`. It reads the camcorder's date off
  the frames, accepts a date only when two frames agree, and records where each
  date came from.
- **By hand**: the site's Edit details sets a date (or "about") on any video.

## 4. Events: one video per occasion

A camera cut is not an event: one birthday party is dozens of clips. Each
tape folder gets an `events.json` that groups consecutive clips and describes
them (format at the top of `src/homevideo/events.py`). Write it by hand from
the contact sheets in `<tape>/sheets/`, or let an AI model do it:
`scripts/describe_tapes.py ~/homevideo-out` runs the Codex CLI on the sheets
with the prompt in `prompts/describe-tape.md` (any model that takes images and
returns JSON matching `prompts/events.schema.json` works the same way). Then:

```sh
homevideo events ~/homevideo-out/<tape>      # copy titles and places onto the clips
homevideo scenes ~/homevideo-out --dest ~/homevideo-scenes
homevideo tag ~/homevideo-out/<tape>         # dates and titles into the clip files
```

`scenes` joins each event's clips into one video (stream copy, no quality
lost) with an XMP sidecar that Photos-style apps read. Undated events get an
estimate from the dated ones around them, marked as approximate.

## 5. The family site

```sh
python -m homevideo.site user --db site.db you "Your Name"     # asks for a password
python -m homevideo.site admin --db site.db you
python -m homevideo.site serve ~/homevideo-out --db site.db
# http://127.0.0.1:8790
```

Add the family as logins (name menu > "Sharing, logins and server" > Logins) and send each a one-time
welcome link (`serve --public-url https://your.address` makes the links point
at the right place). Logins can be view-only. Videos are for every login,
photos and documents for admins until an admin shares them: the Sharing tab
there says who sees what, and "Pick to share" in the library shares many at once.
Its Server tab shows the space left; with a small `server.json` beside `site.db`
(`src/homevideo/site/status.py` says what goes in it) also the last backup and
how the nightly jobs went.

On the same page an admin sets the site's name, the family's name for the
welcome message ("the Smith family's home videos") and who to ask for a new
welcome link. Until then the site says "Family Library" and "your family's".

The site listens on 127.0.0.1. To reach it from outside the house, put it
behind a reverse proxy with HTTPS (Caddy is the simplest) or a private network
such as Tailscale, and start it with `--secure-cookies`. Keep the options in a
JSON file and run `serve --config site.json`, so the service's command stays
one short line.

Back up the two databases every night (safe while the site runs):

```sh
python -m homevideo.site backup --db site.db --faces faces.db --dest /backups/site
```

## 6. Faces and people

### The face model

The face engine runs InsightFace's `buffalo_l` models through onnxruntime.
They are not part of this repository and you download them yourself:

```sh
mkdir -p ~/homevideo-models/buffalo_l && cd ~/homevideo-models
curl -LO https://github.com/deepinsight/insightface/releases/download/v0.7/buffalo_l.zip
unzip buffalo_l.zip -d buffalo_l     # needs det_10g.onnx and w600k_r50.onnx
```

InsightFace releases its code under the MIT licence, but **its pretrained
models are for non-commercial research only**
([licence](https://github.com/deepinsight/insightface/tree/master/python-package#license)).
Using them on your own family's videos at home is the kind of use people make
of them; anything commercial needs a licence from InsightFace. Don't commit or
redistribute the model files.

### People in the videos

```sh
python -c "from homevideo.faces.store import FaceStore; FaceStore('faces.db')"   # an empty faces database
homevideo faces scan ~/homevideo-scenes --models ~/homevideo-models --out scan --window 08:00-22:00
homevideo faces tracks scan --out tracks
homevideo faces cluster tracks --db faces.db --out names.json
homevideo faces import-tracks tracks --db faces.db --names names.json --record import-1.json
python -m homevideo.site serve ~/homevideo-out --db site.db --faces faces.db
```

`scan` looks at every video about once a second (resumable; `--window` keeps a
NAS quiet at night), `tracks` follows each person through each shot, and
`cluster` groups the same person across videos. On a new database nobody has a
name yet, so every person becomes an unnamed group. The site's People page then
asks "Who is this?" once per group, most-filmed first; once some people are
named, `cluster` names the rest where it is sure and asks where it is not.
Every import has an `--undo`.

### Photos

```sh
homevideo faces add-photos --db faces.db --root ~/Pictures/iCloud=Photos \
    --models ~/homevideo-models/buffalo_l --record photos-1.json
homevideo faces group --db faces.db --record group-1.json
python -m homevideo.site serve ~/homevideo-out --db site.db --faces faces.db \
    --photos-root ~/Pictures/iCloud --photo-cache ~/homevideo-cache
```

`add-photos` adds every picture and phone video under the folder, finds their
faces and names those that look like someone already named. `group` puts the
faces still without anyone into unnamed look-alike groups (what Immich's
clustering did), so a run on a new library leaves groups rather than thousands
of single faces; `--dry-run` counts first, `--undo` takes it back. Run both
again whenever new photos arrive: only new files and unplaced faces are looked
at. `python -m homevideo.site prebuild-photos` makes the site's small pictures
ahead of time so browsing is fast.

The People page's "Who is this?" covers groups seen in the videos and groups
seen only on photos (those for admins, the only logins sent faces nobody has
confirmed). A single face on a photo can also be named from the photo viewer
(tap a face).

Photos that the family adds on the site itself (`serve --family-root`) are not in those
folders. With `--face-models ~/homevideo-models/buffalo_l` the site looks for faces in each
of them soon after it arrives, and suggests names the same way.

## What is optional or built for one household

- `homevideo people`, `faces export-immich`, `faces import`, `faces check`,
  `faces locate-video` and `serve --immich-thumbs` are for moving off an
  existing Immich server. A new setup never needs them.
- `faces sort-photos` (hiding screenshots, receipts and near-duplicates from
  the photo view) needs a state file from a first sort and a CLIP model; there
  is no from-scratch path for it yet.
- Movies and TV (`serve --media-list`) and recipes (`--recipes-root`) are
  off unless you pass their options. `python -m homevideo.importer run` puts what is sent to the
  Uploads page into the library; it needs ClamAV, and a Mac to make text of a disc's subtitles.
- `scripts/deploy-site.sh` restarts a macOS LaunchAgent; on Linux use a
  systemd service instead. To put whatever is merged to main live on its own,
  run `scripts/deploy-site.sh --auto` from a second LaunchAgent with
  `StartInterval` 300 (set `PATH` in it so `git`, `curl` and `gh` are found).
