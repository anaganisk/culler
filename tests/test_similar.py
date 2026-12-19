"""Lookalike links: chunked all-pairs pHash search."""

from __future__ import annotations

import random
import time

import pytest

from culler.group.similar import lookalike_pairs
from tests.bench import limit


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
    near = [_flip(h, rng.sample(range(64), rng.randint(1, 10))) for h in base[:50]]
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


def test_duplicates_collapse_to_a_chain() -> None:
    h = 0x1234_5678_9ABC_DEF0
    near = _flip(h, [0, 1, 2])
    got = lookalike_pairs([5, 3, 9, 20], [h, h, h, near])
    assert got == [(3, 5, 0), (3, 20, 3), (5, 9, 0)]


def test_neighbour_cap_keeps_everyone_connected() -> None:
    rng = random.Random(2)
    base = rng.getrandbits(64)
    hashes = [base]
    while len(hashes) < 300:
        h = _flip(base, rng.sample(range(10), rng.randint(1, 4)))
        if h not in hashes:
            hashes.append(h)
    ids = list(range(300))
    got = lookalike_pairs(ids, hashes, max_neighbours=10, block=64)
    assert len(got) <= 300 * 10
    assert all(a < b for a, b, _ in got)
    seen = {i for a, b, _ in got for i in (a, b)}
    assert seen == set(ids)
    parent = list(ids)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _ in got:
        parent[find(a)] = find(b)
    assert len({find(i) for i in ids}) == 1


def test_many_identical_hashes_stay_bounded() -> None:
    got = lookalike_pairs(list(range(5_000)), [42] * 5_000)
    assert len(got) == 4_999
    assert all(d == 0 for _, _, d in got)


@pytest.mark.slow
def test_20k_under_budget() -> None:
    rng = random.Random(1)
    hashes = [rng.getrandbits(64) for _ in range(20_000)]
    ids = list(range(len(hashes)))
    start = time.perf_counter()
    lookalike_pairs(ids, hashes)
    elapsed = time.perf_counter() - start
    print(f"\n20k lookalike search: {elapsed:.2f}s")
    print(f"limit {limit(5.0):.1f}s")
    assert elapsed < limit(5.0)
