"""The short note under each shot of a pile, and the sentence about it in the reason line.

Read from what analysis measured (docs: Phase 6b, B4). Nothing here looks at a file.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Final

AS_SHARP: Final = 0.9  # at least this share of the sharpest: just as sharp
HAIR: Final = 0.7  # below this: softer; between this and AS_SHARP: a hair softer
MISS: Final = 0.4  # below this: blurry, probably a miss
CLEAN: Final = 0.01  # highlights below this share: no blown highlights
LOST: Final = 0.05  # highlights or shadows from this share: parts lost

_WORDS: Final = ("two", "three", "four", "five", "six", "seven", "eight", "nine", "ten")


@dataclass(frozen=True)
class Measures:
    sharpness: float | None
    highlights: float | None
    shadows: float | None
    error: str | None


@dataclass(frozen=True)
class Note:
    note: str  # the caption under the thumbnail
    line: str  # what follows the shot's name in the reason line


def count_word(n: int) -> str:
    """A number word from two to ten, digits above (and below)."""
    return _WORDS[n - 2] if 2 <= n <= 10 else str(n)


def _measured(m: Measures) -> bool:
    return m.error is None and m.sharpness is not None


def _pick(m: Measures, r: float, sharpest: bool, n: str, any_measured: bool) -> Note:
    if not any_measured:
        return Note("Our pick", "is our best guess. Culler couldn't measure these shots.")
    if not _measured(m):
        return Note("Our pick", "is our best guess. Culler couldn't measure it.")
    if sharpest:
        clean = m.highlights is not None and m.highlights < CLEAN
        end = ", with no blown highlights." if clean else "."
        return Note("Our pick", f"is the sharpest of the {n}{end}")
    if r >= AS_SHARP:
        return Note(
            "Our pick", "is about as sharp as the sharpest, with better light or more detail."
        )
    return Note("Our pick", "has the best mix of sharpness, light and detail.")


_CLOSED: Final = Note("Culler couldn't open it", "is a file Culler couldn't open.")


def _other(m: Measures, r: float, beats_pick: bool, n: str) -> Note:
    """The first row that applies, for a shot that isn't our pick."""
    if not _measured(m):
        return _CLOSED
    if r < MISS:
        return Note("Blurry, probably a miss", "is blurry, probably a miss.")
    if r < HAIR:
        return Note("Softer", "is softer than the sharpest.")
    if m.highlights is not None and m.highlights >= LOST:
        return Note("Bright parts lost", "has bright parts that came out pure white.")
    if m.shadows is not None and m.shadows >= LOST:
        return Note("Dark parts lost", "has dark parts that came out pure black.")
    if beats_pick:
        return Note("Sharpest", f"is the sharpest of the {n}, but our pick is better overall.")
    if r < AS_SHARP:
        return Note("A hair softer", "is a hair softer than the sharpest.")
    return Note("Just as sharp", "is about as sharp as the sharpest.")


def pile_notes(measures: Mapping[int, Measures], pick_photo_id: int) -> dict[int, Note]:
    """A note for each shot of a pile. `r` is a shot's sharpness over the pile's highest;
    1 for every shot when that is zero, negative or unknown."""
    sharps = [m.sharpness for m in measures.values() if m.sharpness is not None and _measured(m)]
    top = max(sharps) if sharps else None
    n = count_word(len(measures))
    pick = measures.get(pick_photo_id)
    pick_sharp = pick.sharpness if pick is not None and _measured(pick) else None
    out: dict[int, Note] = {}
    for photo_id, m in measures.items():
        r = 1.0
        sharpest = False
        if top is not None and top > 0 and m.sharpness is not None:
            r = m.sharpness / top
            sharpest = m.sharpness == top
        if photo_id == pick_photo_id:
            out[photo_id] = _pick(m, r, sharpest, n, top is not None)
        else:
            # A tie with the pick at the top is "Just as sharp"; "Sharpest" is strictly sharper.
            beats_pick = sharpest and (
                pick_sharp is None or m.sharpness is None or pick_sharp < m.sharpness
            )
            out[photo_id] = _other(m, r, beats_pick, n)
    return out
