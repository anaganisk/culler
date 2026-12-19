"""A big batch in the Holding area: notices and Put them back, with every file on disk.

Run with `uv run pytest -m slow -s tests/test_safety_bench.py`.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from culler.catalog.db import Catalog
from culler.safety import holding
from culler.safety.checks import HOLDING_DIR
from culler.safety.holding import put_back
from culler.safety.move import recover_interrupted
from culler.safety.notices import notices
from culler.safety.returned import pair
from tests import held_library
from tests.bench import limit
from tests.fixtures import assert_in_temp
from tests.held_library import HeldLibrary

small = held_library.small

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
    print(f"limit {limit(5.0):.1f}s")
    assert looked < limit(5.0)


@pytest.mark.slow
def test_pairing_2000_stems_that_two_photos_share(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One folder with 2,000 JPEGs and a PNG beside each: the JPEGs go and come back."""
    stems = 2_000
    small.path("a").mkdir()
    for n in range(stems):
        for ext in ("jpg", "png"):
            small.path(f"a/I{n}.{ext}").write_bytes(f"{n}{ext}".encode())
    small.scan()
    before = small.rows()["photos"]
    jpegs = [small.photo(f"a/I{n}.jpg") for n in range(stems)]
    batch = small.hold(*jpegs)
    took = 0.0

    def timed(*args: Any, **kwargs: Any) -> None:
        nonlocal took
        start = time.perf_counter()
        pair(*args, **kwargs)
        took = time.perf_counter() - start

    monkeypatch.setattr(holding, "pair", timed)
    start = time.perf_counter()
    assert len(put_back(small.cat, batch).restored) == stems
    put = time.perf_counter() - start
    print(f"\n{stems} stems shared by two photos: pairing {took:.2f}s, put_back {put:.2f}s")
    assert [r[:5] for r in small.rows()["photos"]] == [r[:5] for r in before]
    print(f"limit {limit(2.0):.1f}s")
    assert took < limit(2.0)

    # Moved back by hand from a batch that was cut short: recovery returns them.
    batch = small.hold(*jpegs)
    small.back_by_hand(batch, *(f"a/I{n}.jpg" for n in range(stems)))
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (batch,))
    start = time.perf_counter()
    assert recover_interrupted(small.cat, small.lib) == []
    recovered = time.perf_counter() - start
    print(f"{stems} stems shared by two photos: recovery {recovered:.2f}s")
    assert [r[:5] for r in small.rows()["photos"]] == [r[:5] for r in before]
    print(f"limit {limit(2.0):.1f}s")
    assert recovered < limit(2.0)
