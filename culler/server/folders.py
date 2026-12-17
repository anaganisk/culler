"""Folders on this computer: choosing one, and adding it as a library."""

from __future__ import annotations

import os
import stat
import sys
import threading
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from culler.catalog.db import Catalog
from culler.paths import data_dir, extended
from culler.safety.checks import HOLDING_DIR
from culler.scan.scanner import add_library
from culler.scan.walk import skip_dir
from culler.server.errors import ApiError

NOT_A_FOLDER: Final = "Culler can't find that folder."
NO_ACCESS: Final = "Culler isn't allowed to open that folder."
NOT_ALLOWED: Final = "Culler keeps its own files there. Choose another folder."
OVERLAPS: Final = "That folder overlaps {root}, which is already in Culler."

_adding = threading.Lock()  # from looking for overlaps until the library is in the catalog


def _not_a_folder() -> ApiError:
    return ApiError(422, "not_a_folder", NOT_A_FOLDER)


def _resolve(path: str) -> Path:
    """The real folder behind an absolute path, links followed."""
    try:
        path.encode("utf-8")  # else neither the catalog nor an answer can hold it
        if Path(path).is_absolute():
            return Path(path).resolve()
    except (OSError, RuntimeError, ValueError):  # too long, a loop of links, odd characters
        pass
    raise _not_a_folder()


# --- Choosing a folder ---------------------------------------------------------------------


@dataclass(frozen=True)
class Folder:
    name: str
    path: str


@dataclass(frozen=True)
class FolderList:
    path: str
    parent: str | None  # None at the top
    places: list[str]
    folders: list[Folder]


def _places() -> list[str]:
    drives = ["/"]
    if sys.platform == "win32":
        drives = os.listdrives()
    return list(dict.fromkeys([str(Path.home()), *drives]))


def _shown(entry: os.DirEntry[str]) -> bool:
    """A real folder Culler would scan: no link, hidden or system folder, or package that
    belongs to another app."""
    try:
        entry.name.encode("utf-8")
        if entry.is_symlink() or entry.is_junction() or not entry.is_dir(follow_symlinks=False):
            return False
        attrs = int(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0))
    except (OSError, ValueError):
        return False
    return not attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT and not skip_dir(entry.name, attrs)


def list_folders(path: str | None) -> FolderList:
    """The folders inside one folder, the home folder by default."""
    here = _resolve(str(Path.home()) if path is None else path)
    try:
        with os.scandir(extended(here)) as entries:
            names = [e.name for e in entries if _shown(e)]
    except PermissionError as exc:
        raise ApiError(403, "no_access", NO_ACCESS) from exc
    except (OSError, ValueError) as exc:
        raise _not_a_folder() from exc
    names.sort(key=lambda name: (name.casefold(), name))
    return FolderList(
        path=str(here),
        parent=None if here.parent == here else str(here.parent),
        places=_places(),
        folders=[Folder(name, str(here / name)) for name in names],
    )


# --- Adding a library ----------------------------------------------------------------------

# One folder can have many spellings: upper and lower case, accents, links put in later. So
# folders are compared by what the disk says they are (device and file number) as well as by
# path, which is all there is when a drive isn't connected.
_Names = set[Path | tuple[int, int]]


def _names(paths: Iterable[Path]) -> _Names:
    names: _Names = set()
    for path in paths:
        names.add(path)
        try:
            st = path.stat()
        except (OSError, ValueError):
            continue
        if st.st_ino:  # 0: this disk doesn't number its files
            names.add((st.st_dev, st.st_ino))
    return names


class _Place:
    """A folder, and every folder it is in."""

    def __init__(self, path: Path) -> None:
        paths = [path]
        with suppress(OSError, RuntimeError):
            paths.append(path.resolve())  # it may have become a link since it was added
        self.itself = _names(paths)
        self.and_above = _names(up for p in paths for up in (p, *p.parents))

    def same(self, other: _Place) -> bool:
        return not self.itself.isdisjoint(other.itself)

    def overlaps(self, other: _Place) -> bool:
        return not (
            self.itself.isdisjoint(other.and_above) and other.itself.isdisjoint(self.and_above)
        )


def add(catalog: Catalog, path: str) -> tuple[int, bool]:
    """Add a folder as a library: its id, and whether it is new. One file must never be in two
    libraries, or removing it from one would surprise the other. Writes nothing in the folder."""
    root = _resolve(path)
    try:
        if not root.is_dir():
            raise _not_a_folder()
    except OSError as exc:
        raise _not_a_folder() from exc
    place = _Place(root)
    in_holding = any(part.casefold() == HOLDING_DIR for part in root.parts)
    if in_holding or place.overlaps(_Place(data_dir())):
        raise ApiError(409, "not_allowed", NOT_ALLOWED)
    with _adding:
        rows = catalog.conn.execute("SELECT id, root FROM libraries ORDER BY id").fetchall()
        libraries = [(int(r["id"]), str(r["root"]), _Place(Path(r["root"]))) for r in rows]
        for library_id, _, other in libraries:
            if place.same(other):
                return library_id, False
        for _, other_root, other in libraries:
            if place.overlaps(other):
                raise ApiError(409, "overlaps", OVERLAPS.format(root=other_root))
        try:
            return add_library(catalog, root), True
        except NotADirectoryError as exc:  # gone since we looked
            raise _not_a_folder() from exc
