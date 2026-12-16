"""Lookalike links: chunked all-pairs pHash search."""

from __future__ import annotations

import random
import time

import pytest

from culler.group.similar import lookalike_pairs


def _brute(ids: list[int], hashes: list[int], max_distance: int) -> list[tuple[int, int, int]]:
    out: list[tuple[int, int, int]] = []
    for i in range(len(ids)):
        for j in range(i + 1, len(ids)):
            d = (hashes[i] ^ hashes[j]).bit_count()
            if d <= max_distance:
                a, b = sorted((ids[i], ids[j]))
                out.append((a, b, d))
    return sorted(out)


def _flip(value: int, bits: list[int]) -> int:
    for b in bits:
        value ^= 1 << b
    return value


@pytest.mark.parametrize("block", [1, 7, 64, 2048])
def test_matches_brute_force(block: int) -> None:
    rng = random.Random(0)
    base = [rng.getrandbits(64) for _ in range(500)]
    near = [_flip(h, rng.sample(range(64), rng.randint(0, 10))) for h in base[:50]]
    hashes = base + near
    ids = list(range(1000, 1000 + len(hashes)))
    got = lookalike_pairs(ids, hashes, max_distance=8, block=block)
    assert sorted(got) == _brute(ids, hashes, 8)
    assert got, "the fixture should contain at least one lookalike pair"
    assert all(a < b for a, b, _ in got)
    assert len({(a, b) for a, b, _ in got}) == len(got)


def test_empty_and_single() -> None:
    assert lookalike_pairs([], []) == []
    assert lookalike_pairs([1], [2**63 + 5]) == []


def test_boundary_is_inclusive_at_eight() -> None:
    base = 0xFFFF_0000_FFFF_0000
    eight = _flip(base, list(range(8)))
    nine = _flip(base, list(range(9)))
    got = lookalike_pairs([1, 2, 3], [base, eight, nine], max_distance=8)
    assert (1, 2, 8) in got
    assert not any(a == 1 and b == 3 for a, b, _ in got)


def test_high_bit_hashes_and_id_order() -> None:
    top = 2**64 - 1
    got = lookalike_pairs([9, 4], [top, top - 1])
    assert got == [(4, 9, 1)]


@pytest.mark.slow
def test_20k_under_budget() -> None:
    rng = random.Random(1)
    hashes = [rng.getrandbits(64) for _ in range(20_000)]
    ids = list(range(len(hashes)))
    start = time.perf_counter()
    lookalike_pairs(ids, hashes)
    elapsed = time.perf_counter() - start
    print(f"\n20k lookalike search: {elapsed:.2f}s")
    assert elapsed < 5.0
