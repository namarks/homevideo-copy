# The family site: how it is put together

A map for whoever changes the site next (a person or an agent). AGENTS.md says
what every feature does and why; this says where things live and what a change
has to touch. Try anything on the made-up library first:

```sh
python -m homevideo.site demo /tmp/family-demo     # http://127.0.0.1:8811
```

## The shape

One Python process (standard library only, `ThreadingHTTPServer`) serves a
single page (`static/index.html`, `app.css`, the scripts in `static/js`) and a JSON API under
`/api/`, plus pictures and video under `/media/`. There is no build step and no
framework on either side. On the home server it runs as a LaunchAgent behind Caddy.

```
browser ── js/*.js ─> /api/*  ─┐
                     /media/* ─┤  web/: Handler (one per request)
                               │     └─ app/: App (one per process): what a login is sent
                               ├─ Library   clips.json + keyframes under OUT (read only)
                               ├─ Store     site.db: logins, edits, comments, rules, items
                               ├─ FaceStore faces.db: people, faces, tracks, the family tree
                               ├─ Photos / Items / Recipes / MediaLibrary: other kinds of item
                               └─ Access    one login's view of the visibility rules
```

## Where the data lives

| What | Where | Written by |
| --- | --- | --- |
| Tapes' scenes, stills, pipeline titles and dates | `OUT/<tape>/clips.json`, `keyframes/` | the pipeline only; the site never writes here |
| Logins, sessions, edits (a history row per field), comments, answers, watch progress, Help label marks, visibility rules, documents | `site.db` (`site/store.py`) | the site |
| People, faces, face history, tracks, family tree, person details | `faces.db` (`faces/store.py`, `faces/family.py`) | the site (also the faces in what somebody added, and that they were looked for: `face_look`, `site/newfaces.py`), and the face jobs (scan, add-photos) |
| Photo originals, documents, recipes | folders on the NAS, read only | importers |
| Suggested titles for videos and photos (`serve --titles`) | `titles.json` beside `site.db` (`site/titles.py`) | written outside the site; a title typed on the site wins |
| The list of movies and TV: names, descriptions, episodes, which file each plays (`serve --media-list`) | one SQLite file beside `site.db` (`site/medialist.py`); the videos in `Movies/` and `TV/` of `--movies-root` | the importer; `fill-media-list` once, `refresh-media-list` now and then; the site only reads it |
| Movies and TV on their way into the library (`serve --uploads-root`) | one folder each, handed over by a rename (`site/uploads.py`) | the site while it is sent or asks something, the importer in between |
| What the family adds (`serve --family-root`) | `<login>/Photos and videos/<year>/` and `<login>/Documents/`, under their own names; arriving files in `.sending` (`site/added.py`); whose each is and what was sent: `owners` and `added` in site.db | the site |
| Sign-ins to iCloud for a daily copy (`serve --icloud-root`), and which photos came already | a folder on the site's computer, for its user only, a folder in it per login (`site/icloud.py`); in no backup | the site and `site/icloud_helper.py` |
| The discs that go into the library, titles people asked for | `site.db` (`discs`, `title_requests`); how each is getting on is worked out from the library (`site/discs.py`) | the site, `import-discs` once |
| What the descriptions of the videos mean, as numbers (`serve --meaning`) | `meaning.db` beside `site.db` (`site/meaning.py`) | the site, by itself; delete it and it is made again |
| What every tool found in the videos, photos and documents: one form for all of it | `understanding.db` beside `site.db` (`site/understanding.py`) | `gather`, run beside the site; the site reads it, and forgets in it what is deleted for good |
| Thumbnails and large pictures made from them | `photo-cache/` beside `site.db` | the site |

Both databases are SQLite in WAL mode with one connection per call, closed when
the call ends (a leaked connection per request once ran the process out of file
handles). `python -m homevideo.site backup` copies both safely while the site
runs.

Two rules follow from this layout:

- An edit never changes what the pipeline wrote. The shown value is the latest
  edit row, else the pipeline's (`App.shown`). `export-edits` hands edits back
  to the pipeline once a day.
- Two people may have one name: a name the site shows or takes is then a *label*
  ("Oscar Calloway (b. 1920)"), unique and worked out by the face store
  (`homevideo.faces.labels`). After a change that can move a label, call
  `App.labels_moved`; a request that names someone with a bare shared name is answered
  409 with `choices` by `read_json`.
- People are joined across the two databases **by name** (`name_key`), and a
  video's People list also keeps who each name is (site.db `edit_people`: the
  faces database's person id beside the name as written). `App.shown` reads
  such a name as the person is called today, so a rename
  (`/api/people/rename`) only writes the lists that hold the old name as
  typed text. What a login is sent says who each name is (`people_ids`,
  `App.people_index`). Write a video's edits through `App.add_edits`, read
  stored People values through `App.named`, and never compare raw names.
  Documents keep ids the same way (`item_person.person_id`; read items
  through `App.listed_items`, write through `App.set_item`). The page still
  sends names: sending ids is the next step.

## A request

`Handler` checks the session cookie, calls `App.set_viewer(user)` (a
thread-local: who is asking), requires `X-Requested-With: fetch` on anything
that changes data, and routes on the path in `route_get` or the `do_POST` family.
Routes are listed, with who may call them, in the docstring at the top of
`web/routes.py`: add a line there with every new route.

`App` and `Handler` are each one class written in several files, a part per
subject (the parts are plain classes that the real one inherits from):

| `site/app/` (`App`) | What is in it |
| --- | --- |
| `__init__.py` | `App` itself: what it is made from, a video's frames |
| `viewer.py` | who is asking and what they may see |
| `videos.py` | the video library: search, places, Help label, clip moves, questions |
| `recuts.py` | where a tape's videos start and end: asking for another cut, and what follows the footage once it is made |
| `changes.py` | Recent changes, reported problems |
| `photos.py`, `items.py` | photos; documents, recipes, movies, albums |
| `uploads.py` | movies and TV being sent to the library (`/api/uploads`) |
| `added.py` | the family's own photos, videos and documents being added (`/api/add`) and deleted (`/api/deleted`) |
| `newfaces.py` | the faces in what was added (`serve --face-models`): what waits, the program that looks (`faces/look.py`), what it finds written down |
| `articles.py` | newspaper articles as documents to read (`import-articles`) |
| `discs.py` | the discs that go into the library and titles people ask for (`/api/discs`) |
| `status.py` | how the server is doing, for admins (`/api/admin/status`), and how much of the library has been read (`/api/admin/understanding`) |
| `map.py` | the library's map: where videos and photos were taken (`/api/map`) |
| `faces.py`, `people.py`, `tree.py` | faces on one video; People; the family tree |
| `names.py` | renames, People lists in step with faces |
| `base.py` | what the parts share (`HiddenNames`, `whole_truth`) |

| `site/web/` (`Handler`) | What is in it |
| --- | --- |
| `__init__.py` | `Handler`, `make_handler(app)` |
| `plumbing.py` | reading a request, sending an answer, `read_json`, who is signed in |
| `routes.py` | `route_get` and `mutate`: which method answers which address |
| `accounts.py`, `edits.py`, `faces.py`, `people.py` | what each kind of change does |
| `uploads.py` | the pieces of a movie being sent, and what is done with an upload |
| `icloud.py` | signing in to iCloud for a daily copy: its page, which stands apart from the rest, and `/api/icloud` |
| `discs.py` | Discs and requests: every address of it |
| `files.py` | the page's files, keyframes, videos |
| `common.py` | what the parts share (`STATIC`, `NAME_FIELDS`, `name_fault`) |

`server.py` only starts the server (and still names `App` and `make_handler`
for imports). Rules for the parts:

- A method goes in the file of its subject. A part calls any other through
  `self` (in the handler, the app is `self.app`), so the parts never import
  each other; `base.py` and `common.py` import none of them.
- A name may be written in one part only: a second one would hide the first
  without a word (`tests/test_site_layout.py` checks this).
- A method moved to another file needs that file's imports. The same test
  runs `pyflakes` over the site's code, so a missing one fails there and not
  in front of the family.

**Who may see what is decided on the server, per request.** Anything that sends
items, names or faces must go through the viewer's view:

- items (`scene:`, `photo:`, `doc:`, `recipe:`, `media:`): `App.access()`,
  `visible_photos`, `visible_items`, `visible_recipes`; a file route answers 404
  for an item the login may not see, and no count includes it;
- people an admin has hidden from a login: `App.seen`, `seen_faces`, `shown_out`
  (`hidden_people()` is the one list: ask it `.has(name)`; `App.names_of` gives
  every name a person goes or went by).

Hiding a person has to hold for what comes in as well:

- a name a login types (a field in `NAME_FIELDS` or `NAME_LISTS`) is checked in
  `read_json`; a new field that names a person goes in one of the two;
- a person a login gives by id (`name_id`, `people_ids`... beside those fields) is
  named in `read_json` before that check (`names_by_id`), and an id of someone the
  login may not see is answered like an id nobody has;
- a People list a login saves goes through `App.keep_hidden`, because the login
  was sent the list without the hidden names;
- a change addressed by a number kept from before (a face id, an Undo batch) is
  asked about first with `App.out_of_reach`, and answered as if it did not exist.

A new route that returns a scene should return `app.shown_out(scene)`, never
`app.shown(scene)` (that one is the whole truth, for the server's own reasoning).
`tests/test_site_visibility.py` and `tests/test_site_person_visibility.py` show
how to check a new route from a second login.

Slow things are worked out once and kept: every face per video
(`family_faces`, rebuilt in the background while the face scan keeps writing),
the photo catalog, `people_payload`. `faces.version()` is the cache key. A
route must not build these inside a request when it can answer "warming" and
let the page ask again (`/api/family` does this).

**The page never waits for a list it has seen before.** The library, the photos and
documents, the people and the albums are large, and slow to list while the server's
machine is busy. The browser keeps those four answers (`Plumbing.send_kept`): the page
asks for them by the login they are for (`?as=<login>`), draws at once from what is
kept, and asks the server for them again in the background, which answers 304 when
nothing changed (the ETag is of the whole answer, so whatever is added to one is
covered). What is new is drawn where one was; a video, picture or document that is
open follows (`followScene`, `followItems`), or closes when it is no longer this
login's to see. Rules to keep:

- the kept lists are read only after the server has said who is signed in, and
  signing out clears them (`Clear-Site-Data`);
- an answer that is not whole yet (`warming`) is not kept;
- a change made on the page makes a list asked for before it out of date
  (`changes` in `session.js`), so it is asked for again;
- a new big list the page starts with goes the same way: `send_kept` in the route,
  `kept` and `fresh` on the page.

## The page

The page's code is a folder of browser modules, `static/js`, one file per part
of the site, with no build step: `index.html` loads `main.js`, which imports
the rest. Each file says in its first lines what it holds.

| File | What is in it |
| --- | --- |
| `search.js` | Pure helpers: reading a search, matching (what nearly fits comes after what fits: `nearly`), `sigOf`, `onThisDay`. No page needed, so the node-run tests in `tests/test_site.py` load it. |
| `core.js` | What every file shares: `$`, `esc`, `enc` and `state` (library, filters, the open video). |
| `session.js` | `api` (every request), signing in and out, `start`, and the lists the browser keeps (`kept`, `fresh`). |
| `library.js`, `events.js` | Loading, filtering, the grid; the search box, filters and keys. |
| `chapters.js` | Pure: someone's videos and photos as the chapters of their life (by age, else by decade or year), and which pictures stand for each. Loaded by `tests/test_site_chapters.py`. |
| `moments.js` | Pure: what Home leads with, found in the library itself: this day in past years, trips and big days, a picture for each decade; and what goes with an open video: the same day, the occasion in other years, how old a child was; and the strip of a photo's day. Loaded by `tests/test_site_moments.py`. |
| `sha256.js` | Pure: checksums for a page opened without https, where browsers keep theirs away. Tested in `tests/test_site_sha256.py`. |
| `layout.js` | Pure: how a list is laid out in the grid, under which headings (years, decades, months, big days) and in which form (a video's card, a photo's tile, a document's page, a recipe). Loaded by `tests/test_site_layout_grid.py`. |
| `video.js`, `cast.js`, `faces.js`, `nowtag.js` | The video page and its timeline; who is in it; the Faces sheet; naming a face beside the player while it plays. |
| `tape.js`, `tapetime.js` | The whole tape a video comes from (`tp`; address `tape=<tape>&at=<seconds>`): its videos played one after the other under one bar. `tapetime.js` is pure: where a moment of the tape is in them, and back (`tests/test_site_tape.py`). |
| `tapecut.js` | On that page, for editors: another start or end for the video that is on, or cutting it in two (`tests/test_site_recut.py`). |
| `address.js`, `nav.js`, `home.js` | Addresses (`addr`); sections and filter menus; Home, the side menu and tab bar. |
| `motion.js` | How a picture grows from where it was tapped and goes back, and how pictures arrive (`data-c`: the colour of a photo's place, from `site/colours.py`). |
| `suggest.js`, `ideas.js` | Under the search, from the first letter: who and what it could be about (`ideas.js` is pure), and what to try when nothing fits. |
| `finder.js` | The top bar's box where a section can be looked through itself: movies, shows, discs, people, the tree. |
| `filters.js` | The Filters sheet: the kinds, the filters (`#facets`, drawn by `library.js`), the order, grid or map. |
| `when.js` | When a photo is from, said by the family: on its details, and for everything just added at once. |
| `whoami.js` | "Which one is you?": asked once, on a first visit; the same choice on the account sheet. |
| `people.js`, `tree.js` | People and person pages (`pp`); the family trees (`tr`: one per family nobody linked to another, `treeGroups` in `search.js`). |
| `photos.js`, `captions.js`, `albums.js`, `deep.js` | The viewer for photos and recipes (`ph`; documents open in it too); captions; favorites and albums; search by what was said or shown. |
| `documents.js`, `reading.js` | A document open to read (`rd`), a page of its own in that viewer: its pages beside their words, its details at the end; `reading.js` is pure: how typed words are split into languages, pages and notes (`tests/test_site_reading.py`). |
| `stacks.js` | Pure: which albums are stacks of documents, how the list by date folds them (one card where a stack starts, a link beside each later heading), and which of the three kinds a stack opens as: articles, letters or papers (`tests/test_site_stacks.py`; the cards are drawn in `library.js`, what stands above an open stack by `frontHtml` in `albums.js`). |
| `articles.js` | Pure: which stories are whose, a series in its order, an article's text apart from its captions (`tests/test_site_articles.py`). |
| `help.js`, `account.js`, `places.js` | Help label (`lab`) and family questions; account, Recent changes, logins; town suggestions. |
| `extras.js` | Naming the extras on a movie's disc (admins). |
| `movies.js` | Movies and TV shows (`mv`, one panel): posters, a movie's page, the player. |
| `shows.js` | A TV show's page in that panel: its seasons and episodes. |
| `stream.js` | A movie's lighter versions in that player: which address a browser gets, hls.js (`static/hls.js`, loaded on first use), the soundtrack, subtitle and picture menus. |
| `manage.js` | Manage (`mg`, admins): what is shared with whom, how the server is doing (`site/status.py`); the logins on its third tab are in `account.js`. |
| `owners.js` | Whose a thing is and who sees it, in words (`whoSees`): "Private: only you and …" names the keeper. No page in it, so node tests it. |
| `mine.js` | My things: the menu's Private (whatever nobody else sees, `mineOf` in `search.js`) and Shared by me, the "who sees this" line on a photo, document or recipe, and its owner's "Who can see this?". |
| `add.js` | Add (`ad`): choosing files, "Who can see these?", sending them a few at a time, how it went. |
| `deleted.js` | Recently deleted (`dl`): putting back what this login deleted, or deleting it for good. (The Delete button and its question: `mine.js`.) |
| `explain.js` | "Who can see what" (`ex`): what private and shared mean, in plain words. |
| `share.js` | "Pick to share" in the library (admins): picking many things, saying who sees them, Undo. |
| `uploads.js` | Add movies and TV (`up`, admins; in the menu under their name, since the family's own Add is another thing): choosing files, "Is this right?", sending them in pieces, how each one is getting on. |
| `discs.js` | Discs and requests (`dc`): asking for a title, who asked for what, the discs and which are in the library. |
| `map.js` | The library as a map (`mp`): Leaflet (`static/leaflet.js`, loaded on first use), pins, a pin's list. |

How the files fit together:

- A file **exports** what other files use and **imports** what it uses; a name
  that is missing or declared twice stops the page from loading, and a test
  (`test_page_scripts_fit_together`) and the browser walk both catch it.
- Files import each other freely, in circles too. That is safe because code
  that *does* something when the page loads (wiring up a button) is not at the
  top level of a file: it sits in `setup.push(() => { ... })` next to the
  functions it wires, and `main.js` runs every file's steps, in page order,
  once all files are loaded. Put new wiring in such a step.
- The top level of a file holds only functions and values that need nothing
  from other files while loading, except from `core.js` and `search.js`:
  `core.js` imports only `search.js`, which imports only `owners.js`, which imports nothing, so both are
  always ready first. Keep it that way (the test checks).
- State that several files change lives in an object (`state`, `pp`, `tr`,
  `ph`), because an imported `let` cannot be assigned from another file.

Things to know before changing it:

- **No inline styles or scripts.** The page is served with a strict
  Content-Security-Policy; set styles through classes or the CSSOM.
- **Every place has an address** (the part after `#`). A new section, dialog or
  kind of page sets its address in `viewParams` and opens from it in
  `applyView`; `sigOf` decides whether a change is a step Back undoes. A click
  handler alone is not enough: reload and Back must land in the same place.
- **A section** (People, the tree, Help label, Movies and TV shows, Add) is a full-height panel under the
  top bar, listed in `SECTIONS`; `syncNav` keeps the side menu and the phone tab
  bar in step (`placeOf` says which menu entry a section belongs to). Don't add
  buttons to the top bar, and keep the side menu to its few places: a new page
  goes under the place it belongs to, as a tab on that page (the kinds and albums
  over the library, Movies / TV shows / Discs and requests), and on a phone in
  the tab bar or under More only if it matters there.
- The page names `app.css` and its scripts by a version (a hash of every page
  file; `?v=...` for the stylesheet and `/static/v/<version>/main.js` for the
  scripts, put into `index.html` as it is served), so browsers keep them for
  good and a plain reload always gets matching code. A tab left open across a
  deploy asks `/api/version` when it is looked at again and offers "Reload".

## Tests

```sh
pytest -q                                  # everything; about two minutes
pytest -q tests/test_site.py               # the page's pure functions and the core API
pytest -q tests/test_site_browser.py       # the site in a real browser (needs node + Playwright)
```

API tests start the real server on a free port with a tiny library made by
ffmpeg and call it over HTTP as one or more logins (`_client` in
`tests/test_site.py`). The browser test builds the demo library, serves it and
runs `tests/browser/smoke.js`, which signs in as an admin, a view-only login
and on a phone and walks the main paths, failing on any page error. CI runs it
in its own job. When a change adds a place or a control the family will use,
add a step for it there.

## Deploying

The home server serves from a git worktree at a known commit. Changes to
`static/` are live as soon as the worktree moves; changes to any `.py` file
need the LaunchAgent restarted, which the owner does. Move the worktree and restart
together when a commit changes both, because new page code may call routes the
running server does not have yet. `scripts/deploy-site.sh [COMMIT]` does this
in order: it lists what a move would change, copies `site.db`, moves the
checkout when only page files changed, and otherwise changes nothing until it
is run with `--restart` (then it restarts the service and waits for
`/api/version` to report the new commit). It always prints how to go back.
`scripts/deploy-site.sh --auto`, run by a timer, does the same with the restart
whenever main moves: it waits for the commit's GitHub checks and for any running
pipeline job, and goes back to the previous commit by itself if the restarted site
does not come up on the new one.

`GET /api/version` (no sign-in) says what is running: `running` is the commit
the server's Python was loaded from, `checkout` the commit the worktree is on
now, `static` the page files' version. `running` and `checkout` differing
means a restart is still owed (or only page files moved).

The service's options can live in one JSON file instead of a long command
line: `python -m homevideo.site serve --config ~/home-server/site.json`, one
key per `serve` option (`"photos-root": [..]` repeats it, `true` sets a
switch); anything also given on the command line wins. The file holds paths
of this one machine, so it is not in the repository. Everything the Mac's home server keeps (data, cache,
jobs, logs, NAS mount points) lives under one folder, `~/home-server`, whose
`home-server.env` names every path; after a folder moves, `move-paths` rewrites the
paths the databases store and renames the cache to match (AGENTS.md, "Moving folders").
