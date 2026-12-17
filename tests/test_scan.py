from __future__ import annotations

import builtins
import io
import os
import shutil
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from culler.catalog.db import Catalog
from culler.paths import LibraryUnreachable, extended
from culler.scan.scanner import ScanReport, add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest, build_stub_library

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
