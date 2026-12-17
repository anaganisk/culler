from __future__ import annotations

import signal
import sys
import threading
import time
import unicodedata
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from PIL import Image

from culler.analyze import runner
from culler.analyze.cache import cache_dir, write_jpeg
from culler.analyze.hashing import CHUNK, HashStopped, full_hash, quick_hash
from culler.analyze.metrics import hamming
from culler.analyze.runner import AnalyzeReport, analyze_library, confirm_copies, unsigned64
from culler.analyze.worker import Task, run
from culler.catalog.db import Catalog
from culler.scan.scanner import add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, fake_raw, scene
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
    # Every photo has exactly one measured file; only the corrupt ones fail.
    assert len(a) == photos
    assert report.decoder_missing == 0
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


def test_raw_only_is_measured_from_the_raw(
    analysed: tuple[Manifest, Catalog, AnalyzeReport],
) -> None:
    m, cat, _ = analysed
    a, files = analysis(cat), file_rows(cat)
    assert len(m.raw_only) == 3
    for rel in m.raw_only:
        assert files[rel]["needs_analysis"] == 0
        assert files[rel]["quick_hash"] is not None
        row = a[rel]
        assert row["error"] is None, rel
        assert row["sharpness"] is not None and row["thumb"], rel
        assert row["camera"] and row["taken_at"], rel
    leica = a["pairs/IMG_0006.DNG"]
    assert leica["camera"] == "Leica Camera AG LEICA Q2"
    assert leica["taken_at"] == "2024-06-13 10:00:00.250"
    assert leica["tz_offset"] == "+00:00"
    rotated = a[unicodedata.normalize("NFC", "raw/Café 写真/rotated.DNG")]  # non-ASCII folder
    assert (rotated["width"], rotated["height"]) == (400, 600)
    assert (a["raw/no preview.DNG"]["width"], a["raw/no preview.DNG"]["height"]) == (600, 400)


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
    _, cat, lib = _fresh(tmp_path)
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
    assert left == 0
    cat.close()


class _Midway(threading.Event):
    """Not set the first time it is asked, then sets `stop`: a stop in the middle of a file."""

    def __init__(self, stop: threading.Event) -> None:
        super().__init__()
        self.real = stop
        self.asked = 0

    def is_set(self) -> bool:
        self.asked += 1
        if self.asked > 1:
            self.real.set()
        return self.real.is_set()


def test_stop_in_the_middle_of_a_full_hash(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "lib"
    root.mkdir()
    assert_in_temp(root)
    small, big = encode_jpeg(scene(1)), encode_jpeg(scene(2)) + bytes(8 * 1024 * 1024)
    for name, data in (("a1", small), ("a2", small), ("b1", big), ("b2", big)):
        (root / f"{name}.jpg").write_bytes(data)
    stop = threading.Event()
    finished = threading.Semaphore(0)
    midway: list[_Midway] = []

    def watched(path: Path, given: threading.Event | None = None) -> bytes:
        assert given is stop
        if path.name.startswith("a"):
            digest = full_hash(path, given)
            finished.release()
            return digest
        for _ in range(2):  # both small ones are done
            assert finished.acquire(timeout=30)
            finished.release()
        midway.append(_Midway(stop))
        return full_hash(path, midway[-1])

    with closing(Catalog(tmp_path / "catalog.sqlite")) as cat:
        lib = add_library(cat, root)
        scan_library(cat, lib)
        with monkeypatch.context() as patch:
            patch.setattr(runner, "full_hash", watched)
            report = analyze_library(cat, lib, workers=0, stop=stop)
        assert max(m.asked for m in midway) == 2  # really in the middle of one
        assert (report.stopped, report.full_hashed) == (True, 2)
        hashes = {k: v["full_hash"] for k, v in file_rows(cat).items()}
        assert hashes["a1.jpg"] == hashes["a2.jpg"] == full_hash(root / "a1.jpg")
        assert hashes["b1.jpg"] is hashes["b2.jpg"] is None
        report = analyze_library(cat, lib, workers=0, stop=threading.Event())
        assert (report.stopped, report.full_hashed) == (False, 2)
        assert file_rows(cat)["b2.jpg"]["full_hash"] == full_hash(root / "b2.jpg")


@pytest.mark.skipif(sys.platform == "win32", reason="needs sparse files")
def test_stopping_huge_full_hashes_is_quick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "lib"
    root.mkdir()
    assert_in_temp(root)
    for name in ("a.jpg", "b.jpg"):
        with (root / name).open("wb") as fh:
            fh.truncate(64 * 1024**3)  # takes no room, but a minute to hash
    stop = threading.Event()

    def watched(path: Path, given: threading.Event | None = None) -> bytes:
        threading.Timer(0.2, stop.set).start()
        return full_hash(path, given)

    monkeypatch.setattr(runner, "full_hash", watched)
    with closing(Catalog(tmp_path / "catalog.sqlite")) as cat:
        lib = add_library(cat, root)
        scan_library(cat, lib)
        with cat.write() as conn:
            conn.execute("UPDATE files SET quick_hash = x'01'")
        start = time.monotonic()
        assert confirm_copies(cat, lib, stop=stop) == 0
        assert time.monotonic() - start < 10
        assert all(row["full_hash"] is None for row in file_rows(cat).values())


def test_full_hash_with_stop(tmp_path: Path) -> None:
    path = tmp_path / "a"
    path.write_bytes(b"x" * 3_000_000)
    stop = threading.Event()
    assert full_hash(path, stop) == full_hash(path)
    stop.set()
    with pytest.raises(HashStopped):
        full_hash(path, stop)


if sys.platform != "win32":  # it has no signal masks

    def test_ctrl_c_is_never_left_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
        real = signal.pthread_sigmask
        before = real(signal.SIG_BLOCK, ())
        assert signal.SIGINT not in before

        def interrupted(how: int, mask: Any) -> Any:
            old = real(how, mask)
            if how == signal.SIG_BLOCK and signal.SIGINT in mask:
                raise KeyboardInterrupt  # arrives just after the block took hold
            return old

        monkeypatch.setattr(signal, "pthread_sigmask", interrupted)
        try:
            with pytest.raises(KeyboardInterrupt), runner._ctrl_c_blocked():
                pytest.fail("not reached")
            assert real(signal.SIG_BLOCK, ()) == before
        finally:
            real(signal.SIG_SETMASK, before)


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


def test_unsupported_raw_error_reads_plainly(tmp_path: Path) -> None:
    path = tmp_path / "IMG_0003.CR3"
    assert_in_temp(path)
    path.write_bytes(fake_raw("CR3", 3))
    result = run(Task(1, str(path), "raw", True, str(tmp_path / "cache")))
    assert result.error == "Culler can't read this kind of RAW file yet"
    assert result.analysed


# --- one bad photo never stops the run --------------------------------------------------------


def test_unexpected_exception_in_decode_becomes_a_decode_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import culler.analyze.decode as decode_mod

    path = tmp_path / "a.jpg"
    assert_in_temp(path)
    path.write_bytes(encode_jpeg(scene(256, 256)))
    raw = tmp_path / "b.dng"
    raw.write_bytes(fake_raw("DNG", 1))

    def boom(*_: Any, **__: Any) -> Any:
        raise TypeError("Cannot handle this data type: (1, 1, 1), |u1")

    monkeypatch.setattr(decode_mod, "_open_pillow", boom)
    monkeypatch.setattr(decode_mod, "_open_raw", boom)
    for target, role in ((path, "jpeg"), (raw, "raw")):
        with pytest.raises(decode_mod.DecodeError) as err:
            decode_mod.decode(target, role)
        assert "Cannot handle" in str(err.value)
        assert "b'" not in str(err.value)


def test_worker_records_an_error_when_decode_raises_anything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import culler.analyze.worker as worker_mod

    path = tmp_path / "a.jpg"
    assert_in_temp(path)
    path.write_bytes(encode_jpeg(scene(256, 256)))

    def boom(*_: Any, **__: Any) -> Any:
        raise MemoryError("out of memory")

    monkeypatch.setattr(worker_mod, "decode", boom)
    result = run(Task(1, str(path), "jpeg", True, str(tmp_path / "cache")))
    assert result.error
    assert result.analysed


def test_one_undecodable_photo_does_not_stop_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import culler.analyze.decode as decode_mod

    _, cat, lib = _fresh(tmp_path)
    real = decode_mod._open_pillow
    bad = cat.conn.execute(
        "SELECT rel_path FROM files WHERE role = 'jpeg' ORDER BY id LIMIT 1"
    ).fetchone()["rel_path"]

    def flaky(path: Path, edge: int) -> Any:
        if path.name == Path(bad).name:
            raise TypeError("Cannot handle this data type")
        return real(path, edge)

    monkeypatch.setattr(decode_mod, "_open_pillow", flaky)
    report = analyze_library(cat, lib, workers=0)  # in-process, so the patch applies
    assert not report.stopped
    rows = file_rows(cat)
    left = cat.conn.execute(
        "SELECT count(*) FROM files WHERE needs_analysis = 1 AND role != 'xmp'"
    ).fetchone()[0]
    assert left == 0
    assert analysis(cat)[bad]["error"]
    assert report.analysed > 0
    assert sum(1 for v in analysis(cat).values() if not v["error"]) > 0
    assert rows
    cat.close()


def test_concurrent_cache_writes_of_one_key(tmp_path: Path) -> None:
    root = tmp_path / "cache"
    assert_in_temp(root)
    rel = "previews/00/1-abcd.jpg"
    errors: list[BaseException] = []

    def write(i: int) -> None:
        try:
            for _ in range(5):
                write_jpeg(root, rel, Image.new("RGB", (400 + i, 300), (i * 20, 90, 30)))
        except BaseException as exc:
            errors.append(exc)

    threads = [threading.Thread(target=write, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    folder = root / "previews" / "00"
    assert [p.name for p in folder.iterdir()] == ["1-abcd.jpg"]
    with Image.open(folder / "1-abcd.jpg") as img:
        img.load()
        assert img.size[1] == 300
