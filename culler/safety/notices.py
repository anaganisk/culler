"""Plain-words notices for stuck or confusing states of the holding area (ruling O6).

The UI shows `Notice.message` as is. `notices` only reads the catalog and looks at the
disk: it never moves, writes or recovers anything. Recovery runs on the next confirm,
Put them back or Empty; a notice describes what is there now.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from culler.catalog.db import Catalog
from culler.paths import extended
from culler.safety.checks import (
    HOLDING_DIR,
    back_by_hand,
    gone_from_holding,
    is_link,
    lexists,
    regular_in_holding,
    safe_path,
)
from culler.safety.move import MOVE_LOCK, in_play, place_files

Kind = Literal["waiting", "name_taken", "all_back", "partly_back", "files_gone"]
KINDS: Final[tuple[Kind, ...]] = (
    "waiting",
    "name_taken",
    "all_back",
    "partly_back",
    "files_gone",
)

UNREACHABLE: Final = (
    "Some photos are still being moved into the Holding area, but its folder can't be "
    "reached. Connect the drive with your library and try again."
)
LINKED: Final = (
    "Culler stopped moving some photos because the Holding area folder was replaced by a "
    "link. Nothing more will move until it is a normal folder again."
)

# Which file names a photo: JPEG first, then HEIC, other images, RAW (as analysis picks).
_RANK: Final = {"jpeg": 0, "heic": 1, "image": 2}


@dataclass(frozen=True)
class Notice:
    kind: Kind
    batch_id: int
    photo_ids: list[int]
    message: str


@dataclass(frozen=True)
class _Row:
    rel_path: str
    moved: bool
    role: str | None
    size: int
    mtime_ns: int


def notices(catalog: Catalog, library_id: int) -> list[Notice]:
    """Every notice for this library's holding area, read only.

    - `waiting`: a batch still `moving` (recovery couldn't settle it, or hasn't run yet).
      One per batch: its folder can't be reached, or it (or the Holding area folder, or
      the library folder) is a link, or some photos are part in each place or in neither.
    - For each photo a `held` batch holds, at most one, first match wins:
      `all_back` (every file gone from the Holding area and back at its old place: Empty
      refuses it; Put them back accepts it if every file is unchanged, and the text says
      which), `partly_back` (files gone from the Holding area
      and one's old place taken: both refuse it; names the first such file by path),
      `files_gone` (files gone from the Holding area, nothing back, the rest fine; Empty
      finishes it, and when every file is gone the text says so), `name_taken` (every
      file in the Holding area, an old place taken: Put them back refuses it; names the
      first taken file by path, as Put them back does).

    `{photo}` in a message is the photo's main file name: its first non-sidecar file by
    role (JPEG, HEIC, other image, RAW), then by path, from the batch's journal.

    Sorted by batch id, then kind (waiting, name_taken, all_back, partly_back,
    files_gone), then photo id. Waits for a move, Put them back or Empty running in this process.
    """
    with MOVE_LOCK:
        conn = catalog.conn
        row = conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,)).fetchone()
        if row is None:
            return []
        root = Path(str(row[0]))
        out: list[Notice] = []
        for r in conn.execute(
            "SELECT id, folder, state FROM batches "
            "WHERE library_id = ? AND state IN ('moving', 'held') ORDER BY id",
            (library_id,),
        ).fetchall():
            batch_id, folder, state = int(r[0]), str(r[1]), str(r[2])
            if state == "moving":
                note = _waiting(conn, root, batch_id, folder)
                if note is not None:
                    out.append(note)
            else:
                out += _held(conn, root, batch_id, folder)
    return sorted(out, key=lambda n: (n.batch_id, KINDS.index(n.kind), min(n.photo_ids, default=0)))


def _reach(root: Path, folder: str) -> Literal["ok", "unreachable", "link"]:
    """Whether the library root, the Holding area folder and the batch folder are there.

    Missing (or not a folder) means unreachable; a link or junction, or a root that no
    longer resolves to itself, means link. The first of the three with a problem decides.
    """
    for p in (root, root / HOLDING_DIR, root / HOLDING_DIR / folder):
        try:
            if is_link(p):
                return "link"
            if not lexists(p) or not p.is_dir():
                return "unreachable"
            if p == root and root.resolve() != root:
                return "link"
        except (OSError, RuntimeError):
            return "unreachable"
    return "ok"


def _waiting(conn: sqlite3.Connection, root: Path, batch_id: int, folder: str) -> Notice | None:
    files = in_play(conn, batch_id)
    reach = _reach(root, folder)
    if reach == "unreachable":
        return Notice("waiting", batch_id, sorted(files), UNREACHABLE)
    if reach == "link":
        return Notice("waiting", batch_id, sorted(files), LINKED)
    held_here = {
        int(r[0])
        for r in conn.execute("SELECT id FROM photos WHERE held_batch_id = ?", (batch_id,))
    }
    stuck: list[int] = []
    for pid, fs in files.items():
        try:
            if place_files(root, folder, fs, pid in held_here).stuck:
                stuck.append(pid)
        except OSError:
            stuck.append(pid)  # recovery couldn't look either
    if not stuck:
        return None
    n = len(stuck)
    photos = "1 photo" if n == 1 else f"{n} photos"
    message = (
        f"Culler couldn't finish moving {photos}. Their files are safe; try again after "
        "checking the library folder."
    )
    return Notice("waiting", batch_id, sorted(stuck), message)


def _held(conn: sqlite3.Connection, root: Path, batch_id: int, folder: str) -> list[Notice]:
    out: list[Notice] = []
    held = [
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM photos WHERE held_batch_id = ? ORDER BY id", (batch_id,)
        )
    ]
    for pid in held:
        rows = [
            _Row(str(r[0]), bool(r[1]), None if r[2] is None else str(r[2]), int(r[3]), int(r[4]))
            for r in conn.execute(
                "SELECT b.rel_path, b.moved, f.role, b.size, b.mtime_ns FROM batch_files b "
                "LEFT JOIN files f ON f.id = b.file_id "
                "WHERE b.batch_id = ? AND b.photo_id = ? ORDER BY b.rel_path",
                (batch_id, pid),
            )
        ]
        if not rows or not all(r.moved for r in rows):
            continue
        try:
            found = _held_state(root, folder, rows)
        except OSError:
            continue  # can't look: Put them back and Empty give their own reason
        if found is None:
            continue
        kind, taken = found
        photo = _main_name(rows)
        if kind == "all_back" and taken:
            message = (
                f"All of {photo} is back where it was. Choose Put them back to clear it from "
                "the Holding area."
            )
        elif kind == "all_back":
            message = (
                f"All of {photo} is back where it was. Culler can't Put it back or Send to "
                "Trash it; this will be sorted out in a later version."
            )
        elif kind == "partly_back":
            message = (
                f"Part of {photo} ({taken}) is back where it was, so Culler can't Put it "
                f"back or Send to Trash the rest. Move {taken} back into the Holding area, "
                "or somewhere else."
            )
        elif kind == "files_gone" and taken:
            message = (
                f"All files of {photo} are already gone from the Holding area. Send to "
                "Trash to finish."
            )
        elif kind == "files_gone":
            message = (
                f"Some files of {photo} are already gone from the Holding area. You can "
                "still Send to Trash the rest."
            )
        else:
            message = (
                f"Something named {taken} is already where {photo} was. Move or rename "
                "it, then Put them back."
            )
        out.append(Notice(kind, batch_id, [pid], message))
    return out


def _held_state(root: Path, folder: str, rows: list[_Row]) -> tuple[Kind, str] | None:
    """(kind, detail) for a held photo, or None. May raise OSError.

    The detail is the name of the first taken file (`name_taken`, `partly_back`), "all"
    for `files_gone` when every file is gone and for `all_back` when Put them back accepts
    the photo, else empty.
    """
    gone = [r.rel_path for r in rows if gone_from_holding(root, folder, r.rel_path)]
    if gone:
        # Empty's own check (`partly_back`): an old place taken, or unsafe to look at.
        back: list[str] = []
        for rel in gone:
            orig = safe_path(root, rel)
            if orig is None or lexists(extended(orig)):
                back.append(rel)
        if back:
            if len(back) == len(rows) and all(safe_path(root, r) is not None for r in back):
                return "all_back", "all" if _unchanged(root, folder, rows) else ""
            return "partly_back", back[0].rsplit("/", 1)[-1]
        rest = [r for r in rows if r.rel_path not in gone]
        if all(regular_in_holding(root, folder, r.rel_path) is not None for r in rest):
            return "files_gone", "" if rest else "all"
        return None
    # Put them back's own first check, in its order: the first unsafe or taken place.
    for r in rows:
        dst = safe_path(root, r.rel_path)
        if dst is None:
            return None
        if lexists(extended(dst)):
            if _unchanged(root, folder, rows):  # and the batch folder itself is gone
                return "all_back", "all"
            return "name_taken", r.rel_path.rsplit("/", 1)[-1]
    return None


def _unchanged(root: Path, folder: str, rows: list[_Row]) -> bool:
    """Every file was moved back by hand, as Put them back checks it."""
    return all(back_by_hand(root, folder, r.rel_path, r.size, r.mtime_ns) for r in rows)


def _main_name(rows: list[_Row]) -> str:
    """The photo's main file name: first non-sidecar by role rank, then by path."""
    images = [r for r in rows if r.role != "xmp"] or rows
    best = min(images, key=lambda r: (_RANK.get(r.role or "", 3), r.rel_path))
    return best.rel_path.rsplit("/", 1)[-1]
