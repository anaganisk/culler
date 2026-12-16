"""On-demand previews: a cached 2560 px JPEG of a photo's measured file."""

from __future__ import annotations

from pathlib import Path

from culler.analyze.cache import cache_dir, cache_rel, write_jpeg
from culler.analyze.decode import PREVIEW_EDGE, decode
from culler.analyze.hashing import quick_hash
from culler.analyze.runner import source_file
from culler.catalog.db import Catalog


def preview_path(catalog: Catalog, photo_id: int) -> Path:
    """Path of the photo's preview, made on first use. Never upscales.

    Raises KeyError for an unknown photo and DecodeError if the file can't be read.
    """
    found = source_file(catalog, photo_id)
    if found is None:
        raise KeyError(f"No photo {photo_id}")
    file_id, path, role = found
    root = cache_dir()
    try:
        rel = cache_rel("previews", file_id, quick_hash(path))
    except OSError as exc:
        raise KeyError(f"Photo {photo_id} is missing: {exc}") from exc
    target = root.joinpath(*rel.split("/"))
    if not target.exists():
        write_jpeg(root, rel, decode(path, role, PREVIEW_EDGE).image, quality=88)
    return target
