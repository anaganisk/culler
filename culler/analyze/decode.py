"""Decode photos at reduced size without reading more than needed.

- JPEG: Pillow's draft mode scales in the DCT, so a 24 MP file decodes at ~1/8 the cost.
- HEIC: through pillow-heif, when the `heic` extra is installed.
- RAW (R9): the embedded preview through rawpy (LibRaw) when it is a usable size, otherwise a
  half-size demosaic. Capture time and camera come from the RAW header (`rawmeta`), else
  from the preview's EXIF. A RAW with a JPEG partner is never decoded: the pair is analysed
  through its JPEG.
  A "RAW" that is really a JPEG (some phones save those as .dng) is opened with Pillow.
- Full size (`full=True`, for 100%): nothing is shrunk; a RAW's embedded preview is used only
  when it is (almost) as big as the RAW itself, otherwise the RAW is demosaiced at full size.
- TIFF: Pillow first; a `.tif` Pillow can't open is retried as a RAW (Kodak DCS RAWs are TIFFs),
  and so is one whose first image is a thumbnail (Pillow would show only that).
"""

from __future__ import annotations

import io
import os
from contextlib import ExitStack
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from types import ModuleType
from typing import BinaryIO, Final

import numpy as np
import rawpy
from PIL import ExifTags, Image, ImageOps

from culler.analyze.rawmeta import camera_name, format_taken, read_raw_metadata

ANALYSIS_EDGE = 1024  # long edge used for measurements
THUMB_EDGE = 480
PREVIEW_EDGE = 2560
MIN_EMBEDDED_EDGE = 640  # a smaller embedded preview is too coarse: demosaic instead
FULL_EDGE: Final = 65_535  # full size: no photo is that big, so nothing is shrunk
FULL_EMBEDDED_SHARE: Final = 0.95  # at full size, a smaller embedded preview isn't used

_SUBSEC = 0x9291
_OFFSET = 0x9011


class DecodeError(Exception):
    """The file is unreadable, truncated or not an image. Recorded, never fatal."""


class UnsupportedFormat(DecodeError):
    """LibRaw doesn't read this kind of file. The message is a whole sentence for users."""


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
    source: str  # "embedded" (RAW preview) | "demosaic" (RAW data) | "image" (Pillow)


Fields = tuple[str | None, str | None, str | None]  # taken_at, tz_offset, camera

# LibRaw's sizes.flip -> the turn that shows the image upright.
_FLIP = {
    3: Image.Transpose.ROTATE_180,
    5: Image.Transpose.ROTATE_90,  # counter-clockwise
    6: Image.Transpose.ROTATE_270,  # clockwise
}
_TIF_EXTS = frozenset({".tif", ".tiff"})
_NEW_SUBFILE_TYPE = 254  # bit 0 set: a reduced-resolution copy of another image in the file
_JPEG_SOI = b"\xff\xd8\xff"
_WINDOWS = os.name == "nt"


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


def can_open_heic() -> bool:
    """Whether the 'heic' extra is installed. Without it, HEIC photos stay queued."""
    return _register_heif()


def _exif_fields(img: Image.Image) -> Fields:
    exif = img.getexif()
    sub = exif.get_ifd(ExifTags.IFD.Exif)
    taken = sub.get(ExifTags.Base.DateTimeOriginal) or exif.get(ExifTags.Base.DateTime)
    offset = sub.get(_OFFSET)
    camera = camera_name(exif.get(ExifTags.Base.Make), exif.get(ExifTags.Base.Model))
    return format_taken(taken, sub.get(_SUBSEC)), (str(offset) if offset else None), camera


def _shrink(img: Image.Image, edge: int) -> Image.Image:
    out = img.convert("RGB")
    out.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    return out


def _finish(img: Image.Image, edge: int, full_size: tuple[int, int] | None = None) -> Decoded:
    """`full_size`: the stored size before any draft scaling (defaults to the current size)."""
    taken_at, offset, camera = _exif_fields(img)
    full_w, full_h = full_size or img.size
    orientation = img.getexif().get(ExifTags.Base.Orientation, 1)
    if orientation in (5, 6, 7, 8):
        full_w, full_h = full_h, full_w
    img.load()
    out = _shrink(ImageOps.exif_transpose(img), edge)
    return Decoded(out, full_w, full_h, taken_at, offset, camera, "image")


def _open_pillow(path: Path, edge: int) -> Decoded:
    try:
        with Image.open(path) as img:
            full_size = img.size
            if img.format == "JPEG":
                img.draft("RGB", (edge, edge))  # DCT scaling: decode only what's needed
            return _finish(img, edge, full_size)
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError) as exc:
        raise DecodeError(str(exc) or type(exc).__name__) from exc


def _turn(img: Image.Image, flip: int) -> Image.Image:
    return img.transpose(_FLIP[flip]) if flip in _FLIP else img


def _embedded(
    raw: rawpy.RawPy, edge: int, flip: int, min_edge: float = MIN_EMBEDDED_EDGE
) -> tuple[Image.Image, Fields] | None:
    """The embedded preview, upright and shrunk, or None if it's missing, unusable or its long
    edge is under `min_edge`."""
    try:
        thumb = raw.extract_thumb()
    except rawpy.LibRawError:
        return None
    if thumb.format == rawpy.ThumbFormat.BITMAP and isinstance(thumb.data, np.ndarray):
        img = Image.fromarray(thumb.data)
        if max(img.size) < min_edge:
            return None
        return _shrink(_turn(img, flip), edge), (None, None, None)
    if thumb.format != rawpy.ThumbFormat.JPEG or not isinstance(thumb.data, bytes):
        return None
    try:
        with Image.open(io.BytesIO(thumb.data)) as jpeg:
            if max(jpeg.size) < min_edge:
                return None
            jpeg.draft("RGB", (edge, edge))
            fields = _exif_fields(jpeg)
            jpeg.load()
            if ExifTags.Base.Orientation in jpeg.getexif():
                upright = ImageOps.exif_transpose(jpeg)
            else:  # no EXIF orientation in the preview: LibRaw's flip decides
                upright = _turn(jpeg, flip)
            return _shrink(upright, edge), fields
    except (OSError, SyntaxError, ValueError, Image.DecompressionBombError):
        return None  # an unreadable preview: demosaic instead


def _rawpy_source(path: Path, stack: ExitStack) -> str | BinaryIO:
    """What to hand rawpy.imread. LibRaw opens paths with narrow (ANSI) characters on Windows,
    so a non-ASCII path there is opened by Python and passed as a file object instead (LibRaw
    then reads it from memory). Elsewhere, and for ASCII paths, LibRaw opens the path itself."""
    text = str(path)
    if _WINDOWS and not text.isascii():
        return stack.enter_context(path.open("rb"))
    return text


_LIBRAW_UNSUPPORTED = "Unsupported file format or not RAW file"
UNSUPPORTED_RAW = "Culler can't read this kind of RAW file yet"


def _raw_error(exc: Exception) -> DecodeError:
    """LibRaw's errors carry bytes: turn them into plain text, never a b'...' repr."""
    parts = [a.decode(errors="replace") if isinstance(a, bytes) else str(a) for a in exc.args]
    text = " ".join(parts).strip()
    if isinstance(exc, rawpy.LibRawFileUnsupportedError) or text == _LIBRAW_UNSUPPORTED:
        return UnsupportedFormat(UNSUPPORTED_RAW)
    return DecodeError(text or type(exc).__name__)


def _open_raw(path: Path, edge: int, full: bool = False) -> Decoded:
    fields: Fields = (None, None, None)
    try:
        with ExitStack() as stack, rawpy.imread(_rawpy_source(path, stack)) as raw:
            width, height, flip = raw.sizes.width, raw.sizes.height, raw.sizes.flip
            if flip in (5, 6):
                width, height = height, width
            least = FULL_EMBEDDED_SHARE * max(width, height) if full else MIN_EMBEDDED_EDGE
            found = _embedded(raw, edge, flip, least)
            if found is not None:
                (img, fields), source = found, "embedded"
            else:  # postprocess applies the flip itself
                rgb = raw.postprocess(half_size=not full, use_camera_wb=True, output_bps=8)
                img, source = _shrink(Image.fromarray(rgb), edge), "demosaic"
    except (rawpy.LibRawError, rawpy.NotSupportedError, OSError, ValueError) as exc:
        raise _raw_error(exc) from exc
    # The RAW header comes first: LibRaw gives a preview without EXIF its own (renamed camera,
    # no sub-seconds), which would split bursts. The preview's EXIF fills what the header lacks.
    meta = read_raw_metadata(path)
    taken_at = meta.taken_at or fields[0]
    offset = meta.tz_offset or fields[1]
    camera = meta.camera or fields[2]
    return Decoded(img, width, height, taken_at, offset, camera, source)


def _is_jpeg(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return f.read(3) == _JPEG_SOI
    except OSError:
        return False


def _first_image_is_thumbnail(path: Path) -> bool:
    try:
        with Image.open(path) as img:
            tags = getattr(img, "tag_v2", None)
            return tags is not None and bool(int(tags.get(_NEW_SUBFILE_TYPE, 0)) & 1)
    except (OSError, SyntaxError, ValueError, TypeError, Image.DecompressionBombError):
        return False


def decode(path: Path, role: str, edge: int = ANALYSIS_EDGE, *, full: bool = False) -> Decoded:
    """Decode a photo. Raises DecodeError, and only DecodeError, for any file it can't read:
    corrupt files trip Pillow and LibRaw in many ways (TypeError, struct.error, MemoryError...).

    `full`: every pixel, for 100% (pass `FULL_EDGE`): a RAW's embedded preview only if its long
    edge is at least 95% of the RAW's, else a full-size demosaic."""
    try:
        return _decode(path, role, edge, full)
    except DecodeError:
        raise
    except Exception as exc:
        reason = str(exc).strip() or type(exc).__name__
        raise DecodeError(f"{reason} (the file may be damaged)") from exc


def _decode(path: Path, role: str, edge: int, full: bool) -> Decoded:
    if role == "raw":
        try:
            return _open_raw(path, edge, full)
        except DecodeError:
            if not _is_jpeg(path):
                raise
        return _open_pillow(path, edge)  # a JPEG with a RAW extension
    if role == "heic" and not _register_heif():
        raise DecoderMissing("HEIC photos need the 'heic' extra (pillow-heif)")
    tif = role == "image" and path.suffix.lower() in _TIF_EXTS
    if tif and _first_image_is_thumbnail(path):
        try:
            return _open_raw(path, edge, full)
        except DecodeError:
            pass  # not something LibRaw reads: show what Pillow can
    try:
        return _open_pillow(path, edge)
    except DecodeError as pillow_error:
        if not tif:
            raise
        try:
            return _open_raw(path, edge, full)
        except DecodeError:
            raise pillow_error from None  # Pillow's message is the clearer one
