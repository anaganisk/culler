"""Score the photos of one stack and choose Our pick (a suggestion, never a decision).

score = 0.55 S + 0.20 E + 0.15 R + 0.10 N, each term in [0, 1], relative to the stack:

- S, sharpness: sharpness / the stack's sharpest
- E, exposure: 1 - min(1, 2 (highlights + shadows))
- R, resolution: pixels / the stack's largest
- N, noise: the stack's cleanest noise / noise (1.0 when noise is 0)

A missing measurement counts as 0 for its term. Photos that couldn't be read score 0 and
are only the pick when every photo in the stack is unreadable. Ties go to a copy set's
keeper (identical files score the same), then the earliest taken_at (a known time before
an unknown one), then the lowest photo id.

Sharpness comes from `culler.analyze.metrics.sharpness`, which already discounts noise, so
a noisy frame doesn't win on the detail its noise fakes; equally sharp frames then split
on N, the cleanest winning.
"""

from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass

W_SHARP, W_EXPOSURE, W_RESOLUTION, W_NOISE = 0.55, 0.20, 0.15, 0.10


@dataclass(frozen=True)
class Candidate:
    photo_id: int
    sharpness: float | None
    highlights: float | None
    shadows: float | None
    noise: float | None
    pixels: int | None
    taken_at: str | None
    error: bool


def _unit(x: float) -> float:
    return min(1.0, max(0.0, x))


def _share(value: float | None, best: float) -> float:
    """value / best, or 0 when either is missing or not positive."""
    if value is None or best <= 0:
        return 0.0
    return _unit(value / best)


def _noise_term(noise: float | None, cleanest: float | None) -> float:
    if noise is None or cleanest is None:
        return 0.0
    if noise <= 0:
        return 1.0
    return _unit(cleanest / noise)


def _exposure_term(c: Candidate) -> float:
    if c.highlights is None or c.shadows is None:
        return 0.0
    return 1.0 - min(1.0, 2.0 * max(0.0, c.highlights + c.shadows))


def score_stack(
    members: Sequence[Candidate], keepers: Collection[int] = ()
) -> tuple[int, dict[int, float]]:
    """Return (Our pick's photo id, score per photo id) for one stack.

    `keepers`: photos recommended to keep in their copy set; they win score ties.
    """
    if not members:
        raise ValueError("a stack needs at least one photo")
    ok = [c for c in members if not c.error]
    max_sharp = max((c.sharpness for c in ok if c.sharpness is not None), default=0.0)
    max_pixels = max((c.pixels for c in ok if c.pixels is not None), default=0)
    noises = [max(0.0, c.noise) for c in ok if c.noise is not None]
    cleanest = min(noises) if noises else None

    scores: dict[int, float] = {}
    for c in members:
        if c.error:
            scores[c.photo_id] = 0.0
            continue
        scores[c.photo_id] = _unit(
            W_SHARP * _share(c.sharpness, max_sharp)
            + W_EXPOSURE * _exposure_term(c)
            + W_RESOLUTION * _share(c.pixels, max_pixels)
            + W_NOISE * _noise_term(c.noise, cleanest)
        )

    pick = min(
        ok or members,
        key=lambda c: (
            -scores[c.photo_id],
            c.photo_id not in keepers,
            c.taken_at is None,
            c.taken_at or "",
            c.photo_id,
        ),
    )
    return pick.photo_id, scores
