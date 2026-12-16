"""Procedural test images: scenes, defects and EXIF. Deterministic for a given seed."""

from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray
from PIL import Image, ImageDraw, ImageFilter
from PIL.ExifTags import IFD, Base

RGB = NDArray[np.uint8]

# EXIF tags not all spelled the same across Pillow versions, so use the numbers.
_SUBSEC_TIME_ORIGINAL = 0x9291
_OFFSET_TIME_ORIGINAL = 0x9011


def _array(img: Image.Image) -> RGB:
    out: RGB = np.asarray(img, dtype=np.uint8)
    return out


def scene(seed: int, width: int = 600, height: int = 400) -> RGB:
    """A distinct scene: gradient sky, a few shapes and fine texture (so blur is measurable)."""
    rng = np.random.default_rng(seed)
    yy = np.mgrid[0:height, 0:width][0].astype(np.float32)
    c0 = rng.integers(40, 200, size=3).astype(np.float32)
    c1 = rng.integers(40, 200, size=3).astype(np.float32)
    t = (yy / height)[..., None]
    base = c0 * (1 - t) + c1 * t
    img = Image.fromarray(base.clip(0, 255).astype(np.uint8), "RGB")
    draw = ImageDraw.Draw(img)
    for _ in range(int(rng.integers(5, 9))):
        x0, y0 = int(rng.integers(0, width - 60)), int(rng.integers(0, height - 60))
        w, h = int(rng.integers(40, width // 3)), int(rng.integers(40, height // 3))
        fill = tuple(int(v) for v in rng.integers(20, 236, size=3))
        if rng.random() < 0.5:
            draw.rectangle((x0, y0, x0 + w, y0 + h), fill=fill)
        else:
            draw.ellipse((x0, y0, x0 + w, y0 + h), fill=fill)
    arr = _array(img).astype(np.int16)
    # Fine texture: a seeded high-frequency pattern, +/- 18 levels.
    texture = rng.integers(-18, 19, size=(height // 2, width // 2, 1)).astype(np.int16)
    texture = texture.repeat(2, axis=0).repeat(2, axis=1)
    out: RGB = np.clip(arr + texture, 0, 255).astype(np.uint8)
    return out


def shift(img: RGB, dx: int, dy: int) -> RGB:
    """Small camera move between burst frames."""
    return np.roll(img, (dy, dx), axis=(0, 1))


def gaussian_blur(img: RGB, radius: float) -> RGB:
    if radius <= 0:
        return img
    return _array(Image.fromarray(img).filter(ImageFilter.GaussianBlur(radius)))


def motion_blur(img: RGB, length: int) -> RGB:
    """Horizontal motion blur: mean of `length` shifted copies."""
    acc = np.zeros(img.shape, dtype=np.float32)
    for i in range(length):
        acc += np.roll(img, i - length // 2, axis=1)
    return (acc / length).round().astype(np.uint8)


def blow_highlights(img: RGB) -> RGB:
    """Overexposed: strong gain plus a large clipped area (top 40% of the frame)."""
    out: RGB = np.clip(img.astype(np.float32) * 1.8 + 60, 0, 255).astype(np.uint8)
    out[: int(img.shape[0] * 0.4)] = 255
    return out


def crush_shadows(img: RGB) -> RGB:
    """Underexposed: low gain plus a large black area (bottom 40% of the frame)."""
    out = (img.astype(np.float32) * 0.25).astype(np.uint8)
    out[int(img.shape[0] * 0.6) :] = 0
    return out


def add_noise(img: RGB, sigma: float, seed: int) -> RGB:
    rng = np.random.default_rng(seed)
    noise = rng.normal(0.0, sigma, size=img.shape)
    return np.clip(img.astype(np.float32) + noise, 0, 255).astype(np.uint8)


def resize(img: RGB, width: int, height: int) -> RGB:
    return _array(Image.fromarray(img).resize((width, height), Image.Resampling.LANCZOS))


@dataclass(frozen=True)
class Exif:
    """The EXIF fields the fixture writes. `taken` is 'YYYY:MM:DD HH:MM:SS'."""

    make: str
    model: str
    taken: str
    subsec: str = "000"
    offset: str = "+00:00"
    orientation: int = 1


def exif_bytes(meta: Exif) -> bytes:
    exif = Image.Exif()
    exif[Base.Make] = meta.make
    exif[Base.Model] = meta.model
    exif[Base.Orientation] = meta.orientation
    exif[Base.DateTime] = meta.taken
    sub = exif.get_ifd(IFD.Exif)
    sub[Base.DateTimeOriginal] = meta.taken
    sub[_SUBSEC_TIME_ORIGINAL] = meta.subsec
    sub[_OFFSET_TIME_ORIGINAL] = meta.offset
    return exif.tobytes()


def encode_jpeg(img: RGB, *, quality: int = 90, exif: Exif | None = None) -> bytes:
    buf = io.BytesIO()
    kwargs: dict[str, object] = {"quality": quality, "subsampling": 2, "optimize": False}
    if exif is not None:
        kwargs["exif"] = exif_bytes(exif)
    Image.fromarray(img, "RGB").save(buf, "JPEG", **kwargs)
    return buf.getvalue()


def laplacian_variance(img: RGB) -> float:
    """Plain sharpness measure used only to check the fixture: higher = sharper."""
    g = img.astype(np.float32).mean(axis=2)
    lap = g[1:-1, :-2] + g[1:-1, 2:] + g[:-2, 1:-1] + g[2:, 1:-1] - 4.0 * g[1:-1, 1:-1]
    return float(lap.var())


def fake_raw(ext: str, seed: int, size: int = 64 * 1024) -> bytes:
    """Opaque stand-in for a RAW file. Not decodable; real RAW decoding gets its own fixture."""
    rng = np.random.default_rng(seed)
    header = b"CULLER-FAKE-RAW\x00" + ext.upper().encode("ascii").ljust(8, b"\x00")
    return header + rng.integers(0, 256, size=size - len(header), dtype=np.uint8).tobytes()


def encode_heic(img: RGB, exif: Exif | None = None, quality: int = 80) -> bytes:
    import pillow_heif

    heif = pillow_heif.from_bytes(mode="RGB", size=(img.shape[1], img.shape[0]), data=img.tobytes())
    buf = io.BytesIO()
    kwargs: dict[str, object] = {"quality": quality}
    if exif is not None:
        kwargs["exif"] = exif_bytes(exif)
    heif.save(buf, **kwargs)
    return buf.getvalue()
