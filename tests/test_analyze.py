from __future__ import annotations

import errno
import os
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

from culler.analyze import cache as cache_mod
from culler.analyze import runner, signals
from culler.analyze.cache import cache_dir, write_jpeg
from culler.analyze.decode import DecodeError, DecoderMissing, decode
from culler.analyze.hashing import CHUNK, HashStopped, full_hash, quick_hash
from culler.analyze.metrics import hamming
from culler.analyze.rawmeta import read_raw_metadata
from culler.analyze.runner import (
    AnalyzeReport,
    analyze_library,
    confirm_copies,
    unsigned64,
)
from culler.analyze.worker import Task, run
from culler.catalog.db import Catalog
from culler.paths import LibraryUnreachable
from culler.scan.scanner import add_library, scan_library
from tests.fixtures import assert_in_temp
from tests.fixtures.dng import make_dng
from tests.fixtures.drive import unplug as unplug_drive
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


def _sorted(cat: Catalog) -> bool:
    return bool(cat.conn.execute("SELECT sorted FROM libraries").fetchone()[0])


def test_new_results_make_the_groups_outdated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    same = encode_jpeg(scene(1, 160, 128))
    _, cat, lib = _small(tmp_path, {"a.jpg": same, "b.jpg": same})
    with closing(cat):
        with monkeypatch.context() as patch:
            patch.setattr(runner, "confirm_copies", lambda *args, **more: 0)
            cat.conn.execute("UPDATE libraries SET sorted = 1")
            analyze_library(cat, lib, workers=0)
            assert not _sorted(cat)
        cat.conn.execute("UPDATE libraries SET sorted = 1")
        assert analyze_library(cat, lib, workers=0).full_hashed == 2
        assert not _sorted(cat)
        cat.conn.execute("UPDATE libraries SET sorted = 1")
        assert analyze_library(cat, lib, workers=0).full_hashed == 0
        assert _sorted(cat)  # nothing new


def test_comparing_copies_tells_how_far_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    same = encode_jpeg(scene(1, 160, 128))
    files = {f"{n}.jpg": same for n in range(5)} | {"x.jpg": encode_jpeg(scene(2, 160, 128))}
    _, cat, lib = _small(tmp_path, files)
    monkeypatch.setattr(runner, "PAGE", 2)
    seen: list[tuple[int, int]] = []
    with closing(cat):
        analyze_library(cat, lib, workers=0, comparing=lambda *at: seen.append(at))
        assert seen == [(n, 5) for n in range(6)]
        seen.clear()
        analyze_library(cat, lib, workers=0, comparing=lambda *at: seen.append(at))
        assert seen == []  # there is nothing to compare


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
            with pytest.raises(KeyboardInterrupt), signals.terminal_signals_blocked():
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


class _ReplaceFails:
    """Windows rules for `write_jpeg`: `Path.replace` refuses `times` times (None: always)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, error: OSError, times: int | None) -> None:
        self.calls = 0
        self.sleeps: list[float] = []
        real = Path.replace
        outer = self

        def replace(path: Path, target: Any) -> Path:
            outer.calls += 1
            if times is None or outer.calls <= times:
                raise error
            return real(path, target)

        monkeypatch.setattr(cache_mod, "_WINDOWS", True)
        monkeypatch.setattr(cache_mod, "_sleep", self.sleeps.append)
        monkeypatch.setattr(Path, "replace", replace)


def _leftovers(folder: Path) -> list[str]:
    return sorted(p.name for p in folder.iterdir())


def test_a_thumbnail_write_on_windows_retries_a_busy_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cache"
    assert_in_temp(root)
    rel = "thumbs/00/1-abcd.jpg"
    fails = _ReplaceFails(monkeypatch, PermissionError(13, "in use"), 2)
    write_jpeg(root, rel, Image.new("RGB", (40, 30), (9, 9, 9)))
    assert fails.calls == 3
    assert len(fails.sleeps) == 2
    assert all(0.02 <= s <= 0.08 for s in fails.sleeps)
    assert _leftovers(root / "thumbs" / "00") == ["1-abcd.jpg"]
    with Image.open(root / rel) as img:
        assert img.size == (40, 30)


def test_a_busy_thumbnail_that_is_already_there_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cache"
    assert_in_temp(root)
    rel = "thumbs/00/1-abcd.jpg"
    write_jpeg(root, rel, Image.new("RGB", (40, 30), (9, 9, 9)))
    before = (root / rel).read_bytes()
    fails = _ReplaceFails(monkeypatch, PermissionError(13, "in use"), None)
    write_jpeg(root, rel, Image.new("RGB", (80, 60), (200, 9, 9)))
    assert fails.calls == 5
    assert (root / rel).read_bytes() == before
    assert _leftovers(root / "thumbs" / "00") == ["1-abcd.jpg"]


def test_a_busy_thumbnail_that_is_not_there_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cache"
    assert_in_temp(root)
    fails = _ReplaceFails(monkeypatch, PermissionError(13, "in use"), None)
    with pytest.raises(PermissionError):
        write_jpeg(root, "thumbs/00/1-abcd.jpg", Image.new("RGB", (40, 30)))
    assert fails.calls == 5
    assert _leftovers(root / "thumbs" / "00") == []


def test_a_full_disk_is_not_retried(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "cache"
    assert_in_temp(root)
    fails = _ReplaceFails(monkeypatch, OSError(errno.ENOSPC, "No space left"), None)
    with pytest.raises(OSError) as raised:
        write_jpeg(root, "thumbs/00/1-abcd.jpg", Image.new("RGB", (40, 30)))
    assert raised.value.errno == errno.ENOSPC
    assert fails.calls == 1
    assert fails.sleeps == []
    assert _leftovers(root / "thumbs" / "00") == []


def test_a_busy_file_is_not_retried_off_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "cache"
    assert_in_temp(root)
    fails = _ReplaceFails(monkeypatch, PermissionError(13, "no"), None)
    monkeypatch.setattr(cache_mod, "_WINDOWS", False)
    with pytest.raises(PermissionError):
        write_jpeg(root, "thumbs/00/1-abcd.jpg", Image.new("RGB", (40, 30)))
    assert fails.calls == 1
    assert _leftovers(root / "thumbs" / "00") == []


# --- The disk refuses, or the picture is damaged -------------------------------------------------


def _small(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, Catalog, int]:
    """A scanned library of these files."""
    root = tmp_path / "lib"
    assert_in_temp(root)
    root.mkdir()
    for name, data in files.items():
        (root / name).write_bytes(data)
    cat = Catalog(tmp_path / "catalog.sqlite")
    lib = add_library(cat, root)
    scan_library(cat, lib)
    return root, cat, lib


def _queued(cat: Catalog) -> set[str]:
    rows = cat.conn.execute(
        "SELECT rel_path FROM files WHERE needs_analysis = 1 AND role != 'xmp' "
        "AND state = 'present'"
    )
    return {str(r[0]) for r in rows}


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX permissions")
def test_files_without_permission_are_read_once_it_is_back(tmp_path: Path) -> None:
    """A photo, a RAW on its own, and the RAW half of a pair, which is only hashed."""
    pair = encode_jpeg(scene(1))
    files = {
        "alone.jpg": encode_jpeg(scene(2)),
        "fine.jpg": encode_jpeg(scene(3)),
        "pair.jpg": pair,
        "pair.cr3": fake_raw("cr3", seed=1),
        "raw.dng": make_dng(seed=2),
    }
    root, cat, lib = _small(tmp_path, files)
    closed = {"alone.jpg", "pair.cr3", "raw.dng"}
    with closing(cat):
        for name in closed:
            (root / name).chmod(0)
        if os.access(root / "alone.jpg", os.R_OK):
            pytest.skip("this user may read everything")
        for _ in range(2):
            report = analyze_library(cat, lib, workers=0)
            assert (report.errors, _queued(cat)) == (3, closed)
            a = analysis(cat)
            for name in closed:
                assert a[name]["error"] == "Couldn't read the file: Permission denied"
        assert a["fine.jpg"]["error"] is None
        for name in closed:
            (root / name).chmod(0o644)
        report = analyze_library(cat, lib, workers=0)
        assert (report.total, report.hashed, _queued(cat)) == (3, 3, set())
        a = analysis(cat)
        assert a["alone.jpg"]["error"] is None and a["alone.jpg"]["thumb"]
        assert "pair.cr3" not in a  # or the error would show if its JPEG went away
        (root / "pair.jpg").unlink()
        scan_library(cat, lib)
        analyze_library(cat, lib, workers=0)
        assert analysis(cat)["pair.cr3"]["error"] != "Couldn't read the file: Permission denied"


def test_damaged_pictures_are_not_queued_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The disk gives every byte of them. Pillow and LibRaw still say OSError and "Input/output
    error" for some, and a wrong position in the file even comes with an error number."""
    good = encode_jpeg(scene(1, 1200, 800))
    files = {
        "cut.jpg": good[: len(good) // 2],
        "empty.jpg": b"",
        "not a picture.jpg": b"hello " * 1000,
        "seeks back.jpg": good,
        "cut.dng": b"II*\0" + bytes(50),
        "other.cr3": fake_raw("cr3", seed=1),
        "cut.tif": b"II*\0\x08\0\0\0" + b"\xff" * 64,
    }
    _, cat, lib = _small(tmp_path, files)
    real = Image.open

    def opened(path: Any, *args: Any) -> Any:
        if isinstance(path, Path) and path.name == "seeks back.jpg":
            with path.open("rb") as fh:
                fh.seek(-5)
        return real(path, *args)

    monkeypatch.setattr(Image, "open", opened)
    with closing(cat):
        report = analyze_library(cat, lib, workers=0)
        assert (report.errors, _queued(cat)) == (len(files), set())
        a = analysis(cat)
        assert "Invalid argument" in a["seeks back.jpg"]["error"]
        assert a["cut.dng"]["error"] == "Couldn't open the photo: Input/output error"
        assert analyze_library(cat, lib, workers=0).total == 0


@pytest.mark.parametrize("name", ["a.jpg", "a.dng", "a.tif"])
@pytest.mark.parametrize("how", ["error", "gone"])
def test_a_disk_that_refuses_partway_leaves_the_photo_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, how: str
) -> None:
    """The quick hash could still be read. Then the disk gives up, or the file isn't there."""
    import culler.analyze.worker as worker_mod

    data = make_dng(seed=1) if name.endswith("dng") else encode_jpeg(scene(1))
    root, cat, lib = _small(tmp_path, {name: data})
    real = decode

    def failing(path: Path, role: str) -> Any:
        if how == "error":
            refused = OSError(errno.EIO, os.strerror(errno.EIO))
            raise DecodeError(str(refused)) from refused
        path.rename(root / "away")
        return real(path, role)

    with closing(cat):
        with monkeypatch.context() as patch:
            patch.setattr(worker_mod, "decode", failing)
            report = analyze_library(cat, lib, workers=0)
        assert (report.analysed, report.errors, _queued(cat)) == (0, 1, {name})
        number = errno.EIO if how == "error" else errno.ENOENT
        assert analysis(cat)[name]["error"] == f"Couldn't read the file: {os.strerror(number)}"
        if how == "gone":
            (root / "away").rename(root / name)
        analyze_library(cat, lib, workers=0)
        assert (_queued(cat), analysis(cat)[name]["error"]) == (set(), None)


def test_a_raw_that_goes_away_before_its_header_is_read_stays_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its capture time and camera would be missing for good otherwise."""
    import culler.analyze.decode as decode_mod

    root, cat, lib = _small(tmp_path, {"a.dng": make_dng(seed=1)})
    real = read_raw_metadata

    def late(path: Path) -> Any:
        path.rename(root / "away")
        return real(path)

    with closing(cat):
        with monkeypatch.context() as patch:
            patch.setattr(decode_mod, "read_raw_metadata", late)
            analyze_library(cat, lib, workers=0)
        assert _queued(cat) == {"a.dng"}


def test_a_raw_culler_cannot_open_is_not_read_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A library can hold thousands of them, each of 50 MB."""
    path = tmp_path / "a.cr3"
    path.write_bytes(fake_raw("cr3", seed=1) + bytes(8_000_000))
    read = 0
    real = Path.open

    class Counting:
        def __init__(self, fh: Any) -> None:
            self.fh = fh

        def __enter__(self) -> Counting:
            return self

        def __exit__(self, *exc: object) -> None:
            self.fh.close()

        def __getattr__(self, name: str) -> Any:
            return getattr(self.fh, name)

        def read(self, *args: Any) -> Any:
            nonlocal read
            data = self.fh.read(*args)
            read += len(data)
            return data

    monkeypatch.setattr(Path, "open", lambda self, *a, **k: Counting(real(self, *a, **k)))
    result = run(Task(1, str(path), "raw", True, str(tmp_path / "cache")))
    assert (result.unread, result.error) == (False, "Culler can't read this kind of RAW file yet")
    assert 0 < read < 1_500_000


def test_an_unreachable_library_is_not_analysed(tmp_path: Path) -> None:
    root, cat, lib = _small(tmp_path, {"a.jpg": encode_jpeg(scene(1))})
    with closing(cat):
        root.rename(tmp_path / "unplugged")
        with pytest.raises(LibraryUnreachable) as info:
            analyze_library(cat, lib, workers=0)
        assert str(info.value) == (f"Culler can't reach {root}. Connect the drive and try again.")
        assert (analysis(cat), _queued(cat)) == ({}, {"a.jpg"})


@pytest.mark.parametrize("workers", [0, 2])
def test_a_drive_unplugged_during_analysis(tmp_path: Path, workers: int) -> None:
    count = 60
    files = {f"{n:02}.jpg": encode_jpeg(scene(n + 1)) for n in range(count)}
    root, cat, lib = _small(tmp_path, files)
    away = tmp_path / "unplugged"

    def unplug(done: int, total: int) -> None:
        if done >= 5 and root.exists():
            unplug_drive(root, away)

    with closing(cat):
        with pytest.raises(LibraryUnreachable):
            analyze_library(cat, lib, workers=workers, progress=unplug)
        a = analysis(cat)
        assert 5 <= len(a) < count  # what was read before is saved
        assert all(row["error"] is None and row["thumb"] for row in a.values())
        assert _queued(cat) == files.keys() - a.keys()
        away.rename(root)
        analyze_library(cat, lib, workers=0)
        a = analysis(cat)
        assert (set(a), _queued(cat)) == (set(files), set())
        assert all(row["error"] is None and row["thumb"] for row in a.values())


def test_reads_that_fail_just_before_the_drive_is_gone_leave_no_error(tmp_path: Path) -> None:
    """For a moment the files fail while the folder still seems to be there."""
    files = {f"{n}.jpg": encode_jpeg(scene(n + 1)) for n in range(6)}
    root, cat, lib = _small(tmp_path, files)
    for name in files:
        (root / name).rename(tmp_path / name)

    def unplug(done: int, total: int) -> None:
        if done == len(files):
            unplug_drive(root, tmp_path / "unplugged")

    with closing(cat):
        with pytest.raises(LibraryUnreachable):
            analyze_library(cat, lib, workers=0, progress=unplug)
        assert (analysis(cat), _queued(cat)) == ({}, set(files))


def test_a_drive_unplugged_while_copies_are_confirmed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root, cat, lib = _small(tmp_path, {f"{n}.jpg": encode_jpeg(scene(1)) for n in range(3)})
    away = tmp_path / "unplugged"

    with closing(cat):
        analyze_library(cat, lib, workers=0)
        with cat.write() as conn:
            conn.execute("UPDATE files SET full_hash = NULL")
        real = full_hash

        def going(path: Path, stop: threading.Event | None = None) -> bytes:
            if root.exists():
                root.rename(away)
            return real(path, stop)

        with monkeypatch.context() as patch:
            patch.setattr(runner, "full_hash", going)
            with pytest.raises(LibraryUnreachable):
                analyze_library(cat, lib, workers=0)
        away.rename(root)
        assert analyze_library(cat, lib, workers=0).full_hashed == 3


def test_an_old_read_error_goes_when_only_the_decoder_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import culler.analyze.worker as worker_mod

    root, cat, lib = _small(tmp_path, {"a.heic": b"heic" * 100})
    (root / "a.heic").rename(root / "away")

    def missing(path: Path, role: str) -> Any:
        raise DecoderMissing("needs the extra")

    monkeypatch.setattr(worker_mod, "decode", missing)
    with closing(cat):
        analyze_library(cat, lib, workers=0)
        assert str(analysis(cat)["a.heic"]["error"]).startswith("Couldn't read the file: ")
        (root / "away").rename(root / "a.heic")
        assert analyze_library(cat, lib, workers=0).decoder_missing == 1
        assert (analysis(cat), _queued(cat)) == ({}, {"a.heic"})


def test_a_thumbnail_that_cannot_be_saved_leaves_the_photo_queued(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is wrong with the photo: Culler's own disk is full."""
    import culler.analyze.worker as worker_mod

    _, cat, lib = _small(tmp_path, {"a.jpg": encode_jpeg(scene(1))})

    def full(*args: Any) -> None:
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    with closing(cat):
        with monkeypatch.context() as patch:
            patch.setattr(worker_mod, "write_jpeg", full)
            report = analyze_library(cat, lib, workers=0)
        assert (report.analysed, report.errors, _queued(cat)) == (0, 1, {"a.jpg"})
        error = analysis(cat)["a.jpg"]["error"]
        assert (
            error == f"Couldn't analyse the photo: [Errno {errno.ENOSPC}] No space left on device"
        )
        analyze_library(cat, lib, workers=0)
        row = analysis(cat)["a.jpg"]
        assert (row["error"], bool(row["thumb"]), _queued(cat)) == (None, True, set())


if sys.platform != "win32":

    def test_a_thumbnail_the_disk_really_refuses(tmp_path: Path) -> None:
        """Writing straight to the file, Pillow cut the picture short here without an error."""
        import resource

        path = tmp_path / "a.jpg"
        path.write_bytes(encode_jpeg(scene(1)))
        before = resource.getrlimit(resource.RLIMIT_FSIZE)
        resource.setrlimit(resource.RLIMIT_FSIZE, (2000, before[1]))  # bytes in one file
        try:
            result = run(Task(1, str(path), "jpeg", True, str(tmp_path / "cache")))
        finally:
            resource.setrlimit(resource.RLIMIT_FSIZE, before)
        assert (result.unread, result.analysed) == (True, False)
        assert result.error and result.error.startswith("Couldn't analyse the photo: [Errno ")


def test_a_photo_that_cannot_be_measured_is_not_queued_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import culler.analyze.worker as worker_mod

    def broken(*args: Any) -> Any:
        raise OSError("encoder error -2 when writing image file")  # no error number

    monkeypatch.setattr(worker_mod, "write_jpeg", broken)
    _, cat, lib = _small(tmp_path, {"a.jpg": encode_jpeg(scene(1))})
    with closing(cat):
        analyze_library(cat, lib, workers=0)
        assert (bool(analysis(cat)["a.jpg"]["error"]), _queued(cat)) == (True, set())


# --- The analyzer version: old measures are taken again, once ---------------------------------


class _Runs:
    """Counts the files the analysis hands to the worker (in-process runs only)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.paths: list[str] = []
        monkeypatch.setattr(runner, "run", self)

    def __call__(self, task: Task) -> Any:
        self.paths.append(task.path)
        return run(task)

    def take(self) -> int:
        n, self.paths = len(self.paths), []
        return n


def _measures(cat: Catalog) -> dict[str, tuple[Any, ...]]:
    rows = cat.conn.execute(
        "SELECT f.rel_path, a.phash, a.sharpness, a.sharp_tiles, a.highlights, a.shadows, "
        "a.noise, a.error FROM analysis a JOIN files f ON f.id = a.file_id"
    )
    return {r[0]: tuple(r[1:]) for r in rows}


def _piles(cat: Catalog) -> set[tuple[str, int, frozenset[int]]]:
    stacks = cat.conn.execute("SELECT id, kind, pick_photo_id FROM stacks").fetchall()
    return {
        (
            s["kind"],
            s["pick_photo_id"],
            frozenset(
                r[0]
                for r in cat.conn.execute(
                    "SELECT photo_id FROM stack_members WHERE stack_id = ?", (s["id"],)
                )
            ),
        )
        for s in stacks
    }


def _marks(cat: Catalog) -> list[tuple[int, int, int]]:
    rows = cat.conn.execute("SELECT id, flag, rating FROM photos ORDER BY id")
    return [(r[0], r[1], r[2]) for r in rows]


def _versions(cat: Catalog) -> dict[int, int]:
    rows = cat.conn.execute("SELECT version, count(*) FROM analysis GROUP BY version")
    return {r[0]: r[1] for r in rows}


def test_old_measures_are_taken_again_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Measured before the last change to how photos are measured: every photo's measured file
    is read again, once; marks and stars stay, and the piles come out the same."""
    from culler.analyze.metrics import ANALYZER_VERSION
    from culler.group.stacks import group_library

    m, cat, lib = _fresh(tmp_path)
    with closing(cat):
        runs = _Runs(monkeypatch)
        analyze_library(cat, lib, workers=0)
        first = runs.take()
        assert _versions(cat) == {ANALYZER_VERSION: len(analysis(cat))}
        assert analyze_library(cat, lib, workers=0).total == 0  # a current catalog: nothing
        assert runs.take() == 0
        group_library(cat, lib)
        piles = _piles(cat)
        assert piles
        with cat.write() as conn:  # some marks and stars, which must not change
            conn.execute("UPDATE photos SET flag = 1, rating = 4 WHERE id % 3 = 0")
            conn.execute("UPDATE photos SET flag = -1, rating = 2 WHERE id % 3 = 1")
        marks = _marks(cat)
        measured = _measures(cat)
        rows = len(measured)
        assert rows < first  # the RAW halves of pairs are hashed only: no row of their own

        # As an older Culler left it: version 1, and a sharpness measured another way.
        with cat.write() as conn:
            conn.execute("UPDATE analysis SET version = 1")
            conn.execute("UPDATE analysis SET sharpness = -1 WHERE error IS NULL")
            conn.execute("UPDATE libraries SET sorted = 1")
        assert runner.waiting(cat.conn, lib) == rows
        report = analyze_library(cat, lib, workers=0)
        assert (report.total, runs.take()) == (rows, rows)  # each photo once, errors too
        assert report.errors == len(m.corrupt)
        assert runner.waiting(cat.conn, lib) == 0
        assert _versions(cat) == {ANALYZER_VERSION: rows}
        after = _measures(cat)
        assert after.keys() == measured.keys()
        for rel, values in measured.items():
            assert after[rel] == pytest.approx(values), rel
        assert _marks(cat) == marks
        assert not _sorted(cat)  # the piles are made again
        group_library(cat, lib)
        assert _piles(cat) == piles

        # Nothing loops: not the errors, not the RAW halves.
        assert analyze_library(cat, lib, workers=0).total == 0
        assert runs.take() == 0


def test_a_stopped_run_leaves_only_the_rest_for_the_next(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from culler.analyze.metrics import ANALYZER_VERSION

    _, cat, lib = _fresh(tmp_path)
    with closing(cat):
        analyze_library(cat, lib, workers=0)
        rows = len(analysis(cat))
        with cat.write() as conn:
            conn.execute("UPDATE analysis SET version = 1")
        runs = _Runs(monkeypatch)
        stop = threading.Event()

        def halfway(done: int, total: int) -> None:
            if done >= total // 2:
                stop.set()

        assert analyze_library(cat, lib, workers=0, stop=stop, progress=halfway).stopped
        done = runs.take()
        versions = _versions(cat)
        assert versions == {1: rows - done, ANALYZER_VERSION: done}
        assert 0 < done < rows
        assert runner.waiting(cat.conn, lib) == rows - done
        assert analyze_library(cat, lib, workers=0).total == rows - done
        assert runs.take() == rows - done
        assert _versions(cat) == {ANALYZER_VERSION: rows}


def test_an_old_measure_of_a_raw_that_has_a_jpeg_now_does_not_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A RAW measured on its own keeps its row once a JPEG joins it, and the JPEG is measured
    from then on. The RAW's old row is not a reason to read it again, ever."""
    from culler.analyze.metrics import ANALYZER_VERSION

    root, cat, lib = _small(tmp_path, {"a.dng": make_dng(seed=1)})
    with closing(cat):
        analyze_library(cat, lib, workers=0)
        assert "a.dng" in analysis(cat)
        (root / "a.jpg").write_bytes(encode_jpeg(scene(1)))
        scan_library(cat, lib)
        with cat.write() as conn:
            conn.execute("UPDATE analysis SET version = 1")
        runs = _Runs(monkeypatch)
        analyze_library(cat, lib, workers=0)
        assert [Path(p).name for p in runs.paths] == ["a.jpg"]
        runs.take()
        a = analysis(cat)
        assert (a["a.jpg"]["version"], a["a.dng"]["version"]) == (ANALYZER_VERSION, 1)
        assert runner.waiting(cat.conn, lib) == 0
        assert analyze_library(cat, lib, workers=0).total == 0
        assert runs.take() == 0


def test_errors_are_saved_with_the_version(tmp_path: Path) -> None:
    from culler.analyze.metrics import ANALYZER_VERSION

    _, cat, lib = _small(tmp_path, {"bad.jpg": b"not a photo", "a.jpg": encode_jpeg(scene(1))})
    with closing(cat):
        analyze_library(cat, lib, workers=0)
        a = analysis(cat)
        assert a["bad.jpg"]["error"]
        assert (a["bad.jpg"]["version"], a["a.jpg"]["version"]) == (ANALYZER_VERSION,) * 2
        assert analyze_library(cat, lib, workers=0).total == 0
