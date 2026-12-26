"""Who is in each clip, from an Immich server that has face-scanned the stills.

The index stage writes still frames of every clip. Immich scans them as an
external library and recognises faces, using the names already given to
people there. ``homevideo people OUT --immich URL --key-file FILE`` asks Immich
which named people appear in each still and writes a ``people`` list on every
clip. Faces Immich has clustered but nobody has named yet are only counted
(``unnamed_faces``), never given a made-up name.

Read-only towards Immich: it only searches. The API key is read from a file
and is never printed.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path

STILL = re.compile(r"(?P<tape>[^/]+)/keyframes/[^/]*_clip(?P<clip>\d+)_\d+\.jpe?g$", re.I)


class Immich:
    def __init__(self, base_url: str, api_key: str, timeout: float = 60.0):
        self.base = base_url.rstrip("/")
        self._key = api_key
        self.timeout = timeout

    def _call(self, method: str, path: str, body: dict | None = None):
        request = urllib.request.Request(
            f"{self.base}/api{path}",
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"x-api-key": self._key, "Accept": "application/json",
                     "Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Immich answered {exc.code} to {method} {path}") from None
        except urllib.error.URLError as exc:
            raise RuntimeError(f"cannot reach Immich at {self.base}: {exc.reason}") from None

    def library_id(self, name: str) -> str:
        libraries = self._call("GET", "/libraries")
        for library in libraries:
            if library.get("name") == name:
                return library["id"]
        known = ", ".join(repr(lib.get("name")) for lib in libraries) or "none"
        raise RuntimeError(f"Immich has no library named {name!r} (found: {known})")

    def library_assets(self, library_id: str, page_size: int = 500):
        """Every asset of one library, with the people recognised in it."""
        page = 1
        while page:
            data = self._call("POST", "/search/metadata",
                              {"libraryId": library_id, "withPeople": True,
                               "page": page, "size": page_size})
            assets = data.get("assets", data)
            yield from assets.get("items", [])
            page = int(assets["nextPage"]) if assets.get("nextPage") else 0


EXCLUDE_FILE = "people-exclude.txt"


def excluded_names(out_root: Path, extra: list[str] | None = None) -> set[str]:
    """Names never to write onto clips: ``--exclude`` plus OUT/people-exclude.txt.

    The file holds one name per line; ``#`` starts a comment. It is for matches
    known to be wrong, so that a later run does not put them back.
    """
    names = {name.strip().casefold() for name in (extra or []) if name.strip()}
    path = out_root / EXCLUDE_FILE
    if path.exists():
        for line in path.read_text().splitlines():
            line = line.split("#", 1)[0].strip()
            if line:
                names.add(line.casefold())
    return names


def people_by_clip(assets, exclude: set[str] | None = None
                   ) -> tuple[dict[tuple[str, int], dict], int]:
    """Group Immich's per-still people by (tape, clip index)."""
    exclude = exclude or set()
    found: dict[tuple[str, int], dict] = defaultdict(lambda: {"names": set(), "unnamed": set()})
    stills = 0
    for asset in assets:
        match = STILL.search(asset.get("originalPath") or "")
        if not match:
            continue
        stills += 1
        entry = found[(match["tape"], int(match["clip"]))]
        for person in asset.get("people") or []:
            name = (person.get("name") or "").strip()
            if name.casefold() in exclude:
                continue
            if name:
                entry["names"].add(name)
            elif person.get("id"):
                entry["unnamed"].add(person["id"])
    return found, stills


def apply_people(out_root: Path, found: dict[tuple[str, int], dict]) -> dict[str, int]:
    """Write people onto the clips of every tape under OUT. Returns clips-with-people per tape."""
    from .cli import write_csv

    tapes = {tape for tape, _ in found}
    summary = {}
    for tape in sorted(tapes):
        manifest_path = out_root / tape / "clips.json"
        if not manifest_path.exists():
            continue
        manifest = json.loads(manifest_path.read_text())
        named = 0
        for clip in manifest["clips"]:
            entry = found.get((tape, clip["index"]))
            clip["people"] = sorted(entry["names"]) if entry else []
            clip["unnamed_faces"] = len(entry["unnamed"]) if entry else 0
            named += bool(clip["people"])
        manifest["people_source"] = "immich face recognition on still frames"
        tmp = manifest_path.with_name("clips.json.part")
        tmp.write_text(json.dumps(manifest, indent=2) + "\n")
        tmp.replace(manifest_path)
        write_csv(out_root / tape, manifest["clips"])
        summary[tape] = named
    return summary


def faces_db_assets(faces_db: Path, library: str):
    """The keyframe stills in a faces database (``homevideo faces import``), Immich-shaped.

    Yields {"originalPath", "people": [{"id", "name"}]} per still, so
    ``people_by_clip`` reads names from our own database instead of Immich.
    """
    import sqlite3

    from .faces.store import FaceStore

    path = Path(faces_db).expanduser()
    if not path.exists():
        raise RuntimeError(f"no faces database at {path}")
    store = FaceStore(path)
    with store.connect() as db:
        known = db.execute("SELECT COUNT(*) FROM media WHERE library = ?", (library,)).fetchone()[0]
    if not known:
        raise RuntimeError(f"the faces database has no media from the library {library!r}")
    try:
        on_media = store.people_on_media()
    except sqlite3.Error as exc:
        raise RuntimeError(f"cannot read {path}: {exc}") from None
    with store.connect() as db:
        keys = {row[0] for row in db.execute(
            "SELECT COALESCE(immich_path, path) FROM media WHERE library = ?", (library,))}
    for key in sorted(keys):
        yield {"originalPath": key, "people": on_media.get(key, [])}


def run(out_root: Path, immich_url: str, key_file: Path | None, library: str,
        exclude: list[str] | None = None, faces_db: Path | None = None,
        dry_run: bool = False, dump: Path | None = None) -> int:
    skip = excluded_names(out_root, exclude)
    source = "the faces database" if faces_db else "Immich"
    try:
        if faces_db:
            assets = faces_db_assets(faces_db, library)
        else:
            if key_file is None:
                raise ValueError("--key-file is needed to read from Immich")
            key = key_file.expanduser().read_text().strip()
            server = Immich(immich_url, key)
            assets = server.library_assets(server.library_id(library))
        found, stills = people_by_clip(assets, skip)
    except (RuntimeError, OSError, ValueError, KeyError) as exc:
        print(f"error: {exc}")
        return 1
    if dump:
        dump.write_text(json.dumps(
            {f"{tape}:{clip}": {"names": sorted(entry["names"]),
                                "unnamed_faces": len(entry["unnamed"])}
             for (tape, clip), entry in sorted(found.items())}, indent=1) + "\n")
    if dry_run:
        summary: dict[str, int] = defaultdict(int)
        for (tape, _clip), entry in found.items():
            summary[tape] += bool(entry["names"])
        summary = dict(sorted(summary.items()))
    else:
        summary = apply_people(out_root, found)
    names = sorted({n for entry in found.values() for n in entry["names"]})
    for tape, count in summary.items():
        print(f"[{tape}] {count} clips with a named person", flush=True)
    print(f"{stills} stills read from {source}; {len(names)} named people seen: "
          f"{', '.join(names) or 'none yet'}" + (" (dry run: nothing written)" if dry_run else ""))
    if skip:
        print(f"left off on request: {', '.join(sorted(skip))}")
    return 0
