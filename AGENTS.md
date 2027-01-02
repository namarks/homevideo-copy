# AGENTS.md

Guide for AI agents (Claude, Codex, others) working in this repo. Several agents
work on it in turn, and the repo is the only shared ground between them, so
keep it the source of truth: decisions go in this file or the README, not only
in a chat.

Read the [working agreement](#working-agreement) before you start.

## Setup this repo is built for

- **Storage:** a NAS on the LAN holds the raw tapes (hundreds of GB). Read
  them in place over the network; never copy the whole archive.
- **Compute:** one machine (here a Mac mini) does detection and encoding, one
  tape at a time. Everything except the optional Apple Vision OCR also runs on
  Linux.
- **Inputs:** one file per digitized tape, typically `.mov` DV video with PCM
  audio, interlaced NTSC with two mono audio tracks. File creation dates are
  capture dates, not shooting dates. Some tapes show a burned-in camcorder
  date on screen, and a single tape can show several different dates.
- **Raw tapes are read-only.** Never modify, rename or move a source file.
  Write all output to a separate folder.
- **Nothing personal in the repo.** This repo may be public. Real names,
  places, dates of birth, family details, the owner's machine paths, NAS
  addresses and credentials never go in code, tests, docs, commit messages,
  PR descriptions or review comments. Tests and the demo use made-up people.
  A household's own settings live outside the repo (the site's `site.json`
  and its settings, job scripts, private notes).

## Working agreement

Claude and Codex both work here, and the repo owner decides priorities. These
rules keep the agents from overwriting each other.

### Roles

- **The owner** sets priorities and merges PRs. They talk to Claude in a
  Claude project, not in GitHub, so questions for them go there.
- **Claude** plans and does most of the work. It can call Codex directly on
  the build machine with `codex exec` (start it with stdin from `/dev/null`,
  or it waits forever).
- **Codex** reviews every PR, and does work Claude or the owner hands it
  directly.

### Tasks and status

- No issue is needed before starting work. The PR description says what
  changed and why; that, plus git history, is the record.
- Use a GitHub issue only for a bug or follow-up you find but won't fix in the
  current PR (for example a review finding that applies elsewhere), so it
  isn't lost.
- Task state never lives in a tracked file.

### Branches and checkouts

- One branch, one writer. Name the branch for its owner: `claude/<slug>` or
  `codex/<slug>`. Never push to another agent's branch; put feedback in the PR
  review.
- Nothing reaches `main` without a PR and a clean Codex review (comment
  `@codex review` to review a new head). That includes changes to this file.
- On the build machine, each agent works in its own git worktree under
  `~/worktrees/`. The main checkout under `~/repos/` stays a clean checkout of
  `main`, used only to run the tool on tapes. Don't edit code there.

### Approvals

A comment from another agent is information, not approval. Only the owner
approves a merge, writing anything to the tape share, or deleting output.

## Code Review Rules

- Flag anything that could modify, move or delete a source tape, or write
  inside the raw-tape share.
- Flag a `clips.json` change that renames or removes a field without bumping
  `schema`.
- Flag tests that need real footage, and any committed footage, NAS path or
  credential.
- Flag any personal detail (a real person's name, a home town, a birth date,
  the owner's machine paths): this repo may be public.

## Layout

```
src/homevideo/
  probe.py    ffprobe wrapper -> ProbeResult (codec, fps, tags)
  detect.py   PySceneDetect scene detection + short-scene merging
  split.py    ffmpeg command building and clip cutting (copy / reencode)
  dvmeta.py   recording date/time packs stamped in a DV stream
  dates.py    `homevideo dates`: read on-screen recording dates into a review export
  stills.py   still frames per clip, contact sheets per tape
  batch.py    `homevideo batch`: resumable index + clips stages over a folder
  score.py    `homevideo score`: cut list vs hand-timed reference events
  events.py   `homevideo events`: copy events.json (titles, places) onto clips
  tagging.py  `homevideo tag`: write date, title, description into the clip files
  datemerge.py `homevideo merge-dates`: date fields from a review export into clips.json
  catalog.py  `homevideo catalog`: one readable page of every tape's events
  people.py   `homevideo people`: named people per clip from Immich's face recognition
  scenes.py   `homevideo scenes`: one stream-copied video + XMP sidecar per event
  clipmoves.py `homevideo move-clips`: clips to the neighbouring event, as asked on the site
  recut.py    ...and events that start or end at another second, or are split
  estimates.py `homevideo estimates`: reviewed date estimates for undated scenes
  trim.py     `homevideo trim`: leave a stray fragment at a clip's edge out of its scene
  site/       `python -m homevideo.site`: family web app (grid, filters, search, edits); stdlib only
              (site/meaning.py: search by meaning, with a small model in Ollama)
              (site/understanding.py: understanding.db, one record of what every tool found)
  transcribe.py `python -m homevideo.transcribe`: what was said in each video (whisper.cpp), for the site search
  describe.py   `python -m homevideo.describe`: what happens in each moment of a video, told by Claude from a few pictures (they leave the house), for the site search
  importer/   `python -m homevideo.importer`: what is sent to the Uploads page, into the library
  recipes/    `python -m homevideo.recipes`: family recipes as plain schema.org files; stdlib only
  pictures.py HEIC/RAW reading for Pillow (pillow-heif, else sips on a Mac, else ffmpeg)
  faces/      `homevideo faces`: native face engine (buffalo_l via onnxruntime), faces.db,
              read-only Immich export + import (replacing Immich), video scan,
              tracks, people per video, clustering and naming (scan/tracks/cluster/...)
camera/       From Camera, a small program for a Mac (Go): photos from a Sony camera on the same
              Wi-Fi to the site, by themselves; its README says how it works and its rules
prompts/      prompt + answer schema for describing a tape from its sheets
scripts/      describe_tapes.py: runs Codex over indexed tapes to write events.json;
              deploy-site.sh: move the family site's checkout, restart when needed;
              try_searches.py: tries searches as the page does them, on copies, and scores them
  cli.py      `homevideo` CLI, clip records, clips.json / clips.csv writers
reference/    hand-timed event starts per tape (ground truth for `score`)
tests/        pytest; fixtures synthesize tiny tapes with ffmpeg
  browser/    smoke.js: the family site walked in a real browser (Playwright)
docs/         site-design.md: how the family site is put together, what a change must touch;
              getting-started.md: tapes to a running site for a new user (keep it in step)
```

## Conventions

- Python 3.10+, standard library plus `scenedetect` and OpenCV. Shell out to
  `ffmpeg`/`ffprobe`; don't add a Python ffmpeg binding.
- Lossless first: stream-copy intra-only sources (DV etc.). Re-encode only when
  a frame-exact cut needs it, or when the user asks for smaller files.
- Every new step adds to the sidecar schema below rather than inventing a new
  file. Add fields; don't rename or remove them without bumping `schema`.
- Tests must run without real footage: generate inputs with ffmpeg `lavfi`.
  Run `pytest -q` before opening a PR.
- Small PRs, one feature each, with a description of what changed and how it
  was tested. PRs get a review before merge.
- Don't commit footage, clips, or NAS paths/credentials. `.gitignore` blocks
  common video extensions.

## Output layout and sidecar schema

`homevideo split TAPE -o OUT` writes `OUT/<tape stem>/`:

- `<stem>_clip001.<ext>` … one file per clip. `ext` is the source's container
  for stream copies (`.dv` becomes `.mov`), `.mp4` for re-encodes.
- `clips.json` (schema below) and `clips.csv` (the `clips` list, flat).

```jsonc
{
  "tool": "homevideo 0.1.0",
  "generated_at": "2026-01-01T12:00:00+00:00",   // UTC
  "source": {
    "file": "03.mov", "path": "/abs/path/03.mov",
    "duration": 3600.1, "video_codec": "dvvideo", "fps": 29.97,
    "width": 720, "height": 480, "has_audio": true,
    "creation_time": "…",  // container tag; usually the CAPTURE date, not shooting date
    "timecode": "00:00:00;00",
    "tags": { }            // all container + video stream tags, lowercased keys
  },
  "settings": { "mode": "copy", "threshold": 27.0, "min_clip_seconds": 2.0 },
  "clips": [
    {
      "index": 1,
      "file": "03_clip001.mov",          // null on --dry-run
      "start": 0.0, "end": 41.208, "duration": 41.208,   // seconds in the source
      "start_timecode": "00:00:00.000", "end_timecode": "00:00:41.208",
      "recorded_at": null,               // ISO 8601 shooting date/time when known
      "recorded_at_source": null,        // "dv-timestamp", "on-screen" or "manual"
      "dv_timestamp": null,              // raw DV stream stamp; capture clock on analog transfers
      "keyframes": ["keyframes/03_clip001_1.jpg"]   // batch only; relative paths
    }
  ],
  // batch only:
  "stages": { "index": "done", "clips": "pending" },   // clips: pending | done | partial
  "sheets": ["sheets/03_sheet01.jpg"]
}
```

`events.json` beside `clips.json` groups consecutive clips into family events
(format in `src/homevideo/events.py`). `homevideo events TAPE_DIR` copies each
event onto its clips as `event`, `title`, `description`, `setting`, `location`
and `people_summary`, adds an `events` list to the manifest, and fills a
missing `recorded_at` from the event's `on_screen_date` with source
`on-screen-described`. Descriptions say only what is visible; names of people
come from face tagging or from a person, never from a guess.

Where `recorded_at` comes from, strongest first, in `recorded_at_source`:
`manual`, `dv-timestamp`, `on-screen` (OCR read the burned-in date in this
clip), `on-screen-event` (OCR read it in another clip of the same event),
`on-screen-described` (read off a still when the event was described),
`on-screen-inherited` (carried forward from an earlier clip; a guess). The
order of the steps is `dates` (to a `--out` export), `merge-dates`, `events`,
`tag`. `homevideo merge-dates EXPORT OUT` copies only the date fields into the
live `clips.json`, so a long OCR scan never collides with other steps.

`homevideo people OUT --key-file FILE` reads, from an Immich server that
scanned the `keyframes/` stills as an external library, which named people
appear in each still, and writes `people` (names) and `unnamed_faces` (count of
face clusters nobody has named yet) on each clip. It only searches Immich, and
the API key is read from a file and never printed. Names come from Immich or
from a person, never from a model's guess.

`homevideo tag TAPE_DIR` writes each clip's `recorded_at` (as
`creation_time`; a bare date gets noon), title and description into the clip
file by stream copy, and records what it wrote in the clip's `embedded_tags`,
so a later run only rewrites clips whose metadata changed. With
`batch --clips-out`, the manifest's `clips_dir` says where the clip files are.

`homevideo scenes OUT --dest DIR` joins each event's clips into one video,
`DIR/<stem>/<stem>_sceneNNN.mp4` (`.mov` when the clips are MOV, e.g. stream-copied DV,
which MP4 cannot hold), by stream copy (an event whose clips have
different stream settings is skipped and its record gets a `problem`). Beside
each video it writes `<file>.mp4.xmp` with title, description, date
(`exif:DateTimeOriginal`, midday), `Iptc4xmpExt:PersonInImage` and tags in
`digiKam:TagsList` / `lr:hierarchicalSubject` (`People/<name>`,
`Occasion/<name>`, `Activity/<name>`, `Tape/<stem>`, and `Date/Approximate` or
`Date/Undated`). An event with no dated clip gets a `date_estimate`
(`date`, `precision` month | year | range | before | after | guess, `between`, `basis`), placed by its
position on the tape between the dates around it: from the dated
events before and after it on the tape, or, for a tape with no dates at all,
from its numbered neighbour tapes (their whole span when they were filmed out
of order; one side only at the ends of the numbering). With
`--undated-span START:END`, tapes nothing can date get `precision: "guess"`
(plus `span`): a placeholder spread over that span in natural tape order,
sliced by event count, tagged both `Date/Undated` and `Date/Approximate`.
`homevideo estimates OUT --file FILE` records estimates a person reviewed
(JSON `{"<tape>": {"<scene>": {"date", "between": [low, high], "basis",
"confidence"}}}`; `date` may be left out for an era) in the manifest under
`reviewed_dates`, keyed by scene number, each with the `clips` span
(`[first_clip, last_clip]`) it was reviewed for. `scenes` uses
such an entry in place of the automatic estimate, as a `date_estimate` with
`reviewed: true` (plus optional `confidence` low | medium | high, and
`era: true` when only the range is known), for as long as the scene still
covers those clips; a date on the clips themselves always wins, and the scene
stays `Date/Approximate`. A tape named in the file has its whole set replaced.
The manifest gets `scenes_dir` and a
`scenes` list (one record per event: `scene`, `file`, `first_clip`,
`last_clip`, `date`, `date_source`, `date_estimate`, `people`, `tags`,
`source` (`file`, `start`, `end`, `start_timecode`, `end_timecode`: where the
footage sits in the original tape file), `fingerprint`, `video_fingerprint`,
optional `problem`); a later run rejoins a scene only when its clips or the
video's own tags changed (`video_fingerprint`), and otherwise rewrites just the
sidecar when it changed. The sidecar carries the source as
`dc:source` "<file> <start>-<end>" and a closing "Original: <file>, <start> to
<end>." line in the description; the video's own tags leave that line out. Scene files an earlier run wrote that no longer match an
event (events merged or split) are listed in `stale_scene_files` and never
deleted: removing output on the share is the owner's call. Stored times are midday plus one minute per scene, so
scenes sharing a date keep tape order. `--dry-run` plans without writing; `--tape NAME` limits it.
`--face-regions WxH` (the frame size Immich stores for the scenes, 640x480 for
the tapes) adds an MWG `mwg-rs:Regions` block to each sidecar: one
whole-frame Face region per person in `people` (the catalog knows who, not
where, so no position is guessed). Immich (face import from metadata on) reads
them for videos too and adds a named face per region, joined case-insensitively
to that login's person of the same name (a new person if the login has none);
re-reading a sidecar replaces only metadata faces, never machine-learning ones.
`--skip-faces FILE` (JSON `{"<scene file>": ["<name>", ...]}`) leaves out people
Immich already found on a scene. Sidecars without names stay byte-identical. A
sidecar that loses its whole region block does NOT drop faces Immich already
imported: delete those through the faces API.

`homevideo trim TAPE_DIR --clip N [--from S] [--to S] --reason TEXT` records
on a clip which part of the file is its own footage, as `keep` (`from`, `to`:
seconds into the clip file; `reason`), for a clip that opens or ends with a
second or so of an older recording the splitter folded into it. The clip file
is never changed. `scenes` then joins only that part (ffmpeg concat
`inpoint`/`outpoint`, still stream copy), narrows the scene's `source` span to
match, lists the parts in the scene record's `left_out` (`clip`, `from`, `to`,
`reason`) and counts `keep` in both fingerprints. `--from` must fall on a
keyframe (snapped within one frame, refused otherwise: that needs a
re-encode); the end is cut at a decoding time, so a frame or two shown just
before `to` can go with the fragment. `--clear` uses the whole clip again.

Movies and TV play through the site
(`site/media.py`) and the TV app, and the `homevideo jellyfin` command is gone.

The list of movies and TV (`site/medialist.py`, `serve --media-list FILE --movies-root DIR`):
one SQLite file, kept by the site itself, that says what each title is and which file below
DIR (`Movies/`, `TV/`) it plays. The site reads it; whatever imports discs adds to it with
`add_movie`/`put_movie`, `add_show`/`put_episodes`, on the same machine. What a title is comes
from `site/titlelookup.py`: movies from TMDB (`--tmdb-key FILE`; its terms want the credit on
the Movies page kept), shows by TVDB's numbers from skyhook.sonarr.tv. Titles that were in the
library when Radarr and Sonarr kept this list still have the numbers they had there; the ones
added here start at 1001 (episodes 100001), so no number ever means two things. Never renumber:
`m12`, `s1`, `e34` and `x12-...` are what progress, light versions, visibility and extras hang
on. `refresh-media-list` looks everything up again and forgets videos that were deleted (not
when all of a kind is gone: that is an unmounted share). `backup
--media-list FILE` copies it with the other databases.

The importer (`python -m homevideo.importer run --config site.json --clamav DIR`, kept running
beside the site on the same machine) puts what arrives in the uploads folder, or in "Drop
movies here" beside it, into the library, one upload at a time: `importer/importer.py` checks,
converts and files it, `appletv.py` has every ffmpeg command for a file Apple's players can
play, `soundtracks.py` tells the film's own sound from dubs and commentaries and marks them the
way Apple's player reads, `reading.py` (with `pictures.py`, `lines.py`, `read_pictures.swift`)
makes text of a disc's picture subtitles with the Mac's text recognition, `checks.py` has the
virus check (ClamAV's `clamscan`, started per file) and the quiet hours (`--quiet`). Only
Python, ffmpeg and ffprobe open files of the library: another program that does so for the
first time on a Mac can wait forever for an answer to a question on a locked screen, and every
read of the share with it. It writes in the library, so when the site's `movies-root` is
mounted read only, `--library` is the same folder where it can be written. It ends between two
uploads when its own code has changed, for whatever keeps it running (launchd) to start the new
one. The tests must pass with ffmpeg 6 and with 8, which work out copied sound's times
differently (`counts_first`). `soundtracks` and `subtitles` do their part again for a movie
that is in the library; not once it has light versions, which belong to the exact file.

Disc extras (`site/extras.py`): the bloopers, deleted scenes, trailers and documentaries
of a movie's disc are videos in `Extras/` inside the movie's folder, described by
`Extras/extras.json` (`file, title, row, seconds, video, audio, resolution`, written by
whatever imported the disc; the site only reads the library). `GET /api/media/movie/<id>`
answers `{movie, extras, chapters}`: extras in the order of `ROWS` (`bloopers, deleted,
trailers, documentaries, more`), chapters from the movie file (`title` null when it only
counts), each with a picture at `/media/still/<id>/<n>` (made once, in the art cache). An
extra's id is `x<movie's number>-<8 hex of its file name>`; it plays at `/media/file/<id>`, keeps
its place through `/api/progress`, is seen by whoever may see its movie, has no offline
copy, and stays out of `continue`. One without a title is "Extra 3" (`named` false) until an
admin names it (Manage > Name disc extras, `view=extras`; site.db `extra_names`, latest row
wins, so an import run again keeps the names while the file names stay the same).

Movies on the website (`static/js/movies.js`; menu "Movies and TV", on a phone under More, and a
tile on Home; Movies, TV shows and Discs and requests are tabs on its pages (`data-watch`, nav.js); addresses `view=movies`, `movie=<id>` and, while something plays, `play=<movie
or extra id>`; the top bar's box finds what is listed there, as it does on People and Family
trees: `FINDERS` in finder.js; there is one search box in sight at a time): posters, a movie's page (its extras in their rows, its chapters) and a
player, from the same `/api/media` answers and files the apps use, and the same
`/api/progress`. `/api/library` says who has it: `movies_page` is true for admins only
until one turns on "Show them on the website too" (Manage > Sharing;
`POST /api/site {movies_for_all}`, site.db setting `movies_for_all`), then for every login
that may watch. Who may watch is one choice per login for the apps and the website alike:
"Movies and TV shows" under Manage > Logins (`users.can_watch`; until an admin has said,
`--media-logins` decides: `App.can_watch_media`). The apps read `/api/media` whether or not
the website shows movies yet (`movies`). `sourceOf` in movies.js is the one place that says
what the player is given: the stream of the movie or extra when it has one (below;
`streamFor` in search.js picks HEVC or H.264 by what the browser has), else the file itself,
which is also what follows a stream that fails. A browser that can't play the
file (`playsHere`: most have no Dolby sound, some no HEVC) says what is missing. Safari
plays a stream by itself and its controls switch soundtracks and subtitles. Other browsers
use hls.js 1.7.5 (static/hls.js, the package's dist/hls.min.js unchanged, Apache-2.0,
static/hls-LICENSE.txt; loaded the first time a stream plays; js/stream.js), with menus
under the player; it needs `data:` and `blob:` in the page's `media-src`. TV series are not on the page yet.

Add (`site/added.py`, `serve --family-root DIR`; menu "Add photos or documents", address
`view=add`; every login that may edit, or only those in `--family-logins`): the family's own photos, videos and documents, which
belong to whoever added them. Nothing is sent before "Who can see these?" is answered, nothing
is chosen for them, and the owner and the rule are written in the same step that lists the
thing, so it is never seen by more people than its owner said. A file goes up in pieces like a
movie's (`POST /api/add`, `/api/add/<id>?at=`, `/api/add/<id>/finish`) and lands under a
readable name: `DIR/<login>/Photos and videos/<year>/`, `DIR/<login>/Documents/`; what is
still arriving is in `DIR/.sending`. DIR is never created by the site (an unmounted share).
"Put them in an album?" on the same page (add.js, `albumHtml`): a new album or one that is
there; each file is put in it (`POST /api/albums/<n>`) as soon as it has arrived. The album
gives nobody the right to see anything: each login finds in it what it may see. A video that
was added gets its copy for playing at once (`Photos.make_ready`), not at night,
unless this computer's own disk is short of room (`SCREEN_FREE`).
Until there is a second copy of DIR (`--family-backed-up` says there is), the page tells
people to keep their own. The file input has no `accept`: with one, an iPhone sends a
converted copy instead of the photo itself.
Its owner can delete it ("Delete" beside "Change who sees it"; `POST /api/deleted`): a row in
site.db `deleted`, which `Access` checks before any rule or owner, so nobody sees it, an admin
neither. The file stays put for 30 days (`DELETED_DAYS`), and "Recently deleted" (`view=deleted`,
only for whoever deleted it) puts it back as it was or deletes it for good (`Added.erase`: the
file, the pictures made of it, its faces, what was written about it; its number and its
name in the folder are never used again, so nothing new inherits an old link or picture). Only files under DIR can be deleted, whatever a row says.

Faces in what was added (`site/newfaces.py`, `serve --face-models DIR [--faces-python PYTHON]`; off
without it; DIR is what `faces add-photos --models` takes): within a minute or so of its arrival a
photo is looked at by a program of its own (`faces/look.py`; the site still needs neither numpy nor
onnxruntime), one at a time, at a low priority, which ends a minute after the last one. It names a
face the way `add-photos` does: a guess (`engine`, unlocked), which shares nothing. On a photo that is
somebody's own, faces nobody has confirmed are sent only to its owner (when that is an admin) and the
keeper, whoever else it is shared with (`App.photo_seen`). The site writes, photo and note together (faces.db `face_look`),
so it goes on after a restart and looks at nothing twice; what was added before it was switched on is
looked at too. One that can't be looked at is tried three times; Manage, Server says what waits and
why. A RAW beside its JPEG is left out, and so is what the site copies from someone's iCloud.
What somebody added is theirs, so the faces on it help to name faces on that person's own photos and
on nobody else's: `add-photos`, `group` and `cluster` leave them out (`store.nobodys`), and so must
any new tool that learns from faces or counts them for a page. Nor does anything help that the
owner or the keeper may not see, or that was deleted (`NewFaces._not_to_help`).

A camera's RAW files (`added.RAW_EXT`) are taken from a program that sends them, not offered on
the page: a photo like any other where this computer can open them. With `aside: true` in `POST
/api/add` (a RAW whose JPEG is sent too) it is only kept, in "Other files", so that no photo is in
the library twice; with `aside: true` in `finish`, only when it can't be opened. The answer is then
`{aside: true}` and no key. The one that does this is `camera/`.

What an iPhone sends by itself while the app is closed (`web/phone.py`): iOS does the
sending for the app (PhotoKit's background upload), one request per photo with the whole
file as its body, so with no pieces and no cookies: `Authorization: Bearer <session
token>`, which works for `/api/phone/` and nothing else. `POST /api/phone/check` is a
trial for logins that may add: it says how much arrived and its SHA-256, and keeps
nothing. iOS first asks `OPTIONS` whether a file can carry on where it stopped; the
answer is 501 (no), and it sends it again from the start.

A daily copy of someone's iCloud photos (`site/icloud.py`, `serve --icloud-root DIR
--icloud-python PYTHON --icloud-logins LOGIN,...`; page `/icloud`): off until a login is named
there, and invisible to every other login. Apple has no sign-in for photos only: what is kept
opens that person's whole iCloud on the web. So, and a change must keep to all of it:
the password never reaches the server (Apple's sign-in, SRP, takes two proofs made with it,
which `static/srp.js` works out in the person's browser; a request that carries a password is a
fault); `/icloud` is a page of its own that loads only `icloud.js` and `srp.js` under the
strictest rules (`web/icloud.py`), shows nothing anyone typed on the site, and says that it is
not Apple's; the sign-in is kept in DIR, which is on the site's own computer, for its user only,
in no backup, log, answer or tracked file; only `icloud_helper.py` touches it, a separate
program in a Python of its own (`site/icloud-requirements.txt`, pinned by hash) that can sign
in, list, fetch and sign out, and nothing that changes an iCloud; "Disconnect" signs out at
Apple and deletes it, and so does turning the login off. Copies are made by a thread of the site, one
at a time for everybody, within `--icloud-hours`, and go through `Added.bring`: private, the
owner's, checked against the sums made while they arrived, and not kept twice when the same
file came another way. `seen.db` says what came already by iCloud's own number, so what somebody deletes
here doesn't come back. Files the site can't show go to "Other files" in their folder. The
moving half of a Live Photo is `IMG_1_HEVC.MOV` beside `IMG_1.HEIC`, a hidden row like the
imported ones, and `Added._put` keeps any other picture from having that name. A sign-in that
ran out is said on that person's Home and on the keeper's, and so is a copy that stopped for want
of room: on the family's storage, or on the site's own computer (`OWN_FREE`), which holds no
originals, only the databases and the small pictures.

Uploads (`site/uploads.py`, `serve --uploads-root DIR`; "Add movies and TV" under your name, address
`view=uploads`; admins only): movies and TV sent to the library from a browser or another
program (Slipcase uses the same `/api/uploads`). A file goes up in pieces (`POST
/api/uploads/<id>/files/<n>?at=<bytes>`, 8 MB at a time, each with its SHA-256), so a cut
connection costs one piece; starting the same files again answers the same upload and says
how much of each is there. `GET /api/uploads/search?kind=movie|tv&name=` says what a name could
be, `/api/uploads/shows` which shows are on the list, `/api/uploads/episodes?id=<TVDB number>` a
show's episodes, also of one that isn't in the library (then from
skyhook.sonarr.tv). The site doesn't import anything: DIR is shared with the importer (above),
a separate program that checks, converts and adds. The two meet only there, one folder per
upload, whose place says who has it (`sending`, `ready`, `working`, `stopped`, `added`); each
hand-over is one rename. The docstring of `uploads.py` is the contract (`upload.json` by the
site, `status.json` by the importer): change it there and in the importer together. While
something big is copied to a network share, each small read of it waits its turn, so
`GET /api/uploads` answers from what a thread of its own read last (`Latest`; `age` in the
answer), with what was done on the site since (`Uploads.brought_up`): a new thing for that page
that has to be read from the share goes in `App._uploads_read`, never in the request. A file is
stored by number, never by a name somebody sent; DIR is never created by the site (an
unmounted share would fill this machine's own disk). Cancelling deletes what arrived, never
the sender's files. The sums let the importer say that the sender's copy can go: it must
read the files back first.

Discs and requests (`site/discs.py`; a tab under the menu's "Movies and TV", address
`view=discs`): the discs that go into the library one by one, and the titles people would like
to have. It follows `movies_page`: for a login without Movies on its page every address of it
answers 404. A disc's state is worked out on every request from the media list and the
uploads; site.db (`discs`) keeps only what they can't say (`copied`, a second copy, a disc
with only extras that is done). A season's disc is in the library when all of the season's
episodes are. A request is a note that starts nothing: a movie's is over when the movie is in
the library, a show's when an admin says so. Admins see on the menu entry how many others
asked for since they last looked. The whole list can be put in once, pictures included:
`python -m homevideo.site import-discs --db site.db discs.json` (the file's form is in the
docstring of `discs.py`; `--dry-run` checks it). Such a list says what somebody owns, so it
never goes in the repo.

Offline viewing (`site/downloads.py`, `serve --downloads-root DIR`): a phone asks
`GET /api/media/<id>/download` what to keep for a movie or episode. One that plays as it
is, is at most 1920 px wide and 6 GB gets `use: "original"` (`/media/file/<id>`); any
other gets `use: "copy"`, a phone copy (HEVC at most 1920 px, HDR kept as HDR, AAC
stereo; the Mac's hardware encoder first, else libx265, else H.264) that `POST` on the
same path puts in line to be made, one at a time, and `/media/download/<id>` serves once
`copy.state` is `ready` (`none | queued | making | ready | failed | unavailable`, with
`progress` while making). Copies are named `<id>-<key>.mp4`, the key following the
original's size and time (not its path: a moved library keeps its copies, so nothing
joins `move_paths`), so a replaced file gets a new copy and the old one goes;
the module only ever deletes names it wrote, and never touches an original. Same
visibility as `/media/file`. `POST /api/progress` takes an optional `at` (seconds since
1970) for a position kept offline and sent later: it is kept only if nothing newer is
stored (`kept` in the answer). Session cookie: `homevideo_session` (`family_session`,
its earlier name, is still read and set beside it for older apps; `OLD_COOKIES`).

Streaming movies (`site/streams.py`): a movie from a disc is too big to send to a phone,
a browser or a TV elsewhere, so `python -m homevideo.site make-streams --config site.json`
makes light versions once, ahead of time, into `streams/` in the downloads folder, one
folder `<id>-<key>` per movie, episode or extra (what is of a DVD's size first, which takes minutes, not hours; movies first within each; the key as for the copies above; `.part` until whole). It
is an HLS stream of single files cut by byte ranges: HEVC at 1080p and 720p (`VERSIONS`:
quality-based, slow, capped; HDR stays HDR), 720p in H.264 for a player without HEVC
(a film no wider than a DVD's, `DVD_WIDTH`, has only that one, which is then in every list),
every soundtrack as AAC stereo and every text subtitle track by itself, and small pictures
for scrubbing. A film starts with its own soundtrack (the one the file marks as its default,
never a commentary: a track marked or named so), the only one with `AUTOSELECT=YES`, or a
player would start a French film with an English commentary; the page's player adds
subtitles in the browser's language when that soundtrack is in another, else its forced ones (`subtitlesFor` in
search.js; the apps do the same). `GET /api/media/<id>/stream` (also `stream` in `/api/media/movie/<id>` and in each of its extras)
answers `state` (`ready | none`), `src` (HEVC; for a DVD's size the H.264 one),
`compatible_src` (H.264 or null),
`qualities` (each with a `src` that keeps to it), `audio`, `subtitles`, `hdr`, `secs` and
`original` (`src`, `kbps`, `playable`). The TV at home plays the original; everything
else the stream, or the original while there is none. Every track's clock starts at 0
with the picture: keep that when changing the ffmpeg command, or sound and picture
drift apart. The job is separate from the site, one at a time (a lock), starts no movie
outside `--window`, and drops the stream of a movie that left the library (none while
the library looks empty). Run it from a daily timer so that every new movie gets its
versions; it looks again after each one, so a movie that came in goes before the extras of its size. A phone's copy of a movie that has them is put together from them (picture and
main soundtrack, nothing encoded again). Discs seldom name their soundtracks, so two in
one language are "English" and "English (2)": `name-soundtracks --config site.json ITEM
NAME ...` names them in what is already made (and brings all of its playlists' track lines up
to date); a stream made again needs it again. A name such as "Spanish (Latin America)" also
sets the region (`REGIONS`): Apple's menu shows most tracks by language only, and one
`AUTOSELECT` subtitle track per language, so a second one isn't that and says its name instead
(`_track_lines`). Safari plays streams and files by itself and picks a soundtrack in the
viewer's language: `startWithFilm` in stream.js puts that right.

`python -m homevideo.site serve OUT --db FILE` is the family's browsing site:
a grid of every written scene (scenes with a `problem` are left out), filters
for people, occasion, activity, decade, year, season, tape and status, a
search box that turns words into those filters ("Gilbert birthday 1990s"), and
a scene page that streams the video from the manifest's `scenes_dir` (or
`--media-root`) with byte ranges. It reads `clips.json` and `keyframes/`
only and never writes under OUT or to the share. Logins, edits (title,
description, place, date, approximate, people, occasions) and comments live
in the SQLite file; an edit is a history row per field, and the latest
non-null row wins over the pipeline's value. `export-edits` prints the
current edits keyed by `<tape>:<scene>`; `homevideo scenes --edits FILE` applies them: title, description and people
replace the pipeline's, occasions replace the ones read from the words, and a
full date not marked approximate becomes the date (`date_source: "manual"`)
while a month, a year or an approximate date becomes a `date_estimate` with
that precision and basis "family's edits on the video site". A place
becomes a `Place/<area>/<spot>` tag (sidecar) and GPS becomes
`exif:GPSLatitude`/`exif:GPSLongitude` in the sidecar only. A title, description or date edit changes the video's own tags, so
`scenes` rejoins that scene (stream copy). Standard library only: no new
dependencies.
Logins have `can_edit`, `is_admin`, `can_watch` (movies and TV shows), `movies_only` (those and
nothing else: below, "Who may see what") and `disabled`. A login can start with no
password: `user --no-password` (or an admin under Manage > Logins) adds
it, and `invite` (or "Make a welcome link") gives a one-time link
`<url>/#welcome=<token>` (14 days; a new link replaces the old one; only its
hash is stored) where the person chooses their own password and is signed
in. The app drops the token from the address bar on load. Admins also turn
logins on and off and make password-reset links the same way; anyone can
change their own password under Account. `serve --public-url` sets the
address used in links made on the site.
The "Area" boxes suggest towns as you type (`GET /api/places?q=`), typos
forgiven: areas already on the videos first, then an offline town list made
once with `fetch-places -o FILE` (GeoNames cities of 15,000+ people, CC BY
4.0; US towns read "Town, State", others "Town, Country") and passed to
`serve --places FILE`. Without it only the areas already used are suggested.
One answer for a tape: where other videos of the tape have no place yet (no area, no
spot, no map point; "Blank or noise" ones don't count), Help label and Edit details
offer "Same town for the other N videos on tape T with no place yet" under the Area box.
Ticked, the saved video's area goes to those videos (`POST /api/tapes/<tape>/area
{area}`, editors; only videos the login may see, and never over a place someone gave).
Which videos still have no place is asked again inside the transaction that writes
(`add_edits_many(keep=)`, `BEGIN IMMEDIATE`), so a place someone gave meanwhile stays.
The rows are written at one moment (`Store.add_edits_many`), so Recent changes lists
them as one change ("Changed the area of 12 videos on tape 13") with one Undo, and
leaves the change out for a login who may not see every one of those videos.
`serve --faces faces.db` turns on face naming. Faces live with People: the
scene page, Edit details and Help label show a cast row (the video's People
list as shown, edits included; one round face crop per person, their largest face on a still; people with no face show an
initial; unnamed faces follow as "Who?"; on a video's own page they, Add person and the
row of who is on screen are behind one line, "12 more faces have no name yet", which opens
them and keeps them open from one video to the next, `state.naming`), and while the video plays the people
in the shot on screen (last still at or before the playhead, or a face tagged
on a video frame within 3 s) light up. On the scene page a person opens their
other videos; a "Who?" face, or any face while editing, opens the Faces sheet
on that picture with "Who is this?" open. The sheet covers the page, so a video that
was playing waits while it is open and goes on when it closes (`fx.resume`). The sheet is
built for going through a video's faces: the picture is shown as large as the window
allows, up to three times its size (`fitPicture`; a tape's still is 640 px wide and a
face in it a few dozen), and beside it (under it on a phone, where the picture stays
at the top) the face asked about is shown again, larger, over the names it could be.
Each name is a button with that person's picture and a key, 1 to 9 (`faceNames` in `search.js`: the
site's suggestion, the people in this video with their face from this video, then the
people most often on this tape and on the videos at large; never a pet, `pet` in
`/api/people`, nor someone born after the video was filmed, three years' grace for an
estimated date, whichever of those the name came from; any name can still be typed).
A name picked goes with the id the People list has for that person (`data-pid` on the
button, sent as `name_id`, also for the look-alikes named after it), so the face goes
to whoever the button showed. A name saved, the next face without one
is asked about (`nextFace`: one in the same picture while it has any, else the largest
anywhere), after the look-alike offer below is answered when there is one. "Skip" (S)
passes a face over until the sheet is next opened, N asks about the next face, Z undoes
the last save, and "Play this moment" (P) plays the video from two seconds before the
picture to three after, over the picture. The header counts the faces without a name;
"Name them one by one" under the cast row opens the sheet on the largest of them.
Naming while watching (`nowtag.js`, the scene page, logins who may edit): once the video
has played, a row under the cast shows the faces nobody has named that are on screen at
that moment (`nowFaces`: those on the still of the shot showing, and video faces whose
track spans the moment, `on: [start_ms, end_ms]` on a video face from
`FaceStore.face_spans`, or within 3 s of their frame when they have no track; one card
per unnamed look-alike group, `group` on an unnamed face; five at most, largest first).
Tapping one asks who it is in a panel right there, with the same picture name buttons,
a name to type, and "See the whole picture" for the sheet; the video is not covered and
plays on. The panel then says what was saved, with Undo, and offers the look-alikes
(`similar`, `elsewhere`) as the sheet does, without the choice of leaving some out; it
always has a way to close it ("Close", or "Not now" beside an offer). On a
phone held upright the player stays at the top of the page while a face is asked about.
The row keeps its height once it has shown a face, so the page under it does not jump. Name once: naming a face returns
`similar` (unnamed, unlocked faces in the same video that were in its unnamed
look-alike group or whose fingerprint is within cosine 0.5, Immich's grouping
default; never faces someone said are not that person) and `elsewhere` (the rest
of its unnamed group on other family videos; photos are left out). The sheet
offers both, and `POST /api/faces/group {scene, name, ids | group}` names them in
one batch (Undo re-syncs People on every video it touched). Unnamed faces whose
fingerprint is close to a named face in the same video carry `suggest`
("Walt Calloway?"). People stay one list per video: names from faces plus names
typed by hand, so someone who never shows a clear face can still be added. The
sheet shows the faces database's
boxes on each still; tapping one names it (`FaceStore.assign`, locked, or
`reject` for "Not X"), dragging a box adds a drawn face on that still or on
the paused video frame (media = the scene's video file, `frame_ms`). Stills
are looked up by their path under OUT, moved to `--faces-root` when the
faces database knows OUT by another path. A name given to a face also joins
the video's People edit (as the faces database spells it, after merges) and
is remembered in site.db `face_names`; when no face on that video carries a
face-given name any more (corrected, "Not X", Undo), it leaves People again.
Names typed into People by hand are never removed this way, and a
face-given name someone takes off People by hand stops being face-given. Undo: your own
changes, or any for admins.
A photo that doesn't know when it is from (a scan of an old print, or one dated by its
scanner) is dated by the family: `POST /api/photo/<id>/date` keeps it in site.db
(`photo_dates`, a row per change; faces.db and the file stay as they are) and
`App.photo_when` gives it wherever a photo's date is sent. The page asks where they are
looking at it: on the photo's details, and once for everything just added (`whenAsk` in
static/js/add.js).
The People page is a family album (`familyAlbum` in static/js/tree.js): the closest to
whoever is signed in first and large, each with what they are to them (`kinSays`), then
their brothers' and sisters' families, each parent's side, a partner's family, and who is
no relative last; nobody's videos or photos are counted there. The faces nobody has
named are a page of their own, reached from its foot and from Help with dates and
names ("Faces with no name yet"). The People page (header button "People"; the sidebar shows the eight most-filmed
people, a "Find a person" box and "See all people") lists everyone on the
family videos: named people, from faces and from People lists typed by hand
(`GET /api/people`), unnamed look-alike groups (not hidden), and a count of
faces in no group. Unnamed groups come likely family first: seen on the most
tapes (`tapes`), then in the most videos and photos, then the most faces (face count alone
put a crowd of strangers on top). Admins, the only logins sent a photo's
faces nobody confirmed, also get groups with faces on photos they may see
(`App.photo_group_faces`; a row's `photos` counts them, and a group only on photos
is listed too, its picture cut from a photo): the group's page lists those faces
after its videos, each with `photo`, `taken_at` and `crop` (`on_photos` counts the
photos), and assign, reject and Not family take them (`family_face_paths`,
`photo_groups_seen`), the photo catalog reading the faces again at once. An editor can answer a group "Not
family" (`POST /api/people/not-family {groups, on}`): the group is hidden in
faces.db (`FaceStore.set_hidden`, a `person_history` row, so Undo and `on: false`
bring it back), leaves the list for everyone, is listed under `aside` (the "Not
family" tab), and its faces carry `aside` so no cast row asks "Who?" about them.
Groups hidden any other way (Immich's own) stay out of both lists. A group's page
asks one question: "Is this X?" (Yes / Someone else / Not family) when it has a
`suggest`, else a name box and Not family; answering a whole group moves on to
the next one, and Undo comes back. `GET /api/person?name=|group=|loose=1`
gives one person's faces on the family videos (photos left out; ungrouped faces
clearest first) and their videos, each face with `fit` (cosine to the person's
average fingerprint, given when 4+ faces have one). A named person's page leads
with who they are: face, details line, close family (parents, partners, children,
siblings, grandparents, grandchildren; the rest is on the tree), then Family tree
and Edit (details, taking a relative off, adding one, rename or merge, all behind
Edit), then Videos, then a closed "Faces" section for checking names (open while
faces are picked). Group and loose-face pages stay faces first. Faces show one tile per
video (oldest first, a count, tap picks all its faces, "Show" opens them one
by one) and puts faces with `fit` under 0.3 first, one by one, as "Worth a look".
Each face also has `named_by` (`how`: apple | immich-hand | immich | engine |
site | none; `who`/`when` for site changes): machine guesses nobody checked
(`immich`, `engine`) get a "?" badge, and tapping the line under a face opens a
closer look (whole frame with the box, where the name came from, Open the video,
Not X). A named person's Faces are split in two so an answer visibly moves them:
"To check" (those guesses, every one with a "?"; Worth a look first, then by video)
and a "Confirmed" section below (faces a person named or said yes to, each with a
green "✓"; closed while there is anything to check). `/api/person?name=` counts the
guesses in all as `to_check` and sends them first, so the list is whole on the
first page. "Yes, these are X" shows its answer right above the faces (how many it
confirmed, how many were confirmed before, Undo), opens Confirmed and lights up the
faces it moved there until the next pick; with no guesses left the page says
nothing is left to check.
A person's picture (People list, Home, the tree, their page: `cover` in `/api/people`
and `/api/person`) is the face an editor chose for them, wherever the login may see
that face ("Change picture" on their page: `GET /api/person/pictures?name=` lists their
clearest faces this login may see, confirmed before guesses, bigger before smaller up
to 400 px, newer before older, one per photo or video; `POST /api/people/picture {name,
face}`, `face` null hands the choice back to the site). It is kept in faces.db
`person_portrait` (one row per person, an `edit_history` row per change, so Recent
changes lists it and `/api/faces/undo` takes it back; a choice made for someone merged
away carries over, and a face moved to someone else since is no longer theirs). With
no choice the site picks: a confirmed face on a photo at least 160 px across in the
original beats the stills from the tapes, else their largest face on a still as before;
bodies the face scan followed are never a picture. A photo face that is under 110 px on
the 480 px small picture is cut from the large one (`size: "large"`).
A named person's page also has details and a family. Details (`POST
/api/people/info {name, kind, sex, full_name, nickname, born, born_approx, died,
died_approx, notes}`, any editor; dates are partial ISO, "1967", "1967-05" or
"1967-05-17", with an "about" flag; `sex` only ever typed by a person and used
for words like "son" or "sister"; `kind` person | pet | friend, where friend means
"not family": a neighbour or a coach the tree should not offer; in every other way a
friend is a person, so `birth_years()` and the face engine's ages leave out pets only) and the family tree
(`POST /api/people/family {name, action: parent | child | sibling | partner |
change | remove | detach | couple, other, to, with, child_kind, family, kind, since, until}`, any
editor: the family builds it; every change is in edit_history
and undoable by whoever made it or an admin)
live in faces.db (`homevideo.faces.family`), keyed by person id, GEDCOM-style: a
`family` is one union with up to two parents and its children (a family may
have no known parents, so "Phoebe is Josephine's sister" needs no placeholder
people), `family_member` puts a person in it as parent or child (birth,
adopted, step, foster). Only those links are stored; brothers and sisters
(half where only one parent is shared), grandparents, aunts and uncles, nieces
and nephews and cousins are worked out (`FaceStore.family_of`). A new name in
the tree becomes a named person even with no face or video, and gets a page and
a place in the People list. Every change is an `edit_history` row (row before
and after) and `/api/faces/undo` takes it back. Merged people resolve to whom
they were merged into; a merged-away person's details fill in blanks.
`FaceStore.birth_years()` gives the face tracker known birth dates (people, not
pets). `homevideo faces gedcom --db faces.db -o tree.ged` writes the tree as
GEDCOM 5.5.1 for Ancestry-style software (named people with details or family
links, pets left out).
`homevideo faces ancestry EXPORT.zip|.ged --db faces.db` brings in a tree exported
from Ancestry (Tree settings > Export tree). It is a dry run unless `--apply`: the dry
run makes the very same writes on a throwaway (schema-upgraded) copy and prints matches, new people,
people it won't decide ("could be" several site people: nobody is added for them),
details filled, family links and conflicts. People match by first name (nicknames:
Walt = Walter), surname (birth or married), birth year (more than a year apart, two
when either is "about", rules a match out) and relationship (once one person is matched,
Ancestry's mother of that person pairs with the site's, whatever either name says);
`--match ANCESTRY=SITE`, `--new` and `--skip` decide by hand. Only blanks are filled
(full name, birth name, other names, sex, born, died; a less precise date of the
same day is refined). Other NAME lines (TYPE married/aka) and `_MARNM` become other
names; `TYPE birth`, or the main Ancestry name when the site knows the person by a
different surname that isn't a spouse's (Ancestry files women under maiden names),
becomes the birth name instead of the full name. First/middle/last name fill
blank name parts (GIVN first word = given, rest = middle; a maiden name's last name
is the site's, so Josephine Calloway becomes Josephine Ruth Calloway) and the full name is rebuilt
from them, unless the site has a different full name typed with no parts. NICK, or a
quoted name (Mary "Molly" Tolliver), fills the nickname. Site birth and other names
and Ancestry nicknames count for matching. Birth
and death places and source titles go into notes; disagreements are listed and the
site's value kept. Family links join the families the site has (nobody gets a third
parent or becomes their own ancestor) and nothing is removed. `--apply` backs faces.db
up (`<db>.pre-ancestry-<time>`, SQLite backup API) and writes one batch: new people get
a `person_history` row whose before is unnamed and hidden, so `FaceStore.undo(batch)`
(`--undo RECORD`) takes everything back. faces.db `meta` `ancestry_ids:tree:<Ancestry tree
id>` (from the GEDCOM HEAD) remembers, per import batch, which person each Ancestry id
became, so a later import of the same tree matches them again (skipping undone batches
and people whose name or birth year no longer fit; a file naming no tree remembers
nothing). A couple gets married or divorced (`DIV`) and its since/until dates only where the site has none (a different site kind is kept and listed as a conflict). Ancestry's media
(OBJE) are listed in the report with their Ancestry addresses; the files are not in the
export.
Faces found on the video itself are cut from it (`GET /media/vframe/<id>/<ms>`,
ffmpeg, two at a time, cached in memory per video file, with an ETag so the
browser asks again after a video is rebuilt); a group also gets `suggest`, the named person
whose average fingerprint is closest (cosine 0.5 or more). Editors pick faces
and name or move them (`POST /api/people/assign {ids, name}`) or take them off
(`/api/people/reject {ids}`, remembered as "not this person"); People on every
touched video follow. Admins rename a person (`/api/people/rename {name, new}`):
the faces database and every People list (hand-typed names too) change; a name
someone already has merges into them. A merge keeps what each face was: a
machine guess nobody checked (`source` immich or engine, not locked) stays a
guess under the new person, and only faces a person named or confirmed count as
checked. Undo takes any of these back (People-list
changes from a rename are kept in memory for Undo, so not across a restart).
Help label keeps two answers that change no video in site.db `label_marks`
(`POST /api/label-marks {kind, scenes, on}`, editors; `/api/library` carries them as
`label: {nobody, skipped}`): `nobody` says there is nobody to name on a video (one shared
answer: it leaves everyone's "Who's in it" list, and any editor can take it back) and
`skip` is one login's "not now" (theirs alone, on every device; `{kind: "skip", clear:
true}` brings them all back). They are not edits, so `export-edits` never carries them.
`serve --questions FILE` (JSON `{"questions": [{id, ask, answer, anchor, also,
current_guess}]}`, re-read on every request) puts "Family questions" first in
Help label: one card per question with its anchor video and the related
scenes. Answers (with "don't know" and a note) are only stored, every one
with who and when (site.db `answers`); `export-answers` prints them per
question. They change no video: the tapes work turns them into dates.
The Family trees page (menu "Family trees"; the name must fit friends'
relationships too: a married couple of friends belongs in a tree, but not in
the login's own family) holds one tree per family nobody has linked to
another: the login's own ("My family"), and one for each friend's family
(`treeGroups` in static/js/search.js, called by its couple; the `#tree-which`
list in the tree bar shows when there are several and draws the chosen one).
Who a login is there is `me` in `/api/family` (`FaceStore.own_person`): the person of
their whole name, else of their first name or nickname, and of several namesakes the
one with the most faces here.
What someone says of themselves counts over that: `POST /api/me {i_am}` keeps their person
id with the login (`users.person_id`; 0: asked, and passed over). The page asks once, over
Home (`meetFamily` in static/js/whoami.js): after a welcome link, and where nobody goes by
the login's name. The account sheet says who it is and lets them say otherwise. Home's
faces and People begin with whoever is closest to them. The sign-in page anyone can
open shows a drawing (static/welcome.svg), never a photo of the family.
Anyone can be linked to anyone: the Tree gaps form ("To add" and "Not family"
rows) takes a person in a tree, another named person, a friend set aside or
someone new, and a link between two people outside every tree starts a tree of
their own; "Not family" (kind `friend`) only means not offered for a tree.
The page (`GET /api/family` = `FaceStore.tree()` plus
each person's cover face and video count) draws a tree in the browser:
one row per generation (children below parents, partners in one row), order by
a walk from the oldest people down, then a few passes pulling children under
parents and parents over children without overlap (`layoutFamily` in static/js/tree.js).
Parents stand on the row just above their children and brothers and sisters
share a row, so someone who married in has their parents right above them; a
partner's own family is placed after this side of the family (at the row ends),
so no parent line passes behind another card. A couple's kind is married,
partners, divorced or separated (`UNION_KINDS`); divorced or separated, or an
"until" year, draws the couple's line dashed and names them ex-/former on the
person page (GEDCOM: divorced = MARR + DIV). With two partners, a former one
stands on the person's other side, with that couple's children on that side.
Drag/pinch/ctrl+scroll to move and zoom; tapping someone opens a card to open
their People page or (editors) add a relative there with the same
`/api/people/family` call. "Remove from tree" on that card takes someone out (`detach`), after
saying who else that touches (`treeWithout` in static/js/search.js: people on the tree only
through them, groups that become a tree apart). Every link they have goes, nobody else's does,
and their faces, videos and photos keep the name. Someone nothing but the tree has (no face ever,
nobody merged into them, on no People list, document or recipe, no rule on them:
`FaceStore._only_in_tree`, `App.named_elsewhere`), so a name typed by accident, goes from the
site too, name and details in the same batch, and Undo brings all of it back. "Fix a link" there
lists the direct links (`treeLinks`): Change says what someone really is to them (`change`, the old
link off and the new one on in one batch; the same relation with another `child_kind` only says how
the child belongs), × takes one off (`remove`; a child taken off one parent stays the other
parent's child, taking one of a couple off leaves their children with the other). The picked person gets "+ Parent / Partner / Child /
Sibling" slots under their card, each a small form of its own (`addPopFor`: who, "mother",
"wife"..., and a birth year; `about` in the call keeps what those words say, in the same
batch as the link). On a phone the tree is one person at a time (`oneHtml`): parents over
them, partner, children, brothers and sisters under them, a tap goes to one of these, and
"Whole tree" draws it wide. Name boxes are a type-ahead over everyone the
site knows (with faces) so an existing person is linked, not duplicated; and
`GET /api/family` also lists `others`, named people not in the tree yet, and
`aside`, those someone said are not family (`kind` friend). The "Tree gaps" panel
(editors) holds what the tree still lacks: "To add" (`others`: place with one tap, or
"Not family", which sets `kind` friend and can be undone or taken back under the
"Not family" tab) and "No birth date" (tree people without one: a tap opens their
card with Born focused). The card saves Born and Died through `/api/people/info`;
dates are typed the way people write them ("1967", "May 1967", "5/17/1967", "about
1920") and read by `partialDate` in static/js/search.js, which answers null for anything else so
the box asks again instead of saving a guess. Fit keeps the person the tree is drawn
around in view when the whole tree cannot fit (Everyone, on a phone). `edit_history` is not part of `FaceStore.version()`
(the site's face cache key): family edits must not redo every face. Pets
(`person_info.kind = 'pet'`) are left out of `others` and `aside`. While another request is
still working out every face (`App._family_lock`, one build at a time; just after
a start on a busy Mac), `/api/family` answers at once without faces and with
`"warming": true`, and the page asks again every 2 s. Page loads reuse
`faces.version()` for `App.VERSION_TTL` (2 s); POST/PATCH/DELETE ask afresh and
clear it (tests set the TTL to 0 in conftest). Requests over 1.5 s are logged as
`slow: <method> <path> <s>` in server.log. The face scan writes faces.db all day, so the
faces version keeps moving: `App.family_faces` then answers with the last build
and makes a new one in the background (at most every `REBUILD_EVERY` s), unless
a face was changed through the site since (`App.face_changed`, counted for face
POSTs once written, not tree or details edits, except a details edit that changes a
label, i.e. the birth year of someone who shares a name: `App.names_changed`; inside
such a POST no older build answers either), which builds at once. `/api/family` never
builds faces inside the request: it starts the warm-up, waits up to `TREE_WAIT`
(2 s) and otherwise answers `"warming"`. Tests turn the older-build answer off
(`App.STALE_OK = False` in conftest).
The whole tape: "See the whole tape" on a video's page opens the recording it was cut
from, at that moment (`static/js/tape.js`, address `tape=<tape>&at=<seconds>`). Browsers
can't play the original files and a tape's videos cover all of it, so its videos are played
one after the other; `GET /api/tape/<tape>` says where on the tape each clip of each is
(only of the videos the login may see), and `tapetime.js` turns a moment of the tape into
one of a video and back (a joined file runs a few hundredths longer per clip).
A clip in the wrong video: on the scene page an editor can say the first clip
belongs to the video before on the tape, or the last clip to the one after
(`POST /api/scenes/<id>/move-clip {clip, to: prev|next}`; site.db
`clip_moves`, Undo by the asker or an admin until it happens). Nothing moves
right away. `python -m homevideo.site export-clip-moves --db site.db -o F`
lists the waiting moves and `homevideo move-clips OUT --moves F --faces
faces.db [--media-root R] --record REC` makes them: it edits the tape's
`events.json` (only the two edges; every other field, `scene` included, kept),
reruns `homevideo events`, carries a `reviewed_dates` entry's clip range along
with its scene, and moves the clip's faces and tracks to the other scene video
at their new times (the rest of the shrunken video moves up; a track running
across the boundary is cut in two there, with its points and linked faces). Then `homevideo
scenes` joins the two videos again. A move that would empty an event, or no
longer sits at the edge, is skipped and reported; merges are done by hand.
`--undo REC` puts events and faces back. Running a batch again with the same
`--record` keeps the moves already in it (they are skipped as done) and the video
lengths they left (each with the file it was measured on, so a video joined again
since is measured afresh), and is refused if `--faces` names another database.
`--undo` retires the record (`undone_at`): it can't be undone twice or run again,
and an undo naming another `--faces` than the record's is refused. The site counts a move done once the
clip has left its video in clips.json `scenes`; then (`App.moved_people`) a
name the clip's faces gave People follows them to the other video and leaves the
old one if no face there carries it (`sync_people`; hand-typed names stay).
Another start, end or a split: on the page of the whole tape an editor picks where the
video that is on starts and ends, or cuts it in two (`static/js/tapecut.js`;
`POST /api/scenes/<id>/recut`, site.db `recuts`, `site/app/recuts.py`). It waits and is
undone like a clip move, travels in the same file and is made by the same `move-clips`
(`homevideo.recut`): an `edge` item moves the boundary between two videos that are next to
each other to a second of the tape, a `split` item gives the part before or after it a new
scene number (never one the tape has used; `blank`: a part to leave out, which becomes a
"Blank or noise" video, so it can be had back). Numbers therefore need not rise along a
tape: sort by `first_clip`. A cut inside a clip replaces it in clips.json by two, encoded
from the tape's own file (only read) with the settings the clip was made with (`made_with`)
and joined like any other; if they would not join, nothing changes and it is reported. The
old clip file is kept and listed under `replaced_clip_files`. Faces, tracks and reviewed
dates go along, and `--undo` puts all of it back. Nothing goes from one video to another
that other logins see (refused when asked, left out of the export if the rules changed
since), and a part that becomes a video has the rule of the whole from the start
(`Store.visibility`). When clips.json says it has happened (`App.recuts`), names given by
faces follow them, words found by the second move along (both again when it is put back:
site.db `cut_tapes` has where the videos last were), and the new video gets what the family
had said of the whole; comments stay where they are.

Trying the site without the family's library: `python -m homevideo.site demo DIR
[--port 8811]` builds once (seeded, so the same every time) a made-up library under
DIR: three tapes of test-pattern video with stills, people, named and unnamed faces,
machine guesses, a tree, photos (half shared), documents, recipes and family questions,
with an admin, an editor and a view-only login (`homevideo.site.demo`; it prints the
password), then serves it. `tests/test_site_browser.py` serves that library and runs
`tests/browser/smoke.js` in Chromium through Playwright: sign in, Home, the library,
search, a video, People and a person (with reload and Back), the tree, Help label, a
document, hiding a person and checking a view-only login gets none of them, and a
phone's tab bar; any page error fails it. It is skipped where node or Playwright is
missing; CI's `browser` job installs them and sets `SITE_BROWSER_REQUIRED=1`. A change
that adds a place or control the family uses adds a step there.
[docs/site-design.md](docs/site-design.md) is the map for changing the site.

Deploying the site: `serve --config FILE` reads its options from a JSON file (one key
per option, dashes or underscores; a list repeats the option, `true` sets a switch, `~`
is the home folder; the command line wins), so the service's command is one short line
and the machine's paths stay out of the repository. `GET /api/version` (no sign-in)
answers `{running, checkout, static, started}`: the commit the server's Python was
loaded from (`homevideo.site.version.code_commit`, read from the `.git` files, worktrees
too), the commit the checkout is on now, and the page files' version (a hash of
`version.PAGE_FILES`, index.html and app.css, and every script in `static/js`; a new page
file of another kind goes in `PAGE_FILES`). The page names app.css by that version
(`?v=`, written into index.html as it is served) and its scripts by a path
(`/static/v/<version>/main.js`: they are browser modules that load each other by relative
address, so the version in the path reaches every one of them):
asked for by the current version they are `immutable` for a year, otherwise `no-cache`,
so a plain reload always runs matching code, and a tab left open across a deploy asks
`/api/version` when looked at again and offers "Reload". `scripts/deploy-site.sh
[COMMIT] [--restart] [--dry-run]` (settings in the environment or the home server's
settings file, `~/home-server/home-server.env` or `$HOME_SERVER_ENV`, else the older
`~/family-site/deploy.env`: `SITE_WORKTREE`, `SITE_URL`, `SITE_LABEL`, `SITE_DB`,
`SITE_BACKUPS`) moves the checkout: page-only changes go live at once; a commit touching
server code changes nothing until `--restart` (restart, then wait for `running` to be
the new commit; `SITE_LABEL` is asked for before anything moves); a restart an earlier
run still owes (the checkout is ahead of what `/api/version` says is running, in server
code) is held or done the same way, never reported as nothing to do; local changes in
the checkout stop it; it prints how to go back and never edits the LaunchAgent's plist.
`--auto` is `--restart` for a timer (merging to main is the
last step, a LaunchAgent runs it every few minutes): silent with nothing to do, one run
at a time (lock in `SITE_STATE`), waits while a `python -m homevideo...` job other than
`serve`, `make-streams`, `describe ask` and `importer run` runs (jobs share the checkout; those
have their code loaded when they start, so they must import nothing later; the importer starts
anew after the upload it is at), with `gh` signed in waits for the commit's
GitHub checks and never deploys failed ones (`SITE_CHECKS` auto/gh/off), and when the
restarted site does not report the new commit within `SITE_WAIT` seconds it checks out
and restarts the commit it ran before and skips the failed commit until a newer one.

Backups: `python -m homevideo.site backup --db site.db --faces faces.db [--file F]
--dest FOLDER` copies each database with SQLite's backup call (safe while the site
runs), checks the copy (`quick_check`), copies it to FOLDER as `<name>-<date>-<time>.db`,
reads it back (sha256) and writes `latest.json` (files, sizes, hashes, rows per table).
FOLDER must exist, so an unmounted NAS fails instead of filling the local disk. It keeps
the newest `--keep-days` (14) runs plus each month's first for `--keep-months` (12), and
only ever deletes names it wrote itself. Restore: stop the site, copy the dated file over
the database, delete its `-wal`/`-shm`, start the site.

Moving folders: faces.db (`media.path`, `media_version.path`, `meta`
`add_photos:<batch>:<id>`) and site.db
(`item_file.path`) store full paths, and the cache names each picture, playback copy,
Live Photo motion and document picture after a hash of the full path. After a folder
moves (a share mounted elsewhere, the tape output moved), with the site stopped, `python
-m homevideo.site move-paths --move OLD=NEW [--move ...] --faces faces.db --db site.db
--photo-cache DIR [--json clips.json ...] [--dry-run]` rewrites every stored path under
OLD (whole path parts only) and renames the cached files to the names the new paths
give them, so nothing is made again; `--json` rewrites path strings inside JSON files
too. It refuses, before anything changes, places that are equal, nested or overlap
(a new place inside, holding or being an old one), and a database or JSON file that
already names paths under a new place (the reverse move would carry them off too); each database is rewritten in one transaction. The same command with each pair turned round
puts everything back. Not moved: recipe pictures (made again on the next ask). A new cache keyed on a
path, or a new table storing paths, joins `homevideo.site.move_paths`.

Who may see what (`homevideo.site.access`): any item can carry a rule an admin
sets (site.db `visibility`, keyed `scene:<id>`, `photo:<faces.db media id>`,
`media:<movie/series/episode id>`, `doc:<site.db item id>`): `private` (only the admin
who set it), `logins` (chosen logins plus that admin) or `family` (every
login); every change is a `visibility_history` row. Without a rule, tape scenes
and movies/series are for everyone (movies still only for logins that may watch) and
photos and documents for admins only. The handler gives each request the signed-in login's
view (`App.set_viewer`), and everything that lists, counts or serves items goes
through it: `/api/library` (admins also get each scene's `visibility`), People,
person pages, the tree's covers and counts, cast-row name suggestions (others
only get names they can already see), Help label questions, `/api/edits`,
`/api/media` and its continue list, `/api/progress`, and every `/media/*` file;
an item a login may not see answers 404, and no count includes it. `POST
/api/visibility {items, level, logins}` (admins; level null = back to the
default) sets many items at once, all or none, and answers `undo`: posted back as `{undo}`
it gives each of them the rule it had before, except one changed again since
(`Store.undo_visibility`). `export-visibility` prints the scene ids not shared with everyone.
A login can have movies and TV shows only (`users.movies_only`; an admin ticks "Movies and TV shows
only" under Manage > Logins, also while adding someone). Nothing else here is there for it, whatever
the rules say: "everyone" and `family` mean the family, and such a login is not among them. Two
layers hold: `Access.can_see` answers no for anything but `media:`, and before any handler the
gate in `web/moviesonly.py` refuses (404) every address that is not on its short list, so a new
route is closed to these logins until somebody adds it there, and to the page's words with it
(`tests/test_site_movies_only.py` goes through the list of routes in `routes.py`). The lists a page
or an app starts with (`/api/library`, `/api/items`, `/api/collections`) answer them empty, not 404,
so that an app lets go of what it kept; an answer with `movies_only: true` makes a page still open
from before start over, and the first `/api/me` of each session has the browser drop its cache.
Such a login can't edit or manage (`Store.session_user`), hears no other login's name (Discs and
requests), and its page (`body.movies-only` in app.css) has Movies and TV as its only place.
Wherever people choose who sees something, it is not offered (`circle`, `family()` in search.js).
The Manage page (admins; name menu > "Sharing, logins and server"; addresses `view=sharing`,
`view=logins`, `view=server`, one place for Back) shows what is shared with whom. It counts
in the browser, over the library the admin was sent, with `seesIt` in search.js, a copy of
the rules in `access.py`: change both (`test_what_the_page_says_of_sharing_is_what_the_server_does`
compares them). Every number is the library with the filter "Who can see it" (`shared`, admins
only), and "Pick to share" there (`share.js`) shares many things at once, asking first and
offering Undo.
What someone in the family added is theirs (site.db `owners`, keyed like the rules;
`Store.set_owner`, which makes it private; for `photo:`, `doc:` and `recipe:` keys). Only its owner
sets who sees it: an admin's `POST /api/visibility` on it answers 403, and "Pick to share" and
Undo leave it alone. One other login always sees it too, the keeper (setting `keeper`, else the
first admin; written down when the first thing gets an owner, so a later admin never gains
relatives' private things): so every place that says "private" names the keeper ("Private:
only you and …", `whoSees` in static/js/owners.js), and a new one must as well. An owner's rule
is all that counts for it: the switch that shows photos to the other logins is about the
photos nobody owns. A row sent to the page has `owner: {login, name, level}`, `/api/library`
sends the logins to choose from as `circle`, and only admins and logins that own something get
it. The page files what is a login's own under "My things" (`mine.js`; `mineOf` in search.js says
what goes there). Private there means what it says, however a thing got here: whatever no other
login sees (the keeper apart), so for the only admin also every photo and document that was never
shared. What an admin shared is under "Shared by me". Private is dark with a
lock, shared is light, and both are said in words. "Who can see what" (`explain.js`,
`view=who-sees`) explains it: a change to who sees what changes that page too. Anything new that adds a thing for a login
sets its owner before the thing can be listed. The Manage page's Server tab (`GET /api/admin/status`, `homevideo.site.status`) shows the
space left where the library is kept, the last backup, the regular jobs and what is being
converted, copied or uploaded. What the site can't know (what to call the network disks,
where the backups go, the jobs' logs) is in an optional `server.json` beside site.db, read
every time; its form is in the docstring of `status.py`. Anything there that reads a disk
goes through `Asking`, which stops waiting after a few seconds, because a network share in
trouble can hold a read for minutes.
People can carry a rule too (`person:<faces.db person id>`; `POST
/api/person-visibility {name, level: private | logins | null, logins}`, admins, from
"Who can see <name>" under Edit on the person's page). No rule = everyone. A login
left out is never sent that person, under any name they go by (name, full, birth and
other names, names merged into them; `FamilyMixin.names_of`): not on a video's, photo's
or document's People, not as a face (cast row, Faces sheet, tracks: left out, not shown
as "Who?"), not in People, search suggestions, the tree (their lines go with them) or
their own page (404). `App.hidden_people()` is the one list, per request; anything new
that sends names or faces goes through `App.seen`, `seen_faces` or `shown_out`. The
videos and photos they are in keep their own rules, and free text (titles,
descriptions, comments) is not searched for the name. A People list a left-out login
saves keeps the hidden names in place, on a video or a document, and also when it
sends "back to what the tape says" (`App.keep_hidden`; a new place that stores a
People list a login sent goes through it). The rule follows the person through a rename.
A left-out login that types one of the person's names anywhere a name is taken (a face,
a People list, the tree, details) is refused with "That name can't be used here.": with
one person per name the change would land on the hidden person unseen, or make a second
person out of one of their other names (`typed_names` in site/web/common.py reads the body's
`NAME_FIELDS` and `NAME_LISTS` in `read_json`; a new field that names a person goes
there). The names among a person's details (full name, typed or put together from its
parts, maiden name, nickname, each of the other names) are checked where they are
saved, on the values as stored: `FaceStore.set_person_info(check=)` hands over the
names the save would newly put on the person, so a name that was already there, which
the form sends back every time, stops nobody from saving. A detail a login that may
see both people wrote stays that person's own and is sent as it is. Names are read the way the site and the faces database each compare them
(the faces database also folds full-width letters and an accent typed as two marks;
`HiddenNames` in site/app/base.py holds both keys: ask `hidden_people().has(name)` or
`App.is_hidden`, never compare a key yourself). The name that is checked is the name
that is used: `read_json` first refuses, for every login, a name field that is not text
or is longer than 80 letters (`name_fault`, `NAME_MAX`), so no handler cuts a name short
or turns a number into one after the check; a form that carries no names (the password
forms) says `read_json(names=False)`. Nicknames are not matched ("Grandma" is
too many people). The search's own
nicknames (`serve --aliases`) that are, or stand for, a hidden person are not sent
(`App.aliases_out`): anything the site is handed that names people (a file, a new
source) is filtered where it is sent, like the lists. An admin can be left out of a
person as well, so what only admins are sent is filtered the same way (the photo-sharing
list goes through `App.share_people`); tests/test_site_person_visibility.py sweeps every
GET and the admin answers as a left-out admin on a site with faces, photos, documents
and nicknames: a new route or source joins that sweep. A change addressed by
a number kept from before the person was hidden (a face, an Undo batch, a couple) is
answered as if the thing did not exist (`App.out_of_reach`, asked wherever a face id or
batch is taken; an Undo the site keeps itself, the rename of a name only typed
into People lists in `App.people_undo`, counts by its two names: a new kind of Undo record
is asked about there too). A person's rule is only ever set by name (`POST /api/person-visibility`):
`POST /api/visibility` takes no `person:` key, and `GET /api/visibility` leaves out the
rules on people the asking admin is left out of. Leaving someone out is only for what a login is sent: the site's own
bookkeeping (`sync_people`, `moved_people`; mark such methods `@whole_truth`) works on
every face and name, so a People list is never rebuilt from one login's view. A rule
stays with the person through a merge (ids are read through `FaceStore.survivors`; every
rule on the merged person and on the people merged into them holds, so a login sees them
only if each lets it; `App.rules_in_force` lists them and the person's page shows what
they come to), and under every name either of them goes or ever went by here
(`FaceStore.names_of` reads each merged person's own details, and the names and details
from before a rename or a correction, since a video's history and a hand-typed People
list still say them; a name that is another person's own now is left to that person).
A rename on the People page of a name that was only typed into People lists renames no
person row, so the site keeps it itself (site.db `name_changes`, for good, also once
taken back) and `App.names_of` hands those pairs to `FaceStore.names_of`: the two names
of such a rename are one person's, either way round and through any number of renames.
Ask `App.names_of`, not the face store, for a person's names. Setting the merged person's rule sets it on the
people merged into them too, so a merge taken back hides nobody less.
Photos (`serve --photos-root DIR` [repeatable] `--photo-cache DIR`, needs
`--faces`): the pictures faces.db knows under those folders (`media` kind image,
not Live Photo motion halves), newest first (`GET /api/photos?person=&show=
&offset=&limit=`), served as JPEGs made once and cached (`/media/photo/<id>/thumb`
480 px, `/large` 1600 px, and `/screen` 2880 px for a television, made only when one asks
and while the disk has room; `sips` on a Mac, which reads HEIC, else ffmpeg), never
the original. A Live Photo (a hidden motion-half video row in the same folder
with the same name, maybe `_HEVC`) carries `live` in `/api/items` and `/api/photos`
rows and `/api/photo/<id>`; `/media/photo/<id>/live` serves its motion as an H.264
MP4 (at most 1440 px, sound kept; ffmpeg, made on the first ask and cached under
`--photo-cache`/live), only to logins that may see the photo. The viewer plays it
while the photo is pressed and held, or once from its LIVE badge (L key); the motion
never shows or counts as a video of its own. A video from a phone or camera (a
visible `media` kind video row under a photo root) is in the same catalog, marked
`clip` in those rows: it keeps the `photo:<id>` key, so sharing, captions,
favorites and albums treat it as a photo, while the page counts it as a video
(`typeOf` in search.js). Its picture is the site's own frame at `cover_ms`, the
time most of its faces carry (one second in when none says), never Immich's
picture, which has no known time; a face on another frame, or with no time
(imported and not yet placed by `faces locate-video`), still names who is in the
video but is sent without a box. Rows and `/api/photo/<id>` carry `cover_ms`, the
page asks for the picture by it (`coverAt`: `?t=<ms>`) and reads a video's details
at each look, never from what it kept, so a picture and its boxes are always of
one frame (`coverMoved` in photos.js, which also ends a tagging under way). The
time in the address is kept strictly: `?t=` answers that frame's picture (the
one it has now, or the one kept from when that was its frame) or 404, never
another frame's. A box drawn on the picture is sent with the time of the picture
it was drawn on (`at`) and saved for that frame, wherever the cover is by then;
a person's cover cut from a video carries `at` the same way. Playing: a video is kept in versions, linked by its media id in faces.db
`media_version` (`FaceStore.versions` / `set_version`): `original` (the file as it
is, with what ffprobe says of it), `play` (the copy any browser plays: H.264 with
AAC up to 1920 px is only repacked, anything else is made again as H.264 at most
1280 px, HDR brought to ordinary colours) and `play-1080` (H.264 at most
1920 px, kept only where it shows more than `play`: `Photos.wants_copy`; kinds and
sizes in `COPIES`). The page says what the browser is (`?plays=mov,hevc,big`,
`playsOf` in search.js) and `GET /api/photo/<id>/clip` answers `{state: ready |
making | failed, version, src}`: the original itself for a browser that plays a
phone's HEVC file (nothing is made), the 1080p copy for a large screen that
can't, where one is kept, else `play`, which asking starts being made in the
background. `/media/photo/<id>/clip` serves `play` and `/media/photo/<id>/clip/<kind>`
the others, with byte ranges; an original that then won't play falls back to
`play` on the page. The copies are kept in `serve --versions-root DIR` (e.g. on
the NAS, outside the photo folders; `<kind>/<the original's place and name>.mp4`)
or, without it, in `--photo-cache`/clip; the table says where each one is, a
row naming a file outside those two folders is never served, and a file that is
written down as another video's version is never taken for this one's by its
place (`Photos._theirs`; photo folders of one name each get a name of their own
there, `_root_name`). `prebuild-photos
--clips [--versions-root DIR]` does it all ahead of time, one video at a time,
inside `--window` and above `--min-free-gb`: makes the copies that are missing,
moves ones made earlier in the cache into the versions folder (copied whole,
written down, then removed from the cache) and writes down ones not yet in the
table. A bigger copy is never made on a request. Admins see "Versions kept" in a
video's details. HDR (a phone's HLG): a copy, a video's picture and a Live Photo's
motion are brought to ordinary colours by `hdr_steps`, the one place that knows how:
with ffmpeg's zscale by tone mapping, without it (Homebrew's ffmpeg) for HLG by the
plain BT.2020 to BT.709 conversion every ffmpeg has, else left as they are. A copy
says how it was made in its `recipe` (`CLIP_MADE`; none for a copy found lying
there), and what ffprobe says of it in `transfer`: one that is plain H.264 yet
still says HDR was made by an ffmpeg without the means, and the prebuild makes it
again once the ffmpeg here can (`Photos._pale`): the file first, then the row, so a
run cut short in between is made again and a row never tells of a file that is not
there yet. A video's picture is kept by `COVER_MADE` too, and a Live Photo's motion
by `LIVE_MADE`, so ones made the old way are not used again (a change to how any
kept file is made bumps its mark or is found by what the file says); make the pictures ahead
with `prebuild-photos --thumbs-only` before a restart, or the first look at Videos
waits on all of them. Nothing reaches another login until an admin shares it: admins
keep a share list of people (`POST /api/photo-people {name, on}`; kept by person id
where the name is a known person's; it is not the
family tree, so adding someone to the tree shares nothing), and photos with a
confirmed (locked) face of someone on it are offered under "To review" (machine
guesses never count); the admin picks photos and sets who may see them, and
`POST /api/photo-settings {family}` turns photos on for the other logins at
all. The photos somebody is in
reach their own login by themselves once an admin says who that login is (Manage > Sharing,
"Photos they are in"; `POST /api/photo-follow {login, name | null, dry}`, site.db `photo_follow`, by person id):
`App.follow_photos` runs whenever the faces in the photo catalog were read again or the photos
were sorted again (`Photos.catalog` looks at both once a minute while somebody uses the site), after a photo's
own rule was changed or put back, and after a login became an admin or stopped being one; the answer to
the change that led to it has the new `rules`, which `api` in session.js puts in the page. It gives each
photo with that person's confirmed face an ordinary rule (`logins`), and takes it back when the face is
taken off them. Machine guesses, screenshots, documents, pictures not sorted yet and repeats of a photo stay out.
`photo_followed` says which rules the site wrote; anything a person said about a photo, "Only admins" too, stands
(`Store.share_followed` looks again inside the transaction that writes). Other logins only see names from confirmed faces on a photo; person pages
list the photos of that person the login may see. Speed: the site keeps its own
pictures of every photo (`thumb` 480 px, `large` 1600 px, `PHOTO_SIZES`; a thumb is made
from the cached large picture, so without a NAS trip), made ahead of time by `python -m
homevideo.site prebuild-photos --faces faces.db --photos-root DIR --photo-cache DIR
[--window 08:00-21:00] [--min-free-gb 15] [--thumbs-only]` (newest first, resumable, stops outside the
window or when the disk runs low; `--thumbs-only` makes only the ~40 KB thumbnails and
leaves each large picture to be made when the viewer first opens it). `--immich-thumbs DIR` (Immich's thumbs folder) is
optional and only for while Immich is still there: it serves Immich's ready
thumbnail/preview instead. A picture already made is answered without touching the NAS
(cache keyed on the path); the catalog is built at start-up and, after faces change,
rebuilt in the background at most once a minute (the face scan writes all the
time); `Store.visibility()` stays in memory until `set_visibility`.
The photo viewer's "i" button (or the i key) opens an info panel from `GET
/api/photo/<id>`: what the original file says (`homevideo.site.exif`, stdlib: EXIF and XMP
in JPEG, HEIC/HEIF/AVIF, PNG and TIFF-based raws; date and time with its UTC offset,
camera, lens, aperture, shutter, ISO, focal length, caption, keywords, pixel size), file
name and size, and the faces with their boxes drawn on the picture. A video's file says when,
with what and where too (`homevideo.site.videotags`: a phone's tags by ffprobe, a Sony camera's
XML at the end of its MP4). Read once per photo,
on first ask, and kept in memory. GPS and the nearest town on the `--places` list
(within 40 km) go to admins only; other logins see confirmed names only, as elsewhere.
Photos by town: `python -m homevideo.site photo-places --db site.db --faces faces.db
--photos-root DIR --places FILE [--window 08:00-21:00] [--limit N]` reads the GPS point
from each photo's own file once (newest first; it opens faces.db read-only and never
writes to the share; a video says where it was taken itself: `video_gps`)
and keeps it with the nearest listed town in site.db `photo_places`
(a row with no point = read, none in the file). A file it cannot reach gets no row, so
the next run tries again; run it after `faces add-photos` to pick up new photos.
`--again` reads no file and works the towns out afresh from the kept points (a new town
list). Admins' photo rows in `/api/items` carry the town as `area`, so the grid's Area
filter, the cards and the search ("photos carmel") cover photos as they do videos;
other logins get no `area` on photos, by the same rule as the info panel.
The library as a map (the "Grid | Map" switch above the results; address `map=1`, a place of its own for Back): the same results as the grid,
search, filters and kind included, placed where they were taken (static/js/map.js). A
video stands on its own map point (the "GPS" edit) or else its Area's town; a photo or
phone video on the point read from its file, for every login that may see the photo
(sharing a photo shares where it was taken on the map, though the
town filter and the info panel's point stay for admins), else its town (admins); the
rest is counted as not on the map. `GET /api/map` adds what the page lacks:
`towns` ({area: [lat, lon]} for the areas on the videos this login may see, and for
admins the photos' towns, found on the `--places` list by `Places.locate`: the list's
own spelling, "Town, ST", the start of a state or country, or a bare town's biggest
namesake; a place the list doesn't know is not placed), `photos` ({media id: [lat,
lon]}, the photos this login may see) and `tiles`/`credit`. Items near each other on the screen share a
pin (its first item's picture, a count; dashed when only a town says where); a pin
with one item opens it, one with several lists them beside the map (a sheet on a
phone) with "Zoom in". The map's code is Leaflet 1.9.4 (static/leaflet.js and
leaflet.css, BSD-2, static/leaflet-LICENSE.txt), loaded the first time a map opens,
named by the page version (they are in `PAGE_FILES`). Its pictures never come from
another site in the browser (the CSP's `img-src` names no other site): the page asks this site
for `/map/tile/<z>/<x>/<y>.png` (signed-in logins), and `homevideo.site.maptiles`
fetches each tile once from `serve --map-tiles URL` (with `{z}`, `{x}`, `{y}`;
default OpenStreetMap's, whose policy asks for a program name, kept tiles and the
"© OpenStreetMap contributors" credit; `off`: no pictures, the pins still show) and
keeps it under `--photo-cache`/map-tiles (a folder per tile server) for 60 days, four fetches at a time;
unreachable, it answers with what it kept. `--map-credit HTML` is the credit for
another tile server.

**Person ids beside names.** A People list (a video's, a document's) holds names, and
the person behind a name is a row in the faces database. Whatever a login is sent says who
each name is: a scene, a document or recipe row and a photo (in the grid, on the Photos
page, on a person's page) carry `people_ids` in step with `people` (the person's id, or
null for a name that is only typed and is nobody's name in the faces database), the
People list's entries, the Photos page's people and a person's page carry `id` when
there is one, and
`GET /api/person?id=<n>` answers for the person whatever they are called now (an id
kept from before a merge answers as the survivor). An id stays through a rename.
`App.people_index` (site/app/names.py) is the one place a name becomes an id, and it
compares names the way the People list, a person's page and the filters do (`name_key`,
a person's own name as it is now): an entry has a person's id exactly when that
person's page lists the row (`test_every_id_opens_the_page_that_lists_the_row` holds
this for the whole demo library; a new row that carries `people` carries `people_ids`
too). So a name spelled a way only the face store folds, or a name someone had before
a merge typed again, has no id: it is a typed name, as everywhere else on the site.
The index is kept until the faces
database changes and is only asked about names a login is already being sent (after
`seen`), so an id never tells of a hidden person. A site without `--faces` sends no ids.
A video's People list also keeps who its names are: site.db `edit_people` holds, for a
People edit row, the person id at each place of the list, written with the row (every
edit to a video goes through `App.add_edits`, which asks the index; the site's own
`set_people` too). The `edits` row still holds the names as they were written, so the
list reads the same to anything that knows no ids (an older checkout, `export-edits`
without `--faces`), and `App.shown` puts each known person's name of today in its place
(`names_now`: a person since merged reads as the survivor, two entries that are one
person now read once, a name whose person is gone reads as written). So a rename or a
merge in the faces database changes no list that knows the person, and its Undo needs
none either; `App.rename_everywhere` only writes the lists that hold the old name as
text (the tape's own list in clips.json, which stays names, and names typed before the
person was known), and it is told who was called what before the rename (`was`) to
count and send back every video whose People changed. `Store.current_edits` hands the
ids over as `people_ids` beside `people` (no field of its own: `apply_edits` skips it,
`check_edit` refuses it, `App.edits_out`, `App.history_out` and `export-edits` take it
out); anything that reads stored People values reads them through `App.named`. Undoing
an edit copies the ids of the row it goes back to. The face-given marks say whose they
are the same way (`face_names.person_id`, `edit_unmarked.person_id`; ask `App.given` and
`App.mark`, not the store), so a mark follows the person through a rename. A document's
People do too (`item_person.person_id` beside the name as written): the site reads items
only through `App.listed_items` (`item_named`), writes them through `App.set_item`, and a
rename goes over them with `App.rename_on_items`, which like the videos' only writes the
entries that hold the old name as text. Lists written
before this are linked once: `python -m homevideo.site link-people --db site.db --faces
faces.db --record FILE [--apply]` gives every name on every People edit (today's lists
and the ones before them), every document, every mark and every photo share list entry
that is a known person's name today that person's id, changes nothing else (every list reads as before), prints the names left
as typed text, and is a dry run without `--apply`; `--undo RECORD` takes exactly that
run back. `export-edits --faces faces.db` hands the pipeline the names people go by
today; without `--faces` it hands the names as written and says so.

**Two people with one name** (`homevideo.faces.labels`; people are
told apart by id, not by text, and a birth year is what to show). A person is their
row's id, and two relatives may be called the same. Everything that shows, takes or
compares a name still needs one that means one person, so `person.name` stays unique:
it is the person's label. For nearly everyone that is their name. When several people
(named, not merged away) share a name, each keeps the name in `person.plain_name` and
goes by the name with the birth year, "Oscar Calloway (b. 1920)", where the year is known
and no other of them has it, else with their place among them by id, "Oscar Calloway (2)";
none of them goes by the bare name. Labels are worked out, never typed:
`FaceStore._relabel` sets them again in the same transaction after whatever can change
them (`new_person`, a rename, a merge, a birth date, an Undo), `plain_name` is '' again
once a label is the bare name, and a label a person no longer has is kept in
`person_label` (`names_of` still counts it, and the shared name, as theirs, unless it is
someone else's own name now). `person_history` holds labels as before, with the name
itself in `old_plain` / `new_plain` when it differed, so an Undo knows whether the name
it gives back was shared (then it is shared again) or theirs alone (then it must be
free). A second person of a name is only ever made on purpose: `FaceStore.new_person`
(`POST /api/people/new {name, born, born_approx}`, editors: "someone else called X") or a rename with
`apart` (`POST /api/people/rename {name, new, apart: true}`: not the same person, so
nobody is merged); a rename onto a name one person has still merges into them. A bare
name several people share means nobody in particular: `person_id` answers None for it,
raises `AmbiguousName` where it would otherwise make a person up, and the site answers
409 with `choices` (their labels, as this login may see them) wherever a request names
someone (`read_json`, `Handler.several`); `faces import-tracks` leaves such a name
unnamed and lists it. When labels change without anyone being renamed (the first Oscar
Calloway the moment a second one is added), the site ties what was written with the old
label to the person who had it: `App.labels_moved`, called after every change that can
move a label (rename, new person, details, Undo), runs `rename_everywhere` and
`rename_on_items` for each, which rewrite only the lists that hold the label as typed
text (the tape's own list); lists that know the person read the new label by
themselves. A rename and the labels that move with it are one change (`App.rename_all`):
whoever leaves a label goes first, and a name kept as typed text means whoever had it
before the change (`renamed(..., was_ids)`): a list that is written again says who each
such entry is (names as written, ids beside them), so a label one person leaves and
another takes never turns two entries into one, and two people merged stay two entries
that read as one name until the merge is undone. A label someone goes by no longer, the
bare name included, stays a name of theirs for who may see them (`person_label`). A label
is never longer than a name may be (`NAME_MAX`, one constant for the faces database and
the site's `name_fault`): the birth year is left out where it would not fit, and a name
with no room even for a place cannot be shared (`_relabel` refuses). Undo of a rename
back to a name that was one person's alone is refused while anyone else has it, alone
or shared. A person made with `new_person` has a details row from the start (empty or
the birth date), which is what lists someone with no face on People and gives them a page. The photo share list keeps people, not names (site.db `photo_people_ids`,
`App.share_person`; `photo_people` holds only the names that are nobody's), so it
follows a rename, another label, a merge and its Undo with nothing rewritten; names put
on it before that are tied to their person by `labels_moved` or `link-people`. A login
left out of one of two namesakes still sees the other's label, so it can tell that
someone else has the name, though not who. The Ancestry import and the GEDCOM export
read a person's name without what tells them apart (`plain_sql`).
On the page: the People list's entries carry `born` (the birth year, when known) and
`plain` (the name itself, where the label says more); a card and every name suggestion
show the year ("b. 1926": `bornMark`, `nameOption` in static/js/people.js). "Add a
person" above the list (editors) takes a name and a birth date and says when the name
is taken, since it then adds someone else of that name. Renaming someone to a name
another person has offers both answers: "Same person: merge into X" and "Someone else
called X" (`apart`). An answer with `choices` reads as its message followed by them
(`api` in session.js). The photo catalog reads the names of everyone called something else
again right after such a change (`Photos.refresh_people`, from `rename_all`), not only at
its next rebuild.
People by id in what a login sends: wherever a request body names a person, the same
field with `_id` says who is meant (`name_id`, `new_id`, `other_id`, `with_id`,
`person_id`), and a list of names may come with a list of ids as long, null where a
name is only typed (`people_ids` beside `people`). `read_json` resolves them first
(`names_by_id` in site/web/common.py): the id decides, the field is set to what that
person is called now (someone merged away: the person they became) and the id field is
taken out, so every handler goes on reading names, and every check on names (hidden
people, a bare shared name, length) runs on the name that is used. An id that is
nobody's, or is someone the login may not see, is answered 404 "no such person", the
same either way. The page sends them where it knows the person: every change on a
person's page (`me(d)` in static/js/people.js), a relative picked or taken off, "Same
person: merge into X", "Who can see", the tree's changes (`treeIds` in tree.js, from the
people it was sent), the chips of a video's People list (`data-pid`, `people_ids`) and
a name picked for a face, in the Faces sheet or beside the player (`data-pid` on the
button, from `faceNames`).
So a page that still shows a name someone had a moment ago changes the person it
showed, not whoever has the name now. A new field that names a person (`NAME_FIELDS`,
`NAME_LISTS`) gets its id field with no more code.

Favorites and albums (site.db `favorites`, `albums`, `album_items`; `GET
/api/collections`): a heart is one login's own mark on a video, photo, document or
recipe (`POST /api/favorites {item, on}`, any login, never shown to another). An album
is a named list (`POST /api/albums {title, description, items}`, `POST /api/albums/<n>
{add, remove}` for any login that may edit; `{title, description, deleted}` for whoever
made it or an admin; deleting is a mark, `deleted: false` brings it back). Items are
named by key (`scene:<id>`, `photo:<id>`, `doc:<id>`, `recipe:<name>`). A login is sent
only the keys it may see (`App.key_visible`), and not even the name of an album that
holds nothing it may see unless it made it. Album names are unique and "Favorites" is
taken (so a login can find out that a name is in use, though not whose album it is, how
it is spelled or what is in it; the page tells albums apart by their exact name, so
`matches` does not read an album's name as forgivingly as a person's). On the page both are the "Album" filter (`sceneValues(s, "albums")` reads the
top-level `ALBUMS_OF` map that `setCollections` fills), so an album has an address
(`#albums=Name`), combines with every other filter and needs no grid of its own; the
row of albums over the library's page, Home and the heading above the grid are drawn from the same data.
An album that holds nothing but documents is a stack (`isStack`, static/js/stacks.js; nothing
else marks one). It has no page or section of its own: in the library's list by date it is one
card at its first document's date, and the heading of every later stretch of years it reaches
says "Also from the 1990s: <stack>", which opens it at those years. What stands in a stack
does not stand in the list as well, except while somebody searches, picks things to share or
looks at My things; a document may be in two stacks and is counted once. A stack leaves the row
of albums and Home's list. The first things put in it are the pile on its card, its description
the line under it. What it holds decides how it opens (`kindOf`): nothing but articles gives the
series first, then subjects, years and headlines; nothing but letters gives them in order, a
line of each and the time between; anything else gives large pages.

A second scan of the same paper (site.db `second_scan`; `PATCH /api/items/<id> {scan_of}`, admins,
`null` takes it back) is left out of the lists and counts, Home's too; the document it repeats
links to it.

A caption under a photo (site.db `photo_captions`: a row per change, the newest is the
caption, '' = none): `POST /api/photo/<id>/caption {caption}` for any login that may
edit, on a photo it may see; one line of at most 500 letters. Photo rows in
`/api/items` and `/api/photos` carry it as `caption` (the card shows it and the search
reads it); the info panel's `caption` stays what the file itself says, and
`family_caption` is this one.

Suggested titles (`serve --titles FILE`, `homevideo.site.titles`): better titles for
videos and photos, written from what the site knows (who is in them, the tree's
birthdays, dates, places; first names), kept in one JSON
file beside site.db and read again when it changes: `{"scenes": {"<tape>:<scene>":
{"title", "people"}}, "photos": {"<media id>": {"title", "family_title", "people"}}}`.
`people` are the people the title names (faces.db ids, or names only typed into People
lists). A video shows it in place of the pipeline's title (`title_suggested: true`)
unless someone typed a title on the site or the video is "Blank or noise"; saving the
suggested title back unchanged stores no edit. A photo row, `/api/photos` and
`/api/photo/<id>` carry it as `title`; a family caption is shown in its place. A login
that may not see one of its `people` is sent the old title (or none), and logins other
than admins get a photo's `family_title` when there is one (a title naming the town is
for admins, like the town). Nothing is written to clips.json or the sidecars.

Search by what was said and shown (`homevideo.site.words`): site.db `item_words` keeps,
per video, the stretches of speech with their second (`kind` said) and, per photo, a
description of what it shows (`seen`). The site only keeps and searches them; the tools
that listen and look write a words file (JSON or JSON Lines: `{"item": "scene:<id>",
"kind": "said", "segments": [{"at", "text"}]}`, `{"item": "photo:<id>", "kind": "seen",
"text"}`) and `python -m homevideo.site import-words --db site.db FILE ... [--dry-run]`
puts it in (a record replaces what was kept for that item and kind). `GET
/api/search?q=WORD&q=...` answers, per word of the search (at most 8), the items it may
show this login with the moment and a snippet; `/api/library` says `words: true` when
there is anything to ask. The page asks only for the words its own filters did not
understand (`deepLookup` in static/js/deep.js), counts a hit as a match of that word (`DEEP`, read
by `textMatch`), shows the snippet on the card and opens a video two seconds before the
moment. In a photo's description, which is told at length, a word counts only as a word, in
another form or at the start of a longer one (`words.places`; "cat" is not in "indicating").
These words are free text like a title: a hidden person's name said on a video
is not taken out. A video's words are kept by its id and second, so after a clip moves
between two videos (`move-clips`) the tool that listens has to write both again. (After a
new start, end or split the site moves them along itself.)
`GET /api/moments?q=WORD&...&with=NAME&...` answers, per video, the one moment that fits the whole
search best: the most words, then what is seen before what is only said, then the most of those people in the same
shot (their face tracks and the faces on the stills) (`words.moments`). The page puts those videos
first (`nearly` in search.js, `momentsLookup` in deep.js) and opens them there. A phone's video is
one shot (`photo:<id>`, its rows have times), and opens there too (`playClip`). A `seen` text may end in
other words for the same thing in brackets (homevideo.describe): they are searched, not shown.
`serve --meaning http://127.0.0.1:11434` (`homevideo.site.meaning`; needs Ollama with
`ollama pull embeddinggemma:300m-qat-q8_0`) also finds the videos where what is seen means about what
was typed ("silly antics": two kids chase each other). The descriptions become numbers once, in the
background, in `meaning.db` beside site.db, which can be deleted at any time; a search asks the model
one question, and goes by words alone when it does not answer or something is in quotes (`&literal=1`). Opening
the library has the model loaded ahead of the first search (`Meaning.wake`). `/api/moments` then has "like" with
those moments (`words.alike`), and the page puts them before all others (`ALIKE`, `nearly` in
search.js). `words.LIKE`, how near is near enough, was measured with that model on a set of
searches: measure it again (`scripts/try_searches.py --meaning URL`) for another model.
`/api/moments` also has "written": the documents whose typed text holds the search, and where
(`homevideo.site.written`, from the record below; `/api/library` says `texts: true` when there are
any). A long text holds nearly every common word somewhere, so its words count only as themselves,
in another form or at the start of a longer one, and those that the title, the notes and the people
don't have must stand within `CLOSE` letters of each other. The page counts them as found (`WRITTEN` in search.js)
and shows what only the text holds under a heading of its own, after what the search is about
(`onlyWritten`). New texts are found after the next `gather`.
Photos by what is in the picture: `serve --looks DIR --photo-vectors sort-state.npz [--looks-python
PYTHON]` (`homevideo.site.looks`) starts `faces/clip_words.py` as a program of its own, which turns the
search into a CLIP vector and compares it with those `faces sort-photos` keeps (it says what
belongs in DIR). The site itself still needs neither numpy nor onnxruntime. The page sends what a picture could show of
the search (`&look=`, `lookOf` in search.js: no names or years, but the occasions and activities), never with something in quotes; `/api/moments` answers "looks",
the nearest first. There is no score that says "nothing fits": a search for what no photo shows
finds photos too, so the page says "look like it" and keeps them apart from what holds the words
(`LOOKS`, `state.sections` in library.js). `NEAR` and `SPREAD` were measured on a large library.

What every tool found, in one record (`homevideo.site.understanding`): `python -m homevideo.site
gather --config site.json [--speech DIR] [--looking DIR]` brings the transcripts, the tapes'
descriptions and dates, the photo sorting, in which photos faces were looked for, the documents' typed text (and what a model said about
each moment of a video) into `understanding.db` beside site.db, in one form: a `reading` per item
and tool, its `finding`s (a kind, a value, the second in the video and on the tape, or the
document's page), and a `description` per item and writer. It sends nothing anywhere, opens no video
or photo, writes only what changed, and can be deleted and made again. The search takes the
documents' texts from it, everything else still from `item_words`. A new tool that reads videos, photos or documents writes its answers here: give it a
name in `VERSIONS`, a line in `READERS` (and in manage.js) and a step in `Gather`. The record says
nothing about who may see an item, so a route that uses it asks the viewer's view first
(`App.understood`, `GET /api/admin/understanding`: Manage, Server, "What has been read"). What is
deleted for good is forgotten there too, and `backup` copies it along.

The side menu is a few places and nothing else (a long menu with headings
is hard to find one's way in): Home, Library, People, Family trees, Movies
and TV (for whoever has them), My things with the Add button under it (for whoever has
something there or may add), "Help with dates and names" (editors; the page the code and these
notes call Help label: it asks when a video was, who is in it and where). Each is an entry of one size with a small
picture; none is a heading, and only Add looks like a button. What belongs to one of these places is
on its page, not in the menu: the kinds (Everything, Photos, Videos, Letters and papers, Recipes) are tabs over
the library with the albums beside them, the map is the "Grid | Map" switch, Private and Shared
are the tabs of My things, and Movies, TV shows and Discs and requests are tabs of each other.
`placeOf` (nav.js) says which entry a page belongs to and `markPlace` (home.js) lights it;
Library, from the library itself, goes back to all of it (`goLibrary`). A new page goes under
the place it belongs to, as a tab there; a new entry in the menu is the owner's call.
The phone's tab bar has five places: Home, Library, People, Add and More; a login that may
not add has Family trees in Add's place (`renderMine`). What has no tab, My things first, is
under More, marked `phone-only` there; the picture of who is signed in opens the same menu.
The site opens on Home (the side menu's first entry, the brand, the first phone tab), and Home
on one large picture (`heroHtml` in home.js) with the top bar over it until the page moves past
it (`has-hero` and `hero-past` on the body): a video or photo of this day in past years, else
of the days around it (`onThisDay` in static/js/search.js, `leadsOf` in moments.js), else a
memory of any time, another each day (`memoryOf`). Its button plays the day's videos or opens
that year's photos, and "See all" is the day in the library. On a phone the greeting stands in
the bar over it, and the search is a button there. Below it: "Pick up where you left off"
(videos this login left unfinished: the video page posts where it stopped to `/api/progress`
every 10 s of play, on pause, at the end and on close, the same record the TV app uses), what
others shared with this login in the last 30 days (`owner.since` on its row), the family
faces, a picture for each decade, trips and big days, one question for editors (a video Help
label still asks about, or a face with no name), and on a phone a tile per kind. It is built in the browser from what
the page already holds, so it needs no route of its own. A bare address is Home; the
library with nothing asked of it is `lib=1`, and any search or filter means the library.
The video page is made for watching: the picture on black, then its title and day, four
buttons (Favorite, Album, Share, More), its story, the people with a name, comments. Behind
More are editing, naming, the whole tape, the timeline, who may see it and who changed what
(`state.moreDetails`). "Next up" lists what `playOrder` goes on with; the first one starts by
itself unless that is switched off there (kept in the browser, `playOn`). Share sends the
video's address, which opens only for a login that may see it.
What a page holds belongs to the login it was loaded for. When a session runs out the
sign-in form covers everything that was open; the same login signing in again carries on
where they were, and any other login starts the page over (a reload), so nothing the page
gathered for the last login (people, the tree, photos, answers still on their way) is
shown to the next. A new cache needs no clearing of its own because of that.

The library opens on the newest things (`sortFor` in layout.js; videos alone, papers alone, an
album and a trip go from the beginning). Its tabs stay in view all the way down (`.lib-bar`,
its height is `--tabs-h`), with one Filters button beside them for the rest: a sheet at the
side, or at the foot of a phone. Any year is one tap away on the rail at the right edge, on a
phone one drag of the handle there (`#yeardrag`); a year far down the list is drawn from its
own heading on (`startAt` in library.js), with a button back to the one before.

Every place on the site has an address, kept in the part after `#` beside the
filters and the open video (`scene=`): `view=people`, `person=<name>`, `group=<unnamed
group id>`, `view=loose`, `view=faces` (the faces with no name yet), `tree=<name>` (the tree drawn around them), `view=help`,
`item=<kind:id>` (an open photo, document or recipe; `sees=1`: the owner's "Who can see
this?" about it), `view=changes` (Recent changes),
`view=add` (adding things of their own), `view=who-am-i` (which person of the family one is), `view=who-sees` (Who can see what),
`addto=<item key>` or `addto=new` (the album sheet, over whatever else is open),
`filters=1` (the Filters sheet, over the library: static/js/filters.js. Back or its
own buttons take that step back and keep what was picked, `backFromFilters`). A person's
address also carries `pid=<their id>` once their page has said it (`viewParams`): the id
says who, the name is how the address was written, so a bookmark or a link from before a
rename opens the person (`openPerson(..., pid)` asks `/api/person?id=`, and the name alone
where the id is nobody's for this login) and is rewritten with the name they have now,
in place: `sigOf` goes by the name, and `applyView` puts today's name into the address it
was opening, so the correction is no step for Back. A stored address that names a person
by `pid` counts like one that names them (`App.reports_out`). Opening a section, a person, a
picture or that sheet is a step Back takes back; the next photo or another person in the tree only
replaces the address (`sigOf` in static/js/search.js decides which). A new section or dialog should
set its address in `viewParams` and open from it in `applyView`, never only on a click.
An address whose section is still loading (`addr.load`) owns the address bar only until
the family member does anything: every tap, key and typed letter is counted (`inputs`),
and a load that finds the count moved (`loading()`, `left`) records nothing, opens no
picture and changes no choice made meanwhile. A loader that applies something after its
answer (whom the tree is drawn around) compares the same count.

Recent changes (the name menu; `GET /api/changes?login=&limit=&before=`): what was
changed lately, newest first, each as a sentence with who, when, where to look and an
Undo. Editors see their own, admins everyone's or one login's; a view-only login has no
such page. It reads the history every change already leaves: faces.db `face_history`,
`person_history` and `edit_history` by batch (`FaceStore.changes`,
`homevideo.faces.changes`; only batches by a site login, so imports and the face
engine stay out) and site.db `edits`, where the fields one login changed on one video,
one after the other with no more than two minutes between them, are one change
(`Store.edit_changes`, found by its newest row, so it is whole wherever a page ends);
anyone else's edit to that video in between ends the change, so an Undo never reaches
over it. A People edit the site writes itself to keep a video in step with its faces
(`App.set_people(follows=batch)`, site.db `edit_follows`) is no change of its own: the
face change it followed is the one listed and undone, and the row is neither grouped
nor taken back by its id. (Edits up to `Store.follows_from()`, made before that was
recorded, are left out by time instead: a People-only edit within 5 seconds of the
same login naming, moving or renaming faces, `FaceStore.change_times`.) A change about
a person or a video the asking login may not see is left out, and so is a face change
none of whose pictures (`paths`: all of the batch's) is a video this login may see or
a photo it may see. What is left out
is passed over, not counted: both histories are read on, a page at a time
(`App._changes_to_faces`, `App._changes_to_videos`, merged newest first), until the
list is full or they end, so `more` is true only when something older can be shown.
`before=` is the answer's `next`, the place of the last change listed
(`App.changes_cursor`: "<time>:f:<batch>" or "<time>:e:<newest edit id>"; a time alone
means older than that), so changes made at the same moment are each listed once. Undo is `/api/faces/undo {batch}` for
faces, people and the tree, and `POST /api/changes/undo {edits: [ids]}` for a video's
details: each field gets a new edit row holding the value from before (site.db
`edit_undos` pairs the two, and a pair cancels out for later undos), refused when the
field was changed again since, or in between by a row that is not among the ones
asked for, and for someone else's edits unless an admin asks.
A People edit that took names off by hand also took their face-given marks
(`face_names`); it records which (`edit_unmarked`, `Store.taken_marks`), and its Undo
marks the ones a face on the video still carries again (`App.mark_again`), so they
leave with that face as before.
An edit id is a number kept from before, so it is asked about first
(`App.edits_out_of_reach`, over `Store.edit_steps`): an edit on a video the login may
not see, or to a People list that differs from the one before it in a person the
login may not see, is neither listed (the other fields changed with it still are)
nor taken back; its id is answered like one that was never an edit.
Comments, Help label marks, sharing rules and clip moves are not listed. "Report a
problem" (the name menu, and a line under every video; any login) stores what the
person wrote with the address they were on and their browser (site.db `reports`,
`POST /api/reports {text, address}`); admins read them under Recent changes, "Reported
problems" (`GET /api/reports`, `POST /api/reports/<n> {done}`), with a count in the
menu. Nothing is sent anywhere else. An admin is sent a report without its address
when the address names a person, a video or an item that admin may not see
(`App.reports_out`); the words stay as written, like all free text.

One library: the grid shows every kind of item together, with a Type facet
(Videos / Photos / Documents, shown only when there is more than one kind) and
"photos of"/"documents" in search. Tape scenes come from `/api/library`; every
other kind from `GET /api/items` as light rows shaped alike (`key` "kind:id",
`kind`, `id`, `title`, `date` partial ISO, `approximate`, `people`, admins also
`visibility`), so a new source only needs an adapter that yields such rows plus
its own `/media/...` routes. The grid draws 400 cards at a time. Person pages
show one strip (All / Videos / Photos / Documents).
Documents (and later other kinds no other source holds) live in site.db: `item`
(kind, title, date, approximate, place, source, notes), `item_file` (path, mime,
bytes, sha256; files stay where the importer put them on the NAS, arranged by
source, e.g. `photo-library/Family documents/Gilbert Calloway/<folder>/`) and
`item_person` (names, matched to People by name). `serve --items-root DIR`
(repeatable) serves only files under those folders: `/media/item/<id>/thumb|large`
(a JPEG of the first picture or PDF page, `sips` on the Mac, cached in
`--photo-cache`) and `/media/item/<id>/file/<n>` (the original, inline, with
nosniff), and `/media/item/<id>/page/<n>/<p>` (page p, from 1, of its n-th file as a JPEG;
poppler's `pdfinfo` counts a PDF's pages and `pdftoppm` draws them, kept in the cache as a
folder per file). Admins edit details (`PATCH /api/items/<id>`) and set who may see them;
nothing reaches another login until shared. `python -m homevideo.site
import-items --db site.db --dir DIR --person NAME [--source TEXT] [--dry-run]`
adds one item per PDF or picture under DIR (title from the file name; a date
written in it, e.g. 1958-02-11, March 4, 1957 or May 1957, as
the date, a bare year as an approximate one; subfolders as the source; other file types are listed
and left out), reuses sha256 values from DIR/manifest.json, and skips files
already imported, so it can be run again after more files are copied.

A document opens as a page to read (`static/js/documents.js`), under the search and beside
the menu, with everything that is about the file (its files, source, who sees it, editing)
closed at the end. A typed transcription or translation among its files, a PDF with a text
layer or a text file, is shown as words beside the pages of the scan, the translation first.
What makes it one (`static/js/reading.js`): headings on lines of their own, "English
translation" and "Italian transcription" (any language), before them "Summary", after them
"Translator's notes"; and `[page 2]` where the words of the scan's second page begin (marks
may skip pages or go out of order; without any, the words stand beside all the pages). In
the item's notes, lines such as "From: ..." at the top, "People mentioned: Name (who);
Name" and "Summary: ..." are read the same way. Any other document shows all its pages, and
its own words when its files have a text layer. On a phone it shows the words or the pages.
Pages are numbered in the order they are read, not the order they were scanned in.

An article from a newspaper or magazine is a document with a row in `article`
(site.db: paper, page, author as printed, deck, subject, summary, series and part, award,
warning, links; `site/articles.py` says what each may be). Its words are a text file of the
item; scans of the printed page may stand beside them as more files, pictures or a PDF without
a text layer, at any time later. `python -m homevideo.site import-articles --db site.db --dir
DIR [--dry-run]` reads DIR/articles.json and the text files beside it; an entry can go `with` a
file already on the site, and running it again after a correction changes what is there. The
item's People are its writers. Many articles are best kept in one stack (above): it
opens with the series and the subjects, and their headlines do not bury the letters.
Article text belongs to the papers: never in this repo.

Recipes (`homevideo.recipes`, `python -m homevideo.recipes`) are kept as plain
files so no recipe app locks the family in (host recipes that
apps use, not one app's database). One folder per recipe under a Recipes root:
`recipe.json` is a schema.org `Recipe` (JSON-LD, the format recipe websites
publish and Mealie, Tandoor, Paprika etc. import) holding only schema.org
properties (`KEEP`) plus apps' own detail in `x-structured` (`EXTENSIONS`; a meal-planning app
keeps amounts, units, shopping categories, step minutes and its recipe id there,
and syncs the folder with its meal-prep database): who it came from is `author`, the web page it was saved from
`url`, notes `comment`, pictures (card scans, photos of the dish) `image` as file
names relative to the folder ahead of any web addresses; ingredients are lines in
`recipeIngredient`, steps `HowToStep` objects (grouped in `HowToSection` when the
source grouped them). `recipe.md` beside it is the same recipe as readable text,
rewritten on every save. The files are the master copy: an app that edits
recipes in its own database must have its changes exported back. `url URL...`
saves recipes from web pages (their JSON-LD; the first picture as `photo.<ext>`),
`page FILE.html` from a saved page, `text FILE` a typed or transcribed card
(`from_text` documents the layout) with `--scan` pictures, `list` and `check`
(unreadable files, missing pictures, empty recipes). A taken folder name gets -2,
-3; the CLI never overwrites a recipe.
`serve --recipes-root DIR` (repeatable; `homevideo.site.recipes`) shows them in the
one library, read only (folders re-read at most every 30 s): rows `key`
"recipe:<folder name>", `kind` recipe, `title`, `date` (only a `datePublished`),
`people` (Person authors), `description` (description, ingredients, category,
cuisine, keywords: what search reads), `pictures`. Like documents they stay out of
the photo-and-video grid until asked for (header button "Recipes", Type: Recipes,
or "recipes" in the search); the viewer shows a page to cook from (`GET
/api/recipes/<name>`), and a person's page lists recipes from them under a Recipes
tab. `GET /api/recipes` is the feed for apps: every recipe the login may see as
schema.org JSON-LD, pictures as whole site addresses, `identifier` = the key.
Pictures are served only when `image` names a file in that recipe's own folder
(`/media/recipe/<name>/file/<file>`, `/thumb|large[/<n>]` JPEGs of the n-th picture,
PDF/TIFF scans too, cached in `--photo-cache`; the cook page shows those, linking the original). Visibility key `recipe:<name>`; no rule = admins only.

`homevideo faces` replaces Immich's face work with our own code.
`faces export-immich --out SNAP.db --env-file PATH/.env` copies
Immich's people, faces, boxes, fingerprints and assets into a SQLite snapshot
through `docker exec ... psql` in one REPEATABLE READ READ ONLY transaction
(`default_transaction_read_only=on`); it never writes to Immich, and leaves out
emails, passwords and every setting except machine learning. `faces import
SNAP.db --db faces.db --hand-records <merge undo JSONs> --map PREFIX=LOCAL`
builds the faces database: one person per name (case-insensitive) across all
logins, one media row per file, Apple Photos faces (`apple`) and faces in a
hand-merge record (`human`) locked, Immich's other assignments `immich`
(unlocked), unassigned faces `detected`; whole-frame scene sidecar regions
and faces on trashed assets are left out. Boxes are fractions 0-1 of the
picture Immich measured. It fails unless per-name face counts on the admin
login equal what was imported, and refuses to overwrite a faces.db holding
name changes. The report also checks every hand-record face sits on the name it
was merged into (or, for a group renamed in place, on its own person); `--alias OLD=NEW`
covers names folded away later, e.g. `--alias 'Dad=Walt Calloway'`. `faces check SNAP.db --models DIR --upload-root UPLOAD_LOCATION`
runs the native engine on Immich's own preview images and reports detection
overlap and fingerprint cosine against Immich's, plus speed per provider.
`faces locate-video --db faces.db --models DIR --record FILE` puts Immich's
video faces (imported with `frame_ms` NULL: Immich only analysed one thumbnail
frame and kept no time) on the frame they came from: it runs the engine on the
keyframes of each video's first `--seconds` (then every half second if needed)
and gives each face the time and box of the detection whose fingerprint
matches best (cosine >= `--min-match`, 0.6). Only `frame_ms` and the box
change; the record lists old values and `--undo RECORD` restores them.
`--dry-run`, `--media LIKE` and `--limit` try it on a few videos first.
Following people through the videos (all under `homevideo faces`):
`scan VIDEOS|DIR|LIST.txt --models DIR --out SCAN [--bodies] [--adaface]
[--jobs N --threads N] [--window 08:00-22:00]` looks at every video about once
a second (`--fps`; one ffmpeg per video, deinterlaced, `fps=...:round=up` so
frame `i` is what a player shows at `i/fps` s) and saves per video
`SCAN/<folder>__<stem>.npz` (faces: frame, box 0-1, landmarks, score,
sharpness, buffalo_l fingerprint, optional AdaFace fingerprint + its norm;
bodies with `--bodies`: YOLOX person boxes + OSNet clothing vectors; per-frame
colour-histogram distance) and `.json` (file size/mtime, settings, models,
timing). Vectors are float16. A video whose file and settings are unchanged is
skipped, so it resumes anywhere; `--window` starts no new video outside those
local hours (the NAS stays quiet at night). It never opens the faces database.
Models live in `--models`: `buffalo_l/`, `yolox/yolox_s.onnx`, `osnet/*.onnx`,
`adaface/*.onnx` (the CVLFace AdaFace export takes RGB like ArcFace).
`tracks SCAN --out TRACKS` (seconds, no decoding): shots where the histogram
distance passes `--cut` (0.45); faces paired with the body they head (close-ups
allowed); observations linked frame to frame within a shot by face fingerprint
(cosine 0.40, never below 0.25), else by clothes and box overlap, a person may
vanish for 3 frames; tracks then joined into the people of the video: by
fingerprint (average of each track's clearest faces, average linkage 0.45),
never two tracks on screen together (more than 1 shared frame); brief
fragments (3 frames or fewer) join the bigger person they clearly look most
like (0.33, margin 0.08); two people whose clothes match closely (0.85,
margin 0.05) and whose faces don't disagree (cosine 0.15 or more, clothes +
face 1.10) are one person (profile views); a track with no usable face joins
the person whose clothes match clearly best (0.75, margin 0.05), within that
video only. A face pairs with a body when it sits in the body's top half
(top 80% for close-ups); a body-only link needs the next frame and the box in
place. Body-only
tracks need 3 frames and a mean detection score of 0.6; smudges (best face
quality under 0.12) are dropped. Writes `<key>.tracks.json` (shots, tracks
with points `t`, `face`, `body`, `q`, `rep` = clearest moment; people with
seconds on screen), `people-vectors.npz` and `track-vectors.npz`.
`cluster TRACKS --db faces.db --out names.json [--out-root OUT]` opens the
database read-only (`FaceStore(read_only=True)`) and names each person of each
video: `on-video` (a named face on that video, or on the keyframe stills of its
clips when `--out-root` is given, at that time and place or by fingerprint
0.55; two thirds must agree, locked names count triple), `group` (average-linkage
clusters across videos at 0.50, people of one video never together; the
group's named members agree), `looks-like` (top-5 mean cosine to a person's
named faces >= 0.55, ahead by 0.08), `same-video` (>= 0.40 when that name is
already on the video at other times), else `suggest` (>= 0.40) or `unknown`, both
on the `review` list biggest first. For tapes only people who are on the tapes
are candidates (a locked tape face or 10 named tape faces). Ages: with birth years (the family details in faces.db, `FaceStore.birth_years()` when present, or `--births FILE` {name: year}), a person not yet born on the video's date is never a candidate, and a child under 13 is compared with their faces from within 3 years of that age (when there are 3 or more). Dates: the scene video's `taken_at`; keyframe stills and undated scenes (before 1950) take their tape's median year. `--eval` scores the
guesses against the on-video names. `sheets TRACKS --out DIR [--names
names.json]` draws one row per person (grey: face, orange: body only).
`compare-models --db faces.db --models DIR --out FILE` compares buffalo_l and
AdaFace on named tape faces (cross-tape TAR@FAR, AUC, rank-1; AdaFace
+1-2 points, so the scan runs buffalo_l only). `import-tracks TRACKS --db
faces.db --names names.json --record FILE` backs the database up
(`<db>.pre-tracks-<time>`), adds `track` + `track_point` rows, links faces
already there (`face.track_id`, names untouched) and gives every other track
one new unlocked `engine` face at its clearest moment (`face.kind` `face` or
`body`), on the decided name or an unnamed group per cluster; `--undo` removes
the run except faces someone has named since. `FaceStore.version()` counts
tracks too.
New photos without Immich: `homevideo faces add-photos --db faces.db --root
DIR=LIBRARY [--root ...] --models DIR --record REC [--window 08:00-22:00]` adds
every picture or video under the folders that `media` doesn't know yet (skips
`@eaDir`, dot files, sidecars), the motion half of a Live Photo (`IMG_1.MOV` or
`IMG_1_HEVC.MOV` beside `IMG_1.HEIC`) hidden, `taken_at` from exiftool (else the
file time) in the import's form, "2019-05-06 12:30:45+00" = local wall-clock time (its "+00" means nothing:
take the day as it is written, never as a moment; `homevideo.tools.find_tool` finds exiftool for a
service with a short PATH too), upright width/height. It finds faces with buffalo_l
(threshold 0.7; one frame 1 s into a visible video, `frame_ms` 1000) and names
them like Immich's recognition did: at least `--min-faces` (3) of the 20 nearest
faces of one person within cosine `--min-cos` (0.5), more than any other person.
A named match is an unlocked `engine` guess, an unnamed group's match joins the
group (`detected`), the rest stay without a person; one `face_history` batch per
run (reason "new photo"). Short write transactions, so the site keeps working;
`FaceStore.version()` counts media too, so a photo with no face still reaches
the site. A file that can't be read gets no media row (listed under `errors`), so
the next run tries it again. `--dry-run` writes only the record; `--undo` removes
the faces nobody changed since and hides (never deletes, so no later photo gets
the id and its sharing rule) the media rows (same id and path) left without faces
or tracks; a later run doesn't add those files again. It then marks the record
undone so it can't run twice. Which media rows a run added is also kept in faces.db `meta`
(`add_photos:<batch>:<media id>` = path, written with the row), and the record
holds the batch before anything is committed, so an interrupted run can be undone. `--folder-state FILE`
remembers each folder's modification time and subfolders; the next run lists only
folders whose own time changed (a file added or removed there) and skips the rest
(listing them all is slow over a network share); folders holding a
file still without a media row (error, `--limit`, time window) are listed again. The
state is tied to the database path, the roots and the database's highest media id: another
database, other roots, or a database restored from an older backup lists everything. A record
belongs to one run and one database: a run refuses an existing record, and undo
refuses a database other than the record's.
Grouping without Immich: `homevideo faces group --db faces.db --record REC [--min-cos
0.5] [--min-faces 3] [--dry-run] [--undo]` (`homevideo.faces.group`) does what Immich's
clustering did for a database that never saw Immich. Faces with no person (not deleted,
not locked, with a fingerprint, `kind` face) are first matched to the people there the
way `add-photos` names a face (a named match is an unlocked `engine` guess, an unnamed
group's match `detected`); the rest are clustered (`cluster.cluster`, average linkage cut
at `--min-cos`, 6,000 faces a chunk, two faces on one picture never together), each
cluster of `--min-faces` or more becomes a new unnamed person, and leftovers that clearly
match a new group join it before the next chunk. Nobody is ever placed twice on one
picture. One `face_history` batch (reason "group"), its id in the record before the
commit; `--undo` puts back each face nobody changed since and deletes the groups it made
once empty and unreferenced. A second run only looks at faces still without a person.
Pictures Pillow cannot open alone (HEIC, RAW) are read through `homevideo.pictures`:
`pillow-heif` when installed (extra `heic`), else `sips` on a Mac, else ffmpeg; the face
engine, `sort-photos` and the site's photo pictures all go through it, and a HEIC that
nothing can read fails with the install hint.
`homevideo faces sort-photos --db faces.db --classes photo-classes.json --state
sort-state.npz --model visual.onnx [--window 08:00-21:00] [--dry-run]` sorts the photos
added since the last sort into the site's photo classes (`serve --photo-classes`):
Essential, Duplicates, Screenshots, Documents & receipts, Other. It reads faces.db only.
Each new picture is read once (1440 px; `sips` for HEIC/RAW), embedded with CLIP
ViT-B-32 (OpenAI weights as ONNX, the model Immich used; cosine 0.998 against Immich's
own vectors on its previews) and sorted by the rules of the first sort (module
docstring): screenshot marks and screen sizes, RAW copies, a 6-way classifier on the
CLIP vector (photo, doc, screen, thing, food, pet; weights in the state file),
dark/blank pictures, and repeats (cosine >= 0.95 within 120 s, >= 0.93 within 5 s). A
new repeat of an old photo joins its group and never replaces the photo shown. Photos
already in the file keep their category; the state file keeps every sorted photo's
vector. The classes file is written in one step (chmod 644) after a dated `.bak-` copy
(three kept); the site picks it up without a restart. A picture that can't be read is
sorted by the rules only and stays shown.
`homevideo people OUT --faces-db faces.db` reads names from faces.db instead
of Immich (`--dry-run --dump FILE` to compare sources without writing).
`homevideo.faces.store.FaceStore` is the API the site uses (one connection
per call, WAL): `faces_for_media`, `assign` (creates a new person by name),
`add_face` (a drawn box, also on a video frame via `frame_ms`), `reject`,
`rename_person`, `merge_people`, `undo` (by batch). The engine
(`homevideo.faces.engine`, extra `faces`: onnxruntime + numpy) matches
InsightFace's own code exactly (same boxes, cosine 1.0 on its sample photo).

`homevideo batch TAPES -o OUT` writes the same folder per tape, plus
`keyframes/`, `sheets/` and `OUT/batch-status.json`. A DV timestamp becomes
`recorded_at` only when it is more than two days before the file's
`creation_time`; otherwise it is the capture clock and stays in `dv_timestamp`.

When a step fills `recorded_at` (or adds fields such as `recorded_at_source`,
`ocr_text`, `title`, `people`, `location`), say in the PR which source the
value came from and how confident it is.

## Roadmap (pick one, open a small PR)

1. **Recording dates.** Fill `recorded_at` per clip from, in order: DV embedded
   recording date (`dvrescue`), burned-in on-screen date (OCR on a few frames
   per clip), manual tape log. Record which one was used.
2. **Split on date changes.** When the burned-in date changes mid-scene, treat
   it as a clip boundary.
3. **Thumbnails / contact sheet** per clip for quick review.
4. **Batch over the NAS share** with resume (skip tapes whose `clips.json`
   already exists), plus a small review UI or CSV round-trip for titles.
5. **Write metadata into clips** (`creation_time` from `recorded_at`, titles)
   so Photos/Plex/Synology Photos sort them by date.
