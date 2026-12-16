"""Decode photos at reduced size without reading more than needed.

- JPEG: Pillow's draft mode scales in the DCT, so a 24 MP file decodes at ~1/8 the cost.
- HEIC: through pillow-heif, when the `heic` extra is installed.
- RAW: the embedded preview through rawpy, when the `raw` extra is installed. A RAW with a
  JPEG partner is never decoded: the pair is analysed through its JPEG.
"""

from __future__ import annotations

import io
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from types import ModuleType

from PIL import ExifTags, Image, ImageOps

ANALYSIS_EDGE = 1024  # long edge used for measurements
THUMB_EDGE = 480
PREVIEW_EDGE = 2560

_SUBSEC = 0x9291
_OFFSET = 0x9011


class DecodeError(Exception):
    """The file is unreadable, truncated or not an image. Recorded, never fatal."""


class DecoderMissing(DecodeError):
    """Reading this file needs an optional extra that isn't installed."""


@dataclass(frozen=True)
class Decoded:
    image: Image.Image  # RGB, orientation applied, long edge <= the requested size
    width: int  # full size as displayed
    height: int
    taken_at: str | None
    tz_offset: str | None
    camera: str | None


def _optional(name: str) -> ModuleType | None:
    try:
        return import_module(name)
    except ImportError:
        return None


_heif_registered = False


def _register_heif() -> bool:
    global _heif_registered
    if not _heif_registered:
        heif = _optional("pillow_heif")
        if heif is None:
            return False
        heif.register_heif_opener()
        _heif_registered = True
    return True


def _exif_fields(img: Image.Image) -> tuple[str | None, str | None, str | None]:
    exif = img.getexif()
    sub = exif.get_ifd(ExifTags.IFD.Exif)
    taken = sub.get(ExifTags.Base.DateTimeOriginal) or exif.get(ExifTags.Base.DateTime)
    taken_at = None
    if isinstance(taken, str) and len(taken) >= 19 and taken[:4].isdigit():
        taken_at = taken[:10].replace(":", "-") + taken[10:19]
        subsec = str(sub.get(_SUBSEC, "")).strip()
        if subsec.isdigit():
            taken_at += "." + subsec[:3].ljust(3, "0")
    offset = sub.get(_OFFSET)
    make = str(exif.get(ExifTags.Base.Make, "")).strip("\x00 ")
    model = str(exif.get(ExifTags.Base.Model, "")).strip("\x00 ")
    camera = f"{make} {model}".strip() or None
    return taken_at, (str(offset) if offset else None), camera


def _finish(img: Image.Image, edge: int, full_size: tuple[int, int] | None = None) -> Decoded:
    """`full_size`: the stored size before any draft scaling (defaults to the current size)."""
    taken_at, offset, camera = _exif_fields(img)
    full_w, full_h = full_size or img.size
    orientation = img.getexif().get(ExifTags.Base.Orientation, 1)
    if orientation in (5, 6, 7, 8):
        full_w, full_h = full_h, full_w
    img.load()
    out = ImageOps.exif_transpose(img).convert("RGB")
    out.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    return Decoded(out, full_w, full_h, taken_at, offset, camera)


def _open_pillow(path: Path, edge: int) -> Decoded:
    try:
        with Image.open(path) as img:
            full_size = img.size
            if img.format == "JPEG":
                img.draft("RGB", (edge, edge))  # DCT scaling: decode only what's needed
            return _finish(img, edge, full_size)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise DecodeError(str(exc) or type(exc).__name__) from exc


def _open_raw(path: Path, edge: int) -> Decoded:
    rawpy = _optional("rawpy")
    if rawpy is None:
        raise DecoderMissing("RAW previews need the 'raw' extra (rawpy)")
    try:
        with rawpy.imread(str(path)) as raw:
            thumb = raw.extract_thumb()
    except Exception as exc:  # rawpy raises its own LibRaw error types
        raise DecodeError(str(exc) or type(exc).__name__) from exc
    if thumb.format == rawpy.ThumbFormat.JPEG:
        return _open_bytes(thumb.data, edge)
    return _finish(Image.fromarray(thumb.data), edge)


def _open_bytes(data: bytes, edge: int) -> Decoded:
    try:
        with Image.open(io.BytesIO(data)) as img:
            full_size = img.size
            img.draft("RGB", (edge, edge))
            return _finish(img, edge, full_size)
    except (OSError, SyntaxError, ValueError) as exc:
        raise DecodeError(str(exc) or type(exc).__name__) from exc


def decode(path: Path, role: str, edge: int = ANALYSIS_EDGE) -> Decoded:
    if role == "raw":
        return _open_raw(path, edge)
    if role == "heic" and not _register_heif():
        raise DecoderMissing("HEIC photos need the 'heic' extra (pillow-heif)")
    return _open_pillow(path, edge)
