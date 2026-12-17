from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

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
    ids: list[int] = []

    def grab() -> None:
        ids.append(id(catalog.conn))
        assert catalog.conn is catalog.conn

    threads = [threading.Thread(target=grab) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(ids)) == 4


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
    assert cat.version == LATEST == 4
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
    assert cat.version == 4
    assert cat.conn.execute("SELECT root FROM libraries").fetchone()[0] == "/x"
    cat.close()


def test_v3_catalog_upgrades_to_v4_and_keeps_data(tmp_path: Path) -> None:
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
    assert cat.version == LATEST == 4
    row = cat.conn.execute("SELECT key, flag, held_batch_id FROM photos").fetchone()
    assert tuple(row) == ("a", 0, None)
    for table in ("batches", "batch_files", "removal_plans", "removal_plan_photos"):
        assert cat.conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
    cat.close()
