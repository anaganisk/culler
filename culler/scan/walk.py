"""Walk a library with os.scandir. Reads directory entries and stat only, never file contents.

Not followed and not catalogued: symlinks, Windows junctions and other reparse points
(docs/SAFETY.md, Reading rule 2). Skipped: hidden files and folders, NAS and OS system
folders, Culler's holding area, and other apps' photo library packages.
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field
from pathlib import Path

from culler.paths import extended
from culler.scan.pairing import role_of

SKIP_DIR_NAMES = frozenset(
    name.casefold()
    for name in (
        ".culler-holding",
        "@eaDir",  # Synology thumbnails
        "#recycle",  # Synology recycle bin
        "#snapshot",
        "@Recycle",  # QNAP
        "@Recently-Snapshot",
        "$RECYCLE.BIN",
        "System Volume Information",
        "lost+found",
    )
)
# Packages owned by other apps: never touch their insides.
SKIP_DIR_SUFFIXES = (
    ".photoslibrary",
    ".photolibrary",
    ".migratedphotolibrary",
    ".aplibrary",
    ".lrdata",
)

_WIN_HIDDEN_OR_SYSTEM = getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 2) | getattr(
    stat, "FILE_ATTRIBUTE_SYSTEM", 4
)
_WIN_REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _win_attrs(entry: os.DirEntry[str]) -> int:
    return int(getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0))


def skip_dir(name: str, win_attrs: int = 0) -> bool:
    folded = name.casefold()
    return (
        name.startswith(".")
        or folded in SKIP_DIR_NAMES
        or folded.endswith(SKIP_DIR_SUFFIXES)
        or bool(win_attrs & _WIN_HIDDEN_OR_SYSTEM)
    )


@dataclass(frozen=True)
class Found:
    folder: str  # relative to the root, '/'-separated, '' for the root itself
    name: str
    size: int
    mtime_ns: int

    @property
    def rel_path(self) -> str:
        return f"{self.folder}/{self.name}" if self.folder else self.name


@dataclass
class WalkResult:
    files: list[Found] = field(default_factory=list)
    skipped_dirs: list[str] = field(default_factory=list)
    skipped_links: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)  # (rel path, message)
    unreadable_dirs: list[str] = field(default_factory=list)
    unreadable_files: set[str] = field(default_factory=set)  # listed, but couldn't be looked at


def _join(folder: str, name: str) -> str:
    return f"{folder}/{name}" if folder else name


def walk(root: Path) -> WalkResult:
    result = WalkResult()
    on_windows = os.name == "nt"
    stack: list[tuple[str, str]] = [("", str(extended(root)))]
    while stack:
        folder, path = stack.pop()
        try:
            entries = list(os.scandir(path))
        except OSError as exc:
            result.errors.append((folder, exc.strerror or str(exc)))
            result.unreadable_dirs.append(folder)
            continue
        for entry in entries:
            rel = _join(folder, entry.name)
            is_file = False
            try:
                attrs = _win_attrs(entry) if on_windows else 0
                if entry.is_symlink() or entry.is_junction() or attrs & _WIN_REPARSE:
                    result.skipped_links.append(rel)
                elif entry.is_dir(follow_symlinks=False):
                    if skip_dir(entry.name, attrs):
                        result.skipped_dirs.append(rel)
                    else:
                        stack.append((rel, entry.path))
                elif (
                    entry.is_file(follow_symlinks=False)
                    and not entry.name.startswith(".")
                    and role_of(entry.name) is not None
                ):
                    is_file = True
                    st = entry.stat(follow_symlinks=False)
                    result.files.append(Found(folder, entry.name, st.st_size, st.st_mtime_ns))
            except OSError as exc:
                result.errors.append((rel, exc.strerror or str(exc)))
                if not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
                    result.unreadable_files.add(rel)
                    if not is_file:  # it may be a folder
                        result.unreadable_dirs.append(rel)
    return result
