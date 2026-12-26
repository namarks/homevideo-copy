"""FaceStore.version(): a change counter kept by SQLite triggers."""


def test_version_is_a_counter_bumped_by_what_matters(tmp_path):
    """version() reads one row (SQLite triggers count the changes, whoever writes),
    not sums over the whole face table: that scan made every photo
    thumbnail wait."""
    import sqlite3

    from homevideo.faces.store import FaceStore

    store = FaceStore(tmp_path / "faces.db")
    pic = str(tmp_path / "a.jpg")
    v0 = store.version()
    assert v0[0] == "changes"
    face_id, _ = store.add_face(pic, (0.1, 0.1, 0.3, 0.3), "ben", name="Josephine Calloway")
    v1 = store.version()
    assert v1 != v0

    raw = sqlite3.connect(store.path)  # another tool, straight SQL
    raw.execute("UPDATE face SET embedding = x'00', score = 0.9 WHERE id = ?", (face_id,))
    raw.execute("UPDATE person SET birth_date = '1950-01-01'")
    raw.commit()
    assert store.version() == v1  # embeddings, details: no change
    raw.execute("UPDATE face SET person_id = NULL WHERE id = ?", (face_id,))
    raw.commit()
    v2 = store.version()
    assert v2 != v1
    raw.execute("UPDATE media SET hidden = 1")
    raw.commit()
    v3 = store.version()
    assert v3 != v2
    raw.execute("INSERT INTO media(path, kind) VALUES ('/b.jpg', 'image')")
    raw.commit()
    assert store.version() != v3
    raw.close()

    # read-only opens use the counter too; a file without the triggers still works
    assert FaceStore(store.path, read_only=True).version() == store.version()
    raw = sqlite3.connect(store.path)
    raw.execute("DROP TRIGGER chg_face_u")
    raw.commit()
    raw.close()
    old = FaceStore(store.path, read_only=True).version()
    assert old[0] != "changes" and len(old) == 13
    assert FaceStore(store.path).version()[0] == "changes"  # opened to write: back
