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
import stat
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from culler.analyze.hashing import full_hash
from culler.catalog.db import Catalog
from culler.catalog.names import Others
from culler.paths import extended
from culler.safety.checks import (
    HOLDING_DIR,
    Blocked,
    PhotoFile,
    Reasons,
    check_file,
    check_photo,
    held_path,
    holding_reachable,
    last_in_stack,
    lexists,
    photo_files,
    safe_path,
)
from culler.safety.plan import PLAN_TTL_S, PlanError
from culler.safety.returned import in_place, pair, release

# One move or put-back at a time in this process, so that one confirm never "recovers" a
# batch another thread is still moving. Put them back and empty take it too (re-entrant).
MOVE_LOCK = threading.RLock()

_SETUP_FAILED = "Culler couldn't set up the holding area safely. Nothing was moved."


@dataclass(frozen=True)
class MoveResult:
    batch_id: int | None  # None (and no folder) when nothing moved
    folder: str | None
    moved: list[int]
    skipped: list[Blocked]


def holding_root(root: Path) -> Path:
    """The library's holding area: `<root>/.culler-holding`."""
    return root / HOLDING_DIR


def new_batch_folder(now: float) -> str:
    """A batch folder name (S8): local time `YYYYMMDD-HHMMSS` plus 6 random hex digits."""
    return time.strftime("%Y%m%d-%H%M%S", time.localtime(now)) + "-" + secrets.token_hex(3)


def move_no_clobber(src: Path, dst: Path) -> None:
    """Rename `src` to `dst`, never replacing anything. Never a copy-then-delete.

    Raises FileExistsError if anything (even a dangling link) is at `dst`. A rename that
    fails, including across disks (EXDEV), raises its OSError.
    """
    s, d = extended(src), extended(dst)
    if lexists(d):
        raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(dst))
    d.parent.mkdir(parents=True, exist_ok=True)
    s.rename(d)


def _library_root(conn: sqlite3.Connection, library_id: int) -> Path | None:
    row = conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,)).fetchone()
    return None if row is None else Path(str(row[0]))


def recover_interrupted(catalog: Catalog, library_id: int) -> list[int]:
    """Finish any batch of this library left in `moving` (S9). Returns the photos it
    couldn't settle; their batch stays `moving` and is tried again next time.

    Nothing happens to a batch unless the library root and the batch folder are there
    and are real folders. Per photo, each file is in holding, at its original path, or
    in neither place:
    - all in holding: the photo is held;
    - all at their original paths: it never moved, its journal rows go;
    - some of each: its held files go back, all or nothing (P6). If one can't (its place
      is taken, or a rename fails), the rest of the photo moves forward into holding
      instead, so a held photo always has every file in holding;
    - any file in neither place: nothing is guessed; the photo is left as journalled. The
      one exception is a photo the batch holds with nothing back at its old place: files
      gone from holding were emptied or deleted by hand, so it stays held for empty.
    Rows of photos already put back or emptied are history and are skipped.
    The batch ends `held` if any photo is held, else `restored`. If a rename fails during
    recovery and undoing it fails too, that batch stays `moving` with its photos counted
    unsettled, and the other batches are still recovered.

    Last, the photos that are back in their place, also those an earlier run left over, are
    paired with the files there, if the library can be reached.
    """
    with MOVE_LOCK:
        conn = catalog.conn
        root = _library_root(conn, library_id)
        if root is None:
            return []
        batches = conn.execute(
            "SELECT id, folder FROM batches WHERE library_id = ? AND state = 'moving' ORDER BY id",
            (library_id,),
        ).fetchall()
        others = Others(conn, library_id)
        unresolved: list[int] = []
        for batch in batches:
            batch_id = int(batch[0])
            try:
                unresolved += _recover_batch(catalog, root, others, batch_id, str(batch[1]))
            except OSError:
                # A rename failed and so did undoing it: leave this batch `moving`, its
                # photos unsettled, and go on with the others rather than wedge the library.
                unresolved += list(in_play(conn, batch_id))
        pair(catalog, root, library_id, keep_rows=False)
        return unresolved


def in_play(conn: sqlite3.Connection, batch_id: int) -> dict[int, list[PhotoFile]]:
    """The journal rows of a `moving` batch that recovery still has to settle, by photo.

    Only rows still in play: files of a photo mid-confirm (not yet moved) or of a photo
    the batch holds. Rows of photos put back or emptied are history and settle nothing.
    Ordered by photo id, then path. `role` is left empty.
    """
    by_photo: dict[int, list[PhotoFile]] = {}
    for r in conn.execute(
        "SELECT photo_id, file_id, rel_path, size, mtime_ns FROM batch_files "
        "WHERE batch_id = ? AND (moved = 0 OR photo_id IN "
        "(SELECT id FROM photos WHERE held_batch_id = ?)) ORDER BY photo_id, rel_path",
        (batch_id, batch_id),
    ):
        by_photo.setdefault(int(r[0]), []).append(
            PhotoFile(int(r[1]), str(r[2]), int(r[3]), int(r[4]), "")
        )
    return by_photo


@dataclass(frozen=True)
class Placement:
    """Where the in-play files of one photo of a `moving` batch are now (read only)."""

    in_hold: list[tuple[PhotoFile, Path, Path | None]]  # (file, held path, original path)
    at_orig: list[tuple[PhotoFile, Path, Path]]  # (file, original path, held path)
    gone: int  # held files safely absent from both places (emptied or deleted by hand)
    complete: bool  # False: a file is in neither place, or a path isn't safe

    @property
    def waits(self) -> bool:
        """Recovery leaves this photo as journalled: nothing is guessed."""
        return not self.complete or bool(self.gone and self.at_orig)

    @property
    def stuck(self) -> bool:
        """Recovery waits for it, or has to move files to settle it (part of it in each
        place), which can fail. A photo wholly in one place, or held with files gone
        and nothing back, settles by itself."""
        return self.waits or bool(self.in_hold and self.at_orig)


def place_files(root: Path, folder: str, files: list[PhotoFile], held: bool) -> Placement:
    """Look where each file of a photo is: in holding, at its original path, or gone.

    `held`: the batch holds this photo. Changes nothing. May raise OSError.
    """
    in_hold: list[tuple[PhotoFile, Path, Path | None]] = []
    at_orig: list[tuple[PhotoFile, Path, Path]] = []
    gone = 0
    for f in files:
        held_at = held_path(root, folder, f.rel_path)
        orig = safe_path(root, f.rel_path)
        if held_at is not None and lexists(extended(held_at)):
            in_hold.append((f, held_at, orig))
        elif orig is not None and held_at is not None and lexists(extended(orig)):
            at_orig.append((f, orig, held_at))
        elif held_at is not None and orig is not None and held:
            # A held file safely absent from both places: emptied, or deleted by hand.
            gone += 1
        else:
            return Placement(in_hold, at_orig, gone, complete=False)
    return Placement(in_hold, at_orig, gone, complete=True)


class NeedsRecovery(Exception):
    """A rename failed and so did undoing it: files are half-moved and the batch stays
    `moving`. The batch is left for `recover_interrupted`, which the next confirm, Put
    them back or empty runs first."""


def _move_all(pairs: list[tuple[Path, Path]]) -> bool:
    """Rename each (src, dst), all or nothing. False if one failed and all were undone.

    Raises the undo's OSError if undoing fails too.
    """
    done: list[tuple[Path, Path]] = []
    try:
        for src, dst in pairs:
            move_no_clobber(src, dst)
            done.append((src, dst))
    except OSError:
        for src, dst in reversed(done):
            move_no_clobber(dst, src)
        return False
    return True


def _recover_batch(
    catalog: Catalog, root: Path, others: Others, batch_id: int, folder: str
) -> list[int]:
    conn = catalog.conn
    by_photo = in_play(conn, batch_id)
    held_here = {
        int(r[0])
        for r in conn.execute("SELECT id FROM photos WHERE held_batch_id = ?", (batch_id,))
    }
    if not holding_reachable(root, folder):
        # A drive unplugged, a folder renamed: don't conclude anything from absent files.
        return list(by_photo)

    unresolved: list[int] = []
    for pid, files in by_photo.items():
        placed = place_files(root, folder, files, pid in held_here)
        in_hold, at_orig = placed.in_hold, placed.at_orig
        if placed.waits:
            unresolved.append(pid)  # a file in neither place (or an unsafe path): wait
            continue
        if placed.gone:
            continue  # held, nothing of it back at its place: still held; empty finishes it

        held_now = True
        if not in_hold:
            held_now = False
        elif at_orig:
            back = [(h, o) for _, h, o in in_hold if o is not None and not lexists(extended(o))]
            if len(back) == len(in_hold) and _move_all(back):
                held_now = False
            else:
                # Can't put it all back: move the rest forward, if each file is unchanged.
                fwd = [(o, h) for f, o, h in at_orig if check_file(root, f, "present") is None]
                if len(fwd) < len(at_orig) or not _move_all(fwd):
                    unresolved.append(pid)
                    continue

        returned = None
        if not held_now:
            returned = in_place(others, root, pid, files, {f.file_id for f, _, _ in in_hold})
        with catalog.write() as w:
            if returned is None:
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
                release(w, batch_id, pid, returned)

    if unresolved:
        return unresolved
    with catalog.write() as w:
        any_held = w.execute(
            "SELECT 1 FROM photos WHERE held_batch_id = ? LIMIT 1", (batch_id,)
        ).fetchone()
        w.execute(
            "UPDATE batches SET state = ?, finished_at = ? WHERE id = ?",
            ("held" if any_held else "restored", time.time(), batch_id),
        )
    return []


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


@dataclass(frozen=True)
class _CopyFile:
    path: Path | None  # None if the catalog path isn't safe
    size: int
    stored_hash: bytes | None


# Fresh full hashes of one confirm call, keyed by (absolute path, size, mtime_ns): a copy
# that stays for many leaving photos is read once.
_HashCache = dict[tuple[str, int, int], bytes | None]


def _copy_files(conn: sqlite3.Connection, root: Path, photo_id: int) -> list[_CopyFile]:
    """The photo's present image files (no sidecars), as the catalog knows them."""
    return [
        _CopyFile(safe_path(root, str(r[0])), int(r[1]), None if r[2] is None else bytes(r[2]))
        for r in conn.execute(
            "SELECT rel_path, size, full_hash FROM files "
            "WHERE photo_id = ? AND state = 'present' AND role != 'xmp' ORDER BY rel_path",
            (photo_id,),
        )
    ]


def _fresh_hash(path: Path | None, cache: _HashCache) -> bytes | None:
    """The file's full hash read now, or None if it isn't a regular file or can't be read.

    Raises PermissionError when Culler isn't allowed to read it (its own reason).
    """
    if path is None:
        return None
    try:
        st = extended(path).lstat()  # never follows a link
        if not stat.S_ISREG(st.st_mode):
            return None
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key not in cache:
            digest: bytes | None = full_hash(extended(path))
            after = extended(path).lstat()
            if (after.st_size, after.st_mtime_ns) != (st.st_size, st.st_mtime_ns):
                digest = None  # it changed while being read
            cache[key] = digest
        return cache[key]
    except PermissionError:
        raise
    except OSError:
        return None


def _copy_reason(
    conn: sqlite3.Connection,
    root: Path,
    library_id: int,
    photo_id: int,
    batch: set[int],
    cache: _HashCache | None = None,
) -> str | None:
    """S6: a photo with byte-identical copies needs one copy that stays and holds every
    file of it (not just the main one), and that copy is re-hashed now and must match.

    The leaving photo's own hashes come from the catalog when stored: `check_photo` has
    just confirmed each file's size and modified time. Only a file with no stored hash is
    read. The copy that stays is always read again.
    """
    cache = {} if cache is None else cache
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
        mine = _copy_files(conn, root, photo_id)
        if not mine:
            return Reasons.COPY_MISMATCH
        wanted: list[tuple[int, bytes]] = []
        for f in mine:
            try:
                digest = f.stored_hash if f.stored_hash is not None else _fresh_hash(f.path, cache)
            except PermissionError:
                return Reasons.NO_ACCESS
            if digest is None:
                return Reasons.COPY_MISMATCH
            wanted.append((f.size, digest))
        # The first stayer (keeper first, then lowest id) that, by the catalog, has a file
        # of the same size and hash for every file of this photo.
        for stayer in stayers:
            theirs = _copy_files(conn, root, stayer)
            matches: list[list[_CopyFile]] = [
                [t for t in theirs if t.size == size and t.stored_hash == digest]
                for size, digest in wanted
            ]
            if not all(matches):
                continue
            # Re-read the stayer's files now: one of them must still match each file.
            for (_, digest), candidates in zip(wanted, matches, strict=True):
                denied = False
                for t in candidates:
                    try:
                        if _fresh_hash(t.path, cache) == digest:
                            break
                    except PermissionError:
                        denied = True
                else:
                    return Reasons.NO_ACCESS if denied else Reasons.COPY_MISMATCH
            break
        else:
            return Reasons.NOT_ALL_COPIED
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

    Any exception other than PlanError (NeedsRecovery, or the app stopping) means the
    batch needs recovery: it stays `moving` for `recover_interrupted`.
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
        cache: _HashCache = {}
        for pid in sorted(batch):
            reason = _copy_reason(conn, root, library_id, pid, batch, cache)
            if reason is not None:
                reasons[pid] = reason
        to_move = [pid for pid in ids if pid not in reasons]
        files = {pid: photo_files(conn, pid) for pid in to_move}
        if not to_move:
            # Nothing passed the checks: no batch, no folder.
            return MoveResult(None, None, [], [Blocked(pid, reasons[pid]) for pid in ids])

        started = now()
        folder = new_batch_folder(started)
        _make_batch_dir(root, folder)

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
            failure = _move_photo(root, folder, files[pid])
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


def _move_photo(root: Path, folder: str, files: list[PhotoFile]) -> str | None:
    """Move one photo's files, all or nothing. Returns why it didn't move, or None.

    Right before each rename the file is checked again (missing, a link or outside the
    library, changed) and so is its place in the batch folder: time passes between the
    re-checks and here (copies are re-hashed, other photos move). If anything fails, the
    files already moved are renamed back. If renaming one back fails too, this raises:
    the batch stays `moving` for `recover_interrupted`.
    """
    done: list[tuple[Path, Path]] = []
    reason: str | None = None
    try:
        for f in files:
            reason = check_file(root, f, "present")
            dst = held_path(root, folder, f.rel_path)
            if reason is None and dst is None:
                reason = Reasons.LINK
            if reason is not None:
                break
            assert dst is not None
            src = root.joinpath(*f.rel_path.split("/"))
            move_no_clobber(src, dst)
            done.append((src, dst))
    except OSError as exc:
        reason = f"Couldn't move it ({exc.strerror or exc}). Nothing of it was moved."
    if reason is not None:
        for src, dst in reversed(done):
            if safe_path(root, src.relative_to(root).as_posix()) is None:
                # Its folder turned into a link meanwhile: don't follow it out of the library.
                raise NeedsRecovery(f"Couldn't put {src} back safely.")
            move_no_clobber(dst, src)
    return reason
