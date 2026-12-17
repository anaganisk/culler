from __future__ import annotations

import sqlite3

import pytest

from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, NONE, SET_ASIDE, set_aside_ids, set_flag


def seed(cat: Catalog, n: int = 4) -> int:
    with cat.write() as conn:
        conn.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 1.0)")
        for i in range(n):
            conn.execute(
                "INSERT INTO photos (library_id, folder, key) VALUES (1, '', ?)", (f"k{i}",)
            )
    return 1


def flags(cat: Catalog) -> list[int]:
    return [int(r[0]) for r in cat.conn.execute("SELECT flag FROM photos ORDER BY id")]


def test_set_and_clear(catalog: Catalog) -> None:
    seed(catalog)
    assert set_flag(catalog, [1, 2], SET_ASIDE) == 2
    assert set_flag(catalog, [3], KEEP) == 1
    assert flags(catalog) == [-1, -1, 1, 0]
    assert set_flag(catalog, [1, 3], NONE) == 2
    assert flags(catalog) == [0, -1, 0, 0]


def test_set_flag_rejects_a_bad_flag(catalog: Catalog) -> None:
    seed(catalog)
    with pytest.raises(ValueError):
        set_flag(catalog, [1], 2)
    assert flags(catalog) == [0, 0, 0, 0]


def test_database_rejects_a_bad_flag(catalog: Catalog) -> None:
    seed(catalog)
    with pytest.raises(sqlite3.IntegrityError), catalog.write() as conn:
        conn.execute("UPDATE photos SET flag = 5 WHERE id = 1")


def test_set_aside_ids_skips_missing_and_held(catalog: Catalog) -> None:
    lib = seed(catalog, 5)
    set_flag(catalog, [5, 4, 3, 2, 1], SET_ASIDE)
    set_flag(catalog, [], SET_ASIDE)
    with catalog.write() as conn:
        conn.execute("UPDATE photos SET status = 'missing' WHERE id = 2")
        conn.execute(
            "INSERT INTO batches (id, library_id, folder, created_at, state) "
            "VALUES (1, 1, 'b', 1.0, 'held')"
        )
        conn.execute("UPDATE photos SET held_batch_id = 1 WHERE id = 3")
    assert set_aside_ids(catalog.conn, lib) == [1, 4, 5]
