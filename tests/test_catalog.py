from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from pathlib import Path

import pytest

from culler.catalog import preferences
from culler.catalog.db import Catalog, CatalogTooNewError
from culler.catalog.migrations import LATEST, MIGRATIONS


def test_fresh_catalog_is_at_latest_schema(catalog: Catalog) -> None:
    assert catalog.version == LATEST
    tables = {
        r[0] for r in catalog.conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
    }
    assert {"libraries", "scans", "photos", "files"} <= tables


def test_wal_and_foreign_keys(catalog: Catalog) -> None:
    assert catalog.conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    assert catalog.conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1


def test_reopen_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    Catalog(path).close()
    cat = Catalog(path)
    assert cat.version == LATEST
    cat.close()


def test_newer_catalog_is_left_alone(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    conn = sqlite3.connect(path)
    conn.execute(f"PRAGMA user_version = {LATEST + 1}")
    conn.close()
    with pytest.raises(CatalogTooNewError):
        Catalog(path)
    conn = sqlite3.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == LATEST + 1
    assert conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] == 0
    conn.close()


def test_one_connection_per_thread(catalog: Catalog) -> None:
    opened: list[sqlite3.Connection] = []  # kept, so that no id is used twice

    def grab() -> None:
        opened.append(catalog.conn)
        assert catalog.conn is catalog.conn

    threads = [threading.Thread(target=grab) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({id(conn) for conn in opened}) == 4


def test_concurrent_writers_serialise(catalog: Catalog) -> None:
    errors: list[BaseException] = []

    def writer(n: int) -> None:
        try:
            for i in range(50):
                with catalog.write() as conn:
                    conn.execute(
                        "INSERT INTO libraries (root, added_at) VALUES (?, ?)", (f"/l/{n}/{i}", 0.0)
                    )
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert catalog.conn.execute("SELECT count(*) FROM libraries").fetchone()[0] == 300


def test_failed_write_rolls_back(catalog: Catalog) -> None:
    with pytest.raises(RuntimeError), catalog.write() as conn:
        conn.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 0)")
        raise RuntimeError("boom")
    assert catalog.conn.execute("SELECT count(*) FROM libraries").fetchone()[0] == 0


def test_upgrade_from_v1_goes_straight_to_latest_and_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    raw.executescript(MIGRATIONS[0])
    raw.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 1.0)")
    raw.execute("INSERT INTO photos (library_id, folder, key) VALUES (1, '', 'a')")
    raw.execute(
        "INSERT INTO files (library_id, photo_id, rel_path, role, size, mtime_ns, needs_analysis) "
        "VALUES (1, 1, 'a.jpg', 'jpeg', 5, 7, 0)"
    )
    raw.execute("PRAGMA user_version = 1")
    raw.commit()
    raw.close()
    cat = Catalog(path)
    assert cat.version == LATEST == 9
    row = cat.conn.execute(
        "SELECT rel_path, size, needs_analysis, quick_hash FROM files"
    ).fetchone()
    assert tuple(row) == ("a.jpg", 5, 0, None)
    for table in ("analysis", "copy_sets", "stacks", "batches"):  # the v2-v4 tables exist
        assert cat.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    cat.close()


def test_upgrade_from_v2_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    for script in MIGRATIONS[:2]:
        raw.executescript(script)
    raw.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 1.0)")
    raw.execute("PRAGMA user_version = 2")
    raw.commit()
    raw.close()
    cat = Catalog(path)
    assert cat.version == LATEST == 9
    assert cat.conn.execute("SELECT root FROM libraries").fetchone()[0] == "/x"
    cat.close()


def test_upgrade_from_v3_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    for script in MIGRATIONS[:3]:
        raw.executescript(script)
    raw.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 1.0)")
    raw.execute("INSERT INTO photos (library_id, folder, key) VALUES (1, '', 'a')")
    raw.execute("PRAGMA user_version = 3")
    raw.commit()
    raw.close()
    cat = Catalog(path)
    assert cat.version == LATEST == 9
    row = cat.conn.execute("SELECT key, flag, held_batch_id FROM photos").fetchone()
    assert tuple(row) == ("a", 0, None)
    for table in ("batches", "batch_files", "removal_plans", "removal_plan_photos"):
        assert cat.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    cat.close()


def test_upgrade_from_v4_keeps_marks_and_the_holding_area(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    for script in MIGRATIONS[:4]:
        raw.executescript(script)
    raw.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 1.0)")
    raw.execute(
        "INSERT INTO batches (id, library_id, folder, created_at, state) "
        "VALUES (7, 1, 'b', 2.0, 'held')"
    )
    raw.executemany(
        "INSERT INTO photos (id, library_id, folder, key, flag, held_batch_id) "
        "VALUES (?, 1, '', ?, ?, ?)",
        [(1, "a", 1, None), (2, "b", 0, None), (3, "c", -1, None), (4, "d", -1, 7)],
    )
    raw.execute(
        "INSERT INTO files (id, library_id, photo_id, rel_path, role, size, mtime_ns) "
        "VALUES (9, 1, 4, 'd.jpg', 'jpeg', 5, 6)"
    )
    raw.execute("INSERT INTO batch_files VALUES (7, 4, 9, 'd.jpg', 5, 6, 1)")
    raw.execute("PRAGMA user_version = 4")
    raw.commit()
    tables = [r[0] for r in raw.execute("SELECT name FROM sqlite_master WHERE type = 'table'")]
    # Later versions add columns: the ones there were keep their values.
    columns = {t: [r[1] for r in raw.execute(f"PRAGMA table_info({t})")] for t in tables}

    def rows(conn: sqlite3.Connection) -> dict[str, list[tuple[object, ...]]]:
        return {
            t: [tuple(r) for r in conn.execute(f"SELECT {', '.join(columns[t])} FROM {t}")]
            for t in tables
        }

    before = rows(raw)
    raw.close()
    cat = Catalog(path)
    assert cat.version == LATEST == 9
    assert rows(cat.conn) == before
    assert [r[0] for r in cat.conn.execute("SELECT flag FROM photos ORDER BY id")] == [1, 0, -1, -1]
    assert preferences.load(cat) == preferences.Preferences()
    cat.close()


def test_upgrade_to_v5_queues_files_that_could_not_be_read(tmp_path: Path) -> None:
    """An unplugged drive marked them as unreadable for good. Damaged pictures stay as they are."""
    errors = {
        "gone.jpg": "Couldn't read the file: No such file or directory",
        "refused.jpg": "Couldn't open the photo: [Errno 5] Input/output error",
        "windows.jpg": "Couldn't open the photo: [WinError 21] The device is not ready: 'E:'",
        "libraw.dng": "Couldn't open the photo: Input/output error",
        "cut.jpg": "Couldn't open the photo: image file is truncated (3 bytes not processed)",
        "other.cr3": "Culler can't read this kind of RAW file yet",
        "fine.jpg": None,
    }
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    for script in MIGRATIONS[:4]:
        raw.executescript(script)
    raw.execute("INSERT INTO libraries (id, root, added_at) VALUES (1, '/x', 1.0)")
    for number, (name, error) in enumerate(errors.items(), 1):
        raw.execute(
            "INSERT INTO files (id, library_id, rel_path, role, size, mtime_ns, needs_analysis) "
            "VALUES (?, 1, ?, 'jpeg', 5, 6, 0)",
            (number, name),
        )
        raw.execute(
            "INSERT INTO analysis (file_id, error, analyzed_at) VALUES (?, ?, 1.0)",
            (number, error),
        )
    raw.execute("PRAGMA user_version = 4")
    raw.commit()
    raw.close()
    cat = Catalog(path)
    queued = cat.conn.execute("SELECT rel_path FROM files WHERE needs_analysis = 1 ORDER BY id")
    assert [r[0] for r in queued] == ["gone.jpg", "refused.jpg", "windows.jpg", "libraw.dng"]
    kept = cat.conn.execute("SELECT error FROM analysis ORDER BY file_id")
    assert [r[0] for r in kept] == list(errors.values())
    cat.close()


def test_upgrade_to_v6_knows_of_no_library_whether_it_is_sorted(tmp_path: Path) -> None:
    """Earlier versions could be stopped before the piles were made, and didn't note it."""
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    for script in MIGRATIONS[:5]:
        raw.executescript(script)
    raw.execute("INSERT INTO libraries (id, root, added_at) VALUES (1, '/x', 1.0)")
    raw.execute("INSERT INTO scans (library_id, started_at, finished_at) VALUES (1, 1.0, 2.0)")
    raw.execute("PRAGMA user_version = 5")
    raw.commit()
    raw.close()
    cat = Catalog(path)
    assert cat.conn.execute("SELECT id, root, sorted FROM libraries").fetchone()[:] == (1, "/x", 0)
    assert cat.conn.execute("SELECT seen, closed_folders FROM scans").fetchone()[:] == (0, 0)
    cat.close()


def test_migration_7_adds_rating(tmp_path: Path) -> None:
    """A version-6 catalog with marked, held and missing photos: every photo has no stars, and
    every column it had keeps its value."""
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    for script in MIGRATIONS[:6]:
        raw.executescript(script)
    raw.execute("INSERT INTO libraries (id, root, added_at, sorted) VALUES (1, '/x', 1.0, 1)")
    raw.execute(
        "INSERT INTO batches (id, library_id, folder, created_at, state) "
        "VALUES (7, 1, 'b', 2.0, 'held')"
    )
    raw.executemany(
        "INSERT INTO photos (id, library_id, folder, key, status, flag, held_batch_id) "
        "VALUES (?, 1, 'a', ?, ?, ?, ?)",
        [
            (1, "k1", "present", 1, None),
            (2, "k2", "present", 0, None),
            (3, "k3", "present", -1, None),
            (4, "k4", "present", -1, 7),
            (5, "k5", "missing", 1, None),
        ],
    )
    raw.execute("PRAGMA user_version = 6")
    raw.commit()
    columns = [r[1] for r in raw.execute("PRAGMA table_info(photos)")]
    before = raw.execute(f"SELECT {', '.join(columns)} FROM photos ORDER BY id").fetchall()
    raw.close()
    cat = Catalog(path)
    assert cat.version == LATEST == 9
    after = cat.conn.execute(f"SELECT {', '.join(columns)} FROM photos ORDER BY id").fetchall()
    assert [tuple(r) for r in after] == before
    assert [r[0] for r in cat.conn.execute("SELECT rating FROM photos ORDER BY id")] == [0] * 5
    assert cat.conn.execute("SELECT sorted FROM libraries").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError), cat.write() as conn:
        conn.execute("UPDATE photos SET rating = 6 WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError), cat.write() as conn:
        conn.execute("UPDATE photos SET rating = -1 WHERE id = 1")
    with pytest.raises(sqlite3.IntegrityError), cat.write() as conn:
        conn.execute("UPDATE photos SET rating = NULL WHERE id = 1")
    with cat.write() as conn:
        conn.execute("UPDATE photos SET rating = 5 WHERE id = 1")
    assert cat.conn.execute("SELECT rating, flag FROM photos WHERE id = 1").fetchone()[:] == (5, 1)
    cat.close()


def test_migration_8_notes_every_measure_as_version_1(tmp_path: Path) -> None:
    """A version-7 catalog with measured photos and an error: every row reads version 1, keeps
    what it had, and no file is queued by the migration itself (the version check does that)."""
    path = tmp_path / "c.sqlite"
    raw = sqlite3.connect(path)
    for script in MIGRATIONS[:7]:
        raw.executescript(script)
    raw.execute("INSERT INTO libraries (id, root, added_at, sorted) VALUES (1, '/x', 1.0, 1)")
    for number, (name, sharpness, error) in enumerate(
        [("a.jpg", 12.5, None), ("b.jpg", 3.25, None), ("c.jpg", None, "The photo is too small")],
        1,
    ):
        raw.execute(
            "INSERT INTO files (id, library_id, rel_path, role, size, mtime_ns, needs_analysis) "
            "VALUES (?, 1, ?, 'jpeg', 5, 6, 0)",
            (number, name),
        )
        raw.execute(
            "INSERT INTO analysis (file_id, sharpness, error, analyzed_at) VALUES (?, ?, ?, 1.0)",
            (number, sharpness, error),
        )
    raw.execute("PRAGMA user_version = 7")
    raw.commit()
    columns = [r[1] for r in raw.execute("PRAGMA table_info(analysis)")]
    before = raw.execute(f"SELECT {', '.join(columns)} FROM analysis ORDER BY file_id").fetchall()
    raw.close()
    cat = Catalog(path)
    assert cat.version == LATEST == 9
    after = cat.conn.execute(f"SELECT {', '.join(columns)} FROM analysis ORDER BY file_id")
    assert [tuple(r) for r in after] == before
    versions = cat.conn.execute("SELECT version FROM analysis ORDER BY file_id")
    assert [r[0] for r in versions] == [1, 1, 1]
    assert cat.conn.execute("SELECT sum(needs_analysis) FROM files").fetchone()[0] == 0
    assert cat.conn.execute("SELECT sorted FROM libraries").fetchone()[0] == 1
    with pytest.raises(sqlite3.IntegrityError), cat.write() as conn:
        conn.execute("UPDATE analysis SET version = NULL WHERE file_id = 1")
    cat.close()


def test_the_files_of_a_held_photo_are_found_by_index(catalog: Catalog) -> None:
    """Notices, Put them back and Empty ask for one photo at a time."""
    plan = catalog.conn.execute(
        "EXPLAIN QUERY PLAN SELECT file_id FROM batch_files WHERE batch_id = ? AND photo_id = ?",
        (1, 1),
    ).fetchone()
    assert "batch_files_photo (batch_id=? AND photo_id=?)" in plan["detail"]


# --- Preferences ----------------------------------------------------------------------------


def test_preferences_are_kept(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    cat = Catalog(path)
    assert preferences.load(cat) == preferences.Preferences(theme="system")
    preferences.save(cat, preferences.Preferences(theme="light"))
    preferences.save(cat, preferences.Preferences(theme="dark"))
    cat.close()
    cat = Catalog(path)
    assert preferences.load(cat) == preferences.Preferences(theme="dark")
    cat.close()


@pytest.mark.parametrize("value", ["", "Dark", "sepia"])
def test_an_unknown_preference_is_the_default(catalog: Catalog, value: str) -> None:
    """A newer Culler may have saved it."""
    with catalog.write() as conn:
        conn.execute("INSERT INTO preferences VALUES ('theme', ?), ('later', 'x')", (value,))
    assert preferences.load(catalog) == preferences.Preferences()
    preferences.save(catalog, preferences.Preferences(theme="light"))
    assert preferences.load(catalog) == preferences.Preferences(theme="light")
    kept = catalog.conn.execute("SELECT value FROM preferences WHERE key = 'later'").fetchone()
    assert kept[0] == "x"


@pytest.mark.parametrize("stored", ["CAST(x'ff' AS TEXT)", "x'ff'", "5"])
def test_a_preference_that_isnt_text_is_the_default(catalog: Catalog, stored: str) -> None:
    with catalog.write() as conn:
        conn.execute(f"INSERT INTO preferences VALUES ('theme', {stored})")
    assert preferences.load(catalog) == preferences.Preferences()


# --- Connections of threads that have ended -------------------------------------------------


def _in_thread(call: Callable[[], object]) -> None:
    thread = threading.Thread(target=call)
    thread.start()
    thread.join(30)
    assert not thread.is_alive()


def test_connections_stay_few_over_many_short_threads(catalog: Catalog) -> None:
    opened: list[sqlite3.Connection] = []
    most = 0
    for _ in range(50):
        _in_thread(lambda: opened.append(catalog.conn))
        most = max(most, len(catalog._all))
    assert most <= 2  # this thread's, and that of the last one to end
    for conn in opened[:-1]:  # closed, not just forgotten
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")
    assert catalog.conn.execute("SELECT 1").fetchone()[0] == 1


def test_a_live_threads_connection_is_never_closed(catalog: Catalog) -> None:
    opened, finish = threading.Event(), threading.Event()
    answers: list[int] = []

    def live() -> None:
        conn = catalog.conn
        opened.set()
        assert finish.wait(30)
        assert catalog.conn is conn
        answers.append(conn.execute("SELECT 1").fetchone()[0])

    thread = threading.Thread(target=live)
    thread.start()
    assert opened.wait(30)
    for _ in range(5):
        _in_thread(lambda: catalog.conn)
    finish.set()
    thread.join(30)
    assert answers == [1]


def test_threads_may_open_at_once_while_others_end(catalog: Catalog) -> None:
    errors: list[BaseException] = []
    count = 12

    def use(together: threading.Barrier) -> None:
        try:
            together.wait(30)
            for _ in range(5):
                assert catalog.conn.execute("SELECT count(*) FROM libraries").fetchone()[0] == 0
        except BaseException as exc:
            errors.append(exc)

    for _ in range(10):
        together = threading.Barrier(count)
        threads = [threading.Thread(target=use, args=(together,)) for _ in range(count)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
    assert errors == []
    _in_thread(lambda: catalog.conn)
    assert len(catalog._all) <= 2
