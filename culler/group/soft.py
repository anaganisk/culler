"""Which photos look soft (docs: Phase 6c-3, S1). Read from what analysis measured; nothing here
looks at a file or the catalog.

In a pile, a shot is soft exactly when B4 (`notes.py`) captions it "Blurry, probably a miss", so
Bursts and Soft never disagree. A photo on its own has nothing to be compared with: it is soft
when it has little sharp detail anywhere, unless it lost bright or dark parts, which explains
the little detail by itself (a night sky, a blown window).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from culler.group.notes import LOST, MISS, Measures

ALONE_FLOOR: Final = 3.0  # below this sharpness, a photo on its own looks soft (provisional)
PILE_LINE: Final = "is blurry, probably a miss."  # B4's line, the same text
ALONE_LINE: Final = "has little sharp detail anywhere."


def _sharpness(m: Measures) -> float | None:
    """What analysis measured, or None if it measured nothing."""
    return m.sharpness if m.error is None else None


def soft_in_pile(
    measures: Mapping[int, Measures], pick_photo_id: int, order: Sequence[int]
) -> tuple[frozenset[int], int | None]:
    """The soft shots of a shown pile, and its sharpest measured shot (a tie goes to our pick,
    then to the shot earlier in `order`, the pile best first). None if nothing was measured."""
    measured = {pid: s for pid, m in measures.items() if (s := _sharpness(m)) is not None}
    if not measured:
        return frozenset(), None
    top = max(measured.values())
    ties = [pid for pid in order if measured.get(pid) == top]
    sharpest = pick_photo_id if pick_photo_id in ties else (ties[0] if ties else None)
    if top <= 0:
        return frozenset(), sharpest
    # As B4 divides: `s < MISS * top` can round the other way on the line.
    soft = frozenset(pid for pid, s in measured.items() if pid != pick_photo_id and s / top < MISS)
    return soft, sharpest


def soft_alone(m: Measures) -> bool:
    """Whether a photo in no shown pile looks soft."""
    s = _sharpness(m)
    return (
        s is not None
        and s < ALONE_FLOOR
        and m.highlights is not None
        and m.shadows is not None
        and m.highlights < LOST
        and m.shadows < LOST
    )
