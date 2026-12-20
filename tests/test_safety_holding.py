"""SAFETY.md step 3 and Undo: Put them back, and empty the holding area.

Every test builds its library under tmp_path and never calls the real send2trash: emptying
gets a fake `trash` that moves files into a folder under tmp_path.
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import send2trash

from culler.analyze.runner import analyze_library
from culler.catalog import browse
from culler.catalog.marks import KEEP, NONE, SET_ASIDE, set_flag
from culler.group.stacks import group_library
from culler.paths import extended
from culler.safety import holding, move
from culler.safety.checks import Blocked, Reasons
from culler.safety.holding import (
    BatchInfo,
    EmptyResult,
    PutBackResult,
    batches,
    empty_batch,
    put_back,
)
from culler.safety.move import (
    NeedsRecovery,
    confirm_and_move,
    holding_root,
    recover_interrupted,
)
from culler.safety.plan import PlanError, make_plan
from culler.safety.returned import pair
from culler.scan.scanner import scan_library
from tests import held_library
from tests import test_safety_plan as tsp
from tests.fixtures import assert_in_temp
from tests.held_library import HeldLibrary, nothing_new
from tests.test_pairing import rate, ratings
from tests.test_safety_move import (
    SPACES,
    _interrupted,
    batch_state,
    confirm,
    file_snapshot,
    files_of,
    held_in,
    in_holding,
    journal,
    patch_rename,
    planned,
    symlink_or_skip,
    three,
)
from tests.test_safety_plan import Lib, sidecar_photo
from tests.test_scan import RAW_JPEG_XMP, taken

prepared = tsp.prepared
lib = tsp.lib
small = held_library.small

REAL_TRASH = send2trash.send2trash  # taken before conftest.py blocks it; never called here

UNSAFE = "It isn't safely inside the Holding area, so Culler won't remove it."
UNSETTLED = "Culler couldn't finish an earlier move for it. Nothing of it was changed."
PARTLY_BACK = "Part of it is back where it was, so Culler won't remove the rest."


class FakeTrash:
    """Stands in for send2trash: moves each file into `bin`, or raises `fail(path)`."""

    def __init__(self, bin: Path, fail: Callable[[Path], BaseException | None] | None = None):
        assert_in_temp(bin)
        bin.mkdir(parents=True, exist_ok=True)
        self.bin = bin
        self.fail = fail
        self.paths: list[Path] = []

    def __call__(self, path: str) -> None:
        assert isinstance(path, str)
        p = Path(path)
        assert_in_temp(p)
        self.paths.append(p)
        exc = self.fail(p) if self.fail is not None else None
        if exc is not None:
            raise exc
        p.rename(self.bin / f"{len(self.paths)}-{p.name}")


def never_trash(path: str) -> None:
    raise AssertionError(f"trash called for {path}")


@dataclass(frozen=True)
class Held:
    """A MoveResult whose batch exists (something moved)."""

    batch_id: int
    folder: str
    moved: list[int]
    skipped: list[Blocked]


def moved(lib: Lib, ids: list[int]) -> Held:
    result = confirm(lib, planned(lib, ids))
    assert sorted(result.moved) == sorted(ids)
    assert result.batch_id is not None and result.folder is not None
    return Held(result.batch_id, result.folder, result.moved, result.skipped)


def batch_dir(lib: Lib, folder: str) -> Path:
    return holding_root(lib.root) / folder


def photo_status(lib: Lib, pid: int) -> str:
    row = lib.cat.conn.execute("SELECT status FROM photos WHERE id = ?", (pid,)).fetchone()
    return str(row[0])


def file_states(lib: Lib, rels: list[str]) -> dict[str, str]:
    return {
        r: str(
            lib.cat.conn.execute(
                "SELECT state FROM files WHERE library_id = ? AND rel_path = ?", (lib.lib, r)
            ).fetchone()[0]
        )
        for r in rels
    }


def flag_of(lib: Lib, pid: int) -> int:
    return int(lib.cat.conn.execute("SELECT flag FROM photos WHERE id = ?", (pid,)).fetchone()[0])


def do_put_back(lib: Lib, batch_id: int, ids: list[int] | None = None) -> PutBackResult:
    assert_in_temp(lib.root)
    return put_back(lib.cat, batch_id, ids)


def do_empty(
    lib: Lib, batch_id: int, trash: Callable[[str], None], *, permanent: bool = False
) -> EmptyResult:
    assert_in_temp(lib.root)
    return empty_batch(lib.cat, batch_id, "empty", permanent=permanent, trash=trash)


# --- Put them back -------------------------------------------------------------------


def test_put_back_restores_exact_paths_and_bytes(lib: Lib) -> None:
    ids = three(lib)
    set_flag(lib.cat, ids, SET_ASIDE)
    rels = {pid: files_of(lib, pid) for pid in ids}
    stats = {r: lib.path(r).stat() for rs in rels.values() for r in rs}
    data = {r: lib.path(r).read_bytes() for rs in rels.values() for r in rs}
    result = moved(lib, ids)
    set_flag(lib.cat, [ids[1]], KEEP)  # marked Keep while in the holding area
    before_finish = lib.cat.conn.execute(
        "SELECT finished_at FROM batches WHERE id = ?", (result.batch_id,)
    ).fetchone()[0]
    rows_before = journal(lib, result.batch_id)

    out = do_put_back(lib, result.batch_id)

    assert sorted(out.restored) == sorted(ids) and out.not_restored == []
    for r, content in data.items():
        assert lib.path(r).read_bytes() == content
        st = lib.path(r).stat()
        assert (st.st_ino, st.st_mtime_ns) == (stats[r].st_ino, stats[r].st_mtime_ns)
        assert not in_holding(lib, result.folder, r).exists()
    assert all(held_in(lib, pid) is None for pid in ids)
    assert [flag_of(lib, pid) for pid in ids] == [SET_ASIDE, KEEP, SET_ASIDE]
    assert batch_state(lib, result.batch_id) == "restored"
    after_finish = lib.cat.conn.execute(
        "SELECT finished_at FROM batches WHERE id = ?", (result.batch_id,)
    ).fetchone()[0]
    assert after_finish >= before_finish
    assert journal(lib, result.batch_id) == rows_before  # history stays
    assert set(file_states(lib, list(data)).values()) == {"present"}
    assert batches(lib.cat, lib.lib) == []


def test_put_back_skips_photo_whose_name_reappeared(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = three(lib)
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, ids)
    side_rels = files_of(lib, side)
    taken = side_rels[1]
    lib.path(taken).write_bytes(b"a new file with the same name")
    renamed: list[Path] = []
    patch_rename(monkeypatch, lambda src: renamed.append(src))

    out = do_put_back(lib, result.batch_id)
    monkeypatch.undo()

    name = taken.rsplit("/", 1)[-1]
    assert out.not_restored == [Blocked(side, f"Something named {name} is already where it was.")]
    assert sorted(out.restored) == sorted(p for p in ids if p != side)
    assert held_in(lib, side) == result.batch_id
    for r in side_rels:  # none of it came back: all or nothing
        assert in_holding(lib, result.folder, r).is_file()
    assert not lib.path(side_rels[0]).exists() and not lib.path(side_rels[2]).exists()
    assert lib.path(taken).read_bytes() == b"a new file with the same name"
    assert not {in_holding(lib, result.folder, r) for r in side_rels} & set(renamed)  # not even
    assert batch_state(lib, result.batch_id) == "held"


def test_put_back_is_all_or_nothing_per_photo(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = three(lib)
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, ids)
    side_rels = files_of(lib, side)
    stuck = in_holding(lib, result.folder, side_rels[1])
    patch_rename(
        monkeypatch,
        lambda src: (
            PermissionError(errno.EACCES, os.strerror(errno.EACCES)) if src == stuck else None
        ),
    )

    out = do_put_back(lib, result.batch_id)
    monkeypatch.undo()

    assert [b.photo_id for b in out.not_restored] == [side]
    reason = out.not_restored[0].reason
    assert reason.startswith("Couldn't put it back (") and reason.endswith(").")
    assert sorted(out.restored) == sorted(p for p in ids if p != side)
    for r in side_rels:  # the first file went back into holding
        assert in_holding(lib, result.folder, r).is_file() and not lib.path(r).exists()
    assert held_in(lib, side) == result.batch_id
    assert batch_state(lib, result.batch_id) == "held"


def test_put_back_undo_that_fails_needs_recovery(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    first_back, stuck = lib.path(rels[0]), in_holding(lib, result.folder, rels[1])
    eacces = PermissionError(errno.EACCES, os.strerror(errno.EACCES))
    patch_rename(monkeypatch, lambda src: eacces if src in (stuck, first_back) else None)

    with pytest.raises(NeedsRecovery):
        do_put_back(lib, result.batch_id)
    monkeypatch.undo()

    assert batch_state(lib, result.batch_id) == "moving"
    assert recover_interrupted(lib.cat, lib.lib) == []
    # Recovery finishes the put back: every file back at its place, nothing lost.
    assert all(lib.path(r).is_file() for r in rels)
    assert held_in(lib, side) is None
    assert batch_state(lib, result.batch_id) == "restored"


def test_put_back_recreates_missing_folder(lib: Lib) -> None:
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    folder = lib.path(SPACES).parent
    assert_in_temp(folder)
    folder.rmdir()  # the user tidied up the emptied folder

    out = do_put_back(lib, result.batch_id)

    assert out.restored == [pid] and out.not_restored == []
    assert lib.path(SPACES).is_file() and not folder.is_symlink()


def test_put_back_only_the_photos_asked_for(lib: Lib) -> None:
    ids = three(lib)
    result = moved(lib, ids)
    other = lib.photo_of(lib.m.bursts[0].frames[0])

    out = do_put_back(lib, result.batch_id, [ids[0], other])

    assert out.restored == [ids[0]]
    assert out.not_restored == [Blocked(other, "It isn't in this batch of the Holding area.")]
    assert held_in(lib, ids[1]) == held_in(lib, ids[2]) == result.batch_id
    assert batch_state(lib, result.batch_id) == "held"
    assert [b.photo_count for b in batches(lib.cat, lib.lib)] == [2]


def test_put_back_refuses_a_folder_turned_link(lib: Lib, tmp_path: Path) -> None:
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    away = tmp_path / "away"
    folder = lib.path(SPACES).parent
    assert_in_temp(folder)
    folder.rename(away)
    symlink_or_skip(folder, away, is_dir=True)
    before = sorted(p.name for p in away.iterdir())

    out = do_put_back(lib, result.batch_id)

    assert out.restored == [] and [b.photo_id for b in out.not_restored] == [pid]
    assert out.not_restored[0].reason.startswith("Couldn't put it back (")
    assert sorted(p.name for p in away.iterdir()) == before
    assert in_holding(lib, result.folder, SPACES).is_file()
    assert held_in(lib, pid) == result.batch_id


def test_put_back_never_follows_a_folder_turned_link_mid_photo(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """After its first file is back, the photo's folder becomes a link to outside and the
    next rename fails: the first file isn't pulled back through the link."""
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    away = tmp_path / "away"
    second = in_holding(lib, result.folder, rels[1])

    def swap_and_fail(src: Path) -> BaseException | None:
        if src == second:
            folder = lib.path("sidecars")
            assert_in_temp(folder)
            folder.rename(away)
            symlink_or_skip(folder, away, is_dir=True)
            return OSError(errno.EXDEV, os.strerror(errno.EXDEV))
        return None

    patch_rename(monkeypatch, swap_and_fail)
    with pytest.raises(NeedsRecovery):
        do_put_back(lib, result.batch_id)
    monkeypatch.undo()

    name = rels[0].rsplit("/", 1)[-1]
    assert (away / name).is_file()  # where it was put back, before the swap
    assert not (away / rels[1].rsplit("/", 1)[-1]).exists()
    for r in rels[1:]:
        assert in_holding(lib, result.folder, r).is_file()
    assert batch_state(lib, result.batch_id) == "moving"
    assert recover_interrupted(lib.cat, lib.lib) == [side]  # its folder is a link: wait


def test_put_back_refuses_a_link_in_holding(lib: Lib, tmp_path: Path) -> None:
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    held = in_holding(lib, result.folder, SPACES)
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"not a photo of this library")
    held.unlink()
    symlink_or_skip(held, outside)

    out = do_put_back(lib, result.batch_id)

    assert out.restored == [] and [b.photo_id for b in out.not_restored] == [pid]
    assert not lib.path(SPACES).exists() and not lib.path(SPACES).is_symlink()
    assert held.is_symlink() and outside.read_bytes() == b"not a photo of this library"


def test_put_back_leaves_unsettled_photo_untouched(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch, first, second, rels = _interrupted(lib, monkeypatch)
    folder = str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )
    lib.path(rels[1]).unlink()  # neither in holding nor at its place: recovery waits
    before = journal(lib, batch)

    out = do_put_back(lib, batch)

    assert out.restored == [first]
    assert out.not_restored == [Blocked(second, UNSETTLED)]
    assert in_holding(lib, folder, rels[0]).is_file() and not lib.path(rels[0]).exists()
    assert lib.path(rels[2]).is_file()
    assert {r: v for r, v in journal(lib, batch).items() if v[0] == second} == {
        r: v for r, v in before.items() if v[0] == second
    }
    assert batch_state(lib, batch) == "moving"  # still waiting for recovery


def test_put_back_never_moves_a_file_paired_to_a_held_photo(lib: Lib) -> None:
    """A new file at the photo's old place that would pair with it (same stem) is a photo of
    its own after a rescan.

    Put them back acts on the batch's own files only: the newcomer stays as it is.
    """
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    newcomer = lib.path("sidecars/IMG_0010.jpeg")
    newcomer.write_bytes(b"a newcomer")
    scan_library(lib.cat, lib.lib)
    assert lib.photo_of("sidecars/IMG_0010.jpeg") != side  # not linked to the held photo

    out = do_put_back(lib, result.batch_id)

    assert out.restored == [side]
    assert all(lib.path(r).is_file() for r in rels)
    assert newcomer.read_bytes() == b"a newcomer"


def _is_sorted(lib: Lib) -> bool:
    row = lib.cat.conn.execute("SELECT sorted FROM libraries WHERE id = ?", (lib.lib,)).fetchone()
    return bool(row[0])


@pytest.mark.parametrize("updated", [False, True])
def test_put_back_after_an_update_makes_the_groups_outdated(lib: Lib, updated: bool) -> None:
    """The groups made meanwhile don't have the photo. Those made before still do."""
    pid = lib.photo_of(lib.m.bursts[0].frames[0])
    assert _is_sorted(lib)
    held = moved(lib, [pid])
    assert _is_sorted(lib)  # it just isn't shown
    if updated:
        scan_library(lib.cat, lib.lib)
        group_library(lib.cat, lib.lib)
        assert _is_sorted(lib)
    assert do_put_back(lib, held.batch_id).restored == [pid]
    assert _is_sorted(lib) is not updated


def test_put_back_beside_a_new_file_makes_the_groups_outdated(small: HeldLibrary) -> None:
    """The two become one photo."""
    small.write("IMG.CR3", "other.jpg")
    small.scan()
    batch = small.hold(small.photo("IMG.CR3"))
    small.write("IMG.jpg")
    small.scan()
    with small.cat.write() as conn:
        conn.execute("UPDATE libraries SET sorted = 1")
        conn.execute("UPDATE batches SET created_at = created_at + 1000")  # as if held just now
    put_back(small.cat, batch)
    assert small.photo("IMG.jpg") == small.photo("IMG.CR3")
    assert small.cat.conn.execute("SELECT sorted FROM libraries").fetchone()[0] == 0


def test_round_trip_rescan_and_regroup(lib: Lib) -> None:
    burst = next(b for b in lib.m.bursts if len(b.frames) >= 3)
    pick = lib.photo_of(burst.pick)
    frames = [lib.photo_of(f) for f in burst.frames if f != burst.pick]
    set_flag(lib.cat, frames, SET_ASIDE)
    stack = lib.cat.conn.execute(
        "SELECT stack_id FROM stack_members WHERE photo_id = ?", (pick,)
    ).fetchone()[0]
    members = {
        int(r[0])
        for r in lib.cat.conn.execute(
            "SELECT photo_id FROM stack_members WHERE stack_id = ?", (stack,)
        )
    }
    assert set(frames) <= members
    result = moved(lib, frames)

    def in_stacks() -> set[int]:
        return {int(r[0]) for r in lib.cat.conn.execute("SELECT photo_id FROM stack_members")}

    scan_library(lib.cat, lib.lib)
    group_library(lib.cat, lib.lib)
    assert not set(frames) & in_stacks()
    assert {photo_status(lib, p) for p in frames} == {"present"}
    assert all(held_in(lib, p) == result.batch_id for p in frames)

    out = do_put_back(lib, result.batch_id)
    assert sorted(out.restored) == sorted(frames)
    scan_library(lib.cat, lib.lib)
    group_library(lib.cat, lib.lib)

    assert set(frames) <= in_stacks()
    assert {photo_status(lib, p) for p in frames} == {"present"}
    assert {flag_of(lib, p) for p in frames} == {SET_ASIDE}
    pick_stack = lib.cat.conn.execute(
        "SELECT stack_id FROM stack_members WHERE photo_id = ?", (pick,)
    ).fetchone()[0]
    again = {
        int(r[0])
        for r in lib.cat.conn.execute(
            "SELECT photo_id FROM stack_members WHERE stack_id = ?", (pick_stack,)
        )
    }
    assert set(frames) | {pick} <= again


# --- Empty ---------------------------------------------------------------------------


def test_empty_requires_typing_empty(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> None:
    ids = three(lib)
    result = moved(lib, ids)
    before = file_snapshot(lib.root, set())
    in_hold = sorted(p for p in batch_dir(lib, result.folder).rglob("*") if p.is_file())

    def no_recovery(*_: object) -> list[int]:
        raise AssertionError("recovery ran before the confirmation was checked")

    monkeypatch.setattr(holding, "recover_interrupted", no_recovery)
    for typed in ("", "Empty", "EMPTY", "empty ", " empty", "3", "yes"):
        with pytest.raises(PlanError) as e:
            empty_batch(lib.cat, result.batch_id, typed, trash=never_trash)
        assert str(e.value) == 'Type "empty" to confirm.'
        with pytest.raises(PlanError):
            empty_batch(lib.cat, result.batch_id, typed, permanent=True, trash=never_trash)
    assert file_snapshot(lib.root, set()) == before
    assert sorted(p for p in batch_dir(lib, result.folder).rglob("*") if p.is_file()) == in_hold
    assert all(held_in(lib, pid) == result.batch_id for pid in ids)
    assert batch_state(lib, result.batch_id) == "held"


def test_empty_sends_to_trash_by_default(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ids = three(lib)
    rels = [r for pid in ids for r in files_of(lib, pid)]
    result = moved(lib, ids)
    fake = FakeTrash(tmp_path / "Trash")
    monkeypatch.setattr(holding, "_default_trash", lambda: fake)
    folder = batch_dir(lib, result.folder)
    real_folder = folder.resolve()

    assert_in_temp(lib.root)
    out = empty_batch(lib.cat, result.batch_id, "empty")

    assert sorted(out.emptied) == sorted(ids) and out.refused == []
    assert sorted(fake.paths) == sorted(in_holding(lib, result.folder, r) for r in rels)
    for p in fake.paths:
        assert p.resolve().is_relative_to(real_folder) and p.resolve() != real_folder
    assert {photo_status(lib, pid) for pid in ids} == {"missing"}
    assert set(file_states(lib, rels).values()) == {"missing"}
    assert all(held_in(lib, pid) is None for pid in ids)
    assert batch_state(lib, result.batch_id) == "emptied"
    assert not folder.exists()  # its now-empty folders are gone
    assert holding_root(lib.root).is_dir()
    assert batches(lib.cat, lib.lib) == []


def test_empty_permanent_unlinks(lib: Lib) -> None:
    ids = three(lib)
    rels = [r for pid in ids for r in files_of(lib, pid)]
    result = moved(lib, ids)
    before = file_snapshot(lib.root, set())

    out = do_empty(lib, result.batch_id, never_trash, permanent=True)

    assert sorted(out.emptied) == sorted(ids) and out.refused == []
    assert not batch_dir(lib, result.folder).exists()
    assert all(not lib.path(r).exists() for r in rels)
    assert file_snapshot(lib.root, set()) == before  # nothing outside holding changed
    assert {photo_status(lib, pid) for pid in ids} == {"missing"}
    assert set(file_states(lib, rels).values()) == {"missing"}
    assert batch_state(lib, result.batch_id) == "emptied"


def test_empty_refuses_paths_outside_holding(lib: Lib, tmp_path: Path) -> None:
    ids = three(lib)
    result = moved(lib, ids)
    linked, tampered, fine = ids  # the link is the last file of a 3-file photo
    # 1. A journal row that points out of the batch folder: `<root>/x.jpg`.
    target = lib.path("x.jpg")
    target.write_bytes(b"outside the holding area")
    with lib.cat.write() as conn:
        conn.execute(
            "UPDATE batch_files SET rel_path = '../../x.jpg' WHERE batch_id = ? AND file_id = "
            "(SELECT MIN(file_id) FROM batch_files WHERE batch_id = ? AND photo_id = ?)",
            (result.batch_id, result.batch_id, tampered),
        )
    # 2. A file in holding replaced by a link to a file outside the library.
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"not in the library")
    link = in_holding(lib, result.folder, files_of(lib, linked)[-1])
    link.unlink()
    symlink_or_skip(link, outside)
    trashed = FakeTrash(tmp_path / "Trash")

    out = do_empty(lib, result.batch_id, trashed)

    assert out.emptied == [fine]
    assert sorted(out.refused, key=lambda b: b.photo_id) == sorted(
        [Blocked(tampered, UNSAFE), Blocked(linked, UNSAFE)], key=lambda b: b.photo_id
    )
    assert target.read_bytes() == b"outside the holding area"
    assert outside.read_bytes() == b"not in the library" and link.is_symlink()
    # Refused photos: none of their files touched, still held.
    for pid in (tampered, linked):
        assert held_in(lib, pid) == result.batch_id
        assert photo_status(lib, pid) == "present"
        for r in files_of(lib, pid):
            assert all(p != in_holding(lib, result.folder, r) for p in trashed.paths)
    for r in files_of(lib, tampered):
        assert in_holding(lib, result.folder, r).is_file()
    assert batch_state(lib, result.batch_id) == "held"


def test_empty_refuses_a_journal_path_out_of_the_batch_without_links(
    lib: Lib, tmp_path: Path
) -> None:
    """A rel_path into another batch's folder is refused too: only this batch's folder."""
    first = moved(lib, [lib.photo_of(SPACES)])
    second_pid = lib.photo_of(lib.m.unicode_nfc[0])
    second = moved(lib, [second_pid])
    with lib.cat.write() as conn:
        conn.execute(
            "UPDATE batch_files SET rel_path = ? WHERE batch_id = ?",
            (f"../{first.folder}/{SPACES}", second.batch_id),
        )
    out = do_empty(lib, second.batch_id, never_trash)
    assert out.emptied == [] and out.refused == [Blocked(second_pid, UNSAFE)]
    assert in_holding(lib, first.folder, SPACES).is_file()


def test_empty_refuses_a_folder_in_holding_turned_link(lib: Lib, tmp_path: Path) -> None:
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    sub = in_holding(lib, result.folder, "paths")
    away = tmp_path / "away"
    sub.rename(away)
    symlink_or_skip(sub, away, is_dir=True)
    before = sorted(p.relative_to(away).as_posix() for p in away.rglob("*"))

    out = do_empty(lib, result.batch_id, never_trash, permanent=True)

    assert out.emptied == [] and out.refused == [Blocked(pid, UNSAFE)]
    assert sorted(p.relative_to(away).as_posix() for p in away.rglob("*")) == before
    assert sub.is_symlink() and held_in(lib, pid) == result.batch_id


def test_empty_refuses_when_the_holding_folder_is_a_link(lib: Lib, tmp_path: Path) -> None:
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    hold = holding_root(lib.root)
    away = tmp_path / "away"
    hold.rename(away)
    symlink_or_skip(hold, away, is_dir=True)

    out = do_empty(lib, result.batch_id, never_trash, permanent=True)

    assert out.emptied == [] and out.refused == [Blocked(pid, UNSAFE)]
    assert (away / result.folder).joinpath(*SPACES.split("/")).is_file()


def test_empty_refuses_an_odd_file(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    odd = in_holding(lib, result.folder, rels[-1])  # the last of three
    odd.unlink()
    odd.mkdir()  # a folder where a file should be

    out = do_empty(lib, result.batch_id, never_trash, permanent=True)

    assert out.emptied == [] and out.refused == [Blocked(side, UNSAFE)]
    assert odd.is_dir()
    for r in rels[:-1]:
        assert in_holding(lib, result.folder, r).is_file()


def test_empty_leaves_unsettled_photo_untouched(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    batch, first, second, rels = _interrupted(lib, monkeypatch)
    folder = str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )
    lib.path(rels[1]).unlink()
    fake = FakeTrash(tmp_path / "Trash")

    out = do_empty(lib, batch, fake)

    assert out.emptied == [first]
    assert out.refused == [Blocked(second, UNSETTLED)]
    assert in_holding(lib, folder, rels[0]).is_file()
    assert all(p != in_holding(lib, folder, r) for p in fake.paths for r in rels)
    assert lib.path(rels[2]).is_file()
    assert batch_state(lib, batch) == "moving"
    assert batch_dir(lib, folder).is_dir()


def test_empty_never_touches_a_file_that_reappeared(lib: Lib, tmp_path: Path) -> None:
    """A same-named file comes back at the old place, and a rescan makes it a photo of its own.
    Emptying acts only on the batch's files inside the holding area."""
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    back = lib.path(rels[1])
    back.write_bytes(b"the same name again")
    scan_library(lib.cat, lib.lib)
    assert lib.photo_of(rels[1]) != side
    fake = FakeTrash(tmp_path / "Trash")

    out = do_empty(lib, result.batch_id, fake)

    assert out.emptied == [side]
    assert sorted(fake.paths) == sorted(in_holding(lib, result.folder, r) for r in rels)
    assert back.read_bytes() == b"the same name again"


def test_empty_trash_failure_mid_photo(lib: Lib, tmp_path: Path) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    other = lib.photo_of(SPACES)
    result = moved(lib, [side, other])
    rels = files_of(lib, side)
    stuck = in_holding(lib, result.folder, rels[1])
    fake = FakeTrash(
        tmp_path / "Trash",
        lambda p: PermissionError(errno.EACCES, os.strerror(errno.EACCES)) if p == stuck else None,
    )

    out = do_empty(lib, result.batch_id, fake)

    assert out.emptied == [other]
    assert [b.photo_id for b in out.refused] == [side]
    assert os.strerror(errno.EACCES) in out.refused[0].reason
    # The first file is gone for good; the rest stay held.
    assert not in_holding(lib, result.folder, rels[0]).exists()
    assert file_states(lib, rels) == {rels[0]: "missing", rels[1]: "present", rels[2]: "present"}
    assert held_in(lib, side) == result.batch_id and photo_status(lib, side) == "present"
    assert {r for r, (p, _) in journal(lib, result.batch_id).items() if p == side} == set(rels[1:])
    assert batch_state(lib, result.batch_id) == "held"
    assert [(b.photo_count, b.total_bytes) for b in batches(lib.cat, lib.lib)] == [
        (1, sum(in_holding(lib, result.folder, r).stat().st_size for r in rels[1:]))
    ]

    # Recovery has nothing to fix, and a second try empties the rest.
    assert recover_interrupted(lib.cat, lib.lib) == []
    out = do_empty(lib, result.batch_id, FakeTrash(tmp_path / "Trash2"))
    assert out.emptied == [side] and out.refused == []
    assert set(file_states(lib, rels).values()) == {"missing"}
    assert batch_state(lib, result.batch_id) == "emptied"


def test_empty_keeps_folders_that_arent_empty(lib: Lib, tmp_path: Path) -> None:
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    stray = batch_dir(lib, result.folder) / "paths" / "stray.txt"
    stray.write_bytes(b"not Culler's")

    out = do_empty(lib, result.batch_id, FakeTrash(tmp_path / "Trash"))

    assert out.emptied == [pid]
    assert stray.read_bytes() == b"not Culler's"  # rmdir only, never a tree delete
    assert batch_state(lib, result.batch_id) == "emptied"


def test_empty_unknown_batch(lib: Lib) -> None:
    with pytest.raises(PlanError):
        do_empty(lib, 999, never_trash)
    with pytest.raises(PlanError):
        do_put_back(lib, 999)


def test_default_trash_is_send2trash(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(send2trash, "send2trash", REAL_TRASH)
    assert holding._default_trash() is REAL_TRASH
    assert REAL_TRASH.__module__.split(".")[0] == "send2trash"  # not a stand-in


def test_no_test_reaches_the_real_trash(lib: Lib) -> None:
    """With no stand-in given, emptying stops the test (conftest.py) and the file stays."""
    assert_in_temp(lib.root)
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    with pytest.raises(pytest.fail.Exception, match="real Trash"):
        empty_batch(lib.cat, result.batch_id, "empty")
    assert in_holding(lib, result.folder, SPACES).is_file()


# --- Listing -------------------------------------------------------------------------


def test_batches_lists_held_newest_first(lib: Lib) -> None:
    ids = three(lib)
    assert_in_temp(lib.root)
    first = confirm_and_move(lib.cat, planned(lib, ids[:2]), 2, now=lambda: 100.0)
    second = confirm_and_move(lib.cat, planned(lib, ids[2:]), 1, now=lambda: 200.0)
    assert first.batch_id is not None and first.folder is not None
    assert second.batch_id is not None and second.folder is not None

    def size(pid: int) -> int:
        return sum(
            int(r[0])
            for r in lib.cat.conn.execute("SELECT size FROM files WHERE photo_id = ?", (pid,))
        )

    assert batches(lib.cat, lib.lib) == [
        BatchInfo(second.batch_id, second.folder, 200.0, "held", 1, size(ids[2])),
        BatchInfo(first.batch_id, first.folder, 100.0, "held", 2, size(ids[0]) + size(ids[1])),
    ]
    do_put_back(lib, first.batch_id, [ids[0]])
    assert [(b.id, b.photo_count, b.total_bytes) for b in batches(lib.cat, lib.lib)] == [
        (second.batch_id, 1, size(ids[2])),
        (first.batch_id, 1, size(ids[1])),
    ]
    do_put_back(lib, second.batch_id)
    assert [b.id for b in batches(lib.cat, lib.lib)] == [first.batch_id]


# --- Rules pinned one by one (mutation check) ------------------------------------------


def test_put_back_checks_every_holding_file_before_moving_any(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    last = in_holding(lib, result.folder, rels[-1])
    outside = tmp_path / "outside.xmp"
    outside.write_bytes(b"outside")
    last.unlink()
    symlink_or_skip(last, outside)
    renamed: list[Path] = []
    patch_rename(monkeypatch, lambda src: renamed.append(src))

    out = do_put_back(lib, result.batch_id)
    monkeypatch.undo()

    assert out.restored == [] and [b.photo_id for b in out.not_restored] == [side]
    assert renamed == []  # nothing moved, not even for a moment
    assert outside.read_bytes() == b"outside" and last.is_symlink()


def test_put_back_checks_the_place_again_right_before_the_rename(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The folder turns into a link to outside after its folders were made."""
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    folder = lib.path(SPACES).parent
    away = tmp_path / "away"
    real = holding._make_parents

    def make_then_swap(root: Path, rel_path: str) -> bool:
        ok = real(root, rel_path)
        assert_in_temp(folder)
        folder.rename(away)
        symlink_or_skip(folder, away, is_dir=True)
        return ok

    monkeypatch.setattr(holding, "_make_parents", make_then_swap)
    out = do_put_back(lib, result.batch_id)
    monkeypatch.undo()

    assert out.restored == [] and [b.photo_id for b in out.not_restored] == [pid]
    assert list(away.iterdir()) == []
    assert in_holding(lib, result.folder, SPACES).is_file()


def _held_but_unsettled(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> tuple[int, int, str]:
    """A held photo of a `moving` batch with one file back at its place and one gone from
    both places: recovery can't tell what happened and waits.

    Returns (batch, that photo, batch folder).
    """
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side, lib.photo_of(SPACES)])
    rels = files_of(lib, side)
    with lib.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (result.batch_id,))
    in_holding(lib, result.folder, rels[0]).rename(lib.path(rels[0]))
    in_holding(lib, result.folder, rels[1]).unlink()
    return result.batch_id, side, result.folder


def test_put_back_reports_a_held_photo_recovery_couldnt_settle(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch, first, _ = _held_but_unsettled(lib, monkeypatch)
    out = do_put_back(lib, batch)
    assert Blocked(first, UNSETTLED) in out.not_restored
    assert first not in out.restored and held_in(lib, first) == batch


def test_empty_reports_a_held_photo_recovery_couldnt_settle(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    batch, first, _ = _held_but_unsettled(lib, monkeypatch)
    out = do_empty(lib, batch, never_trash, permanent=True)
    assert Blocked(first, UNSETTLED) in out.refused
    assert held_in(lib, first) == batch and photo_status(lib, first) == "present"


def test_empty_refuses_a_link_that_stays_inside_the_batch(lib: Lib) -> None:
    """A folder in the batch is a link to another folder of the same batch: still refused."""
    pid = lib.photo_of(SPACES)
    result = moved(lib, [pid])
    bdir = batch_dir(lib, result.folder)
    sub = bdir / "paths" / "with spaces"
    sub.rename(bdir / "elsewhere")
    symlink_or_skip(sub, bdir / "elsewhere", is_dir=True)

    out = do_empty(lib, result.batch_id, never_trash, permanent=True)

    assert out.emptied == [] and out.refused == [Blocked(pid, UNSAFE)]
    assert (bdir / "elsewhere" / SPACES.rsplit("/", 1)[-1]).is_file()


def test_empty_checks_each_file_again_right_before_removing_it(lib: Lib, tmp_path: Path) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    later = in_holding(lib, result.folder, rels[1])
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"outside")

    def swap_after_first(p: Path) -> BaseException | None:
        if p == in_holding(lib, result.folder, rels[0]):
            later.unlink()
            symlink_or_skip(later, outside)
        return None

    fake = FakeTrash(tmp_path / "Trash", swap_after_first)
    out = do_empty(lib, result.batch_id, fake)

    assert out.emptied == [] and out.refused == [Blocked(side, UNSAFE)]
    assert fake.paths == [in_holding(lib, result.folder, rels[0])]
    assert outside.read_bytes() == b"outside"
    assert held_in(lib, side) == result.batch_id
    assert file_states(lib, rels)[rels[0]] == "missing"


# --- Fix round 1: empty can resume; recovery ignores history rows ----------------------


def test_empty_resumes_after_a_crash_mid_photo(lib: Lib, tmp_path: Path) -> None:
    """The app died after one file of a photo went to the Trash: the next empty finishes."""
    side = lib.photo_of(sidecar_photo(lib))
    other = lib.photo_of(SPACES)
    result = moved(lib, [side, other])
    rels = files_of(lib, side)
    in_holding(lib, result.folder, rels[0]).unlink()  # already gone
    fake = FakeTrash(tmp_path / "Trash")

    out = do_empty(lib, result.batch_id, fake)

    assert sorted(out.emptied) == sorted([side, other]) and out.refused == []
    assert sorted(fake.paths) == sorted(
        in_holding(lib, result.folder, r) for r in [*rels[1:], SPACES]
    )
    assert set(file_states(lib, [*rels, SPACES]).values()) == {"missing"}
    assert batch_state(lib, result.batch_id) == "emptied"
    assert not batch_dir(lib, result.folder).exists()


def test_put_back_reports_a_photo_with_files_gone_from_holding(lib: Lib, tmp_path: Path) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    in_holding(lib, result.folder, rels[1]).unlink()  # deleted by hand

    out = do_put_back(lib, result.batch_id)

    assert out.restored == []
    assert out.not_restored == [
        Blocked(side, "Couldn't put it back (some of its files are no longer in the Holding area).")
    ]
    assert all(not lib.path(r).exists() for r in rels)
    assert batch_state(lib, result.batch_id) == "held"
    out2 = do_empty(lib, result.batch_id, FakeTrash(tmp_path / "Trash"))
    assert out2.emptied == [side] and batch_state(lib, result.batch_id) == "emptied"


def test_recover_keeps_a_held_photo_whose_file_vanished_from_holding(lib: Lib) -> None:
    """A put back died mid-batch while another held photo had lost a file from holding:
    nothing of it is at its old place, so it is still held, and empty can finish it."""
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    in_holding(lib, result.folder, rels[1]).unlink()
    with lib.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (result.batch_id,))

    assert recover_interrupted(lib.cat, lib.lib) == []
    assert held_in(lib, side) == result.batch_id
    assert batch_state(lib, result.batch_id) == "held"
    assert {journal(lib, result.batch_id)[r] for r in rels} == {(side, 1)}


def test_history_rows_of_a_restored_photo_dont_lock_the_batch(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    a = lib.photo_of(lib.m.unicode_nfc[0])
    b = lib.photo_of(SPACES)
    result = moved(lib, [a, b])
    assert do_put_back(lib, result.batch_id, [a]).restored == [a]
    for r in files_of(lib, a):
        lib.path(r).unlink()  # the user deleted it from its place
    b_src = in_holding(lib, result.folder, SPACES)
    patch_rename(monkeypatch, lambda src: KeyboardInterrupt() if src == b_src else None)
    with pytest.raises(KeyboardInterrupt):
        do_put_back(lib, result.batch_id, [b])  # the app dies mid put back
    monkeypatch.undo()
    assert batch_state(lib, result.batch_id) == "moving"

    assert recover_interrupted(lib.cat, lib.lib) == []
    assert batch_state(lib, result.batch_id) == "held"
    assert held_in(lib, b) == result.batch_id
    assert do_put_back(lib, result.batch_id).restored == [b]
    assert batch_state(lib, result.batch_id) == "restored"


def test_rows_of_an_emptied_photo_dont_lock_the_batch(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    a = lib.photo_of(lib.m.unicode_nfc[0])
    b = lib.photo_of(SPACES)
    result = moved(lib, [a, b])
    b_src = in_holding(lib, result.folder, SPACES)
    eacces = PermissionError(errno.EACCES, os.strerror(errno.EACCES))
    out = do_empty(
        lib,
        result.batch_id,
        FakeTrash(tmp_path / "Trash", lambda p: eacces if p == b_src else None),
    )
    assert out.emptied == [a] and held_in(lib, b) == result.batch_id
    patch_rename(monkeypatch, lambda src: KeyboardInterrupt() if src == b_src else None)
    with pytest.raises(KeyboardInterrupt):
        do_put_back(lib, result.batch_id, [b])
    monkeypatch.undo()

    assert recover_interrupted(lib.cat, lib.lib) == []
    assert batch_state(lib, result.batch_id) == "held"
    assert do_put_back(lib, result.batch_id).restored == [b]


def test_empty_checks_the_file_is_really_gone(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    calls: list[str] = []

    out = do_empty(lib, result.batch_id, calls.append)  # a trash that does nothing

    assert out.emptied == []
    assert out.refused == [Blocked(side, "Couldn't remove it (it's still in the Holding area).")]
    assert len(calls) == 1
    assert all(in_holding(lib, result.folder, r).is_file() for r in rels)
    assert set(file_states(lib, rels).values()) == {"present"}
    assert {journal(lib, result.batch_id)[r] for r in rels} == {(side, 1)}
    assert held_in(lib, side) == result.batch_id
    assert batch_state(lib, result.batch_id) == "held"


@pytest.mark.parametrize("permanent", [False, True])
def test_empty_refuses_a_photo_partly_moved_back_by_hand(
    lib: Lib, tmp_path: Path, permanent: bool
) -> None:
    """The user moved the JPEG of a held RAW+JPEG back to its place by hand: emptying the
    rest would destroy the RAW while the JPEG lives on. Touch none of it."""
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)  # CR3, JPG, xmp
    jpeg = rels[1]
    in_holding(lib, result.folder, jpeg).rename(lib.path(jpeg))
    jpeg_bytes = lib.path(jpeg).read_bytes()
    raw_bytes = in_holding(lib, result.folder, rels[0]).read_bytes()

    out = do_empty(lib, result.batch_id, never_trash, permanent=permanent)

    assert out.emptied == []
    assert out.refused == [Blocked(side, PARTLY_BACK)]
    assert in_holding(lib, result.folder, rels[0]).read_bytes() == raw_bytes
    assert in_holding(lib, result.folder, rels[2]).is_file()
    assert lib.path(jpeg).read_bytes() == jpeg_bytes
    assert set(file_states(lib, rels).values()) == {"present"}
    assert photo_status(lib, side) == "present"
    assert held_in(lib, side) == result.batch_id
    assert {journal(lib, result.batch_id)[r] for r in rels} == {(side, 1)}
    assert batch_state(lib, result.batch_id) == "held"


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_put_back_and_empty_say_when_a_held_file_cant_be_read(lib: Lib) -> None:
    side = lib.photo_of(sidecar_photo(lib))
    result = moved(lib, [side])
    rels = files_of(lib, side)
    locked = batch_dir(lib, result.folder) / "sidecars"
    assert_in_temp(locked)
    locked.chmod(0)
    try:
        back = do_put_back(lib, result.batch_id)
        out = do_empty(lib, result.batch_id, never_trash, permanent=True)
    finally:
        locked.chmod(0o755)

    assert back.restored == [] and back.not_restored == [Blocked(side, Reasons.NO_ACCESS)]
    assert out.emptied == [] and out.refused == [Blocked(side, Reasons.NO_ACCESS)]
    assert all(in_holding(lib, result.folder, r).is_file() for r in rels)
    assert all(not lib.path(r).exists() for r in rels)
    assert held_in(lib, side) == result.batch_id
    assert batch_state(lib, result.batch_id) == "held"


def test_analysis_skips_photos_in_the_holding_area(lib: Lib) -> None:
    """A held photo's files aren't at their paths: analysing them would record a read error
    over good results. They wait until the photo is put back."""
    _, backup_rel, _ = lib.m.copy_sets[0].files
    backup = lib.photo_of(backup_rel)
    result = moved(lib, [backup])
    fid = int(
        lib.cat.conn.execute("SELECT id FROM files WHERE rel_path = ?", (backup_rel,)).fetchone()[0]
    )
    with lib.cat.write() as conn:
        conn.execute("UPDATE files SET needs_analysis = 1, full_hash = NULL WHERE id = ?", (fid,))

    def state() -> tuple[object, ...]:
        f = lib.cat.conn.execute(
            "SELECT needs_analysis, full_hash FROM files WHERE id = ?", (fid,)
        ).fetchone()
        a = lib.cat.conn.execute(
            "SELECT sharpness, phash, error, analyzed_at FROM analysis WHERE file_id = ?", (fid,)
        ).fetchone()
        return (*tuple(f), *tuple(a))

    before = state()
    assert before[0] == 1 and before[1] is None and before[4] is None
    analyze_library(lib.cat, lib.lib, workers=0)
    assert state() == before

    assert do_put_back(lib, result.batch_id).restored == [backup]
    analyze_library(lib.cat, lib.lib, workers=0)
    after = state()
    assert after[0] == 0 and after[1] is not None  # analysed and full-hashed again
    assert after[4] is None and after[2] is not None  # no error, metrics recorded


@pytest.mark.parametrize("gave_up", [False, True])
def test_analysis_skips_photos_cut_short_while_moving(small: HeldLibrary, gave_up: bool) -> None:
    """Their files may be in the Holding area. They wait until the move is finished or undone,
    and are never looked for under a name that was given up."""
    small.write(*RAW_JPEG_XMP)
    small.scan()
    photo = small.photo("a/IMG.jpg")
    batch = small.hold(photo)
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving'")
        conn.execute("UPDATE batch_files SET moved = 0")
        conn.execute("UPDATE photos SET held_batch_id = NULL")
        conn.execute("UPDATE files SET needs_analysis = 1, quick_hash = NULL")
    if gave_up:
        small.write("a/IMG.jpg")
        scan_library(small.cat, small.lib)
        assert small.photo("a/IMG.jpg") != photo
    before = small.shown(photo)
    assert analyze_library(small.cat, small.lib, workers=0).total == int(gave_up)
    assert small.shown(photo) == before and before.photo.error is None
    assert recover_interrupted(small.cat, small.lib) == []
    assert small.in_batch(batch) == [photo]


# --- A held photo that gave up its names to new files (R22) -----------------------------


def _hold_and_take(
    small: HeldLibrary, held: tuple[str, ...], new: tuple[str, ...]
) -> tuple[int, int]:
    """Hold a photo, put new files at its place and update. Returns (photo, batch)."""
    small.write(*held)
    small.scan()
    photo = small.photo(held[0])
    batch = small.hold(photo)
    small.write(*new)
    small.scan()
    return photo, batch


def _tidy(small: HeldLibrary, photo: int, held: tuple[str, ...]) -> None:
    """A put-back photo is an ordinary one again, under the names it had."""
    assert set(held) <= set(small.current())
    assert {small.current()[rel] for rel in held} == {photo}
    folder, key, files = small.names(photo)
    assert (folder, files) == (held[0].rpartition("/")[0], sorted(held))
    assert key == "img"
    report = small.scan()
    assert (report.new, report.changed, report.returned) == (0, 0, 0)
    assert {small.current()[rel] for rel in held} == {photo}
    assert nothing_new(small.scan())


@taken
@pytest.mark.parametrize("update", [False, True], ids=["no update", "update"])
def test_put_back_after_new_files_took_the_names(
    small: HeldLibrary,
    tmp_path: Path,
    held: tuple[str, ...],
    new: tuple[str, ...],
    update: bool,
) -> None:
    small.write(*held)
    small.scan()
    photo = small.photo(held[0])
    original = small.disk()
    batch = small.hold(photo)
    shown = small.shown(photo)
    small.write(*new)
    small.scan()
    disk, rows = small.disk(), small.rows()

    name = next((r for r in held if small.path(r).exists()), None)
    if name is not None:
        out = put_back(small.cat, batch)
        reason = f"Something named {name.rpartition('/')[2]} is already where it was."
        assert out == PutBackResult([], [Blocked(photo, reason)])
        assert small.disk() == disk and small.rows() == rows

    small.take_away(tmp_path, *new)
    if update:
        small.scan()
    assert put_back(small.cat, batch) == PutBackResult([photo], [])

    assert small.disk() == original
    assert small.shown(photo) == shown
    assert batch_state_of(small, batch) == "restored"
    _tidy(small, photo, held)


def batch_state_of(small: HeldLibrary, batch: int) -> str:
    row = small.cat.conn.execute("SELECT state FROM batches WHERE id = ?", (batch,)).fetchone()
    return str(row[0])


def test_put_back_beside_a_new_file_with_another_extension(small: HeldLibrary) -> None:
    """Nothing is at the photo's own place, so it goes back. Both stay photos of their own."""
    photo, batch = _hold_and_take(small, ("a/IMG.jpg",), ("a/IMG.png",))
    new, shown = small.photo("a/IMG.png"), small.shown(photo)
    set_flag(small.cat, [new], KEEP)
    disk = small.disk()
    assert put_back(small.cat, batch).restored == [photo]
    assert sorted(v[0] for v in small.disk().values()) == sorted(v[0] for v in disk.values())
    for _ in range(2):
        assert small.current() == {"a/IMG.jpg": photo, "a/IMG.png": new}
        assert small.shown(photo) == shown
        assert small.shown(new).photo.flag == KEEP
        assert nothing_new(small.scan())
    small.write("a/other.jpg")  # the folder is paired again
    small.scan()
    assert small.photo("a/IMG.jpg") == photo and small.shown(photo) == shown


def test_put_back_when_only_part_of_the_new_photo_is_gone(
    small: HeldLibrary, tmp_path: Path
) -> None:
    """The photo's JPEG and the RAW that is left are one photo, as in any folder. The lost
    JPEG of the new photo can't come back under its name, so it mustn't block the removal."""
    photo, batch = _hold_and_take(small, ("IMG.jpg",), ("IMG.jpg", "IMG.CR3"))
    small.take_away(tmp_path, "IMG.jpg")
    assert put_back(small.cat, batch).restored == [photo]
    for _ in range(2):
        assert small.current() == {"IMG.jpg": photo, "IMG.CR3": photo}
        assert small.marks() == {"IMG.jpg": NONE, "IMG.CR3": NONE}
        assert small.blocked("IMG.jpg") == {}
        assert nothing_new(small.scan())
        small.write("other.jpg")
        small.scan()
        small.path("other.jpg").unlink()
        small.scan()


@pytest.mark.parametrize("mark", [KEEP, SET_ASIDE, NONE])
def test_put_back_a_raw_beside_a_new_jpeg(small: HeldLibrary, mark: int) -> None:
    """They are one photo at once, not only after the next update. Keep wins."""
    raw, batch = _hold_and_take(small, ("IMG.CR3",), ("IMG.jpg",))
    small.mark("IMG.jpg", mark)
    assert put_back(small.cat, batch).restored == [raw]
    assert small.current() == {"IMG.CR3": raw, "IMG.jpg": raw}
    assert set(small.marks().values()) == {mark}  # the RAW was set aside
    small.mark("IMG.CR3", KEEP)
    rows = small.rows()["photos"]
    small.write("unrelated.jpg")
    small.scan()
    assert set(rows) <= set(small.rows()["photos"])
    assert small.blocked("IMG.CR3") == {"IMG.CR3": Reasons.KEPT}
    assert small.set_aside_files() == set()


def test_a_held_rated_photo_put_back_keeps_its_rating(small: HeldLibrary) -> None:
    small.write("IMG.CR3", "IMG.jpg", "other.jpg")
    small.scan()
    rate(small, "IMG.jpg", 3)
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    assert small.shown(photo).photo.rating == 3  # the Holding area shows it too
    assert put_back(small.cat, batch).restored == [photo]
    assert ratings(small) == {"IMG.CR3": 3, "IMG.jpg": 3, "other.jpg": 0}
    assert nothing_new(small.scan())
    assert ratings(small) == {"IMG.CR3": 3, "IMG.jpg": 3, "other.jpg": 0}


@pytest.mark.parametrize(("raw", "jpeg", "joined"), [(3, 5, 5), (5, 3, 5), (2, 0, 2), (0, 0, 0)])
def test_put_back_a_rated_raw_beside_a_new_jpeg(
    small: HeldLibrary, raw: int, jpeg: int, joined: int
) -> None:
    """They are one photo at once, with the higher rating."""
    small.write("IMG.CR3")
    small.scan()
    rate(small, "IMG.CR3", raw)
    held = small.photo("IMG.CR3")
    batch = small.hold(held)
    small.write("IMG.jpg")
    small.scan()
    rate(small, "IMG.jpg", jpeg)
    assert put_back(small.cat, batch).restored == [held]
    assert small.current() == {"IMG.CR3": held, "IMG.jpg": held}
    assert ratings(small) == {"IMG.CR3": joined, "IMG.jpg": joined}
    assert nothing_new(small.scan())
    assert ratings(small) == {"IMG.CR3": joined, "IMG.jpg": joined}


def test_put_back_a_jpeg_beside_a_new_png_and_keep_it(small: HeldLibrary, tmp_path: Path) -> None:
    photo, batch = _hold_and_take(small, ("IMG.jpg",), ("IMG.png",))
    png = small.photo("IMG.png")
    assert put_back(small.cat, batch).restored == [photo]
    small.mark("IMG.jpg", KEEP)
    small.mark("IMG.png", SET_ASIDE)
    rows = small.rows()["photos"]
    small.write("unrelated.jpg")  # the folder is paired again: nothing to rearrange
    small.scan()
    assert set(rows) <= set(small.rows()["photos"])
    assert (small.photo("IMG.jpg"), small.photo("IMG.png")) == (photo, png)
    small.take_away(tmp_path, "IMG.png")
    small.scan()
    assert small.marks() == {"IMG.jpg": KEEP, "unrelated.jpg": NONE}
    assert small.blocked("IMG.jpg") == {"IMG.jpg": Reasons.KEPT}
    assert small.set_aside_files() == set()


@pytest.mark.parametrize("gave_up", [False, True])
def test_a_photo_put_back_after_a_partial_empty_can_be_moved(
    small: HeldLibrary, tmp_path: Path, gave_up: bool
) -> None:
    small.write("IMG.CR3", "IMG.jpg")
    small.scan()
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    if gave_up:
        small.write("IMG.png")
        small.scan()
    trash = FakeTrash(
        tmp_path / "Trash", lambda p: OSError(errno.EIO, "no") if p.suffix == ".jpg" else None
    )
    assert empty_batch(small.cat, batch, "empty", trash=trash).emptied == []
    if gave_up:
        small.take_away(tmp_path, "IMG.png")
    assert put_back(small.cat, batch).restored == [photo]
    assert small.current() == {"IMG.jpg": photo} and small.blocked("IMG.jpg") == {}
    small.scan()
    assert small.current() == {"IMG.jpg": photo} and small.blocked("IMG.jpg") == {}
    # The RAW comes back from the Trash: one photo again.
    next((tmp_path / "Trash").iterdir()).rename(small.path("IMG.CR3"))
    small.scan()
    assert small.current() == {"IMG.jpg": photo, "IMG.CR3": photo}
    assert small.blocked("IMG.jpg") == {}


def test_empty_clears_the_mark(small: HeldLibrary, tmp_path: Path) -> None:
    """A new file with the old name starts without one (R25)."""
    small.write("IMG.jpg", "two.jpg")
    small.scan()
    photo, two = small.photo("IMG.jpg"), small.photo("two.jpg")
    batch = small.hold(photo, two)
    trash = FakeTrash(
        tmp_path / "Trash", lambda p: OSError(errno.EIO, "no") if p.name == "two.jpg" else None
    )
    assert empty_batch(small.cat, batch, "empty", trash=trash).emptied == [photo]
    flags = {int(r[0]): int(r[1]) for r in small.cat.conn.execute("SELECT id, flag FROM photos")}
    assert flags == {photo: NONE, two: SET_ASIDE}  # the one still held keeps its own
    next((tmp_path / "Trash").iterdir()).rename(small.path("IMG.jpg"))  # even the same file
    small.scan()
    assert small.marks() == {"IMG.jpg": NONE} and small.set_aside_files() == set()


@pytest.mark.parametrize("recovered", [False, True])
def test_photos_put_back_together_keep_their_own_marks(small: HeldLibrary, recovered: bool) -> None:
    """Three photos with one stem. Two go back one after the other, and the first would pair
    with the third if the second weren't coming too."""
    small.write("IMG.CR3", "IMG.jpg", "IMG.png")
    small.scan()
    photos = small.current()
    batch = small.hold(photos["IMG.jpg"], photos["IMG.png"])
    set_flag(small.cat, [photos["IMG.png"]], KEEP)  # while it is held
    if recovered:
        with small.cat.write() as conn:
            conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (batch,))
        small.back_by_hand(batch, "IMG.jpg", "IMG.png")
        assert recover_interrupted(small.cat, small.lib) == []
    else:
        assert len(put_back(small.cat, batch).restored) == 2
    for _ in range(2):
        assert small.current() == photos
        assert small.marks() == {"IMG.CR3": NONE, "IMG.jpg": SET_ASIDE, "IMG.png": KEEP}
        small.write("other.jpg")
        small.scan()
        small.path("other.jpg").unlink()
        small.scan()


@pytest.mark.parametrize("mark", [KEEP, SET_ASIDE])
def test_two_identical_held_files_stay_apart(small: HeldLibrary, mark: int) -> None:
    """One was deleted from the Holding area by hand, the other put back to the same place."""
    small.write("IMG.jpg")
    small.scan()
    first = small.photo("IMG.jpg")
    first_batch = small.hold(first)
    shutil.copy2(small.held_path(first_batch, "IMG.jpg"), small.path("IMG.jpg"))
    small.scan()
    second = small.photo("IMG.jpg")
    second_batch = small.hold(second)
    small.held_path(first_batch, "IMG.jpg").unlink()
    assert put_back(small.cat, second_batch).restored == [second]
    small.mark("IMG.jpg", mark)
    assert nothing_new(small.scan())
    assert small.current() == {"IMG.jpg": second} and small.in_batch(first_batch) == [first]
    # To Put them back, the first is back where it was (R23). There is one file, so one photo
    # is left, and a Keep isn't lost.
    assert put_back(small.cat, first_batch).restored == [first]
    assert small.current() == {"IMG.jpg": first} and small.marks() == {"IMG.jpg": mark}
    assert nothing_new(small.scan())


def test_put_back_leaves_the_sidecar_of_a_photo_that_is_gone(
    small: HeldLibrary, tmp_path: Path
) -> None:
    """The new JPEG is gone and only its own sidecar is left, which can't be a photo."""
    photo, batch = _hold_and_take(small, ("IMG.CR3",), ("IMG.jpg", "IMG.jpg.xmp"))
    small.take_away(tmp_path, "IMG.jpg")
    assert put_back(small.cat, batch).restored == [photo]
    assert small.current() == {"IMG.CR3": photo}
    row = small.cat.conn.execute(
        "SELECT photo_id, state FROM files WHERE rel_path = 'IMG.jpg.xmp'"
    ).fetchone()
    assert tuple(row) == (None, "present")
    assert nothing_new(small.scan())


def test_put_back_counts_a_file_it_cant_look_at_as_there(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    photo, batch = _hold_and_take(small, ("IMG.jpg",), ("IMG.png",))
    png = small.photo("IMG.png")
    _cant_lstat(monkeypatch, small.path("IMG.png"))
    assert put_back(small.cat, batch).restored == [photo]
    monkeypatch.undo()
    assert small.current() == {"IMG.jpg": photo, "IMG.png": png}


def _cant_lstat(monkeypatch: pytest.MonkeyPatch, path: Path) -> None:
    real = Path.lstat

    def lstat(self: Path) -> os.stat_result:
        if self == extended(path):
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real(self)

    monkeypatch.setattr(Path, "lstat", lstat)


def test_put_back_refuses_when_it_cant_tell_if_the_file_is_still_held(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    small.write("IMG.jpg")
    small.scan()
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    small.back_by_hand(batch, "IMG.jpg")
    _cant_lstat(monkeypatch, small.held_path(batch, "IMG.jpg"))
    reason = "Something named IMG.jpg is already where it was."
    assert put_back(small.cat, batch) == PutBackResult([], [Blocked(photo, reason)])
    monkeypatch.undo()
    assert put_back(small.cat, batch).restored == [photo]


def test_put_back_takes_the_name_from_a_photo_held_later(small: HeldLibrary) -> None:
    first, first_batch = _hold_and_take(small, ("a/IMG.jpg",), ("a/IMG.jpg",))
    second = small.photo("a/IMG.jpg")
    second_batch = small.hold(second)
    shown = {pid: small.shown(pid) for pid in (first, second)}

    assert put_back(small.cat, first_batch).restored == [first]

    assert small.current() == {"a/IMG.jpg": first}
    assert {pid: small.shown(pid) for pid in shown} == shown
    assert nothing_new(small.scan())
    refused = put_back(small.cat, second_batch).not_restored
    assert refused == [Blocked(second, "Something named IMG.jpg is already where it was.")]
    # Held again itself, it leaves the place to the second.
    third_batch = small.hold(first)
    assert put_back(small.cat, second_batch).restored == [second]
    assert small.current() == {"a/IMG.jpg": second}
    assert small.in_batch(third_batch) == [first] and small.shown(first) == shown[first]
    assert nothing_new(small.scan())


def test_put_back_part_of_a_batch_that_gave_up_names(small: HeldLibrary, tmp_path: Path) -> None:
    small.write("a/IMG.jpg", "a/two.jpg")
    small.scan()
    one, two = small.photo("a/IMG.jpg"), small.photo("a/two.jpg")
    batch = small.hold(one, two)
    small.write("a/IMG.jpg", "a/two.jpg")
    small.scan()
    small.take_away(tmp_path, "a/two.jpg")
    shown = small.shown(one)
    out = put_back(small.cat, batch)
    assert out.restored == [two] and [b.photo_id for b in out.not_restored] == [one]
    assert small.in_batch(batch) == [one] and small.shown(one) == shown
    assert small.current()["a/two.jpg"] == two and small.current()["a/IMG.jpg"] != one
    assert nothing_new(small.scan())
    small.take_away(tmp_path, "a/IMG.jpg")
    assert put_back(small.cat, batch).restored == [one]
    assert small.current() == {"a/IMG.jpg": one, "a/two.jpg": two}


def test_put_back_cut_short_still_gives_the_names_back(
    small: HeldLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app dies after the last rename, before the catalog knows."""
    photo, batch = _hold_and_take(small, RAW_JPEG_XMP, ("a/IMG.jpg",))
    small.take_away(tmp_path, "a/IMG.jpg")
    real = holding._put_back_photo

    def dies(*args: object, **kwargs: object) -> None:
        real(*args, **kwargs)  # type: ignore[arg-type]
        raise KeyboardInterrupt

    monkeypatch.setattr(holding, "_put_back_photo", dies)
    with pytest.raises(KeyboardInterrupt):
        put_back(small.cat, batch)
    monkeypatch.undo()
    assert recover_interrupted(small.cat, small.lib) == []
    assert small.blocked("a/IMG.jpg") == {}
    _tidy(small, photo, RAW_JPEG_XMP)


@taken
@pytest.mark.parametrize("permanent", [False, True])
def test_empty_removes_the_held_files_and_never_the_new_ones(
    small: HeldLibrary,
    tmp_path: Path,
    held: tuple[str, ...],
    new: tuple[str, ...],
    permanent: bool,
) -> None:
    photo, batch = _hold_and_take(small, held, new)
    inside = {small.held_path(batch, rel).relative_to(small.root).as_posix() for rel in held}
    before, current = small.disk(), small.current()
    assert inside <= set(before)
    trash = FakeTrash(tmp_path / "Trash")

    out = empty_batch(small.cat, batch, "empty", permanent=permanent, trash=trash)

    assert out == EmptyResult([photo], [])
    assert small.disk() == {rel: v for rel, v in before.items() if rel not in inside}
    assert len(trash.paths) == (0 if permanent else len(held))
    assert small.current() == current and photo_gone(small, photo)
    assert nothing_new(small.scan())
    assert small.current() == current


def photo_gone(small: HeldLibrary, photo: int) -> bool:
    row = small.cat.conn.execute(
        "SELECT status, held_batch_id FROM photos WHERE id = ?", (photo,)
    ).fetchone()
    return tuple(row) == ("missing", None)


# --- Photos moved back by hand (R23) ----------------------------------------------------


@pytest.mark.parametrize("update", [False, True], ids=["no update", "update"])
@pytest.mark.parametrize("held", [("IMG.jpg",), RAW_JPEG_XMP], ids=["one file", "three files"])
def test_put_back_accepts_a_photo_moved_back_by_hand(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch, held: tuple[str, ...], update: bool
) -> None:
    small.write(*held, "other.jpg")
    small.scan()
    photo, other = small.photo(held[0]), small.photo("other.jpg")
    batch = small.hold(photo, other)
    shown = small.shown(photo)
    small.back_by_hand(batch, *held)
    if update:
        assert nothing_new(small.scan())
    disk = small.disk()
    renamed: list[Path] = []
    patch_rename(monkeypatch, lambda src: renamed.append(src))

    assert put_back(small.cat, batch, [photo]) == PutBackResult([photo], [])

    monkeypatch.undo()
    assert renamed == [] and small.disk() == disk
    assert small.shown(photo) == shown and shown.photo.flag == SET_ASIDE
    assert small.in_batch(batch) == [other] and batch_state_of(small, batch) == "held"
    _tidy(small, photo, held)
    assert put_back(small.cat, batch).restored == [other]
    assert batch_state_of(small, batch) == "restored"


def test_put_back_accepts_it_when_the_empty_folders_were_deleted_too(small: HeldLibrary) -> None:
    small.write("IMG.jpg")
    small.scan()
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    small.back_by_hand(batch, "IMG.jpg")
    folder = small.held_path(batch, "IMG.jpg").parent
    assert_in_temp(folder)
    folder.rmdir()
    folder.parent.rmdir()
    assert put_back(small.cat, batch).restored == [photo]
    _tidy(small, photo, ("IMG.jpg",))


@pytest.mark.parametrize("update", [False, True], ids=["no update", "update"])
def test_put_back_accepts_it_after_another_file_had_the_name(
    small: HeldLibrary, tmp_path: Path, update: bool
) -> None:
    photo, batch = _hold_and_take(small, RAW_JPEG_XMP, ("a/IMG.jpg",))
    shown = small.shown(photo)
    small.take_away(tmp_path, "a/IMG.jpg")
    small.back_by_hand(batch, *RAW_JPEG_XMP)
    if update:
        small.scan()
    assert put_back(small.cat, batch).restored == [photo]
    assert small.shown(photo) == shown
    assert small.current() == dict.fromkeys(RAW_JPEG_XMP, photo)
    _tidy(small, photo, RAW_JPEG_XMP)


def _other_size(small: HeldLibrary, batch: int, tmp_path: Path) -> None:
    path = small.path("a/IMG.jpg")
    at = path.stat().st_mtime_ns
    path.write_bytes(path.read_bytes() + b"more")
    os.utime(path, ns=(at, at))


def _other_time(small: HeldLibrary, batch: int, tmp_path: Path) -> None:
    os.utime(small.path("a/IMG.jpg"), ns=(1, 1))


def _one_missing(small: HeldLibrary, batch: int, tmp_path: Path) -> None:
    small.take_away(tmp_path, "a/IMG.jpg")


def _copy_still_held(small: HeldLibrary, batch: int, tmp_path: Path) -> None:
    shutil.copy2(small.path("a/IMG.jpg"), small.held_path(batch, "a/IMG.jpg"))


def _a_link(small: HeldLibrary, batch: int, tmp_path: Path) -> None:
    target = tmp_path / "elsewhere.jpg"
    small.path("a/IMG.jpg").rename(target)
    symlink_or_skip(small.path("a/IMG.jpg"), target)


def _a_linked_folder(small: HeldLibrary, batch: int, tmp_path: Path) -> None:
    small.path("a").rename(tmp_path / "elsewhere")
    symlink_or_skip(small.path("a"), tmp_path / "elsewhere", is_dir=True)


def _a_folder(small: HeldLibrary, batch: int, tmp_path: Path) -> None:
    small.take_away(tmp_path, "a/IMG.jpg")
    small.path("a/IMG.jpg").mkdir()


@pytest.mark.parametrize(
    "spoil",
    [
        _other_size,
        _other_time,
        _one_missing,
        _copy_still_held,
        _a_link,
        _a_linked_folder,
        _a_folder,
    ],
)
def test_put_back_refuses_a_photo_not_wholly_moved_back(
    small: HeldLibrary, tmp_path: Path, spoil: Callable[[HeldLibrary, int, Path], None]
) -> None:
    small.write(*RAW_JPEG_XMP)
    small.scan()
    photo = small.photo("a/IMG.jpg")
    batch = small.hold(photo)
    small.back_by_hand(batch, *RAW_JPEG_XMP)
    spoil(small, batch, tmp_path)
    disk, rows = small.disk(), small.rows()

    out = put_back(small.cat, batch)

    assert out.restored == [] and [b.photo_id for b in out.not_restored] == [photo]
    reason = out.not_restored[0].reason
    assert reason in (
        "Something named IMG.CR3 is already where it was.",
        "Couldn't put it back (its old folder is now a link or outside the library).",
    )
    assert small.disk() == disk and small.rows() == rows
    assert small.in_batch(batch) == [photo]


def test_put_back_several_photos_with_one_stem(small: HeldLibrary, tmp_path: Path) -> None:
    """Three photos held one after the other, a fourth there: all end up as pairing has them."""
    held = {}
    for rel in ("IMG.jpg", "IMG.CR3", "IMG.png"):
        small.write(rel)
        small.scan()
        held[small.hold(small.photo(rel))] = rel
    small.write("IMG.tif")
    small.scan()
    for batch in held:
        assert len(put_back(small.cat, batch).restored) == 1
    current = small.current()
    assert sorted(current) == ["IMG.CR3", "IMG.jpg", "IMG.png", "IMG.tif"]
    assert len(set(current.values())) == 4
    small.write("other.jpg")
    small.scan()
    assert small.current() == current | {"other.jpg": small.photo("other.jpg")}
    assert small.blocked(*current) == {}


@pytest.mark.parametrize("itself", [False, True])
def test_a_plan_never_moves_a_file_that_recovery_adds(small: HeldLibrary, itself: bool) -> None:
    """Confirming first settles a move cut short, and a sidecar from it may then join a photo of
    the plan. The user was never shown that file."""
    small.write("IMG.png", "IMG.xmp") if not itself else small.write("IMG.png")
    small.scan()
    batch = small.hold(small.photo("IMG.png"))
    if itself:  # killed before the first rename
        small.back_by_hand(batch, "IMG.png")
        small.write("IMG.xmp")
    else:
        small.write("IMG.png")
        small.held_path(batch, "IMG.png").unlink()
        small.back_by_hand(batch, "IMG.xmp")
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving'")
        if itself:
            conn.execute("UPDATE batch_files SET moved = 0")
            conn.execute("UPDATE photos SET held_batch_id = NULL")
    small.scan()
    planned = small.photo("IMG.png")
    plan = make_plan(small.cat, small.lib, [planned])
    assert [f.rel_path for p in plan.photos for f in p.files] == ["IMG.png"]
    disk = small.disk()

    done = confirm_and_move(small.cat, plan.id, 1)

    assert done.moved == [] and [b.photo_id for b in done.skipped] == [planned]
    assert small.disk() == disk
    assert small.current() == dict.fromkeys(["IMG.png", "IMG.xmp"], small.photo("IMG.png"))
    assert small.blocked("IMG.png") == {}


def _copy_spelt_otherwise(small: HeldLibrary) -> tuple[int, int]:
    """IMG.jpg is held, came back from a backup as img.JPG with its time, and then the held one
    was deleted by hand. Returns (held photo, batch)."""
    small.write("IMG.jpg")
    small.scan()
    if not small.path("img.JPG").exists():
        pytest.skip("case-sensitive file system")
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    shutil.copy2(small.held_path(batch, "IMG.jpg"), small.path("img.JPG"))
    small.scan()
    small.mark("img.JPG", KEEP)
    small.held_path(batch, "IMG.jpg").unlink()
    small.scan()
    return photo, batch


def test_a_kept_copy_spelt_otherwise_keeps_its_mark(small: HeldLibrary) -> None:
    photo, batch = _copy_spelt_otherwise(small)
    assert put_back(small.cat, batch).restored == [photo]
    assert small.marks() == {"IMG.jpg": KEEP} and small.set_aside_files() == set()
    small.scan()
    assert small.current() == {"img.JPG": photo} and small.marks() == {"img.JPG": KEEP}


def test_a_mark_given_after_that_stays_too(small: HeldLibrary) -> None:
    """The copy's own row must not come back with its old mark when the scan lists the file."""
    photo, batch = _copy_spelt_otherwise(small)
    small.mark("img.JPG", SET_ASIDE)
    assert put_back(small.cat, batch).restored == [photo]
    assert small.marks() == {"IMG.jpg": SET_ASIDE}
    small.mark("IMG.jpg", KEEP)
    small.scan()
    assert small.marks() == {"img.JPG": KEEP}


def test_a_rated_copy_spelt_otherwise_lends_its_rating(small: HeldLibrary) -> None:
    """The very file, catalogued as another photo meanwhile: the higher rating wins."""
    small.write("IMG.jpg")
    small.scan()
    if not small.path("img.JPG").exists():
        pytest.skip("case-sensitive file system")
    rate(small, "IMG.jpg", 2)
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    shutil.copy2(small.held_path(batch, "IMG.jpg"), small.path("img.JPG"))
    small.scan()
    rate(small, "img.JPG", 4)
    small.held_path(batch, "IMG.jpg").unlink()
    small.scan()
    assert put_back(small.cat, batch).restored == [photo]
    assert ratings(small) == {"IMG.jpg": 4}
    small.scan()
    assert small.current() == {"img.JPG": photo} and ratings(small) == {"img.JPG": 4}


def test_recovery_leaves_a_new_file_spelt_otherwise(small: HeldLibrary) -> None:
    small.write("IMG.jpg")
    small.scan()
    if not small.path("img.JPG").exists():
        pytest.skip("case-sensitive file system")
    batch = small.hold(small.photo("IMG.jpg"))
    small.write("img.JPG")
    small.scan()
    new = small.photo("img.JPG")
    small.mark("img.JPG", KEEP)
    small.held_path(batch, "IMG.jpg").unlink()
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving'")
    assert recover_interrupted(small.cat, small.lib) == []
    assert small.current() == {"img.JPG": new} and small.marks() == {"img.JPG": KEEP}
    assert nothing_new(small.scan())


class _Dies(BaseException):
    pass


def _die_before_pairing(monkeypatch: pytest.MonkeyPatch, module: ModuleType) -> None:
    """In Put them back (`holding`) or in recovery (`move`)."""

    def dies(*_: object, **__: object) -> None:
        raise _Dies

    monkeypatch.setattr(module, "pair", dies)


def test_a_photo_with_no_picture_left_is_never_on_screen(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Culler dies right after recovery released it."""
    photo, batch = _hold_and_take(small, ("IMG.jpg", "IMG.xmp"), ("IMG.jpg",))
    new = small.photo("IMG.jpg")
    small.held_path(batch, "IMG.jpg").unlink()
    small.back_by_hand(batch, "IMG.xmp")
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving'")
    _die_before_pairing(monkeypatch, move)
    with pytest.raises(_Dies):
        recover_interrupted(small.cat, small.lib)
    assert small.current() == {"IMG.jpg": new} and photo_gone(small, photo)


def _unplugged_before_pairing(
    small: HeldLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The drive is gone while Put them back pairs, and back right after."""

    def unplugged(*args: Any, **kwargs: Any) -> None:
        small.root.rename(tmp_path / "unplugged")
        pair(*args, **kwargs)
        (tmp_path / "unplugged").rename(small.root)

    monkeypatch.setattr(holding, "pair", unplugged)


def _left_unpaired(
    small: HeldLibrary, tmp_path: Path, held: tuple[str, ...], new: tuple[str, ...]
) -> int:
    """A photo that is back beside new files but isn't paired with them. Returns the photo."""
    photo, batch = _hold_and_take(small, held, new)
    with pytest.MonkeyPatch.context() as mp:
        _unplugged_before_pairing(small, tmp_path, mp)
        assert put_back(small.cat, batch).restored == [photo]
    assert batch_state_of(small, batch) == "restored"
    assert small.photo(held[0]) == photo != small.photo(new[0])
    return photo


def _hidden(small: HeldLibrary) -> list[str]:
    """Catalog folders of photos that still wait to be paired."""
    rows = small.cat.conn.execute("SELECT folder FROM photos WHERE folder LIKE '.culler-back/%'")
    return [str(r[0]) for r in rows]


def _every_hidden_name_has_its_id(small: HeldLibrary) -> None:
    """So no two of them can ever be the same."""
    conn = small.cat.conn
    photos = conn.execute("SELECT id, key FROM photos WHERE folder LIKE '.culler-%'").fetchall()
    files = conn.execute("SELECT id, rel_path FROM files WHERE rel_path LIKE '.culler-%'")
    paths = [(int(r[0]), str(r[1]).split("/")[1]) for r in files]
    assert photos and all(str(key).endswith(f"\x00{photo}") for photo, key in photos)
    assert paths and all(re.split(r"\.", place)[-1] == str(i) for i, place in paths)


@pytest.mark.parametrize("why", ["killed", "no drive"])
def test_pairing_that_was_left_out_is_done_by_the_next_update(
    small: HeldLibrary, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    """A RAW goes back beside a new JPEG. Nothing is marked missing meanwhile."""
    raw, batch = _hold_and_take(small, ("a/IMG.CR3",), ("a/IMG.jpg",))
    jpeg = small.photo("a/IMG.jpg")
    small.mark("a/IMG.jpg", KEEP)
    if why == "killed":
        _die_before_pairing(monkeypatch, holding)
        with pytest.raises(_Dies):
            put_back(small.cat, batch)
        monkeypatch.undo()
    else:
        _unplugged_before_pairing(small, tmp_path, monkeypatch)
        assert put_back(small.cat, batch).restored == [raw]
    assert small.current() == {"a/IMG.CR3": raw, "a/IMG.jpg": jpeg}
    assert small.marks() == {"a/IMG.CR3": SET_ASIDE, "a/IMG.jpg": KEEP}
    assert small.shown(raw).photo.folder == "a"
    assert nothing_new(small.scan())
    assert small.photo("a/IMG.CR3") == small.photo("a/IMG.jpg")
    assert small.marks() == {"a/IMG.CR3": KEEP, "a/IMG.jpg": KEEP}
    rows = small.rows()
    small.scan()
    assert small.rows() == rows


def test_an_unpaired_photo_can_be_held_again(small: HeldLibrary, tmp_path: Path) -> None:
    """It is held together with a photo that has its key. New files then take all their names."""
    raw = _left_unpaired(small, tmp_path, ("IMG.CR3",), ("IMG.jpg",))
    jpeg = small.photo("IMG.jpg")
    with pytest.MonkeyPatch.context() as mp:  # without the recovery that would pair them first
        mp.setattr(move, "pair", lambda *_, **__: True)
        batch = small.hold(raw, jpeg)
    shown = {photo: small.shown(photo) for photo in (raw, jpeg)}
    original = small.disk()
    small.write("IMG.CR3", "IMG.jpg")
    for _ in range(2):
        small.scan()
        assert small.in_batch(batch) == sorted([raw, jpeg])
        assert {photo: small.shown(photo) for photo in (raw, jpeg)} == shown
    assert len({small.photo("IMG.CR3"), small.photo("IMG.jpg"), raw, jpeg}) == 3
    _every_hidden_name_has_its_id(small)
    small.take_away(tmp_path, "IMG.CR3", "IMG.jpg")
    assert sorted(put_back(small.cat, batch).restored) == sorted([raw, jpeg])
    assert sorted(v[0] for v in small.disk().values()) == sorted(v[0] for v in original.values())
    assert len(set(small.current().values())) == 1
    assert nothing_new(small.scan()) and _hidden(small) == []


def test_updates_go_on_after_a_kill_during_put_back(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Killed at the second photo. The first is back beside a new JPEG that is set aside, and
    both are then moved. A new RAW at the old place made every later update fail."""
    small.write("IMG.CR3", "two.jpg")
    small.scan()
    raw, two = small.photo("IMG.CR3"), small.photo("two.jpg")
    batch = small.hold(raw, two)
    small.write("IMG.jpg")
    small.scan()
    small.mark("IMG.jpg", SET_ASIDE)
    real, calls = holding._put_back_photo, 0

    def dies(*args: Any) -> str | None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise _Dies
        return real(*args)

    monkeypatch.setattr(holding, "_put_back_photo", dies)
    with pytest.raises(_Dies):
        put_back(small.cat, batch)
    monkeypatch.undo()
    assert len(_hidden(small)) == 1

    assert recover_interrupted(small.cat, small.lib) == []
    assert _hidden(small) == [] and small.photo("IMG.CR3") == small.photo("IMG.jpg")
    assert small.marks() == {"IMG.CR3": SET_ASIDE, "IMG.jpg": SET_ASIDE}
    plan = make_plan(small.cat, small.lib)
    done = confirm_and_move(small.cat, plan.id, plan.photo_count)
    assert done.skipped == [] and small.current() == {}
    small.write("IMG.CR3")
    for _ in range(2):
        small.scan()
        assert list(small.current()) == ["IMG.CR3"]


@pytest.mark.parametrize("by", ["recovery", "put back", "empty", "scan"])
def test_whatever_runs_next_pairs_what_was_left(
    small: HeldLibrary, tmp_path: Path, by: str
) -> None:
    small.write("z.jpg")
    small.scan()
    other = small.hold(small.photo("z.jpg"))
    _left_unpaired(small, tmp_path, ("a/IMG.CR3",), ("a/IMG.jpg",))
    assert len(_hidden(small)) == 1
    if by == "recovery":
        assert recover_interrupted(small.cat, small.lib) == []
    elif by == "put back":
        put_back(small.cat, other)
    elif by == "empty":
        empty_batch(small.cat, other, "empty", trash=FakeTrash(tmp_path / "Trash"))
    else:
        assert nothing_new(small.scan())
    assert _hidden(small) == []
    assert small.photo("a/IMG.CR3") == small.photo("a/IMG.jpg")
    assert small.marks()["a/IMG.jpg"] == NONE


def test_nothing_is_paired_without_the_drive(small: HeldLibrary, tmp_path: Path) -> None:
    _left_unpaired(small, tmp_path, ("IMG.CR3",), ("IMG.jpg",))
    before = small.rows()
    small.root.rename(tmp_path / "unplugged")
    assert recover_interrupted(small.cat, small.lib) == []
    assert small.rows() == before
    (tmp_path / "unplugged").rename(small.root)
    assert recover_interrupted(small.cat, small.lib) == []
    assert _hidden(small) == []


def test_a_plan_skips_a_photo_that_confirming_it_pairs(small: HeldLibrary, tmp_path: Path) -> None:
    """The plan listed the RAW alone. By the time it moves, the RAW and the JPEG are one photo."""
    raw = _left_unpaired(small, tmp_path, ("IMG.CR3",), ("IMG.jpg",))
    small.write("b/two.jpg")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("culler.scan.scanner.pair", lambda *_, **__: True)
        small.scan()
    two = small.photo("b/two.jpg")
    assert small.photo("IMG.CR3") == raw  # not paired yet
    plan = make_plan(small.cat, small.lib, [raw, two])
    assert [f.rel_path for p in plan.photos for f in p.files] == ["IMG.CR3", "b/two.jpg"]
    done = confirm_and_move(small.cat, plan.id, 2)
    assert done.moved == [two] and done.skipped == [Blocked(raw, Reasons.MISSING)]
    assert {"IMG.CR3", "IMG.jpg"} <= set(small.disk())


def test_a_plan_skips_a_photo_that_confirming_it_takes_a_file_from(small: HeldLibrary) -> None:
    """The plan listed a PNG and its sidecar. Recovery then returns IMG.jpg, and a sidecar that
    could belong to either belongs to none."""
    small.write("IMG.jpg")
    small.scan()
    batch = small.hold(small.photo("IMG.jpg"))
    small.write("IMG.png", "IMG.xmp")
    small.scan()
    png = small.photo("IMG.png")
    small.back_by_hand(batch, "IMG.jpg")
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving'")
    plan = make_plan(small.cat, small.lib, [png])
    assert [f.rel_path for p in plan.photos for f in p.files] == ["IMG.png", "IMG.xmp"]
    disk = small.disk()
    done = confirm_and_move(small.cat, plan.id, 1)
    assert done.moved == [] and done.skipped == [Blocked(png, Reasons.MISSING)]
    assert small.disk() == disk


def test_an_unpaired_photo_whose_file_is_gone_leaves_the_screen(
    small: HeldLibrary, tmp_path: Path
) -> None:
    """A held photo has its folder and key, which must not count for the one that came back."""
    small.write("IMG.jpg")
    small.scan()
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    small.write("IMG.CR3", "IMG.xmp")
    small.scan()
    raw = small.photo("IMG.CR3")
    second = small.hold(raw)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(holding, "pair", lambda *_, **__: False)
        assert put_back(small.cat, batch).restored == [photo]
    small.take_away(tmp_path, "IMG.jpg")
    small.write("IMG.xmp")
    for _ in range(2):
        small.scan()
        assert small.current() == {} and photo_gone(small, photo)
        assert browse.photos_page(small.cat.conn, small.lib, limit=9).photos == ()
    assert small.in_batch(second) == [raw]


def test_pairing_loses_nothing_in_a_folder_that_cant_be_read(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, batch = _hold_and_take(small, ("a/IMG.CR3",), ("a/IMG.jpg",))
    _die_before_pairing(monkeypatch, holding)
    with pytest.raises(_Dies):
        put_back(small.cat, batch)
    monkeypatch.undo()
    recover_interrupted(small.cat, small.lib)
    before, real = small.current(), os.scandir

    def scandir(path: str) -> Any:
        if Path(path).name == "a":
            raise PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return real(path)

    monkeypatch.setattr(os, "scandir", scandir)
    assert small.scan().missing == 0
    assert small.current().keys() == before.keys()
    monkeypatch.undo()
    small.scan()
    assert small.photo("a/IMG.CR3") == small.photo("a/IMG.jpg")
