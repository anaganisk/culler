"""The values of `photos.flag`, and how marks and stars (`photos.rating`) are joined."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Final

KEEP: Final = 1
NONE: Final = 0
SET_ASIDE: Final = -1


def joined(marks: Iterable[int]) -> int:
    """The mark of a photo whose picture files had these marks (R24): Keep if any had it, Set
    aside only if all had it."""
    found = set(marks)
    if KEEP in found:
        return KEEP
    return SET_ASIDE if found == {SET_ASIDE} else NONE


NO_STARS: Final = 0
MOST_STARS: Final = 5


def joined_rating(ratings: Iterable[int]) -> int:
    """The stars of a photo whose picture files had these stars: the most any had."""
    return max(ratings, default=NO_STARS)
