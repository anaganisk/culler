"""Phase 1 done-when: re-scanning an unchanged 20k-file library takes < 5 s and reads no photo data.

Run with `uv run pytest -m slow`. A 2k-file version runs in the default suite as a guard.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from culler.catalog.db import Catalog
from culler.scan.scanner import add_library, scan_library
from tests.bench import limit
from tests.fixtures import assert_in_temp
from tests.fixtures.library import build_stub_library


def _rescan_seconds(tmp_path: Path, catalog: Catalog, n: int) -> float:
    assert_in_temp(tmp_path)
    stub = build_stub_library(tmp_path / "lib", n)
    lib = add_library(catalog, Path(stub.root))
    first = scan_library(catalog, lib)
    assert first.new == len(stub.files)
    start = time.perf_counter()
    again = scan_library(catalog, lib)
    elapsed = time.perf_counter() - start
    assert again.unchanged == len(stub.files)
    assert (again.new, again.changed, again.missing) == (0, 0, 0)
    return elapsed


def test_rescan_2k_is_quick(tmp_path: Path, catalog: Catalog) -> None:
    assert _rescan_seconds(tmp_path, catalog, 2_000) < limit(1.0)


@pytest.mark.slow
def test_rescan_20k_under_5s(tmp_path: Path, catalog: Catalog) -> None:
    elapsed = _rescan_seconds(tmp_path, catalog, 20_000)
    print(f"\nrescan of 20k unchanged files: {elapsed:.2f}s")
    print(f"limit {limit(5.0):.1f}s")
    assert elapsed < limit(5.0)
