"""Make burst frames and soft shots from one demo photo (Rulings D7, D8).

Frame 0 of a burst is the photo itself. The other frames are a crop shifted 1-3% (alternating
directions, seeded) scaled back to the full size, with an exposure factor in [0.97, 1.03]. Blur
is applied on top, by `Blur`. Every file gets the same neutral camera in its EXIF.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime

import numpy as np
from PIL import Image, ImageFilter
from PIL.ExifTags import IFD, Base

LONG_EDGE = 3000  # px (D4, D7)
MAKE = "Culler Demo"  # D8: no brand anywhere on screen
MODEL = "Camera"
OFFSET = "+01:00"
SHIFT = (0.01, 0.03)  # share of the width the centre moves (D7)
EXPOSURE = (0.97, 1.03)

# EXIF tags not all spelled the same across Pillow versions, so use the numbers.
_SUBSEC_TIME_ORIGINAL = 0x9291
_OFFSET_TIME_ORIGINAL = 0x9011


@dataclass(frozen=True)
class Blur:
    """Blur on a written file: horizontal motion length in px, gaussian radius in px."""

    motion: int = 0
    gaussian: float = 0.0


def fit_long_edge(img: Image.Image, edge: int = LONG_EDGE) -> Image.Image:
    """The image with its long edge at most `edge`. Never upscaled (D4)."""
    if max(img.size) <= edge:
        return img.copy()
    scale = edge / max(img.size)
    size = (max(1, round(img.width * scale)), max(1, round(img.height * scale)))
    return img.resize(size, Image.Resampling.LANCZOS)


def burst_frame(img: Image.Image, index: int, seed: int) -> Image.Image:
    """Frame `index` of a burst made from `img`: 0 is the photo; the others move its centre by
    1-3% of the width (right, left, right, ...: which first is seeded), a little up or down,
    and change the exposure by up to 3%. The size never changes."""
    if index == 0:
        return img.copy()
    rng = random.Random(seed * 1000 + index)
    first = 1 if random.Random(seed).random() < 0.5 else -1
    sign = first if index % 2 else -first
    w, h = img.size
    sx = rng.uniform(*SHIFT) * w
    sy = sx * h / w
    dx = sign * sx
    dy = rng.uniform(-0.5, 0.5) * sy
    # A crop smaller by 2 x the shift on each axis, its centre moved by (dx, dy), scaled back.
    box = (sx + dx, sy + dy, w - sx + dx, h - sy + dy)
    out = img.resize((w, h), Image.Resampling.LANCZOS, box=box)
    factor = rng.uniform(*EXPOSURE)
    return out.point(lambda v: min(255, round(v * factor)))


def motion_blur(img: Image.Image, length: int) -> Image.Image:
    """Horizontal motion blur: each pixel the mean of `length` pixels across, edges repeated."""
    if length <= 1:
        return img.copy()
    arr = np.asarray(img.convert("RGB"), dtype=np.float32)
    before, after = (length - 1) // 2, length // 2
    padded = np.pad(arr, ((0, 0), (before + 1, after), (0, 0)), mode="edge")
    total = np.cumsum(padded, axis=1)
    mean = (total[:, length:] - total[:, :-length]) / length
    return Image.fromarray(np.clip(mean.round(), 0, 255).astype(np.uint8), "RGB")


def gaussian(img: Image.Image, radius: float) -> Image.Image:
    if radius <= 0:
        return img.copy()
    return img.filter(ImageFilter.GaussianBlur(radius))


def blurred(img: Image.Image, blur: Blur) -> Image.Image:
    return gaussian(motion_blur(img, blur.motion), blur.gaussian)


def exif_bytes(taken: datetime) -> bytes:
    """EXIF for a demo photo: the neutral camera, when it was taken, to the millisecond."""
    stamp = taken.strftime("%Y:%m:%d %H:%M:%S")
    exif = Image.Exif()
    exif[Base.Make] = MAKE
    exif[Base.Model] = MODEL
    exif[Base.Orientation] = 1
    exif[Base.DateTime] = stamp
    sub = exif.get_ifd(IFD.Exif)
    sub[Base.DateTimeOriginal] = stamp
    sub[_SUBSEC_TIME_ORIGINAL] = f"{taken.microsecond // 1000:03d}"
    sub[_OFFSET_TIME_ORIGINAL] = OFFSET
    return exif.tobytes()
