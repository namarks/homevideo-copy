"""`python -m homevideo.site backup`: dated, checked copies of the databases."""

import json
import sqlite3
import time

import pytest

from homevideo.site.__main__ import main
from homevideo.site.backup import BackupError, backup, thin


def make_db(path, rows=3):
    con = sqlite3.connect(path)
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE edits (id INTEGER PRIMARY KEY, value TEXT)")
    con.executemany("INSERT INTO edits (value) VALUES (?)", [(f"v{i}",) for i in range(rows)])
    con.commit()
    return con


def test_backup_copies_checks_and_reports(tmp_path):
    db = tmp_path / "site.db"
    live = make_db(db)  # stays open, like the running site
    live.execute("INSERT INTO edits (value) VALUES ('in the wal')")
    live.commit()
    notes = tmp_path / "aliases.json"
    notes.write_text("{}")
    dest = tmp_path / "nas"
    dest.mkdir()
    now = time.mktime((2026, 12, 14, 14, 0, 0, 0, 0, -1))
    report = backup([db], dest, files=[notes], now=now)
    names = sorted(p.name for p in dest.iterdir())
    assert names == ["aliases-20261214-140000.json", "latest.json", "site-20261214-140000.db"]
    copy = sqlite3.connect(dest / "site-20261214-140000.db")
    assert copy.execute("SELECT COUNT(*) FROM edits").fetchone()[0] == 4
    assert report["copies"][0]["rows"] == {"edits": 4}
    assert json.loads((dest / "latest.json").read_text()) == report
    live.close()


def test_backup_refuses_a_missing_destination(tmp_path):
    db = tmp_path / "site.db"
    make_db(db).close()
    with pytest.raises(BackupError, match="not there"):
        backup([db], tmp_path / "not-mounted")
    assert not (tmp_path / "not-mounted").exists()


def test_backup_refuses_a_missing_database(tmp_path):
    dest = tmp_path / "nas"
    dest.mkdir()
    with pytest.raises(BackupError):
        backup([tmp_path / "nope.db"], dest)
    assert not (tmp_path / "nope.db").exists()
    assert list(dest.iterdir()) == []


def test_thin_keeps_newest_runs_and_each_months_first(tmp_path):
    stamps = ["20261001-140000", "20261002-140000", "20261101-140000", "20261115-140000",
              "20261212-140000", "20261213-140000", "20261214-140000"]
    for stamp in stamps:
        (tmp_path / f"site-{stamp}.db").write_text(stamp)
    (tmp_path / "faces-20261001-140000.db").write_text("other database")
    (tmp_path / "site.db.pre-fix-20261213").write_text("a hand-made copy")
    (tmp_path / "site-20261001-140000.json").write_text("same stem, another file")
    removed = thin(tmp_path, "site", ".db", keep_days=2, keep_months=2)
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ["faces-20261001-140000.db", "site-20261001-140000.json",
                    "site-20261101-140000.db",
                    "site-20261212-140000.db", "site-20261213-140000.db",
                    "site-20261214-140000.db", "site.db.pre-fix-20261213"]
    assert sorted(removed) == ["site-20261001-140000.db", "site-20261002-140000.db",
                               "site-20261115-140000.db"]


def test_backup_command(tmp_path, capsys):
    db, faces = tmp_path / "site.db", tmp_path / "faces.db"
    make_db(db).close()
    make_db(faces, rows=5).close()
    dest = tmp_path / "nas"
    dest.mkdir()
    assert main(["backup", "--db", str(db), "--faces", str(faces), "--dest", str(dest)]) == 0
    out = capsys.readouterr().out
    assert "copied site-" in out and "copied faces-" in out
    assert main(["backup", "--db", str(db), "--dest", str(tmp_path / "gone")]) == 1
    assert "backup failed" in capsys.readouterr().err
