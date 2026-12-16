"""Image measurements on a reduced-size decode. Pure numpy; no file access."""

from __future__ import annotations

from dataclasses import dataclass
from functools import cache

import numpy as np
from numpy.typing import NDArray
from PIL import Image

F32 = NDArray[np.float32]

TILES_X, TILES_Y = 6, 4  # matches the "Show sharp areas" overlay in docs/DESIGN.md §7
SHARPEST_TILES = 3
HIGHLIGHT_LEVEL, SHADOW_LEVEL = 250, 5


@dataclass(frozen=True)
class Metrics:
    phash: int  # unsigned 64-bit
    sharpness: float
    sharp_tiles: list[float]  # TILES_X * TILES_Y, row-major
    highlights: float
    shadows: float
    noise: float


def luma(img: Image.Image) -> F32:
    """Rec. 601 luma, 0-255, float32."""
    return np.asarray(img.convert("L"), dtype=np.float32)


@cache
def _dct_matrix(n: int) -> F32:
    k = np.arange(n, dtype=np.float64)
    m = np.cos(np.pi / n * (k[None, :] + 0.5) * k[:, None])
    m[0] *= 1 / np.sqrt(2)
    out: F32 = (m * np.sqrt(2 / n)).astype(np.float32)
    return out


def phash(img: Image.Image) -> int:
    """64-bit DCT perceptual hash: 32x32 grey, low 8x8 frequencies against their median."""
    small = np.asarray(img.convert("L").resize((32, 32), Image.Resampling.LANCZOS), np.float32)
    d = _dct_matrix(32)
    freq = (d @ small @ d.T)[:8, :8].ravel()
    median = np.median(freq[1:])
    bits = 0
    for value in freq:
        bits = (bits << 1) | int(value > median)
    return bits


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def _laplacian(g: F32) -> F32:
    out: F32 = g[1:-1, :-2] + g[1:-1, 2:] + g[:-2, 1:-1] + g[2:, 1:-1] - 4.0 * g[1:-1, 1:-1]
    return out


def sharpness(g: F32) -> tuple[float, list[float]]:
    """Variance of the Laplacian per tile; the score is the mean of the sharpest tiles.

    Using the sharpest tiles, not the whole frame, keeps a sharp subject against a soft
    background from looking soft.
    """
    lap = _laplacian(g)
    h, w = lap.shape
    tiles = [
        float(
            lap[
                y * h // TILES_Y : (y + 1) * h // TILES_Y, x * w // TILES_X : (x + 1) * w // TILES_X
            ].var()
        )
        for y in range(TILES_Y)
        for x in range(TILES_X)
    ]
    top = sorted(tiles, reverse=True)[:SHARPEST_TILES]
    return float(np.mean(top)), tiles


def clipping(g: F32) -> tuple[float, float]:
    return float((g >= HIGHLIGHT_LEVEL).mean()), float((g <= SHADOW_LEVEL).mean())


def noise_sigma(g: F32) -> float:
    """Immerkær's fast noise estimate (1996), on the flattest half of the frame.

    Edges and texture inflate the raw estimate, so only the lower half of local responses
    is used.
    """
    k = (
        g[:-2, :-2] - 2 * g[:-2, 1:-1] + g[:-2, 2:]
        - 2 * g[1:-1, :-2] + 4 * g[1:-1, 1:-1] - 2 * g[1:-1, 2:]
        + g[2:, :-2] - 2 * g[2:, 1:-1] + g[2:, 2:]
    )  # fmt: skip
    a = np.abs(k).ravel()
    flat = np.partition(a, a.size // 2)[: a.size // 2]
    return float(np.sqrt(np.pi / 2) * flat.mean() / 6)


def measure(img: Image.Image) -> Metrics:
    g = luma(img)
    sharp, tiles = sharpness(g)
    highlights, shadows = clipping(g)
    return Metrics(phash(img), sharp, tiles, highlights, shadows, noise_sigma(g))
