"""Phase 2 done-when: memory stays flat while analysing a big library.

tracemalloc sees Python-heap allocations in this process (analysis runs in-process with
workers=0), which is what catches per-item accumulation. The 20k version is `slow`.
"""

from __future__ import annotations

import time
import tracemalloc
from pathlib import Path

import pytest

from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.scan.scanner import add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.library import build_stub_library


def _peak_bytes(tmp_path: Path, n: int) -> tuple[int, float]:
    """Build an n-photo library with its own catalog, analyse it, return (peak, seconds)."""
    assert_in_temp(tmp_path)
    stub = build_stub_library(tmp_path / f"lib{n}", n, real_jpegs=True)
    cat = Catalog(tmp_path / f"catalog{n}.sqlite")
    try:
        lib = add_library(cat, Path(stub.root))
        scan_library(cat, lib)
        tracemalloc.start()
        start = time.perf_counter()
        try:
            analyze_library(cat, lib, workers=0)
            elapsed = time.perf_counter() - start
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
    finally:
        cat.close()
    return peak, elapsed


def test_memory_flat_small(tmp_path: Path) -> None:
    peak_small, _ = _peak_bytes(tmp_path, 300)
    peak_large, _ = _peak_bytes(tmp_path, 1_200)
    assert peak_large < 1.5 * peak_small + 2_000_000


@pytest.mark.slow
def test_memory_flat_20k(tmp_path: Path) -> None:
    peak_small, secs_small = _peak_bytes(tmp_path, 2_000)
    peak_large, secs_large = _peak_bytes(tmp_path, 20_000)
    print(
        f"\n2k: peak {peak_small / 1e6:.1f} MB in {secs_small:.1f}s; "
        f"20k: peak {peak_large / 1e6:.1f} MB in {secs_large:.1f}s"
    )
    assert peak_large < 1.5 * peak_small + 5_000_000
