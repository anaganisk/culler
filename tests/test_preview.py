from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from PIL import Image

from culler.analyze.cache import cache_dir
from culler.analyze.decode import DecodeError
from culler.analyze.preview import preview_path
from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.scan.scanner import add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, scene
from tests.fixtures.library import Manifest, build_library


def _fresh(tmp_path: Path) -> tuple[Manifest, Catalog]:
    assert_in_temp(tmp_path)
    m = build_library(tmp_path / "lib")
    cat = Catalog(tmp_path / "catalog.sqlite")
    lib = add_library(cat, Path(m.root))
    scan_library(cat, lib)
    analyze_library(cat, lib, workers=0)
    return m, cat


def _photo(cat: Catalog, rel: str) -> int:
    row = cat.conn.execute("SELECT photo_id FROM files WHERE rel_path = ?", (rel,)).fetchone()
    return int(row["photo_id"])


def test_preview_is_cached_and_bounded(tmp_path: Path) -> None:
    m, cat = _fresh(tmp_path)
    pid = _photo(cat, m.copy_sets[0].files[0])
    path = preview_path(cat, pid)
    assert cache_dir() in path.parents
    with Image.open(path) as img:
        assert max(img.size) == 1200  # never upscaled
    mtime = path.stat().st_mtime_ns
    again = preview_path(cat, pid)
    assert again == path
    assert again.stat().st_mtime_ns == mtime
    cat.close()


def test_preview_uses_the_jpeg_of_a_pair(tmp_path: Path) -> None:
    m, cat = _fresh(tmp_path)
    pair = m.pairs[0]
    path = preview_path(cat, _photo(cat, pair.jpeg))
    with Image.open(path) as img, Image.open(m.path(pair.jpeg)) as src:
        assert img.size == src.size
    cat.close()


def test_preview_unknown_photo(tmp_path: Path) -> None:
    _, cat = _fresh(tmp_path)
    with pytest.raises(KeyError):
        preview_path(cat, 999_999)
    cat.close()


def test_preview_corrupt(tmp_path: Path) -> None:
    m, cat = _fresh(tmp_path)
    with pytest.raises(DecodeError):
        preview_path(cat, _photo(cat, m.corrupt[0]))
    cat.close()


def test_preview_changes_with_file(tmp_path: Path) -> None:
    m, cat = _fresh(tmp_path)
    rel = m.copy_sets[0].files[0]
    pid = _photo(cat, rel)
    before = preview_path(cat, pid)
    m.path(rel).write_bytes(encode_jpeg(scene(77)))
    after = preview_path(cat, pid)
    assert after != before
    cat.close()


def test_preview_of_a_file_that_trips_the_decoder_is_a_decode_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import culler.analyze.decode as decode_mod

    m, cat = _fresh(tmp_path)
    pid = _photo(cat, m.copy_sets[0].files[0])
    shutil.rmtree(cache_dir() / "previews", ignore_errors=True)  # no earlier preview to reuse

    def boom(*_: object, **__: object) -> object:
        raise TypeError("Cannot handle this data type")

    monkeypatch.setattr(decode_mod, "_open_pillow", boom)
    with pytest.raises(DecodeError):
        preview_path(cat, pid)
