"""Cosine links: pairs of photos whose embedding vectors point the same way.

The vectors are float16 rows, L2-normalised by the embed step, so a cosine is a dot
product. The search is a deliberate all-pairs (O(n^2)) comparison (``docs/CONTRIBUTING.md``
§2): no index finds every neighbour above a threshold exactly, and approximate indexes
miss pairs. It is tiled and bounded instead. Each step takes one ``block`` x ``block``
tile of scores as a float32 matrix product (BLAS, on every core while it runs), keeps the
hits at ``min_cosine`` or more, and folds them into each photo's ``max_neighbours`` best
partners with ``similar.merge_best`` (best ``cosine_rank`` first, then lowest photo id). A
pair is output if either side keeps it, so the result has at most ``n * max_neighbours``
pairs, even for thousands of identical vectors (copies, flat frames).

Memory at 100,000 photos of 384 dimensions: the matrix ``n * 384 * 2`` bytes (77 MB),
the top-k state ``n * max_neighbours * 8`` (40 MB), and one tile's work at the default
block of 2048: two float32 slices (3 MB each), the 16 MB score tile, its 4 MB mask and an
int64 key tile of at most 32 MB, about 60 MB. The kept pairs' cosines are then computed
again exactly, 8,192 pairs at a time (two float32 row slices of 12 MB each). So well under
210 MB in all, not counting the returned pairs: with clustered photos they are few, but in
the dense worst case (every photo near thousands of others, about 5 million pairs) they
take about 120 MB as arrays and about 700 MB as tuples.
Benchmarks: 20,000 vectors under 15 s and a slow 100,000-vector run that checks the
peak (``tests/test_vectors.py``).

Which partners a photo keeps goes by ``cosine_rank`` (the cosine on a grid of 2**-12), not
by the exact score, so that the result is the same on every BLAS. The cosines returned are
exact: the float32 dot of the two rows, at most 1.0 (float16 rounding can put a score just
above 1).
"""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
import numpy.typing as npt

from culler.analyze.runner import IS_SOURCE_SQL
from culler.group.similar import IDX_BITS, IDX_MASK, NONE_KEY, merge_best
from culler.group.thresholds import LOOK_COSINE, NEIGHBOURS

COSINE_BLOCK = 2048
COSINE_STEP = 2.0**-12  # the grid of `cosine_rank`
_PAIR_CHUNK = 8192  # pairs per step in `_dots`: two float32 row slices of 12 MB each

# The current vectors of library ?'s grouped photos (the scope of stacks._MEASURED, measured
# without error): made by model ?, at embedder version ? or later, from the thumbnail the
# photo has now. The same "current" test as the embed step's to-do, so a vector it won't
# redo always counts and a stale one never does. Use it with `f`, `a` and `e`.
_CURRENT = f"""
    FROM files f
    JOIN photos p ON p.id = f.photo_id
    JOIN analysis a ON a.file_id = f.id
    JOIN embeddings e ON e.file_id = f.id
    WHERE f.library_id = ? AND f.state = 'present' AND p.status = 'present'
      AND p.held_batch_id IS NULL
      AND f.role != 'xmp' AND {IS_SOURCE_SQL}
      AND a.error IS NULL AND e.model = ? AND e.version >= ? AND e.thumb = a.thumb
      AND e.vector IS NOT NULL
"""


def cosine_rank(
    score: npt.NDArray[np.float32], out: npt.NDArray[np.float32] | None = None
) -> npt.NDArray[np.float32]:
    """How far each cosine is below 1, in whole ``COSINE_STEP`` (2**-12) steps, at least 0.

    That is ``rint((1 - score) / COSINE_STEP)``; lower is closer. Choosing neighbours and the
    order links join in go by this rank, never by the exact cosine, because BLAS kernels sum
    a dot product in different orders: the same two identical rows scored 0.99999726 on one
    CPU and 0.9999974 on another. Ranked that finely, such last-bit noise picks other
    neighbours and another join order, and the stack cap then leaves other piles. Float16
    vectors can't resolve cosines finer than about 5e-4 anyway, so cosines that differ by
    noise share a rank, and the tie goes by photo id. Writes into ``out`` if given (it may be
    ``score`` itself) and returns it.
    """
    if out is None:
        out = np.empty(score.shape, dtype=np.float32)
    np.subtract(1.0, score, out=out)
    out *= 1.0 / COSINE_STEP
    np.rint(out, out=out)
    np.maximum(out, 0.0, out=out)
    return out


def _dots(
    matrix: npt.NDArray[np.float16], left: npt.NDArray[np.int64], right: npt.NDArray[np.int64]
) -> npt.NDArray[np.float32]:
    """The float32 dot of rows ``left[i]`` and ``right[i]`` for each i, in chunks."""
    out = np.empty(left.size, dtype=np.float32)
    for start in range(0, left.size, _PAIR_CHUNK):
        stop = start + _PAIR_CHUNK
        out[start:stop] = np.einsum(
            "ij,ij->i",
            matrix[left[start:stop]].astype(np.float32),
            matrix[right[start:stop]].astype(np.float32),
        )
    return out


@dataclass(frozen=True, eq=False)
class Vectors:
    """The library's current vectors: one float16 row per photo, sorted by photo id."""

    photo_ids: npt.NDArray[np.int64]
    matrix: npt.NDArray[np.float16]

    def __post_init__(self) -> None:
        if self.photo_ids.dtype != np.int64 or self.photo_ids.ndim != 1:
            raise ValueError("photo_ids must be a 1-D int64 array")
        if self.matrix.dtype != np.float16 or self.matrix.ndim != 2:
            raise ValueError("matrix must be a 2-D float16 array")
        if len(self.photo_ids) != len(self.matrix):
            raise ValueError("photo_ids and matrix must have the same number of rows")
        if len(self.photo_ids) > 1 and not bool(np.all(np.diff(self.photo_ids) > 0)):
            raise ValueError("photo_ids must be strictly increasing")

    @classmethod
    def empty(cls) -> Vectors:
        return cls(np.empty(0, dtype=np.int64), np.empty((0, 0), dtype=np.float16))

    def __len__(self) -> int:
        return len(self.photo_ids)

    def cosine(self, a: int, b: int) -> float | None:
        """The float32 dot of photos ``a`` and ``b``, or None if either has no vector."""
        return self.cosines([(a, b)])[0]

    def cosines(self, pairs: Sequence[tuple[int, int]]) -> list[float | None]:
        """``cosine(a, b)`` for each pair, in order, computed in chunks."""
        out: list[float | None] = [None] * len(pairs)
        n = len(self)
        if not pairs or n == 0:
            return out
        wanted = np.asarray(pairs, dtype=np.int64).reshape(-1, 2)
        pos = np.minimum(np.searchsorted(self.photo_ids, wanted), n - 1)
        known = np.nonzero((self.photo_ids[pos] == wanted).all(axis=1))[0]
        dots = _dots(self.matrix, pos[known, 0], pos[known, 1])
        for p, d in zip(known.tolist(), dots.tolist(), strict=True):
            out[p] = d
        return out


def _fold(
    state: npt.NDArray[np.int64],
    first_row: int,
    rank: npt.NDArray[np.float32],
    hit: npt.NDArray[np.bool_],
    first_col: int,
    k: int,
) -> None:
    """Fold one tile's hits into the k best of rows ``first_row ...``; columns start at
    ``first_col``. Key tiles are built only for rows that have a hit."""
    live = np.nonzero(hit.any(axis=1))[0]
    if live.size == rank.shape[0]:
        keys = rank.astype(np.int64, order="C")
        miss = ~hit
    else:
        keys = rank.take(live, axis=0).astype(np.int64)
        miss = ~hit.take(live, axis=0)
    keys <<= IDX_BITS
    keys |= np.arange(first_col, first_col + keys.shape[1], dtype=np.int64)
    np.copyto(keys, NONE_KEY, where=miss)
    del miss
    merge_best(state, first_row + live, keys, k)


def cosine_pairs(
    v: Vectors,
    min_cosine: float = LOOK_COSINE,
    block: int = COSINE_BLOCK,
    max_neighbours: int = NEIGHBOURS,
) -> list[tuple[int, int, float]]:
    """Return ``(id_a, id_b, cosine)``, ``id_a < id_b``, for pairs at ``min_cosine`` or more.

    The cosine is the float32 dot of the two float16 rows, at most 1.0. Each pair appears
    once, sorted by ``(id_a, id_b)``. See the module docstring for the output and memory
    bounds.
    """
    if block < 1:
        raise ValueError("block must be at least 1")
    if max_neighbours < 1:
        raise ValueError("max_neighbours must be at least 1")
    n = len(v)
    if n < 2:
        return []

    k = max_neighbours
    state = np.full((n, k), NONE_KEY, dtype=np.int64)
    for i in range(0, n, block):
        rows = v.matrix[i : i + block].astype(np.float32)
        for j in range(i, n, block):
            cols = rows if j == i else v.matrix[j : j + block].astype(np.float32)
            score = rows @ cols.T
            hit = score >= min_cosine
            if i == j:
                np.fill_diagonal(hit, False)
            if not hit.any():
                continue
            cosine_rank(score, out=score)  # the score tile becomes the rank tile in place
            # a diagonal tile already holds both directions: row p sees q and row q sees p
            _fold(state, i, score, hit, j, k)
            if i != j:
                _fold(state, j, score.T, hit.T, i, k)
            del score, hit

    own, slot = np.nonzero(state != NONE_KEY)
    if own.size == 0:
        return []
    keys = state[own, slot]
    del state, slot
    partner = keys & IDX_MASK
    rank = keys >> IDX_BITS
    del keys
    # one entry per pair (both sides may keep it): the lower index first, best rank kept
    code = np.minimum(own, partner) * n + np.maximum(own, partner)
    del own, partner
    order = np.lexsort((rank, code))
    code = code[order]
    rank = rank[order]
    del order
    first = np.ones(code.size, dtype=bool)
    np.not_equal(code[1:], code[:-1], out=first[1:])
    code = code[first]
    rank = rank[first]
    del rank
    left, right = code // n, code % n
    del code
    cosine = np.minimum(_dots(v.matrix, left, right), 1.0)
    # the tile's BLAS and this exact dot can disagree in the last bit at the threshold
    keep = cosine >= np.float32(min_cosine)
    a = v.photo_ids[left[keep]]
    b = v.photo_ids[right[keep]]
    return list(zip(a.tolist(), b.tolist(), cosine[keep].tolist(), strict=True))


def load_vectors(conn: sqlite3.Connection, library_id: int, model: str, version: int) -> Vectors:
    """The library's current vectors for ``model`` at ``version`` or later (see ``_CURRENT``).

    Every vector of one model has the same length; a blob of another length (damaged) is
    ignored. The length that counts is the most common one, the longer on a tie, so one bad
    row can't hide the rest. Rows go straight from the cursor into one preallocated float16
    matrix.
    """
    params = (library_id, model, version)
    found = conn.execute(
        f"SELECT length(e.vector) AS blob_len, count(*) AS n {_CURRENT} "
        "AND length(e.vector) > 0 AND length(e.vector) % 2 = 0 "
        "GROUP BY blob_len ORDER BY n DESC, blob_len DESC LIMIT 1",
        params,
    ).fetchone()
    if found is None:
        return Vectors.empty()
    size, n = int(found[0]), int(found[1])
    photo_ids = np.empty(n, dtype=np.int64)
    matrix = np.empty((n, size // 2), dtype=np.float16)
    row = 0
    for photo_id, blob in conn.execute(
        f"SELECT f.photo_id, e.vector {_CURRENT} AND length(e.vector) = ? ORDER BY f.photo_id",
        (*params, size),
    ):
        if row == n:
            break  # defensive: the catalog changed between the two reads
        photo_ids[row] = photo_id
        matrix[row] = np.frombuffer(blob, dtype="<f2")
        row += 1
    if row < n or (row > 1 and not bool(np.all(np.diff(photo_ids[:row]) > 0))):
        # rows went missing between the reads, or a photo had two measured files
        keep = np.unique(photo_ids[:row], return_index=True)[1]
        return Vectors(photo_ids[keep], matrix[keep])
    return Vectors(photo_ids, matrix)
