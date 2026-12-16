from __future__ import annotations

import io
import sys
import threading
import types
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from culler.analyze.cache import cache_dir
from culler.analyze.hashing import CHUNK, full_hash, quick_hash
from culler.analyze.metrics import hamming
from culler.analyze.runner import AnalyzeReport, analyze_library, unsigned64
from culler.catalog.db import Catalog
from culler.scan.scanner import add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, scene
from tests.fixtures.library import Manifest, build_library

Row = dict[str, Any]


def analysis(cat: Catalog) -> dict[str, Row]:
    """rel_path -> analysis row (only files that have one)."""
    rows = cat.conn.execute(
        "SELECT f.rel_path, a.* FROM analysis a JOIN files f ON f.id = a.file_id"
    ).fetchall()
    return {r["rel_path"]: dict(r) for r in rows}


def file_rows(cat: Catalog) -> dict[str, Row]:
    return {r["rel_path"]: dict(r) for r in cat.conn.execute("SELECT * FROM files")}


@pytest.fixture(scope="module")
def analysed(
    synthetic_library: Manifest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[tuple[Manifest, Catalog, AnalyzeReport]]:
    cat = Catalog(tmp_path_factory.mktemp("analyse-catalog") / "catalog.sqlite")
    lib = add_library(cat, Path(synthetic_library.root))
    scan_library(cat, lib)
    report = analyze_library(cat, lib, workers=0)
    yield synthetic_library, cat, report
    cat.close()


def test_every_photo_is_measured_or_explained(
    analysed: tuple[Manifest, Catalog, AnalyzeReport],
) -> None:
    m, cat, report = analysed
    a = analysis(cat)
    photos = cat.conn.execute(
        "SELECT count(DISTINCT photo_id) FROM files WHERE photo_id IS NOT NULL"
    ).fetchone()[0]
    # Every photo has exactly one measured file, except RAW-only ones (rawpy isn't installed).
    assert len(a) == photos - len(m.raw_only)
    assert report.decoder_missing == len(m.raw_only)
    for rel in m.corrupt:
        assert a[rel]["error"], rel
        assert a[rel]["sharpness"] is None
    ok = [r for r in a.values() if r["error"] is None]
    assert all(r["sharpness"] is not None and r["thumb"] for r in ok)
    assert report.errors == len(m.corrupt)


def test_raw_half_of_a_pair_is_hashed_not_measured(
    analysed: tuple[Manifest, Catalog, AnalyzeReport],
) -> None:
    m, cat, _ = analysed
    a, files = analysis(cat), file_rows(cat)
    for pair in m.pairs:
        assert pair.jpeg in a
        assert pair.raw not in a
        assert files[pair.raw]["quick_hash"] is not None
        assert files[pair.raw]["needs_analysis"] == 0


def test_raw_only_stays_queued_without_the_extra(
    analysed: tuple[Manifest, Catalog, AnalyzeReport],
) -> None:
    m, cat, _ = analysed
    files = file_rows(cat)
    for rel in m.raw_only:
        assert files[rel]["needs_analysis"] == 1
        assert files[rel]["quick_hash"] is not None


def test_soft_frames_score_lower(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    a = analysis(cat)
    for s in m.soft:
        assert a[s.blurred]["sharpness"] < 0.5 * a[s.sharp]["sharpness"], s


def test_burst_pick_is_sharpest(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    a = analysis(cat)
    for b in m.bursts:
        best = max(b.frames, key=lambda f: a[f]["sharpness"])
        assert best == b.pick, b.camera


def test_exposure_flags(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    a = analysis(cat)
    normal = a[m.exposure_control[0]]
    assert a[m.blown[0]]["highlights"] > 0.3 > normal["highlights"]
    assert a[m.crushed[0]]["shadows"] > 0.3 > normal["shadows"]


def test_noise_rises_with_iso(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    a = analysis(cat)
    levels = [a[m.noisy[0].clean]["noise"]] + [a[n.path]["noise"] for n in m.noisy]
    assert levels == sorted(levels)
    assert levels[-1] > 3 * levels[0]


def test_phash_finds_lookalikes(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    a = analysis(cat)

    def ph(rel: str) -> int:
        return unsigned64(a[rel]["phash"])

    big, small = m.lookalikes[0]
    assert hamming(ph(big), ph(small)) <= 8
    for b in m.bursts:
        assert all(hamming(ph(b.frames[0]), ph(f)) <= 12 for f in b.frames)
    # Different scenes are far apart.
    sharp = [s.sharp for s in m.soft]
    for i, x in enumerate(sharp):
        for y in sharp[i + 1 :]:
            assert hamming(ph(x), ph(y)) > 16


def test_exif_and_size(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    a = analysis(cat)
    frame = a[m.bursts[0].frames[1]]
    assert frame["taken_at"] == "2024-06-01 10:00:00.100"
    assert frame["tz_offset"] == "+00:00"
    assert frame["camera"] == "FUJIFILM X-T5"
    assert (frame["width"], frame["height"]) == (600, 400)
    rotated = a[m.rotated[0]]
    assert (rotated["width"], rotated["height"]) == (400, 600)
    assert a[m.no_exif[0]]["taken_at"] is None
    copy = a[m.copy_sets[0].files[0]]
    assert (copy["width"], copy["height"]) == (1200, 800)


def test_heic_is_measured(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    row = analysis(cat)[m.heic[0]]
    assert row["error"] is None
    assert row["camera"] == "Apple iPhone 15 Pro"


def test_thumbnails_live_in_the_cache(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, _ = analysed
    root = cache_dir()
    assert_in_temp(root)
    for row in analysis(cat).values():
        if row["thumb"]:
            with Image.open(root / row["thumb"]) as img:
                assert max(img.size) <= 480
    # Nothing written inside the library.
    assert not any(Path(m.root).rglob("*.tmp"))


def test_full_hash_only_for_candidates(analysed: tuple[Manifest, Catalog, AnalyzeReport]) -> None:
    m, cat, report = analysed
    files = file_rows(cat)
    for cs in m.copy_sets:
        hashes = {files[f]["full_hash"] for f in cs.files}
        assert len(hashes) == 1 and None not in hashes
    trap = m.quick_hash_trap
    assert trap is not None
    ta, tb = files[trap.a], files[trap.b]
    assert ta["quick_hash"] == tb["quick_hash"]  # the trap works on our quick hash
    assert ta["full_hash"] and tb["full_hash"] and ta["full_hash"] != tb["full_hash"]
    candidates = sum(len(cs.files) for cs in m.copy_sets) + 2
    assert report.full_hashed == candidates
    assert sum(r["full_hash"] is not None for r in files.values()) == candidates


# --- runs on their own small libraries --------------------------------------------------------


def _fresh(tmp_path: Path) -> tuple[Manifest, Catalog, int]:
    assert_in_temp(tmp_path)
    m = build_library(tmp_path / "lib")
    cat = Catalog(tmp_path / "catalog.sqlite")
    lib = add_library(cat, Path(m.root))
    scan_library(cat, lib)
    return m, cat, lib


def test_stop_and_resume(tmp_path: Path) -> None:
    m, cat, lib = _fresh(tmp_path)
    stop = threading.Event()
    first = analyze_library(cat, lib, workers=0, stop=stop, progress=lambda done, _: stop.set())
    assert first.stopped
    left = cat.conn.execute("SELECT count(*) FROM files WHERE needs_analysis = 1").fetchone()[0]
    assert left > 0
    second = analyze_library(cat, lib, workers=0)
    assert not second.stopped
    assert first.hashed + second.hashed >= first.total
    left = cat.conn.execute(
        "SELECT count(*) FROM files WHERE needs_analysis = 1 AND role != 'xmp'"
    ).fetchone()[0]
    assert left == len(m.raw_only)
    cat.close()


def test_process_pool_matches_in_process(tmp_path: Path) -> None:
    _, cat, lib = _fresh(tmp_path)
    analyze_library(cat, lib, workers=2)
    pooled = {k: (v["sharpness"], v["phash"], v["error"]) for k, v in analysis(cat).items()}
    with cat.write() as conn:
        conn.execute("DELETE FROM analysis")
        conn.execute("UPDATE files SET needs_analysis = 1, quick_hash = NULL, full_hash = NULL")
    analyze_library(cat, lib, workers=0)
    inline = {k: (v["sharpness"], v["phash"], v["error"]) for k, v in analysis(cat).items()}
    assert pooled == inline
    cat.close()


def test_changed_file_is_reanalysed(tmp_path: Path) -> None:
    m, cat, lib = _fresh(tmp_path)
    analyze_library(cat, lib, workers=0)
    target = m.copy_sets[0].files[1]
    before = analysis(cat)[target]
    m.path(target).write_bytes(encode_jpeg(scene(999), quality=90))
    scan_library(cat, lib)
    assert file_rows(cat)[target]["full_hash"] is None
    analyze_library(cat, lib, workers=0)
    after = analysis(cat)[target]
    assert after["phash"] != before["phash"]
    assert after["thumb"] != before["thumb"]
    cat.close()


def test_raw_only_with_rawpy(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """With the `raw` extra installed, the embedded preview is used. rawpy is faked here:
    there is no real RAW file in the fixtures yet."""
    m, cat, lib = _fresh(tmp_path)
    preview = encode_jpeg(scene(4242, 900, 600), quality=90)

    class Thumb:
        format = "jpeg"
        data = preview

    class Raw:
        def __enter__(self) -> Raw:
            return self

        def __exit__(self, *exc: object) -> None:
            return None

        def extract_thumb(self) -> Thumb:
            return Thumb()

    fake = types.ModuleType("rawpy")
    fake.imread = lambda path: Raw()  # type: ignore[attr-defined]
    fake.ThumbFormat = types.SimpleNamespace(JPEG="jpeg", BITMAP="bitmap")  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rawpy", fake)

    report = analyze_library(cat, lib, workers=0)
    assert report.decoder_missing == 0
    row = analysis(cat)[m.raw_only[0]]
    assert row["error"] is None
    assert (row["width"], row["height"]) == (900, 600)
    cat.close()


def test_quick_hash_reads_only_the_ends(tmp_path: Path) -> None:
    a, b = tmp_path / "a.bin", tmp_path / "b.bin"
    body = bytes(range(256)) * 2048  # 512 KiB
    a.write_bytes(body)
    b.write_bytes(body[: 3 * CHUNK] + b"\xff" + body[3 * CHUNK + 1 :])
    assert quick_hash(a) == quick_hash(b)
    assert full_hash(a) != full_hash(b)
    small = tmp_path / "small.bin"
    small.write_bytes(b"tiny")
    assert quick_hash(small) != quick_hash(tmp_path / "a.bin")
    assert io.BytesIO  # keep the import used in older Pythons' linters
