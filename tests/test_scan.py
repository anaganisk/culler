from __future__ import annotations

import builtins
import errno
import io
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, NONE, SET_ASIDE
from culler.paths import LibraryUnreachable, extended
from culler.safety.checks import Reasons
from culler.safety.move import recover_interrupted
from culler.scan.scanner import ScanReport, add_library, scan_library
from tests import held_library
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest, build_stub_library
from tests.held_library import HeldLibrary, nothing_new
from tests.test_pairing import rate, ratings

small = held_library.small

Snapshot = dict[str, tuple[int, int, bool]]


def scan(catalog: Catalog, root: Path) -> ScanReport:
    return scan_library(catalog, add_library(catalog, root))


def photo_of(catalog: Catalog) -> dict[str, int | None]:
    return {
        r["rel_path"]: r["photo_id"]
        for r in catalog.conn.execute(
            "SELECT rel_path, photo_id FROM files WHERE state = 'present'"
        )
    }


def state_of(catalog: Catalog, table: str) -> list[tuple[Any, ...]]:
    return [tuple(r) for r in catalog.conn.execute(f"SELECT * FROM {table} ORDER BY id")]


def tree(root: Path) -> Snapshot:
    """Every entry under root (links not followed): size, mtime, is-link."""
    out: Snapshot = {}
    base = extended(root)
    for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
        for name in dirnames + filenames:
            full = Path(dirpath, name)
            st = full.lstat()
            out[full.relative_to(base).as_posix()] = (st.st_size, st.st_mtime_ns, full.is_symlink())
    return out


# --- the synthetic library, against its manifest ---------------------------------------------


@pytest.fixture(scope="module")
def scanned(
    synthetic_library: Manifest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[Manifest, Catalog, ScanReport]]:
    cat = Catalog(tmp_path_factory.mktemp("scan-catalog") / "catalog.sqlite")
    report = scan(cat, Path(synthetic_library.root))
    yield synthetic_library, cat, report
    cat.close()


def test_catalogues_exactly_the_expected_files(
    scanned: tuple[Manifest, Catalog, ScanReport],
) -> None:
    m, cat, report = scanned
    expected = {
        rel for rel, e in m.files.items() if e.kind != "junk" and "in-skip-dir" not in e.tags
    }
    assert set(photo_of(cat)) == expected
    assert report.new == len(expected)
    assert report.errors == []


def test_pairs_share_a_photo(scanned: tuple[Manifest, Catalog, ScanReport]) -> None:
    m, cat, _ = scanned
    photo = photo_of(cat)
    for pair in m.pairs:
        assert photo[pair.jpeg] is not None
        assert photo[pair.jpeg] == photo[pair.raw], pair
    for raw in m.raw_only:
        assert list(photo.values()).count(photo[raw]) == 1


def test_sidecars_attach(scanned: tuple[Manifest, Catalog, ScanReport]) -> None:
    m, cat, _ = scanned
    photo = photo_of(cat)
    for s in m.sidecars:
        if s.photo is None:
            assert photo[s.xmp] is None, s
        else:
            assert photo[s.xmp] == photo[s.photo], s


def test_copies_and_lookalikes_are_separate_photos(
    scanned: tuple[Manifest, Catalog, ScanReport],
) -> None:
    m, cat, _ = scanned
    photo = photo_of(cat)
    for cs in m.copy_sets:
        assert len({photo[f] for f in cs.files}) == len(cs.files)


def test_skips(scanned: tuple[Manifest, Catalog, ScanReport]) -> None:
    m, _, report = scanned
    for d in m.skip_dirs:
        top = d.split("/")[0] if not d.startswith("pairs/") else "pairs/@eaDir"
        assert top in report.skipped_dirs, d
    if m.symlinks_supported:
        assert sorted(report.skipped_links) == sorted(m.symlinks)


def test_case_clash_is_two_photos(scanned: tuple[Manifest, Catalog, ScanReport]) -> None:
    m, cat, _ = scanned
    if m.case_clash is None:
        pytest.skip("case-insensitive file system")
    photo = photo_of(cat)
    a, b = m.case_clash
    assert photo[a] != photo[b]


def test_awkward_paths_are_catalogued(scanned: tuple[Manifest, Catalog, ScanReport]) -> None:
    m, cat, _ = scanned
    photo = photo_of(cat)
    assert m.long_path is not None
    for rel in [m.long_path, *m.unicode_nfc, *m.unicode_nfd, *m.corrupt]:
        assert rel in photo


def test_scan_never_writes_to_the_library(synthetic_library: Manifest, catalog: Catalog) -> None:
    """docs/SAFETY.md, Reading rule 1."""
    root = Path(synthetic_library.root)
    before = tree(root)
    scan(catalog, root)
    scan(catalog, root)
    assert tree(root) == before


# --- incremental scans on a small stub library -----------------------------------------------


@pytest.fixture
def stub(tmp_path: Path) -> Manifest:
    assert_in_temp(tmp_path)
    return build_stub_library(tmp_path / "lib", 60, per_folder=20)


def _guard_reads(root: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Make any attempt to open a file inside `root` fail the test."""
    opened: list[str] = []
    prefix = str(root.resolve())

    def wrap(real: Callable[..., Any]) -> Callable[..., Any]:
        def guarded(file: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(file, (str, os.PathLike)) and os.fspath(file).startswith(prefix):
                opened.append(os.fspath(file))
                raise AssertionError(f"scan opened {file}")
            return real(file, *args, **kwargs)

        return guarded

    monkeypatch.setattr(builtins, "open", wrap(builtins.open))
    monkeypatch.setattr(io, "open", wrap(io.open))
    monkeypatch.setattr(os, "open", wrap(os.open))
    return opened


def test_rescan_unchanged_touches_nothing(
    stub: Manifest, catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(stub.root)
    first = scan(catalog, root)
    assert first.new == len(stub.files)
    files, photos = state_of(catalog, "files"), state_of(catalog, "photos")

    opened = _guard_reads(root, monkeypatch)
    again = scan(catalog, root)
    monkeypatch.undo()

    assert opened == []
    assert (again.new, again.changed, again.returned, again.missing) == (0, 0, 0, 0)
    assert again.unchanged == len(stub.files)
    assert state_of(catalog, "files") == files
    assert state_of(catalog, "photos") == photos


def test_changed_file_is_requeued(stub: Manifest, catalog: Catalog) -> None:
    root = Path(stub.root)
    scan(catalog, root)
    with catalog.write() as conn:
        conn.execute("UPDATE files SET needs_analysis = 0")
    grown, touched = stub.pairs[0].jpeg, stub.pairs[1].jpeg
    with stub.path(grown).open("ab") as fh:
        fh.write(b"more")
    st = stub.path(touched).stat()
    os.utime(stub.path(touched), ns=(st.st_atime_ns, st.st_mtime_ns + 5_000_000_000))

    report = scan(catalog, root)
    assert report.changed == 2
    queued = {
        r[0] for r in catalog.conn.execute("SELECT rel_path FROM files WHERE needs_analysis = 1")
    }
    assert queued == {grown, touched}


def test_missing_then_back(stub: Manifest, catalog: Catalog) -> None:
    root = Path(stub.root)
    scan(catalog, root)
    pair = stub.pairs[0]
    photo_id = photo_of(catalog)[pair.jpeg]
    raw_bytes = stub.path(pair.raw).read_bytes()

    stub.path(pair.raw).unlink()
    report = scan(catalog, root)
    assert report.missing == 1
    assert _photo_status(catalog, photo_id) == "present"  # the JPEG is still there

    stub.path(pair.jpeg).unlink()
    scan(catalog, root)
    assert _photo_status(catalog, photo_id) == "missing"

    stub.path(pair.raw).write_bytes(raw_bytes)
    report = scan(catalog, root)
    assert report.returned == 1
    assert _photo_status(catalog, photo_id) == "present"
    assert photo_of(catalog)[pair.raw] == photo_id


def test_new_raw_joins_existing_jpeg(stub: Manifest, catalog: Catalog) -> None:
    root = Path(stub.root)
    scan(catalog, root)
    lonely = next(
        rel
        for rel, e in stub.files.items()
        if e.kind == "jpeg" and rel not in {p.jpeg for p in stub.pairs}
    )
    photo_id = photo_of(catalog)[lonely]
    raw = lonely[: -len(".JPG")] + ".NEF"
    stub.path(raw).write_bytes(b"new raw")
    report = scan(catalog, root)
    assert report.new == 1
    assert photo_of(catalog)[raw] == photo_id


def test_folder_hidden_later_goes_missing(stub: Manifest, catalog: Catalog) -> None:
    root = Path(stub.root)
    scan(catalog, root)
    folder = root / "stub" / "folder 0000"
    count = sum(1 for _ in folder.iterdir())
    folder.rename(folder.with_name(".folder 0000"))
    report = scan(catalog, root)
    assert report.missing == count


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_unreadable_folder_is_not_marked_missing(stub: Manifest, catalog: Catalog) -> None:
    root = Path(stub.root)
    scan(catalog, root)
    locked = root / "stub" / "folder 0001"
    locked.chmod(0)
    try:
        report = scan(catalog, root)
    finally:
        locked.chmod(0o755)
    assert report.missing == 0
    assert report.errors and report.errors[0][0] == "stub/folder 0001"


def _closed(catalog: Catalog) -> int:
    row = catalog.conn.execute("SELECT closed_folders FROM scans ORDER BY id DESC").fetchone()
    return int(row[0])


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_the_folders_that_couldnt_be_opened_are_counted(stub: Manifest, catalog: Catalog) -> None:
    root = Path(stub.root)
    scan(catalog, root)
    assert _closed(catalog) == 0
    shut, only_listed = (root / "stub" / f"folder 000{n}" for n in (0, 1))
    shut.chmod(0)
    only_listed.chmod(0o444)  # one folder, however many files it lists
    try:
        scan(catalog, root)
        assert _closed(catalog) == 2
        shut.chmod(0o755)
        scan(catalog, root)
        assert _closed(catalog) == 1
    finally:
        shut.chmod(0o755)
        only_listed.chmod(0o755)
    scan(catalog, root)
    assert _closed(catalog) == 0


def test_a_scan_that_finds_something_makes_the_groups_outdated(small: HeldLibrary) -> None:
    small.write("a.jpg", "b.jpg")
    other = add_library(small.cat, small.root.parent)

    def outdated() -> bool:
        """Whether scanning a library that was sorted makes it unsorted."""
        small.cat.conn.execute("UPDATE libraries SET sorted = 1")
        small.scan()
        rows = dict(list(map(tuple, small.cat.conn.execute("SELECT id, sorted FROM libraries"))))
        assert rows[other] == 1
        return not rows[small.lib]

    assert outdated()  # new
    assert not outdated()
    small.path("a.jpg").write_bytes(b"changed")
    assert outdated()
    small.path("b.jpg").rename(small.path("b.txt"))
    assert outdated()  # gone
    assert not outdated()
    small.path("b.txt").rename(small.path("b.jpg"))
    assert outdated()  # back
    assert not outdated()


def test_why_a_changed_file_couldnt_be_read_is_forgotten(small: HeldLibrary) -> None:
    small.write("a.jpg", "b.jpg")
    small.scan()
    small.cat.conn.execute("UPDATE analysis SET error = 'Couldn''t read the file: No'")
    small.path("a.jpg").write_bytes(b"changed")
    scan_library(small.cat, small.lib)
    left = small.cat.conn.execute(
        "SELECT f.rel_path FROM analysis a JOIN files f ON f.id = a.file_id"
    ).fetchall()
    assert [r[0] for r in left] == ["b.jpg"]


def test_add_library(tmp_path: Path, catalog: Catalog) -> None:
    lib = tmp_path / "lib"
    lib.mkdir()
    assert add_library(catalog, lib) == add_library(catalog, lib / ".." / "lib")
    with pytest.raises(NotADirectoryError):
        add_library(catalog, tmp_path / "nope")


def _photo_status(catalog: Catalog, photo_id: int | None) -> str:
    row = catalog.conn.execute("SELECT status FROM photos WHERE id = ?", (photo_id,)).fetchone()
    return str(row[0])


def test_held_photo_files_are_not_marked_missing(
    synthetic_library: Manifest, tmp_path: Path
) -> None:
    root = tmp_path / "Photos"
    assert_in_temp(root)
    shutil.copytree(synthetic_library.root, root, symlinks=True)
    cat = Catalog(tmp_path / "c.sqlite")
    lib = add_library(cat, root)
    scan_library(cat, lib)
    held_rel = synthetic_library.bursts[0].frames[0]
    gone_rel = synthetic_library.bursts[1].frames[0]

    def photo_id(rel: str) -> int:
        return int(
            cat.conn.execute("SELECT photo_id FROM files WHERE rel_path = ?", (rel,)).fetchone()[0]
        )

    held = photo_id(held_rel)
    with cat.write() as conn:
        conn.execute(
            "INSERT INTO batches (id, library_id, folder, created_at, state) "
            "VALUES (1, ?, 'b', 1.0, 'held')",
            (lib,),
        )
        conn.execute("UPDATE photos SET held_batch_id = 1 WHERE id = ?", (held,))
    held_files = [
        str(r[0])
        for r in cat.conn.execute("SELECT rel_path FROM files WHERE photo_id = ?", (held,))
    ]
    for rel in [*held_files, gone_rel]:
        (root / rel).unlink()
    # A new file in the held photo's folder makes that folder dirty on the rescan.
    (root / Path(held_rel).parent / "ZZ_new.jpg").write_bytes(b"new")

    scan_library(cat, lib)
    states = {str(r[0]): str(r[1]) for r in cat.conn.execute("SELECT rel_path, state FROM files")}
    assert all(states[rel] == "present" for rel in held_files)
    assert states[gone_rel] == "missing"
    row = cat.conn.execute("SELECT status FROM photos WHERE id = ?", (held,)).fetchone()
    assert row[0] == "present"
    owner_of = {
        r["rel_path"]: r["photo_id"]
        for r in cat.conn.execute("SELECT rel_path, photo_id FROM files")
    }
    owners = {owner_of[rel] for rel in held_files}
    assert owners == {held}
    cat.close()


def test_a_library_that_is_not_there_is_not_scanned(catalog: Catalog, tmp_path: Path) -> None:
    root = tmp_path / "Photos"
    assert_in_temp(root)
    root.mkdir()
    (root / "a.jpg").write_bytes(b"x")
    library = add_library(catalog, root)
    scan_library(catalog, library)
    before = list(catalog.conn.iterdump())
    root.rename(tmp_path / "unplugged")
    with pytest.raises(LibraryUnreachable) as info:
        scan_library(catalog, library)
    assert str(info.value) == f"Culler can't reach {root}. Connect the drive and try again."
    assert list(catalog.conn.iterdump()) == before


# --- files the scan can list but can't look at ------------------------------------------------


class _Entry:
    """A folder entry that can be listed, but not looked at."""

    def __init__(self, entry: os.DirEntry[str], error: OSError) -> None:
        self._entry, self._error = entry, error

    def __getattr__(self, name: str) -> Any:
        return getattr(self._entry, name)

    def stat(self, *, follow_symlinks: bool = True) -> os.stat_result:
        raise self._error


def _cant_look(monkeypatch: pytest.MonkeyPatch, name: str, code: int) -> None:
    real = os.scandir

    def scandir(path: str) -> list[Any]:
        error = OSError(code, os.strerror(code))
        return [_Entry(e, error) if e.name == name else e for e in real(path)]

    monkeypatch.setattr(os, "scandir", scandir)


@pytest.mark.skipif(sys.platform == "win32", reason="Windows reads attributes another way")
@pytest.mark.parametrize("code", [errno.EACCES, errno.EIO])
def test_a_file_that_cant_be_looked_at_is_left_as_it_was(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    small.write("a/IMG.jpg", "a/IMG.CR3", "a/other.jpg")
    small.scan()
    photo, before = small.photo("a/IMG.jpg"), small.rows()
    _cant_look(monkeypatch, "IMG.jpg", code)
    report = small.scan()
    assert (report.missing, report.errors) == (0, [("a/IMG.jpg", os.strerror(code))])
    assert small.rows() == before
    # Also when its folder is paired again, because something else in it is new.
    small.write("a/new.jpg")
    assert small.scan().new == 1
    assert small.photo("a/IMG.jpg") == small.photo("a/IMG.CR3") == photo
    assert small.current()["a/IMG.jpg"] == photo
    monkeypatch.undo()
    assert nothing_new(small.scan())


@pytest.mark.skipif(sys.platform == "win32", reason="Windows reads attributes another way")
def test_a_file_that_goes_away_while_scanning_is_missing(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    small.write("IMG.jpg", "other.jpg")
    small.scan()
    _cant_look(monkeypatch, "IMG.jpg", errno.ENOENT)
    assert small.scan().missing == 1
    assert list(small.current()) == ["other.jpg"]


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="needs POSIX permissions and a non-root user",
)
def test_a_folder_that_only_lists_its_files_is_not_marked_missing(small: HeldLibrary) -> None:
    small.write("a/IMG.jpg", "a/b/IMG.jpg", "c.jpg")
    small.scan()
    before = small.rows()
    small.path("a").chmod(0o444)
    try:
        report = small.scan()
    finally:
        small.path("a").chmod(0o755)
    assert report.missing == 0 and "a/IMG.jpg" in dict(report.errors)
    assert small.rows() == before


# --- held photos keep their records (R22) -----------------------------------------------------

RAW_JPEG_XMP = ("a/IMG.CR3", "a/IMG.jpg", "a/IMG.xmp")

# What was held, and what turns up at its old place.
TAKEN = {
    "the same name and another extension": (("a/IMG.jpg",), ("a/IMG.jpg", "a/IMG.png")),
    "only the same name": (("a/IMG.jpg",), ("a/IMG.jpg",)),
    "only another extension": (("a/IMG.jpg",), ("a/IMG.png",)),
    "upper and lower case": (("a/IMG.jpg",), ("a/img.JPG",)),
    "a pair and its sidecar": (RAW_JPEG_XMP, RAW_JPEG_XMP),
    "part of a pair": (RAW_JPEG_XMP, ("a/IMG.jpg", "a/IMG.xmp")),
    "only a sidecar": (RAW_JPEG_XMP, ("a/IMG.xmp",)),
    "the top folder": (("IMG.jpg",), ("IMG.jpg", "IMG.png")),
}
taken = pytest.mark.parametrize(("held", "new"), TAKEN.values(), ids=TAKEN.keys())


@taken
def test_new_files_at_a_held_photos_place_are_photos_of_their_own(
    small: HeldLibrary, held: tuple[str, ...], new: tuple[str, ...]
) -> None:
    small.write(*held, "a/other.jpg")
    small.scan()
    photo, other = small.photo(held[0]), small.photo("a/other.jpg")
    batch = small.hold(photo)
    before = small.shown(photo)
    assert before.photo.thumb is not None and before.photo.taken_at is not None

    small.write(*new)
    disk = small.disk()
    report = small.scan()

    assert (report.new, report.changed, report.returned, report.missing) == (len(new), 0, 0, 0)
    assert small.shown(photo) == before  # its name, folder, mark, time, picture and files
    assert small.in_batch(batch) == [photo] and _photo_status(small.cat, photo) == "present"
    images = {rel for rel in new if not rel.endswith(".xmp")}
    assert images <= set(small.current()) and photo not in small.current().values()
    for rel in images:
        shown = small.shown(small.photo(rel)).photo
        assert (shown.flag, shown.thumb != before.photo.thumb) == (0, True)
    assert small.photo("a/other.jpg") == other
    assert small.disk() == disk
    rows = small.rows()
    assert nothing_new(small.scan())
    assert small.rows() == rows


def test_the_same_name_held_in_two_batches(small: HeldLibrary) -> None:
    held = {}
    for _ in range(2):
        small.write("a/IMG.jpg")
        small.scan()
        photo = small.photo("a/IMG.jpg")
        batch = small.hold(photo)
        held[batch] = (photo, small.shown(photo))
    small.write("a/IMG.jpg")
    assert small.scan().new == 1
    assert len({photo for photo, _ in held.values()} | {small.photo("a/IMG.jpg")}) == 3
    for batch, (photo, before) in held.items():
        assert small.shown(photo) == before
        assert small.in_batch(batch) == [photo]
    assert nothing_new(small.scan())


def test_a_file_moved_back_by_hand_is_not_a_new_photo(small: HeldLibrary) -> None:
    small.write(*RAW_JPEG_XMP)
    small.scan()
    photo = small.photo("a/IMG.jpg")
    batch = small.hold(photo)
    before, rows = small.shown(photo), small.rows()
    small.back_by_hand(batch, "a/IMG.jpg")
    assert nothing_new(small.scan())
    assert small.rows() == rows
    # A new file beside it is a photo of its own, and the one moved back still isn't.
    small.write("a/IMG.png")
    assert small.scan().new == 1
    assert small.current() == {"a/IMG.png": small.photo("a/IMG.png")}
    assert small.shown(photo) == before and small.photo("a/IMG.png") != photo
    assert nothing_new(small.scan())


def test_a_copy_of_a_held_file_is_a_different_file(small: HeldLibrary) -> None:
    """The same size and time, but the held file is still in the Holding area."""
    small.write("IMG.jpg")
    small.scan()
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    shutil.copy2(small.held_path(batch, "IMG.jpg"), small.path("IMG.jpg"))
    assert small.scan().new == 1
    assert small.photo("IMG.jpg") != photo and small.in_batch(batch) == [photo]


def test_a_file_moved_back_to_a_name_taken_meanwhile(small: HeldLibrary, tmp_path: Path) -> None:
    """The new file was catalogued, then replaced by the held one: only the new one is gone."""
    small.write("IMG.jpg")
    small.scan()
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    before = small.shown(photo)
    small.write("IMG.jpg")
    small.scan()
    small.take_away(tmp_path, "IMG.jpg")
    small.back_by_hand(batch, "IMG.jpg")
    report = small.scan()
    assert (report.new, report.changed, report.returned, report.missing) == (0, 0, 0, 1)
    assert small.current() == {} and small.shown(photo) == before


def test_a_name_in_another_case_is_still_the_file_moved_back(small: HeldLibrary) -> None:
    small.write("IMG.jpg")
    small.scan()
    if not small.path("img.JPG").exists():
        pytest.skip("case-sensitive file system")
    batch = small.hold(small.photo("IMG.jpg"))
    small.held_path(batch, "IMG.jpg").rename(small.path("img.JPG"))
    rows = small.rows()
    assert nothing_new(small.scan())
    assert small.rows() == rows


def _moving(small: HeldLibrary, batch: int, *, moved: bool = True) -> None:
    """The batch as a crash leaves it: while putting back, or (not `moved`) while moving."""
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (batch,))
        if not moved:
            conn.execute("UPDATE batch_files SET moved = 0 WHERE batch_id = ?", (batch,))
            conn.execute("UPDATE photos SET held_batch_id = NULL WHERE held_batch_id = ?", (batch,))


@pytest.mark.parametrize("moved", [True, False])
def test_files_of_a_moving_batch_are_never_marked_missing(small: HeldLibrary, moved: bool) -> None:
    small.write(*RAW_JPEG_XMP)
    small.scan()
    photo = small.photo("a/IMG.jpg")
    batch = small.hold(photo)
    _moving(small, batch, moved=moved)
    small.back_by_hand(batch, "a/IMG.jpg")  # one file in each place, and one in neither
    small.held_path(batch, "a/IMG.xmp").unlink()
    rows = small.rows()
    small.write("a/new.jpg")  # so its folder is paired again
    report = small.scan()
    assert (report.new, report.changed, report.missing) == (1, 0, 0)
    after = small.rows()
    assert {r for r in after["photos"] if r[0] == photo} == {
        r for r in rows["photos"] if r[0] == photo
    }
    assert set(rows["files"]) <= set(after["files"])


@pytest.mark.parametrize("moved", [True, False])
def test_a_photo_that_recovery_puts_back_gets_its_names_back(
    small: HeldLibrary, tmp_path: Path, moved: bool
) -> None:
    """It gave them up to a new file, which is gone again by then."""
    small.write(*RAW_JPEG_XMP)
    small.scan()
    photo = small.photo("a/IMG.jpg")
    before, names = small.shown(photo), small.names(photo)
    batch = small.hold(photo)
    _moving(small, batch, moved=moved)
    small.write("a/IMG.jpg")
    small.scan()
    assert small.photo("a/IMG.jpg") != photo
    small.take_away(tmp_path, "a/IMG.jpg")
    small.back_by_hand(batch, "a/IMG.CR3")  # so recovery puts the rest back
    assert recover_interrupted(small.cat, small.lib) == []
    assert small.names(photo) == names and small.blocked("a/IMG.jpg") == {}  # before any scan
    disk = small.disk()
    assert nothing_new(small.scan())
    assert small.names(photo) == names
    assert small.current() == dict.fromkeys(RAW_JPEG_XMP, photo)
    assert small.shown(photo).photo.thumb == before.photo.thumb
    assert small.disk() == disk


def test_recovery_leaves_the_new_photo_at_the_old_place(small: HeldLibrary) -> None:
    """The held file was deleted by hand, so to recovery the new file there looks like it."""
    small.write("a/IMG.jpg")
    small.scan()
    photo = small.photo("a/IMG.jpg")
    batch = small.hold(photo)
    small.write("a/IMG.jpg")
    small.scan()
    new = small.photo("a/IMG.jpg")
    small.mark("a/IMG.jpg", KEEP)
    small.held_path(batch, "a/IMG.jpg").unlink()
    _moving(small, batch)
    assert recover_interrupted(small.cat, small.lib) == []
    for _ in range(2):
        assert small.current() == {"a/IMG.jpg": new} and small.marks() == {"a/IMG.jpg": KEEP}
        assert _photo_status(small.cat, photo) == "missing"
        assert nothing_new(small.scan())


def test_recovery_of_a_photo_with_only_its_sidecar_left(small: HeldLibrary) -> None:
    """A photo never goes by its sidecar alone, and one with a file lost can be moved again."""
    small.write("IMG.png", "IMG.xmp", "two.CR3", "two.jpg")
    small.scan()
    photo = small.photo("IMG.png")
    batch = small.hold(photo, small.photo("two.jpg"))
    small.write("IMG.png", "two.CR3")
    small.scan()
    for rel in ("IMG.png", "two.CR3"):
        small.held_path(batch, rel).unlink()
    small.back_by_hand(batch, "IMG.xmp", "two.jpg")
    _moving(small, batch)
    assert recover_interrupted(small.cat, small.lib) == []
    for _ in range(2):
        current = small.current()
        assert sorted(current) == ["IMG.png", "IMG.xmp", "two.CR3", "two.jpg"]
        assert current["IMG.png"] == current["IMG.xmp"] and current["two.CR3"] == current["two.jpg"]
        assert current["IMG.png"] != photo
        assert small.blocked("IMG.png", "two.jpg") == {}
        assert nothing_new(small.scan())
        small.write(f"{len(small.disk())}.jpg")  # the folder is paired again
        small.scan()
        small.path(f"{len(small.disk()) - 1}.jpg").unlink()
        small.scan()


def test_a_scan_that_fails_leaves_the_names_alone(
    small: HeldLibrary, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Giving names up and recording the new files happen together or not at all."""
    small.write("IMG.jpg")
    small.scan()
    small.hold(small.photo("IMG.jpg"))
    small.write("IMG.jpg", "IMG.png")
    before = small.rows()

    def fail(*_: object) -> None:
        raise RuntimeError("stopped")

    monkeypatch.setattr("culler.scan.scanner._pair_folder", fail)
    with pytest.raises(RuntimeError):
        small.scan()
    assert small.rows() == before


def test_with_nothing_held_a_rescan_asks_the_same_however_many_files(small: HeldLibrary) -> None:
    def statements() -> int:
        asked: list[str] = []
        small.cat.conn.set_trace_callback(asked.append)
        scan_library(small.cat, small.lib)
        small.cat.conn.set_trace_callback(None)
        return len(asked)

    small.write("a/1.jpg")
    small.scan()
    few = statements()
    small.write(*(f"a/{n}.jpg" for n in range(2, 40)))
    small.scan()
    assert statements() == few


def test_a_copy_already_on_screen_is_not_taken_for_the_held_file(
    small: HeldLibrary, tmp_path: Path
) -> None:
    """The same file came back from a backup with its time and is a photo of its own. Then the
    held one is deleted by hand."""
    small.write("IMG.jpg")
    small.scan()
    photo = small.photo("IMG.jpg")
    batch = small.hold(photo)
    shutil.copy2(small.held_path(batch, "IMG.jpg"), small.path("IMG.jpg"))
    small.scan()
    copy = small.photo("IMG.jpg")
    small.mark("IMG.jpg", KEEP)
    small.held_path(batch, "IMG.jpg").unlink()
    assert nothing_new(small.scan())
    assert small.current() == {"IMG.jpg": copy} and small.marks() == {"IMG.jpg": KEEP}
    assert small.in_batch(batch) == [photo]


# --- marks when pairing joins files (R24) -----------------------------------------------------


def _three_marked(small: HeldLibrary, raw: int, jpeg: int) -> None:
    """Three files with one stem are three photos. Once the PNG goes, two of them are one."""
    small.write("IMG.CR3", "IMG.jpg", "IMG.png")
    small.scan()
    small.mark("IMG.CR3", raw)
    small.mark("IMG.jpg", jpeg)
    small.mark("IMG.png", SET_ASIDE)


@pytest.mark.parametrize(
    ("raw", "jpeg", "joined"),
    [
        (KEEP, SET_ASIDE, KEEP),
        (SET_ASIDE, KEEP, KEEP),
        (KEEP, NONE, KEEP),
        (SET_ASIDE, SET_ASIDE, SET_ASIDE),
        (SET_ASIDE, NONE, NONE),
        (NONE, SET_ASIDE, NONE),
        (NONE, NONE, NONE),
    ],
)
def test_the_mark_of_a_joined_photo(
    small: HeldLibrary, tmp_path: Path, raw: int, jpeg: int, joined: int
) -> None:
    _three_marked(small, raw, jpeg)
    small.write("IMG.xmp")  # belongs to none of the three, and never counts
    small.scan()
    small.take_away(tmp_path, "IMG.png")
    small.scan()
    assert small.photo("IMG.CR3") == small.photo("IMG.jpg")
    assert small.marks() == {"IMG.CR3": joined, "IMG.jpg": joined}
    assert (small.blocked("IMG.jpg") == {"IMG.jpg": Reasons.KEPT}) == (joined == KEEP)
    expected = {"IMG.CR3", "IMG.jpg", "IMG.xmp"} if joined == SET_ASIDE else set()
    assert small.set_aside_files() == expected


def test_a_kept_photo_keeps_its_mark_when_its_stem_is_its_own_again(
    small: HeldLibrary, tmp_path: Path
) -> None:
    """Without the Holding area: set aside, a file with the same stem comes, then Keep."""
    small.write("IMG.jpg")
    small.scan()
    small.mark("IMG.jpg", SET_ASIDE)
    small.write("IMG.png")
    small.scan()
    assert small.marks() == {"IMG.jpg": SET_ASIDE, "IMG.png": NONE}
    small.mark("IMG.jpg", KEEP)
    small.take_away(tmp_path, "IMG.png")
    small.scan()
    assert small.marks() == {"IMG.jpg": KEEP}
    assert small.blocked("IMG.jpg") == {"IMG.jpg": Reasons.KEPT}


@pytest.mark.parametrize(("mark", "after"), [(KEEP, KEEP), (SET_ASIDE, NONE), (NONE, NONE)])
def test_a_new_file_that_joins_has_no_mark(small: HeldLibrary, mark: int, after: int) -> None:
    small.write("IMG.CR3")
    small.scan()
    small.mark("IMG.CR3", mark)
    small.write("IMG.jpg")
    small.scan()
    assert small.photo("IMG.CR3") == small.photo("IMG.jpg")
    assert small.marks() == {"IMG.CR3": after, "IMG.jpg": after}


@pytest.mark.parametrize("mark", [KEEP, SET_ASIDE])
def test_a_sidecar_changes_no_mark(small: HeldLibrary, tmp_path: Path, mark: int) -> None:
    small.write("IMG.jpg")
    small.scan()
    small.mark("IMG.jpg", mark)
    small.write("IMG.xmp")
    small.scan()
    assert small.marks() == {"IMG.jpg": mark}
    small.take_away(tmp_path, "IMG.xmp")
    small.scan()
    assert small.marks() == {"IMG.jpg": mark}


@pytest.mark.parametrize("mark", [KEEP, SET_ASIDE])
def test_the_same_files_keep_their_mark(small: HeldLibrary, mark: int) -> None:
    """Nothing changed, a file edited in place, and one file of two gone."""
    small.write("IMG.CR3", "IMG.jpg")
    small.scan()
    small.mark("IMG.jpg", mark)
    rows = small.rows()
    small.scan()
    assert small.rows() == rows
    small.write("IMG.jpg", "other.jpg")  # edited, and the folder is paired again
    small.scan()
    assert small.marks() == {"IMG.CR3": mark, "IMG.jpg": mark, "other.jpg": NONE}
    small.path("IMG.CR3").unlink()
    small.scan()
    assert small.marks() == {"IMG.jpg": mark, "other.jpg": NONE}


@pytest.mark.parametrize(
    ("mark", "same", "other"), [(KEEP, KEEP, KEEP), (SET_ASIDE, SET_ASIDE, NONE)]
)
def test_the_mark_of_a_file_that_comes_back(
    small: HeldLibrary, tmp_path: Path, mark: int, same: int, other: int
) -> None:
    small.write("a.jpg", "b.jpg")
    small.scan()
    small.mark("a.jpg", mark)
    small.mark("b.jpg", mark)
    for rel in ("a.jpg", "b.jpg"):
        small.path(rel).rename(tmp_path / rel)
    small.scan()
    (tmp_path / "a.jpg").rename(small.path("a.jpg"))
    small.write("b.jpg")
    assert small.scan().returned == 2
    assert small.marks() == {"a.jpg": same, "b.jpg": other}


def test_a_missing_photos_mark_is_not_for_another_file(small: HeldLibrary, tmp_path: Path) -> None:
    """Nor is it lost: the kept file still has it when it is back."""
    small.write("IMG.jpg")
    small.scan()
    small.mark("IMG.jpg", KEEP)
    small.path("IMG.jpg").rename(tmp_path / "IMG.jpg")
    small.scan()
    small.write("IMG.png")
    small.scan()
    assert small.marks() == {"IMG.png": NONE}
    assert small.blocked("IMG.png") == {}  # the missing file isn't part of it
    (tmp_path / "IMG.jpg").rename(small.path("IMG.jpg"))
    small.scan()
    assert small.marks() == {"IMG.png": NONE, "IMG.jpg": KEEP}


def test_a_rating_survives_a_file_going_away_and_back(small: HeldLibrary, tmp_path: Path) -> None:
    """Missing meanwhile, and a new photo at its stem: the stars wait for the file, with its
    mark, and the new photo has none."""
    small.write("IMG.CR3", "IMG.jpg")
    small.scan()
    small.mark("IMG.jpg", KEEP)
    rate(small, "IMG.jpg", 4)
    small.path("IMG.jpg").rename(tmp_path / "IMG.jpg")
    small.path("IMG.CR3").rename(tmp_path / "IMG.CR3")
    small.scan()
    small.write("IMG.png")
    small.scan()
    assert ratings(small) == {"IMG.png": 0}
    (tmp_path / "IMG.jpg").rename(small.path("IMG.jpg"))
    (tmp_path / "IMG.CR3").rename(small.path("IMG.CR3"))
    small.scan()
    assert ratings(small) == {"IMG.png": 0, "IMG.jpg": 4, "IMG.CR3": 4}
    assert small.marks() == {"IMG.png": NONE, "IMG.jpg": KEEP, "IMG.CR3": KEEP}
    assert nothing_new(small.scan())
    assert ratings(small) == {"IMG.png": 0, "IMG.jpg": 4, "IMG.CR3": 4}


@pytest.mark.parametrize("new", ["img.JPG", "A/IMG.jpg"])
def test_a_file_spelt_another_way_keeps_its_rating(small: HeldLibrary, new: str) -> None:
    old = "IMG.jpg" if new == "img.JPG" else "a/IMG.jpg"
    small.write(old)
    small.scan()
    rate(small, old, 2)
    small.path(old).rename(small.root / "moving.tmp")
    if "/" in new:
        small.path("a").rmdir()
        small.path("A").mkdir()
    (small.root / "moving.tmp").rename(small.path(new))
    small.scan()
    assert ratings(small) == {new: 2}


@pytest.mark.parametrize("new", ["img.JPG", "A/IMG.jpg"])
def test_a_file_spelt_another_way_keeps_its_mark(small: HeldLibrary, new: str) -> None:
    """Renamed in upper and lower case only, with the same size and time: the same file."""
    old = "IMG.jpg" if new == "img.JPG" else "a/IMG.jpg"
    small.write(old)
    small.scan()
    small.mark(old, KEEP)
    small.path(old).rename(small.root / "moving.tmp")
    if "/" in new:
        small.path("a").rmdir()
        small.path("A").mkdir()
    (small.root / "moving.tmp").rename(small.path(new))
    small.scan()
    assert small.marks() == {new: KEEP}
    assert nothing_new(small.scan())
