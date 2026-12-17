"""Only one Culler per data folder, enforced by an OS file lock.

The lock is `<folder>/culler.lock`. The OS drops it when the holding process exits or dies, so
a crash never leaves a stale lock. On macOS and Linux the folder itself is locked too (a
read-only descriptor), because deleting `culler.lock` would otherwise let a second Culler lock
a fresh file; if the folder can't be opened or locked (other than busy), the file alone is
used.
Windows can't delete an open file, so it locks the file alone. The catalog file is never
opened for locking: closing any descriptor to it drops SQLite's own POSIX locks.

Inside one process it is re-entrant: holds are counted per data folder (POSIX) or lock file
(Windows), keyed by device and inode, so a path spelt differently (case on macOS or Windows,
relative or absolute, a link) is the same hold. A hold owns every descriptor it opened. A
forked child inherits no holds: it must lock for itself, and while the parent holds the lock
it is refused.
"""

from __future__ import annotations

import errno
import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

LOCK_NAME: Final = "culler.lock"
MESSAGE: Final = "Culler is already running. Use the window that's open, or quit it first."
CANT_WRITE: Final = "Culler can't write to its data folder: {folder}"
CANT_LOCK: Final = "Culler can't lock its data folder (the drive may not support it): {folder}"

# What `msvcrt.locking(LK_NBLCK)` raises when another process has the byte locked.
_WIN_BUSY: Final = frozenset({errno.EACCES, getattr(errno, "EDEADLOCK", errno.EDEADLK)})
_POSIX_BUSY: Final = frozenset({errno.EWOULDBLOCK, errno.EAGAIN})
_POSIX_NO_LOCKS: Final = frozenset({errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOLCK})


class AlreadyRunning(RuntimeError):
    """Another Culler process is using this data folder."""

    def __init__(self) -> None:
        super().__init__(MESSAGE)


@dataclass(frozen=True)
class Handle:
    """One hold on a data folder's lock, from `acquire`; give it back to `release`."""

    key: tuple[int, int]


@dataclass
class _Hold:
    fds: list[int]
    count: int


_holds: dict[tuple[int, int], _Hold] = {}
_guard = threading.Lock()


def _lock_error(exc: OSError, folder: Path, *, windows: bool) -> Exception:
    """What a failed non-blocking lock means: another Culler, or a folder we can't use."""
    if windows:
        if exc.errno in _WIN_BUSY:
            return AlreadyRunning()
    else:
        if isinstance(exc, BlockingIOError) or exc.errno in _POSIX_BUSY:
            return AlreadyRunning()
        if exc.errno in _POSIX_NO_LOCKS:
            return OSError(CANT_LOCK.format(folder=folder))
    return OSError(CANT_WRITE.format(folder=folder))


def _try_lock(fd: int, folder: Path) -> None:
    """Take the OS lock without waiting. Raises AlreadyRunning or a data-folder OSError."""
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        raise _lock_error(exc, folder, windows=sys.platform == "win32") from exc


def _unlock(fd: int) -> None:
    """Unlock and close one descriptor. Never raises: the caller has more to free."""
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass  # closing the descriptor drops the lock anyway
    with suppress(OSError):
        os.close(fd)


def _close_all(fds: list[int]) -> None:
    for fd in fds:
        with suppress(OSError):
            os.close(fd)


def _fd_key(fd: int) -> tuple[int, int]:
    st = os.fstat(fd)
    return st.st_dev, st.st_ino


def _open_folder(folder: Path) -> int | None:
    """POSIX: a read-only descriptor on the folder, or None if it can't be opened."""
    try:
        return os.open(folder, os.O_RDONLY)
    except OSError:
        return None


def _lock_folder(dfd: int, folder: Path) -> None:
    """POSIX: also lock the folder itself. Another Culler holding it is a refusal; any other
    failure (the drive can't lock folders, say) falls back to the file lock alone, which
    still reports real drive problems."""
    if sys.platform != "win32":
        try:
            fcntl.flock(dfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if isinstance(exc, BlockingIOError) or exc.errno in _POSIX_BUSY:
                raise AlreadyRunning() from exc


def acquire(folder: Path) -> Handle:
    """Take (or re-take) the lock for `folder`. Raises AlreadyRunning if another process
    has it, or OSError with a plain message if the folder can't be used."""
    folder = folder.absolute()
    with _guard:
        fds: list[int] = []
        try:
            folder.mkdir(parents=True, exist_ok=True)
            fds.append(os.open(folder / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o644))
            dfd = None if sys.platform == "win32" else _open_folder(folder)
            if dfd is not None:
                fds.append(dfd)  # kept even if it can't be locked: pins the identity
            # On POSIX the hold is the folder's, so deleting the lock file can't free it.
            if sys.platform == "win32":
                key = _fd_key(fds[0])
            elif dfd is not None:
                key = _fd_key(dfd)
            else:
                st = folder.stat()
                key = st.st_dev, st.st_ino
        except OSError as exc:
            _close_all(fds)
            raise OSError(CANT_WRITE.format(folder=folder)) from exc
        hold = _holds.get(key)
        if hold is not None:
            _close_all(fds)
            hold.count += 1
            return Handle(key)
        try:
            if dfd is not None:
                _lock_folder(dfd, folder)
            _try_lock(fds[0], folder)
        except BaseException:
            for fd in fds:
                _unlock(fd)  # drops anything we locked
            raise
        fd = fds[0]
        try:  # the pid is informational only
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        _holds[key] = _Hold(fds, 1)
        return Handle(key)


def release(handle: Handle) -> None:
    """Give back one hold; the OS lock is dropped when the last one goes."""
    with _guard:
        hold = _holds.get(handle.key)
        if hold is None:
            return
        hold.count -= 1
        if hold.count <= 0:
            del _holds[handle.key]
            for fd in hold.fds:
                _unlock(fd)


@contextmanager
def held(folder: Path) -> Iterator[Handle]:
    handle = acquire(folder)
    try:
        yield handle
    finally:
        release(handle)


def is_held(folder: Path) -> bool:
    """True if this process holds the lock for `folder`."""
    try:
        if sys.platform == "win32":
            fd = os.open(folder / LOCK_NAME, os.O_RDONLY)
            try:
                key = _fd_key(fd)
            finally:
                os.close(fd)
        else:
            st = folder.stat()
            key = st.st_dev, st.st_ino
    except OSError:
        return False
    with _guard:
        return key in _holds


def _before_fork() -> None:
    _guard.acquire()


def _after_fork_in_parent() -> None:
    _guard.release()


def _after_fork_in_child() -> None:
    """The child shares the parent's lock (same open file): close its copies, never unlock
    them (that would free the parent's lock), and forget the holds."""
    global _guard
    for hold in _holds.values():
        _close_all(hold.fds)
    _holds.clear()
    _guard = threading.Lock()


if sys.platform != "win32":
    os.register_at_fork(
        before=_before_fork,
        after_in_parent=_after_fork_in_parent,
        after_in_child=_after_fork_in_child,
    )
