from __future__ import annotations

import io

import numpy as np
import pytest
from PIL import Image

from culler.analyze.metrics import luma, measure, noise_sigma
from culler.group.scoring import Candidate, score_stack
from tests.fixtures import images as im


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


def test_ties_prefer_the_copy_keeper() -> None:
    members = [cand(1), cand(2), cand(3)]
    assert score_stack(members, keepers={2})[0] == 2
    assert score_stack(members, keepers={3, 2})[0] == 2
    # a keeper doesn't beat a better score
    assert score_stack([cand(1, 200.0), cand(2)], keepers={2})[0] == 1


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


# --- through the real measurements (Ruling H) ------------------------------------------------


def as_jpeg(img: im.RGB, quality: int = 90) -> Image.Image:
    return Image.open(io.BytesIO(im.encode_jpeg(img, quality=quality))).convert("RGB")


def measured(pid: int, img: Image.Image) -> Candidate:
    m = measure(img)
    return Candidate(
        pid, m.sharpness, m.highlights, m.shadows, m.noise, img.width * img.height, None, False
    )


def test_noise_estimate_is_calibrated() -> None:
    flat = np.full((400, 600, 3), 128, np.uint8)
    sigma = noise_sigma(luma(Image.fromarray(im.add_noise(flat, 10.0, 1))))
    luma_sigma = 10.0 * float(np.sqrt(0.299**2 + 0.587**2 + 0.114**2))  # per-channel noise
    assert sigma == pytest.approx(luma_sigma, rel=0.1)


def test_pure_noise_has_almost_no_detail() -> None:
    flat = np.full((400, 600, 3), 128, np.uint8)
    noisy = measure(Image.fromarray(im.add_noise(flat, 30.0, 2)))
    sharp = measure(as_jpeg(im.scene(3)))
    assert noisy.sharpness < 0.1 * sharp.sharpness


def test_iso_series_picks_the_clean_frame() -> None:
    base = im.scene(11)
    frames = [as_jpeg(base, 95)] + [
        as_jpeg(im.add_noise(base, s, 20 + i), 95) for i, s in enumerate((10.0, 25.0, 45.0))
    ]
    pick, _ = score_stack([measured(i, f) for i, f in enumerate(frames)])
    assert pick == 0


def test_evenly_noisy_burst_picks_the_sharp_frame() -> None:
    """Every frame carries the same noise (sigma 15); only frame 1 is in focus."""
    base = im.scene(12)
    frames = []
    for i, blur in enumerate((1.0, 0.0, 1.5, 2.0, 1.2)):
        img = im.shift(base, 3 * i, i % 2)
        img = im.gaussian_blur(img, blur)
        frames.append(as_jpeg(im.add_noise(img, 15.0, 40 + i)))
    pick, _ = score_stack([measured(i, f) for i, f in enumerate(frames)])
    assert pick == 1


def test_sharp_noisy_frame_beats_slightly_soft_clean_one() -> None:
    """Detail that survives noise removal decides; noise only settles near-ties.

    A sharp frame with heavy noise (sigma 30) keeps its detail once the noise's share of
    the measurement is taken out, so it beats a visibly softer (blur 1.0) clean frame:
    noise can be reduced in editing, missed focus can't be recovered.
    """
    base = im.scene(13)
    noisy_sharp = as_jpeg(im.add_noise(base, 30.0, 50))
    clean_soft = as_jpeg(im.gaussian_blur(base, 1.0))
    pick, _ = score_stack([measured(1, noisy_sharp), measured(2, clean_soft)])
    assert pick == 1
