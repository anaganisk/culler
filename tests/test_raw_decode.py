"""RAW previews for every format (R9): embedded preview first, half-size demosaic otherwise."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import rawpy
from PIL import Image

from culler.analyze import decode as decode_module
from culler.analyze.decode import Decoded, DecodeError, UnsupportedFormat, decode
from culler.scan.pairing import role_of
from tests.fixtures import assert_in_temp
from tests.fixtures.dng import make_dng
from tests.fixtures.images import RGB, Exif, encode_jpeg, fake_raw, scene

META = Exif(
    make="Fujifilm", model="X-T5", taken="2024:05:06 07:08:09", subsec="123", offset="+05:30"
)


def _write(tmp_path: Path, data: bytes, name: str) -> Path:
    path = tmp_path / name
    assert_in_temp(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def _diff(img: Image.Image, expected: RGB) -> float:
    """Mean absolute difference after scaling `expected` to the decoded size."""
    ref = Image.fromarray(np.ascontiguousarray(expected)).resize(img.size)
    return float(np.abs(np.asarray(img, np.float32) - np.asarray(ref, np.float32)).mean())


def _corr(img: Image.Image, expected: RGB) -> float:
    """Correlation of the grey levels after scaling `expected` to the decoded size."""
    ref = Image.fromarray(np.ascontiguousarray(expected)).resize(img.size).convert("L")
    a = np.asarray(img.convert("L"), np.float64).ravel()
    return float(np.corrcoef(a, np.asarray(ref, np.float64).ravel())[0, 1])


def test_embedded_preview(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng(exif=META, seed=4), "a.DNG")
    d = decode(path, "raw", 512)
    assert d.source == "embedded"
    assert max(d.image.size) <= 512
    assert d.image.mode == "RGB"
    assert (d.width, d.height) == (600, 400)
    assert d.camera == "Fujifilm X-T5"
    assert d.taken_at == "2024-05-06 07:08:09.123"
    assert d.tz_offset == "+05:30"
    assert _diff(d.image, scene(4, 600, 400)) < 12


def test_no_preview_demosaics(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng(preview=False, exif=META, seed=4), "b.dng")
    d = decode(path, "raw")
    assert d.source == "demosaic"
    assert d.image.size == (300, 200)
    assert (d.width, d.height) == (600, 400)
    assert d.camera == "Fujifilm X-T5"
    assert d.taken_at == "2024-05-06 07:08:09.123"
    assert _corr(d.image, scene(4, 600, 400)) > 0.6  # the scene, not noise
    assert _corr(d.image, scene(5, 600, 400)) < 0.5


def test_header_time_beats_librarys_synthetic_exif(tmp_path: Path) -> None:
    """LibRaw gives an EXIF-less preview its own EXIF (renamed camera, no sub-seconds)."""
    leica = Exif("Leica Camera AG", "LEICA Q2", "2024:06:13 10:00:00", subsec="250")
    d = decode(_write(tmp_path, make_dng(exif=leica), "L.DNG"), "raw")
    assert d.camera == "Leica Camera AG LEICA Q2"
    assert d.taken_at == "2024-06-13 10:00:00.250"


def test_small_preview_falls_back_to_demosaic(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng(preview_edge=320), "c.dng")
    d = decode(path, "raw")
    assert d.source == "demosaic"
    assert d.camera is not None


def test_preview_at_640_is_used(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng(preview_edge=640), "d.dng")
    assert decode(path, "raw").source == "embedded"


def _rotations(img: RGB) -> dict[int, RGB]:
    return {3: np.rot90(img, 2), 6: np.rot90(img, -1), 8: np.rot90(img, 1)}


@pytest.mark.parametrize("orientation", [3, 6, 8])
def test_flip_rotates_the_embedded_preview(tmp_path: Path, orientation: int) -> None:
    """The fixture's preview JPEG has no EXIF orientation, so LibRaw's flip decides."""
    path = _write(tmp_path, make_dng(orientation=orientation, seed=9), "r.dng")
    d = decode(path, "raw")
    assert d.source == "embedded"
    portrait = orientation != 3
    assert (d.width, d.height) == ((400, 600) if portrait else (600, 400))
    assert (d.image.width < d.image.height) == portrait
    diffs = {o: _diff(d.image, img) for o, img in _rotations(scene(9, 600, 400)).items()}
    assert min(diffs, key=lambda o: diffs[o]) == orientation, diffs


def test_rotated_without_preview_is_portrait(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng(orientation=6, preview=False, seed=9), "p.dng")
    d = decode(path, "raw")
    assert d.source == "demosaic"
    assert (d.width, d.height) == (400, 600)
    assert d.image.size == (200, 300)
    diffs = {o: _diff(d.image, img) for o, img in _rotations(scene(9, 600, 400)).items()}
    assert min(diffs, key=lambda o: diffs[o]) == 6, diffs


UNICODE_NAME = "Café crème/Jalapeño 写真.DNG"


def _same(a: Decoded, b: Decoded) -> None:
    assert (a.source, a.width, a.height, a.taken_at, a.tz_offset, a.camera) == (
        b.source,
        b.width,
        b.height,
        b.taken_at,
        b.tz_offset,
        b.camera,
    )
    assert a.image.size == b.image.size
    assert np.array_equal(np.asarray(a.image), np.asarray(b.image))


@pytest.mark.parametrize("preview", [True, False])
def test_unicode_path_decodes_like_ascii(tmp_path: Path, preview: bool) -> None:
    """Runs on every OS, so Windows CI checks LibRaw at a non-ASCII path."""
    data = make_dng(exif=META, preview=preview, seed=4)
    ascii_path = _write(tmp_path, data, "plain.DNG")
    unicode_path = _write(tmp_path, data, UNICODE_NAME)
    assert not str(unicode_path).isascii()
    _same(decode(unicode_path, "raw"), decode(ascii_path, "raw"))


@pytest.mark.parametrize("preview", [True, False])
def test_file_object_branch_decodes_like_a_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, preview: bool
) -> None:
    """The Windows-only branch (rawpy reads an open file object), run on every OS."""
    data = make_dng(exif=META, preview=preview, seed=4)
    ascii_path = _write(tmp_path, data, "plain.DNG")
    unicode_path = _write(tmp_path, data, UNICODE_NAME)
    expected = decode(ascii_path, "raw")
    opened: list[Path] = []
    real_open = Path.open

    def tracking_open(self: Path, *args: Any, **kwargs: Any) -> Any:
        opened.append(self)
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(decode_module, "_WINDOWS", True)
    monkeypatch.setattr(Path, "open", tracking_open)
    _same(decode(unicode_path, "raw"), expected)
    assert opened == [unicode_path, unicode_path]  # rawpy's file object, then rawmeta
    opened.clear()
    decode(ascii_path, "raw")
    assert opened == [ascii_path]  # only rawmeta's header read: ASCII paths go to LibRaw


def test_fake_raw_is_a_decode_error(tmp_path: Path) -> None:
    path = _write(tmp_path, fake_raw("CR3", 1), "IMG_0001.CR3")
    with pytest.raises(DecodeError):
        decode(path, "raw")


def test_unsupported_raw_says_so_in_plain_words(tmp_path: Path) -> None:
    path = _write(tmp_path, fake_raw("CR3", 1), "IMG_0002.CR3")
    with pytest.raises(UnsupportedFormat) as info:
        decode(path, "raw")
    assert str(info.value) == "Culler can't read this kind of RAW file yet"
    assert isinstance(info.value, DecodeError)


def test_other_libraw_errors_are_plain_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing_imread(source: object) -> object:
        raise rawpy.LibRawIOError(b"Input/output error")

    monkeypatch.setattr(rawpy, "imread", failing_imread)
    path = _write(tmp_path, make_dng(), "a.dng")
    with pytest.raises(DecodeError) as info:
        decode(path, "raw")
    assert not isinstance(info.value, UnsupportedFormat)
    assert str(info.value) == "Input/output error"


def test_empty_raw_is_a_decode_error(tmp_path: Path) -> None:
    with pytest.raises(DecodeError):
        decode(_write(tmp_path, b"", "empty.NEF"), "raw")


def test_tif_that_is_a_raw_decodes_through_rawpy(tmp_path: Path) -> None:
    """Kodak DCS RAWs are TIFFs Pillow can't open; LibRaw can."""
    path = _write(tmp_path, make_dng(preview=False, exif=META), "dcs.tif")
    assert role_of(path.name) == "image"
    d = decode(path, "image")
    assert d.source == "demosaic"
    assert d.camera == "Fujifilm X-T5"


def test_tif_whose_first_image_is_a_thumbnail_decodes_as_raw(tmp_path: Path) -> None:
    """Kodak DCS / DNG-style TIFFs whose IFD0 is a reduced-size image: Pillow would show only
    that thumbnail, at the thumbnail's size."""
    path = _write(tmp_path, make_dng(exif=META, seed=2), "dcs.TIF")
    d = decode(path, "image")
    assert d.source == "embedded"
    assert (d.width, d.height) == (600, 400)
    assert d.camera == "Fujifilm X-T5"


def test_plain_tiff_is_still_an_image(tmp_path: Path) -> None:
    buf = io.BytesIO()
    Image.fromarray(scene(5, 300, 200)).save(buf, "TIFF")
    d = decode(_write(tmp_path, buf.getvalue(), "scan.tif"), "image")
    assert d.source == "image"
    assert (d.width, d.height) == (300, 200)


def test_jpeg_with_a_raw_extension_decodes_through_pillow(tmp_path: Path) -> None:
    """Some phones and tools save JPEGs as .dng (seen on raw.pixls.us); LibRaw can't read them."""
    path = _write(tmp_path, encode_jpeg(scene(1, 900, 600), exif=META), "IMG_0001.dng")
    d = decode(path, "raw")
    assert d.source == "image"
    assert (d.width, d.height) == (900, 600)
    assert d.camera == "Fujifilm X-T5"


def test_broken_tif_is_still_a_decode_error(tmp_path: Path) -> None:
    with pytest.raises(DecodeError):
        decode(_write(tmp_path, b"This is not a TIFF.\n", "bad.tiff"), "image")


def test_jpeg_source_is_image(tmp_path: Path) -> None:
    path = _write(tmp_path, encode_jpeg(scene(1), exif=META), "a.jpg")
    assert decode(path, "jpeg").source == "image"


@pytest.mark.parametrize(
    "ext", [".arq", ".sti", ".mdc", ".cam", ".lri", ".cs1", ".rwz", ".mfw", ".cap", ".rdc"]
)
def test_more_raw_extensions(ext: str) -> None:
    assert role_of(f"photo{ext.upper()}") == "raw"


def test_tiff_stays_an_image() -> None:
    assert role_of("scan.tif") == role_of("scan.TIFF") == "image"
