"""Minimal, deterministic DNG 1.4 files for RAW tests, written by hand (no extra dependencies).

Layout (little-endian TIFF):

    header | IFD0 | raw SubIFD (with a preview) | Exif IFD | preview JPEG | raw strip

With `preview=True`, IFD0 is a baseline JPEG preview of the scene (NewSubFileType 1,
Compression 7) and the 16-bit RGGB mosaic sits in a SubIFD. With `preview=False`, IFD0 is
the mosaic itself. Either way IFD0 carries Make, Model, Orientation, the DNG colour tags and
an Exif IFD with the capture time.
"""

from __future__ import annotations

import struct
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from tests.fixtures.images import Exif, encode_jpeg, resize, scene

# TIFF field types.
_BYTE, _ASCII, _SHORT, _LONG, _RATIONAL, _SRATIONAL = 1, 2, 3, 4, 5, 10
_FORMAT = {_BYTE: "B", _ASCII: "B", _SHORT: "H", _LONG: "I"}

# Tags.
_NEW_SUBFILE_TYPE = 254
_IMAGE_WIDTH = 256
_IMAGE_LENGTH = 257
_BITS_PER_SAMPLE = 258
_COMPRESSION = 259
_PHOTOMETRIC = 262
_MAKE = 271
_MODEL = 272
_STRIP_OFFSETS = 273
_ORIENTATION = 274
_SAMPLES_PER_PIXEL = 277
_ROWS_PER_STRIP = 278
_STRIP_BYTE_COUNTS = 279
_PLANAR_CONFIG = 284
_DATE_TIME = 306
_SUB_IFDS = 330
_CFA_REPEAT_PATTERN_DIM = 33421
_CFA_PATTERN = 33422
_EXIF_IFD = 34665
_DATE_TIME_ORIGINAL = 36867
_OFFSET_TIME_ORIGINAL = 36881
_SUBSEC_TIME_ORIGINAL = 37521
_DNG_VERSION = 50706
_DNG_BACKWARD_VERSION = 50707
_UNIQUE_CAMERA_MODEL = 50708
_BLACK_LEVEL = 50714
_WHITE_LEVEL = 50717
_COLOR_MATRIX_1 = 50721
_AS_SHOT_NEUTRAL = 50728
_CALIBRATION_ILLUMINANT_1 = 50778

_PHOTOMETRIC_YCBCR = 6
_PHOTOMETRIC_CFA = 32803
_COMPRESSION_NONE = 1
_COMPRESSION_JPEG = 7
_D65 = 21

DEFAULT_EXIF = Exif(make="Culler", model="Synthetic DNG", taken="2024:01:01 12:00:00")


@dataclass(frozen=True)
class _Entry:
    tag: int
    type: int
    count: int
    data: bytes  # the value, already packed little-endian


def _ints(tag: int, type_: int, values: Sequence[int]) -> _Entry:
    fmt = "<" + _FORMAT[type_] * len(values)
    return _Entry(tag, type_, len(values), struct.pack(fmt, *values))


def _short(tag: int, *values: int) -> _Entry:
    return _ints(tag, _SHORT, values)


def _long(tag: int, *values: int) -> _Entry:
    return _ints(tag, _LONG, values)


def _bytes(tag: int, *values: int) -> _Entry:
    return _ints(tag, _BYTE, values)


def _ascii(tag: int, text: str) -> _Entry:
    data = text.encode("ascii") + b"\x00"
    return _Entry(tag, _ASCII, len(data), data)


def _rationals(tag: int, type_: int, pairs: Sequence[tuple[int, int]]) -> _Entry:
    fmt = "<" + ("ii" if type_ == _SRATIONAL else "II") * len(pairs)
    flat = [v for pair in pairs for v in pair]
    return _Entry(tag, type_, len(pairs), struct.pack(fmt, *flat))


def _ifd(entries: Sequence[_Entry], offset: int) -> bytes:
    """One IFD at file `offset`: sorted entry table, next-IFD 0, then values over 4 bytes."""
    ordered = sorted(entries, key=lambda e: e.tag)
    table_size = 2 + 12 * len(ordered) + 4
    table = struct.pack("<H", len(ordered))
    extra = b""
    for e in ordered:
        if len(e.data) <= 4:
            field = e.data.ljust(4, b"\x00")
        else:
            field = struct.pack("<I", offset + table_size + len(extra))
            extra += e.data + b"\x00" * (len(e.data) % 2)  # keep values word-aligned
        table += struct.pack("<HHI", e.tag, e.type, e.count) + field
    return table + struct.pack("<I", 0) + extra


def _mosaic(seed: int, width: int, height: int) -> bytes:
    """RGGB Bayer mosaic of the scene, 16-bit little-endian, full range (0..65535)."""
    img = scene(seed, width, height).astype(np.uint16) * 257
    out = np.empty((height, width), dtype="<u2")
    out[0::2, 0::2] = img[0::2, 0::2, 0]  # R
    out[0::2, 1::2] = img[0::2, 1::2, 1]  # G
    out[1::2, 0::2] = img[1::2, 0::2, 1]  # G
    out[1::2, 1::2] = img[1::2, 1::2, 2]  # B
    return out.tobytes()


def _raw_entries(width: int, height: int, strip_offset: int, strip_size: int) -> list[_Entry]:
    return [
        _long(_NEW_SUBFILE_TYPE, 0),
        _long(_IMAGE_WIDTH, width),
        _long(_IMAGE_LENGTH, height),
        _short(_BITS_PER_SAMPLE, 16),
        _short(_COMPRESSION, _COMPRESSION_NONE),
        _short(_PHOTOMETRIC, _PHOTOMETRIC_CFA),
        _long(_STRIP_OFFSETS, strip_offset),
        _short(_SAMPLES_PER_PIXEL, 1),
        _long(_ROWS_PER_STRIP, height),
        _long(_STRIP_BYTE_COUNTS, strip_size),
        _short(_PLANAR_CONFIG, 1),
        _short(_CFA_REPEAT_PATTERN_DIM, 2, 2),
        _bytes(_CFA_PATTERN, 0, 1, 1, 2),  # R G / G B
        _long(_BLACK_LEVEL, 0),
        _long(_WHITE_LEVEL, 65535),
    ]


def _preview_entries(
    width: int, height: int, strip_offset: int, strip_size: int, sub_ifd: int
) -> list[_Entry]:
    return [
        _long(_NEW_SUBFILE_TYPE, 1),
        _long(_IMAGE_WIDTH, width),
        _long(_IMAGE_LENGTH, height),
        _short(_BITS_PER_SAMPLE, 8, 8, 8),
        _short(_COMPRESSION, _COMPRESSION_JPEG),
        _short(_PHOTOMETRIC, _PHOTOMETRIC_YCBCR),
        _long(_STRIP_OFFSETS, strip_offset),
        _short(_SAMPLES_PER_PIXEL, 3),
        _long(_ROWS_PER_STRIP, height),
        _long(_STRIP_BYTE_COUNTS, strip_size),
        _short(_PLANAR_CONFIG, 1),
        _long(_SUB_IFDS, sub_ifd),
    ]


def _camera_entries(meta: Exif, orientation: int, exif_ifd: int) -> list[_Entry]:
    """IFD0 tags that describe the camera and colour, whichever image IFD0 holds."""
    identity = [(1, 1) if row == col else (0, 1) for row in range(3) for col in range(3)]
    return [
        _ascii(_MAKE, meta.make),
        _ascii(_MODEL, meta.model),
        _short(_ORIENTATION, orientation),
        _ascii(_DATE_TIME, meta.taken),
        _long(_EXIF_IFD, exif_ifd),
        _bytes(_DNG_VERSION, 1, 4, 0, 0),
        _bytes(_DNG_BACKWARD_VERSION, 1, 4, 0, 0),
        _ascii(_UNIQUE_CAMERA_MODEL, f"{meta.make} {meta.model}"),
        _rationals(_COLOR_MATRIX_1, _SRATIONAL, identity),
        _rationals(_AS_SHOT_NEUTRAL, _RATIONAL, [(1, 1)] * 3),
        _short(_CALIBRATION_ILLUMINANT_1, _D65),
    ]


def _exif_entries(meta: Exif) -> list[_Entry]:
    return [
        _ascii(_DATE_TIME_ORIGINAL, meta.taken),
        _ascii(_OFFSET_TIME_ORIGINAL, meta.offset),
        _ascii(_SUBSEC_TIME_ORIGINAL, meta.subsec),
    ]


def make_dng(
    width: int = 600,
    height: int = 400,
    *,
    seed: int = 0,
    preview: bool = True,
    preview_edge: int = 1024,
    orientation: int = 1,
    exif: Exif | None = None,
) -> bytes:
    """A minimal valid DNG of `scene(seed, width, height)`. Same arguments, same bytes.

    `orientation` is the TIFF Orientation tag (`exif.orientation` is not used)."""
    meta = exif or DEFAULT_EXIF
    mosaic = _mosaic(seed, width, height)
    jpeg, pw, ph = b"", 0, 0
    if preview:
        scale = preview_edge / max(width, height)
        pw, ph = round(width * scale), round(height * scale)
        jpeg = encode_jpeg(resize(scene(seed, width, height), pw, ph), quality=90)

    # Sizes don't depend on offsets, so lay out with zeros first, then fill in.
    def ifd0(exif_at: int, sub_at: int, jpeg_at: int, raw_at: int) -> list[_Entry]:
        camera = _camera_entries(meta, orientation, exif_at)
        if preview:
            return _preview_entries(pw, ph, jpeg_at, len(jpeg), sub_at) + camera
        return _raw_entries(width, height, raw_at, len(mosaic)) + camera

    def sub(raw_at: int) -> list[_Entry]:
        return _raw_entries(width, height, raw_at, len(mosaic)) if preview else []

    size0 = len(_ifd(ifd0(0, 0, 0, 0), 0))
    size_sub = len(_ifd(sub(0), 0)) if preview else 0
    size_exif = len(_ifd(_exif_entries(meta), 0))
    at0 = 8
    at_sub = at0 + size0
    at_exif = at_sub + size_sub
    at_jpeg = at_exif + size_exif
    at_raw = at_jpeg + len(jpeg) + len(jpeg) % 2

    out = bytearray(b"II*\x00" + struct.pack("<I", at0))
    out += _ifd(ifd0(at_exif, at_sub, at_jpeg, at_raw), at0)
    if preview:
        out += _ifd(sub(at_raw), at_sub)
    out += _ifd(_exif_entries(meta), at_exif)
    out += jpeg + b"\x00" * (len(jpeg) % 2)
    assert len(out) == at_raw
    out += mosaic
    return bytes(out)


__all__ = ["DEFAULT_EXIF", "make_dng"]
