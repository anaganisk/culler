"""Lookalike vectors from cached thumbnails: preprocessing, the model's output to vectors, and a
session that falls back to CPU for good if the chosen provider fails during a run.

Preprocessing is DINOv2's, as Hugging Face's image processor does it: shortest side to 256 with
bicubic resampling, a centre crop of 224, RGB, /255, ImageNet mean and std, NCHW float32. Each
photo's vector is the model's CLS row (or its one output row), L2-normalised in float32 and
stored as little-endian float16. Nothing here opens a library file: only cache thumbnails.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any, Final

import numpy as np
import numpy.typing as npt
from PIL import Image

from culler.ai import device
from culler.ai.models import ModelSpec
from culler.ai.probe import open_chosen, probe
from culler.ai.runtime import (
    CPU,
    FULL,
    SHORT,
    ModelUnusable,
    OrtLike,
    SessionLike,
    first_line,
    installed_packages,
    session_for,
)

EMBEDDER_VERSION: Final = 1
SHORT_SIDE: Final = 256
CROP: Final = 224
VECTOR_DTYPE: Final = np.dtype("<f2")
_MEAN: Final = np.array((0.485, 0.456, 0.406), dtype=np.float32).reshape(1, 3, 1, 1)
_STD: Final = np.array((0.229, 0.224, 0.225), dtype=np.float32).reshape(1, 3, 1, 1)


class ThumbError(Exception):
    """A thumbnail that can't be used; the message is the sentence stored for the photo."""


class ThumbMissing(ThumbError):
    """The thumbnail isn't in the cache. Not stored as an error, so the photo is tried again."""


def model_tag(spec: ModelSpec) -> str:
    """The model's id and the first 8 hex of its sha256: the model file name's stem."""
    return f"{spec.id}-{spec.sha256[:8]}"


def prepare(path: Path) -> npt.NDArray[np.uint8]:
    """The thumbnail as a (224, 224, 3) RGB crop: shortest side scaled to 256 (bicubic), then
    the centre. Raises ThumbMissing if the file isn't there, ThumbError if it can't be read."""
    try:
        with Image.open(path) as img:
            rgb = img.convert("RGB")
        w, h = rgb.size
        if w <= h:
            size = (SHORT_SIDE, int(SHORT_SIDE * h / w))
        else:
            size = (int(SHORT_SIDE * w / h), SHORT_SIDE)
        scaled = rgb.resize(size, Image.Resampling.BICUBIC)
        left = (size[0] - CROP) // 2
        top = (size[1] - CROP) // 2
        crop = scaled.crop((left, top, left + CROP, top + CROP))
        out: npt.NDArray[np.uint8] = np.array(crop, dtype=np.uint8)
    except FileNotFoundError as exc:
        raise ThumbMissing("The thumbnail is missing") from exc
    except Exception as exc:  # Pillow raises many kinds for a damaged or odd file
        raise ThumbError(f"Couldn't read the thumbnail: {first_line(exc)}") from exc
    if out.shape != (CROP, CROP, 3):
        raise ThumbError(f"Couldn't read the thumbnail: it gave {out.shape} pixels")
    return out


def to_pixels(batch: npt.NDArray[np.uint8]) -> npt.NDArray[np.float32]:
    """(n, 224, 224, 3) uint8 to the model's (n, 3, 224, 224) float32, normalised like ImageNet."""
    x = batch.astype(np.float32).transpose(0, 3, 1, 2) / np.float32(255)
    out: npt.NDArray[np.float32] = np.ascontiguousarray((x - _MEAN) / _STD, dtype=np.float32)
    return out


def vectors(out: npt.NDArray[Any]) -> tuple[npt.NDArray[np.float16], list[int]]:
    """One L2-normalised float16 vector per photo, and the rows that gave no usable vector (not
    finite, or all zero; those rows are zeros). A (B, T, D) output gives its CLS row, a (B, D)
    output is used as it is. Raises ModelUnusable for any other shape, or output that isn't
    numbers."""
    arr = np.asarray(out)
    if arr.ndim == 3:
        rows = arr[:, 0, :]
    elif arr.ndim == 2:
        rows = arr
    else:
        raise ModelUnusable(f"the model's output {tuple(arr.shape)} isn't one vector per photo")
    try:
        x = rows.astype(np.float32)
    except (TypeError, ValueError) as exc:
        raise ModelUnusable(f"the model's output isn't numbers ({arr.dtype})") from exc
    with np.errstate(over="ignore", invalid="ignore"):
        norms = np.linalg.norm(x, axis=1)
        ok = np.isfinite(x).all(axis=1) & np.isfinite(norms) & (norms > 0)
        unit = np.where(ok[:, None], x / np.where(ok, norms, 1)[:, None], 0)
    result: npt.NDArray[np.float16] = unit.astype(VECTOR_DTYPE)
    return result, [int(i) for i in np.flatnonzero(~ok)]


class EmbedSession:
    """The model on one provider. If an accelerated provider fails during a run, the session
    switches to CPU once, for good, runs the batch again and notes why in `fell_back` and which
    provider (full name) in `fell_back_from`. `start_session` sets both too when the chosen
    provider wouldn't open."""

    def __init__(
        self, ort: OrtLike, model: Path, session: SessionLike, provider: str, *, home: Path
    ) -> None:
        self._ort = ort
        self._model = model
        self._home = home
        self._session = session
        self.provider: str = provider
        self.fell_back: str | None = None
        self.fell_back_from: str | None = None

    def _infer(self, pixels: npt.NDArray[np.float32]) -> npt.NDArray[Any]:
        feed = {self._session.get_inputs()[0].name: pixels}
        return np.asarray(self._session.run(None, feed)[0])

    def _to_cpu(self, why: BaseException) -> None:
        short = SHORT.get(self.provider, self.provider)
        try:
            self._session = session_for(self._ort, self._model, CPU, home=self._home, fixed={})
        except Exception as exc:
            raise ModelUnusable(f"can't open the model on CPU: {first_line(exc)}") from exc
        self.fell_back = f"{short} failed: {first_line(why)}"
        self.fell_back_from = self.provider
        self.provider = CPU

    def run(
        self, pixels: npt.NDArray[np.uint8], n: int
    ) -> tuple[npt.NDArray[np.float16], list[int]]:
        """Vectors for the first `n` photos of a full (16, 224, 224, 3) batch, and which of
        those gave no usable result. Raises ModelUnusable if CPU can't run the model."""
        x = to_pixels(pixels)
        try:
            out = self._infer(x)
        except Exception as exc:
            if self.provider == CPU:
                raise ModelUnusable(f"the model failed on CPU: {first_line(exc)}") from exc
            self._to_cpu(exc)
            try:
                out = self._infer(x)
            except Exception as again:
                raise ModelUnusable(f"the model failed on CPU: {first_line(again)}") from again
        vecs, bad = vectors(out)
        if vecs.shape[0] != pixels.shape[0]:
            raise ModelUnusable(f"the model's output {tuple(out.shape)} isn't one vector per photo")
        return vecs[:n], [i for i in bad if i < n]


def start_session(
    ort: OrtLike, model: Path, *, home: Path, on_try: Callable[[str], None] = lambda _: None
) -> EmbedSession:
    """The model on the provider the probe chose (its cached answer if there is one), skipping
    the providers `home/ai/device.json` says to avoid. `on_try(full name)` is called before each
    probe run and before opening the chosen accelerated session. Raises ModelUnusable if the
    model can't be read, opened or run on CPU."""
    avoid = {p: f"{a.why} ({a.at[:10]})" for p, a in device.load(home, model).avoid.items()}
    chosen = probe(
        ort,
        model,
        home=home,
        packages=installed_packages(),
        on_try=lambda short: on_try(FULL[short]),
        avoid=avoid,
    ).chosen
    if chosen != CPU:
        on_try(chosen)
    session, provider, why = open_chosen(ort, model, chosen, home=home)
    emb = EmbedSession(ort, model, session, provider, home=home)
    if why is not None:
        emb.fell_back, emb.fell_back_from = why, chosen
    return emb
