"""SAFETY.md step 2 (confirm and move): every confirm-time rule, the journal and recovery."""

from __future__ import annotations

import errno
import hashlib
import os
import re
import shutil
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path, PureWindowsPath

import pytest

from culler.analyze.hashing import full_hash
from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, set_flag
from culler.group.stacks import group_library
from culler.safety import move
from culler.safety.checks import HOLDING_DIR, Blocked, Reasons
from culler.safety.move import (
    MoveResult,
    confirm_and_move,
    holding_root,
    move_no_clobber,
    recover_interrupted,
)
from culler.safety.plan import PLAN_TTL_S, PlanError, make_plan
from culler.scan.scanner import scan_library
from tests import test_safety_plan as tsp
from tests.fixtures import assert_in_temp
from tests.test_safety_plan import Lib, sidecar_photo

# The plan tests' library fixtures: a scanned, analysed, grouped copy under tmp_path.
prepared = tsp.prepared
lib = tsp.lib

SPACES = "paths/with spaces/My Photo 01.jpg"
FIXED = "20240101-000000-abcdef"


def files_of(lib: Lib, pid: int) -> list[str]:
    return [
        str(r[0])
        for r in lib.cat.conn.execute(
            "SELECT rel_path FROM files WHERE photo_id = ? ORDER BY rel_path", (pid,)
        )
    ]


def in_holding(lib: Lib, folder: str | None, rel: str) -> Path:
    assert folder is not None
    return holding_root(lib.root).joinpath(folder, *rel.split("/"))


def three(lib: Lib) -> list[int]:
    """Three photos in no stack and no copy set: a RAW+JPEG+XMP, a spaced path, a unicode one."""
    return [
        lib.photo_of(sidecar_photo(lib)),
        lib.photo_of(SPACES),
        lib.photo_of(lib.m.unicode_nfc[0]),
    ]


def planned(lib: Lib, ids: list[int]) -> str:
    plan = make_plan(lib.cat, lib.lib, ids)
    assert plan.blocked == [] and sorted(p.photo_id for p in plan.photos) == sorted(ids)
    return plan.id


def confirm(lib: Lib, plan_id: str) -> MoveResult:
    assert_in_temp(lib.root)
    count = lib.cat.conn.execute(
        "SELECT photo_count FROM removal_plans WHERE id = ?", (plan_id,)
    ).fetchone()[0]
    return confirm_and_move(lib.cat, plan_id, int(count))


def file_snapshot(root: Path, skip: set[str]) -> dict[str, tuple[int, int, bytes]]:
    """Every file (not folder) under root except `skip` and the holding area."""
    out: dict[str, tuple[int, int, bytes]] = {}
    for p in sorted(root.rglob("*")):
        rel = p.relative_to(root).as_posix()
        if rel in skip or rel.split("/")[0] == HOLDING_DIR or p.is_dir():
            continue
        st = p.lstat()
        data = str(p.readlink()).encode() if p.is_symlink() else p.read_bytes()
        out[rel] = (st.st_size, st.st_mtime_ns, hashlib.blake2b(data).digest())
    return out


def batch_state(lib: Lib, batch_id: int | None) -> str:
    assert batch_id is not None
    return str(
        lib.cat.conn.execute("SELECT state FROM batches WHERE id = ?", (batch_id,)).fetchone()[0]
    )


def held_in(lib: Lib, pid: int) -> int | None:
    row = lib.cat.conn.execute("SELECT held_batch_id FROM photos WHERE id = ?", (pid,)).fetchone()
    return None if row[0] is None else int(row[0])


def journal(lib: Lib, batch_id: int | None) -> dict[str, tuple[int, int]]:
    """batch_files of a batch: rel_path -> (photo_id, moved)."""
    assert batch_id is not None
    return {
        str(r[0]): (int(r[1]), int(r[2]))
        for r in lib.cat.conn.execute(
            "SELECT rel_path, photo_id, moved FROM batch_files WHERE batch_id = ?", (batch_id,)
        )
    }


def plan_used(lib: Lib, plan_id: str) -> bool:
    row = lib.cat.conn.execute(
        "SELECT used_at FROM removal_plans WHERE id = ?", (plan_id,)
    ).fetchone()
    return row[0] is not None


_EXTENDED = "\\\\?\\"
_EXTENDED_UNC = _EXTENDED + "UNC\\"


def _plain_str(s: str) -> str:
    """`s` without Windows' extended-length prefix: `\\\\?\\UNC\\` gives `\\\\server\\...`,
    `\\\\?\\` gives `C:\\...`. Anything else comes back as it was."""
    if s.startswith(_EXTENDED_UNC):
        return "\\\\" + s[len(_EXTENDED_UNC) :]
    if s.startswith(_EXTENDED):
        return s[len(_EXTENDED) :]
    return s


def plain(p: Path) -> Path:
    """The path as the tests name it. The product renames through `extended()`, which on
    Windows adds the extended-length prefix; the hooks compare with plain paths."""
    s = str(p)
    out = _plain_str(s)
    return p if out == s else Path(out)


def patch_rename(
    monkeypatch: pytest.MonkeyPatch, hook: Callable[[Path], BaseException | None]
) -> None:
    """Make Path.rename raise `hook(src)` when it returns an exception. The hook sees
    `src` as a plain path (G1); the real rename still gets the original paths."""
    real = Path.rename

    def fake(self: Path, target: str | os.PathLike[str]) -> Path:
        exc = hook(plain(self))
        if exc is not None:
            raise exc
        return real(self, target)

    monkeypatch.setattr(Path, "rename", fake)


def test_plain_strips_the_extended_prefix() -> None:
    """G1, on Windows path strings so it runs on every OS."""
    assert _plain_str(str(PureWindowsPath("\\\\?\\C:\\a b\\x.jpg"))) == "C:\\a b\\x.jpg"
    assert _plain_str("\\\\?\\UNC\\nas\\share\\x.jpg") == "\\\\nas\\share\\x.jpg"
    assert _plain_str("C:\\x.jpg") == "C:\\x.jpg"
    assert _plain_str("/tmp/a b/x.jpg") == "/tmp/a b/x.jpg"
    assert PureWindowsPath(_plain_str("\\\\?\\C:\\a b\\x.jpg")) == PureWindowsPath("C:/a b/x.jpg")


def test_patch_rename_fires_on_a_real_move(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """If the product's rename stops reaching the hook as a plain path, every fault test
    would pass without its fault. This one fails instead."""
    assert_in_temp(tmp_path)
    a, b = tmp_path / "a b" / "x.jpg", tmp_path / "held" / "x.jpg"
    a.parent.mkdir()
    a.write_bytes(b"x")
    seen: list[Path] = []

    def hook(src: Path) -> BaseException | None:
        seen.append(src)
        return KeyboardInterrupt() if src == a else None

    patch_rename(monkeypatch, hook)
    with pytest.raises(KeyboardInterrupt):
        move.move_no_clobber(a, b)
    monkeypatch.undo()
    assert seen == [a]
    assert a.read_bytes() == b"x" and not b.exists()


def symlink_or_skip(link: Path, target: Path, is_dir: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except OSError:
        pytest.skip("symlinks need developer mode on Windows")


def test_moves_into_holding_keeping_relative_paths(lib: Lib) -> None:
    ids = three(lib)
    rels = {pid: files_of(lib, pid) for pid in ids}
    data = {rel: lib.path(rel).read_bytes() for r in rels.values() for rel in r}
    stats = {rel: lib.path(rel).stat() for r in rels.values() for rel in r}
    plan_id = planned(lib, ids)

    result = confirm(lib, plan_id)

    assert sorted(result.moved) == sorted(ids)
    assert result.skipped == []
    assert result.folder is not None
    assert re.fullmatch(r"\d{8}-\d{6}-[0-9a-f]{6}", result.folder)
    assert len(rels[ids[0]]) == 3  # RAW, JPEG and sidecar all go
    for rel, content in data.items():
        dst = in_holding(lib, result.folder, rel)
        assert dst.read_bytes() == content
        assert dst.stat().st_mtime_ns == stats[rel].st_mtime_ns  # a rename, not a copy
        assert dst.stat().st_ino == stats[rel].st_ino
        assert not lib.path(rel).exists()
    for pid in ids:
        assert held_in(lib, pid) == result.batch_id
    assert batch_state(lib, result.batch_id) == "held"
    row = lib.cat.conn.execute(
        "SELECT folder, library_id, finished_at FROM batches WHERE id = ?", (result.batch_id,)
    ).fetchone()
    assert (row[0], row[1]) == (result.folder, lib.lib) and row[2] is not None
    assert journal(lib, result.batch_id) == {rel: (pid, 1) for pid, r in rels.items() for rel in r}
    # S2: held files keep their catalog rows and state.
    states = {
        str(r[0])
        for r in lib.cat.conn.execute(
            f"SELECT state FROM files WHERE photo_id IN ({','.join('?' * len(ids))})", ids
        )
    }
    assert states == {"present"}


def test_wrong_count_expired_reused_unknown_plan_refused(lib: Lib) -> None:
    ids = three(lib)[:2]
    plan = make_plan(lib.cat, lib.lib, ids, now=lambda: 1000.0)
    assert plan.photo_count == 2
    before = file_snapshot(lib.root, set())

    with pytest.raises(PlanError) as e:
        confirm_and_move(lib.cat, plan.id, 3, now=lambda: 1000.0)
    assert str(e.value) == "Type 2 to confirm."
    assert not plan_used(lib, plan.id)  # a wrong count leaves the plan usable

    with pytest.raises(PlanError) as e:
        confirm_and_move(lib.cat, plan.id, 2, now=lambda: 1000.0 + PLAN_TTL_S + 1)
    assert str(e.value) == "This plan has expired. Make a new one."
    assert not plan_used(lib, plan.id)

    with pytest.raises(PlanError) as e:
        confirm_and_move(lib.cat, "no-such-plan", 2, now=lambda: 1000.0)
    assert str(e.value) == "No such plan."
    assert file_snapshot(lib.root, set()) == before

    result = confirm_and_move(lib.cat, plan.id, 2, now=lambda: 1000.0 + PLAN_TTL_S)
    assert sorted(result.moved) == sorted(ids)

    with pytest.raises(PlanError) as e:
        confirm_and_move(lib.cat, plan.id, 2, now=lambda: 1000.0 + 1)
    assert str(e.value) == "This plan was already used."
    assert lib.cat.conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 1


def test_same_plan_confirmed_concurrently_moves_once(lib: Lib) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    barrier = threading.Barrier(2)
    results: list[MoveResult] = []
    errors: list[BaseException] = []

    def run(cat: Catalog) -> None:
        barrier.wait()
        try:
            results.append(confirm_and_move(cat, plan_id, len(ids)))
        except BaseException as exc:
            errors.append(exc)

    other = Catalog(lib.cat.path)  # a second Catalog on the same file, as a second app would
    try:
        threads = [
            threading.Thread(target=run, args=(lib.cat,)),
            threading.Thread(target=run, args=(other,)),
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
    finally:
        other.close()
    assert len(results) == 1 and len(errors) == 1, (results, errors)
    assert isinstance(errors[0], PlanError)
    assert str(errors[0]) == "This plan was already used."
    assert sorted(results[0].moved) == sorted(ids)
    assert lib.cat.conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 1


def test_same_plan_racing_past_the_checks_still_moves_once(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both confirms pass the read-only checks before either claims: the claim decides."""
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    barrier = threading.Barrier(2, timeout=10)
    real_check = move._check_plan

    def check_then_wait(cat: Catalog, pid: str, typed: int, at: float) -> int:
        out = real_check(cat, pid, typed, at)
        barrier.wait()
        return out

    monkeypatch.setattr(move, "_check_plan", check_then_wait)
    results: list[MoveResult] = []
    errors: list[BaseException] = []

    def run() -> None:
        try:
            results.append(confirm_and_move(lib.cat, plan_id, len(ids)))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert len(results) == 1 and len(errors) == 1, (results, errors)
    assert str(errors[0]) == "This plan was already used."
    assert sorted(results[0].moved) == sorted(ids)
    assert lib.cat.conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 1


def test_two_plans_confirmed_at_once_dont_disturb_each_other(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second confirm must not "recover" a batch that is still being moved."""
    assert_in_temp(lib.root)
    a, b = lib.photo_of(SPACES), lib.photo_of(lib.m.unicode_nfc[0])
    plan_a, plan_b = planned(lib, [a]), planned(lib, [b])
    started = threading.Event()

    def slow(src: Path) -> BaseException | None:
        if src == lib.path(SPACES):
            started.set()
            time.sleep(0.5)
        return None

    patch_rename(monkeypatch, slow)
    results: dict[str, MoveResult] = {}

    def run_a() -> None:
        results["a"] = confirm_and_move(lib.cat, plan_a, 1)

    t = threading.Thread(target=run_a)
    t.start()
    assert started.wait(10)
    results["b"] = confirm_and_move(lib.cat, plan_b, 1)
    t.join(60)
    ra, rb = results["a"], results["b"]
    assert ra.moved == [a] and rb.moved == [b]
    assert held_in(lib, a) == ra.batch_id and held_in(lib, b) == rb.batch_id
    assert batch_state(lib, ra.batch_id) == batch_state(lib, rb.batch_id) == "held"
    assert journal(lib, ra.batch_id) == {SPACES: (a, 1)}
    assert in_holding(lib, ra.folder, SPACES).is_file()


def test_file_edited_after_plan_is_skipped(lib: Lib) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    raw = lib.path("sidecars/IMG_0010.CR3")
    st = raw.stat()
    os.utime(raw, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))  # same size, newer
    with lib.path(SPACES).open("ab") as f:
        f.write(b"\0")

    result = confirm(lib, plan_id)

    assert result.skipped == sorted(
        [Blocked(ids[0], Reasons.CHANGED), Blocked(ids[1], Reasons.CHANGED)],
        key=lambda b: b.photo_id,
    )  # in photo order
    assert result.moved == [ids[2]]
    assert raw.is_file() and lib.path(SPACES).is_file()
    assert held_in(lib, ids[0]) is None and held_in(lib, ids[1]) is None
    assert set(journal(lib, result.batch_id)) == {lib.m.unicode_nfc[0]}
    # The plan was used up even though photos were skipped.
    with pytest.raises(PlanError, match="already used"):
        confirm(lib, plan_id)


def test_file_swapped_for_symlink_after_plan_is_skipped(lib: Lib, tmp_path: Path) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    real = tmp_path / "elsewhere.jpg"
    assert_in_temp(real)
    lib.path(SPACES).rename(real)
    symlink_or_skip(lib.path(SPACES), real)
    content = real.read_bytes()

    result = confirm(lib, plan_id)

    assert result.skipped == [Blocked(ids[1], Reasons.LINK)]
    assert sorted(result.moved) == sorted([ids[0], ids[2]])
    assert lib.path(SPACES).is_symlink() and real.read_bytes() == content
    assert not in_holding(lib, result.folder, SPACES).exists()


def test_folder_swapped_for_symlink_to_outside_after_plan_is_skipped(
    lib: Lib, tmp_path: Path
) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    away = tmp_path / "away"
    assert_in_temp(away)
    lib.path("paths/with spaces").rename(away)
    symlink_or_skip(lib.path("paths/with spaces"), away, is_dir=True)
    outside_before = file_snapshot(away, set())
    assert outside_before

    result = confirm(lib, plan_id)

    assert result.skipped == [Blocked(ids[1], Reasons.LINK)]
    assert sorted(result.moved) == sorted([ids[0], ids[2]])
    assert file_snapshot(away, set()) == outside_before
    assert not in_holding(lib, result.folder, SPACES).exists()


def test_copy_rehash_mismatch_skips_photo(lib: Lib) -> None:
    assert_in_temp(lib.root)
    keeper_rel, backup_rel, _ = lib.m.copy_sets[0].files
    keeper, backup = lib.photo_of(keeper_rel), lib.photo_of(backup_rel)
    plan_id = planned(lib, [backup])
    # Change the stayer's bytes but not its size or modified time.
    path = lib.path(keeper_rel)
    st = path.stat()
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    assert path.stat().st_size == st.st_size and path.stat().st_mtime_ns == st.st_mtime_ns

    result = confirm(lib, plan_id)

    assert result.skipped == [Blocked(backup, Reasons.COPY_MISMATCH)]
    assert result.moved == []
    assert lib.path(backup_rel).is_file() and held_in(lib, backup) is None
    assert held_in(lib, keeper) is None
    assert result.batch_id is None  # nothing moved: no batch
    assert Reasons.COPY_MISMATCH == "Its copy no longer matches it byte for byte."


NO_PERMISSIONS = pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)


@NO_PERMISSIONS
def test_unreadable_copy_has_its_own_reason(lib: Lib) -> None:
    """The copy that stays can't be read again: not readable, not "no longer matches"."""
    assert_in_temp(lib.root)
    keeper_rel, backup_rel, _ = lib.m.copy_sets[0].files
    backup = lib.photo_of(backup_rel)
    plan_id = planned(lib, [backup])
    path = lib.path(keeper_rel)
    path.chmod(0)
    try:
        result = confirm(lib, plan_id)
    finally:
        path.chmod(0o644)

    assert result.skipped == [Blocked(backup, Reasons.NO_ACCESS)]
    assert result.moved == [] and result.batch_id is None
    assert lib.path(backup_rel).is_file() and held_in(lib, backup) is None


def test_copy_that_matches_moves(lib: Lib) -> None:
    """The keeper is the stayer even when it is not the lowest id; matching bytes move."""
    assert_in_temp(lib.root)
    _, backup_rel, old_rel = lib.m.copy_sets[0].files
    backup, old = lib.photo_of(backup_rel), lib.photo_of(old_rel)
    plan_id = planned(lib, [backup, old])
    result = confirm(lib, plan_id)
    assert sorted(result.moved) == sorted([backup, old]) and result.skipped == []


def test_no_copy_would_stay_skips_photo(lib: Lib) -> None:
    assert_in_temp(lib.root)
    phone_rel, backup_rel = lib.m.copy_sets[1].files
    phone, backup = lib.photo_of(phone_rel), lib.photo_of(backup_rel)
    other = lib.photo_of(SPACES)
    plan_id = planned(lib, [backup])
    # The stack keeps another photo, but the only other copy is now in the holding area.
    with lib.cat.write() as conn:
        sid = conn.execute(
            "SELECT stack_id FROM stack_members WHERE photo_id = ?", (backup,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO stack_members (stack_id, photo_id, score) VALUES (?, ?, 0.0)",
            (sid, other),
        )
    lib.hold(phone)

    result = confirm(lib, plan_id)

    assert result.skipped == [Blocked(backup, Reasons.NO_COPY_STAYS)]
    assert result.moved == [] and lib.path(backup_rel).is_file()
    assert Reasons.NO_COPY_STAYS == "None of its copies would stay."


def test_copy_in_the_same_batch_is_not_a_stayer(lib: Lib) -> None:
    assert_in_temp(lib.root)
    keeper_rel, backup_rel, old_rel = lib.m.copy_sets[0].files
    keeper, backup, old = (lib.photo_of(r) for r in (keeper_rel, backup_rel, old_rel))
    plan_id = planned(lib, [keeper, backup])
    lib.hold(old)  # after the plan: the stack rule still sees nothing left at confirm
    with lib.cat.write() as conn:
        sid = conn.execute(
            "SELECT stack_id FROM stack_members WHERE photo_id = ?", (keeper,)
        ).fetchone()[0]
        conn.execute(
            "INSERT INTO stack_members (stack_id, photo_id, score) VALUES (?, ?, 0.0)",
            (sid, lib.photo_of(SPACES)),
        )
    result = confirm(lib, plan_id)
    assert sorted(result.skipped, key=lambda b: b.photo_id) == sorted(
        [Blocked(keeper, Reasons.NO_COPY_STAYS), Blocked(backup, Reasons.NO_COPY_STAYS)],
        key=lambda b: b.photo_id,
    )
    assert result.moved == []


def test_one_failure_skips_that_photo_only(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    patch_rename(
        monkeypatch,
        lambda src: (
            PermissionError(errno.EACCES, os.strerror(errno.EACCES))
            if src == lib.path(SPACES)
            else None
        ),
    )

    result = confirm(lib, plan_id)

    assert result.skipped == [
        Blocked(ids[1], f"Couldn't move it ({os.strerror(errno.EACCES)}). Nothing of it was moved.")
    ]
    assert sorted(result.moved) == sorted([ids[0], ids[2]])
    assert lib.path(SPACES).is_file() and held_in(lib, ids[1]) is None
    assert SPACES not in journal(lib, result.batch_id)
    assert batch_state(lib, result.batch_id) == "held"


def test_failed_second_file_puts_first_back(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> None:
    """A subfolder on another disk: the rename fails with EXDEV. Never copy-then-delete."""
    assert_in_temp(lib.root)
    ids = three(lib)
    pid = ids[0]
    first, second, third = files_of(lib, pid)
    data = {r: lib.path(r).read_bytes() for r in (first, second, third)}
    plan_id = planned(lib, ids)
    patch_rename(
        monkeypatch,
        lambda src: (
            OSError(errno.EXDEV, os.strerror(errno.EXDEV)) if src == lib.path(second) else None
        ),
    )

    result = confirm(lib, plan_id)

    assert result.skipped == [
        Blocked(pid, f"Couldn't move it ({os.strerror(errno.EXDEV)}). Nothing of it was moved.")
    ]
    assert sorted(result.moved) == sorted(ids[1:])
    for rel, content in data.items():
        assert lib.path(rel).read_bytes() == content
        assert not in_holding(lib, result.folder, rel).exists()
    assert held_in(lib, pid) is None
    assert set(journal(lib, result.batch_id)) == {SPACES, lib.m.unicode_nfc[0]}


def test_never_overwrites_in_holding(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    monkeypatch.setattr(move, "new_batch_folder", lambda now: FIXED)
    there = in_holding(lib, FIXED, SPACES)
    there.parent.mkdir(parents=True)
    there.write_bytes(b"already here")
    original = lib.path(SPACES).read_bytes()

    result = confirm(lib, plan_id)

    assert result.folder == FIXED
    assert result.skipped == [
        Blocked(ids[1], f"Couldn't move it ({os.strerror(errno.EEXIST)}). Nothing of it was moved.")
    ]
    assert there.read_bytes() == b"already here"
    assert lib.path(SPACES).read_bytes() == original
    assert sorted(result.moved) == sorted([ids[0], ids[2]])


def test_move_no_clobber(tmp_path: Path) -> None:
    assert_in_temp(tmp_path)
    src = tmp_path / "a.jpg"
    src.write_bytes(b"a")
    taken = tmp_path / "out" / "taken.jpg"
    taken.parent.mkdir()
    taken.write_bytes(b"b")
    with pytest.raises(FileExistsError):
        move_no_clobber(src, taken)
    assert taken.read_bytes() == b"b" and src.read_bytes() == b"a"
    dangling = tmp_path / "out" / "dangling.jpg"
    try:
        dangling.symlink_to(tmp_path / "nowhere")
    except OSError:
        pass
    else:
        with pytest.raises(FileExistsError):
            move_no_clobber(src, dangling)
        assert dangling.is_symlink() and src.is_file()
    dst = tmp_path / "new" / "deep" / "a.jpg"
    move_no_clobber(src, dst)
    assert dst.read_bytes() == b"a" and not src.exists()


@pytest.mark.parametrize("which", ["holding", "batch"])
def test_holding_folder_symlink_refused(
    lib: Lib, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, which: str
) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    outside = tmp_path / "outside"
    assert_in_temp(outside)
    outside.mkdir()
    (outside / "theirs.txt").write_bytes(b"not ours")
    monkeypatch.setattr(move, "new_batch_folder", lambda now: FIXED)
    if which == "holding":
        hold = holding_root(lib.root)
        assert_in_temp(hold)
        shutil.rmtree(hold)  # the synthetic library ships one; swap it for a link
        symlink_or_skip(hold, outside, is_dir=True)
    else:
        holding_root(lib.root).mkdir(exist_ok=True)
        symlink_or_skip(holding_root(lib.root) / FIXED, outside, is_dir=True)
    library_before = file_snapshot(lib.root, set())
    outside_before = file_snapshot(outside, set())
    listing = sorted(p.name for p in outside.iterdir())

    with pytest.raises(PlanError) as e:
        confirm(lib, plan_id)

    assert str(e.value) == "Culler couldn't set up the Holding area safely. Nothing was moved."
    assert file_snapshot(lib.root, set()) == library_before
    assert file_snapshot(outside, set()) == outside_before
    assert sorted(p.name for p in outside.iterdir()) == listing
    assert all(held_in(lib, pid) is None for pid in ids)
    assert lib.cat.conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
    assert plan_used(lib, plan_id)  # claimed before the checks; single use


def _interrupted(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, stop_at: int = 1
) -> tuple[int, int, int, list[str]]:
    """Confirm two photos and stop the process on file `stop_at` of the second photo.

    Returns (batch id, first photo, second photo, second photo's files).
    """
    a = lib.photo_of(SPACES)
    b = lib.photo_of(sidecar_photo(lib))
    first, second = sorted([a, b])
    rels = files_of(lib, second)
    assert len(rels) > stop_at
    plan_id = planned(lib, [first, second])
    stop = lib.path(rels[stop_at])
    patch_rename(monkeypatch, lambda src: KeyboardInterrupt() if src == stop else None)
    with pytest.raises(KeyboardInterrupt):
        confirm(lib, plan_id)
    monkeypatch.undo()
    row = lib.cat.conn.execute("SELECT id, state FROM batches").fetchone()
    return int(row[0]), first, second, rels


def test_journal_before_and_after(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> None:
    assert_in_temp(lib.root)
    batch, first, second, rels = _interrupted(lib, monkeypatch)
    folder = str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )
    # Journal "before": the batch is moving and lists every planned file.
    assert batch_state(lib, batch) == "moving"
    first_rels = files_of(lib, first)
    assert journal(lib, batch) == {
        **{r: (first, 1) for r in first_rels},
        **{r: (second, 0) for r in rels},
    }
    assert held_in(lib, first) == batch and held_in(lib, second) is None
    assert in_holding(lib, folder, rels[0]).is_file()  # half-moved
    assert lib.path(rels[1]).is_file()

    recover_interrupted(lib.cat, lib.lib)

    assert batch_state(lib, batch) == "held"
    assert held_in(lib, first) == batch and held_in(lib, second) is None
    for r in rels:
        assert lib.path(r).is_file() and not in_holding(lib, folder, r).exists()
    for r in first_rels:
        assert in_holding(lib, folder, r).is_file() and not lib.path(r).exists()
    assert journal(lib, batch) == {r: (first, 1) for r in first_rels}
    finished = lib.cat.conn.execute("SELECT finished_at FROM batches WHERE id = ?", (batch,))
    assert finished.fetchone()[0] is not None


def test_recover_counts_a_fully_moved_photo_as_held(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The app died after the last rename of a photo but before the catalog said so."""
    assert_in_temp(lib.root)
    batch, first, second, rels = _interrupted(lib, monkeypatch)
    folder = str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )
    for r in rels[1:]:
        lib.path(r).rename(in_holding(lib, folder, r))
    recover_interrupted(lib.cat, lib.lib)
    assert held_in(lib, second) == batch and held_in(lib, first) == batch
    assert {v for v in journal(lib, batch).values()} == {(first, 1), (second, 1)}
    assert batch_state(lib, batch) == "held"


def test_recover_leaves_a_file_in_holding_when_its_place_is_taken(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert_in_temp(lib.root)
    batch, _, second, rels = _interrupted(lib, monkeypatch)
    folder = str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )
    held_bytes = in_holding(lib, folder, rels[0]).read_bytes()
    lib.path(rels[0]).write_bytes(b"a new file with the same name")
    recover_interrupted(lib.cat, lib.lib)
    # Nothing is lost or overwritten: the photo counts as held, its moved file stays put.
    assert in_holding(lib, folder, rels[0]).read_bytes() == held_bytes
    assert lib.path(rels[0]).read_bytes() == b"a new file with the same name"
    assert held_in(lib, second) == batch
    # P6: a held photo has every file in holding, so the rest of it is moved forward.
    for r in rels[1:]:
        assert in_holding(lib, folder, r).is_file() and not lib.path(r).exists()
    assert {journal(lib, batch)[r] for r in rels} == {(second, 1)}
    assert batch_state(lib, batch) == "held"


def test_recover_with_nothing_held_marks_the_batch_restored(lib: Lib) -> None:
    assert_in_temp(lib.root)
    (holding_root(lib.root) / FIXED).mkdir(parents=True, exist_ok=True)
    pid = lib.photo_of(SPACES)
    with lib.cat.write() as conn:
        cur = conn.execute(
            "INSERT INTO batches (library_id, folder, created_at, state) "
            "VALUES (?, ?, 1.0, 'moving')",
            (lib.lib, FIXED),
        )
        f = conn.execute("SELECT id, size, mtime_ns FROM files WHERE photo_id = ?", (pid,))
        fid, size, mtime = f.fetchone()
        conn.execute(
            "INSERT INTO batch_files (batch_id, photo_id, file_id, rel_path, size, mtime_ns) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (cur.lastrowid, pid, fid, SPACES, size, mtime),
        )
        batch = int(cur.lastrowid or 0)
    recover_interrupted(lib.cat, lib.lib)
    assert batch_state(lib, batch) == "restored"
    assert journal(lib, batch) == {} and lib.path(SPACES).is_file()


def test_confirm_recovers_an_interrupted_batch_first(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert_in_temp(lib.root)
    batch, _, second, rels = _interrupted(lib, monkeypatch)
    result = confirm(lib, planned(lib, [lib.photo_of(lib.m.unicode_nfc[0])]))
    assert result.batch_id != batch
    assert batch_state(lib, batch) == "held"
    assert all(lib.path(r).is_file() for r in rels) and held_in(lib, second) is None


def test_untouched_files_untouched(lib: Lib) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    moving = {r for pid in ids for r in files_of(lib, pid)}
    before = file_snapshot(lib.root, moving)
    result = confirm(lib, planned(lib, ids))
    assert sorted(result.moved) == sorted(ids)
    assert file_snapshot(lib.root, moving) == before
    assert result.folder is not None
    holding = holding_root(lib.root) / result.folder
    in_hold = {p.relative_to(holding).as_posix() for p in holding.rglob("*") if p.is_file()}
    assert in_hold == moving  # nothing else (no orphan sidecar) went in


def test_last_in_stack_is_checked_again(lib: Lib) -> None:
    """Other frames were held after the plan: the stack would be left empty at confirm."""
    assert_in_temp(lib.root)
    burst = lib.m.bursts[2]
    frames = [lib.photo_of(f) for f in burst.frames]
    pick = lib.photo_of(burst.pick)
    plan_id = planned(lib, [pick])
    for f in frames:
        if f != pick:
            lib.hold(f)
    result = confirm(lib, plan_id)
    assert result.skipped == [Blocked(pick, Reasons.LAST_IN_STACK)]
    assert result.moved == [] and held_in(lib, pick) is None


def test_stayer_is_the_keeper_first(lib: Lib) -> None:
    """The copy-set keeper is re-hashed even when another copy has a lower id."""
    assert_in_temp(lib.root)
    first_rel, backup_rel, old_rel = lib.m.copy_sets[0].files
    first, backup, old = (lib.photo_of(r) for r in (first_rel, backup_rel, old_rel))
    assert first < backup < old
    with lib.cat.write() as conn:
        conn.execute(
            "UPDATE copy_sets SET keeper_photo_id = ? WHERE id = "
            "(SELECT copy_set_id FROM copy_members WHERE photo_id = ?)",
            (old, old),
        )
    plan_id = planned(lib, [backup])
    path = lib.path(old_rel)
    st = path.stat()
    data = bytearray(path.read_bytes())
    data[len(data) // 2] ^= 0xFF
    path.write_bytes(bytes(data))
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns))
    result = confirm(lib, plan_id)
    assert result.skipped == [Blocked(backup, Reasons.COPY_MISMATCH)]


def test_recover_leaves_a_batch_alone_when_holding_is_a_link(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert_in_temp(lib.root)
    batch, first, second, _ = _interrupted(lib, monkeypatch)
    hold = holding_root(lib.root)
    away = tmp_path / "away-holding"
    assert_in_temp(away)
    hold.rename(away)
    symlink_or_skip(hold, away, is_dir=True)
    before = journal(lib, batch)
    recover_interrupted(lib.cat, lib.lib)
    assert batch_state(lib, batch) == "moving"  # not guessed at
    assert journal(lib, batch) == before
    assert held_in(lib, first) == batch and held_in(lib, second) is None


def test_recover_puts_back_all_or_nothing_of_a_photo(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two files reached holding; the second one's place is taken. Neither goes back;
    the third is moved forward so the held photo is whole (P6)."""
    assert_in_temp(lib.root)
    batch, _, second, rels = _interrupted(lib, monkeypatch, stop_at=2)
    folder = str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )
    assert in_holding(lib, folder, rels[0]).is_file() and in_holding(lib, folder, rels[1]).is_file()
    lib.path(rels[1]).write_bytes(b"taken")
    recover_interrupted(lib.cat, lib.lib)
    assert in_holding(lib, folder, rels[0]).is_file() and not lib.path(rels[0]).exists()
    assert lib.path(rels[1]).read_bytes() == b"taken"
    assert held_in(lib, second) == batch
    assert in_holding(lib, folder, rels[2]).is_file() and not lib.path(rels[2]).exists()
    assert {journal(lib, batch)[r] for r in rels} == {(second, 1)}


def test_failed_put_back_stops_the_batch_for_recovery(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rename fails and so does renaming the first file back: stop, leave it `moving`."""
    assert_in_temp(lib.root)
    pid = lib.photo_of(sidecar_photo(lib))  # RAW + JPEG + XMP
    before = lib.photo_of(lib.m.unicode_nfc[0])
    after = int(
        lib.cat.conn.execute(
            "SELECT id FROM photos WHERE id > ? AND status = 'present' "
            "AND id NOT IN (SELECT photo_id FROM stack_members) "
            "AND id NOT IN (SELECT photo_id FROM copy_members) ORDER BY id LIMIT 1",
            (pid,),
        ).fetchone()[0]
    )
    assert before < pid < after
    ids = [before, pid, after]
    first, second, _ = files_of(lib, pid)
    plan_id = planned(lib, ids)
    hold = holding_root(lib.root)

    def hook(src: Path) -> BaseException | None:
        if src == lib.path(second):
            return OSError(errno.EXDEV, os.strerror(errno.EXDEV))
        if src.is_relative_to(hold) and src.name == lib.path(first).name:
            return PermissionError(errno.EACCES, os.strerror(errno.EACCES))
        return None

    patch_rename(monkeypatch, hook)
    with pytest.raises(PermissionError):
        confirm(lib, plan_id)
    monkeypatch.undo()
    batch, folder = lib.cat.conn.execute("SELECT id, folder FROM batches").fetchone()
    assert batch_state(lib, batch) == "moving"
    assert held_in(lib, before) == batch and held_in(lib, pid) is None
    assert held_in(lib, after) is None  # processing stopped
    assert all(lib.path(r).is_file() for r in files_of(lib, after))
    assert in_holding(lib, folder, first).is_file()  # stuck half-moved

    recover_interrupted(lib.cat, lib.lib)
    assert batch_state(lib, batch) == "held"
    assert held_in(lib, before) == batch and held_in(lib, pid) is None
    assert all(lib.path(r).is_file() for r in files_of(lib, pid))
    assert set(journal(lib, batch)) == set(files_of(lib, before))


def _folder_of(lib: Lib, batch: int) -> str:
    return str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )


def _held_ids(lib: Lib) -> dict[int, int | None]:
    return {
        int(r[0]): (None if r[1] is None else int(r[1]))
        for r in lib.cat.conn.execute("SELECT id, held_batch_id FROM photos")
    }


@pytest.mark.parametrize("how", ["batch folder deleted", "batch folder renamed", "library moved"])
def test_recover_never_forgets_when_the_library_is_unreachable(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, how: str
) -> None:
    """A drive unplugged or a folder renamed: recovery changes nothing and waits."""
    assert_in_temp(lib.root)
    batch, first, second, _ = _interrupted(lib, monkeypatch)
    batch_dir = holding_root(lib.root) / _folder_of(lib, batch)
    assert_in_temp(batch_dir)
    if how == "batch folder deleted":
        shutil.rmtree(batch_dir)
    elif how == "batch folder renamed":
        batch_dir.rename(batch_dir.with_name("renamed"))
    else:
        lib.root.rename(tmp_path / "Photos elsewhere")
    before_journal, before_held = journal(lib, batch), _held_ids(lib)

    unresolved = recover_interrupted(lib.cat, lib.lib)

    assert journal(lib, batch) == before_journal
    assert _held_ids(lib) == before_held
    assert held_in(lib, first) == batch
    assert batch_state(lib, batch) == "moving"
    assert sorted(unresolved) == sorted([first, second])


def test_recover_waits_when_a_file_is_in_neither_place(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert_in_temp(lib.root)
    batch, first, second, rels = _interrupted(lib, monkeypatch)
    folder = _folder_of(lib, batch)
    lib.path(rels[1]).unlink()  # neither at its original path nor in holding
    before = journal(lib, batch)

    unresolved = recover_interrupted(lib.cat, lib.lib)

    assert unresolved == [second]
    assert {r: v for r, v in journal(lib, batch).items() if v[0] == second} == {
        r: v for r, v in before.items() if v[0] == second
    }
    assert held_in(lib, second) is None and held_in(lib, first) == batch
    assert in_holding(lib, folder, rels[0]).is_file()  # not guessed back
    assert lib.path(rels[2]).is_file()
    assert batch_state(lib, batch) == "moving"


def test_recover_rolls_a_failed_put_back_into_holding(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P6: if putting a file back fails partway, the ones returned go back into holding."""
    assert_in_temp(lib.root)
    batch, _, second, rels = _interrupted(lib, monkeypatch, stop_at=2)
    folder = _folder_of(lib, batch)
    stuck = in_holding(lib, folder, rels[1])
    patch_rename(
        monkeypatch,
        lambda src: (
            PermissionError(errno.EACCES, os.strerror(errno.EACCES)) if src == stuck else None
        ),
    )

    recover_interrupted(lib.cat, lib.lib)

    for r in rels:
        assert in_holding(lib, folder, r).is_file() and not lib.path(r).exists()
    assert held_in(lib, second) == batch
    assert {journal(lib, batch)[r] for r in rels} == {(second, 1)}
    assert batch_state(lib, batch) == "held"


def _swap_for_link(folder: Path, away: Path) -> None:
    assert_in_temp(folder)
    assert_in_temp(away)
    folder.rename(away)
    symlink_or_skip(folder, away, is_dir=True)


def test_folder_swapped_for_link_just_before_its_rename_is_skipped(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The swap lands after the re-checks (here: while copies are being re-hashed)."""
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    away = tmp_path / "away"
    real_copy_reason = move._copy_reason
    snap: dict[str, dict[str, tuple[int, int, bytes]]] = {}

    def swap_then_check(*args: object, **kwargs: object) -> str | None:
        if not snap:
            _swap_for_link(lib.path("paths/with spaces"), away)
            snap["away"] = file_snapshot(away, set())
        return real_copy_reason(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(move, "_copy_reason", swap_then_check)

    result = confirm(lib, plan_id)

    assert result.skipped == [Blocked(ids[1], Reasons.LINK)]
    assert sorted(result.moved) == sorted([ids[0], ids[2]])
    assert file_snapshot(away, set()) == snap["away"]
    assert not in_holding(lib, result.folder, SPACES).exists()
    assert held_in(lib, ids[1]) is None and SPACES not in journal(lib, result.batch_id)


def test_file_edited_just_before_its_rename_is_skipped(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    real_copy_reason = move._copy_reason
    done: list[bool] = []

    def edit_then_check(*args: object, **kwargs: object) -> str | None:
        if not done:
            with lib.path(SPACES).open("ab") as f:
                f.write(b"\0")
            done.append(True)
        return real_copy_reason(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(move, "_copy_reason", edit_then_check)

    result = confirm(lib, plan_id)

    assert result.skipped == [Blocked(ids[1], Reasons.CHANGED)]
    assert lib.path(SPACES).is_file() and not in_holding(lib, result.folder, SPACES).exists()


def test_second_file_changed_mid_photo_puts_the_first_back(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The check runs before every file, not once per photo."""
    assert_in_temp(lib.root)
    ids = three(lib)
    pid = ids[0]
    first, second, third = files_of(lib, pid)
    plan_id = planned(lib, ids)

    def edit_second(src: Path) -> BaseException | None:
        if src == lib.path(first):
            with lib.path(second).open("ab") as f:
                f.write(b"\0")
        return None

    patch_rename(monkeypatch, edit_second)
    result = confirm(lib, plan_id)
    assert result.skipped == [Blocked(pid, Reasons.CHANGED)]
    for r in (first, second, third):
        assert lib.path(r).is_file() and not in_holding(lib, result.folder, r).exists()


def test_batch_folder_swapped_for_link_before_a_rename_moves_nothing_out(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    monkeypatch.setattr(move, "new_batch_folder", lambda now: FIXED)
    outside = tmp_path / "outside"
    real_move_photo = move._move_photo
    swapped: list[bool] = []

    def swap_then_move(*args: object, **kwargs: object) -> str | None:
        if not swapped:
            _swap_for_link(holding_root(lib.root) / FIXED, outside)
            swapped.append(True)
        return real_move_photo(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(move, "_move_photo", swap_then_move)
    before = file_snapshot(lib.root, set())

    result = confirm(lib, plan_id)

    assert result.moved == []
    assert {b.reason for b in result.skipped} == {Reasons.LINK}
    assert list(outside.iterdir()) == []
    assert file_snapshot(lib.root, set()) == before


def test_put_back_never_follows_a_folder_turned_link(
    lib: Lib, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Mid-photo, its folder becomes a link to outside and a rename fails: the moved file
    is not "put back" through the link. The batch waits for recovery instead."""
    assert_in_temp(lib.root)
    pid = lib.photo_of(sidecar_photo(lib))
    first, second, _ = files_of(lib, pid)
    plan_id = planned(lib, [pid])
    away = tmp_path / "away"

    def swap_and_fail(src: Path) -> BaseException | None:
        if src == lib.path(second):
            _swap_for_link(lib.path("sidecars"), away)
            return OSError(errno.EXDEV, os.strerror(errno.EXDEV))
        return None

    patch_rename(monkeypatch, swap_and_fail)
    listing = sorted(p.name for p in lib.path("sidecars").iterdir())
    with pytest.raises(move.NeedsRecovery):
        confirm(lib, plan_id)
    monkeypatch.undo()
    # Only the first file left (into holding); nothing came out through the link.
    assert sorted(p.name for p in away.iterdir()) == [
        n for n in listing if n != lib.path(first).name
    ]
    batch = int(lib.cat.conn.execute("SELECT id FROM batches").fetchone()[0])
    assert in_holding(lib, _folder_of(lib, batch), first).is_file()
    assert batch_state(lib, batch) == "moving"
    assert recover_interrupted(lib.cat, lib.lib) == [pid]  # its folder is a link: wait
    assert batch_state(lib, batch) == "moving"


def test_recover_doesnt_move_a_changed_file_forward(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The held file's place is taken and the rest of the photo changed: wait, don't guess."""
    assert_in_temp(lib.root)
    batch, _, second, rels = _interrupted(lib, monkeypatch)
    folder = _folder_of(lib, batch)
    lib.path(rels[0]).write_bytes(b"a new file with the same name")
    with lib.path(rels[1]).open("ab") as f:
        f.write(b"\0")
    assert recover_interrupted(lib.cat, lib.lib) == [second]
    assert lib.path(rels[1]).is_file() and not in_holding(lib, folder, rels[1]).exists()
    assert in_holding(lib, folder, rels[0]).is_file()
    assert batch_state(lib, batch) == "moving" and held_in(lib, second) is None


def test_marked_keep_or_held_after_plan_is_skipped(lib: Lib) -> None:
    assert_in_temp(lib.root)
    ids = three(lib)
    plan_id = planned(lib, ids)
    set_flag(lib.cat, [ids[0]], KEEP)
    lib.hold(ids[1])
    result = confirm(lib, plan_id)
    assert result.skipped == sorted(
        [Blocked(ids[0], Reasons.KEPT), Blocked(ids[1], Reasons.HELD)], key=lambda b: b.photo_id
    )
    assert result.moved == [ids[2]]
    assert all(lib.path(r).is_file() for p in ids[:2] for r in files_of(lib, p))


def _jpeg_alone_copy(lib: Lib) -> tuple[int, int, list[str]]:
    """Photo A is the RAW+JPEG+XMP of sidecars/IMG_0010; photo B is the same JPEG alone,
    copied elsewhere. They share one file's bytes, so they form a copy set."""
    assert_in_temp(lib.root)
    a_rel = sidecar_photo(lib)
    b_rel = "elsewhere/IMG_0010 copy.JPG"
    lib.path(b_rel).parent.mkdir(parents=True)
    shutil.copy2(lib.path(a_rel), lib.path(b_rel))
    scan_library(lib.cat, lib.lib)
    analyze_library(lib.cat, lib.lib, workers=0)
    group_library(lib.cat, lib.lib)
    a, b = lib.photo_of(a_rel), lib.photo_of(b_rel)
    assert a != b
    sets = {
        int(r[0])
        for r in lib.cat.conn.execute(
            "SELECT copy_set_id FROM copy_members WHERE photo_id IN (?, ?)", (a, b)
        )
    }
    assert len(sets) == 1  # one copy set holds both
    return a, b, files_of(lib, a)


def test_a_copy_must_cover_every_file_of_the_photo(lib: Lib) -> None:
    """B has A's JPEG but not its RAW: removing A would lose the RAW."""
    a, b, a_rels = _jpeg_alone_copy(lib)
    before = file_snapshot(lib.root, set())
    plan = make_plan(lib.cat, lib.lib, [a])
    assert [p.photo_id for p in plan.photos] == [a]

    result = confirm(lib, plan.id)

    assert result.skipped == [Blocked(a, Reasons.NOT_ALL_COPIED)]
    assert result.moved == []
    assert Reasons.NOT_ALL_COPIED == "Not every file of it has a copy that stays."
    assert file_snapshot(lib.root, set()) == before
    assert all(lib.path(r).is_file() for r in a_rels)
    assert held_in(lib, a) is None and held_in(lib, b) is None


def test_a_copy_that_covers_the_photo_still_moves(lib: Lib) -> None:
    """B (the JPEG alone) is covered by A, which stays: B moves."""
    a, b, _ = _jpeg_alone_copy(lib)
    plan = make_plan(lib.cat, lib.lib, [b])
    assert [p.photo_id for p in plan.photos] == [b]
    result = confirm(lib, plan.id)
    assert result.moved == [b] and result.skipped == []
    assert held_in(lib, a) is None


def test_copy_check_hashes_the_stayer_once_and_trusts_the_leaving_hash(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A keeper shared by many leaving copies is read once per confirm; leaving photos
    whose catalog hash is stored (and whose size and time were just confirmed) aren't read."""
    assert_in_temp(lib.root)
    keeper_rel, backup_rel, old_rel = lib.m.copy_sets[0].files
    backup, old = lib.photo_of(backup_rel), lib.photo_of(old_rel)
    stored = lib.cat.conn.execute(
        "SELECT COUNT(*) FROM files WHERE rel_path IN (?, ?) AND full_hash IS NOT NULL",
        (backup_rel, old_rel),
    ).fetchone()[0]
    assert stored == 2
    plan_id = planned(lib, [backup, old])
    calls: list[str] = []
    real = full_hash

    def counting(path: Path) -> bytes:
        calls.append(Path(path).name)
        return real(path)

    monkeypatch.setattr(move, "full_hash", counting)
    result = confirm(lib, plan_id)

    assert sorted(result.moved) == sorted([backup, old])
    keeper_name = keeper_rel.rsplit("/", 1)[-1]
    assert calls == [keeper_name]


def test_nothing_to_move_makes_no_batch(lib: Lib) -> None:
    assert_in_temp(lib.root)
    pid = lib.photo_of(SPACES)
    plan_id = planned(lib, [pid])
    lib.path(SPACES).write_bytes(b"edited since the plan")
    hold = holding_root(lib.root)
    before = sorted(hold.rglob("*")) if hold.exists() else None

    result = confirm(lib, plan_id)

    assert result.batch_id is None and result.folder is None
    assert result.moved == [] and result.skipped == [Blocked(pid, Reasons.CHANGED)]
    assert lib.cat.conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0
    assert (sorted(hold.rglob("*")) if hold.exists() else None) == before


def test_recovery_failure_in_one_batch_doesnt_wedge_the_library(
    lib: Lib, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Recovery can't settle a half-moved photo and undoing its own attempt fails too: that
    batch stays `moving` with the photo unresolved, but recovery returns, other batches are
    still settled, and the library isn't stuck."""
    assert_in_temp(lib.root)
    batch, first, second, rels = _interrupted(lib, monkeypatch)
    folder = str(
        lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,)).fetchone()[0]
    )
    # A second interrupted batch: one photo journalled, nothing of it moved yet.
    (holding_root(lib.root) / FIXED).mkdir()
    other = lib.photo_of(lib.m.unicode_nfc[0])
    with lib.cat.write() as conn:
        cur = conn.execute(
            "INSERT INTO batches (library_id, folder, created_at, state) "
            "VALUES (?, ?, 2.0, 'moving')",
            (lib.lib, FIXED),
        )
        later = int(cur.lastrowid or 0)
        for fid, rel, size, mtime in conn.execute(
            "SELECT id, rel_path, size, mtime_ns FROM files WHERE photo_id = ?", (other,)
        ).fetchall():
            conn.execute(
                "INSERT INTO batch_files (batch_id, photo_id, file_id, rel_path, size, mtime_ns) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (later, other, fid, rel, size, mtime),
            )
    # Putting the held file back fails; so moving the rest forward: the second file goes,
    # the third fails, and undoing the second (out of the holding area) fails as well.
    hold = holding_root(lib.root)
    third = lib.path(rels[2])
    eio = OSError(errno.EIO, os.strerror(errno.EIO))
    patch_rename(monkeypatch, lambda src: eio if src.is_relative_to(hold) or src == third else None)

    unresolved = recover_interrupted(lib.cat, lib.lib)

    assert unresolved == [first, second]  # every photo of the stuck batch waits
    assert batch_state(lib, batch) == "moving"
    assert in_holding(lib, folder, rels[0]).is_file()
    assert batch_state(lib, later) == "restored"
    monkeypatch.undo()
    assert recover_interrupted(lib.cat, lib.lib) == []  # next time it settles
    assert batch_state(lib, batch) == "held" and held_in(lib, first) == batch
    assert held_in(lib, second) is None and all(lib.path(r).is_file() for r in rels)
