"""SAFETY.md step 1 (plan): every block rule, and a plan never moves anything."""

from __future__ import annotations

import dataclasses
import os
import shutil
import string
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, SET_ASIDE, set_flag
from culler.group.stacks import group_library
from culler.safety.checks import Blocked, Reasons, safe_path
from culler.safety.plan import PLAN_TTL_S, Plan, make_plan
from culler.scan.scanner import add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest
from tests.test_safety_read_only import snapshot


@dataclass
class Lib:
    m: Manifest
    cat: Catalog
    lib: int
    root: Path

    def photo_of(self, rel: str) -> int:
        row = self.cat.conn.execute(
            "SELECT photo_id FROM files WHERE library_id = ? AND rel_path = ?", (self.lib, rel)
        ).fetchone()
        assert row is not None and row[0] is not None, rel
        return int(row[0])

    def path(self, rel: str) -> Path:
        return self.root.joinpath(*rel.split("/"))

    def hold(self, photo_id: int) -> None:
        """Put a photo in the holding area as far as the catalog knows (no files move)."""
        with self.cat.write() as conn:
            cur = conn.execute(
                "INSERT INTO batches (library_id, folder, created_at, state) "
                "VALUES (?, ?, 1.0, 'held')",
                (self.lib, f"20240601-000000-{photo_id:06x}"),
            )
            conn.execute(
                "UPDATE photos SET held_batch_id = ? WHERE id = ?", (cur.lastrowid, photo_id)
            )


@pytest.fixture(scope="module")
def prepared(
    synthetic_library: Manifest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[Path, Path, int]:
    """Scan, analyse and group once; each test copies the result."""
    base = tmp_path_factory.mktemp("plan-prepared")
    root = base / "Photos"
    assert_in_temp(root)
    shutil.copytree(synthetic_library.root, root, symlinks=True)
    cat = Catalog(base / "catalog.sqlite")
    lib = add_library(cat, root)
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)
    group_library(cat, lib)
    cat.close()
    return root, base / "catalog.sqlite", lib


@pytest.fixture
def lib(
    prepared: tuple[Path, Path, int], synthetic_library: Manifest, tmp_path: Path
) -> Iterator[Lib]:
    src_root, src_cat, lib_id = prepared
    root = tmp_path / "Photos"
    assert_in_temp(root)
    shutil.copytree(src_root, root, symlinks=True)  # copy2 keeps size and mtime_ns
    for suffix in ("", "-wal", "-shm"):
        src = src_cat.with_name(src_cat.name + suffix)
        if src.exists():
            shutil.copy2(src, tmp_path / ("catalog.sqlite" + suffix))
    cat = Catalog(tmp_path / "catalog.sqlite")
    root = root.resolve()
    with cat.write() as conn:
        conn.execute("UPDATE libraries SET root = ? WHERE id = ?", (str(root), lib_id))
    yield Lib(dataclasses.replace(synthetic_library, root=str(root)), cat, lib_id, root)
    cat.close()


def blocked_of(plan: Plan) -> dict[int, str]:
    return {b.photo_id: b.reason for b in plan.blocked}


def planned_ids(plan: Plan) -> list[int]:
    return [p.photo_id for p in plan.photos]


def sidecar_photo(lib: Lib) -> str:
    """The JPEG of sidecars/IMG_0010: a RAW+JPEG pair with one stem sidecar."""
    return next(s.photo for s in lib.m.sidecars if s.xmp == "sidecars/IMG_0010.xmp" and s.photo)


def test_plan_lists_every_file_of_a_pair_and_its_sidecars(lib: Lib) -> None:
    pid = lib.photo_of(sidecar_photo(lib))
    plan = make_plan(lib.cat, lib.lib, [pid])
    assert plan.blocked == []
    assert planned_ids(plan) == [pid]
    files = plan.photos[0].files
    assert sorted(f.rel_path for f in files) == [
        "sidecars/IMG_0010.CR3",
        "sidecars/IMG_0010.JPG",
        "sidecars/IMG_0010.xmp",
    ]
    assert {f.role for f in files} == {"raw", "jpeg", "xmp"}
    on_disk = sum(lib.path(f.rel_path).stat().st_size for f in files)
    assert plan.total_bytes == on_disk == sum(f.size for f in files)
    assert plan.photo_count == 1


def test_plan_moves_nothing(lib: Lib) -> None:
    assert_in_temp(lib.root)
    set_flag(lib.cat, [int(r[0]) for r in lib.cat.conn.execute("SELECT id FROM photos")], SET_ASIDE)
    before = snapshot(lib.root)
    plan = make_plan(lib.cat, lib.lib)
    assert plan.photo_count > 0
    assert snapshot(lib.root) == before
    held = lib.cat.conn.execute("SELECT COUNT(*) FROM photos WHERE held_batch_id IS NOT NULL")
    assert held.fetchone()[0] == 0
    assert lib.cat.conn.execute("SELECT COUNT(*) FROM batches").fetchone()[0] == 0


def test_keeper_is_blocked(lib: Lib) -> None:
    pid = lib.photo_of(sidecar_photo(lib))
    set_flag(lib.cat, [pid], KEEP)
    plan = make_plan(lib.cat, lib.lib, [pid])
    assert plan.blocked == [Blocked(pid, Reasons.KEPT)]
    assert plan.photos == []
    assert Reasons.KEPT == "You marked it Keep."


def test_changed_file_is_blocked(lib: Lib) -> None:
    assert_in_temp(lib.root)
    grown = "paths/with spaces/My Photo 01.jpg"
    touched = sidecar_photo(lib)
    with lib.path(grown).open("ab") as f:
        f.write(b"\0")
    # mtime alone: same size, one second later
    raw = lib.path("sidecars/IMG_0010.CR3")
    st = raw.stat()
    os.utime(raw, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    assert raw.stat().st_size == st.st_size
    ids = [lib.photo_of(grown), lib.photo_of(touched)]
    plan = make_plan(lib.cat, lib.lib, ids)
    assert plan.blocked == [Blocked(i, Reasons.CHANGED) for i in ids]
    assert Reasons.CHANGED == "It changed since Culler last looked. Scan again first."


def test_missing_file_is_blocked(lib: Lib) -> None:
    assert_in_temp(lib.root)
    pid = lib.photo_of(sidecar_photo(lib))
    lib.path("sidecars/IMG_0010.xmp").unlink()  # only the sidecar is gone
    gone_in_catalog = lib.photo_of("paths/with spaces/My Photo 01.jpg")
    with lib.cat.write() as conn:
        conn.execute("UPDATE files SET state = 'missing' WHERE photo_id = ?", (gone_in_catalog,))
    plan = make_plan(lib.cat, lib.lib, [pid, gone_in_catalog])
    assert plan.blocked == [
        Blocked(pid, Reasons.MISSING),
        Blocked(gone_in_catalog, Reasons.MISSING),
    ]
    assert Reasons.MISSING == "A file is missing."


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_permission_error_has_its_own_reason(lib: Lib) -> None:
    """A folder Culler can't read: the photo is blocked as not readable, not as missing."""
    assert_in_temp(lib.root)
    pid = lib.photo_of(sidecar_photo(lib))
    fine = lib.photo_of("paths/with spaces/My Photo 01.jpg")
    locked = lib.path("sidecars")
    locked.chmod(0)
    try:
        plan = make_plan(lib.cat, lib.lib, [pid, fine])
    finally:
        locked.chmod(0o755)
    assert plan.blocked == [Blocked(pid, Reasons.NO_ACCESS)]
    assert planned_ids(plan) == [fine]
    assert Reasons.NO_ACCESS == "Culler isn't allowed to read a file."


def _symlink_or_skip(link: Path, target: Path, is_dir: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except OSError:
        pytest.skip("symlinks need developer mode on Windows")


def test_symlinked_file_is_blocked(lib: Lib, tmp_path: Path) -> None:
    assert_in_temp(lib.root)
    rel = "paths/with spaces/My Photo 01.jpg"
    pid = lib.photo_of(rel)
    real = tmp_path / "elsewhere.jpg"
    assert_in_temp(real)
    lib.path(rel).rename(real)
    _symlink_or_skip(lib.path(rel), real)
    plan = make_plan(lib.cat, lib.lib, [pid])
    assert plan.blocked == [Blocked(pid, Reasons.LINK)]
    assert Reasons.LINK == "A file is a link or sits outside the library."


def test_symlinked_parent_folder_is_blocked(lib: Lib, tmp_path: Path) -> None:
    assert_in_temp(lib.root)
    rel = "paths/with spaces/My Photo 01.jpg"
    pid = lib.photo_of(rel)
    away = tmp_path / "away"
    assert_in_temp(away)
    lib.path("paths/with spaces").rename(away)
    _symlink_or_skip(lib.path("paths/with spaces"), away, is_dir=True)
    assert lib.path(rel).is_file()  # same bytes, reached through the link
    plan = make_plan(lib.cat, lib.lib, [pid])
    assert plan.blocked == [Blocked(pid, Reasons.LINK)]


def test_symlinked_folder_inside_the_library_is_blocked(lib: Lib) -> None:
    """A link is blocked even when it points inside the library."""
    assert_in_temp(lib.root)
    rel = "paths/with spaces/My Photo 01.jpg"
    pid = lib.photo_of(rel)
    lib.path("paths/with spaces").rename(lib.path("paths/moved here"))
    _symlink_or_skip(lib.path("paths/with spaces"), Path("moved here"), is_dir=True)
    assert lib.path(rel).resolve().is_relative_to(lib.root)
    plan = make_plan(lib.cat, lib.lib, [pid])
    assert plan.blocked == [Blocked(pid, Reasons.LINK)]


def test_catalog_path_escaping_the_library_is_blocked(lib: Lib, tmp_path: Path) -> None:
    a = lib.photo_of("paths/with spaces/My Photo 01.jpg")
    b = lib.photo_of(sidecar_photo(lib))
    outside = tmp_path / "outside.jpg"
    outside.write_bytes(b"not in the library")
    with lib.cat.write() as conn:
        conn.execute("UPDATE files SET rel_path = '../outside.jpg' WHERE photo_id = ?", (a,))
        conn.execute(
            "UPDATE files SET rel_path = ? WHERE rel_path = 'sidecars/IMG_0010.JPG'",
            (outside.as_posix(),),
        )
    plan = make_plan(lib.cat, lib.lib, [a, b])
    assert plan.blocked == [Blocked(a, Reasons.LINK), Blocked(b, Reasons.LINK)]


@pytest.mark.parametrize(
    "rel",
    [
        "",
        "../x.jpg",
        "a/../../x.jpg",
        "a/./x.jpg",
        "a//x.jpg",
        "/etc/passwd",
        "\\\\server\\share\\x.jpg",
        "C:/x.jpg",
        "C:x.jpg",
        "a\\..\\..\\x.jpg",
        ".culler-holding/20240601-000000-abcdef/x.jpg",  # a tampered row pointing into holding
        ".Culler-Holding/b/x.jpg",
        ".CULLER-HOLDING",
    ],
)
def test_safe_path_rejects_bad_relative_paths(tmp_path: Path, rel: str) -> None:
    root = (tmp_path / "Photos").resolve()
    root.mkdir()
    assert safe_path(root, rel) is None


def test_safe_path_accepts_a_plain_path_and_rejects_a_moved_root(tmp_path: Path) -> None:
    root = (tmp_path / "Photos").resolve()
    (root / "a b").mkdir(parents=True)
    (root / "a b" / "Café.jpg").write_bytes(b"x")
    assert safe_path(root, "a b/Café.jpg") == root / "a b" / "Café.jpg"
    real = tmp_path / "Real"
    root.rename(real)
    _symlink_or_skip(root, real, is_dir=True)
    assert safe_path(root, "a b/Café.jpg") is None  # the root itself is now a link


def test_last_photo_in_a_stack_is_blocked(lib: Lib) -> None:
    burst = lib.m.bursts[2]  # Sony, 7 frames
    frames = [lib.photo_of(f) for f in burst.frames]
    pick = lib.photo_of(burst.pick)
    plan = make_plan(lib.cat, lib.lib, frames)
    assert plan.blocked == [Blocked(pick, Reasons.LAST_IN_STACK)]
    assert sorted(planned_ids(plan)) == sorted(set(frames) - {pick})
    assert Reasons.LAST_IN_STACK == "It's the last photo left in its burst or lookalikes."

    # Our pick is blocked even when another frame scores higher.
    other = next(f for f in frames if f != pick)
    with lib.cat.write() as conn:
        top = conn.execute("SELECT MAX(score) FROM stack_members").fetchone()[0]
        conn.execute(
            "UPDATE stack_members SET score = ? WHERE photo_id = ?", (float(top) + 1, other)
        )
    plan = make_plan(lib.cat, lib.lib, frames)
    assert plan.blocked == [Blocked(pick, Reasons.LAST_IN_STACK)]

    # A plan that leaves one frame behind blocks nothing.
    plan = make_plan(lib.cat, lib.lib, [f for f in frames if f != pick])
    assert plan.blocked == []

    # With Our pick already held, the highest scorer left in the plan is blocked instead.
    lib.hold(pick)
    rest = [f for f in frames if f != pick]
    scores = {
        int(r[0]): float(r[1])
        for r in lib.cat.conn.execute("SELECT photo_id, score FROM stack_members")
        if int(r[0]) in rest
    }
    best = max(sorted(rest), key=lambda p: scores[p])
    plan = make_plan(lib.cat, lib.lib, frames)
    assert blocked_of(plan) == {pick: Reasons.HELD, best: Reasons.LAST_IN_STACK}
    assert sorted(planned_ids(plan)) == sorted(set(rest) - {best})


def test_photos_in_no_stack_are_never_last_in_stack(lib: Lib) -> None:
    pid = lib.photo_of(sidecar_photo(lib))
    assert (
        lib.cat.conn.execute("SELECT 1 FROM stack_members WHERE photo_id = ?", (pid,)).fetchone()
        is None
    )
    assert make_plan(lib.cat, lib.lib, [pid]).blocked == []


def test_held_photo_is_blocked(lib: Lib) -> None:
    pid = lib.photo_of(sidecar_photo(lib))
    set_flag(lib.cat, [pid], KEEP)  # held wins over Keep: it is checked first
    lib.hold(pid)
    plan = make_plan(lib.cat, lib.lib, [pid])
    assert plan.blocked == [Blocked(pid, Reasons.HELD)]
    assert Reasons.HELD == "It's already in the Holding area."


def test_photo_from_another_library_is_blocked(lib: Lib, tmp_path: Path) -> None:
    other_root = tmp_path / "Other"
    other_root.mkdir()
    other = add_library(lib.cat, other_root)
    pid = lib.photo_of(sidecar_photo(lib))
    plan = make_plan(lib.cat, other, [pid, 10_000_000])
    assert plan.blocked == [
        Blocked(pid, Reasons.NOT_IN_LIBRARY),
        Blocked(10_000_000, Reasons.NOT_IN_LIBRARY),
    ]
    assert plan.photos == []
    assert Reasons.NOT_IN_LIBRARY == "It isn't in this library."


def test_none_means_all_set_aside(lib: Lib) -> None:
    a = lib.photo_of(sidecar_photo(lib))
    b = lib.photo_of("paths/with spaces/My Photo 01.jpg")
    c = lib.photo_of(lib.m.unicode_nfc[0])
    held = lib.photo_of(lib.m.unicode_nfd[0])
    set_flag(lib.cat, [a, b, c, held], SET_ASIDE)
    lib.hold(held)
    plan = make_plan(lib.cat, lib.lib)
    assert planned_ids(plan) == sorted([a, b, c])
    assert plan.blocked == []  # held photos aren't "set aside" candidates at all


def test_orphan_sidecar_never_planned(lib: Lib) -> None:
    orphan = next(s.xmp for s in lib.m.sidecars if s.photo is None)
    row = lib.cat.conn.execute(
        "SELECT photo_id FROM files WHERE library_id = ? AND rel_path = ?", (lib.lib, orphan)
    ).fetchone()
    assert row is not None and row[0] is None
    every = [int(r[0]) for r in lib.cat.conn.execute("SELECT id FROM photos")]
    set_flag(lib.cat, every, SET_ASIDE)
    plan = make_plan(lib.cat, lib.lib)
    assert plan.photos
    assert orphan not in {f.rel_path for p in plan.photos for f in p.files}


def test_plan_ids_are_unguessable_and_stored(lib: Lib) -> None:
    a = lib.photo_of(sidecar_photo(lib))
    b = lib.photo_of("paths/with spaces/My Photo 01.jpg")
    kept = lib.photo_of(lib.m.unicode_nfc[0])
    set_flag(lib.cat, [kept], KEEP)
    p1 = make_plan(lib.cat, lib.lib, [a, b, kept, a], now=lambda: 1234.5)
    p2 = make_plan(lib.cat, lib.lib, [a], now=lambda: 1234.5)
    assert p1.id != p2.id
    allowed = set(string.ascii_letters + string.digits + "-_")
    for p in (p1, p2):
        assert len(p.id) >= 22 and set(p.id) <= allowed
    assert planned_ids(p1) == [a, b]  # duplicates dropped, input order kept
    assert p1.created_at == 1234.5 and p1.library_id == lib.lib
    row = lib.cat.conn.execute(
        "SELECT library_id, created_at, photo_count, used_at FROM removal_plans WHERE id = ?",
        (p1.id,),
    ).fetchone()
    assert tuple(row) == (lib.lib, 1234.5, 2, None)
    stored = {
        int(r[0])
        for r in lib.cat.conn.execute(
            "SELECT photo_id FROM removal_plan_photos WHERE plan_id = ?", (p1.id,)
        )
    }
    assert stored == {a, b}  # blocked photos are reported, not stored
    assert PLAN_TTL_S == 900


def test_a_plan_with_nothing_movable_is_still_stored(lib: Lib) -> None:
    pid = lib.photo_of(sidecar_photo(lib))
    set_flag(lib.cat, [pid], KEEP)
    plan = make_plan(lib.cat, lib.lib, [pid])
    assert plan.photo_count == 0 and plan.total_bytes == 0
    row = lib.cat.conn.execute(
        "SELECT photo_count FROM removal_plans WHERE id = ?", (plan.id,)
    ).fetchone()
    assert row[0] == 0


def test_unicode_and_space_paths_plan_fine(lib: Lib) -> None:
    rels = [*lib.m.unicode_nfc, *lib.m.unicode_nfd, "paths/with spaces/My Photo 01.jpg"]
    ids = [lib.photo_of(r) for r in rels]
    plan = make_plan(lib.cat, lib.lib, ids)
    assert plan.blocked == []
    assert [p.files[0].rel_path for p in plan.photos] == rels
