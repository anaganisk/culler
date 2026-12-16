from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

import pytest

from culler.catalog.db import Catalog, CatalogTooNewError
from culler.catalog.migrations import LATEST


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


def test_upgrade_from_v2_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "c.sqlite"
    cat = Catalog(path)
    with cat.write() as conn:
        conn.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 1.0)")
        for table in ("stack_members", "stacks", "copy_members", "copy_sets"):
            conn.execute(f"DROP TABLE {table}")
        conn.execute("PRAGMA user_version = 2")
    cat.close()
    cat = Catalog(path)
    assert cat.version == 3
    assert cat.conn.execute("SELECT root FROM libraries").fetchone()[0] == "/x"
    cat.close()
