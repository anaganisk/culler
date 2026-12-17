"""SAFETY.md "Reading", rule 1: scanning, analysing and grouping never write in the library."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.group.stacks import group_library
from culler.scan.scanner import add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest


def snapshot(root: Path) -> dict[str, tuple[int, int, bytes]]:
    out: dict[str, tuple[int, int, bytes]] = {}
    for p in sorted(root.rglob("*")):
        st = p.lstat()
        digest = b"" if p.is_dir() else hashlib.blake2b(p.read_bytes()).digest()
        out[p.relative_to(root).as_posix()] = (st.st_size, st.st_mtime_ns, digest)
    return out


def test_scan_analyse_group_never_write_inside_the_library(
    synthetic_library: Manifest, tmp_path: Path
) -> None:
    root = tmp_path / "Photos"
    assert_in_temp(root)
    shutil.copytree(synthetic_library.root, root, symlinks=True)
    before = snapshot(root)
    cat = Catalog(tmp_path / "c.sqlite")
    lib = add_library(cat, root)
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)
    group_library(cat, lib)
    cat.close()
    after = snapshot(root)
    assert set(after) == set(before), "a path was added or removed"
    assert after == before
