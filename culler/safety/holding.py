"""The holding area after a move: Put them back, and empty it (SAFETY.md step 3, Undo).

Both act only on a batch's own journal (`batch_files`), never on today's `files` rows: a held
photo may have given up its names there to new files at its old place
(`culler/catalog/names.py`), and those must never be moved or removed. Emptying is the only
code in Culler that destroys photos; it touches nothing but regular files inside
`<library>/.culler-holding/<batch>/`.

Lock order: `MOVE_LOCK` first, then short `catalog.write()` transactions. Disk work
happens outside write transactions.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

import send2trash

from culler.catalog import names
from culler.catalog.db import Catalog
from culler.paths import extended
from culler.safety.checks import (
    Blocked,
    Reasons,
    back_by_hand,
    gone_from_holding,
    held_no_access,
    held_path,
    holding_reachable,
    is_real_dir,
    lexists,
    partly_back,
    regular_in_holding,
    safe_path,
)
from culler.safety.move import (
    MOVE_LOCK,
    NeedsRecovery,
    holding_root,
    move_no_clobber,
    recover_interrupted,
)
from culler.safety.plan import PlanError

UNSETTLED = "Culler couldn't finish an earlier move for it. Nothing of it was changed."
NOT_IN_BATCH = "It isn't in this batch of the holding area."
UNSAFE = "It isn't safely inside the holding area, so Culler won't remove it."
_PLACE_UNSAFE = "its old folder is now a link or outside the library"
_HELD_UNSAFE = "a file in the holding area is missing or isn't a plain file"
_HELD_GONE = "some of its files are no longer in the holding area"
_STILL_THERE = "Couldn't remove it (it's still in the holding area)."
PARTLY_BACK = "Part of it is back where it was, so Culler won't remove the rest."


@dataclass(frozen=True)
class BatchInfo:
    id: int
    folder: str
    created_at: float
    state: str
    photo_count: int
    total_bytes: int


@dataclass(frozen=True)
class PutBackResult:
    restored: list[int]
    not_restored: list[Blocked]


@dataclass(frozen=True)
class EmptyResult:
    emptied: list[int]
    refused: list[Blocked]


@dataclass(frozen=True)
class _Row:
    file_id: int
    rel_path: str
    size: int
    mtime_ns: int
    moved: bool


@dataclass(frozen=True)
class _Batch:
    library_id: int
    root: Path
    folder: str


def _default_trash() -> Callable[[str], None]:
    """Send to Trash: the system Trash or Recycle Bin."""
    fn: Callable[[str], None] = send2trash.send2trash
    return fn


def batches(catalog: Catalog, library_id: int) -> list[BatchInfo]:
    """Batches of this library that still hold photos, newest first.

    `photo_count` and `total_bytes` count only the photos still held, from the journal.
    """
    rows = catalog.conn.execute(
        "SELECT b.id, b.folder, b.created_at, b.state, COUNT(DISTINCT p.id), SUM(f.size) "
        "FROM batches b "
        "JOIN photos p ON p.held_batch_id = b.id "
        "JOIN batch_files f ON f.batch_id = b.id AND f.photo_id = p.id "
        "WHERE b.library_id = ? "
        "GROUP BY b.id ORDER BY b.created_at DESC, b.id DESC",
        (library_id,),
    ).fetchall()
    return [
        BatchInfo(int(r[0]), str(r[1]), float(r[2]), str(r[3]), int(r[4]), int(r[5] or 0))
        for r in rows
    ]


def _batch(catalog: Catalog, batch_id: int) -> _Batch:
    row = catalog.conn.execute(
        "SELECT b.library_id, b.folder, l.root FROM batches b "
        "LEFT JOIN libraries l ON l.id = b.library_id WHERE b.id = ?",
        (batch_id,),
    ).fetchone()
    if row is None:
        raise PlanError("No such batch in the holding area.")
    if row[2] is None:
        raise PlanError("That library isn't in Culler any more.")
    return _Batch(int(row[0]), Path(str(row[2])), str(row[1]))


def _state(catalog: Catalog, batch_id: int) -> str:
    row = catalog.conn.execute("SELECT state FROM batches WHERE id = ?", (batch_id,)).fetchone()
    return str(row[0])


def _recover(catalog: Catalog, batch_id: int, library_id: int) -> set[int]:
    """Run recovery; return the photos of this batch it couldn't settle."""
    unsettled = recover_interrupted(catalog, library_id)
    if not unsettled or _state(catalog, batch_id) != "moving":
        return set()
    mine = {
        int(r[0])
        for r in catalog.conn.execute(
            "SELECT DISTINCT photo_id FROM batch_files WHERE batch_id = ?", (batch_id,)
        )
    }
    return mine & set(unsettled)


def _held_ids(catalog: Catalog, batch_id: int) -> list[int]:
    return [
        int(r[0])
        for r in catalog.conn.execute(
            "SELECT id FROM photos WHERE held_batch_id = ? ORDER BY id", (batch_id,)
        )
    ]


def _rows(catalog: Catalog, batch_id: int, photo_id: int) -> list[_Row]:
    return [
        _Row(int(r[0]), str(r[1]), int(r[2]), int(r[3]), bool(r[4]))
        for r in catalog.conn.execute(
            "SELECT file_id, rel_path, size, mtime_ns, moved FROM batch_files "
            "WHERE batch_id = ? AND photo_id = ? ORDER BY rel_path",
            (batch_id, photo_id),
        )
    ]


# --- Put them back -------------------------------------------------------------------


def put_back(
    catalog: Catalog, batch_id: int, photo_ids: Iterable[int] | None = None
) -> PutBackResult:
    """Put the photos of a batch back at their exact original paths (S11).

    `photo_ids=None` means every photo the batch still holds. Per photo, all or nothing:
    if anything sits at one of its original paths, or a check or rename fails, the photo
    stays held (any of its files already returned go back) with a reason. Restored photos
    leave the holding area; their flags (Keep, Set aside) and journal rows stay. The batch
    becomes `restored` when it holds no photo.

    A photo whose files were all moved back by hand, unchanged, counts as restored and no
    file is touched (R23). If new files had taken a photo's names in the catalog, it gets
    them back (R22).

    Any exception other than PlanError means the batch needs recovery: it is left
    `moving` for `recover_interrupted`, which the next confirm, put back or empty runs.
    """
    with MOVE_LOCK:
        info = _batch(catalog, batch_id)
        unsettled = _recover(catalog, batch_id, info.library_id)
        held = [pid for pid in _held_ids(catalog, batch_id) if pid not in unsettled]
        asked = list(dict.fromkeys(int(p) for p in photo_ids)) if photo_ids is not None else None
        held_set = set(held)
        wanted = held if asked is None else [p for p in asked if p in held_set]

        reasons: dict[int, str] = {}
        if asked is None:
            reasons.update({pid: UNSETTLED for pid in unsettled})
        else:
            for pid in asked:
                if pid in unsettled:
                    reasons[pid] = UNSETTLED
                elif pid not in held_set:
                    reasons[pid] = NOT_IN_BATCH

        restored: list[int] = []
        if wanted:
            was = _state(catalog, batch_id)
            # Journal: while files move back the batch is `moving`, so a put back cut
            # short (the app died) is finished by `recover_interrupted`.
            with catalog.write() as w:
                w.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (batch_id,))
            for pid in wanted:
                rows = _rows(catalog, batch_id, pid)
                reason = _put_back_photo(info, rows)
                if reason is not None:
                    reasons[pid] = reason
                    continue
                paths = {r.file_id: r.rel_path for r in rows}
                renamed = names.gave_up(catalog.conn, pid)
                there: set[str] = set()
                if renamed:
                    rivals = names.rival_files(catalog.conn, pid, paths)
                    there = _others_there(info.root, rivals, paths.values())
                with catalog.write() as w:
                    w.execute(
                        "UPDATE photos SET held_batch_id = NULL WHERE id = ? AND held_batch_id = ?",
                        (pid, batch_id),
                    )
                    if renamed:
                        names.take_back(w, pid, paths, there)
                restored.append(pid)
            if was != "moving":
                _settle(catalog, batch_id, "restored")

    order = asked if asked is not None else sorted(held_set | unsettled)
    not_restored = [Blocked(pid, reasons[pid]) for pid in order if pid in reasons]
    return PutBackResult(restored, not_restored)


def _settle(catalog: Catalog, batch_id: int, done: str) -> None:
    """The batch is `held` while it holds a photo, else `done` (restored or emptied)."""
    with catalog.write() as w:
        any_held = w.execute(
            "SELECT 1 FROM photos WHERE held_batch_id = ? LIMIT 1", (batch_id,)
        ).fetchone()
        w.execute(
            "UPDATE batches SET state = ?, finished_at = ? WHERE id = ?",
            ("held" if any_held else done, time.time(), batch_id),
        )


def _others_there(root: Path, rel_paths: Iterable[str], mine: Iterable[str]) -> set[str]:
    """Which of these files are on the disk. One of `mine` (the files just put back) that
    answers to another spelling of its name isn't one of them. If Culler can't look, it is."""

    def look(rel_path: str) -> os.stat_result | None:
        path = safe_path(root, rel_path)
        if path is None:
            raise OSError(f"Not a safe path: {rel_path}")
        try:
            return extended(path).lstat()
        except (FileNotFoundError, NotADirectoryError):
            return None

    own: list[os.stat_result] = []
    for rel in mine:
        try:
            st = look(rel)
        except OSError:
            continue
        if st is not None:
            own.append(st)
    there: set[str] = set()
    for rel in rel_paths:
        try:
            st = look(rel)
        except OSError:
            there.add(rel)
            continue
        if st is not None and not any(
            os.path.samestat(st, o) and (st.st_size, st.st_mtime_ns) == (o.st_size, o.st_mtime_ns)
            for o in own
        ):
            there.add(rel)
    return there


def _make_parents(root: Path, rel_path: str) -> bool:
    """Create the missing folders of `rel_path` under root, one by one, none a link."""
    current = root
    for part in rel_path.split("/")[:-1]:
        current = current / part
        p = extended(current)
        if not lexists(p):
            p.mkdir()
        if not is_real_dir(current):
            return False
    return True


def _put_back_photo(info: _Batch, rows: list[_Row]) -> str | None:
    """Move one held photo's files back, all or nothing. Returns why not, or None. If they
    were all moved back by hand already, unchanged, there is nothing to do.

    Raises NeedsRecovery if a rename fails and returning the files already moved back
    fails too.
    """
    root, folder = info.root, info.folder
    if not rows or not all(r.moved for r in rows):
        return f"Couldn't put it back ({_HELD_UNSAFE})."
    # Every original place must be free before anything moves.
    for r in rows:
        dst = safe_path(root, r.rel_path)
        if dst is None:
            return f"Couldn't put it back ({_PLACE_UNSAFE})."
        if lexists(extended(dst)):
            if all(back_by_hand(root, folder, f.rel_path, f.size, f.mtime_ns) for f in rows):
                return None
            name = r.rel_path.rsplit("/", 1)[-1]
            return f"Something named {name} is already where it was."
    if any(gone_from_holding(root, folder, r.rel_path) for r in rows):
        return f"Couldn't put it back ({_HELD_GONE})."  # it can still be emptied
    for r in rows:
        if regular_in_holding(root, folder, r.rel_path) is None:
            if held_no_access(root, folder, r.rel_path):
                return Reasons.NO_ACCESS
            return f"Couldn't put it back ({_HELD_UNSAFE})."

    done: list[tuple[str, Path, Path]] = []
    reason: str | None = None
    try:
        for r in rows:
            # Checked again right before each rename: time passes between files.
            src = regular_in_holding(root, folder, r.rel_path)
            if src is None:
                reason = f"Couldn't put it back ({_HELD_UNSAFE})."
                break
            if safe_path(root, r.rel_path) is None or not _make_parents(root, r.rel_path):
                reason = f"Couldn't put it back ({_PLACE_UNSAFE})."
                break
            dst = safe_path(root, r.rel_path)
            if dst is None:
                reason = f"Couldn't put it back ({_PLACE_UNSAFE})."
                break
            move_no_clobber(src, dst)
            done.append((r.rel_path, src, dst))
    except FileExistsError as exc:
        name = Path(str(exc.filename)).name if exc.filename else ""
        reason = f"Something named {name} is already where it was."
    except OSError as exc:
        reason = f"Couldn't put it back ({exc.strerror or exc})."
    if reason is not None:
        try:
            for rel, src, dst in reversed(done):
                if held_path(root, folder, rel) is None or safe_path(root, rel) is None:
                    # A folder turned into a link meanwhile: don't follow it.
                    raise NeedsRecovery(f"Couldn't return {dst} to the holding area safely.")
                move_no_clobber(dst, src)
        except OSError as exc:
            raise NeedsRecovery(f"Couldn't return a file to the holding area: {exc}") from exc
    return reason


# --- Empty ---------------------------------------------------------------------------


def empty_batch(
    catalog: Catalog,
    batch_id: int,
    typed: str,
    *,
    permanent: bool = False,
    trash: Callable[[str], None] | None = None,
) -> EmptyResult:
    """Empty a batch of the holding area after the user typed `empty` (S10).

    Default: Send to Trash (`send2trash`, or `trash` if given). `permanent=True` deletes
    instead and ignores `trash`. Only files of photos this batch still holds, each a
    regular file safely inside `<root>/.culler-holding/<batch>/`; a photo with any file
    that isn't is refused and none of its files are touched. Emptied photos become
    missing and leave the holding area. If removing one file of a photo fails, the files
    already removed stay removed (that can't be undone) and the photo stays held with the
    rest. The batch becomes `emptied` when it holds no photo; its now-empty folders are
    then removed (never a tree delete).

    Any exception other than PlanError means the batch needs recovery.
    """
    if typed != "empty":
        raise PlanError('Type "empty" to confirm.')
    remove: Callable[[str], None] = _unlink
    if not permanent:
        remove = trash if trash is not None else _default_trash()
    with MOVE_LOCK:
        info = _batch(catalog, batch_id)
        unsettled = _recover(catalog, batch_id, info.library_id)
        reasons: dict[int, str] = {pid: UNSETTLED for pid in unsettled}
        held = [pid for pid in _held_ids(catalog, batch_id) if pid not in unsettled]
        emptied: list[int] = []
        for pid in held:
            rows = _rows(catalog, batch_id, pid)
            reason, gone = _empty_photo(info, rows, remove)
            gone_ids = [(r.file_id,) for r in rows if r.file_id in gone]
            with catalog.write() as w:
                w.executemany("UPDATE files SET state = 'missing' WHERE id = ?", gone_ids)
                if reason is None:
                    w.execute(
                        "UPDATE photos SET status = 'missing', held_batch_id = NULL "
                        "WHERE id = ? AND held_batch_id = ?",
                        (pid, batch_id),
                    )
                else:
                    # A held photo keeps every journal row in holding (P6): forget the
                    # files that are gone for good.
                    w.executemany(
                        "DELETE FROM batch_files WHERE batch_id = ? AND file_id = ?",
                        [(batch_id, fid) for (fid,) in gone_ids],
                    )
            if reason is None:
                emptied.append(pid)
            else:
                reasons[pid] = reason
        if _state(catalog, batch_id) == "held":
            _settle(catalog, batch_id, "emptied")
            if _state(catalog, batch_id) == "emptied":
                _remove_empty_folders(info.root, info.folder)
    refused = [Blocked(pid, reasons[pid]) for pid in sorted(reasons)]
    return EmptyResult(emptied, refused)


def _unlink(path: str) -> None:
    extended(Path(path)).unlink()


def _empty_photo(
    info: _Batch, rows: list[_Row], remove: Callable[[str], None]
) -> tuple[str | None, set[int]]:
    """Remove one held photo's files. Returns (why not, or None; file ids now gone).

    A file already gone from the batch folder (an empty cut short, or deleted by hand)
    counts as gone without removing anything, so an interrupted empty can finish. But if
    anything sits at such a file's original place (part of the photo was moved back by
    hand), the photo is refused and none of its files are touched.
    """
    root, folder = info.root, info.folder
    if not rows or not all(r.moved for r in rows):
        return UNSAFE, set()
    already = {r.file_id for r in rows if gone_from_holding(root, folder, r.rel_path)}
    # Gone from holding: emptied earlier, deleted, or moved back by hand. If an old place
    # is taken (or unsafe to look at), the photo lives on there: keep the rest.
    if partly_back(root, [r.rel_path for r in rows if r.file_id in already]):
        return PARTLY_BACK, set()
    for r in rows:
        if r.file_id not in already and regular_in_holding(root, folder, r.rel_path) is None:
            return (
                Reasons.NO_ACCESS if held_no_access(root, folder, r.rel_path) else UNSAFE
            ), set()
    gone = set(already)
    for r in rows:
        if r.file_id in already:
            continue
        path = regular_in_holding(root, folder, r.rel_path)  # again, right before
        if path is None:
            return UNSAFE, gone
        try:
            remove(str(path))
        except Exception as exc:  # send2trash raises its own errors too
            if not lexists(extended(path)):
                gone.add(r.file_id)
            words = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
            return f"Couldn't remove it ({words or type(exc).__name__}).", gone
        if lexists(extended(path)):  # P10: only a file that is really gone counts
            return _STILL_THERE, gone
        gone.add(r.file_id)
    return None, gone


def _remove_empty_folders(root: Path, folder: str) -> None:
    """Remove the now-empty folders of an emptied batch, deepest first, then the batch
    folder itself. Only `rmdir`, only real folders inside the holding area."""
    if not holding_reachable(root, folder):
        return
    batch_dir = holding_root(root) / folder
    try:
        real_batch = batch_dir.resolve()
    except (OSError, RuntimeError):
        return
    dirs: list[Path] = []
    for current, subdirs, _ in batch_dir.walk(top_down=True, follow_symlinks=False):
        dirs.append(current)
        subdirs[:] = [d for d in subdirs if is_real_dir(current / d)]
    for d in reversed(dirs):
        try:
            if not is_real_dir(d) or not d.resolve().is_relative_to(real_batch):
                continue
            extended(d).rmdir()
        except OSError:
            continue
