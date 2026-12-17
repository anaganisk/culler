"""Only one Culler per data folder, enforced by an OS file lock.

The lock is `<folder>/culler.lock`. The OS drops it when the holding process exits or dies, so
a crash never leaves a stale lock. Inside one process it is re-entrant (a count per folder).
"""

from __future__ import annotations

import os
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Final

if sys.platform == "win32":
    import msvcrt
else:
    import fcntl

LOCK_NAME: Final = "culler.lock"
MESSAGE: Final = "Culler is already running. Use the window that's open, or quit it first."


class AlreadyRunning(RuntimeError):
    """Another Culler process is using this data folder."""

    def __init__(self) -> None:
        super().__init__(MESSAGE)


@dataclass
class _Hold:
    fd: int
    count: int


_holds: dict[Path, _Hold] = {}
_guard = threading.Lock()


def _try_lock(fd: int) -> bool:
    """Take the OS lock without waiting. False if another process has it."""
    if sys.platform == "win32":
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


def _unlock(fd: int) -> None:
    try:
        if sys.platform == "win32":
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass  # closing the descriptor drops the lock anyway
    os.close(fd)


def acquire(folder: Path) -> None:
    """Take (or re-take) the lock for `folder`. Raises AlreadyRunning if another process has it."""
    key = folder.resolve()
    with _guard:
        hold = _holds.get(key)
        if hold is not None:
            hold.count += 1
            return
        try:
            key.mkdir(parents=True, exist_ok=True)
            fd = os.open(key / LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o644)
        except OSError as exc:
            raise OSError(f"Culler can't write to its data folder: {key}") from exc
        try:
            locked = _try_lock(fd)
        except OSError as exc:
            os.close(fd)
            raise OSError(f"Culler can't write to its data folder: {key}") from exc
        if not locked:
            os.close(fd)
            raise AlreadyRunning
        try:  # the pid is informational only
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        except OSError:
            pass
        _holds[key] = _Hold(fd, 1)


def release(folder: Path) -> None:
    """Give back one hold on `folder`; the OS lock is dropped when the last one goes."""
    key = folder.resolve()
    with _guard:
        hold = _holds.get(key)
        if hold is None:
            return
        hold.count -= 1
        if hold.count <= 0:
            del _holds[key]
            _unlock(hold.fd)


@contextmanager
def held(folder: Path) -> Iterator[None]:
    acquire(folder)
    try:
        yield
    finally:
        release(folder)


def is_held(folder: Path) -> bool:
    """True if this process holds the lock for `folder`."""
    with _guard:
        return folder.resolve() in _holds
