"""Folders on this computer: choosing one, and adding it as a library."""

from __future__ import annotations

import getpass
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
from culler.scan.walk import SKIP_DIR_SUFFIXES, skip_dir
from culler.server.errors import ApiError

NOT_A_FOLDER: Final = "Culler can't find that folder."
NO_ACCESS: Final = "Culler isn't allowed to open that folder."
NOT_ALLOWED: Final = "Culler keeps its own files there. Choose another folder."
OTHER_APP: Final = "That folder belongs to another app. Choose another folder."
OVERLAPS: Final = "That folder overlaps {root}, which is already in Culler."
NO_DRIVES: Final = "Culler can't list the drives of this computer. Try again."
MAIN_DISK: Final = "Main disk"

_adding = threading.Lock()  # from looking for overlaps until the library is in the catalog


def _not_a_folder() -> ApiError:
    return ApiError(422, "not_a_folder", NOT_A_FOLDER)


def _is_text(path: str) -> bool:
    """Linux allows any bytes in a name. Those can't go in an answer or in the catalog."""
    try:
        path.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


# Where a Mac finds a folder by its file number (`/.vol`), and two ways to write any path, that
# one too. Such a path doesn't say what the folder is in, so nobody could tell that it is
# inside a library.
_MAC_ODD: Final = frozenset({".vol", ".nofollow", ".resolve"})


def _odd(path: Path) -> bool:
    return sys.platform == "darwin" and not _MAC_ODD.isdisjoint(path.parts[1:2])


def _resolve(path: str) -> Path:
    """The real folder behind an absolute path, links followed."""
    try:
        if _is_text(path) and Path(path).is_absolute():
            real = Path(path).resolve()
            if _is_text(str(real)) and not _odd(Path(path)) and not _odd(real):
                return real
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
    folders: list[Folder]


def _shown(entry: os.DirEntry[str]) -> bool:
    """A real folder Culler would scan: no link, hidden or system folder, or package that
    belongs to another app."""
    if not _is_text(entry.name):
        return False
    try:
        if entry.is_symlink() or entry.is_junction() or not entry.is_dir(follow_symlinks=False):
            return False
        attrs = int(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0))
    except OSError:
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
        folders=[Folder(name, str(here / name)) for name in names],
    )


# --- Drives (U15) --------------------------------------------------------------------------

_MAC_VOLUMES: Final = Path("/Volumes")
_LINUX_MEDIA: Final = (Path("/media"), Path("/run/media"))  # then often one folder per user
_LINUX_MNT: Final = Path("/mnt")


@dataclass(frozen=True)
class Drive:
    name: str
    path: str


def _no_drives() -> ApiError:
    return ApiError(503, "no_drives", NO_DRIVES)


def _mounted(folder: Path, *, missing_ok: bool) -> list[tuple[str, Path]]:
    """The disks mounted right inside `folder`, by name. Raises OSError if it can't be read."""
    try:
        with os.scandir(folder) as entries:
            names = [e.name for e in entries if _is_text(e.name) and not e.name.startswith(".")]
    except FileNotFoundError:
        if missing_ok:
            return []
        raise
    names.sort(key=lambda name: (name.casefold(), name))
    return [
        (name, folder / name)
        for name in names
        if not name.startswith("com.apple.") and os.path.ismount(folder / name)
    ]


def _mac_drives() -> list[Drive]:
    """The disks under /Volumes. The main disk is there too, as a link to `/`."""
    main = Drive(MAIN_DISK, "/")
    others: list[Drive] = []
    with os.scandir(_MAC_VOLUMES) as entries:
        links = sorted(e.name for e in entries if e.is_symlink() and _is_text(e.name))
    for name in links:
        with suppress(OSError, RuntimeError):
            if (_MAC_VOLUMES / name).resolve() == Path("/"):
                main = Drive(name, "/")
                break
    for name, path in _mounted(_MAC_VOLUMES, missing_ok=False):
        if not path.is_symlink():
            others.append(Drive(name, str(path)))
    return [main, *others]


def _linux_drives() -> list[Drive]:
    """`/`, and the disks under /media, /run/media (both also per user) and /mnt. A Linux
    may have none of these folders. One that can't be read is left out, and so are the
    per-user ones if the user's name can't be had. Raises OSError only if none of those that
    are there could be read."""
    try:
        user: str | None = getpass.getuser()
    except (KeyError, OSError):  # no name for this account
        user = None
    tops: list[Path] = []
    for top in _LINUX_MEDIA:
        tops.append(top)
        if user is not None and _is_text(user) and user not in ("", ".", ".."):
            tops.append(top / user)
    tops.append(_LINUX_MNT)
    found: list[tuple[str, Path]] = []
    refused: OSError | None = None
    read = 0
    for top in tops:
        try:
            found += _mounted(top, missing_ok=True)
        except OSError as exc:
            refused = exc
            continue
        read += top.is_dir()
    if refused is not None and read == 0:
        raise refused
    return [Drive(MAIN_DISK, "/"), *(Drive(name, str(path)) for name, path in found)]


def list_drives() -> list[Drive]:
    """The drives of this computer, the main disk first. Never an empty list: if they can't be
    read, that is an error in words."""
    try:
        if sys.platform == "win32":
            drives = [Drive(d, d) for d in os.listdrives() if _is_text(d)]
            if not drives:
                raise _no_drives()
            return drives
        if sys.platform == "darwin":
            return _mac_drives()
        return _linux_drives()
    except (OSError, RuntimeError, KeyError) as exc:  # getpass raises KeyError, OSError
        raise _no_drives() from exc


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


# On a Mac the disk's own files have a second name under this folder: it is really `/Users`,
# `/private` and so on. The folders below share their number with the first name; it doesn't.
_MAC_DATA: Final = Path("/System/Volumes/Data")


def _first_name(path: Path) -> Path | None:
    """The usual name of a path under the Mac's second one, in any spelling."""
    if sys.platform == "darwin":
        second = _names([_MAC_DATA])
        for up in (path, *path.parents):
            if not second.isdisjoint(_names([up])):
                return Path("/", path.relative_to(up))
    return None


class Place:
    """A folder, and every folder it is in."""

    def __init__(self, path: Path) -> None:
        paths = [path]
        with suppress(OSError, RuntimeError):
            paths.append(path.resolve())  # it may have become a link since it was added
        paths += [first for p in paths if (first := _first_name(p)) is not None]
        self.itself = _names(paths)
        self.and_above = _names(up for p in paths for up in (p, *p.parents))

    def same(self, other: Place) -> bool:
        return not self.itself.isdisjoint(other.itself)

    def overlaps(self, other: Place) -> bool:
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
    place = Place(root)
    in_holding = any(part.casefold() == HOLDING_DIR for part in root.parts)
    if in_holding or place.overlaps(Place(data_dir())):
        raise ApiError(409, "not_allowed", NOT_ALLOWED)
    if any(part.casefold().endswith(SKIP_DIR_SUFFIXES) for part in root.parts):
        raise ApiError(409, "not_allowed", OTHER_APP)
    with _adding:
        rows = catalog.conn.execute("SELECT id, root FROM libraries ORDER BY id").fetchall()
        libraries = [(int(r["id"]), str(r["root"]), Place(Path(r["root"]))) for r in rows]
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
