"""Capture time, camera and orientation straight from a RAW file's header (R10).

Reads at most `READ_LIMIT` bytes from the start of the file (plus `FAR_WINDOW` bytes around
an IFD0 that lies past them) and never raises: anything it can't find or parse comes back as
None. Understood layouts:

- TIFF-family RAWs (DNG, NEF, ARW, CR2, PEF, ...): `II*\\0` / `MM\\0*`, plus Olympus ORF
  (`IIRO`, `IIRS`, `MMOR`) and Panasonic RW2 (`IIU\\0`). IFD0 has Make, Model, Orientation;
  its Exif IFD has the capture time. Phase One IIQ keeps IFD0 at the end of the file.
- Canon CR3 (ISO-BMFF): `moov` > Canon `uuid` > `CMT1` (a TIFF whose IFD0 has Make/Model)
  and `CMT2` (a TIFF whose IFD0 is the Exif IFD).
- Fujifilm RAF: the EXIF of the embedded JPEG whose offset and length sit at bytes 84 and 88.

Other formats give all-None: they are still previewed, but never join a burst.
"""

from __future__ import annotations

import re
import struct
from dataclasses import dataclass
from pathlib import Path

READ_LIMIT = 512 * 1024
FAR_WINDOW = 64 * 1024  # read from an IFD0 beyond READ_LIMIT

_MAKE, _MODEL, _ORIENTATION, _DATE_TIME = 271, 272, 274, 306
_EXIF_IFD = 34665
_DATE_TIME_ORIGINAL, _OFFSET_TIME_ORIGINAL, _SUBSEC_TIME_ORIGINAL = 36867, 36881, 37521
_TYPE_SIZE = {1: 1, 2: 1, 3: 2, 4: 4, 5: 8, 6: 1, 7: 1, 8: 2, 9: 4, 10: 8, 11: 4, 12: 8, 13: 4}
_MAX_ENTRIES = 1000

_TIFF_MAGICS = (b"II*\x00", b"MM\x00*", b"IIRO", b"IIRS", b"MMOR", b"IIU\x00")
_CANON_UUID = bytes.fromhex("85c0b687820f11e08111f4ce462b6a48")
_RAF_MAGIC = b"FUJIFILMCCD-RAW "


@dataclass(frozen=True)
class RawMeta:
    taken_at: str | None  # "YYYY-MM-DD HH:MM:SS[.mmm]", like `Decoded.taken_at`
    tz_offset: str | None  # "+05:30"
    camera: str | None  # "Make Model"
    orientation: int | None  # EXIF orientation 1..8


_NONE = RawMeta(None, None, None, None)


# 'YYYY:MM:DD HH:MM:SS', also with other separators ("2021.01.11 11.18.19" from Nikon Scan)
_TAKEN = re.compile(r"(\d{4})\D(\d\d)\D(\d\d)[ T](\d\d)\D(\d\d)\D(\d\d)")


def format_taken(taken: object, subsec: object = None) -> str | None:
    """EXIF 'YYYY:MM:DD HH:MM:SS' (+ sub-seconds) -> 'YYYY-MM-DD HH:MM:SS[.mmm]', else None."""
    match = _TAKEN.match(taken) if isinstance(taken, str) else None
    if match is None:
        return None
    year, month, day, hour, minute, second = match.groups()
    if year == "0000" or month == "00" or day == "00":  # EXIF's "unknown"
        return None
    out = f"{year}-{month}-{day} {hour}:{minute}:{second}"
    digits = str(subsec if subsec is not None else "").strip("\x00 ")
    if digits.isdigit():
        out += "." + digits[:3].ljust(3, "0")
    return out


def camera_name(make: object, model: object) -> str | None:
    text = f"{str(make or '').strip(chr(0) + ' ')} {str(model or '').strip(chr(0) + ' ')}"
    return text.strip() or None


def read_raw_metadata(path: Path) -> RawMeta:
    try:
        with path.open("rb") as f:
            data = f.read(READ_LIMIT)
            if data[:4] in _TIFF_MAGICS:
                end = "<" if data[:2] == b"II" else ">"
                (ifd0,) = struct.unpack_from(end + "I", data, 4)
                if ifd0 >= len(data):  # IFD0 past the head (Phase One IIQ): read around it
                    start = max(0, ifd0 - FAR_WINDOW)
                    f.seek(start)
                    window = f.read(ifd0 - start + FAR_WINDOW)
                    return _from_tags(_ifd_tags(window, -start, ifd0, end))
        return _parse(data)
    except (OSError, ValueError, IndexError, struct.error, RecursionError):
        return _NONE


def _parse(data: bytes) -> RawMeta:
    if data[:4] in _TIFF_MAGICS:
        return _from_tags(_tiff_tags(data, 0))
    if data[4:12] == b"ftypcrx ":
        return _cr3(data)
    if data[:16] == _RAF_MAGIC:
        return _raf(data)
    return _NONE


def _from_tags(tags: dict[int, object]) -> RawMeta:
    orientation = tags.get(_ORIENTATION)
    taken = tags.get(_DATE_TIME_ORIGINAL) or tags.get(_DATE_TIME)
    offset = tags.get(_OFFSET_TIME_ORIGINAL)
    return RawMeta(
        taken_at=format_taken(taken, tags.get(_SUBSEC_TIME_ORIGINAL)),
        tz_offset=(offset.strip("\x00 ") or None) if isinstance(offset, str) else None,
        camera=camera_name(tags.get(_MAKE), tags.get(_MODEL)),
        orientation=orientation if isinstance(orientation, int) and 1 <= orientation <= 8 else None,
    )


# --- TIFF ------------------------------------------------------------------------------------


def _tiff_tags(data: bytes, base: int) -> dict[int, object]:
    """The tags we want from IFD0 and its Exif IFD of the TIFF that starts at `base`."""
    order = data[base : base + 2]
    if order not in (b"II", b"MM"):
        return {}
    end = "<" if order == b"II" else ">"
    (ifd0,) = struct.unpack_from(end + "I", data, base + 4)
    return _ifd_tags(data, base, ifd0, end)


def _ifd_tags(data: bytes, base: int, ifd0: int, end: str) -> dict[int, object]:
    """The wanted tags of IFD0 at `ifd0` and of its Exif IFD. Offsets count from `data[base]`,
    which may lie before `data` (a window read from the middle of a file)."""
    tags = _ifd(data, base, base + ifd0, end)
    exif_at = tags.pop(_EXIF_IFD, None)
    if isinstance(exif_at, int):
        for tag, value in _ifd(data, base, base + exif_at, end).items():
            tags.setdefault(tag, value)
    return tags


_WANTED = {
    _MAKE,
    _MODEL,
    _ORIENTATION,
    _DATE_TIME,
    _EXIF_IFD,
    _DATE_TIME_ORIGINAL,
    _OFFSET_TIME_ORIGINAL,
    _SUBSEC_TIME_ORIGINAL,
}


def _ifd(data: bytes, base: int, at: int, end: str) -> dict[int, object]:
    """ASCII and SHORT/LONG values of the wanted tags in one IFD. Offsets are from `base`."""
    if at < max(base, 0) or at + 2 > len(data):
        return {}
    (count,) = struct.unpack_from(end + "H", data, at)
    count = min(count, _MAX_ENTRIES, (len(data) - at - 2) // 12)
    out: dict[int, object] = {}
    for i in range(count):
        tag, type_, n = struct.unpack_from(end + "HHI", data, at + 2 + 12 * i)
        if tag not in _WANTED:
            continue
        size = _TYPE_SIZE.get(type_, 0) * n
        field = at + 2 + 12 * i + 8
        if size > 4:
            (value_at,) = struct.unpack_from(end + "I", data, field)
            field = base + value_at
        if size == 0 or field < 0 or field + size > len(data):
            continue
        if type_ == 2:  # ASCII
            out[tag] = data[field : field + size].split(b"\x00", 1)[0].decode("latin-1").strip()
        elif type_ == 3:  # SHORT
            out[tag] = struct.unpack_from(end + "H", data, field)[0]
        elif type_ in (4, 13):  # LONG, IFD
            out[tag] = struct.unpack_from(end + "I", data, field)[0]
    return out


# --- CR3 -------------------------------------------------------------------------------------


def _boxes(data: bytes, start: int, stop: int) -> list[tuple[bytes, int, int]]:
    """(type, payload start, payload end) of the ISO-BMFF boxes in data[start:stop]."""
    out = []
    at = start
    while at + 8 <= stop:
        size, kind = struct.unpack_from(">I4s", data, at)
        header = 8
        if size == 1:
            if at + 16 > stop:
                break
            (size,) = struct.unpack_from(">Q", data, at + 8)
            header = 16
        elif size == 0:
            size = stop - at
        if size < header:
            break
        out.append((kind, at + header, min(at + size, stop)))
        at += size
    return out


def _cr3(data: bytes) -> RawMeta:
    tags: dict[int, object] = {}
    for kind, start, stop in _boxes(data, 0, len(data)):
        if kind != b"moov":
            continue
        for inner, i_start, i_stop in _boxes(data, start, stop):
            if inner != b"uuid" or data[i_start : i_start + 16] != _CANON_UUID:
                continue
            for item, c_start, _c_stop in _boxes(data, i_start + 16, i_stop):
                if item in (b"CMT1", b"CMT2"):
                    for tag, value in _tiff_tags(data, c_start).items():
                        tags.setdefault(tag, value)
    return _from_tags(tags)


# --- RAF -------------------------------------------------------------------------------------


def _raf(data: bytes) -> RawMeta:
    jpeg_at, jpeg_len = struct.unpack_from(">II", data, 84)
    jpeg = data[jpeg_at : jpeg_at + jpeg_len]
    if jpeg[:2] != b"\xff\xd8":
        return _NONE
    at = 2
    while at + 4 <= len(jpeg) and jpeg[at] == 0xFF:
        marker = jpeg[at + 1]
        (length,) = struct.unpack_from(">H", jpeg, at + 2)
        if marker == 0xE1 and jpeg[at + 4 : at + 10] == b"Exif\x00\x00":
            return _from_tags(_tiff_tags(jpeg, at + 10))
        if marker == 0xDA:  # start of scan: no EXIF before the image data
            break
        at += 2 + length
    return _NONE
