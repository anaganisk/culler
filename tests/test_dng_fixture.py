"""The generated DNG fixture really is a DNG that LibRaw (through rawpy) reads."""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
import pytest
import rawpy
from PIL import Image

from tests.fixtures import assert_in_temp
from tests.fixtures.dng import make_dng
from tests.fixtures.images import Exif


def _write(tmp_path: Path, data: bytes, name: str = "a.dng") -> Path:
    path = tmp_path / name
    assert_in_temp(path)
    path.write_bytes(data)
    return path


def test_preview_is_a_jpeg_at_the_preview_edge(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng(600, 400, preview_edge=512))
    with rawpy.imread(str(path)) as raw:
        thumb = raw.extract_thumb()
        assert (raw.sizes.raw_width, raw.sizes.raw_height) == (600, 400)
    assert thumb.format == rawpy.ThumbFormat.JPEG
    with Image.open(io.BytesIO(thumb.data)) as img:
        assert img.format == "JPEG"
        assert max(img.size) == 512
        assert img.size == (512, 341)


def test_default_preview_edge(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng())
    with rawpy.imread(str(path)) as raw:
        thumb = raw.extract_thumb()
    with Image.open(io.BytesIO(thumb.data)) as img:
        assert max(img.size) == 1024


def test_without_preview_there_is_no_thumb_but_it_demosaics(tmp_path: Path) -> None:
    width, height = 600, 400
    path = _write(tmp_path, make_dng(width, height, preview=False))
    with rawpy.imread(str(path)) as raw:
        with pytest.raises((rawpy.LibRawNoThumbnailError, rawpy.LibRawUnsupportedThumbnailError)):
            raw.extract_thumb()
        rgb = raw.postprocess(half_size=True)
    assert rgb.ndim == 3
    assert rgb.shape[2] == 3
    assert abs(rgb.shape[0] - height // 2) <= 2
    assert abs(rgb.shape[1] - width // 2) <= 2


def test_demosaic_resembles_the_scene(tmp_path: Path) -> None:
    """The mosaic carries the scene, not noise: half-size output is mostly not flat."""
    path = _write(tmp_path, make_dng(preview=False, seed=3))
    with rawpy.imread(str(path)) as raw:
        rgb = raw.postprocess(half_size=True)
    assert float(rgb.std()) > 10.0


def test_same_seed_same_bytes() -> None:
    assert make_dng(seed=7) == make_dng(seed=7)
    assert make_dng(seed=7, preview=False) == make_dng(seed=7, preview=False)
    assert make_dng(seed=7) != make_dng(seed=8)


@pytest.mark.parametrize("preview", [True, False])
def test_orientation_becomes_flip(tmp_path: Path, preview: bool) -> None:
    path = _write(tmp_path, make_dng(orientation=6, preview=preview))
    with rawpy.imread(str(path)) as raw:
        assert raw.sizes.flip == 6


def test_unrotated_has_no_flip(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng())
    with rawpy.imread(str(path)) as raw:
        assert raw.sizes.flip == 0


def test_exif_fields_are_written() -> None:
    meta = Exif(
        make="Fujifilm",
        model="X-T5",
        taken="2024:05:06 07:08:09",
        subsec="123",
        offset="+05:30",
    )
    data = make_dng(exif=meta)
    for text in (b"Fujifilm", b"X-T5", b"2024:05:06 07:08:09", b"123\x00", b"+05:30"):
        assert text in data


def test_raw_values_follow_the_scene(tmp_path: Path) -> None:
    """The CFA mosaic is the scene's R/G/B sampled in an RGGB pattern, scaled to 16 bits."""
    from tests.fixtures.images import scene

    path = _write(tmp_path, make_dng(160, 128, seed=5, preview=False))
    with rawpy.imread(str(path)) as raw:
        mosaic = np.array(raw.raw_image_visible, dtype=np.uint16)
        pattern = np.array(raw.raw_pattern)
    img = scene(5, 160, 128).astype(np.uint16) * 257
    assert mosaic.shape == (128, 160)
    assert pattern.tolist() == [[0, 1], [3, 2]]
    assert np.array_equal(mosaic[0::2, 0::2], img[0::2, 0::2, 0])
    assert np.array_equal(mosaic[0::2, 1::2], img[0::2, 1::2, 1])
    assert np.array_equal(mosaic[1::2, 0::2], img[1::2, 0::2, 1])
    assert np.array_equal(mosaic[1::2, 1::2], img[1::2, 1::2, 2])
