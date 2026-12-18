"""On-demand previews: a cached 2560 px JPEG of a photo's measured file."""

from __future__ import annotations

import stat
import threading
from dataclasses import dataclass
from pathlib import Path

from culler.analyze.cache import cache_dir, cache_rel, write_jpeg
from culler.analyze.decode import PREVIEW_EDGE, DecodeError, decode
from culler.analyze.hashing import quick_hash
from culler.analyze.runner import source_file
from culler.catalog.db import Catalog
from culler.paths import extended
from culler.safety.checks import Reasons, no_access, safe_path

_writing = threading.Lock()


class CacheError(Exception):
    """The preview couldn't be saved in the cache folder."""


@dataclass(frozen=True)
class _Source:
    path: Path
    role: str
    rel: str  # where its preview goes, relative to the cache folder


def _source(catalog: Catalog, photo_id: int) -> _Source:
    """The file to show, checked on the disk now. Raises as `preview_path` does."""
    found = source_file(catalog, photo_id)
    row = None
    if found is not None:
        row = catalog.conn.execute(
            "SELECT l.root, f.rel_path FROM files f JOIN libraries l ON l.id = f.library_id "
            "JOIN photos p ON p.id = f.photo_id WHERE f.id = ? AND p.held_batch_id IS NULL",
            (found[0],),
        ).fetchone()
    if found is None or row is None:
        raise KeyError(f"No photo {photo_id}, or it is in the Holding area")
    file_id, _, role = found
    root, rel_path = Path(str(row[0])), str(row[1])
    path = safe_path(root, rel_path)
    if path is None:
        if no_access(root, rel_path):
            raise DecodeError(Reasons.NO_ACCESS)
        raise KeyError(f"Photo {photo_id} is behind a link or outside its library")
    try:
        # Looked at before it is opened: opening a named pipe would wait for ever.
        if not stat.S_ISREG(extended(path).lstat().st_mode):
            raise KeyError(f"Photo {photo_id} isn't a plain file")
        return _Source(path, role, cache_rel("previews", file_id, quick_hash(path)))
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise KeyError(f"Photo {photo_id} is missing: {exc}") from exc
    except PermissionError as exc:
        raise DecodeError(Reasons.NO_ACCESS) from exc
    except OSError as exc:
        raise DecodeError(f"Couldn't read the file: {exc.strerror or exc}") from exc


def _exists(path: Path) -> bool:
    try:
        return path.exists()
    except OSError:  # can't look: writing there says why
        return False


def cached_preview(catalog: Catalog, photo_id: int) -> Path | None:
    """Path of the photo's preview if it was made already. Raises as `preview_path` does."""
    target = cache_dir().joinpath(*_source(catalog, photo_id).rel.split("/"))
    return target if _exists(target) else None


def preview_path(catalog: Catalog, photo_id: int) -> Path:
    """Path of the photo's preview, made on first use. Never upscales.

    Raises KeyError if there is nothing to show: an unknown or held photo, or a file that is
    gone, behind a link or not a plain file. Raises DecodeError if the file can't be read,
    and CacheError if the preview can't be saved.
    """
    source = _source(catalog, photo_id)
    root = cache_dir()
    target = root.joinpath(*source.rel.split("/"))
    if not _exists(target):
        image = decode(source.path, source.role, PREVIEW_EDGE).image
        # Written once, never replaced: another request may be reading it, and Windows
        # refuses to replace an open file.
        with _writing:
            if not _exists(target):
                try:
                    write_jpeg(root, source.rel, image, quality=88)
                except OSError as exc:
                    raise CacheError(str(exc)) from exc
    return target
