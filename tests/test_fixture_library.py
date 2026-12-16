"""Checks that the synthetic library is what its manifest says it is."""

from __future__ import annotations

import hashlib
import unicodedata
from pathlib import Path

import numpy as np
import pytest
from PIL import Image, UnidentifiedImageError
from PIL.ExifTags import IFD, Base

from tests.fixtures import assert_in_temp
from tests.fixtures.images import RGB, laplacian_variance
from tests.fixtures.library import Manifest, build_library, os_path

QUICK_HASH_CHUNK = 64 * 1024


def p(m: Manifest, rel: str) -> Path:
    return os_path(m.path(rel))


def pixels(m: Manifest, rel: str) -> RGB:
    with Image.open(p(m, rel)) as img:
        return np.asarray(img.convert("RGB"))


def blake2(path: Path) -> str:
    return hashlib.blake2b(path.read_bytes()).hexdigest()


def test_library_is_in_temp(synthetic_library: Manifest) -> None:
    assert_in_temp(Path(synthetic_library.root))


def test_every_manifest_file_exists(synthetic_library: Manifest) -> None:
    m = synthetic_library
    assert len(m.files) >= 90
    missing = [rel for rel in m.files if not p(m, rel).is_file()]
    assert missing == []


def test_every_jpeg_decodes(synthetic_library: Manifest) -> None:
    m = synthetic_library
    for rel, entry in m.files.items():
        if entry.kind == "jpeg":
            with Image.open(p(m, rel)) as img:
                img.load()


def test_same_seed_same_bytes(tmp_path: Path) -> None:
    a = build_library(tmp_path / "a")
    b = build_library(tmp_path / "b")
    c = build_library(tmp_path / "c", seed=1)
    assert a.files.keys() == b.files.keys()
    for rel in a.files:
        assert p(a, rel).read_bytes() == p(b, rel).read_bytes(), rel
    differing = [
        rel
        for rel in a.files
        if a.files[rel].kind == "jpeg" and p(a, rel).read_bytes() != p(c, rel).read_bytes()
    ]
    assert differing, "a different seed should give different photos"


def test_exif_reads_back(synthetic_library: Manifest) -> None:
    m = synthetic_library
    fuji = m.bursts[0]
    with Image.open(p(m, fuji.frames[1])) as img:
        exif = img.getexif()
        sub = exif.get_ifd(IFD.Exif)
    assert exif[Base.Make] == "FUJIFILM"
    assert exif[Base.Model] == "X-T5"
    assert sub[Base.DateTimeOriginal] == "2024:06:01 10:00:00"
    assert sub[Base.SubsecTimeOriginal] == "100"
    assert sub[Base.OffsetTimeOriginal] == "+00:00"


def test_burst_timing_and_picks(synthetic_library: Manifest) -> None:
    m = synthetic_library
    assert [len(b.frames) for b in m.bursts] == [3, 5, 7, 3, 3]
    for burst in m.bursts:
        scores = {f: laplacian_variance(pixels(m, f)) for f in burst.frames}
        assert max(scores, key=scores.__getitem__) == burst.pick, burst.camera
        subsecs = []
        for f in burst.frames:
            with Image.open(p(m, f)) as img:
                subsecs.append(img.getexif().get_ifd(IFD.Exif)[Base.SubsecTimeOriginal])
        assert subsecs == sorted(subsecs)
    nikon, iphone = m.bursts[3], m.bursts[4]
    assert {Path(f).parent for f in nikon.frames + iphone.frames} == {Path("bursts/two cameras")}
    assert nikon.camera != iphone.camera


def test_soft_frames_are_softer(synthetic_library: Manifest) -> None:
    m = synthetic_library
    assert {s.kind for s in m.soft} == {"gaussian", "motion"}
    for s in m.soft:
        assert laplacian_variance(pixels(m, s.blurred)) < 0.5 * laplacian_variance(
            pixels(m, s.sharp)
        )


def test_exposure_extremes(synthetic_library: Manifest) -> None:
    m = synthetic_library

    def share(rel: str, cond: str) -> float:
        luma = pixels(m, rel).mean(axis=2)
        return float((luma >= 250).mean() if cond == "high" else (luma <= 5).mean())

    normal = m.exposure_control[0]
    assert share(m.blown[0], "high") > 0.3 > share(normal, "high")
    assert share(m.crushed[0], "low") > 0.3 > share(normal, "low")


def test_noise_rises_with_iso(synthetic_library: Manifest) -> None:
    m = synthetic_library
    clean = pixels(m, m.noisy[0].clean).astype(np.float32)
    spread = [float((pixels(m, n.path) - clean).std()) for n in m.noisy]
    assert spread == sorted(spread)
    assert spread[0] > 3


def test_copies_are_byte_identical(synthetic_library: Manifest) -> None:
    m = synthetic_library
    for cs in m.copy_sets:
        assert len({blake2(p(m, f)) for f in cs.files}) == 1
        assert len({Path(f).parent for f in cs.files}) == len(cs.files)
    keeper = m.copy_sets[0].keeper
    assert keeper is not None
    assert any(pair.jpeg == keeper for pair in m.pairs)
    assert any(s.photo == keeper for s in m.sidecars)


def test_quick_hash_trap(synthetic_library: Manifest) -> None:
    m = synthetic_library
    trap = m.quick_hash_trap
    assert trap is not None
    a, b = p(m, trap.a).read_bytes(), p(m, trap.b).read_bytes()
    assert len(a) == len(b)
    assert trap.max_equal_chunk >= QUICK_HASH_CHUNK
    n = trap.max_equal_chunk
    assert a[:n] == b[:n]
    assert a[-n:] == b[-n:]
    assert hashlib.blake2b(a).digest() != hashlib.blake2b(b).digest()


def test_lookalikes_differ_in_bytes_and_date(synthetic_library: Manifest) -> None:
    m = synthetic_library
    big, small = m.lookalikes[0]
    assert m.files[big].scene == m.files[small].scene
    assert blake2(p(m, big)) != blake2(p(m, small))
    dates = set()
    for f in (big, small):
        with Image.open(p(m, f)) as img:
            dates.add(img.getexif().get_ifd(IFD.Exif)[Base.DateTimeOriginal][:7])
    assert dates == {"2023:05", "2023:11"}


def test_raw_pairs_share_folder_and_stem(synthetic_library: Manifest) -> None:
    m = synthetic_library
    assert len(m.pairs) >= 12
    case_mismatch = 0
    for pair in m.pairs:
        j, r = Path(pair.jpeg), Path(pair.raw)
        assert j.parent == r.parent
        assert j.stem.casefold() == r.stem.casefold()
        case_mismatch += j.stem != r.stem
        assert m.files[pair.raw].kind == "raw"
        assert p(m, pair.raw).read_bytes().startswith(b"CULLER-FAKE-RAW")
    assert case_mismatch >= 1
    assert m.raw_only and all(m.files[r].kind == "raw" for r in m.raw_only)


def test_sidecars(synthetic_library: Manifest) -> None:
    m = synthetic_library
    assert {s.style for s in m.sidecars} == {"stem", "full-name", "orphan"}
    for s in m.sidecars:
        assert b'xmp:Rating="' in p(m, s.xmp).read_bytes()
        if s.photo is not None:
            assert s.xmp.split("/")[-1].split(".")[0] == Path(s.photo).stem


def test_exif_edge_cases(synthetic_library: Manifest) -> None:
    m = synthetic_library
    with Image.open(p(m, m.rotated[0])) as img:
        assert img.getexif()[Base.Orientation] == 6
    with Image.open(p(m, m.no_exif[0])) as img:
        assert len(img.getexif()) == 0


def test_corrupt_files_fail_to_decode(synthetic_library: Manifest) -> None:
    m = synthetic_library
    assert len(m.corrupt) == 3
    for rel in m.corrupt:
        with pytest.raises((OSError, UnidentifiedImageError)), Image.open(p(m, rel)) as img:
            img.load()


def test_awkward_paths(synthetic_library: Manifest) -> None:
    m = synthetic_library
    nfc, nfd = m.unicode_nfc[0], m.unicode_nfd[0]
    assert unicodedata.is_normalized("NFC", nfc) and not unicodedata.is_normalized("NFD", nfc)
    assert unicodedata.is_normalized("NFD", nfd) and not unicodedata.is_normalized("NFC", nfd)
    assert any(" " in rel for rel in m.files)
    assert any("\U0001f305" in rel for rel in m.files)
    assert m.long_path is not None
    assert len(str(m.path(m.long_path))) > 260


def test_skip_targets_hold_photos(synthetic_library: Manifest) -> None:
    m = synthetic_library
    for d in m.skip_dirs:
        assert any(rel.startswith(d + "/") for rel in m.files), d
    assert any(Path(f).name.startswith("._") for f in m.skip_files)


def test_symlinks(synthetic_library: Manifest) -> None:
    m = synthetic_library
    if not m.symlinks_supported:
        pytest.skip("symlinks need extra privileges on this Windows machine")
    assert m.outside_dir is not None
    for rel in m.symlinks:
        assert m.path(rel).is_symlink(), rel
    outside = m.path("links/outside.jpg").resolve()
    assert not outside.is_relative_to(Path(m.root).resolve())


def test_case_clash(synthetic_library: Manifest) -> None:
    m = synthetic_library
    if m.case_clash is None:
        pytest.skip("case-insensitive file system")
    a, b = m.case_clash
    assert a.casefold() == b.casefold()
    assert p(m, a).read_bytes() != p(m, b).read_bytes()
