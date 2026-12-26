"""Dated copies of the site's databases, somewhere other than the disk they live on.

    python -m homevideo.site backup --db site.db --faces faces.db --dest /Volumes/nas/site-backups

Each database is copied with SQLite's own backup call (safe while the site is running and
writing), checked, and only then copied to ``--dest`` under a dated name. The copy at the
destination is read back and compared before it counts. Old copies are thinned: the newest
``keep_days`` runs stay, plus the first run of each of the last ``keep_months`` months.

The destination must already exist. A NAS that is not mounted is then an error, not a new
folder on the local disk that looks like a backup.

To restore: stop the site, copy the dated file back over the database, delete the
``-wal`` and ``-shm`` files beside it, start the site.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
import time
from pathlib import Path

STAMP = "%Y%m%d-%H%M%S"
NAME = re.compile(r"^(?P<stem>.+)-(?P<stamp>\d{8}-\d{6})(?P<suffix>\.[A-Za-z0-9.]+)?$")


class BackupError(Exception):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def snapshot(db: Path, target: Path) -> dict:
    """A consistent copy of ``db`` at ``target``, checked. Returns the row count per table."""
    if not db.is_file():
        raise BackupError(f"{db} is not there")
    source = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    try:
        copy = sqlite3.connect(target)
        try:
            source.backup(copy)
            verdict = copy.execute("PRAGMA quick_check").fetchone()[0]
            if verdict != "ok":
                raise BackupError(f"the copy of {db.name} failed its check: {verdict}")
            tables = [r[0] for r in copy.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            rows = {t: copy.execute(f'SELECT COUNT(*) FROM "{t}"').fetchone()[0]
                    for t in tables}
        finally:
            copy.close()
    finally:
        source.close()
    return rows


def place(source: Path, dest: Path, name: str) -> dict:
    """Copy ``source`` to ``dest/name`` and read it back. Never leaves a half-written file
    under the final name."""
    final = dest / name
    partial = dest / f".{name}.partial"
    digest = sha256(source)
    try:
        shutil.copyfile(source, partial)
        if sha256(partial) != digest:
            raise BackupError(f"{name} read back differently from what was written")
        os.replace(partial, final)
    finally:
        partial.unlink(missing_ok=True)
    return {"file": name, "bytes": final.stat().st_size, "sha256": digest}


def thin(dest: Path, stem: str, suffix: str, keep_days: int, keep_months: int) -> list[str]:
    """Delete old dated copies of ``stem````suffix``; returns the names removed. Only names
    this module writes (``<stem>-<date>-<time><suffix>``) are ever touched."""
    dated = []
    for path in dest.iterdir():
        match = NAME.match(path.name)
        if (match and match["stem"] == stem and (match["suffix"] or "") == suffix
            and path.is_file()):
            dated.append((match["stamp"], path))
    dated.sort(reverse=True)
    keep = {path for _, path in dated[:max(1, keep_days)]}
    months: dict[str, Path] = {}
    for stamp, path in dated:
        months[stamp[:6]] = path  # the last one seen is the month's first run
    for month in sorted(months, reverse=True)[:max(0, keep_months)]:
        keep.add(months[month])
    removed = []
    for _, path in dated:
        if path not in keep:
            path.unlink()
            removed.append(path.name)
    return removed


def backup(databases: list[Path], dest: Path, *, files: list[Path] = (), keep_days: int = 14,
           keep_months: int = 12, now: float | None = None) -> dict:
    """Back up every database (and plain file) to ``dest``; returns a report, also written
    to ``dest/latest.json``."""
    if not dest.is_dir():
        raise BackupError(f"{dest} is not there (is the NAS mounted?); nothing was copied")
    stamp = time.strftime(STAMP, time.localtime(now))
    report = {"at": stamp, "copies": [], "removed": []}
    with tempfile.TemporaryDirectory(prefix="site-backup-") as scratch:
        for db in databases:
            local = Path(scratch) / db.name
            rows = snapshot(db, local)
            entry = place(local, dest, f"{db.stem}-{stamp}{db.suffix}")
            entry["rows"] = rows
            report["copies"].append(entry)
            local.unlink()
            report["removed"] += thin(dest, db.stem, db.suffix, keep_days, keep_months)
    for path in files:
        if not path.is_file():
            raise BackupError(f"{path} is not there")
        report["copies"].append(place(path, dest, f"{path.stem}-{stamp}{path.suffix}"))
        report["removed"] += thin(dest, path.stem, path.suffix, keep_days, keep_months)
    text = json.dumps(report, indent=2, sort_keys=True) + "\n"
    partial = dest / ".latest.json.partial"
    partial.write_text(text)
    os.replace(partial, dest / "latest.json")
    return report
