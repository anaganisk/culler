"""Capture time and camera straight from RAW headers (R10), reading at most 512 KiB."""

from __future__ import annotations

import struct
from pathlib import Path
from typing import IO, Any

import numpy as np
import pytest

from culler.analyze.rawmeta import READ_LIMIT, RawMeta, format_taken, read_raw_metadata
from tests.fixtures import assert_in_temp
from tests.fixtures.dng import make_dng
from tests.fixtures.images import Exif, encode_jpeg, fake_raw, scene

NONE = RawMeta(taken_at=None, tz_offset=None, camera=None, orientation=None)
META = Exif(
    make="Fujifilm", model="X-T5", taken="2024:05:06 07:08:09", subsec="123", offset="+05:30"
)

_MAKE, _MODEL, _ORIENTATION = 271, 272, 274
_DATE_TIME_ORIGINAL, _OFFSET_TIME_ORIGINAL, _SUBSEC_TIME_ORIGINAL = 36867, 36881, 37521
_CANON_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")


def _write(tmp_path: Path, data: bytes, name: str) -> Path:
    path = tmp_path / name
    assert_in_temp(path)
    path.write_bytes(data)
    return path


def _tiff(entries: list[tuple[int, str]]) -> bytes:
    """A little-endian TIFF whose IFD0 holds the given ASCII tags (long values after the table)."""
    ordered = sorted(entries)
    table_end = 8 + 2 + 12 * len(ordered) + 4
    table = struct.pack("<H", len(ordered))
    values = b""
    for tag, text in ordered:
        data = text.encode("ascii") + b"\x00"
        if len(data) <= 4:
            field = data.ljust(4, b"\x00")
        else:
            field = struct.pack("<I", table_end + len(values))
            values += data
        table += struct.pack("<HHI", tag, 2, len(data)) + field
    return b"II*\x00" + struct.pack("<I", 8) + table + struct.pack("<I", 0) + values


def _box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I", 8 + len(payload)) + kind + payload


def test_dng_gives_the_exif_values(tmp_path: Path) -> None:
    path = _write(tmp_path, make_dng(exif=META, orientation=6), "a.DNG")
    assert read_raw_metadata(path) == RawMeta(
        taken_at="2024-05-06 07:08:09.123",
        tz_offset="+05:30",
        camera="Fujifilm X-T5",
        orientation=6,
    )


def test_dng_without_preview(tmp_path: Path) -> None:
    meta = read_raw_metadata(_write(tmp_path, make_dng(preview=False, exif=META), "b.dng"))
    assert meta.camera == "Fujifilm X-T5"
    assert meta.taken_at == "2024-05-06 07:08:09.123"


def test_random_bytes_give_nothing(tmp_path: Path) -> None:
    data = np.random.default_rng(1).integers(0, 256, 4096, dtype=np.uint8).tobytes()
    assert read_raw_metadata(_write(tmp_path, data, "r.raw")) == NONE
    assert read_raw_metadata(_write(tmp_path, fake_raw("CR3", 2), "f.CR3")) == NONE
    assert read_raw_metadata(_write(tmp_path, b"", "empty.nef")) == NONE


def test_missing_file_gives_nothing(tmp_path: Path) -> None:
    assert read_raw_metadata(tmp_path / "gone.dng") == NONE


@pytest.mark.parametrize("data", [b"II*\x00", b"II*\x00\x08\x00", b"MM\x00*\x00\x00\x00\x08\x00"])
def test_truncated_tiff_header_gives_nothing(tmp_path: Path, data: bytes) -> None:
    assert read_raw_metadata(_write(tmp_path, data, "t.nef")) == NONE


def test_any_truncation_never_raises(tmp_path: Path) -> None:
    whole = make_dng(exif=META)[:4096]
    for n in range(0, len(whole), 7):
        read_raw_metadata(_write(tmp_path, whole[:n], "cut.dng"))  # must not raise


def test_ifd_pointing_outside_the_file_gives_nothing(tmp_path: Path) -> None:
    data = b"II*\x00" + struct.pack("<I", 10_000_000) + bytes(64)
    assert read_raw_metadata(_write(tmp_path, data, "far.arw")) == NONE


def test_reads_at_most_512_kib(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = _write(tmp_path, make_dng(2000, 1500, exif=META), "big.dng")
    assert path.stat().st_size > 4 * READ_LIMIT
    assert READ_LIMIT == 512 * 1024
    read = 0
    real_open = Path.open

    class Counting:
        def __init__(self, f: IO[bytes]) -> None:
            self.f = f

        def __enter__(self) -> Counting:
            return self

        def __exit__(self, *exc: object) -> None:
            self.f.close()

        def read(self, n: int = -1) -> bytes:
            nonlocal read
            data = self.f.read(n)
            read += len(data)
            return data

        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"unexpected file method {name}")

    def counting_open(self: Path, *args: Any, **kwargs: Any) -> Counting:
        return Counting(real_open(self, *args, **kwargs))

    monkeypatch.setattr(Path, "open", counting_open)
    meta = read_raw_metadata(path)
    assert meta.camera == "Fujifilm X-T5"
    assert 0 < read <= READ_LIMIT


def test_ifd0_at_the_end_of_the_file(tmp_path: Path) -> None:
    """Phase One IIQ: the TIFF header points at an IFD0 near the end of a large file."""
    tiff = _tiff([(_MAKE, "Phase One A/S"), (_MODEL, "P65+")])
    far = 3 * READ_LIMIT
    table = bytearray(tiff[8:])  # IFD0 and its values, moved to `far`
    for i in range(2):  # shift the two value offsets by the move
        field = 2 + 12 * i + 8
        (value_at,) = struct.unpack_from("<I", table, field)
        struct.pack_into("<I", table, field, value_at - 8 + far)
    data = b"II*\x00" + struct.pack("<I", far) + b"IIII" + bytes(far - 12) + table + bytes(800)
    assert read_raw_metadata(_write(tmp_path, data, "CF000001.IIQ")).camera == "Phase One A/S P65+"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2024:05:06 07:08:09", "2024-05-06 07:08:09"),
        ("2024-05-06 07:08:09", "2024-05-06 07:08:09"),
        ("2021.01.11 11.18.19", "2021-01-11 11:18:19"),  # Nikon Scan
        ("2024:05:06T07:08:09", "2024-05-06 07:08:09"),
        ("0000:00:00 00:00:00", None),  # "unknown" in EXIF
        ("    :  :     :  :  ", None),
        ("2024:05:06", None),
        (None, None),
    ],
)
def test_format_taken(raw: str | None, expected: str | None) -> None:
    assert format_taken(raw) == expected


def test_orf_and_rw2_magics(tmp_path: Path) -> None:
    body = _tiff([(_MAKE, "OLYMPUS"), (_MODEL, "E-M1")])[4:]
    for magic, name in ((b"IIRO", "a.ORF"), (b"IIRS", "b.ORF"), (b"IIU\x00", "c.RW2")):
        meta = read_raw_metadata(_write(tmp_path, magic + body, name))
        assert meta.camera == "OLYMPUS E-M1", name


def test_big_endian_tiff(tmp_path: Path) -> None:
    text = b"NIKON\x00"
    entry = struct.pack(">HHII", _MAKE, 2, len(text), 26)
    data = b"MM\x00*" + struct.pack(">I", 8) + struct.pack(">H", 1) + entry + bytes(4) + text
    assert read_raw_metadata(_write(tmp_path, data, "a.NEF")).camera == "NIKON"


def test_cr3_boxes(tmp_path: Path) -> None:
    cmt1 = _tiff([(_MAKE, "Canon"), (_MODEL, "Canon EOS R5")])
    cmt2 = _tiff(
        [
            (_DATE_TIME_ORIGINAL, "2024:07:08 09:10:11"),
            (_SUBSEC_TIME_ORIGINAL, "45"),
            (_OFFSET_TIME_ORIGINAL, "-04:00"),
        ]
    )
    canon = _box(
        b"uuid",
        _CANON_UUID
        + _box(b"CNCV", b"CanonCR3_001/00.09.00/00.00.00")
        + _box(b"CMT1", cmt1)
        + _box(b"CMT2", cmt2),
    )
    data = (
        _box(b"ftyp", b"crx " + struct.pack(">I", 1) + b"crx isom")
        + _box(b"moov", _box(b"mvhd", bytes(100)) + canon)
        + _box(b"mdat", bytes(256))
    )
    meta = read_raw_metadata(_write(tmp_path, data, "IMG_0001.CR3"))
    assert meta == RawMeta(
        taken_at="2024-07-08 09:10:11.450",
        tz_offset="-04:00",
        camera="Canon Canon EOS R5",
        orientation=None,
    )


def test_cr3_without_canon_box_gives_nothing(tmp_path: Path) -> None:
    data = _box(b"ftyp", b"crx " + bytes(4)) + _box(b"moov", _box(b"mvhd", bytes(100)))
    assert read_raw_metadata(_write(tmp_path, data, "x.CR3")) == NONE


def test_raf_embedded_jpeg(tmp_path: Path) -> None:
    exif = Exif("FUJIFILM", "X-T5", "2024:06:01 10:00:00", subsec="200", orientation=8)
    jpeg = encode_jpeg(scene(3, 240, 160), exif=exif)
    header = b"FUJIFILMCCD-RAW 0201FF383501".ljust(84, b"\x00")
    offset = 160
    header += struct.pack(">II", offset, len(jpeg))
    data = header.ljust(offset, b"\x00") + jpeg + bytes(1024)
    meta = read_raw_metadata(_write(tmp_path, data, "DSCF0001.RAF"))
    assert meta == RawMeta(
        taken_at="2024-06-01 10:00:00.200",
        tz_offset="+00:00",
        camera="FUJIFILM X-T5",
        orientation=8,
    )


def test_raf_with_bad_jpeg_pointer_gives_nothing(tmp_path: Path) -> None:
    header = b"FUJIFILMCCD-RAW ".ljust(84, b"\x00") + struct.pack(">II", 9_999_999, 50)
    assert read_raw_metadata(_write(tmp_path, header + bytes(64), "x.RAF")) == NONE


def test_exif_ifd_pointer_of_type_ifd(tmp_path: Path) -> None:
    """Some writers store the Exif IFD pointer as TIFF type 13 (IFD) rather than LONG."""
    stamp = b"2024:05:06 07:08:09\x00"
    ifd0_len = 2 + 12 + 4
    exif_at = 8 + ifd0_len
    value_at = exif_at + 2 + 12 + 4
    ifd0 = struct.pack("<H", 1) + struct.pack("<HHII", 34665, 13, 1, exif_at) + struct.pack("<I", 0)
    exif = (
        struct.pack("<H", 1)
        + struct.pack("<HHII", _DATE_TIME_ORIGINAL, 2, len(stamp), value_at)
        + struct.pack("<I", 0)
    )
    data = b"II*\x00" + struct.pack("<I", 8) + ifd0 + exif + stamp
    meta = read_raw_metadata(_write(tmp_path, data, "ifd13.DNG"))
    assert meta.taken_at == "2024-05-06 07:08:09"
