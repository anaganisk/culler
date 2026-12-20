"""Burst links: consecutive frames from one camera, fired seconds apart, that look alike.

Shots are sorted by (camera, taken_at, photo_id); each shot is linked to the next shot
of the same camera when the gap is small enough and the perceptual hashes are close.
That gives chains, never all-pairs. Photos without a camera, a readable time or a hash
never join.
Times are compared as naive datetimes: burst frames share one camera clock.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime

from culler.group.thresholds import BURST_DISTANCE, BURST_GAP_S


@dataclass(frozen=True)
class Shot:
    photo_id: int
    camera: str | None
    taken_at: str | None  # 'YYYY-MM-DD HH:MM:SS' with optional '.fff'
    phash: int | None  # unsigned 64-bit


def burst_pairs(
    shots: Sequence[Shot], max_gap_s: float = BURST_GAP_S, max_distance: int = BURST_DISTANCE
) -> list[tuple[int, int]]:
    """Return ``(earlier_id, later_id)`` links between neighbouring frames of a burst."""
    usable: list[tuple[str, datetime, int, int]] = []
    for s in shots:
        if s.camera is None or s.taken_at is None or s.phash is None:
            continue
        try:
            taken = datetime.fromisoformat(s.taken_at)
        except (TypeError, ValueError):
            continue  # an unreadable time can't place the shot in a burst
        usable.append((s.camera, taken.replace(tzinfo=None), s.photo_id, s.phash))
    usable.sort(key=lambda u: u[:3])
    pairs: list[tuple[int, int]] = []
    for (cam_a, t_a, id_a, h_a), (cam_b, t_b, id_b, h_b) in itertools.pairwise(usable):
        if (
            cam_a == cam_b
            and (t_b - t_a).total_seconds() <= max_gap_s
            and (h_a ^ h_b).bit_count() <= max_distance
        ):
            pairs.append((id_a, id_b))
    return pairs
