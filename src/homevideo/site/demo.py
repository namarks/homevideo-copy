"""A made-up family library to try the site on, with no real footage.

    python -m homevideo.site demo DIR [--port 8811]

builds (once) under DIR three "tapes" of short test-pattern videos with stills,
people, faces, a small family tree, a few photos, documents, recipes and family
questions, then serves the site on it. Everything is invented and made the same
way every time (``SEED``), so a screenshot or a browser test means the same
thing on any machine. It needs ffmpeg (one tiny video, copied by hard link) and
Pillow (already a dependency of the pipeline) for the pictures.

The logins are ``LOGINS``: an admin, an editor and a view-only login, all with
the password ``PASSWORD``. This is test data for a site on your own machine;
``serve`` never reads this module.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import subprocess
import time
from pathlib import Path

SEED = 7
PASSWORD = "family-demo"
# (login, name shown, may edit, admin)
LOGINS = [("ben", "Ben", True, True), ("walt", "Walt", True, False),
          ("guest", "Guest", False, False)]
TAPES = ["02", "13", "15"]
TITLES = ["Birthday cake in the kitchen", "Kids playing in the backyard",
          "Christmas morning presents", "Beach day with buckets", "School concert on stage",
          "Soccer game on grass", "Dinner at Grandma's", "Baby's first steps",
          "Zoo visit with strollers", "Boat outing on the lake", "Halloween costumes",
          "Graduation ceremony", "Views along a quiet street", "Piano recital at home",
          "Camping by the river"]
PEOPLE = ["Ben Example", "Greta Example", "Sam Example", "Gilbert Elder", "Imogen Elder",
          "Clara Baker"]
NOT_PLACED = ["Pat Neighbor", "Lou Coach"]
AREAS = ["Pasadena, California", "Carmel, California", "Flagstaff, Arizona"]
TRIP_AREA, TRIP_PHOTOS = "Sample Cove, Maine", 16
# (who, action, other): the tree, as the site's own family calls would make it.
TREE = [("Ben Example", "parent", "Greta Example"), ("Ben Example", "parent", "Sam Example"),
        ("Ben Example", "sibling", "Ivy Example"), ("Ben Example", "partner", "Rosa Finch"),
        ("Greta Example", "parent", "Gilbert Elder"), ("Greta Example", "parent", "Imogen Elder"),
        ("Greta Example", "sibling", "Rex Elder"), ("Sam Example", "parent", "Edna Example"),
        ("Edna Example", "parent", "Hugo Lake"), ("Sam Example", "sibling", "Nell Example"),
        ("Nell Example", "child", "Meg Stone"), ("Nell Example", "child", "Kit Stone"),
        ("Nell Example", "child", "Fay Stone")]
BORN = {"Ben Example": "1988", "Greta Example": "1960", "Sam Example": "1960",
        "Gilbert Elder": "1932", "Imogen Elder": "1935-05-05"}
RECIPES = ["""Imogen's Plum Cake
From: Imogen Elder
Serves: 8
Bake: 50 min

Ingredients:
- 2 cups flour
- 1 cup sugar
- 3 plums, sliced
- 2 eggs

Steps:
1. Heat the oven to 350F.
2. Mix everything but the plums, then fold them in.
3. Bake until a knife comes out clean.

Notes:
Best on the second day.
""", """Camping Chili
From: Sam Example
Serves: 6

Ingredients:
- 1 lb ground beef
- 2 cans beans
- 1 can tomatoes
- chili powder

Steps:
1. Brown the beef in the big pot.
2. Add the rest and simmer for an hour.
"""]
QUESTIONS = [
    {"id": "demo-birthday", "ask": "Whose birthday is this?", "answer": "text",
     "anchor": "02:1", "also": ["02:2"], "current_guess": ""},
    {"id": "demo-beach-year", "ask": "What year was this beach trip?", "answer": "year",
     "anchor": "13:1", "also": [], "current_guess": "1994"},
]


class DemoError(RuntimeError):
    pass


def _picture(path: Path, rng: random.Random, label: str, size=(640, 480)) -> None:
    from PIL import Image, ImageDraw
    w, h = size
    im = Image.new("RGB", size, tuple(int(127 + 100 * rng.uniform(-1, 1)) for _ in range(3)))
    draw = ImageDraw.Draw(im)
    for _ in range(6):
        x, y = rng.randint(0, w - 80), rng.randint(0, h - 80)
        draw.ellipse([x, y, x + rng.randint(40, 160), y + rng.randint(40, 160)],
                     fill=tuple(rng.randint(30, 230) for _ in range(3)))
    draw.text((20, h - 40), label, fill=(255, 255, 255))
    path.parent.mkdir(parents=True, exist_ok=True)
    im.save(path, quality=80)


# A letter in another language, as somebody typed it out: what the reading page shows
# beside its two pages (the headings: static/js/reading.js).
LETTER = """Summary
A short letter from a pen friend, with news of a boat and a question about chess.

English translation
[page 1]
Dear Gilbert!
Your parcel came on Friday. The boat is painted now, half red and half green, because the
red ran out.
Do you still play chess? Uncle Tullio wants to know whether you would lose to him by post.
[page 2]
On Monday the school goes up the lighthouse.
I will count the steps and write to you how many there were.
Your friend
Bruna

Italian transcription
[page 1]
Caro Gilbert!
Il tuo pacco è arrivato venerdì. La barca adesso è dipinta, metà rossa e metà verde, perché
il rosso è finito.
Giochi ancora a scacchi? Lo zio Tullio vuole sapere se perderesti contro di lui per posta.
[page 2]
Lunedì la scuola sale sul faro.
Conterò gli scalini e ti scriverò quanti erano.
La tua amica
Bruna

Translator's notes
• The lighthouse: by the harbor.
• A drawing of the boat is left out here.
"""


def _letter(folder: Path, rng: random.Random, store) -> None:
    """Two pages of (made-up) handwriting and the typed words, as one document."""
    from PIL import Image, ImageDraw
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for page in (1, 2):
        im = Image.new("RGB", (850, 1100), (250, 247, 240))
        draw = ImageDraw.Draw(im)
        for y in range(110, 980 if page == 1 else 640, 44):
            x = 90
            while x < 740:  # (a word: a run of loops)
                word = rng.randint(3, 9)
                draw.line([(x + i * 7, y + rng.randint(-11, 11)) for i in range(word * 2)], fill=(40, 44, 70), width=2)
                x += word * 14 + 16
        path = folder / f"Letter from Bruna, page {page}.jpg"
        im.save(path, quality=80)
        files.append({"path": str(path), "mime": "image/jpeg", "bytes": path.stat().st_size})
    words = folder / "Letter from Bruna - transcription and translation.txt"
    words.write_text(LETTER, encoding="utf-8")
    files.append({"path": str(words), "mime": "text/plain", "bytes": words.stat().st_size})
    item = store.add_item("document", "Letter from Bruna", files, "ben", date="1951-09-05",
                          source="Demo papers", people=["Gilbert Elder"])
    store.update_item(item, {"place": "Harbor Town", "notes": "From: Bruna, a pen friend\nTo: Gilbert\n"
                             "Language: Italian, handwritten\nPeople mentioned: Tullio (an uncle)\n\n"
                             "Summary: News of a painted boat, a question about chess and a trip "
                             "up the lighthouse."}, "ben")


def _articles(folder: Path, rng: random.Random, store) -> None:
    """Made-up stories from a town's paper: a series of three (one of them by a
    colleague, one with a warning), one with the page it was on, and sixty more."""
    from .articles import import_articles
    folder.mkdir(parents=True, exist_ok=True)
    writer, paper, series = PEOPLE[5], "The Harbor Gazette", "Bees by the Harbor"
    body = ("The hives stand behind the old net shed, and nobody sits near the door.\n\n"
            "“You have to move slowly,” said a skipper who had walked over "
            "with a jar in each hand. “Bees do not like a hurry.”\n\n"
            "The first honey came in June: there was enough for bread, and there was no more than that.\n")
    entries = []

    def add(title, date, **more):
        name = f"{date} {title.replace('?', '')}.txt"
        (folder / name).write_text(more.pop("text", body), encoding="utf-8")
        entries.append({"file": name, "title": title, "date": date, "paper": paper, "page": "1A",
                        "author": writer, "people": [writer], **more})
    add("The First Hive", "1963-05-04", deck="Two boxes, one veil and a good deal of smoke",
        subject="The harbor", series=series, part=1, award="1963 Harbor County Fair Ribbon",
        summary="The first story: how two boxes came to stand by the harbor.",
        links=[{"label": "Read: how to keep bees", "url": "https://example.org/bees"}],
        text=body + "\nPictures in the paper\n\nPhoto: The two hives by the fence.\n\nMap: Where the bees go.\n")
    add("Bees in Winter", "1963-07-11", subject="The harbor", series=series, part=2, author="Otto Pell",
        award="1963 Harbor County Fair Ribbon", people=[], page="3A",
        warning="In this story somebody is stung.")
    add("Honey at Last", "1963-09-19", subject="The harbor", series=series, part=3,
        award="1963 Harbor County Fair Ribbon", summary="The last story: a jar for everybody.")
    subjects = ("The harbor", "Weather", "", "Town hall")
    for i in range(60):
        add(f"{('Storm', 'Council', 'Ferry', 'Market', 'Lighthouse')[i % 5]} {('Closes Early', 'Stays Open', 'Counts the Cost')[i % 3]}, Week {i + 1}",
            f"{1961 + i // 12}-{1 + i % 12:02d}-{3 + i % 25:02d}", subject=subjects[i % 4], page=f"{1 + i % 9}A")
    (folder / "articles.json").write_text(json.dumps({"source": "Demo papers", "articles": entries}))
    import_articles(store, folder, "ben")
    stack = store.add_album(f"{writer.split()[0]}'s stories", "From the town paper", "ben")
    store.change_album_items(stack, [f"doc:{i['id']}" for i in store.items() if i.get("article")], [], "ben")
    scan = folder.parent / "page of Honey at Last.jpg"
    _picture(scan, rng, "page 1A", size=(850, 1100))
    item = next(i for i in store.items() if i["title"] == "Honey at Last")
    store.put_item_file(item["id"], {"path": str(scan), "mime": "image/jpeg", "bytes": scan.stat().st_size})


def _video(path: Path) -> None:
    if not shutil.which("ffmpeg"):
        raise DemoError("the demo needs ffmpeg to make its test video")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y",
                    "-f", "lavfi", "-i", "testsrc2=size=640x480:rate=15:duration=30",
                    "-f", "lavfi", "-i", "sine=frequency=330:duration=30",
                    "-pix_fmt", "yuv420p", "-c:v", "libx264", "-preset", "veryfast", "-g", "15",
                    "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart", "-shortest",
                    str(path)], check=True)


def _tapes(root: Path, rng: random.Random) -> None:
    out, media = root / "out", root / "media"
    master = root / "master.mp4"
    _video(master)
    n = 0
    for stem in TAPES:
        folder = out / stem
        (media / stem).mkdir(parents=True)
        events, scenes, clips = [], [], []
        ci = 0
        for e in range(1, 15):
            first = ci + 1
            for _ in range(rng.randint(1, 4)):
                ci += 1
                _picture(folder / "keyframes" / f"k{ci}.jpg", rng, f"tape {stem} clip {ci}")
                clips.append({"index": ci, "file": f"c{ci:03d}.mp4", "start": 10.0 * ci,
                              "end": 10.0 * ci + 10, "duration": 10.0,
                              "keyframes": [f"keyframes/k{ci}.jpg"]})
            title = rng.choice(TITLES)
            n += 1
            events.append({"event": e, "first_clip": first, "last_clip": ci, "title": title,
                           "description": "Made-up description of what is visible in this event."})
            year = 1990 + (n % 9)
            people = rng.sample(PEOPLE, rng.choice([0, 0, 1, 2, 3]))
            tags = [f"People/{p}" for p in people] + [f"Tape/{stem}"]
            tags += [f"Occasion/{o}" for o in ("Birthday", "Christmas", "Halloween") if o in title]
            if n % 3 == 0:
                tags.append(f"Place/{rng.choice(AREAS)}/Home")
            scene = {"scene": e, "file": f"{stem}_scene{e:03d}.mp4", "first_clip": first,
                     "last_clip": ci, "people": people, "tags": tags,
                     "source": {"file": f"{stem}.mov", "start": 10.0 * first,
                                "end": 10.0 * ci + 10}}
            if n % 4:
                scene.update(date=f"{year}-{1 + n % 12:02d}-{1 + n % 27:02d}",
                             date_source="on-screen")
            else:
                scene.update(date=None, date_estimate={"date": f"{year}-06-01",
                                                       "precision": "year"})
            scenes.append(scene)
            target = media / stem / scene["file"]
            try:
                os.link(master, target)
            except OSError:
                shutil.copyfile(master, target)
        (folder / "clips.json").write_text(json.dumps({
            "source": {"file": f"{stem}.mov"}, "clips": clips, "events": events,
            "scenes": scenes, "scenes_dir": str(media / stem)}))


def _faces(root: Path, app, rng: random.Random) -> None:
    faces = app.faces
    for scene in list(app.library.scenes.values()):
        for still in app.still_paths(scene)[:2]:
            for _ in range(rng.randint(1, 3)):
                x, y = rng.uniform(0.05, 0.7), rng.uniform(0.05, 0.6)
                named = scene["people"] and rng.random() < .5
                guess = named and rng.random() < .3  # a machine guess nobody checked
                faces.add_face(still, (x, y, x + .15, y + .2), "importer", drawn=False,
                               name=rng.choice(scene["people"]) if named else None,
                               source="engine" if guess else "human" if named else "detected",
                               lock=bool(named and not guess))
    # Unnamed look-alike groups: one seen across the tapes, three on one tape each.
    with faces.connect(write=True) as db:
        loose = [r[0] for r in db.execute(
            """SELECT f.id FROM face f JOIN media m ON m.id = f.media_id
               WHERE f.person_id IS NULL ORDER BY m.path, f.id""")]
        spread = loose[::7][:4]
        rest = [i for i in loose if i not in spread]
        for chunk in (spread, rest[:9], rest[20:26], rest[40:45]):
            pid = db.execute("INSERT INTO person (name, hidden, created_at) VALUES ('', 0, ?)",
                             (time.time(),)).lastrowid
            db.executemany("UPDATE face SET person_id = ? WHERE id = ?",
                           [(pid, i) for i in chunk])
    for who, action, other in TREE:
        with faces.connect(write=True) as db:
            a = faces.person_id(db, who, "ben")
            b = faces.person_id(db, other, "ben")
        faces.link(action, a, b, "ben")
    for name, born in BORN.items():
        with faces.connect(write=True) as db:
            pid = faces.person_id(db, name, "ben")
        faces.set_person_info(pid, {"born": born}, "ben")
    # Named on a video, but in nobody's family yet: the tree offers them under
    # "Tree gaps" (to place, or to say they are not family).
    for i, name in enumerate(NOT_PLACED):
        faces.assign(rest[30 + 2 * i:32 + 2 * i], name, "ben")


def _photos(root: Path, store, faces, rng: random.Random) -> None:
    folder = root / "photos" / "2021"
    for i in range(1, 9):
        pic = folder / f"IMG_{1000 + i}.jpg"
        _picture(pic, rng, f"photo {i}", size=(800, 600))
        with faces.connect(write=True) as db:
            mid = faces.media_id(db, str(pic), kind="image", library="Demo photos",
                                 taken_at=f"2021-{i:02d}-1{i % 10} 10:00:00+00",
                                 width=800, height=600)
        who = PEOPLE[i % len(PEOPLE)]
        faces.add_face(str(pic), (0.3, 0.2, 0.5, 0.5), "importer", name=who, drawn=False,
                       source="human", lock=True)
        if not i % 3:  # someone nobody has named yet, only ever on photos (`faces group`)
            faces.add_face(str(pic), (0.6, 0.25, 0.75, 0.5), "engine", drawn=False,
                           source="detected", lock=False)
        if i % 2:  # half of them are shared with the family; the rest only admins see
            store.set_visibility(f"photo:{mid}", "family", [], "ben")
        if i % 4:  # where it was taken, as `photo-places` would have read it
            store.set_photo_places([(mid, 36.55 + i / 100, -121.92, AREAS[i % 2])])
    # Two days away from where that year's other photos were taken: a trip, on Home.
    for i in range(TRIP_PHOTOS):
        pic = folder / f"IMG_{1100 + i}.jpg"
        _picture(pic, rng, f"trip {i + 1}", size=(480, 360))
        with faces.connect(write=True) as db:
            mid = faces.media_id(db, str(pic), kind="image", library="Demo photos",
                                 taken_at=f"2021-10-{2 + i % 2:02d} {8 + i // 2:02d}:{i % 2}0:00+00",
                                 width=480, height=360)
        store.set_photo_places([(mid, 44.6, -68.5, TRIP_AREA)])
        store.set_visibility(f"photo:{mid}", "family", [], "ben")
    # Two videos from a phone, kept with the photos: one that has to be made again
    # before a browser plays it (as a phone's own .MOV), one that is only repacked.
    for i, (name, codec) in enumerate((("IMG_2001.MOV", "mpeg4"), ("IMG_2002.mp4", "libx264"))):
        clip = folder / name
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y",
                        "-f", "lavfi", "-i", "testsrc2=size=640x480:rate=15:duration=3",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                        "-pix_fmt", "yuv420p", "-c:v", codec, "-c:a", "aac", "-b:a", "48k",
                        "-shortest", str(clip)], check=True)
        with faces.connect(write=True) as db:
            mid = faces.media_id(db, str(clip), kind="video", library="Demo photos",
                                 taken_at=f"2021-0{6 + i}-05 15:30:00+00", width=640, height=480)
        faces.add_face(str(clip), (0.3, 0.2, 0.5, 0.5), "importer", name=PEOPLE[1 + i],
                       frame_ms=1000, drawn=False, source="human", lock=True)
        if not i:
            store.set_visibility(f"photo:{mid}", "family", [], "ben")
    # What Walt added is his (`Store.set_owner`): two kept private, one shared with one
    # login, one with everyone. (Photos added from a login's own phone will look so.)
    for i, (level, chosen) in enumerate((("private", []), ("private", []), ("logins", ["guest"]),
                                         ("family", []))):
        pic = folder.parent / "2020" / f"IMG_{3001 + i}.jpg"
        _picture(pic, rng, f"Walt's photo {i + 1}", size=(800, 600))
        with faces.connect(write=True) as db:
            mid = faces.media_id(db, str(pic), kind="image", library="Demo photos",
                                 taken_at=f"2020-05-0{i + 1} 09:00:00+00", width=800, height=600)
        store.set_owner([f"photo:{mid}"], "walt")
        if level != "private":
            store.set_visibility(f"photo:{mid}", level, chosen, "walt")
    with faces.connect(write=True) as db:  # ...made one unnamed group
        loose = [r[0] for r in db.execute(
            """SELECT f.id FROM face f JOIN media m ON m.id = f.media_id
               WHERE f.person_id IS NULL AND m.path LIKE ? ORDER BY f.id""",
            (str(folder) + "/%",))]
        pid = db.execute("INSERT INTO person (name, hidden, created_at) VALUES ('', 0, ?)",
                         (time.time(),)).lastrowid
        db.executemany("UPDATE face SET person_id = ? WHERE id = ?", [(pid, i) for i in loose])
    store.set_setting("photos_family", "1")


SAID = ("Okay everybody, gather round the table", "Happy birthday to you, blow out the candles",
        "Look at the camera and wave", "Who wants another slice of the lemon cake?")
DONE = ["Two children run across a lawn after a dog. (chasing, playing tag, back yard)",
        "An older man lifts a toddler onto a swing. (playground, pushing)",
        "People sit around a table and talk. (dinner, family meal)",
        "A woman carries a cake with candles into a room. (birthday, singing)"]
SEEN = ("Two children and a brown dog on a windy beach", "A long table set for dinner under a tree")


def _words(store, app) -> None:
    """What a listening and a looking tool would have written (`import-words`),
    for a few videos and photos, so the search has something to find."""
    from .words import import_words
    records = []
    for n, sid in enumerate(sorted(app.library.scenes)[:6]):
        records.append({"item": f"scene:{sid}", "kind": "said", "segments": [
            {"at": 1.5 + 2 * i, "text": SAID[(n + i) % len(SAID)]} for i in range(3)]})
        records.append({"item": f"scene:{sid}", "kind": "seen", "segments": [
            {"at": 3.0 * i, "text": DONE[(n + i) % len(DONE)]} for i in range(3)]})
    for n, photo in enumerate(sorted(app.photos.catalog())[:4]):
        records.append({"item": f"photo:{photo}", "kind": "seen", "text": SEEN[n % len(SEEN)]})
    records.append({"item": f"photo:{max(i for i, p in app.photos.catalog().items() if p.get('clip'))}", "kind": "seen", "segments": [
        {"at": 0, "text": "A pond with nobody at it."}, {"at": 2.6, "text": "Someone in a red scarf feeds the geese. (birds, bread)"}]})
    import_words(store, records)


def _record(root: Path, app) -> None:
    """What tools would have read out of some of it, brought into the one record (`gather`)."""
    from ..transcribe import key_of
    from .understanding import Gather, beside, connect, faces_found
    text = root / "speech" / "text"
    text.mkdir(parents=True)
    for n, (sid, scene) in enumerate(sorted(app.library.scenes.items())[:6]):
        item = f"scene:{sid}"
        said = [] if n == 5 else [{"offsets": {"from": 1500 + 2000 * i, "to": 3000 + 2000 * i},
                                   "text": SAID[(n + i) % len(SAID)]} for i in range(3)]
        (text / f"{key_of(item)}.json").write_text(json.dumps({"transcription": said, "homevideo": {
            "item": item, "model": "demo", "seconds": scene["duration"]}}))
    photos = sorted(app.photos.catalog())
    sorts = root / "photo-classes.json"
    sorts.write_text(json.dumps({str(p): {"cat": "Essential", "why": "", "group": None, "best": True}
                                 for p in photos[:len(photos) * 2 // 3]}))
    run = Gather(beside(app.store.path), scenes=app.library.scenes, photos=set(photos), docs=app.store.items())
    with connect(run.path, write=True) as db:
        run.speech(db, root / "speech")
        run.tapes_told(db)
        run.sorting(db, sorts)
        with app.faces.connect() as faces:
            run.faces(db, faces_found(faces))
        run.text(db, app.items)
        run.finish(db)


def build(root: Path) -> Path:
    """Make the demo library under ``root`` (nothing to do when it is there)."""
    root = Path(root).expanduser().resolve()
    done = root / "demo.json"
    if done.is_file():
        return root
    if root.exists() and any(root.iterdir()):
        raise DemoError(f"{root} holds something else: give the demo an empty folder")
    root.mkdir(parents=True, exist_ok=True)
    from ..faces.store import FaceStore
    from ..recipes import from_text, save
    from .items import import_dir
    from .store import Store

    rng = random.Random(SEED)
    _tapes(root, rng)
    store = Store(root / "site.db")
    for login, shown, can_edit, admin in LOGINS:
        store.set_user(login, shown, PASSWORD, can_edit=can_edit)
        if admin:
            store.update_user(login, is_admin=True)
        else:  # (nobody in the demo's family, and asked before: not on a first visit)
            store.say_person(login, None)
    papers = root / "documents" / "Gilbert Elder"
    for name in ("Letter 1958-02-11", "Report card 1941", "Ferry pass August 1952"):
        _picture(papers / f"{name}.jpg", rng, name)
    import_dir(store, papers, kind="document", people=["Gilbert Elder"], username="ben",
               source_prefix="Demo papers")
    _letter(root / "documents" / "Letters", rng, store)
    _articles(root / "documents" / "Articles", random.Random(SEED), store)
    for text in RECIPES:
        save(root / "recipes", from_text(text, today="2026-01-01"))
    (root / "questions.json").write_text(json.dumps({"questions": QUESTIONS}, indent=1))
    app = demo_app(root)
    _faces(root, app, rng)
    _photos(root, store, app.faces, rng)
    _words(store, app)
    _record(root, app)
    done.write_text(json.dumps({"seed": SEED, "made": time.strftime("%Y-%m-%d %H:%M")}))
    return root


def demo_app(root: Path):
    """The site's App over a demo library ``build`` made."""
    from ..faces.store import FaceStore
    from .added import Added
    from .items import Items
    from .library import Library
    from .photos import Photos
    from .recipes import Recipes
    from .server import App
    from .store import Store

    root = Path(root).expanduser().resolve()
    library = Library(root / "out")
    library.refresh()
    store = Store(root / "site.db")
    faces = FaceStore(root / "faces.db")
    cache, family = root / "photo-cache", root / "family"
    family.mkdir(exist_ok=True)
    photos = Photos(faces, [root / "photos", family], cache)
    items = Items(store, [root / "documents", family], cache)
    return App(library, store, faces=faces, questions=root / "questions.json",
               photos=photos, added=Added(family, store, faces, photos, items=items), items=items,
               recipes=Recipes([root / "recipes"], cache))
