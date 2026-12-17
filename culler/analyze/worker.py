"""The per-file job run in worker processes. Pure: takes a task, returns a result, no database."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from culler.analyze.cache import cache_rel, write_jpeg
from culler.analyze.decode import (
    THUMB_EDGE,
    DecodeError,
    DecoderMissing,
    UnsupportedFormat,
    decode,
)
from culler.analyze.hashing import quick_hash
from culler.analyze.metrics import measure


@dataclass(frozen=True)
class Task:
    file_id: int
    path: str
    role: str
    analyse: bool  # False: hash only (e.g. the RAW half of a pair)
    cache_root: str


@dataclass(frozen=True)
class Result:
    file_id: int
    quick_hash: bytes | None
    analysed: bool = False
    width: int | None = None
    height: int | None = None
    taken_at: str | None = None
    tz_offset: str | None = None
    camera: str | None = None
    phash: int | None = None
    sharpness: float | None = None
    sharp_tiles: bytes | None = None
    highlights: float | None = None
    shadows: float | None = None
    noise: float | None = None
    thumb: str | None = None
    error: str | None = None
    decoder_missing: bool = False


def run(task: Task) -> Result:
    path = Path(task.path)
    try:
        qh = quick_hash(path)
    except OSError as exc:
        return Result(task.file_id, None, error=f"Couldn't read the file: {exc.strerror or exc}")
    if not task.analyse:
        return Result(task.file_id, qh)
    try:
        d = decode(path, task.role)
    except DecoderMissing as exc:
        return Result(task.file_id, qh, error=str(exc), decoder_missing=True)
    except UnsupportedFormat as exc:  # already a whole sentence
        return Result(task.file_id, qh, analysed=True, error=str(exc))
    except DecodeError as exc:
        return Result(task.file_id, qh, analysed=True, error=f"Couldn't open the photo: {exc}")
    except Exception as exc:  # one bad photo must never stop the run
        return Result(task.file_id, qh, analysed=True, error=f"Couldn't open the photo: {exc}")
    if min(d.image.size) < 16:
        return Result(task.file_id, qh, analysed=True, error="The photo is too small to judge")
    try:
        m = measure(d.image)
        thumb = d.image.copy()
        thumb.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.Resampling.LANCZOS)
        rel = cache_rel("thumbs", task.file_id, qh)
        write_jpeg(Path(task.cache_root), rel, thumb)
    except Exception as exc:  # one bad photo must never stop the run
        return Result(task.file_id, qh, analysed=True, error=f"Couldn't analyse the photo: {exc}")
    return Result(
        task.file_id,
        qh,
        analysed=True,
        width=d.width,
        height=d.height,
        taken_at=d.taken_at,
        tz_offset=d.tz_offset,
        camera=d.camera,
        phash=m.phash,
        sharpness=m.sharpness,
        sharp_tiles=np.asarray(m.sharp_tiles, dtype=np.float32).tobytes(),
        highlights=m.highlights,
        shadows=m.shadows,
        noise=m.noise,
        thumb=rel,
    )
