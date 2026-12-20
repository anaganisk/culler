"""Embed benchmarks: memory stays flat, decoding keeps up with Core ML, and how fast the
spawned process goes. They use the tiny model and seeded thumbnails (no analysis). The speed
estimate for the real model is in the Phase 7c notes in docs/DECISIONS.md."""

from __future__ import annotations

import sys
import time
import tracemalloc
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from culler.ai import models
from culler.ai.embedder import prepare
from culler.ai.engine import Engine, InlineEngine, SpawnedEngine
from culler.analyze.embed import DECODERS, embed_library, embed_pending
from culler.catalog.db import Catalog
from tests.bench import limit
from tests.fixtures import assert_in_temp
from tests.fixtures.thumbs import install_tiny, seed_thumbnails

pytest.importorskip("onnxruntime")

CORE_ML_RATE = 133  # photos/s the real model reaches on Core ML (measured in the plan)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "home"
    monkeypatch.setenv("CULLER_HOME", str(path))
    monkeypatch.setattr(models, "DEFAULT", install_tiny(path))
    return path


def _seeded(tmp_path: Path, name: str, n: int) -> tuple[Catalog, int, Path]:
    assert_in_temp(tmp_path)
    cache = tmp_path / f"cache-{name}"
    cat = Catalog(tmp_path / f"catalog-{name}.sqlite")
    lib = seed_thumbnails(cat, tmp_path / f"lib-{name}", cache, n)
    return cat, lib, cache


def _inline(model: Path, home: Path) -> Engine:
    return InlineEngine(model, home)


def _run(
    tmp_path: Path, home: Path, n: int, make: Callable[[Path, Path], Engine], *, trace: bool
) -> tuple[int, float, float]:
    """Embed `n` seeded photos. Returns (peak bytes if `trace`, seconds, seconds to start)."""
    cat, lib, cache = _seeded(tmp_path, f"{n}-{make.__name__}", n)
    started: list[float] = []

    def timed(model: Path, h: Path) -> Engine:
        eng = make(model, h)
        real = eng.start

        def start(stop):  # type: ignore[no-untyped-def]
            t = time.perf_counter()
            try:
                return real(stop)
            finally:
                started.append(time.perf_counter() - t)

        eng.start = start  # type: ignore[method-assign]
        return eng

    try:
        if trace:
            tracemalloc.start()
        t0 = time.perf_counter()
        try:
            report = embed_library(cat, lib, home=home, cache=cache, engine=timed)
            seconds = time.perf_counter() - t0
            peak = tracemalloc.get_traced_memory()[1] if trace else 0
        finally:
            if trace:
                tracemalloc.stop()
        assert report.embedded == n and report.skipped is None
    finally:
        cat.close()
    return peak, seconds, started[0]


def _spawned(model: Path, home: Path) -> Engine:
    return SpawnedEngine(model, home)


def test_embed_memory_flat_small(tmp_path: Path, home: Path) -> None:
    peak_small, _, _ = _run(tmp_path, home, 300, _inline, trace=True)
    peak_large, _, _ = _run(tmp_path, home, 1_200, _inline, trace=True)
    assert peak_large < 1.5 * peak_small + 2_000_000


def test_prepare_keeps_up_with_core_ml(tmp_path: Path) -> None:
    cat, _, cache = _seeded(tmp_path, "prep", 600)
    try:
        paths = sorted(cache.rglob("*.jpg"))
        assert len(paths) == 600
        t0 = time.perf_counter()
        with ThreadPoolExecutor(DECODERS) as pool:
            list(pool.map(prepare, paths))
        seconds = time.perf_counter() - t0
    finally:
        cat.close()
    print(f"\nprepare: {len(paths) / seconds:.0f} thumbnails/s with {DECODERS} threads")
    assert seconds <= limit(600 / (2 * CORE_ML_RATE))


def test_embed_throughput_tiny(tmp_path: Path, home: Path) -> None:
    n = 2_000
    _, seconds, start = _run(tmp_path, home, n, _spawned, trace=False)
    print(f"\nspawned, tiny model: {n / seconds:.0f} photos/s, start {start:.1f}s, {seconds:.1f}s")
    assert seconds <= limit(n / 150 + 10)


def _stat_pass(tmp_path: Path, n: int) -> float:
    """Seconds `embed_pending` takes to stat `n` seeded thumbnails (the cache is warm: the
    files were just written), and the figure scaled to 100k is printed."""
    cat, lib, cache = _seeded(tmp_path, f"stat{n}", n)
    try:
        t0 = time.perf_counter()
        pending = embed_pending(cat.conn, lib, models.DEFAULT, cache)
        seconds = time.perf_counter() - t0
    finally:
        cat.close()
    assert pending == n
    print(
        f"\nstat pass (warm cache): {seconds:.2f}s for {n} ({seconds / n * 100_000:.1f}s per 100k)"
    )
    return seconds


def test_stat_pass_time_per_100k(tmp_path: Path, home: Path) -> None:
    """`embed_pending` stats every to-do thumbnail before a process starts. 2k here; the 20k
    version is `slow`. The per-100k figure is warm-cache (a cold disk is slower)."""
    assert _stat_pass(tmp_path, 2_000) <= limit(1.0)


@pytest.mark.slow
def test_stat_pass_20k(tmp_path: Path, home: Path) -> None:
    assert _stat_pass(tmp_path, 20_000) <= limit(10.0)


def _child_peak_rss() -> int | None:
    """The largest peak RSS (bytes on macOS, KB on Linux; only ratios are used) of any child
    process of this one that has been waited for. None on Windows, where it isn't measured."""
    if sys.platform == "win32":
        return None
    import resource

    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss


@pytest.mark.slow
def test_embed_20k(tmp_path: Path, home: Path) -> None:
    """tracemalloc sees only this process (the step's own memory). The embed process's memory
    is its peak RSS from getrusage(RUSAGE_CHILDREN), a running maximum over children already
    joined, so the 20k run raises it only if that child used more than the 2k one did. It isn't
    measured on Windows."""
    peak_small, secs_small, _ = _run(tmp_path, home, 2_000, _spawned, trace=True)
    rss_small = _child_peak_rss()
    peak_large, secs_large, start = _run(tmp_path, home, 20_000, _spawned, trace=True)
    rss_large = _child_peak_rss()
    rss = "n/a" if rss_small is None or rss_large is None else f"{rss_small} -> {rss_large}"
    print(
        f"\n2k: peak {peak_small / 1e6:.1f} MB, {2_000 / secs_small:.0f} photos/s; "
        f"20k: peak {peak_large / 1e6:.1f} MB, {20_000 / secs_large:.0f} photos/s "
        f"(start {start:.1f}s); embed process peak RSS {rss}"
    )
    assert peak_large < 1.5 * peak_small + 5_000_000
    if rss_small is not None and rss_large is not None:
        assert rss_large < 1.25 * rss_small
