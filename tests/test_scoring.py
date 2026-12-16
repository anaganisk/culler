from __future__ import annotations

import pytest

from culler.group.scoring import Candidate, score_stack


def cand(
    pid: int,
    sharpness: float | None = 100.0,
    *,
    highlights: float | None = 0.0,
    shadows: float | None = 0.0,
    noise: float | None = 2.0,
    pixels: int | None = 1_000_000,
    taken_at: str | None = "2024-06-01 10:00:00",
    error: bool = False,
) -> Candidate:
    return Candidate(pid, sharpness, highlights, shadows, noise, pixels, taken_at, error)


def test_sharpest_wins_when_exposure_equal() -> None:
    pick, scores = score_stack([cand(1, 50.0), cand(2, 120.0), cand(3, 80.0)])
    assert pick == 2
    assert scores[2] > scores[3] > scores[1]


def test_blown_sharp_frame_loses_to_slightly_softer_clean_one() -> None:
    pick, _ = score_stack([cand(1, 100.0, highlights=0.5), cand(2, 90.0)])
    assert pick == 2


def test_formula() -> None:
    _, scores = score_stack(
        [
            cand(1, 100.0, highlights=0.1, shadows=0.05, noise=4.0, pixels=500),
            cand(2, 50.0, noise=2.0, pixels=1000),
        ]
    )
    assert scores[1] == pytest.approx(0.55 * 1 + 0.20 * 0.7 + 0.15 * 0.5 + 0.10 * 0.5)
    assert scores[2] == pytest.approx(0.55 * 0.5 + 0.20 * 1 + 0.15 * 1 + 0.10 * 1)


def test_zero_noise_counts_as_clean() -> None:
    _, scores = score_stack([cand(1, noise=0.0), cand(2, noise=0.0)])
    assert scores[1] == pytest.approx(1.0)
    assert scores[2] == pytest.approx(1.0)


def test_errored_photo_is_never_the_pick() -> None:
    pick, scores = score_stack([cand(1, 999.0, error=True), cand(2, 1.0, highlights=0.9)])
    assert pick == 2
    assert scores[1] == 0.0


def test_errored_photo_does_not_set_the_stack_max() -> None:
    _, scores = score_stack([cand(1, 999.0, pixels=10**9, error=True), cand(2, 10.0)])
    assert scores[2] == pytest.approx(1.0)


def test_all_errored_still_picks_one() -> None:
    pick, scores = score_stack(
        [
            cand(3, None, error=True, taken_at=None),
            cand(2, None, error=True, taken_at="2024-06-01 10:00:01"),
        ]
    )
    assert pick == 2
    assert scores == {2: 0.0, 3: 0.0}


def test_ties_go_to_earliest_taken_at_then_lowest_id() -> None:
    pick, _ = score_stack(
        [
            cand(1, taken_at="2024-06-01 10:00:00.200"),
            cand(2, taken_at="2024-06-01 10:00:00.100"),
            cand(3, taken_at="2024-06-01 10:00:00.100"),
        ]
    )
    assert pick == 2
    pick, _ = score_stack([cand(5, taken_at=None), cand(4, taken_at=None)])
    assert pick == 4
    pick, _ = score_stack([cand(1, taken_at=None), cand(2, taken_at="2024-06-01 10:00:00")])
    assert pick == 2  # a known time sorts before an unknown one


def test_missing_measurements_score_low_but_valid() -> None:
    pick, scores = score_stack(
        [cand(1, None, highlights=None, shadows=None, noise=None, pixels=None), cand(2)]
    )
    assert pick == 2
    assert 0.0 <= scores[1] < scores[2]


def test_scores_in_unit_range() -> None:
    members = [
        cand(i, s, highlights=h, shadows=sh, noise=n, pixels=p)
        for i, (s, h, sh, n, p) in enumerate(
            [
                (0.0, 1.0, 1.0, 50.0, 1),
                (500.0, 0.0, 0.0, 0.0, 10**8),
                (3.0, 0.3, 0.4, 1.0, 640 * 480),
                (None, None, None, None, None),
                (0.0, 0.0, 0.0, 0.0, 0),
            ]
        )
    ]
    _, scores = score_stack(members)
    assert set(scores) == {m.photo_id for m in members}
    assert all(0.0 <= v <= 1.0 for v in scores.values())


def test_empty_stack_is_an_error() -> None:
    with pytest.raises(ValueError):
        score_stack([])
