"""Full-size pictures, for 100%: a JPEG passed on as it is, anything else made once.

A photo whose measured file is a JPEG is already full size and every browser shows it, so its
bytes are passed on unchanged (`full_source`, then `open_checked`): nothing is decoded or
written. Anything else (a RAW without a JPEG, HEIC, TIFF, PNG) is decoded at full size once and
kept under `cache/full/` in Culler's data folder (`full_path`), which is capped: after each
write the oldest go until the folder is back under 75% of `FULL_CACHE_BYTES`.

Only the photo's measured file is ever read, after the checks previews make (not held, no link,
inside its library, a plain file), and the file opened is the file checked.
"""

from __future__ import annotations

import errno
import os
import stat
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Final

from culler.analyze.cache import cache_dir, write_jpeg
from culler.analyze.decode import FULL_EDGE, DecodeError, decode
from culler.analyze.preview import CacheError, cache_key, checked_file, exists, reading
from culler.catalog.db import Catalog
from culler.paths import extended
from culler.safety.checks import Reasons, is_real_dir

FULL_CACHE_BYTES: Final = 2 * 1024**3
_TRIM_TO: Final = 0.75  # of the cap, once it is passed
_QUALITY: Final = 92
_JPEG_SOI: Final = b"\xff\xd8\xff"
# A file of these kinds that starts with the JPEG marker is passed on as it is.
_PASSED_ON_ROLES: Final = frozenset({"jpeg", "image"})
_OPEN_FLAGS: Final = (
    os.O_RDONLY
    | getattr(os, "O_BINARY", 0)
    | getattr(os, "O_NOFOLLOW", 0)  # a link put there since the check isn't followed
    | getattr(os, "O_NONBLOCK", 0)  # nor does a named pipe put there wait for ever
    | getattr(os, "O_CLOEXEC", 0)
)

_writing = threading.Lock()


@dataclass(frozen=True)
class Original:
    """A JPEG to pass on as it is: its path and its `lstat` when it was checked."""

    path: Path
    seen: os.stat_result


def _same(a: os.stat_result, b: os.stat_result) -> bool:
    return (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns) == (
        b.st_dev,
        b.st_ino,
        b.st_size,
        b.st_mtime_ns,
    )


def open_checked(original: Original) -> BinaryIO:
    """The file, opened for reading, if it is still the one checked: a plain file with the same
    device, inode, size and modified time. Raises KeyError if it isn't (replaced, changed, gone,
    a link or a pipe now), DecodeError if Culler may no longer read it. The caller closes it."""
    try:
        fd = os.open(extended(original.path), _OPEN_FLAGS)
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise KeyError(f"{original.path} is missing: {exc}") from exc
    except PermissionError as exc:
        raise DecodeError(Reasons.NO_ACCESS) from exc
    except OSError as exc:
        if exc.errno == errno.ELOOP:  # a link is there now
            raise KeyError(f"{original.path} is a link now") from exc
        raise DecodeError(f"Couldn't read the file: {exc.strerror or exc}") from exc
    try:
        now = os.fstat(fd)
        if not stat.S_ISREG(now.st_mode) or not _same(now, original.seen):
            raise KeyError(f"{original.path} changed since it was checked")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def full_source(catalog: Catalog, photo_id: int) -> Original | None:
    """The JPEG to pass on as it is, or None when a full-size picture must be made (anything
    but a JPEG). Raises as `preview_path` does: KeyError if there is nothing to show (an unknown
    or held photo, a file gone, behind a link or not a plain file), DecodeError if it can't be
    read."""
    checked = checked_file(catalog, photo_id)
    if checked.role not in _PASSED_ON_ROLES:
        return None
    original = Original(checked.path, checked.seen)
    with open_checked(original) as f, reading(photo_id):
        return original if f.read(len(_JPEG_SOI)) == _JPEG_SOI else None


def _target(catalog: Catalog, photo_id: int) -> tuple[Path, str, Path, str]:
    """The file to make it from, its role, and where its full-size picture goes."""
    checked = checked_file(catalog, photo_id)
    rel = cache_key("full", checked, photo_id)
    return checked.path, checked.role, cache_dir().joinpath(*rel.split("/")), rel


def cached_full(catalog: Catalog, photo_id: int) -> Path | None:
    """Path of the photo's full-size picture if it was made already. Raises as `full_path`."""
    target = _target(catalog, photo_id)[2]
    return target if exists(target) else None


def full_path(catalog: Catalog, photo_id: int) -> Path:
    """Path of the photo's full-size picture, made on first use under `cache/full/`.

    Raises KeyError if there is nothing to show, DecodeError if the file can't be read, and
    CacheError if the picture can't be saved (as `preview_path`)."""
    path, role, target, rel = _target(catalog, photo_id)
    if not exists(target):
        image = decode(path, role, FULL_EDGE, full=True).image
        root = cache_dir()
        # Written once, never replaced: another request may be reading it, and Windows
        # refuses to replace an open file.
        with _writing:
            if not exists(target):
                try:
                    write_jpeg(root, rel, image, quality=_QUALITY)
                except OSError as exc:
                    raise CacheError(str(exc)) from exc
                trim_full_cache(root / "full", target)
    return target


def _plain_files(root: Path) -> list[tuple[float, int, Path]]:
    """(modified time, size, path) of every plain file under `root`. Links and Windows
    junctions are neither followed nor counted; a folder that can't be looked at is passed
    over."""
    found: list[tuple[float, int, Path]] = []
    folders = [root]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        if entry.is_junction():  # a folder to `is_dir` on Windows
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            folders.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False) and not entry.name.endswith(
                            ".tmp"  # one being written
                        ):
                            st = entry.stat(follow_symlinks=False)
                            found.append((st.st_mtime, st.st_size, Path(entry.path)))
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def trim_full_cache(root: Path, keep: Path) -> None:
    """If the plain files under `root` (`cache/full/`) add up to more than `FULL_CACHE_BYTES`,
    remove the oldest by modified time until they add up to at most 75% of it. `keep`, the one
    just written, is never removed; a file that can't be removed (open on Windows) is skipped.
    Only plain files whose resolved path is inside `root` are ever removed; nothing is removed
    if `root` is itself a link."""
    if not is_real_dir(root):
        return
    try:
        real_root = root.resolve(strict=True)
        kept = keep.resolve()
    except OSError:
        return
    files = _plain_files(root)
    total = sum(size for _, size, _ in files)
    cap = FULL_CACHE_BYTES
    if total <= cap:
        return
    goal = cap * _TRIM_TO
    for _, size, path in sorted(files, key=lambda f: f[0]):
        if total <= goal:
            break
        try:
            real = path.resolve(strict=True)
            if real == kept or not real.is_relative_to(real_root) or path.is_symlink():
                continue
            path.unlink()
        except OSError:
            continue
        total -= size
