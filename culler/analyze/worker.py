"""The per-file job run in worker processes. Pure: takes a task, returns a result, no database."""

from __future__ import annotations

import errno
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

from culler.analyze.cache import cache_rel, write_jpeg
from culler.analyze.decode import (
    THUMB_EDGE,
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
    unread: bool = False  # a disk refused: this says nothing about the picture itself


_CHUNK = 1024 * 1024


def _read_error(path: Path, *, whole: bool = True) -> OSError | None:
    """Why the disk won't give this file (or only its first 1 MB), or None if it does."""
    try:
        with path.open("rb") as fh:
            while fh.read(_CHUNK) and whole:
                pass
    except OSError as exc:
        return exc
    return None


def _refusal(path: Path, exc: Exception) -> OSError | None:
    """The disk's own error if that is why this photo couldn't be opened, else None: then the
    picture is damaged, or of a kind Culler can't read.

    The exception alone doesn't tell. Pillow raises OSError for damaged pictures too: without
    an error number, but a wrong position inside the file gives EINVAL. LibRaw says
    "Input/output error" for both. So when in doubt the file is read once from start to end.
    A damaged picture isn't queued again, so that happens once for each."""
    cause: BaseException | None = exc
    while cause is not None:
        if isinstance(cause, OSError) and cause.errno not in (None, errno.EINVAL):
            return cause
        cause = cause.__cause__
    # A RAW of an unknown kind is recognised by its start, and there can be thousands.
    return _read_error(path, whole=not isinstance(exc, UnsupportedFormat))


def _unread(task: Task, quick: bytes | None, exc: OSError) -> Result:
    error = f"Couldn't read the file: {exc.strerror or exc}"
    return Result(task.file_id, quick, error=error, unread=True)


def run(task: Task) -> Result:
    path = Path(task.path)
    try:
        qh = quick_hash(path)
    except OSError as exc:
        return _unread(task, None, exc)
    if not task.analyse:
        return Result(task.file_id, qh)
    try:
        d = decode(path, task.role)
    except DecoderMissing as exc:
        return Result(task.file_id, qh, error=str(exc), decoder_missing=True)
    except Exception as exc:  # one bad photo must never stop the run
        refused = _refusal(path, exc)
        if refused is not None:
            return _unread(task, qh, refused)
        whole_sentence = isinstance(exc, UnsupportedFormat)
        error = str(exc) if whole_sentence else f"Couldn't open the photo: {exc}"
        return Result(task.file_id, qh, analysed=True, error=error)
    if d.source != "image":
        # Reading a RAW's header never fails, it only finds nothing. If the drive went away
        # just then, the capture time would be missing for good.
        refused = _read_error(path, whole=False)
        if refused is not None:
            return _unread(task, qh, refused)
    if min(d.image.size) < 16:
        return Result(task.file_id, qh, analysed=True, error="The photo is too small to judge")
    try:
        m = measure(d.image)
        thumb = d.image.copy()
        thumb.thumbnail((THUMB_EDGE, THUMB_EDGE), Image.Resampling.LANCZOS)
        rel = cache_rel("thumbs", task.file_id, qh)
        write_jpeg(Path(task.cache_root), rel, thumb)
    except Exception as exc:  # one bad photo must never stop the run
        error = f"Couldn't analyse the photo: {exc}"
        # An error number: the thumbnail couldn't be saved, because Culler's disk is full, say.
        refused_write = isinstance(exc, OSError) and exc.errno is not None
        return Result(
            task.file_id, qh, analysed=not refused_write, error=error, unread=refused_write
        )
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
