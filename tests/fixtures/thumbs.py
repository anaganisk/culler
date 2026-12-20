"""Libraries with real cached thumbnails for the embed step, and the tiny model installed."""

from __future__ import annotations

import hashlib
from dataclasses import replace
from pathlib import Path

from culler.ai import models
from culler.ai.models import DINOV2_SMALL, ModelSpec
from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.scan.scanner import add_library, scan_library
from tests.fake_ort import TINY_MODEL
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, scene


def embed_library_fixture(tmp_path: Path, n: int, *, raw_pairs: int = 0) -> tuple[Catalog, int]:
    """A library of `n` small real JPEGs, the first `raw_pairs` of them with a stub RAW and an
    xmp sidecar beside them, scanned and analysed with `workers=0` (so the thumbnails are in
    `cache_dir()`). The catalog lives in `tmp_path / "catalog"`."""
    root = tmp_path / "library"
    assert_in_temp(root)
    folder = root / "photos"
    folder.mkdir(parents=True, exist_ok=True)
    for i in range(n):
        (folder / f"IMG_{i:04d}.JPG").write_bytes(encode_jpeg(scene(i, 320, 240), quality=80))
        if i < raw_pairs:
            (folder / f"IMG_{i:04d}.CR3").write_bytes(b"stub raw")
            (folder / f"IMG_{i:04d}.xmp").write_bytes(b"<x:xmpmeta/>")
    catalog = Catalog(tmp_path / "catalog" / "catalog.sqlite")
    lib = add_library(catalog, root)
    scan_library(catalog, lib)
    analyze_library(catalog, lib, workers=0)
    return catalog, lib


def tiny_spec() -> ModelSpec:
    """The registry entry, pointed at the tiny test model."""
    data = TINY_MODEL.read_bytes()
    return replace(DINOV2_SMALL, size=len(data), sha256=hashlib.sha256(data).hexdigest())


def install_tiny(home: Path) -> ModelSpec:
    """Put the tiny model in `home` under its registry name; returns its spec."""
    spec = tiny_spec()
    models.install_file(TINY_MODEL, home, spec)
    return spec


def seed_thumbnails(catalog: Catalog, root: Path, cache: Path, n: int) -> int:
    """A library of `n` measured photos with no files on disk: catalog rows, and a varied
    480x320 JPEG thumbnail for each written straight to `cache`, with no analysis. 64 distinct
    scenes are encoded once and their bytes reused, so 20,000 thumbnails take seconds. Returns
    the library id."""
    assert_in_temp(root)
    assert_in_temp(cache)
    root.mkdir(parents=True, exist_ok=True)
    scenes = [encode_jpeg(scene(i, 480, 320), quality=80) for i in range(64)]
    lib = add_library(catalog, root)
    with catalog.write() as conn:
        for i in range(n):
            rel = f"thumbs/{i % 256:02x}/{i}.jpg"
            target = cache.joinpath(*rel.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(scenes[i % len(scenes)])
            photo = conn.execute(
                "INSERT INTO photos (library_id, folder, key) VALUES (?, '', ?)", (lib, f"p{i}")
            ).lastrowid
            file_id = conn.execute(
                "INSERT INTO files (library_id, photo_id, rel_path, role, size, mtime_ns, "
                "needs_analysis) VALUES (?, ?, ?, 'jpeg', 1, 1, 0)",
                (lib, photo, f"p{i}.jpg"),
            ).lastrowid
            conn.execute(
                "INSERT INTO analysis (file_id, thumb, analyzed_at) VALUES (?, ?, 0)",
                (file_id, rel),
            )
    return lib
