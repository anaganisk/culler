"""Lookalike links: pairs of photos whose 64-bit perceptual hashes are close.

This is a deliberate all-pairs (O(n^2)) comparison over the *distinct* hashes.
Perceptual hashes have no exact-match shortcut: two near-identical hashes need
not share any prefix or bucket, so a bucketed index would miss pairs. The work
is vectorised and chunked: each step XORs one ``block`` x ``block`` tile and
counts bits with ``np.bitwise_count``. The working set is about ``8 * block**2``
bytes for the uint64 XOR tile, plus the count/mask tiles (a few MB at the
default block) and, only for rows that have hits, an int64 key tile of the same
size. Benchmark: 20,000 hashes finish in well under 5 s (``tests/test_similar.py``).

Output is bounded, so flat frames or thousands of identical screenshots cannot
blow up memory:

* photos with an identical hash are chained in ascending id order (distance 0),
  and only the lowest id of each group takes part in the search;
* each distinct hash keeps at most ``max_neighbours`` partners (nearest first,
  then lowest id); a pair is output if either side keeps it.

So the result has at most ``n + n_unique * max_neighbours`` pairs.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence

import numpy as np
import numpy.typing as npt

from culler.group.thresholds import LOOK_DISTANCE, NEIGHBOURS

NONE_KEY = np.iinfo(np.int64).max
IDX_BITS = 32
IDX_MASK = (1 << IDX_BITS) - 1


def merge_best(
    state: npt.NDArray[np.int64],
    rows: slice | npt.NDArray[np.intp],
    keys: npt.NDArray[np.int64],
    k: int,
) -> None:
    """Fold candidate ``keys`` (one row per state row, ``NONE_KEY`` = no hit) into the k best.

    ``rows`` names the state rows that the rows of ``keys`` belong to: a slice of
    consecutive rows, or an index array. A key packs ``rank << IDX_BITS | partner index``;
    smaller is better, so ties go to the lowest partner index. ``keys`` is the caller's
    scratch: it may be reordered in place.
    Each live row's candidates are cut to their k best before they meet the state, so the
    extra memory is at most one copy of the live rows of ``keys``.
    """
    live = np.nonzero((keys != NONE_KEY).any(axis=1))[0]
    if live.size == 0:
        return
    cand = keys if live.size == keys.shape[0] else keys[live]
    if cand.shape[1] > k:
        cand.partition(k - 1, axis=1)
        cand = cand[:, :k]
    at = rows.start + live if isinstance(rows, slice) else rows[live]
    merged = np.concatenate([state[at], cand], axis=1)
    merged.partition(k - 1, axis=1)
    state[at] = merged[:, :k]


def lookalike_pairs(
    ids: Sequence[int],
    phashes: Sequence[int],
    max_distance: int = LOOK_DISTANCE,
    block: int = 2048,
    max_neighbours: int = NEIGHBOURS,
) -> list[tuple[int, int, int]]:
    """Return ``(id_a, id_b, distance)``, ``id_a < id_b``, for lookalike pairs.

    ``phashes`` are unsigned 64-bit ints aligned with ``ids``. Each pair appears once,
    sorted by ``(id_a, id_b)``. See the module docstring for the output bound.
    """
    if len(ids) != len(phashes):
        raise ValueError("ids and phashes must be the same length")
    if block < 1:
        raise ValueError("block must be at least 1")
    if max_neighbours < 1:
        raise ValueError("max_neighbours must be at least 1")

    groups: dict[int, list[int]] = {}
    for photo_id, h in zip(ids, phashes, strict=True):
        groups.setdefault(int(h), []).append(int(photo_id))
    by_rep = sorted((min(g), h, sorted(g)) for h, g in groups.items())
    members = [g for _, _, g in by_rep]
    hash_of = {rep: h for rep, h, _ in by_rep}

    found: set[tuple[int, int, int]] = set()
    for g in members:
        found.update((a, b, 0) for a, b in itertools.pairwise(g))

    m = len(members)
    if m >= 2:
        reps = np.array([g[0] for g in members], dtype=np.int64)
        hashes = np.array([hash_of[int(r)] for r in reps], dtype=np.uint64)
        k = max_neighbours
        state = np.full((m, k), NONE_KEY, dtype=np.int64)
        for i in range(0, m, block):
            rows = hashes[i : i + block]
            for j in range(i, m, block):
                cols = hashes[j : j + block]
                dist = np.bitwise_count(rows[:, None] ^ cols[None, :])
                hit = dist <= max_distance
                if i == j:
                    np.fill_diagonal(hit, False)
                if not hit.any():
                    continue
                d64 = dist.astype(np.int64) << IDX_BITS
                col_keys = np.where(hit, d64 | np.arange(j, j + cols.size), NONE_KEY)
                merge_best(state, slice(i, i + rows.size), col_keys, k)
                if i != j:
                    row_keys = np.where(hit.T, d64.T | np.arange(i, i + rows.size), NONE_KEY)
                    merge_best(state, slice(j, j + cols.size), row_keys, k)
        own, slot = np.nonzero(state != NONE_KEY)
        keys = state[own, slot]
        partner = keys & IDX_MASK
        d = keys >> IDX_BITS
        a = np.minimum(reps[own], reps[partner])
        b = np.maximum(reps[own], reps[partner])
        found.update(zip(a.tolist(), b.tolist(), d.tolist(), strict=True))
    return sorted(found)
