"""Confirm a removal plan and move its photos into the holding area: SAFETY.md step 2.

Every check runs again against the disk at confirm time, copies are re-hashed, and files
move by rename only into `<library>/.culler-holding/<batch>/`, keeping their relative
paths. The batch is journalled in the catalog before the first rename and after each
photo, so a batch cut short (the app died) is made whole by `recover_interrupted`.
"""

from __future__ import annotations

import errno
import os
import secrets
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from culler.analyze.hashing import full_hash
from culler.analyze.runner import IS_SOURCE_SQL
from culler.catalog.db import Catalog
from culler.paths import extended
from culler.safety.checks import (
    HOLDING_DIR,
    Blocked,
    PhotoFile,
    Reasons,
    check_photo,
    held_path,
    last_in_stack,
    photo_files,
    safe_path,
)
from culler.safety.plan import PLAN_TTL_S, PlanError

# One move or put-back at a time in this process, so that one confirm never "recovers" a
# batch another thread is still moving. Task 4's put-back takes it too (re-entrant).
MOVE_LOCK = threading.RLock()

_SETUP_FAILED = "Culler couldn't set up the holding area safely. Nothing was moved."


@dataclass(frozen=True)
class MoveResult:
    batch_id: int
    folder: str
    moved: list[int]
    skipped: list[Blocked]


def holding_root(root: Path) -> Path:
    """The library's holding area: `<root>/.culler-holding`."""
    return root / HOLDING_DIR


def new_batch_folder(now: float) -> str:
    """A batch folder name (S8): local time `YYYYMMDD-HHMMSS` plus 6 random hex digits."""
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(3)


def _lexists(p: Path) -> bool:
    return p.exists() or p.is_symlink()


def move_no_clobber(src: Path, dst: Path) -> None:
    """Rename `src` to `dst`, never replacing anything. Never a copy-then-delete.

    Raises FileExistsError if anything (even a dangling link) is at `dst`. A rename that
    fails, including across disks (EXDEV), raises its OSError.
    """
    s, d = extended(src), extended(dst)
    if _lexists(d):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
    d.parent.mkdir(parents=True, exist_ok=True)
    s.rename(d)


def _library_root(conn: sqlite3.Connection, library_id: int) -> Path | None:
    row = conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,)).fetchone()
    return None if row is None else Path(str(row[0]))


def recover_interrupted(catalog: Catalog, library_id: int) -> None:
    """Finish any batch of this library left in `moving` (S9).

    Per photo: if every file reached the holding area, the photo counts as held. Otherwise
    its files that reached holding go back to their original paths; if any original path
    is taken (or unsafe), nothing of that photo goes back and it counts as held, so nothing
    is lost or overwritten. The batch ends `held` if any photo is held, else `restored`.
    """
    with MOVE_LOCK:
        conn = catalog.conn
        root = _library_root(conn, library_id)
        if root is None:
            return
        batches = conn.execute(
            "SELECT id, folder FROM batches WHERE library_id = ? AND state = 'moving' ORDER BY id",
            (library_id,),
        ).fetchall()
        for batch in batches:
            _recover_batch(catalog, root, int(batch[0]), str(batch[1]))


def _recover_batch(catalog: Catalog, root: Path, batch_id: int, folder: str) -> None:
    conn = catalog.conn
    rows = conn.execute(
        "SELECT photo_id, file_id, rel_path FROM batch_files WHERE batch_id = ? "
        "ORDER BY photo_id, rel_path",
        (batch_id,),
    ).fetchall()
    by_photo: dict[int, list[tuple[int, str, Path]]] = {}
    for r in rows:
        held = held_path(root, folder, str(r[2]))
        if held is None:
            # The holding area isn't safe to read (a link, or a moved library). Leave the
            # batch `moving` rather than guess where its files are.
            return
        by_photo.setdefault(int(r[0]), []).append((int(r[1]), str(r[2]), held))

    for pid, files in by_photo.items():
        in_hold = [(fid, rel, held) for fid, rel, held in files if _lexists(extended(held))]
        held_ids = [fid for fid, _, _ in in_hold]
        if len(in_hold) < len(files):
            back = [(safe_path(root, rel), held) for _, rel, held in in_hold]
            if all(orig is not None and not _lexists(extended(orig)) for orig, _ in back):
                returned: list[int] = []
                try:
                    for (orig, held), (fid, _, _) in zip(back, in_hold, strict=True):
                        assert orig is not None
                        move_no_clobber(held, orig)
                        returned.append(fid)
                except OSError:
                    held_ids = [fid for fid in held_ids if fid not in returned]
                else:
                    held_ids = []
        with catalog.write() as w:
            if held_ids:
                # Held (fully, or partly because a file couldn't go back). moved=1 marks
                # exactly the files that are in the holding area.
                w.executemany(
                    "UPDATE batch_files SET moved = 1 WHERE batch_id = ? AND file_id = ?",
                    [(batch_id, fid) for fid in held_ids],
                )
                w.execute("UPDATE photos SET held_batch_id = ? WHERE id = ?", (batch_id, pid))
            else:
                w.execute(
                    "DELETE FROM batch_files WHERE batch_id = ? AND photo_id = ?",
                    (batch_id, pid),
                )
                w.execute(
                    "UPDATE photos SET held_batch_id = NULL WHERE id = ? AND held_batch_id = ?",
                    (pid, batch_id),
                )

    with catalog.write() as w:
        any_held = w.execute(
            "SELECT 1 FROM photos WHERE held_batch_id = ? LIMIT 1", (batch_id,)
        ).fetchone()
        w.execute(
            "UPDATE batches SET state = ?, finished_at = ? WHERE id = ?",
            ("held" if any_held else "restored", time.time(), batch_id),
        )


def _check_plan(catalog: Catalog, plan_id: str, typed_count: int, at: float) -> int:
    """Refuse an unknown, used, expired or wrongly counted plan (S3, S4). Claims nothing.

    Returns the plan's library id.
    """
    row = catalog.conn.execute(
        "SELECT library_id, created_at, photo_count, used_at FROM removal_plans WHERE id = ?",
        (plan_id,),
    ).fetchone()
    if row is None:
        raise PlanError("No such plan.")
    if row[3] is not None:
        raise PlanError("This plan was already used.")
    if at - float(row[1]) > PLAN_TTL_S:
        raise PlanError("This plan has expired. Make a new one.")
    count = int(row[2])
    if type(typed_count) is not int or typed_count != count:
        raise PlanError(f"Type {count} to confirm.")
    return int(row[0])


def _claim_plan(catalog: Catalog, plan_id: str, at: float) -> None:
    """Use the plan up, atomically: of two confirms racing here, exactly one wins (S3)."""
    with catalog.write() as w:
        cur = w.execute(
            "UPDATE removal_plans SET used_at = ? WHERE id = ? AND used_at IS NULL",
            (at, plan_id),
        )
        if cur.rowcount != 1:
            raise PlanError("This plan was already used.")


def _source_path(conn: sqlite3.Connection, root: Path, photo_id: int) -> Path | None:
    row = conn.execute(
        f"SELECT f.rel_path FROM files f WHERE f.photo_id = ? AND f.state = 'present' "
        f"AND f.role != 'xmp' AND {IS_SOURCE_SQL}",
        (photo_id,),
    ).fetchone()
    return None if row is None else safe_path(root, str(row[0]))


def _hash(path: Path) -> bytes | None:
    try:
        return full_hash(extended(path))
    except OSError:
        return None


def _copy_reason(
    conn: sqlite3.Connection, root: Path, library_id: int, photo_id: int, batch: set[int]
) -> str | None:
    """S6: a photo with byte-identical copies needs one that stays, re-hashed equal now."""
    sets = conn.execute(
        "SELECT s.id, s.keeper_photo_id FROM copy_members m "
        "JOIN copy_sets s ON s.id = m.copy_set_id "
        "WHERE m.photo_id = ? AND s.library_id = ? ORDER BY s.id",
        (photo_id, library_id),
    ).fetchall()
    for set_id, keeper in sets:
        members = [
            int(r[0])
            for r in conn.execute(
                "SELECT m.photo_id FROM copy_members m JOIN photos p ON p.id = m.photo_id "
                "WHERE m.copy_set_id = ? AND p.library_id = ? AND p.status = 'present' "
                "AND p.held_batch_id IS NULL",
                (set_id, library_id),
            )
        ]
        stayers = sorted(
            (m for m in members if m != photo_id and m not in batch),
            key=lambda m: (m != int(keeper), m),
        )
        if not stayers:
            return Reasons.NO_COPY_STAYS
        mine, theirs = _source_path(conn, root, photo_id), _source_path(conn, root, stayers[0])
        if mine is None or theirs is None:
            return Reasons.COPY_MISMATCH
        a, b = _hash(mine), _hash(theirs)
        if a is None or b is None or a != b:
            return Reasons.COPY_MISMATCH
    return None


def _make_batch_dir(root: Path, folder: str) -> Path:
    """Create `.culler-holding/<folder>` and check it (S7). Raises PlanError if unsafe."""
    hold = holding_root(root)
    batch_dir = hold / folder
    try:
        real_root = root.resolve()
        if real_root != root or root.is_symlink() or root.is_junction():
            raise PlanError(_SETUP_FAILED)
        for p in (hold, batch_dir):
            extended(p).mkdir(exist_ok=True)
            if p.is_symlink() or p.is_junction() or not p.is_dir():
                raise PlanError(_SETUP_FAILED)
        if batch_dir.resolve() != real_root / HOLDING_DIR / folder:
            raise PlanError(_SETUP_FAILED)
    except OSError as exc:
        raise PlanError(_SETUP_FAILED) from exc
    return batch_dir


def confirm_and_move(
    catalog: Catalog, plan_id: str, typed_count: int, *, now: Callable[[], float] = time.time
) -> MoveResult:
    """Confirm a plan with the photo count the user typed, then move its photos to holding.

    The plan is claimed (single use) before anything else runs; a check that fails later
    doesn't give it back. A photo that fails any check, or whose files don't all move, is
    skipped with a reason and left where it was.
    """
    at = now()
    library_id = _check_plan(catalog, plan_id, typed_count, at)
    _claim_plan(catalog, plan_id, at)
    with MOVE_LOCK:
        recover_interrupted(catalog, library_id)
        conn = catalog.conn
        root = _library_root(conn, library_id)
        if root is None:
            raise PlanError("That library isn't in Culler any more.")
        ids = [
            int(r[0])
            for r in conn.execute(
                "SELECT photo_id FROM removal_plan_photos WHERE plan_id = ? ORDER BY photo_id",
                (plan_id,),
            )
        ]

        # Every check again, against the disk.
        reasons: dict[int, str] = {}
        survivors: list[int] = []
        for pid in ids:
            reason = check_photo(conn, root, library_id, pid)
            if reason is None:
                survivors.append(pid)
            else:
                reasons[pid] = reason
        reasons.update(last_in_stack(conn, survivors))
        batch = {pid for pid in survivors if pid not in reasons}
        for pid in sorted(batch):
            reason = _copy_reason(conn, root, library_id, pid, batch)
            if reason is not None:
                reasons[pid] = reason
        to_move = [pid for pid in ids if pid not in reasons]
        files = {pid: photo_files(conn, pid) for pid in to_move}

        started = now()
        folder = new_batch_folder(started)
        batch_dir = _make_batch_dir(root, folder)

        # Journal "before": the batch and every file about to move.
        with catalog.write() as w:
            cur = w.execute(
                "INSERT INTO batches (library_id, folder, created_at, state) "
                "VALUES (?, ?, ?, 'moving')",
                (library_id, folder, started),
            )
            assert cur.lastrowid is not None
            batch_id = int(cur.lastrowid)
            w.executemany(
                "INSERT INTO batch_files (batch_id, photo_id, file_id, rel_path, size, mtime_ns) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (batch_id, pid, f.file_id, f.rel_path, f.size, f.mtime_ns)
                    for pid in to_move
                    for f in files[pid]
                ],
            )

        moved: list[int] = []
        for pid in to_move:
            failure = _move_photo(root, batch_dir, files[pid])
            with catalog.write() as w:
                if failure is None:
                    w.execute(
                        "UPDATE batch_files SET moved = 1 WHERE batch_id = ? AND photo_id = ?",
                        (batch_id, pid),
                    )
                    w.execute("UPDATE photos SET held_batch_id = ? WHERE id = ?", (batch_id, pid))
                else:
                    w.execute(
                        "DELETE FROM batch_files WHERE batch_id = ? AND photo_id = ?",
                        (batch_id, pid),
                    )
            if failure is None:
                moved.append(pid)
            else:
                reasons[pid] = failure

        # Journal "after".
        with catalog.write() as w:
            w.execute(
                "UPDATE batches SET state = 'held', finished_at = ? WHERE id = ?",
                (now(), batch_id),
            )
    skipped = [Blocked(pid, reasons[pid]) for pid in ids if pid in reasons]
    return MoveResult(batch_id, folder, moved, skipped)


def _move_photo(root: Path, batch_dir: Path, files: list[PhotoFile]) -> str | None:
    """Move one photo's files, all or nothing. Returns why it failed, or None.

    If a rename fails, the files already moved are renamed back. If renaming one back
    fails too, this raises: the batch stays `moving` for `recover_interrupted`.
    """
    done: list[tuple[Path, Path]] = []
    try:
        for f in files:
            parts = f.rel_path.split("/")
            src, dst = root.joinpath(*parts), batch_dir.joinpath(*parts)
            move_no_clobber(src, dst)
            done.append((src, dst))
    except OSError as exc:
        for src, dst in reversed(done):
            move_no_clobber(dst, src)
        return f"Couldn't move it ({exc.strerror or exc}). Nothing of it was moved."
    return None
