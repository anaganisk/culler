"""Content hashes. The quick hash reads at most 128 KiB; the full hash reads the whole file."""

from __future__ import annotations

import hashlib
import threading
from pathlib import Path

CHUNK = 64 * 1024  # bytes read from each end; tests/fixtures' quick-hash trap relies on this
_READ = 1024 * 1024


def quick_hash(path: Path) -> bytes:
    """blake2b of (size, first 64 KiB, last 64 KiB). Equal quick hashes only make a candidate."""
    h = hashlib.blake2b(digest_size=16)
    with path.open("rb") as fh:
        fh.seek(0, 2)
        size = fh.tell()
        h.update(size.to_bytes(8, "little"))
        fh.seek(0)
        h.update(fh.read(CHUNK))
        if size > CHUNK:
            fh.seek(max(CHUNK, size - CHUNK))
            h.update(fh.read(CHUNK))
    return h.digest()


class HashStopped(Exception):
    """`full_hash` was asked to stop before it had read the whole file."""


def full_hash(path: Path, stop: threading.Event | None = None) -> bytes:
    """blake2b of the whole file. Raises HashStopped if `stop` is set before the end."""
    h = hashlib.blake2b(digest_size=32)
    with path.open("rb") as fh:
        while block := fh.read(_READ):
            if stop is not None and stop.is_set():
                raise HashStopped
            h.update(block)
    return h.digest()
