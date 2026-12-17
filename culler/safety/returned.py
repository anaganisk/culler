"""A photo whose files are in their old place again gets its names back (R22).

Put them back and recovery both need this. `release` runs in the write that takes the photo out
of its batch. `pair` follows once every photo of the batch is back, because photos that are put
back together may share a stem. Recovery and scans do it too, for photos that were left over.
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
from culler.paths import extended, reachable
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
    others: names.Others,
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
        if f.file_id in moved or not others.have(photo_id, f.rel_path) or _unchanged(root, f)
    }


def release(w: sqlite3.Connection, batch_id: int, photo_id: int, paths: Mapping[int, str]) -> None:
    """The photo leaves the batch, under its own names. `paths`: where its files are, by id.

    It may be joined with files that are there, which no plan made until now has shown. So the
    library's unused plans go, as they do in an update (R17).
    """
    w.execute(
        "UPDATE photos SET held_batch_id = NULL WHERE id = ? AND held_batch_id = ?",
        (photo_id, batch_id),
    )
    w.execute(
        "DELETE FROM removal_plans WHERE used_at IS NULL "
        "AND library_id = (SELECT library_id FROM photos WHERE id = ?)",
        (photo_id,),
    )
    names.take_back(w, photo_id, paths)


def pair(catalog: Catalog, root: Path, library_id: int, *, keep_rows: bool) -> bool:
    """Pair every photo that came back with what is in its place by now, as a scan would. False
    if the drive isn't there (any more): whatever is left waits for the next recovery or scan.
    `keep_rows`: see `names.pair_again`."""
    stems = names.unpaired(catalog.conn, library_id)
    if stems and not reachable(root):
        return False
    for stem in stems:
        mine, others = names.files_of(catalog.conn, stem)
        there, same = _on_disk(root, others, mine)
        # A file that isn't found is gone only if the drive is there.
        if len(there) < len(others) and not reachable(root):
            return False
        with catalog.write() as w:
            names.pair_again(w, stem, there, same, keep_rows=keep_rows)
    return True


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


def _on_disk(
    root: Path, rel_paths: Iterable[str], mine: Iterable[str]
) -> tuple[set[str], dict[str, str]]:
    """Which of these files are on the disk. If Culler can't look, the file is there. One of
    `mine` that answers to another spelling of its name isn't counted, but listed: the other
    name, and its own."""
    there: set[str] = set()
    same: dict[str, str] = {}
    own: dict[str, os.stat_result] | None = None
    for rel in rel_paths:
        try:
            st = _lstat(root, rel)
        except OSError:
            there.add(rel)
            continue
        if st is None:
            continue
        if own is None:
            own = _stats(root, mine)
        for name, o in own.items():
            if os.path.samestat(st, o) and (st.st_size, st.st_mtime_ns) == (
                o.st_size,
                o.st_mtime_ns,
            ):
                same[rel] = name
                break
        else:
            there.add(rel)
    return there, same


def _stats(root: Path, rel_paths: Iterable[str]) -> dict[str, os.stat_result]:
    out: dict[str, os.stat_result] = {}
    for rel in rel_paths:
        try:
            st = _lstat(root, rel)
        except OSError:
            continue
        if st is not None:
            out[rel] = st
    return out
