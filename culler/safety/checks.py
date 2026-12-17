"""The checks that decide whether a photo may leave its library folder (docs/SAFETY.md).

Used twice: when a removal plan is built and again, against the disk, at confirm time.
"""

from __future__ import annotations

import sqlite3
import stat
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Final

from culler.paths import extended

HOLDING_DIR: Final = ".culler-holding"


class Reasons:
    """Why a photo won't move. User-facing: words from docs/DESIGN.md §9."""

    KEPT: Final = "You marked it Keep."
    CHANGED: Final = "It changed since Culler last looked. Scan again first."
    MISSING: Final = "A file is missing."
    LINK: Final = "A file is a link or sits outside the library."
    LAST_IN_STACK: Final = "It's the last photo left in its burst or lookalikes."
    HELD: Final = "It's already in the holding area."
    NOT_IN_LIBRARY: Final = "It isn't in this library."
    COPY_MISMATCH: Final = "Its copy no longer matches it byte for byte."
    NO_COPY_STAYS: Final = "None of its copies would stay."
    NOT_ALL_COPIED: Final = "Not every file of it has a copy that stays."
    NO_ACCESS: Final = "Culler isn't allowed to read a file."


@dataclass(frozen=True)
class PhotoFile:
    file_id: int
    rel_path: str
    size: int
    mtime_ns: int
    role: str


@dataclass(frozen=True)
class Blocked:
    photo_id: int
    reason: str


def is_link(p: Path) -> bool:
    """A symlink, or a Windows junction (which `is_symlink` doesn't always report)."""
    return p.is_symlink() or p.is_junction()


def _plain_parts(rel_path: str) -> list[str] | None:
    """The '/'-separated parts of a relative path, or None if any part could escape."""
    if not rel_path or "\0" in rel_path or "\\" in rel_path:
        return None
    if PurePosixPath(rel_path).is_absolute():
        return None
    win = PureWindowsPath(rel_path)
    if win.drive or win.root:
        return None
    parts = rel_path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return None
    return parts


def _under_root(root: Path, parts: Sequence[str]) -> Path | None:
    """`root/parts` if the root is still itself and nothing on the way is a link (S7)."""
    try:
        real_root = root.resolve()
        if real_root != root or is_link(root):
            return None
        path = root.joinpath(*parts)
        current = root
        for part in parts:
            current = current / part
            if is_link(current):
                return None
        if not path.resolve().is_relative_to(real_root):
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return path


def safe_path(root: Path, rel_path: str) -> Path | None:
    """The absolute path of a catalog `rel_path` under `root`, or None if it isn't safe (S7).

    `root` is the library root as stored (resolved when the library was added). Unsafe:
    an empty, absolute or drive path, any `..`, `.` or empty component, a backslash, a
    path into the holding area, a symlink anywhere from the root down to the file, a path
    that resolves outside the root, or a root that no longer resolves to itself.
    """
    parts = _plain_parts(rel_path)
    if parts is None or parts[0].casefold() == HOLDING_DIR:
        return None
    return _under_root(root, parts)


def lexists(p: Path) -> bool:
    """Anything at `p`, even a dangling link."""
    return p.exists() or p.is_symlink()


def is_real_dir(p: Path) -> bool:
    """A folder, not a link or junction to one."""
    try:
        return p.is_dir() and not p.is_symlink() and not p.is_junction()
    except OSError:
        return False


def holding_reachable(root: Path, folder: str) -> bool:
    """The library root and `.culler-holding/<folder>` are there, real folders, unmoved."""
    try:
        if not is_real_dir(root) or root.resolve() != root:
            return False
    except (OSError, RuntimeError):
        return False
    hold = root / HOLDING_DIR
    return is_real_dir(hold) and is_real_dir(hold / folder)


def held_path(root: Path, folder: str, rel_path: str) -> Path | None:
    """Where a file of batch `folder` sits in the holding area, or None if it isn't safe.

    The same checks as `safe_path`, from the library root down through the holding folder.
    """
    parts = _plain_parts(rel_path)
    if parts is None or _plain_parts(folder) != [folder]:
        return None
    return _under_root(root, [HOLDING_DIR, folder, *parts])


def regular_in_holding(root: Path, folder: str, rel_path: str) -> Path | None:
    """The held file, if it's safely inside this batch's folder and a regular file (S10).

    Inside `<root>/.culler-holding/<folder>/`, no link or junction from the root down to
    the file itself, resolving under the resolved batch folder, and a regular file.
    """
    path = held_path(root, folder, rel_path)
    if path is None or not holding_reachable(root, folder):
        return None
    try:
        real_batch = (root / HOLDING_DIR / folder).resolve()
        resolved = path.resolve()
        if resolved == real_batch or not resolved.is_relative_to(real_batch):
            return None
        if not stat.S_ISREG(extended(path).lstat().st_mode):  # never follows a link
            return None
    except (OSError, RuntimeError, ValueError):
        return None
    return path


def gone_from_holding(root: Path, folder: str, rel_path: str) -> bool:
    """Nothing at all where this file sits in the holding area, which is reachable."""
    path = held_path(root, folder, rel_path)
    return path is not None and holding_reachable(root, folder) and not lexists(extended(path))


def partly_back(root: Path, gone_rel_paths: Sequence[str]) -> bool:
    """Of a held photo's files gone from the holding area, one's original place is taken
    (or unsafe to look at): part of the photo lives on there (Empty refuses it)."""
    for rel in gone_rel_paths:
        orig = safe_path(root, rel)
        if orig is None or lexists(extended(orig)):
            return True
    return False


def back_by_hand(root: Path, folder: str, rel_path: str, size: int, mtime_ns: int) -> bool:
    """This file of batch `folder` was moved back to its old place by hand: it is there, a
    regular file with the journal's size and modified time, and no longer in the holding area.

    Where the batch folder itself is gone, its files aren't in the holding area either.
    """
    orig = safe_path(root, rel_path)
    held = held_path(root, folder, rel_path)
    if orig is None or held is None:
        return False
    try:
        st = extended(orig).lstat()
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode) or (st.st_size, st.st_mtime_ns) != (size, mtime_ns):
        return False
    try:
        extended(held).lstat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:  # can't look, so it may still be there
        return False
    return False


def held_no_access(root: Path, folder: str, rel_path: str) -> bool:
    """Culler isn't allowed to look at this file of batch `folder` in the holding area."""
    if _plain_parts(folder) != [folder]:
        return False
    return no_access(root, f"{HOLDING_DIR}/{folder}/{rel_path}")


def photo_files(conn: sqlite3.Connection, photo_id: int) -> list[PhotoFile]:
    """Every catalog file of a photo (any role), ordered by path."""
    return [
        PhotoFile(int(r[0]), str(r[1]), int(r[2]), int(r[3]), str(r[4]))
        for r in conn.execute(
            "SELECT id, rel_path, size, mtime_ns, role FROM files "
            "WHERE photo_id = ? ORDER BY rel_path",
            (photo_id,),
        )
    ]


def no_access(root: Path, rel_path: str) -> bool:
    """Culler isn't allowed to look at `root/rel_path`: a permission error stops the way.

    Walks from the root down, one `lstat` per part, and stops (False) at a link or
    junction, a missing part or any other error. Only explains a check that failed.
    """
    parts = _plain_parts(rel_path)
    if parts is None:
        return False
    current = root
    try:
        extended(root).lstat()
        for part in parts:
            current = current / part
            st = extended(current).lstat()
            if stat.S_ISLNK(st.st_mode) or current.is_junction():
                return False
    except PermissionError:
        return True
    except OSError:
        return False
    return False


def check_file(root: Path, f: PhotoFile, state: str) -> str | None:
    """Why this one file may not move now (missing, not readable, a link or outside,
    changed), or None. A permission error is NO_ACCESS, never MISSING or LINK."""
    if state != "present":
        return Reasons.MISSING
    path = safe_path(root, f.rel_path)
    if path is None:
        return Reasons.NO_ACCESS if no_access(root, f.rel_path) else Reasons.LINK
    try:
        st = extended(path).lstat()  # never follows a link
    except PermissionError:
        return Reasons.NO_ACCESS
    except OSError:
        return Reasons.MISSING
    if stat.S_ISLNK(st.st_mode):
        return Reasons.LINK
    if not stat.S_ISREG(st.st_mode):
        return Reasons.CHANGED
    if st.st_size != f.size or st.st_mtime_ns != f.mtime_ns:
        return Reasons.CHANGED
    return None


def check_photo(conn: sqlite3.Connection, root: Path, library_id: int, photo_id: int) -> str | None:
    """The first reason this photo may not move, or None. The stack rule is separate.

    Order: not in this library; already held (its files aren't at their paths any more);
    marked Keep; then each file: missing, a link or outside the library, changed.
    """
    row = conn.execute(
        "SELECT status, flag, held_batch_id FROM photos WHERE id = ? AND library_id = ?",
        (photo_id, library_id),
    ).fetchone()
    if row is None:
        return Reasons.NOT_IN_LIBRARY
    status, flag, held = str(row[0]), int(row[1]), row[2]
    if held is not None:
        return Reasons.HELD
    if flag == 1:  # Keep
        return Reasons.KEPT
    if status != "present":
        return Reasons.MISSING
    files = conn.execute(
        "SELECT id, rel_path, size, mtime_ns, role, state, library_id FROM files "
        "WHERE photo_id = ? ORDER BY rel_path",
        (photo_id,),
    ).fetchall()
    if not files:
        return Reasons.MISSING
    for r in files:
        if int(r[6]) != library_id:
            return Reasons.NOT_IN_LIBRARY
        f = PhotoFile(int(r[0]), str(r[1]), int(r[2]), int(r[3]), str(r[4]))
        reason = check_file(root, f, str(r[5]))
        if reason is not None:
            return reason
    return None


def last_in_stack(conn: sqlite3.Connection, photo_ids: Sequence[int]) -> dict[int, str]:
    """S5: a stack keeps at least one photo that is present, not held and not in this set.

    For each stack the candidates would empty, block one candidate: Our pick if it's among
    them, else the highest-scoring one (ties go to the lowest id). Returns id -> reason.
    """
    candidates = set(photo_ids)
    if not candidates:
        return {}
    stack_ids: set[int] = set()
    for pid in candidates:
        r = conn.execute("SELECT stack_id FROM stack_members WHERE photo_id = ?", (pid,)).fetchone()
        if r is not None:
            stack_ids.add(int(r[0]))
    out: dict[int, str] = {}
    for sid in sorted(stack_ids):
        pick_row = conn.execute("SELECT pick_photo_id FROM stacks WHERE id = ?", (sid,)).fetchone()
        pick = int(pick_row[0]) if pick_row is not None else None
        members = conn.execute(
            "SELECT m.photo_id, m.score, p.status, p.held_batch_id FROM stack_members m "
            "JOIN photos p ON p.id = m.photo_id WHERE m.stack_id = ?",
            (sid,),
        ).fetchall()
        remaining = [
            int(m[0])
            for m in members
            if int(m[0]) not in candidates and m[2] == "present" and m[3] is None
        ]
        if remaining:
            continue
        in_set = {int(m[0]): float(m[1]) for m in members if int(m[0]) in candidates}
        if pick is not None and pick in in_set:
            out[pick] = Reasons.LAST_IN_STACK
        else:
            best = min(in_set, key=lambda p: (-in_set[p], p))
            out[best] = Reasons.LAST_IN_STACK
    return out
