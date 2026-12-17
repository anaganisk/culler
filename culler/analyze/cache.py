"""Thumbnail and preview cache inside Culler's data folder (never inside a library)."""

from __future__ import annotations

import io
import os
import tempfile
from pathlib import Path

from PIL import Image

from culler.paths import data_dir


def cache_dir() -> Path:
    return data_dir() / "cache"


def cache_rel(kind: str, file_id: int, quick_hash: bytes) -> str:
    """Relative cache path. The quick hash in the name makes a changed file miss the cache."""
    return f"{kind}/{file_id % 256:02x}/{file_id}-{quick_hash.hex()[:16]}.jpg"


def write_jpeg(root: Path, rel: str, img: Image.Image, quality: int = 85) -> None:
    """Write atomically, so a crash never leaves half a thumbnail behind. Raises the system's
    OSError if it can't be saved whole. Pillow isn't given the file itself: on a disk that fills
    up it can cut the picture short without an error."""
    data = io.BytesIO()
    img.save(data, "JPEG", quality=quality, optimize=True)
    target = root.joinpath(*rel.split("/"))
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.", suffix=".tmp")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data.getbuffer())
        tmp.replace(target)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
