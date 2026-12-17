"""A big batch in the Holding area: notices and Put them back, with every file on disk.

Run with `uv run pytest -m slow -s tests/test_safety_bench.py`.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from culler.catalog.db import Catalog
from culler.safety.checks import HOLDING_DIR
from culler.safety.holding import put_back
from culler.safety.notices import notices
from tests.fixtures import assert_in_temp

BATCH = 1


def _held_photos(root: Path, catalog: Catalog, count: int) -> int:
    """A library whose only batch holds `count` RAW+JPEG photos, 100 to a folder."""
    assert_in_temp(root)
    root.mkdir()
    root = root.resolve()
    batch_dir = root / HOLDING_DIR / "big"
    with catalog.write() as conn:
        library = conn.execute(
            "INSERT INTO libraries (root, added_at) VALUES (?, 1)", (str(root),)
        ).lastrowid
        conn.execute("INSERT INTO batches VALUES (?, ?, 'big', 1, 1, 'held')", (BATCH, library))
        for n in range(1, count + 1):
            folder, key = f"day {n // 100:03d}", f"IMG_{n:05d}"
            (batch_dir / folder).mkdir(parents=True, exist_ok=True)
            conn.execute(
                "INSERT INTO photos (id, library_id, folder, key, flag, held_batch_id) "
                "VALUES (?, ?, ?, ?, -1, ?)",
                (n, library, folder, key, BATCH),
            )
            for ext, role in ((".CR3", "raw"), (".JPG", "jpeg")):
                rel = f"{folder}/{key}{ext}"
                path = batch_dir / rel
                path.write_bytes(b"photo")
                mtime_ns = path.stat().st_mtime_ns
                file_id = conn.execute(
                    "INSERT INTO files (library_id, photo_id, rel_path, role, size, mtime_ns) "
                    "VALUES (?, ?, ?, ?, 5, ?)",
                    (library, n, rel, role, mtime_ns),
                ).lastrowid
                conn.execute(
                    "INSERT INTO batch_files VALUES (?, ?, ?, ?, 5, ?, 1)",
                    (BATCH, n, file_id, rel, mtime_ns),
                )
    assert library is not None
    return library


@pytest.mark.slow
def test_notices_and_put_back_for_10k_held_photos(tmp_path: Path, catalog: Catalog) -> None:
    count = 10_000
    root = tmp_path / "Photos"
    library = _held_photos(root, catalog, count)
    start = time.perf_counter()
    found = notices(catalog, library)
    looked = time.perf_counter() - start
    start = time.perf_counter()
    result = put_back(catalog, BATCH)
    put = time.perf_counter() - start
    print(f"\n{count} held RAW+JPEG photos: notices {looked:.2f}s, put_back {put:.2f}s")
    assert found == []
    assert (len(result.restored), result.not_restored) == (count, [])
    assert len(list(root.glob("day */*"))) == 2 * count
    # 9.9 s without the index on batch_files, 3.3 s with it. What is left is looking at each file
    # on disk, and at every folder above it for links, as the safety rules need.
    assert looked < 5.0
