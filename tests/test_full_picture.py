"""Full-size pictures: a JPEG passed on as it is, anything else made once in a capped cache.

The safety tests come first: only the photo's measured file is read, after the checks
previews make, the file opened is the file checked, nothing is written in a library, and
trimming the cache never leaves `cache/full/`.
"""

from __future__ import annotations

import io
import os
import sys
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
import rawpy
from PIL import Image

from culler.analyze.cache import cache_dir
from culler.analyze.decode import (
    ANALYSIS_EDGE,
    PREVIEW_EDGE,
    THUMB_EDGE,
    DecodeError,
    can_open_heic,
    decode,
)
from culler.analyze.full import (
    Original,
    cached_full,
    full_path,
    full_source,
    open_checked,
    trim_full_cache,
)
from culler.catalog.db import Catalog
from culler.safety.checks import Reasons
from culler.scan.scanner import add_library, scan_library
from tests import test_safety_plan as tsp
from tests.bench import limit
from tests.fixtures import assert_in_temp
from tests.fixtures.dng import make_dng
from tests.fixtures.images import Exif, encode_heic, encode_jpeg, scene
from tests.test_safety_move import symlink_or_skip
from tests.test_safety_plan import Lib

prepared = tsp.prepared
lib = tsp.lib

_JPEG = "paths/with spaces/My Photo 01.jpg"  # a JPEG on its own: the measured file


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data folder of its own, with nothing cached in it."""
    folder = tmp_path / "culler home"
    assert_in_temp(folder)
    monkeypatch.setenv("CULLER_HOME", str(folder))
    return folder


def _full_files() -> list[Path]:
    root = cache_dir() / "full"
    return sorted(p for p in root.rglob("*") if p.is_file()) if root.exists() else []


def _read(original: Original) -> bytes:
    with open_checked(original) as f:
        return f.read()


# --- Safety: what is read ------------------------------------------------------------------


def test_a_link_is_never_followed(lib: Lib, tmp_path: Path) -> None:
    pid, path = lib.photo_of(_JPEG), lib.path(_JPEG)
    outside = tmp_path / "outside" / "elsewhere.jpg"
    outside.parent.mkdir()
    inside = lib.path(lib.m.rotated[0])
    for target in (outside, inside):
        if target == outside:
            outside.write_bytes(path.read_bytes())
        path.unlink()
        symlink_or_skip(path, target)
        with pytest.raises(KeyError):
            full_source(lib.cat, pid)
        with pytest.raises(KeyError):
            full_path(lib.cat, pid)
        path.unlink()
        path.write_bytes(inside.read_bytes())
    # Checked as a plain file, then swapped for a link before it is opened.
    original = full_source(lib.cat, pid)
    assert original is not None
    path.unlink()
    symlink_or_skip(path, outside)
    with pytest.raises(KeyError):
        open_checked(original)


def test_a_pipe_is_never_opened(lib: Lib) -> None:
    """Opening one waits for a writer, for ever."""
    if sys.platform == "win32":
        pytest.skip("no named pipes in folders here")
    pid, path = lib.photo_of(_JPEG), lib.path(_JPEG)
    original = full_source(lib.cat, pid)
    assert original is not None
    path.unlink()
    os.mkfifo(path)
    with ThreadPoolExecutor(2) as pool:
        asked: list[Future[object]] = [
            pool.submit(full_source, lib.cat, pid),
            pool.submit(open_checked, original),
        ]
        try:
            for one in asked:
                with pytest.raises(KeyError):
                    one.result(timeout=10)
        finally:
            if not all(one.done() for one in asked):  # let a stuck thread go
                os.close(os.open(path, os.O_RDWR | os.O_NONBLOCK))


def test_a_held_photo_has_no_full_picture(lib: Lib) -> None:
    jpeg, raw = lib.photo_of(_JPEG), lib.photo_of(lib.m.raw_only[0])
    for pid in (jpeg, raw):
        lib.hold(pid)
        for ask in (full_source, cached_full, full_path):
            with pytest.raises(KeyError):
                ask(lib.cat, pid)
    assert _full_files() == []


def test_missing_and_off_limits_are_told_apart(lib: Lib) -> None:
    gone, locked, inside = _JPEG, lib.m.rotated[0], lib.m.no_exif[0]
    lib.path(gone).unlink()
    for ask in (full_source, full_path):
        with pytest.raises(KeyError):
            ask(lib.cat, lib.photo_of(gone))
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("nothing is off limits here")
    lib.path(locked).chmod(0)
    folder = lib.path(inside).parent
    try:
        for ask in (full_source, full_path):
            with pytest.raises(DecodeError, match=Reasons.NO_ACCESS):
                ask(lib.cat, lib.photo_of(locked))
        folder.chmod(0)
        for ask in (full_source, full_path):
            with pytest.raises(DecodeError, match=Reasons.NO_ACCESS):
                ask(lib.cat, lib.photo_of(inside))
    finally:
        folder.chmod(0o700)
        lib.path(locked).chmod(0o600)


def test_the_file_opened_is_the_file_checked(lib: Lib) -> None:
    pid, path = lib.photo_of(_JPEG), lib.path(_JPEG)
    data = path.read_bytes()

    # Replaced: another file renamed onto it (same bytes, even).
    original = full_source(lib.cat, pid)
    assert original is not None
    other = path.with_name("other.jpg")
    other.write_bytes(data)
    os.utime(other, ns=(original.seen.st_atime_ns, original.seen.st_mtime_ns))
    other.replace(path)
    with pytest.raises(KeyError):
        open_checked(original)

    # Touched: the same file, a new modified time.
    original = full_source(lib.cat, pid)
    assert original is not None
    later = original.seen.st_mtime_ns + 10_000_000_000
    os.utime(path, ns=(later, later))
    with pytest.raises(KeyError):
        open_checked(original)

    # Unchanged: its bytes, as they are.
    original = full_source(lib.cat, pid)
    assert original is not None
    assert original.path == path
    assert _read(original) == data


def _listing(root: Path) -> dict[str, tuple[bool, int, int]]:
    """Every entry under `root`, links not followed: is it a link, its size and mtime."""
    out: dict[str, tuple[bool, int, int]] = {}
    for folder, dirs, files in os.walk(root):
        for name in dirs + files:
            p = Path(folder) / name
            st = p.lstat()
            out[str(p.relative_to(root))] = (p.is_symlink(), st.st_size, st.st_mtime_ns)
    return out


def test_nothing_is_written_in_the_library(lib: Lib) -> None:
    before = _listing(lib.root)
    jpeg, raw = lib.photo_of(_JPEG), lib.photo_of(lib.m.raw_only[0])
    original = full_source(lib.cat, jpeg)
    assert original is not None
    _read(original)
    assert full_source(lib.cat, raw) is None
    made = full_path(lib.cat, raw)
    full_path(lib.cat, jpeg)
    trim_full_cache(cache_dir() / "full", made)
    assert _listing(lib.root) == before
    assert lib.root not in made.parents


# --- Safety: trimming the cache ------------------------------------------------------------


def _plain(path: Path, size: int, mtime: int) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\xff" * size)
    os.utime(path, (mtime, mtime))
    return path


@pytest.fixture
def full_cache(lib: Lib, monkeypatch: pytest.MonkeyPatch) -> Iterator[list[Path]]:
    """`cache/full/` over a 10 000 byte cap: six files of 2000 bytes, oldest first, and links
    in it to a library file and to a preview. The first file is the one just written."""
    monkeypatch.setattr("culler.analyze.full.FULL_CACHE_BYTES", 10_000)
    root = cache_dir() / "full"
    assert_in_temp(root)
    files = [_plain(root / f"{i % 2:02x}" / f"{i}.jpg", 2000, 1_700_000_000 + i) for i in range(6)]
    preview = _plain(cache_dir() / "previews" / "x.jpg", 50_000, 1_600_000_000)
    library_file = lib.path(_JPEG)
    symlink_or_skip(root / "00" / "to-library.jpg", library_file)
    symlink_or_skip(root / "01" / "to-preview.jpg", preview)
    yield files
    assert preview.read_bytes() == b"\xff" * 50_000
    assert library_file.is_file()


def _left(files: list[Path]) -> list[int]:
    return [i for i, f in enumerate(files) if f.exists()]


def test_trimming_stays_in_its_folder(full_cache: list[Path]) -> None:
    root = cache_dir() / "full"
    trim_full_cache(root, full_cache[0])
    # 12 000 bytes down to at most 7500: the oldest go first, the one just written stays.
    assert _left(full_cache) == [0, 4, 5]
    assert (root / "00" / "to-library.jpg").is_symlink()
    assert (root / "01" / "to-preview.jpg").is_symlink()


def test_trimming_skips_a_file_that_wont_go(
    full_cache: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    unlink = Path.unlink

    def refuses(self: Path, missing_ok: bool = False) -> None:
        if self.name == "2.jpg":
            raise PermissionError(13, "The file is open in another program", str(self))
        unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuses)
    trim_full_cache(cache_dir() / "full", full_cache[0])
    assert _left(full_cache) == [0, 2, 5]


def test_trimming_under_the_cap_removes_nothing(full_cache: list[Path]) -> None:
    full_cache[1].unlink()
    trim_full_cache(cache_dir() / "full", full_cache[0])
    assert _left(full_cache) == [0, 2, 3, 4, 5]


def test_trimming_never_enters_a_junction(
    full_cache: list[Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Windows junction is a folder to `is_dir(follow_symlinks=False)`, not a link: what it
    points at (here a folder standing in for a library) is neither counted nor removed."""
    root = cache_dir() / "full"
    elsewhere = [
        _plain(root / "junction" / f"photo {i}.jpg", 2000, 1_600_000_000 + i) for i in range(3)
    ]
    scandir = os.scandir

    class Junction:
        def __init__(self, entry: os.DirEntry[str]) -> None:
            self.name, self.path = entry.name, entry.path

        def is_junction(self) -> bool:
            return True

        def is_dir(self, *, follow_symlinks: bool = True) -> bool:
            return True  # as on Windows

        def is_file(self, *, follow_symlinks: bool = True) -> bool:
            return False

        def is_symlink(self) -> bool:
            return False

    class Entries:
        def __init__(self, path: Any) -> None:
            self.inner = scandir(path)

        def __enter__(self) -> Iterator[Any]:
            return (Junction(e) if e.name == "junction" else e for e in self.inner)

        def __exit__(self, *exc: object) -> None:
            self.inner.close()

    monkeypatch.setattr(os, "scandir", Entries)
    trim_full_cache(root, full_cache[0])
    assert _left(full_cache) == [0, 4, 5]
    assert all(f.read_bytes() == b"\xff" * 2000 for f in elsewhere)


# --- Behaviour -----------------------------------------------------------------------------


def _mini(tmp_path: Path, files: dict[str, bytes]) -> tuple[Catalog, dict[str, int], Path]:
    """A library of just these files, scanned (a full-size picture needs no analysis)."""
    root = tmp_path / "Mini"
    assert_in_temp(root)
    for rel, data in files.items():
        root.joinpath(*rel.split("/")).parent.mkdir(parents=True, exist_ok=True)
        root.joinpath(*rel.split("/")).write_bytes(data)
    cat = Catalog(tmp_path / "mini.sqlite")
    scan_library(cat, add_library(cat, root))
    ids = {
        str(r["rel_path"]): int(r["photo_id"])
        for r in cat.conn.execute("SELECT rel_path, photo_id FROM files").fetchall()
    }
    return cat, ids, root.resolve()


def _size(path: Path) -> tuple[int, int]:
    with Image.open(path) as img:
        assert img.format == "JPEG"
        return img.size


class _Recorder:
    """Wraps rawpy.imread, noting how each RAW was postprocessed (None: it never was)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.calls: list[dict[str, object]] = []
        real = rawpy.imread
        recorder = self

        class Raw:
            def __init__(self, inner: rawpy.RawPy) -> None:
                self.inner = inner

            def __enter__(self) -> Raw:
                return self

            def __exit__(self, *exc: object) -> None:
                self.inner.close()

            def __getattr__(self, name: str) -> object:
                return getattr(self.inner, name)

            def postprocess(self, **kwargs: Any) -> object:
                recorder.calls.append(kwargs)
                return self.inner.postprocess(**kwargs)

        monkeypatch.setattr(rawpy, "imread", lambda source: Raw(real(source)))


def _jpeg(width: int, height: int, orientation: int = 1, seed: int = 1) -> bytes:
    exif = Exif("Culler", "Synthetic", "2024:01:01 12:00:00", orientation=orientation)
    return encode_jpeg(scene(seed, width, height), exif=exif)


def test_a_jpeg_is_passed_on_as_it_is(tmp_path: Path) -> None:
    data = _jpeg(3000, 2000, orientation=6)
    cat, ids, root = _mini(tmp_path, {"a.jpg": data})
    original = full_source(cat, ids["a.jpg"])
    assert original is not None
    assert original.path == root / "a.jpg"
    assert _read(original) == data
    assert cached_full(cat, ids["a.jpg"]) is None
    assert _full_files() == []
    cat.close()


def test_the_jpeg_of_a_pair_is_used(lib: Lib) -> None:
    pair = lib.m.pairs[0]
    original = full_source(lib.cat, lib.photo_of(pair.jpeg))
    assert original is not None
    assert original.path == lib.path(pair.jpeg)
    assert _read(original) == lib.path(pair.jpeg).read_bytes()


def test_a_raw_with_a_full_size_preview(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = _Recorder(monkeypatch)
    dng = make_dng(1200, 800, seed=3, preview_edge=1200, orientation=6)
    cat, ids, _ = _mini(tmp_path, {"a.dng": dng})
    pid = ids["a.dng"]
    assert full_source(cat, pid) is None
    assert cached_full(cat, pid) is None
    made = full_path(cat, pid)
    assert cache_dir() / "full" in made.parents
    assert _size(made) == (800, 1200)  # upright, as previews are
    assert raw.calls == []  # from the embedded JPEG: nothing was demosaiced
    assert cached_full(cat, pid) == made
    cat.close()


def test_a_raw_with_a_small_preview_is_demosaiced(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = _Recorder(monkeypatch)
    cat, ids, _ = _mini(tmp_path, {"a.dng": make_dng(1200, 800, seed=4, preview_edge=640)})
    made = full_path(cat, ids["a.dng"])
    assert _size(made) == (1200, 800)
    assert [call["half_size"] for call in raw.calls] == [False]
    cat.close()


def test_heic_and_tiff_are_made(tmp_path: Path) -> None:
    buf = io.BytesIO()
    Image.fromarray(scene(5, 900, 600)).save(buf, "TIFF")
    files = {"a.tif": buf.getvalue()}
    heic = can_open_heic()
    if heic:
        files["b.heic"] = encode_heic(scene(6, 900, 600))
    cat, ids, _ = _mini(tmp_path, files)
    assert full_source(cat, ids["a.tif"]) is None
    assert _size(full_path(cat, ids["a.tif"])) == (900, 600)
    if not heic:
        cat.close()
        pytest.skip("HEIC needs the 'heic' extra")
    assert full_source(cat, ids["b.heic"]) is None
    assert _size(full_path(cat, ids["b.heic"])) == (900, 600)
    cat.close()


def test_made_once_and_changed_with_the_file(tmp_path: Path) -> None:
    cat, ids, root = _mini(tmp_path, {"a.dng": make_dng(1200, 800, seed=7, preview_edge=640)})
    pid = ids["a.dng"]
    before = full_path(cat, pid)
    mtime = before.stat().st_mtime_ns
    again = full_path(cat, pid)
    assert again == before
    assert again.stat().st_mtime_ns == mtime
    (root / "a.dng").write_bytes(make_dng(1200, 800, seed=8, preview_edge=640))
    after = full_path(cat, pid)
    assert after != before
    assert cached_full(cat, pid) == after
    cat.close()


def test_analysis_and_previews_are_unchanged(tmp_path: Path) -> None:
    files = {
        "big.dng": make_dng(1200, 800, seed=9, preview_edge=1200),
        "small.dng": make_dng(1200, 800, seed=9, preview_edge=640),
        "none.dng": make_dng(1200, 800, seed=9, preview=False),
        "a.jpg": _jpeg(3000, 2000, orientation=6),
    }
    for rel, data in files.items():
        (tmp_path / rel).write_bytes(data)
    role = {"big.dng": "raw", "small.dng": "raw", "none.dng": "raw", "a.jpg": "image"}
    sizes = {
        (rel, edge): decode(tmp_path / rel, role[rel], edge).image.size
        for rel in files
        for edge in (ANALYSIS_EDGE, THUMB_EDGE, PREVIEW_EDGE)
    }
    assert sizes == {
        ("big.dng", 1024): (1024, 683),
        ("big.dng", 480): (480, 320),
        ("big.dng", 2560): (1200, 800),
        ("small.dng", 1024): (640, 427),
        ("small.dng", 480): (480, 320),
        ("small.dng", 2560): (640, 427),
        ("none.dng", 1024): (600, 400),
        ("none.dng", 480): (480, 320),
        ("none.dng", 2560): (600, 400),
        ("a.jpg", 1024): (683, 1024),
        ("a.jpg", 480): (320, 480),
        ("a.jpg", 2560): (1707, 2560),
    }
    assert decode(tmp_path / "small.dng", "raw").source == "embedded"
    assert decode(tmp_path / "none.dng", "raw").source == "demosaic"


@pytest.mark.slow
def test_full_size_is_quick(tmp_path: Path) -> None:
    buf = io.BytesIO()
    Image.fromarray(scene(10, 6000, 4000)).save(buf, "TIFF")
    cat, ids, _ = _mini(tmp_path, {"a.jpg": _jpeg(6000, 4000, seed=11), "b.tif": buf.getvalue()})

    start = time.perf_counter()
    original = full_source(cat, ids["a.jpg"])
    assert original is not None
    with open_checked(original) as f:
        while f.read(64 * 1024):
            pass
    assert time.perf_counter() - start < limit(0.5)

    start = time.perf_counter()
    assert _size(full_path(cat, ids["b.tif"])) == (6000, 4000)
    assert time.perf_counter() - start < limit(5.0)
    cat.close()
