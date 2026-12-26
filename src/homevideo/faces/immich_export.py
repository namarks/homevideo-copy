"""Read-only snapshot of Immich's Postgres into a SQLite file.

Runs ``psql`` inside the Immich database container (``docker exec``) with
``default_transaction_read_only=on`` and one REPEATABLE READ READ ONLY
transaction, so every table comes from the same moment and nothing can be
written. Each table is streamed with ``COPY (SELECT ...) TO STDOUT`` as CSV.

The snapshot keeps Immich's own column names. Face fingerprints become 2 KB
float32 blobs. Secrets are left out: no user emails or passwords, no API
keys, and only the machine-learning part of the server settings.
"""

from __future__ import annotations

import csv
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from .store import pack

MARK = "@@HOMEVIDEO-SECTION@@"

# name -> SELECT. Column names are Immich v3.4.2's (checked 2026-12-12).
QUERIES: dict[str, str] = {
    "user": 'SELECT id, name, "isAdmin", "deletedAt" FROM "user"',
    "library": 'SELECT id, name, "ownerId", "importPaths", "exclusionPatterns", "deletedAt" '
               "FROM library",
    "asset": 'SELECT id, "ownerId", "libraryId", type, "originalPath", "originalFileName", '
             'width, height, visibility, "deletedAt", "isOffline", "livePhotoVideoId", '
             '"localDateTime", "fileCreatedAt", encode(checksum, \'hex\') AS checksum, '
             '"duplicateId", status FROM asset',
    "asset_exif": 'SELECT "assetId", "exifImageWidth", "exifImageHeight", orientation, '
                  '"dateTimeOriginal", "timeZone", latitude, longitude, city, state, country, '
                  'description, make, model, "livePhotoCID" FROM asset_exif',
    "asset_file": "SELECT * FROM asset_file",
    "person": 'SELECT "ownerId", "personGroupId", name, "isHidden", "birthDate", '
              '"faceAssetId", "isFavorite", "createdAt", "updatedAt" FROM person',
    "asset_face": 'SELECT id, "assetId", "personGroupId", "ownerId", "sourceType", '
                  '"imageWidth", "imageHeight", "boundingBoxX1", "boundingBoxY1", '
                  '"boundingBoxX2", "boundingBoxY2", "isVisible", "deletedAt", "updatedAt" '
                  "FROM asset_face",
    "face_search": 'SELECT "faceId", embedding::text AS embedding FROM face_search',
    "tag": "SELECT * FROM tag",
    "tag_asset": "SELECT * FROM tag_asset",
    "ml_config": "SELECT value->'machineLearning' AS value FROM system_metadata "
                 "WHERE key = 'system-config'",
    "server": "SELECT current_setting('server_version') AS postgres, now() AS taken_at",
}

TRAILERS = re.compile(r"^(COPY \d+|BEGIN|ROLLBACK|COMMIT|SET)\s*$")


def build_script(names: list[str] | None = None) -> str:
    lines = ["\\set QUIET on", "\\set ON_ERROR_STOP on",
             "BEGIN TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY;"]
    for name in names or list(QUERIES):
        lines.append(f"\\echo {MARK} {name}")
        lines.append(f"COPY ({QUERIES[name]}) TO STDOUT WITH (FORMAT csv, HEADER true);")
    lines.append(f"\\echo {MARK} end")
    lines.append("ROLLBACK;")
    return "\n".join(lines) + "\n"


def read_env(path: Path | None) -> dict[str, str]:
    values: dict[str, str] = {}
    if path and path.expanduser().exists():
        for line in path.expanduser().read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("'\"")
    return values


def psql_command(container: str, user: str, database: str, docker: str = "docker") -> list[str]:
    return [docker, "exec", "-i", "-e", "PGOPTIONS=-c default_transaction_read_only=on",
            container, "psql", "-X", "-q", "-v", "ON_ERROR_STOP=1", "-U", user, "-d", database,
            "-f", "-"]


def sections(lines):
    """Split psql's output into (name, csv lines) sections at the marker lines."""
    name, body = None, []
    for line in lines:
        stripped = line.rstrip("\r\n")
        if stripped.startswith(MARK):
            if name is not None:
                while body and TRAILERS.match(body[-1].strip()):
                    body.pop()
                yield name, body
            name, body = stripped[len(MARK):].strip(), []
            if name == "end":
                return
        elif name is not None:
            body.append(line)
    if name not in (None, "end"):
        raise RuntimeError(f"psql output ended inside section {name!r} (no end marker)")


def parse_vector(text: str) -> bytes:
    return pack(float(v) for v in text.strip().strip("[]").split(","))


def write_section(db: sqlite3.Connection, name: str, body: list[str]) -> int:
    reader = csv.reader(body)
    try:
        header = next(reader)
    except StopIteration:
        return 0
    db.execute(f'DROP TABLE IF EXISTS "{name}"')
    cols = ", ".join(f'"{c}" {"BLOB" if (name, c) == ("face_search", "embedding") else "TEXT"}'
                     for c in header)
    db.execute(f'CREATE TABLE "{name}" ({cols})')
    marks = ", ".join("?" for _ in header)
    vector_col = header.index("embedding") if name == "face_search" else None
    rows = 0
    batch = []
    for row in reader:
        if not row:
            if len(header) != 1:
                continue
            row = [""]  # one NULL column: Postgres writes an empty line
        values = [None if v == "" else v for v in row]
        if vector_col is not None and values[vector_col] is not None:
            values[vector_col] = parse_vector(values[vector_col])
        batch.append(values)
        if len(batch) >= 2000:
            db.executemany(f'INSERT INTO "{name}" VALUES ({marks})', batch)
            rows += len(batch)
            batch = []
    if batch:
        db.executemany(f'INSERT INTO "{name}" VALUES ({marks})', batch)
        rows += len(batch)
    return rows


def snapshot_from_lines(lines, out: Path) -> dict[str, int]:
    tmp = out.with_name(out.name + ".part")
    if tmp.exists():
        tmp.unlink()
    db = sqlite3.connect(tmp)
    counts: dict[str, int] = {}
    try:
        with db:
            for name, body in sections(lines):
                counts[name] = write_section(db, name, body)
            db.execute("CREATE TABLE snapshot_meta (key TEXT PRIMARY KEY, value TEXT)")
            db.execute("INSERT INTO snapshot_meta VALUES ('counts', ?)", (json.dumps(counts),))
            db.execute("INSERT INTO snapshot_meta VALUES ('made_at', ?)",
                       (time.strftime("%Y-%m-%dT%H:%M:%S%z"),))
            db.execute("INSERT INTO snapshot_meta VALUES ('tool', 'homevideo faces export-immich')")
    finally:
        db.close()
    missing = [n for n in QUERIES if n not in counts]
    if missing:
        tmp.unlink()
        raise RuntimeError(f"snapshot incomplete, missing: {', '.join(missing)}")
    tmp.replace(out)
    return counts


def run(out: Path, container: str = "immich_postgres", env_file: Path | None = None,
        db_user: str | None = None, db_name: str | None = None, docker: str = "docker") -> int:
    env = read_env(env_file)
    user = db_user or env.get("DB_USERNAME", "postgres")
    database = db_name or env.get("DB_DATABASE_NAME", "immich")
    out = out.expanduser()
    out.parent.mkdir(parents=True, exist_ok=True)
    raw = out.with_name(out.name + ".psql.txt")
    started = time.time()
    with open(raw, "w", encoding="utf-8") as sink:
        proc = subprocess.run(psql_command(container, user, database, docker),
                              input=build_script(), text=True, stdout=sink,
                              stderr=subprocess.PIPE)
    if proc.returncode != 0:
        print(f"error: psql failed ({proc.returncode}): {proc.stderr.strip()[-500:]}",
              file=sys.stderr)
        return 1
    try:
        with open(raw, encoding="utf-8", newline="") as source:
            counts = snapshot_from_lines(source, out)
    except RuntimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        if os.environ.get("HOMEVIDEO_KEEP_PSQL") != "1":
            raw.unlink(missing_ok=True)
    took = time.time() - started
    print(f"snapshot written to {out} in {took:.0f} s (read-only; Immich unchanged)")
    for name, count in counts.items():
        print(f"  {name:12s} {count:>8,} rows")
    return 0
