"""Synthetic embedding vectors: float16, L2-normalised rows like the embed step stores."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np
import numpy.typing as npt

from culler.catalog.db import Catalog


def unit(rng: np.random.Generator, n: int, d: int = 384) -> npt.NDArray[np.float16]:
    """`n` random unit vectors of length `d`, as float16 rows."""
    raw = rng.standard_normal((n, d))
    raw /= np.linalg.norm(raw, axis=1, keepdims=True)
    return raw.astype(np.float16)


def near(
    base: npt.NDArray[np.float16], cosine: float, rng: np.random.Generator
) -> npt.NDArray[np.float16]:
    """A unit vector at `cosine` to `base` (before the float16 rounding), as a float16 row."""
    b = base.astype(np.float64)
    b /= np.linalg.norm(b)
    r = rng.standard_normal(b.shape)
    r -= (r @ b) * b
    r /= np.linalg.norm(r)
    v: npt.NDArray[np.float64] = cosine * b + np.sqrt(1.0 - cosine * cosine) * r
    return v.astype(np.float16)


def insert_vectors(
    cat: Catalog,
    rows: Mapping[int, npt.NDArray[np.float16]],
    *,
    model: str = "test-0000",
    version: int = 1,
) -> None:
    """Give each photo (by id) a stored vector, as the embed step would: its measured file's
    `analysis.thumb` becomes `t/{file_id}.jpg` and a matching `embeddings` row is written."""
    with cat.write() as conn:
        for photo_id, vector in rows.items():
            for (file_id,) in conn.execute(
                "SELECT f.id FROM files f JOIN analysis a ON a.file_id = f.id WHERE f.photo_id = ?",
                (photo_id,),
            ).fetchall():
                thumb = f"t/{file_id}.jpg"
                conn.execute("UPDATE analysis SET thumb = ? WHERE file_id = ?", (thumb, file_id))
                conn.execute(
                    "INSERT OR REPLACE INTO embeddings "
                    "(file_id, model, version, thumb, vector, error, made_at) "
                    "VALUES (?, ?, ?, ?, ?, NULL, 0)",
                    (file_id, model, version, thumb, vector.astype("<f2").tobytes()),
                )
