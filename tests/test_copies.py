from __future__ import annotations

from pathlib import Path

import pytest

from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.group.copies import PhotoFacts, copy_sets, load_photo_facts
from culler.scan.scanner import add_library, scan_library
from tests.fixtures.library import Manifest


def fact(
    pid: int,
    hashes: tuple[bytes, ...] = (b"h1",),
    *,
    raw: bool = False,
    sidecar: bool = False,
    mtime: int = 100,
    path: str = "a/x.jpg",
) -> PhotoFacts:
    return PhotoFacts(pid, raw, sidecar, mtime, path, frozenset(hashes))


def keeper(*facts: PhotoFacts) -> int:
    sets = copy_sets(list(facts))
    assert len(sets) == 1
    return sets[0][0]


def test_raw_beats_sidecar() -> None:
    assert keeper(fact(1, sidecar=True), fact(2, raw=True)) == 2


def test_sidecar_beats_older_mtime() -> None:
    assert keeper(fact(1, mtime=1), fact(2, sidecar=True, mtime=9)) == 2


def test_older_mtime_beats_shorter_path() -> None:
    assert keeper(fact(1, mtime=5, path="a.jpg"), fact(2, mtime=1, path="long/name.jpg")) == 2


def test_shorter_path_beats_alphabetical() -> None:
    assert keeper(fact(1, path="a/zz.jpg"), fact(2, path="b.jpg")) == 2


def test_alphabetical_last_resort() -> None:
    assert keeper(fact(1, path="b.jpg"), fact(2, path="a.jpg")) == 2


def test_single_photo_gives_no_set() -> None:
    assert copy_sets([fact(1)]) == []
    assert copy_sets([fact(1, (b"x",)), fact(2, (b"y",))]) == []
    assert copy_sets([fact(1, ()), fact(2, ())]) == []


def test_transitive_sharing_is_one_set() -> None:
    a = fact(1, (b"h1",))
    b = fact(2, (b"h1", b"h2"))
    c = fact(3, (b"h2",))
    sets = copy_sets([c, a, b])
    assert len(sets) == 1
    assert sets[0][1] == [1, 2, 3]


def test_integration_manifest_sets(synthetic_library: Manifest, tmp_path: Path) -> None:
    m = synthetic_library
    cat = Catalog(tmp_path / "catalog.sqlite")
    lib = add_library(cat, Path(m.root))
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)

    def photo_of(rel: str) -> int:
        row = cat.conn.execute(
            "SELECT photo_id FROM files WHERE library_id = ? AND rel_path = ?", (lib, rel)
        ).fetchone()
        return int(row[0])

    sets = copy_sets(load_photo_facts(cat.conn, lib))
    assert len(sets) == 2
    a, b = m.copy_sets
    assert a.keeper is not None
    by_members = {tuple(members): keep for keep, members in sets}
    members_a = tuple(sorted(photo_of(f) for f in a.files))
    members_b = tuple(sorted(photo_of(f) for f in b.files))
    assert by_members[members_a] == photo_of(a.keeper)
    assert members_b in by_members
    trap = m.quick_hash_trap
    assert trap is not None
    in_sets = {p for _, members in sets for p in members}
    assert photo_of(trap.a) not in in_sets
    assert photo_of(trap.b) not in in_sets
    cat.close()


def test_missing_photos_are_ignored(synthetic_library: Manifest, tmp_path: Path) -> None:
    cat = Catalog(tmp_path / "catalog.sqlite")
    lib = add_library(cat, Path(synthetic_library.root))
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)
    cat.conn.execute("UPDATE photos SET status = 'missing' WHERE folder = 'copies/phone'")
    sets = copy_sets(load_photo_facts(cat.conn, lib))
    assert len(sets) == 1
    cat.close()


@pytest.mark.parametrize("table", ["copy_sets", "copy_members", "stacks", "stack_members"])
def test_v3_tables_exist(catalog: Catalog, table: str) -> None:
    row = catalog.conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
    ).fetchone()
    assert row is not None
