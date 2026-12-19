"""On-demand previews: a cached 2560 px JPEG of a photo's measured file."""

from __future__ import annotations

import os
import stat
import threading
from collections.abc import Iterator
from contextlib import contextmanager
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
class Checked:
    """A photo's measured file as checked on the disk just now."""

    file_id: int
    path: Path
    role: str
    seen: os.stat_result  # its lstat: a plain file


@dataclass(frozen=True)
class _Source:
    path: Path
    role: str
    rel: str  # where its preview goes, relative to the cache folder


@contextmanager
def reading(photo_id: int) -> Iterator[None]:
    """Turns the disk's errors into the ones `preview_path` raises."""
    try:
        yield
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise KeyError(f"Photo {photo_id} is missing: {exc}") from exc
    except PermissionError as exc:
        raise DecodeError(Reasons.NO_ACCESS) from exc
    except OSError as exc:
        raise DecodeError(f"Couldn't read the file: {exc.strerror or exc}") from exc


def checked_file(catalog: Catalog, photo_id: int) -> Checked:
    """The photo's measured file, checked on the disk now: not held, no link from its
    library's root down, inside the library, a plain file. Raises as `preview_path` does."""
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
    with reading(photo_id):
        # Looked at before it is opened: opening a named pipe would wait for ever.
        seen = extended(path).lstat()
    if not stat.S_ISREG(seen.st_mode):
        raise KeyError(f"Photo {photo_id} isn't a plain file")
    return Checked(file_id, path, role, seen)


def cache_key(kind: str, checked: Checked, photo_id: int) -> str:
    """Where a picture of this file goes, relative to the cache folder. Reads the file's quick
    hash, so a changed file gets a new one. Raises as `preview_path` does."""
    with reading(photo_id):
        return cache_rel(kind, checked.file_id, quick_hash(checked.path))


def _source(catalog: Catalog, photo_id: int) -> _Source:
    """The file to show, checked on the disk now. Raises as `preview_path` does."""
    checked = checked_file(catalog, photo_id)
    return _Source(checked.path, checked.role, cache_key("previews", checked, photo_id))


def exists(path: Path) -> bool:
    """Whether a cached picture is there; False if Culler can't look."""
    try:
        return path.exists()
    except OSError:  # can't look: writing there says why
        return False


def cached_preview(catalog: Catalog, photo_id: int) -> Path | None:
    """Path of the photo's preview if it was made already. Raises as `preview_path` does."""
    target = cache_dir().joinpath(*_source(catalog, photo_id).rel.split("/"))
    return target if exists(target) else None


def preview_path(catalog: Catalog, photo_id: int) -> Path:
    """Path of the photo's preview, made on first use. Never upscales.

    Raises KeyError if there is nothing to show: an unknown or held photo, or a file that is
    gone, behind a link or not a plain file. Raises DecodeError if the file can't be read,
    and CacheError if the preview can't be saved.
    """
    source = _source(catalog, photo_id)
    root = cache_dir()
    target = root.joinpath(*source.rel.split("/"))
    if not exists(target):
        image = decode(source.path, source.role, PREVIEW_EDGE).image
        # Written once, never replaced: another request may be reading it, and Windows
        # refuses to replace an open file.
        with _writing:
            if not exists(target):
                try:
                    write_jpeg(root, source.rel, image, quality=88)
                except OSError as exc:
                    raise CacheError(str(exc)) from exc
    return target
