"""The cosine search over the embedding vectors, and the thresholds kept in one place."""

from __future__ import annotations

import ast
import inspect
import os
import time
import tracemalloc
from pathlib import Path

import numpy as np
import numpy.typing as npt
import pytest

from culler.group import bursts, similar, thresholds
from culler.group.thresholds import LOOK_COSINE, NEIGHBOURS
from culler.group.vectors import COSINE_STEP, Vectors, cosine_pairs, cosine_rank
from tests.bench import limit
from tests.fixtures.vectors import near, unit


def _vectors(matrix: npt.NDArray[np.float16], first_id: int = 1000) -> Vectors:
    ids = np.arange(first_id, first_id + len(matrix), dtype=np.int64)
    return Vectors(photo_ids=ids, matrix=matrix)


def _dot(a: npt.NDArray[np.float16], b: npt.NDArray[np.float16]) -> np.float32:
    return np.float32(np.dot(a.astype(np.float32), b.astype(np.float32)))


def _brute(v: Vectors, min_cosine: float) -> dict[tuple[int, int], float]:
    m = v.matrix.astype(np.float32)
    out: dict[tuple[int, int], float] = {}
    for i in range(len(m)):
        for j in range(i + 1, len(m)):
            d = np.float32(np.dot(m[i], m[j]))
            if d >= min_cosine:
                out[(int(v.photo_ids[i]), int(v.photo_ids[j]))] = min(float(d), 1.0)
    return out


def _clusters(rng: np.random.Generator) -> npt.NDArray[np.float16]:
    """300 rows: 30 clusters of 6 around a centre at cosines from 0.85 to 0.99, plus noise."""
    rows: list[npt.NDArray[np.float16]] = []
    for centre in unit(rng, 30):
        rows.append(centre)
        rows.extend(near(centre, float(rng.uniform(0.85, 0.99)), rng) for _ in range(5))
    rows.extend(unit(rng, 300 - len(rows)))
    matrix = np.stack(rows)
    return matrix[rng.permutation(len(matrix))]


@pytest.mark.parametrize("block", [1, 7, 64, 2048])
def test_matches_brute_force(block: int) -> None:
    v = _vectors(_clusters(np.random.default_rng(0)))
    want = _brute(v, 0.88)
    got = cosine_pairs(v, min_cosine=0.88, block=block)
    assert want, "the fixture should contain pairs above the threshold"
    assert [(a, b) for a, b, _ in got] == sorted(want)
    for a, b, c in got:
        assert c == pytest.approx(want[(a, b)], abs=1e-6)


def _pick(
    base: npt.NDArray[np.float16], lo: float, hi: float, rng: np.random.Generator
) -> npt.NDArray[np.float16]:
    """A vector whose float32 dot with `base` (over the float16 rows) is in [lo, hi)."""
    for _ in range(10_000):
        cand = near(base, float(rng.uniform(lo - 0.0005, hi + 0.0005)), rng)
        d = _dot(base, cand)
        if lo <= d < hi:
            return cand
    raise AssertionError("no vector found in the range")


def test_threshold_is_inclusive() -> None:
    rng = np.random.default_rng(3)
    base = unit(rng, 1)[0]
    above = _pick(base, 0.88, 0.8801, rng)
    below = _pick(base, 0.8799, 0.88, rng)
    assert _dot(base, above) >= 0.88 > _dot(base, below)
    v = _vectors(np.stack([base, above, below]), first_id=1)
    got = cosine_pairs(v, min_cosine=0.88)
    assert [(a, b) for a, b, _ in got] == [(1, 2)]
    assert got[0][2] == pytest.approx(float(_dot(base, above)), abs=1e-6)


def test_cosine_rank_ignores_blas_noise() -> None:
    # two BLAS kernels gave these for the same two identical float16 rows
    noisy = cosine_rank(np.array([0.99999726, 0.9999974], dtype=np.float32))
    assert noisy[0] == noisy[1]
    steps = np.array([1.0, 1.0 - 3 * COSINE_STEP, 1.0 - 4 * COSINE_STEP, 1.0001, 0.9], np.float32)
    assert cosine_rank(steps).tolist() == [0, 3, 4, 0, round(0.1 / COSINE_STEP)]


def test_empty_single_and_zero_hits() -> None:
    rng = np.random.default_rng(4)
    assert cosine_pairs(Vectors.empty()) == []
    assert cosine_pairs(_vectors(unit(rng, 1))) == []
    assert cosine_pairs(_vectors(unit(rng, 500)), block=64) == []


def test_neighbour_cap_keeps_everyone_connected() -> None:
    rng = np.random.default_rng(5)
    base = unit(rng, 1)[0]
    matrix = np.stack([base] + [near(base, 0.99, rng) for _ in range(119)])
    v = _vectors(matrix, first_id=0)
    got = cosine_pairs(v, block=32)
    assert len(got) <= 120 + 120 * NEIGHBOURS
    assert all(a < b for a, b, _ in got)
    assert len({(a, b) for a, b, _ in got}) == len(got)
    ids = list(range(120))
    assert {i for a, b, _ in got for i in (a, b)} == set(ids)
    parent = list(ids)

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, _ in got:
        parent[find(a)] = find(b)
    assert len({find(i) for i in ids}) == 1


def test_identical_vectors_stay_bounded() -> None:
    # entries of +-13/256: every partial sum of the dot is exact in float32, so all scores
    # tie on any BLAS, whatever its summation order
    signs = np.random.default_rng(6).choice([-1.0, 1.0], size=384)
    row = (signs * 13 / 256).astype(np.float16)
    v = _vectors(np.tile(row, (3_000, 1)), first_id=0)
    got = cosine_pairs(v)
    assert 0 < len(got) <= 3_000 * NEIGHBOURS
    assert all(a < b for a, b, _ in got)
    assert len({(a, b) for a, b, _ in got}) == len(got)
    assert got == sorted(got)
    # ties go to the lowest ids: each photo keeps the 50 lowest others, so photos 0..50
    # link among themselves and every later photo links to 0..49
    k = NEIGHBOURS
    assert len(got) == (k + 1) * k // 2 + (3_000 - k - 1) * k
    assert [a for a, b, _ in got if b == 2_999] == list(range(k))
    assert {c for _, _, c in got} == {384 * 169 / 65536}  # exact: 1 - 5/512
    assert got == cosine_pairs(v, block=700)


def test_cosine_lookup() -> None:
    rng = np.random.default_rng(7)
    matrix = unit(rng, 20)
    v = _vectors(matrix, first_id=10)
    assert len(v) == 20
    assert len(Vectors.empty()) == 0
    assert v.cosine(12, 25) == pytest.approx(float(_dot(matrix[2], matrix[15])), abs=1e-6)
    assert v.cosine(10, 10) == pytest.approx(float(_dot(matrix[0], matrix[0])), abs=1e-6)
    assert v.cosine(12, 999) is None
    assert v.cosine(5, 12) is None
    pairs = [(12, 25), (999, 12), (29, 10), (11, 11), (30, 10)]
    assert v.cosines(pairs) == [v.cosine(a, b) for a, b in pairs]
    assert v.cosines([]) == []
    assert Vectors.empty().cosine(1, 2) is None


def test_vectors_reject_unsorted_or_mismatched() -> None:
    m = unit(np.random.default_rng(8), 3)
    with pytest.raises(ValueError):
        Vectors(photo_ids=np.array([3, 1, 2], dtype=np.int64), matrix=m)
    with pytest.raises(ValueError):
        Vectors(photo_ids=np.array([1, 2], dtype=np.int64), matrix=m)


def _default(fn: object, name: str) -> object:
    assert callable(fn)
    return inspect.signature(fn).parameters[name].default


def test_constants_in_one_place() -> None:
    assert _default(similar.lookalike_pairs, "max_distance") == thresholds.LOOK_DISTANCE
    assert _default(similar.lookalike_pairs, "max_neighbours") == thresholds.NEIGHBOURS
    assert _default(bursts.burst_pairs, "max_gap_s") == thresholds.BURST_GAP_S
    assert _default(bursts.burst_pairs, "max_distance") == thresholds.BURST_DISTANCE
    assert _default(cosine_pairs, "min_cosine") == LOOK_COSINE
    assert _default(cosine_pairs, "max_neighbours") == thresholds.NEIGHBOURS
    assert (thresholds.LOOK_COSINE, thresholds.BURST_COSINE, thresholds.VETO_COSINE) == (
        0.88,
        0.85,
        0.75,
    )
    assert (thresholds.LOOK_DISTANCE, thresholds.BURST_DISTANCE) == (8, 16)
    assert (thresholds.BURST_GAP_S, thresholds.NEIGHBOURS) == (2.0, 50)

    group_dir = Path(thresholds.__file__).parent
    found: list[str] = []
    for path in sorted(group_dir.glob("*.py")):
        if path.name == "thresholds.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Constant)
                and isinstance(node.value, float)
                and node.value in (0.88, 0.85, 0.75)
            ):
                found.append(f"{path.name}:{node.lineno}")
    assert found == []


def _bursts_and_noise(
    rng: np.random.Generator, bursts: int, noise: int, size: int = 5
) -> npt.NDArray[np.float16]:
    """`bursts` groups of `size` vectors at cosine about 0.95 to their first, then `noise`
    random ones, shuffled. Random 384-d vectors are nearly orthogonal, so this is the
    realistic, clustered case: a few hundred thousand pairs at most, not the dense worst case
    (copies or flat frames, where every vector is close to many others and the top-50 bound
    can make millions of pairs and far more memory)."""
    rows: list[npt.NDArray[np.float16]] = []
    for centre in unit(rng, bursts):
        rows.append(centre)
        rows.extend(near(centre, 0.95, rng) for _ in range(size - 1))
    rows.extend(unit(rng, noise))
    matrix = np.stack(rows)
    return matrix[rng.permutation(len(matrix))]


def _found_all_bursts(got: list[tuple[int, int, float]], bursts: int, size: int = 5) -> None:
    # every burst of 5 has at least its 4 links to the first member above the threshold
    assert len(got) >= bursts * (size - 1)


def test_cosine_search_2k() -> None:
    v = _vectors(_bursts_and_noise(np.random.default_rng(2), 100, 1500))
    start = time.perf_counter()
    got = cosine_pairs(v)
    elapsed = time.perf_counter() - start
    print(f"\ncosine_pairs on 2,000 vectors: {elapsed:.3f} s, {len(got)} pairs")
    _found_all_bursts(got, 100)
    assert elapsed < limit(3.0)


@pytest.mark.slow
def test_cosine_search_20k() -> None:
    """2,000 bursts of 5 at cosine about 0.95 plus 10,000 random vectors (clustered)."""
    v = _vectors(_bursts_and_noise(np.random.default_rng(20), 2000, 10_000))
    start = time.perf_counter()
    got = cosine_pairs(v)
    elapsed = time.perf_counter() - start
    print(f"\ncosine_pairs on 20,000 vectors: {elapsed:.2f} s, {len(got)} pairs")
    _found_all_bursts(got, 2000)
    assert elapsed < limit(15.0)


@pytest.mark.slow
@pytest.mark.skipif(
    bool(os.environ.get("CI")), reason="owner decision: the 100k benchmark is skipped in CI"
)
def test_cosine_search_100k() -> None:
    """100,000 vectors: 10,000 bursts of 5 at cosine about 0.95 plus 50,000 random ones.

    This is the clustered, realistic distribution. It is not the dense worst case: a library
    where most photos are near-copies of each other can make about 5 million pairs, and
    the memory bound below then no longer holds. The time limit is only a hang guard; the
    memory bound is the point (matrix + top-50 state + 96 MB of working space)."""
    n = 100_000
    v = _vectors(_bursts_and_noise(np.random.default_rng(100), 10_000, 50_000))
    assert len(v) == n
    tracemalloc.start()
    start = time.perf_counter()
    try:
        got = cosine_pairs(v)
        elapsed = time.perf_counter() - start
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    bound = n * 384 * 2 + n * 50 * 8 + 96 * 1024 * 1024
    print(
        f"\ncosine_pairs on {n:,} vectors: {elapsed:.1f} s, {len(got)} pairs, "
        f"peak {peak / 2**20:.0f} MB (bound {bound / 2**20:.0f} MB)"
    )
    _found_all_bursts(got, 10_000)
    assert peak < bound
    assert elapsed < limit(180.0)
