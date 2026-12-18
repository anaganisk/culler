"""Which photos look soft (culler/group/soft.py): pure, on hand-made measures."""

from __future__ import annotations

import pytest

from culler.group.notes import MISS, Measures, pile_notes
from culler.group.soft import ALONE_FLOOR, ALONE_LINE, PILE_LINE, soft_alone, soft_in_pile


def _m(sharpness: float | None, error: str | None = None) -> Measures:
    return Measures(sharpness, 0.0, 0.0, error)


def _b4_misses(measures: dict[int, Measures], pick: int) -> set[int]:
    return {
        pid for pid, n in pile_notes(measures, pick).items() if n.note == "Blurry, probably a miss"
    }


PILES: dict[str, tuple[dict[int, Measures], int]] = {
    "plain": ({1: _m(40.0), 2: _m(30.0), 3: _m(5.0)}, 1),
    "pick not the sharpest": ({1: _m(20.0), 2: _m(40.0), 3: _m(10.0), 4: _m(15.0)}, 1),
    "two tied at the top": ({1: _m(40.0), 2: _m(40.0), 3: _m(1.0)}, 2),
    "an error": ({1: _m(40.0), 2: _m(1.0, "Couldn't open the photo: x"), 3: _m(2.0)}, 1),
    "a None sharpness": ({1: _m(40.0), 2: _m(None), 3: _m(2.0)}, 1),
    "every sharpness 0": ({1: _m(0.0), 2: _m(0.0), 3: _m(0.0)}, 1),
    "exactly MISS of the top": ({1: _m(10.0), 2: _m(MISS * 10.0)}, 1),
    "just below MISS of the top": ({1: _m(10.0), 2: _m(MISS * 10.0 - 1e-9)}, 1),
    "nothing measured": ({1: _m(None), 2: _m(None, "x")}, 1),
    "a negative sharpness": ({1: _m(30.0), 2: _m(-0.5)}, 1),
    "odd ratios": ({1: _m(0.3), 2: _m(0.12), 3: _m(0.1199999)}, 1),
}


@pytest.mark.parametrize("case", list(PILES))
def test_soft_in_pile_is_what_b4_calls_a_miss(case: str) -> None:
    measures, pick = PILES[case]
    soft, _ = soft_in_pile(measures, pick, list(measures))
    assert soft == _b4_misses(measures, pick)


def test_the_cases_cover_both_sides_of_the_line() -> None:
    assert soft_in_pile(*PILES["exactly MISS of the top"], [1, 2])[0] == frozenset()
    assert soft_in_pile(*PILES["just below MISS of the top"], [1, 2])[0] == {2}
    assert soft_in_pile(*PILES["plain"], [1, 2, 3])[0] == {3}


def test_our_pick_is_never_soft() -> None:
    measures = {1: _m(4.0), 2: _m(40.0), 3: _m(1.0)}
    soft, sharpest = soft_in_pile(measures, 1, [2, 1, 3])
    assert soft == {3}
    assert sharpest == 2


@pytest.mark.parametrize(
    ("measures", "pick", "order", "sharpest"),
    [
        ({1: _m(10.0), 2: _m(40.0), 3: _m(30.0)}, 1, [1, 2, 3], 2),  # highest measured
        ({1: _m(40.0), 2: _m(40.0), 3: _m(3.0)}, 2, [1, 2, 3], 2),  # a tie with our pick
        ({1: _m(10.0), 2: _m(40.0), 3: _m(40.0)}, 1, [3, 1, 2], 3),  # a tie: earlier in order
        ({1: _m(10.0), 2: _m(40.0), 3: _m(40.0)}, 1, [1, 2, 3], 2),
        ({1: _m(10.0), 2: _m(90.0, "x"), 3: _m(None)}, 3, [1, 2, 3], 1),  # only measured ones
        ({1: _m(None), 2: _m(5.0, "x")}, 1, [1, 2], None),  # none measured
    ],
)
def test_the_sharpest(
    measures: dict[int, Measures], pick: int, order: list[int], sharpest: int | None
) -> None:
    assert soft_in_pile(measures, pick, order)[1] == sharpest


@pytest.mark.parametrize(
    ("m", "soft"),
    [
        (Measures(2.999, 0.0, 0.0, None), True),
        (Measures(ALONE_FLOOR, 0.0, 0.0, None), False),
        (Measures(2.999, 0.0, 0.05, None), False),  # dark parts lost
        (Measures(2.999, 0.05, 0.0, None), False),  # bright parts lost
        (Measures(2.999, 0.049, 0.049, None), True),
        (Measures(2.999, None, 0.0, None), False),
        (Measures(2.999, 0.0, None, None), False),
        (Measures(None, 0.0, 0.0, None), False),
        (Measures(2.999, 0.0, 0.0, "x"), False),
    ],
)
def test_soft_alone(m: Measures, soft: bool) -> None:
    assert soft_alone(m) is soft


def test_the_lines() -> None:
    assert ALONE_FLOOR == 3.0
    assert PILE_LINE == "is blurry, probably a miss."
    assert ALONE_LINE == "has little sharp detail anywhere."
    misses = pile_notes({1: _m(40.0), 2: _m(1.0)}, 1)
    assert misses[2].line == PILE_LINE
