"""Every route of the family video site: ``route_get`` answers what is read,
``mutate`` what is changed. A new route is added to one of the two and to the
list below.

Routes (all but the login page and static files need a signed-in session):

    GET  /                          the app (static/index.html)
    GET  /static/<file>             app.css, the icon; with the ?v=<version> the page names
                                    them by, kept by the browser for good
    GET  /static/v/<version>/<file> the page's scripts (static/js: browser modules that
                                    load each other by relative address, so the version
                                    is in the path and reaches every one of them)
    GET  /api/version               no sign-in: {running, checkout, static, started}: the
                                    commit the server's code was loaded from, the commit
                                    the checkout is on now, the page files' version
    GET  /api/me                    who is signed in
    POST /api/me                    {i_am: id | null}: who you are on the family tree
                                    (null: rather not say); ``me`` of /api/family goes by it
    POST /api/login                 {username, password} -> session cookie; {user, keeper: who sees
                                    their private things too, by name (null: nobody else), for a
                                    login that may add}
    POST /api/logout
    GET  /api/invite/<token>        whose welcome link this is (no session needed)
    POST /api/invite/<token>        {password}: choose a password, get a session
    POST /api/password              {current, new}: change your own password
    GET  /api/admin/users           admins: every login and its state
    GET  /api/admin/status          admins: space left, the last backup, regular jobs and what is
                                    being worked on (homevideo.site.status)
    GET  /api/admin/understanding   admins: how much of the library each tool has read
                                    (homevideo.site.understanding)
    POST /api/admin/users           admins: {username, display_name, can_edit, is_admin}
    PATCH /api/admin/users/<name>   admins: {display_name, can_edit, is_admin, disabled, can_watch:
                                    movies and TV shows, in the apps and on the website,
                                    movies_only: those and nothing else that is here}
    POST /api/admin/users/<name>/invite  admins: a new one-time welcome link
    GET  /api/library               every scene as shown, plus comments. (?as=<login>, here and on
                                    /api/items, /api/people and /api/collections: the browser may
                                    keep the answer for that login: ``Plumbing.send_kept``)
    PATCH /api/scenes/<id>          {field: value, ...} edits (null = undo)
    GET  /api/scenes/<id>/history   who changed what
    POST /api/scenes/<id>/comments  {text}
    DELETE /api/comments/<n>        your own comment
    GET  /api/edits                 current edits, for the pipeline to apply
    GET  /api/places?q=<text>       town suggestions, typos forgiven (places used first)
    GET  /api/tape/<tape>           a whole tape as its videos in order, and where on the tape
                                    each clip of them is ([start, seconds])
    GET  /api/map                   the library's map: {towns: {area: [lat, lon]}, photos
                                    (admins: {media id: [lat, lon]}), tiles, credit}
    GET  /map/tile/<z>/<x>/<y>.png  a map picture, fetched once from serve --map-tiles and kept
    GET  /api/scenes/<id>/faces     faces on the scene's stills and tagged video frames, and
                                    when named people are on screen (face tracks)
    POST /api/scenes/<id>/faces     {still | frame_ms, box, name}: a box drawn by a person
    POST /api/faces/<n>             {name, scene}: name a face (null = "not this person");
                                    {remove: true, scene}: take a wrong box away
    POST /api/faces/group           {scene, name, ids | group}: name look-alike faces at once
    POST /api/scenes/<id>/move-clip {clip, to: prev|next}: the first (last) clip belongs to
                                    the video before (after); moved by the daily job
    POST /api/clip-moves/<n>/undo   take back a move that hasn't happened yet
    POST /api/scenes/<id>/recut     {start, end}: where the video should start and end, in seconds
                                    on its tape (the part between goes to or comes from the
                                    video beside it; {leave_start | leave_end: true}: into no
                                    video), or {split, title}: from there on a video of its own;
                                    made by the daily job
    POST /api/recuts/<n>/undo       take back such a change that hasn't happened yet
    POST /api/faces/undo            {batch}: take back your last face change (or People page change)
    GET  /api/search?q=WORD&q=...   where each word (or phrase) was said in a video or is shown
                                    in a photo (import-words), with the moment
    GET  /api/moments?q=WORD&...&with=NAME&...   the one moment of each video that fits those
                                    words best with those people on screen (--meaning: or
                                    means about the same, unless &literal=1), and the
                                    documents whose typed text holds them ("written");
                                    &look=TEXT: the photos that look like it (--looks)
    GET  /api/collections           this login's favourites and the albums (item keys it may see)
    POST /api/photo/<id>/caption    editors: {caption}: what the family says under a photo
    POST /api/photo/<id>/date       editors: {date, approximate}: when a photo is from (YYYY, YYYY-MM
                                    or YYYY-MM-DD; empty: what the photo itself says)
    POST /api/favorites             {item, on}: mark an item (any login; theirs alone)
    POST /api/albums                editors: {title, description, items}: a new album
    POST /api/albums/<n>            editors: {add, remove}; its maker or an admin: {title,
                                    description, deleted}
    POST /api/tapes/<tape>/area     editors: {area}: this town for every video of the tape
                                    that has no place yet
    GET  /api/changes?login=&limit=&before=  editors: what they changed lately (admins:
                                    everyone, or one login), each with what to send to undo it;
                                    {changes, more, next}: next is the before= of the older page
    POST /api/changes/undo          {edits: [ids]}: take back edits to a video's details
    POST /api/reports               {text, address}: any login reports a problem
    GET  /api/reports               admins: reported problems, open ones first
    POST /api/reports/<n>           admins: {done}: a problem is dealt with (or not after all)
    POST /api/photo/<id>/faces      {face, name} name a face on a photo (name null = not them),
                                    or {box, name}: someone on it with a box drawn around them
                                    (on a video also ``at``: the time, ms, of the picture drawn on)
    GET  /api/family                the family tree: people (with a face) and families,
                                    "others": named people not in it yet, and "aside": those
                                    someone said are not family (person kind "friend")
    GET  /api/people                everyone: named people and unnamed groups of look-alike faces
    GET  /api/person?name=|id=|group=|loose=1  one person's faces on the family videos and their
                                    videos (id: the person's id in the faces database, as
                                    ``people_ids`` and the People list give it)
    (people by id)                  wherever a body names a person, the same field with ``_id``
                                    says who is meant and decides: ``name_id``, ``new_id``,
                                    ``other_id``, ``with_id``; ``people_ids`` beside ``people``
                                    (null = a typed name); an id that is nobody's: 404
    POST /api/people/assign         {ids, name}: name (or move) these faces
    POST /api/people/reject         {ids}: these faces are not that person
    POST /api/people/not-family     editors: {groups: [ids], on}: set unnamed groups aside as not
                                    family (classmates, passers-by), or bring them back
    POST /api/label-marks           editors: {kind: nobody | skip, scenes: [ids], on} or
                                    {kind: skip, clear: true}; answers {nobody, skipped}
    POST /api/people/rename         admins: {name, new, apart}: rename a person, or merge into
                                    another; apart: someone else of that name, nobody merged
    POST /api/people/new            editors: {name, born, born_approx}: a new person, whoever else has the name
    POST /api/people/info           {name, born, born_approx, died, died_approx, full_name,
                                    birth_name, other_names, nickname, sex, kind, notes}:
                                    details on a person (birth_name = maiden name)
    POST /api/people/family         editors: {name, action: parent|child|sibling|partner|change|
                                    remove|detach|couple, other, to, with, child_kind, family,
                                    kind, since, until}; change: ``other`` is the ``to`` (parent,
                                    child...) of ``name`` instead; detach: out of the tree, and
                                    (``gone``) off the site when only the tree had them
                                    (a new link: ``about`` {sex, born, born_approx, kind}: what is
                                    said of ``other`` with it, kept where nothing is known yet)
    GET  /api/questions             family questions (serve --questions) and their answers
    POST /api/questions/<id>        {answer, note, dont_know}
    GET  /api/progress              where this login stopped in everything ({item: ...})
    POST /api/progress              {item, position, duration, at?}: m<id>, e<id> or scene:<id>;
                                    `at` (when, for one saved offline) keeps the newer
    GET  /api/media                 movies and series, with this login's progress
    GET  /api/media/series/<id>     a series' episodes, and which to go on with (``next``)
    GET  /api/media/movie/<id>      a movie with its disc's extras, its chapters and ``stream``
    GET  /api/media/extras          admins: the extras of every movie, and how many have no name yet
    POST /api/media/extras          admins: {extras: [{id, title, row}]}: name extras, choose their rows
    GET  /api/uploads               admins (serve --uploads-root): what is on its way to the
                                    library, and what was added last; ``age``: how many seconds
                                    ago it was read (more than a few: the storage is busy)
    GET  /api/uploads/search?kind=movie|tv&name=   which movie or show a file's name could be
    GET  /api/uploads/poster/<kind>/<id>   the poster of one a search found
    POST /api/uploads               {kind, match, name, source, files}: start sending (or carry
                                    on: the same files answer the same upload); its files say how
                                    much is here (``have``), ``piece`` how much to send at a time
    POST /api/uploads/<id>/files/<n>?at=<bytes>    the next piece of its n-th file (0-based), as it
                                    is (X-Piece-SHA256: its sum); {have}; 409 {have}: go on there
    POST /api/uploads/<id>/finish   everything is sent
    POST /api/uploads/<id>/again    {match?}: try a stopped one again, as this movie or show
    DELETE /api/uploads/<id>        cancel it, or put a stopped or finished one away
    POST /api/add                   logins that may edit (serve --family-root): {name, size,
                                    modified, head, level, logins, not}: a photo, video or document
                                    of their own will be sent, for these people to see: {id, have,
                                    piece, sums}, or {key} when they have it here already, or
                                    {look: true}: ask again with its whole sha256. {aside: true}
                                    with a RAW: only keep it, don't show it
    POST /api/add/<id>?at=<bytes>   the next piece of it, as it is (X-Piece-SHA256); 409: {have}
    POST /api/add/<id>/finish       it is all here ({pieces, level, logins}): into the library:
                                    {key, again}. {aside: true} with a RAW: if it can't be
                                    shown, keep it all the same; {aside: true} when it is only kept
    DELETE /api/add/<id>            never mind
    POST /api/phone/check           logins that may add: a photo or video as it is, sent whole by an
                                    iPhone itself while the app is closed (``Authorization: Bearer``
                                    and the session token). A trial: it is read, summed and let go.
                                    X-Received-Bytes and X-Received-SHA256 say what arrived
    GET  /icloud                    the logins in serve --icloud-logins (as everything of it; 404 for
                                    the others): the page for signing in to iCloud, by itself
                                    (web/icloud.py)
    GET  /api/icloud                {state: off | waiting | copying | on | expired | stuck, account
                                    (in part), last, done, total, kept, aside, missing, keeper}
    POST /api/icloud/start          {apple_id, a}: {id, need: proof, challenge} | {id, need: a}. The
                                    password is never sent: static/srp.js
    POST /api/icloud/<id>           the next step, {m1, m2} | {a} | {code, phone} | {text} | {}: what
                                    is needed next, or {done, photos}; 422: Apple said no
    POST /api/icloud/cancel         never mind
    POST /api/icloud/disconnect     signed out and deleted: {told: whether Apple confirmed it}
    GET  /api/deleted               what this login deleted and can put back: {items: [{key, name,
                                    kind, at, until}]}
    GET  /media/deleted/<item>      its small picture, for whoever deleted it
    POST /api/deleted               {items: ["photo:<id>" | "doc:<id>"], do: delete | back | erase}:
                                    only what this login added; {items} as above
    GET  /api/discs                 whoever has movies_page (as everything in this group): the discs
                                    that go into the library one by one and the titles people asked
                                    for, each with its state (homevideo.site.discs)
    POST /api/discs                 admins: {title, year, kind, ...}: another disc
    PATCH, DELETE /api/discs/<n>    admins: change one, or take it off the list
    GET  /api/requests/search?kind=movie|tv&name=   which movie or show somebody means
    GET  /api/requests/poster/<kind>/<id>  the poster of one that search found
    POST /api/requests              {kind, title, year, number, note} or {disc}: ask for a title (or
                                    join who asked already); 409 when it is in the library
    POST /api/requests/<n>          {on}: ask for this one too, or not any more
    PATCH, DELETE /api/requests/<n> admins: {outcome: added | no | null, answer}, or drop it
    POST /api/requests/seen         admins: this login has seen them all
    GET  /media/disc/<n>            a disc's picture
    GET  /media/request/<n>         a requested title's poster
    GET  /media/file/<id>           a movie, episode or extra file (byte ranges)
    GET  /media/still/<id>/<n>      a picture of an extra or episode (n = 0) or of a movie's n-th chapter
    GET  /api/media/<id>/download   what a phone should fetch to keep it: the file or a phone copy,
                                    and ``options`` (original, 1080p, 720p) with their sizes
    POST /api/media/<id>/download   the same, putting a missing phone copy in line to be made
                                    (?quality=1080|720 for that one; else the 1080p one if needed)
    GET  /media/download/<id>       the phone copy, once made (byte ranges; ?quality=720 for that one)
    GET  /api/media/<id>/stream     its light versions (HLS) and the original, for a player
    GET  /media/stream/<id>/<key>/<file>  a playlist or track of them (byte ranges)
    GET  /media/art/<id>/<kind>     poster or fanart (cached)
    GET  /media/video/<id>          the scene video (byte ranges for seeking)
    GET  /media/thumb/<id>/<n>      keyframe of the scene's n-th clip (0-based)
    GET  /media/frame/<id>/<n>      the scene's n-th keyframe of all (``frames`` in the library)
    GET  /media/vframe/<id>/<ms>    a picture of the scene video at ms (faces found on the video)
    GET  /api/items                   photos and documents for the one grid, as light rows
    GET  /api/items/<id>/text/<n>     the words in a document's n-th file (typed PDFs, text)
                                      and how many pages it has: {text, pages}
    PATCH /api/items/<id>             change a document's title, date, people, notes (its
                                      owner, and admins)
    GET  /media/item/<id>/thumb|large a document's first page (or picture) as a JPEG
    GET  /media/item/<id>/page/<n>/<p>  page p (from 1) of its n-th file as a JPEG
    GET  /media/item/<id>/file/<n>    a document's n-th file (PDF or picture), as it is
    GET  /api/recipes                 the recipes this login may see, as schema.org JSON-LD (for apps)
    GET  /api/recipes/<name>          one recipe (schema.org JSON-LD, pictures as site addresses)
    GET  /media/recipe/<name>/thumb|large[/<n>]   a recipe's (n-th) picture as a JPEG
    GET  /media/recipe/<name>/file/<file>   one of a recipe's pictures, as it is
    GET  /api/photos?person=&show=&offset=&limit=   photos this login may see (serve --photos-root)
    GET  /media/photo/<id>/thumb|large|screen   a photo as a JPEG (made once, cached;
                                         screen: for a television); a video's
                                         picture with ?t=<ms> is that frame's or a 404
    GET  /media/photo/<id>/live          a Live Photo's motion as an MP4 (made once, cached)
    GET  /api/photo/<id>/clip            the version of a phone video this browser gets (?plays=mov,hevc,big:
                                         what it plays, a large screen): {state: ready | making |
                                         failed, version: original | play | play-1080, src once ready}
    GET  /media/photo/<id>/clip          the copy any browser plays (an MP4, byte ranges), once ready
    GET  /media/photo/<id>/clip/<kind>   another version: original (the video's own file, as it
                                         is) or play-1080 (the bigger copy, where one is kept)
    GET  /api/photo/<id>            the photo's info panel: date/time, camera, settings, file,
                                    people with face boxes; GPS + nearest town for admins
    GET  /api/visibility            admins: every rule on who may see what, the logins, and
                                    whether the others see shared photos at all (photos_family)
    POST /api/visibility            whoever each item belongs to; admins for what is
                                    nobody's: {items: ["scene:<id>" | "photo:<id>" | "media:<id>" | "doc:<id>" | "recipe:<name>"],
                                    level: private | logins | family | null, logins}: all of
                                    them or none; {rules, undo}. {undo}: take that change back
    POST /api/person-visibility     admins: {name, level: private | logins | null, logins}: who may
                                    see this person at all (null = everyone again); the rule
                                    is kept as ``person:<faces.db person id>``
    POST /api/photo-people          admins: {name, on}: suggest this person's confirmed photos
    POST /api/photo-settings        admins: {family: bool}: photos on for the other logins
    POST /api/photo-follow          admins: {login, name, dry}: share the photos with this person's
                                    confirmed face with this login, today's and every new
                                    one (name null: no longer); {sharing, rules} of what
                                    changed, or with dry only {photos}: how many would be shared
    POST /api/photo-class           admins: {ids: [media id], highlight: true | false | null}: show in
                                    or keep out of Highlights (null = the classifier's say)
    POST /api/site                  admins: {title, short}: the site's name (and the
                                    home-screen name); blank puts the default back.
                                    {movies_for_all: bool}: Movies and TV shows on the page for every login
                                    that may watch them (off: admins only)

Who may see what (homevideo.site.access): every list, count, cover and file is
as the signed-in login may see it; an item it may not see answers 404. A login that has
movies and TV shows only is answered at the few addresses listed in ``web/moviesonly.py``:
any other one, a new one too, is a 404 for it.

Changes (POST/PATCH/DELETE) must carry ``X-Requested-With: fetch``, which a
form on another site cannot send, and the session cookie is SameSite=Lax.

One part of the request handler (homevideo.site.web): ``self`` is the handler,
``self.app`` the App.
"""

from __future__ import annotations

from urllib.parse import parse_qs, unquote, urlsplit

from ..store import SESSION_DAYS
from ..version import code_commit, static_version
from .common import RUNNING_COMMIT, STARTED, STATIC, me


class Routes:
    """Which method answers which address."""

    def route_get(self, parts: list[str]):
        if not parts or parts == ["index.html"]:
            return self.static("index.html")
        if parts[0] == "static" and len(parts) == 2:
            return self.static(parts[1])
        if parts[0] == "static" and len(parts) == 4 and parts[1] == "v":
            return self.static(parts[3], script=parts[2])
        if parts == ["api", "version"]:
            return self.send_json({"running": RUNNING_COMMIT, "checkout": code_commit(),
                                   "static": static_version(STATIC),
                                   "started": int(STARTED)})
        if parts == ["api", "me"]:
            user = self.user()
            # The browser's cookie gets its 90 days back too, as the session did.
            cookie = self.cookie(self.token(), SESSION_DAYS * 86400) if user else None
            return self.send_json({"user": user and me(user)}, cookie=cookie, headers=self.sweep(user))
        if len(parts) == 3 and parts[:2] == ["api", "invite"]:
            return self.invite_info(parts[2])
        user = self.user()
        if user is None:
            return self.error(401, "sign in first")
        if user["movies_only"] and not self.theirs(self.command, parts):
            return self.not_theirs()
        if parts == ["icloud"]:
            return self.icloud_page(user)
        if parts == ["api", "icloud"]:
            return self.icloud_get(user)
        if parts == ["api", "library"]:
            return self.send_kept(self.app.library_payload()
                                  | self.app.movies_flags(user), user)
        if parts == ["api", "changes"]:
            if not user["can_edit"]:
                return self.error(403, "this login cannot edit")
            q = parse_qs(urlsplit(self.path).query)
            try:
                limit = int((q.get("limit") or ["60"])[0])
                before = self.app.changes_cursor(q["before"][0]) if q.get("before") else None
            except ValueError:
                return self.error(400, "limit is a number, and before is the next of the page above")
            return self.send_json(self.app.changes(user, (q.get("login") or [None])[0], limit, before))
        if parts == ["api", "reports"]:
            if not user.get("is_admin"):
                return self.error(403, "only an admin sees reported problems")
            return self.send_json({"reports": self.app.reports_out(), "open": self.app.store.open_reports()})
        if parts == ["api", "edits"]:
            return self.send_json({sid: self.app.edits_out(e)
                                   for sid, e in self.app.store.current_edits().items()
                                   if self.app.scene_visible(sid)})
        if parts == ["api", "items"]:
            return self.send_kept(self.app.items_payload(), user)
        if len(parts) == 5 and parts[:2] == ["api", "items"] and parts[2].isdigit() \
                and parts[3] == "text" and parts[4].isdigit():
            item = self.app.item_for(int(parts[2]))
            words = self.app.items.text(item, int(parts[4])) if item else None
            if words is None:
                return self.error(404, "not found")
            return self.send_json({"text": words, "pages": self.app.items.pages(item, int(parts[4]))})
        if len(parts) == 4 and parts[:2] == ["api", "photo"] and parts[2].isdigit() \
                and parts[3] == "clip":
            # Which version this browser gets (?plays=mov,hevc,big: what it says
            # of itself). Asking for the copy starts it being made; the page asks
            # again until it is ready.
            plays = parse_qs(urlsplit(self.path).query).get("plays", [""])[0]
            found = self.app.photo_clip(int(parts[2]), {w for w in plays.split(",") if w})
            return self.send_json(found) if found else self.error(404, "not found")
        if len(parts) == 3 and parts[:2] == ["api", "photo"] and parts[2].isdigit():
            info = self.app.photo_info(int(parts[2]))
            return self.send_json(info) if info else self.error(404, "not found")
        if parts == ["api", "recipes"]:
            base = self.base_url()  # apps need whole addresses
            return self.send_json({"recipes": [
                self.app.recipe_out(self.app.recipes.full(r["id"], base))
                for r in self.app.visible_recipes()]})
        if len(parts) == 3 and parts[:2] == ["api", "recipes"]:
            if not self.app.recipe_for(parts[2]):
                return self.error(404, "no such recipe")
            out = self.app.recipe_out(self.app.recipes.full(parts[2]))
            return self.send_json({**out, **self.app.who_sees(f"recipe:{parts[2]}")})
        if parts[:2] == ["media", "recipe"] and len(parts) in (4, 5) \
                and parts[3] in ("thumb", "large") \
                and (len(parts) == 4 or (parts[4].isdigit() and len(parts[4]) < 4)):
            n = int(parts[4]) if len(parts) == 5 else 0
            path = self.app.recipe_for(parts[2]) and self.app.recipes.picture(parts[2], parts[3], n)
            if not path:
                return self.error(404, "no picture")
            try:
                body = path.read_bytes()
            except OSError:
                return self.error(404, "no picture")
            return self.send_bytes(body, "image/jpeg", "private, max-age=3600")
        if len(parts) == 5 and parts[:2] == ["media", "recipe"] and parts[3] == "file":
            found = self.app.recipe_for(parts[2]) and self.app.recipes.file(parts[2], parts[4])
            if not found:
                return self.error(404, "not found")
            return self.send_file(found[0], found[1], found[0].name)
        if parts == ["api", "photos"]:
            q = parse_qs(urlsplit(self.path).query)
            try:
                offset = max(0, int(q.get("offset", ["0"])[0]))
                limit = min(500, max(1, int(q.get("limit", ["200"])[0])))
            except ValueError:
                return self.error(400, "bad number")
            show = q.get("show", ["all"])[0]
            if show not in ("all", "review", "shared", "private"):
                return self.error(400, "show must be all, review, shared or private")
            return self.send_json(self.app.photos_payload(q.get("person", [None])[0], show,
                                                          offset, limit))
        if len(parts) == 4 and parts[:2] == ["media", "item"] and parts[2].isdigit() \
                and parts[3] in ("thumb", "large") or len(parts) == 6 \
                and parts[:2] == ["media", "item"] and parts[3] == "page" \
                and all(p.isascii() and p.isdigit() and len(p) < 7 for p in (parts[2], *parts[4:])):
            item = self.app.item_for(int(parts[2]))
            path = item and (self.app.items.picture(item, parts[3]) if len(parts) == 4
                             else self.app.items.page(item, int(parts[4]), int(parts[5])))
            if not path:
                return self.error(404, "no picture")
            try:
                body = path.read_bytes()
            except OSError:
                return self.error(404, "no picture")
            return self.send_bytes(body, "image/jpeg", "private, max-age=86400")
        if len(parts) == 5 and parts[:2] == ["media", "item"] and parts[2].isdigit() \
                and parts[3] == "file" and parts[4].isdigit():
            item = self.app.item_for(int(parts[2]))
            found = item and self.app.items.file(item, int(parts[4]))
            if not found:
                return self.error(404, "not found")
            return self.send_file(found[0], found[1], found[0].name)
        if parts[:2] == ["media", "photo"] and parts[3:] == ["live"] and parts[2].isdigit():
            # Only through its photo: the photo's rule decides who sees the motion.
            photo = self.app.photo_for(int(parts[2]))
            path = photo and self.app.photos.live_clip(photo)
            if not path:
                return self.error(404, "not found")
            return self.send_file(path, "video/mp4")
        if parts[:2] == ["media", "photo"] and parts[3:4] == ["clip"] and len(parts) <= 5 \
                and parts[2].isdigit():
            found = self.app.photo_clip_file(int(parts[2]), parts[4] if parts[4:] else "play")
            if not found:
                return self.error(404, "not found")
            return self.send_file(found[0], found[1])
        if len(parts) == 4 and parts[:2] == ["media", "photo"] and parts[2].isdigit():
            photo = self.app.photo_for(int(parts[2]))
            # (?t=<ms>: the frame of a video the page takes the picture to be of. It
            # gets that frame or nothing, so a box is never drawn on another one.)
            t = parse_qs(urlsplit(self.path).query).get("t", [""])[0]
            path = photo and self.app.photos.picture(photo, parts[3],
                                                     int(t) if t.isdigit() and len(t) < 10 else None)
            if not path:
                return self.error(404, "not found")
            etag = None
            if photo.get("clip"):
                # A video's picture is the frame its faces sit on, which can move
                # when a face is found elsewhere: the browser asks each time and
                # gets a 304 while it is the same picture.
                etag = f'"{path.stem}"'
                if etag in (self.headers.get("If-None-Match") or ""):
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.send_header("Cache-Control", "private, no-cache")
                    self.end_headers()
                    return None
            try:
                body = path.read_bytes()
            except OSError:
                return self.error(404, "not found")
            kind = "image/webp" if path.suffix == ".webp" else "image/jpeg"
            return self.send_bytes(body, kind, "private, no-cache" if etag else "private, max-age=86400",
                                   etag)
        if parts == ["api", "visibility"]:
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            # (A person this admin is left out of: not their rule either. Nor is the
            # one on something that belongs to somebody else.)
            acc = self.app.access()
            gone = {f"person:{pid}" for pid in acc.hidden_persons()} if acc else set()
            return self.send_json({"rules": {item: rule for item, rule
                                             in self.app.store.visibility().items()
                                             if item not in gone and (acc is None or acc.may_share(item))}}
                                  | self.app.sharing())
        if parts == ["api", "questions"]:
            questions = self.app.questions()
            return self.send_json({"questions": questions,
                                   "answers": self.app.visible_answers(questions)})
        if len(parts) == 3 and parts[:2] == ["api", "tape"]:
            tape = self.app.tape_payload(parts[2])
            return self.send_json(tape) if tape else self.error(404, "no such tape")
        if parts == ["api", "map"]:
            return self.send_json(self.app.map_payload())
        if len(parts) == 5 and parts[:2] == ["map", "tile"]:
            return self.map_tile(parts[2:])
        if parts == ["api", "places"]:
            q = parse_qs(urlsplit(self.path).query).get("q", [""])[0]
            return self.send_json({"places": self.app.place_suggestions(q)})
        if parts == ["api", "admin", "status"]:
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            return self.send_json(self.app.server_status())
        if parts == ["api", "admin", "understanding"]:
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            return self.send_json(self.app.understood())
        if parts == ["api", "admin", "users"]:
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            return self.send_json({"users": self.app.logins()})
        if len(parts) == 4 and parts[:2] == ["api", "scenes"] and parts[3] == "faces":
            scene = self.app.visible_scene(parts[2])
            if scene is None:
                return self.error(404, "no such scene")
            if self.app.faces is None:
                return self.send_json({"stills": [[] for _ in scene["frames"]],
                                       "video": [], "people": [], "off": True})
            return self.send_json(self.app.scene_faces(scene))
        if parts == ["api", "people"]:
            return self.send_kept(self.app.people_with_aliases(), user)
        if parts == ["api", "family"]:
            return self.send_json(self.app.family_tree())
        if parts == ["api", "person", "pictures"]:
            name = parse_qs(urlsplit(self.path).query).get("name", [""])[0]
            pics = self.app.person_pictures(name) if name and self.app.faces is not None else None
            if pics is None:
                return self.error(404, "no such person")
            return self.send_json(pics)
        if parts == ["api", "person"]:
            q = parse_qs(urlsplit(self.path).query)
            try:
                offset = max(0, int(q.get("offset", ["0"])[0]))
                limit = min(500, max(1, int(q.get("limit", ["300"])[0])))
                group = int(q["group"][0]) if "group" in q else None
                pid = int(q["id"][0]) if "id" in q else None
            except ValueError:
                return self.error(400, "bad number")
            if self.app.faces is None and (group is not None or "loose" in q or pid is not None):
                return self.error(404, "faces are not set up on this site")
            name = q["name"][0] if "name" in q else None
            if pid is not None:  # the person by id: whatever they are called now
                name = self.app.person_named(pid)
                if name is None:
                    return self.error(404, "no such person")
            detail = self.app.person_detail(name=name,
                                            group=group, loose="loose" in q, offset=offset,
                                            limit=limit)
            if detail is None:
                return self.error(404, "no such person")
            return self.send_json(detail)
        if len(parts) == 4 and parts[:2] == ["api", "scenes"] and parts[3] == "history":
            if not self.app.visible_scene(parts[2]):
                return self.error(404, "no such scene")
            return self.send_json(self.app.history_out(parts[2]))
        if parts == ["api", "progress"]:
            return self.send_json({"progress": self.app.visible_progress(user)})
        if parts == ["api", "search"]:
            q = parse_qs(urlsplit(self.path).query).get("q", [])
            return self.send_json(self.app.deep_search([w[:100] for w in q[:20]]))
        if parts == ["api", "moments"]:
            asked = parse_qs(urlsplit(self.path).query)
            return self.send_json(self.app.search_moments(
                [w[:100] for w in asked.get("q", [])[:20]], [w[:200] for w in asked.get("with", [])[:20]],
                literal=asked.get("literal") == ["1"], look=asked.get("look", [""])[0][:200]))
        if parts == ["api", "collections"]:
            return self.send_kept(self.app.collections(user), user)
        if parts[:2] == ["api", "uploads"]:
            return self.uploads_get(parts[2:], user)
        if parts == ["api", "deleted"] or parts[:2] == ["media", "deleted"]:
            return self.deleted_get(parts, user)
        if parts[:2] in (["api", "discs"], ["api", "requests"], ["media", "disc"], ["media", "request"]):
            return self.discs_get(parts, user)
        if parts[:2] == ["api", "media"] or parts[:2] in (["media", "file"], ["media", "art"],
                                                          ["media", "download"], ["media", "still"],
                                                          ["media", "stream"]):
            if not self.app.can_watch_media(user):
                return self.error(404, "not found")
            if parts == ["api", "media"]:
                return self.send_json(self.app.media_payload(user))
            if len(parts) == 4 and parts[2] == "series":
                data = self.app.series_payload(user, parts[3])
                return self.send_json(data) if data else self.error(404, "no such series")
            if len(parts) == 4 and parts[2] == "movie":
                data = self.app.movie_payload(user, parts[3])
                return self.send_json(data) if data else self.error(404, "no such movie")
            if parts == ["api", "media", "extras"]:
                if not user["is_admin"]:
                    return self.error(403, "only an admin can name extras")
                return self.send_json(self.app.extras_payload())
            if len(parts) == 4 and parts[1] == "still" and parts[3].isascii() and parts[3].isdigit():
                path = self.app.still(parts[2], int(parts[3][:6]))
                if not path:
                    return self.error(404, "no picture")
                return self.send_bytes(path.read_bytes(), "image/jpeg", "private, max-age=86400")
            if len(parts) == 4 and parts[1] == "media" and parts[3] == "download":
                data = self.app.download_state(parts[2])
                return self.send_json(data) if data else self.error(404, "not found")
            if len(parts) == 4 and parts[1] == "media" and parts[3] == "stream":
                data = self.app.stream_state(parts[2])
                return self.send_json(data) if data else self.error(404, "not found")
            if len(parts) == 5 and parts[1] == "stream":
                found = self.app.stream_file(parts[2], parts[3], parts[4])
                return self.send_file(*found) if found else self.error(404, "not found")
            if len(parts) == 3 and parts[1] == "download":
                quality = parse_qs(urlsplit(self.path).query).get("quality", ["1080"])[0]
                path = self.app.download_file(parts[2], quality)
                return self.send_file(path) if path else self.error(404, "no copy yet")
            if len(parts) == 3 and parts[1] == "file":
                item = self.app.media.item(parts[2])
                if not item or "file" not in item or not self.app.media_visible(parts[2]):
                    return self.error(404, "not found")
                return self.send_file(item["file"]["_path"])
            if len(parts) == 4 and parts[1] == "art":
                if not self.app.media_visible(parts[2]):
                    return self.error(404, "no picture")
                data = self.app.media.art(parts[2], parts[3])
                if data is None:
                    return self.error(404, "no picture")
                return self.send_bytes(data, "image/jpeg", "private, max-age=86400")
            return self.error(404, "not found")
        if len(parts) == 3 and parts[:2] == ["media", "video"]:
            return self.video(parts[2])
        if len(parts) == 4 and parts[:2] == ["media", "thumb"]:
            return self.thumb(parts[2], parts[3])
        if len(parts) == 4 and parts[:2] == ["media", "frame"]:
            return self.thumb(parts[2], parts[3], "_frames")
        if len(parts) == 4 and parts[:2] == ["media", "vframe"] and parts[3].isdigit():
            if not self.app.scene_visible(parts[2]):
                return self.error(404, "no picture")
            # The same scene and time can show other footage once the video
            # is rebuilt (a clip moved), so the browser asks again each time
            # and gets a 304 while the file is unchanged.
            tag = self.app.video_tag(parts[2])
            etag = f'"{tag}-{parts[3]}"' if tag else None
            if etag and etag in (self.headers.get("If-None-Match") or ""):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "private, no-cache")
                self.end_headers()
                return None
            data = self.app.video_frame(parts[2], int(parts[3]), tag)
            if data is None:
                return self.error(404, "no picture")
            return self.send_bytes(data, "image/jpeg", "private, no-cache", etag)
        return self.error(404, "not found")

    def mutate(self, method: str):
        self.app.set_viewer(None)
        parts = self.path_parts()
        if self.headers.get("X-Requested-With") != "fetch":
            return self.error(403, "missing X-Requested-With header")
        if method == "POST" and parts == ["api", "login"]:
            return self.login()
        if method == "POST" and parts == ["api", "logout"]:
            token = self.token()
            if token:
                self.app.store.end_session(token)
            # (With it goes what the browser kept: the lists of `send_kept`, and the pictures.)
            return self.send_json({"ok": True}, cookie=self.cookie("", 0),
                                  headers={"Clear-Site-Data": '"cache"'})
        if method == "POST" and len(parts) == 3 and parts[:2] == ["api", "invite"]:
            return self.redeem(parts[2])
        user = self.user()
        if user is None:
            return self.error(401, "sign in first")
        if user["movies_only"] and not self.theirs(self.command, parts):
            return self.not_theirs()
        if method == "PATCH" and len(parts) == 3 and parts[:2] == ["api", "items"]:
            whose = self.app.access().owners.get(f"doc:{parts[2]}")
            if not user["is_admin"] and whose != user["username"]:
                return self.error(403, "only an admin can do that")
            item = self.app.item_for(int(parts[2])) if parts[2].isdigit() else None
            if item is None:
                return self.error(404, "no such item")
            data = self.read_json()
            if data is None:
                return None
            if isinstance(data.get("people"), list) and all(
                    isinstance(p, str) for p in data["people"]):
                # (An admin can be left out of a person too.)
                data["people"] = self.app.keep_hidden(item["people"], data["people"])
            if data.get("scan_of") is not None and not (
                    user["is_admin"] and type(data["scan_of"]) is int and self.app.item_for(data["scan_of"])):
                return self.error(400, "scan_of must be the id of another document")
            try:
                self.app.set_item(item["id"], data, user["username"])
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json({"item": self.app.item_row(self.app.item_for(item["id"]))})
        if method == "PATCH" and len(parts) == 3 and parts[:2] == ["api", "scenes"]:
            return self.edit(parts[2], user)
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "scenes"]
            and parts[3] == "comments"):
            return self.comment(parts[2], user)
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "scenes"]
            and parts[3] == "move-clip"):
            return self.move_clip(parts[2], user)
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "scenes"]
            and parts[3] == "recut"):
            return self.recut(parts[2], user)
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "recuts"]
            and parts[3] == "undo"):
            return self.undo_recut(parts[2], user)
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "clip-moves"]
            and parts[3] == "undo"):
            if not parts[2].isdigit():
                return self.error(404, "not found")
            # A move the daily job already made can't be undone here (409
            # below), and one about a video this login may not see isn't there.
            waiting = self.app.clip_moves()
            hidden = ({m["id"] for m in waiting}
                      - {m["id"] for m in self.app.visible_clip_moves(waiting)})
            if int(parts[2]) in hidden:
                return self.error(404, "no such move")
            try:
                self.app.store.undo_clip_move(int(parts[2]), user["username"],
                                              bool(user["is_admin"]))
            except KeyError:
                return self.error(404, "no such move")
            except PermissionError as exc:
                return self.error(403, str(exc))
            except ValueError as exc:
                return self.error(409, str(exc))
            return self.send_json({"clip_moves": self.app.visible_clip_moves()})
        if method == "POST" and parts == ["api", "progress"]:
            data = self.read_json()
            if data is None:
                return
            if not self.app.item_visible(str(data.get("item") or "")):
                return self.error(404, "not found")
            try:
                kept = self.app.store.set_progress(user["username"], str(data.get("item") or ""),
                                                   data.get("position") or 0,
                                                   data.get("duration") or 0, data.get("at"))
            except (ValueError, TypeError) as exc:
                return self.error(400, str(exc))
            return self.send_json({"ok": True, "kept": kept})
        if parts[:2] == ["api", "uploads"]:
            return self.uploads_change(method, parts[2:], user)
        if method == "POST" and parts == ["api", "deleted"]:
            return self.deleted_change(user)
        if parts[:2] == ["api", "add"]:
            return self.add_change(method, parts[2:], user)
        if method == "POST" and parts == ["api", "phone", "check"]:
            return self.phone_check(user)
        if parts[:2] == ["api", "icloud"]:
            return self.icloud_change(method, parts[2:], user)
        if parts[:2] in (["api", "discs"], ["api", "requests"]):
            return self.discs_change(method, parts, user)
        if method == "POST" and parts == ["api", "media", "extras"]:
            if not self.app.can_watch_media(user):
                return self.error(404, "not found")
            if not user["is_admin"]:
                return self.error(403, "only an admin can name extras")
            data = self.read_json()
            if data is None:
                return
            try:
                self.app.name_extras(data.get("extras"), user["username"])
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json(self.app.extras_payload())
        if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "media"] \
                and parts[3] == "download":
            quality = parse_qs(urlsplit(self.path).query).get("quality", [None])[0]
            try:
                data = self.app.download_state(parts[2], start=True, quality=quality) \
                    if self.app.can_watch_media(user) else None
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json(data) if data else self.error(404, "not found")
        if method == "POST" and parts == ["api", "favorites"]:
            data = self.read_json()
            if data is None:
                return
            key = str(data.get("item") or "")
            if not self.app.key_visible(key):
                return self.error(404, "not found")
            self.app.store.set_favorite(user["username"], key, bool(data.get("on")))
            return self.send_json({"item": key, "on": bool(data.get("on"))})
        if method == "POST" and parts[:2] == ["api", "albums"] and len(parts) in (2, 3):
            return self.album_edit(parts[2] if len(parts) == 3 else None, user)
        if method == "POST" and len(parts) == 4 and parts[:2] == ["api", "tapes"] \
                and parts[3] == "area":
            if not user["can_edit"]:
                return self.error(403, "this login cannot edit")
            data = self.read_json()
            if data is None:
                return
            try:
                scenes = self.app.tape_area(unquote(parts[2]), data.get("area"), user["username"])
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json({"scenes": scenes})
        if method == "POST" and parts == ["api", "reports"]:
            data = self.read_json()
            if data is None:
                return
            try:
                rid = self.app.store.add_report(user["username"], data.get("text"),
                                                data.get("address"), self.headers.get("User-Agent"))
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json({"id": rid})
        if (method == "POST" and len(parts) == 3 and parts[:2] == ["api", "reports"]
            and parts[2].isdigit()):
            if not user.get("is_admin"):
                return self.error(403, "only an admin sees reported problems")
            data = self.read_json()
            if data is None:
                return
            if not self.app.store.set_report_done(int(parts[2]), bool(data.get("done")), user["username"]):
                return self.error(404, "no such report")
            return self.send_json({"open": self.app.store.open_reports()})
        if method == "POST" and parts == ["api", "changes", "undo"]:
            if not user["can_edit"]:
                return self.error(403, "this login cannot edit")
            data = self.read_json()
            if data is None:
                return
            ids = data.get("edits")
            if not isinstance(ids, list) or not all(isinstance(i, int) for i in ids):
                return self.error(400, "edits is a list of edit ids")
            # (An edit this login may not be told of is no edit, as an unknown id.)
            if self.app.edits_out_of_reach(ids):
                return self.error(409, "nothing to undo")
            marks = self.app.store.taken_marks(ids, self.app.people_index()["now"])
            try:
                sids = self.app.store.undo_edits(ids, user["username"], bool(user.get("is_admin")))
            except PermissionError as exc:
                return self.error(403, str(exc))
            except ValueError as exc:
                return self.error(409, str(exc))
            for sid in sids:
                self.app.mark_again(sid, marks.get(sid, set()))
            comments = self.app.store.comments()
            scenes = []
            for sid in sids:
                scene = self.app.visible_scene(sid)
                if scene is not None:
                    shown = self.app.shown_out(scene)
                    shown["comments"] = comments.get(sid, [])
                    scenes.append(shown)
            return self.send_json({"scenes": scenes})
        if method == "POST" and parts == ["api", "label-marks"]:
            if not user["can_edit"]:
                return self.error(403, "this login cannot edit")
            data = self.read_json()
            if data is None:
                return
            try:
                return self.send_json(self.app.mark_label(data, user["username"]))
            except ValueError as exc:
                return self.error(400, str(exc))
        if method == "POST" and parts == ["api", "password"]:
            return self.change_password(user)
        if method == "POST" and parts == ["api", "me"]:
            return self.say_who(user)
        if method == "POST" and len(parts) == 3 and parts[:2] == ["api", "questions"]:
            return self.answer(parts[2], user)
        if method == "POST" and len(parts) == 3 and parts[:2] == ["api", "people"]:
            return self.people_edit(parts[2], user)
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "photo"]
            and parts[2].isdigit() and parts[3] == "caption"):
            # What the family writes under a photo (anyone who may edit; a photo
            # the login may not see is not there).
            if not user["can_edit"]:
                return self.error(403, "this login cannot edit")
            data = self.read_json()
            if data is None:
                return
            if self.app.photo_for(int(parts[2])) is None:
                return self.error(404, "not found")
            try:
                caption = self.app.store.set_photo_caption(int(parts[2]), data.get("caption"),
                                                           user["username"])
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json({"id": int(parts[2]), "caption": caption})
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "photo"]
            and parts[2].isdigit() and parts[3] == "date"):
            # When it is from, for a photo that doesn't know it: like its caption.
            if not user["can_edit"]:
                return self.error(403, "this login cannot edit")
            data = self.read_json()
            if data is None:
                return
            photo = self.app.photo_for(int(parts[2]))
            if photo is None:
                return self.error(404, "not found")
            try:
                self.app.store.set_photo_date(photo["id"], data.get("date"), bool(data.get("approximate")),
                                              user["username"])
            except ValueError as exc:
                return self.error(400, str(exc))
            return self.send_json({"id": photo["id"], "approximate": False, **self.app.photo_when(photo),
                                   "said": photo["id"] in self.app.store.photo_dates()})
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["api", "photo"]
            and parts[2].isdigit() and parts[3] == "faces"):
            if not user["can_edit"]:
                return self.error(403, "this login cannot edit")
            data = self.read_json()
            if data is None:
                return
            try:
                return self.send_json(self.app.tag_photo(int(parts[2]), data, user["username"]))
            except LookupError as exc:
                return self.error(404, str(exc))
            except ValueError as exc:
                return self.error(400, str(exc))
        if method == "POST" and (parts[:2] == ["api", "faces"] or (
                len(parts) == 4 and parts[:2] == ["api", "scenes"] and parts[3] == "faces")):
            return self.face_edit(parts, user)
        if parts[:3] == ["api", "admin", "users"]:
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            return self.admin(method, parts[3:], user)
        if method == "POST" and parts == ["api", "site"]:
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            return self.site_names()
        if method == "POST" and parts == ["api", "photo-class"]:
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            return self.photo_class_edit(user)
        if method == "POST" and parts == ["api", "visibility"]:
            if not user["is_admin"] and not self.app.owns_any():
                return self.error(403, "only an admin can do that")
            return self.visibility_edit(parts[1], user)
        if method == "POST" and parts in (["api", "photo-people"],
                                          ["api", "person-visibility"],
                                          ["api", "photo-settings"],
                                          ["api", "photo-follow"]):
            if not user["is_admin"]:
                return self.error(403, "only an admin can do that")
            return self.visibility_edit(parts[1], user)
        if method == "DELETE" and len(parts) == 3 and parts[:2] == ["api", "comments"]:
            if not parts[2].isdigit():
                return self.error(404, "not found")
            ok = self.app.store.delete_comment(int(parts[2]), user["username"])
            return self.send_json({"ok": ok}, 200 if ok else 404)
        return self.error(404, "not found")
