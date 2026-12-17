"""A photo whose files are in their old place again gets its names back (R22).

Put them back and recovery both need this. `release` runs in the write that takes the photo out
of its batch. `pair` follows once every photo of the batch is back, because photos that are put
back together may share a stem.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Container, Iterable, Mapping
from pathlib import Path
from typing import Protocol

from culler.catalog import names
from culler.catalog.db import Catalog
from culler.paths import extended
from culler.safety.checks import safe_path


class _Journalled(Protocol):
    @property
    def file_id(self) -> int: ...
    @property
    def rel_path(self) -> str: ...
    @property
    def size(self) -> int: ...
    @property
    def mtime_ns(self) -> int: ...


def in_place(
    conn: sqlite3.Connection,
    root: Path,
    photo_id: int,
    files: Iterable[_Journalled],
    moved: Container[int],
) -> dict[int, str]:
    """Which files at the photo's old places are its own: file id to path. Changes nothing.

    `moved` are those that Culler itself moved back. At the place of any other there may be a
    different file by now. It is one if it differs from the journal and the catalog has the name
    for something else.
    """
    return {
        f.file_id: f.rel_path
        for f in files
        if f.file_id in moved
        or not names.is_taken(conn, photo_id, f.rel_path)
        or _unchanged(root, f)
    }


def release(w: sqlite3.Connection, batch_id: int, photo_id: int, paths: Mapping[int, str]) -> None:
    """The photo leaves the batch, under its own names. `paths`: where its files are, by id."""
    w.execute(
        "UPDATE photos SET held_batch_id = NULL WHERE id = ? AND held_batch_id = ?",
        (photo_id, batch_id),
    )
    names.take_back(w, photo_id, paths)


def pair(catalog: Catalog, root: Path, photo_ids: Iterable[int], *, keep_rows: bool) -> None:
    """Pair the released photos with what is in their place by now, as a scan would. If this is
    cut short, the next scan of a folder that changed does it. `keep_rows`: see `pair_again`."""
    for photo_id in photo_ids:
        if not names.needs_pairing(catalog.conn, photo_id):
            continue
        mine = [
            str(r[0])
            for r in catalog.conn.execute(
                "SELECT rel_path FROM files WHERE photo_id = ? AND state = 'present'", (photo_id,)
            )
        ]
        there = _on_disk(root, names.neighbours(catalog.conn, photo_id), mine)
        with catalog.write() as w:
            names.pair_again(w, photo_id, there, keep_row=keep_rows)


def _lstat(root: Path, rel_path: str) -> os.stat_result | None:
    """None if nothing is there. Raises OSError if Culler can't look."""
    path = safe_path(root, rel_path)
    if path is None:
        raise OSError(f"Not a safe path: {rel_path}")
    try:
        return extended(path).lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None


def _unchanged(root: Path, f: _Journalled) -> bool:
    try:
        st = _lstat(root, f.rel_path)
    except OSError:
        return False
    return (
        st is not None
        and stat.S_ISREG(st.st_mode)
        and (st.st_size, st.st_mtime_ns) == (f.size, f.mtime_ns)
    )


def _on_disk(root: Path, rel_paths: Iterable[str], mine: Iterable[str]) -> set[str]:
    """Which of these files are on the disk. One of `mine` that answers to another spelling of
    its name isn't one of them. If Culler can't look, the file is there."""
    own: list[os.stat_result] = []
    for rel in mine:
        try:
            st = _lstat(root, rel)
        except OSError:
            continue
        if st is not None:
            own.append(st)
    there: set[str] = set()
    for rel in rel_paths:
        try:
            st = _lstat(root, rel)
        except OSError:
            there.add(rel)
            continue
        if st is not None and not any(
            os.path.samestat(st, o) and (st.st_size, st.st_mtime_ns) == (o.st_size, o.st_mtime_ns)
            for o in own
        ):
            there.add(rel)
    return there
