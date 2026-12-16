"""Lookalike links: pairs of photos whose 64-bit perceptual hashes are close.

This is a deliberate all-pairs (O(n^2)) comparison. Perceptual hashes have no
exact-match shortcut: two near-identical hashes need not share any prefix or
bucket, so a bucketed index would miss pairs. Instead the work is vectorised
and chunked: each step XORs one ``block`` x ``block`` tile and counts bits with
``np.bitwise_count``, so memory stays at about ``block**2`` bytes however big
the library is. Benchmark: 20,000 hashes finish in well under 5 s (see
``tests/test_similar.py``).
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np


def lookalike_pairs(
    ids: Sequence[int],
    phashes: Sequence[int],
    max_distance: int = 8,
    block: int = 2048,
) -> list[tuple[int, int, int]]:
    """Return ``(id_a, id_b, distance)``, ``id_a < id_b``, for each pair within ``max_distance``.

    ``phashes`` are unsigned 64-bit ints aligned with ``ids``. Each pair appears once,
    sorted by ``(id_a, id_b)``.
    """
    if len(ids) != len(phashes):
        raise ValueError("ids and phashes must be the same length")
    if block < 1:
        raise ValueError("block must be at least 1")
    n = len(ids)
    if n < 2:
        return []
    hashes = np.array(phashes, dtype=np.uint64)
    id_arr = np.array(ids, dtype=np.int64)
    out: list[tuple[int, int, int]] = []
    for i in range(0, n, block):
        rows = hashes[i : i + block]
        for j in range(i, n, block):
            cols = hashes[j : j + block]
            dist = np.bitwise_count(rows[:, None] ^ cols[None, :])
            hit = dist <= max_distance
            if i == j:
                hit = np.triu(hit, k=1)
            r_idx, c_idx = np.nonzero(hit)
            for r, c in zip(r_idx.tolist(), c_idx.tolist(), strict=True):
                a = int(id_arr[i + r])
                b = int(id_arr[j + c])
                if a > b:
                    a, b = b, a
                out.append((a, b, int(dist[r, c])))
    out.sort()
    return out
