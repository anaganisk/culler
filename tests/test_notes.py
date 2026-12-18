from __future__ import annotations

import pytest

from culler.group.notes import Measures, Note, count_word, pile_notes


def m(sharp: float | None, hi: float | None = 0.0, sh: float | None = 0.0) -> Measures:
    return Measures(sharp, hi, sh, None)


def test_a_sharp_clean_pick_and_the_rest() -> None:
    shots = {1: m(100), 2: m(80), 3: m(30)}
    assert pile_notes(shots, 1) == {
        1: Note("Our pick", "is the sharpest of the three, with no blown highlights."),
        2: Note("A hair softer", "is a hair softer than the sharpest."),
        3: Note("Blurry, probably a miss", "is blurry, probably a miss."),
    }


@pytest.mark.parametrize(
    ("r", "note"),
    [
        (0.9, "Just as sharp"),
        (0.8999, "A hair softer"),
        (0.7, "A hair softer"),
        (0.6999, "Softer"),
        (0.4, "Softer"),
        (0.3999, "Blurry, probably a miss"),
    ],
)
def test_thresholds(r: float, note: str) -> None:
    got = pile_notes({1: m(1000), 2: m(1000 * r)}, 1)
    assert got[2].note == note


def test_the_first_row_that_applies_wins() -> None:
    assert pile_notes({1: m(10), 2: m(3, 0.2)}, 1)[2].note == "Blurry, probably a miss"
    assert pile_notes({1: m(10), 2: m(9.5, 0.05)}, 1)[2] == Note(
        "Bright parts lost", "has bright parts that came out pure white."
    )
    assert pile_notes({1: m(10), 2: m(9.5, 0.0, 0.05)}, 1)[2] == Note(
        "Dark parts lost", "has dark parts that came out pure black."
    )
    assert pile_notes({1: m(10), 2: m(9.5, 0.05, 0.05)}, 1)[2].note == "Bright parts lost"


def test_the_pick_rows() -> None:
    sharpest_lit = pile_notes({1: m(10, 0.01), 2: m(5)}, 1)[1]
    assert sharpest_lit == Note("Our pick", "is the sharpest of the two.")
    as_sharp = pile_notes({1: m(95), 2: m(100)}, 1)[1]
    assert as_sharp == Note(
        "Our pick", "is about as sharp as the sharpest, with better light or more detail."
    )
    mix = pile_notes({1: m(50), 2: m(100)}, 1)[1]
    assert mix == Note("Our pick", "has the best mix of sharpness, light and detail.")
    assert pile_notes({1: m(10, None), 2: m(5)}, 1)[1].line == "is the sharpest of the two."


def test_the_sharpest_isnt_always_our_pick() -> None:
    got = pile_notes({1: m(50), 2: m(100)}, 1)
    assert got[2] == Note("Sharpest", "is the sharpest of the two, but our pick is better overall.")


def test_shots_culler_couldnt_measure() -> None:
    bad = Measures(None, None, None, "Couldn't analyse the photo: x")
    closed = Note("Culler couldn't open it", "is a file Culler couldn't open.")
    got = pile_notes({1: m(10), 2: bad, 3: Measures(None, None, None, None)}, 1)
    assert got[2] == got[3] == closed
    assert got[1].line == "is the sharpest of the three, with no blown highlights."
    none = pile_notes({1: bad, 2: Measures(None, None, None, None)}, 1)
    assert none[1] == Note("Our pick", "is our best guess. Culler couldn't measure these shots.")
    assert none[2] == closed


@pytest.mark.parametrize("top", [0, -3])
def test_no_division_by_a_sharpness_of_zero_or_less(top: float) -> None:
    got = pile_notes({1: m(top), 2: m(top), 3: m(top)}, 1)
    assert got[2] == got[3] == Note("Just as sharp", "is about as sharp as the sharpest.")


@pytest.mark.parametrize(("n", "word"), [(2, "two"), (10, "ten"), (11, "11"), (14, "14")])
def test_count_word(n: int, word: str) -> None:
    assert count_word(n) == word


def test_a_pick_culler_couldnt_measure_is_still_our_pick() -> None:
    bad = Measures(None, None, None, "Couldn't analyse the photo: x")
    got = pile_notes({1: bad, 2: m(10)}, 1)
    assert got[1] == Note("Our pick", "is our best guess. Culler couldn't measure it.")
    assert got[2].note == "Sharpest"


def test_a_shot_tying_the_pick_at_the_top_is_just_as_sharp() -> None:
    got = pile_notes({1: m(100), 2: m(100)}, 1)
    assert got[2] == Note("Just as sharp", "is about as sharp as the sharpest.")
    assert got[1].line == "is the sharpest of the two, with no blown highlights."


def test_only_a_shot_strictly_sharper_than_the_pick_is_the_sharpest() -> None:
    got = pile_notes({1: m(99.99), 2: m(100)}, 1)
    assert got[2].note == "Sharpest"


def test_a_pick_at_exactly_as_sharp_is_about_as_sharp() -> None:
    got = pile_notes({1: m(90), 2: m(100)}, 1)
    assert got[1] == Note(
        "Our pick", "is about as sharp as the sharpest, with better light or more detail."
    )
    below = pile_notes({1: m(89.9), 2: m(100)}, 1)
    assert below[1].line == "has the best mix of sharpness, light and detail."
