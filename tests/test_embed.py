"""The embed step: what is to do, batching, saving, stopping and skipping (InlineEngine)."""

from __future__ import annotations

import ast
import hashlib
import re
import threading
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt
import pytest

import culler.ai.embedder as embedder_mod
import culler.ai.engine as engine_mod
import culler.analyze.embed as embed_mod
from culler.ai import device, models, runtime
from culler.ai.embedder import EMBEDDER_VERSION, model_tag, prepare, to_pixels
from culler.ai.engine import Engine, EngineFailed, InlineEngine
from culler.ai.models import ModelSpec
from culler.ai.runtime import COREML, CPU
from culler.analyze.cache import cache_dir
from culler.analyze.embed import (
    EmbedReport,
    current_model,
    embed_library,
    embed_pending,
    embed_todo,
)
from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.scan.scanner import add_library, scan_library
from tests.fake_children import Script, ScriptedEngines
from tests.fake_ort import TINY_MODEL, tiny_features
from tests.fixtures.images import encode_jpeg, scene
from tests.fixtures.thumbs import embed_library_fixture, install_tiny, tiny_spec

pytest.importorskip("onnxruntime")

SHAPE = (16, 224, 224, 3)
NO_RESULT = "The model gave no usable result for this photo"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Culler's data folder for this test only (so its cache too), with the tiny model in it,
    which is also `models.DEFAULT`."""
    path = tmp_path / "home"
    monkeypatch.setenv("CULLER_HOME", str(path))
    monkeypatch.setattr(models, "DEFAULT", install_tiny(path))
    return path


@pytest.fixture
def spec(home: Path) -> ModelSpec:
    return models.DEFAULT


class RecordingEngine:
    """An InlineEngine that keeps (pixels.shape, n) of each send."""

    def __init__(self, model: Path, home: Path) -> None:
        self.inner = InlineEngine(model, home)
        self.sends: list[tuple[tuple[int, ...], int]] = []
        self.starts = 0

    @property
    def current_provider(self) -> str | None:
        return self.inner.current_provider

    @property
    def fell_back(self) -> str | None:
        return self.inner.fell_back

    @property
    def fell_back_from(self) -> str | None:
        return self.inner.fell_back_from

    def start(self, stop: threading.Event) -> str | None:
        self.starts += 1
        return self.inner.start(stop)

    def send(self, batch_id: int, pixels: npt.NDArray[np.uint8], n: int) -> None:
        self.sends.append((tuple(pixels.shape), n))
        self.inner.send(batch_id, pixels, n)

    def receive(self) -> tuple[int, npt.NDArray[np.float16], list[int]]:
        return self.inner.receive()

    def close(self, *, now: bool = False) -> None:
        self.inner.close(now=now)


class Factory:
    def __init__(self) -> None:
        self.engines: list[RecordingEngine] = []

    def __call__(self, model: Path, home: Path) -> Engine:
        engine = RecordingEngine(model, home)
        self.engines.append(engine)
        return engine

    @property
    def sends(self) -> list[tuple[tuple[int, ...], int]]:
        return [s for e in self.engines for s in e.sends]


@pytest.fixture
def lib40(tmp_path: Path, home: Path) -> Iterator[tuple[Catalog, int]]:
    cat, lib = embed_library_fixture(tmp_path, 40)
    yield cat, lib
    cat.close()


def rows(cat: Catalog) -> dict[int, dict[str, Any]]:
    return {r["file_id"]: dict(r) for r in cat.conn.execute("SELECT * FROM embeddings")}


def thumbs(cat: Catalog) -> dict[int, str]:
    return {
        r[0]: r[1]
        for r in cat.conn.execute("SELECT file_id, thumb FROM analysis WHERE thumb IS NOT NULL")
    }


def thumb_path(rel: str) -> Path:
    return cache_dir().joinpath(*rel.split("/"))


def test_embeds_every_photo_once(lib40: tuple[Catalog, int], spec: ModelSpec) -> None:
    cat, lib = lib40
    report = embed_library(cat, lib, engine=Factory())
    got = rows(cat)
    assert len(got) == 40
    th = thumbs(cat)
    for fid, r in got.items():
        assert r["vector"] is not None and len(r["vector"]) == 768
        assert r["error"] is None
        assert r["model"] == model_tag(spec)
        assert r["version"] == EMBEDDER_VERSION
        assert r["thumb"] == th[fid]
    assert report.total == report.embedded == 40
    assert report.errors == 0
    assert report.provider
    assert report.skipped is None and not report.stopped
    again = embed_library(cat, lib, engine=Factory())
    assert again.total == 0


def test_nothing_to_do_starts_nothing(lib40: tuple[Catalog, int], spec: ModelSpec) -> None:
    cat, lib = lib40
    embed_library(cat, lib, engine=Factory())
    calls: list[Path] = []

    def factory(model: Path, home: Path) -> Engine:
        calls.append(model)
        return InlineEngine(model, home)

    assert embed_todo(cat.conn, lib, spec) == 0
    report = embed_library(cat, lib, engine=factory)
    assert report == EmbedReport()
    assert calls == []


def test_vectors_match_the_tiny_model(lib40: tuple[Catalog, int]) -> None:
    cat, lib = lib40
    embed_library(cat, lib, engine=Factory())
    fid, rel = sorted(thumbs(cat).items())[0]
    batch = np.zeros(SHAPE, dtype=np.uint8)
    batch[0] = prepare(thumb_path(rel))
    want = tiny_features(to_pixels(batch))[0].astype(np.float64)
    want /= np.linalg.norm(want)
    blob = rows(cat)[fid]["vector"]
    got = np.frombuffer(blob, dtype="<f2").astype(np.float64)
    assert float(got @ want) >= 0.999


def test_only_measured_files_not_held(tmp_path: Path, home: Path) -> None:
    cat, lib = embed_library_fixture(tmp_path, 6, raw_pairs=3)
    try:
        held = cat.conn.execute(
            "SELECT photo_id FROM files WHERE rel_path = 'photos/IMG_0005.JPG'"
        ).fetchone()[0]
        with cat.write() as conn:
            conn.execute(
                "INSERT INTO batches (id, library_id, folder, created_at, state) "
                "VALUES (1, ?, 'b1', 1.0, 'held')",
                (lib,),
            )
            conn.execute("UPDATE photos SET held_batch_id = 1 WHERE id = ?", (held,))
        report = embed_library(cat, lib, engine=Factory())
        assert report.total == 5
        got = cat.conn.execute(
            "SELECT f.rel_path, f.role FROM embeddings e JOIN files f ON f.id = e.file_id"
        ).fetchall()
        assert {r["role"] for r in got} == {"jpeg"}
        assert {r["rel_path"] for r in got} == {f"photos/IMG_{i:04d}.JPG" for i in range(5)}
        with cat.write() as conn:
            conn.execute("UPDATE photos SET held_batch_id = NULL WHERE id = ?", (held,))
        report = embed_library(cat, lib, engine=Factory())
        assert report.embedded == 1
        assert len(rows(cat)) == 6
    finally:
        cat.close()


def test_thumbnail_change_embeds_again(lib40: tuple[Catalog, int]) -> None:
    cat, lib = lib40
    embed_library(cat, lib, engine=Factory())
    fid = min(thumbs(cat))
    rel = f"thumbs/new/{fid}-changed.jpg"
    path = thumb_path(rel)
    path.parent.mkdir(parents=True)
    path.write_bytes(encode_jpeg(scene(999, 480, 320)))
    with cat.write() as conn:
        conn.execute("UPDATE analysis SET thumb = ? WHERE file_id = ?", (rel, fid))
    report = embed_library(cat, lib, engine=Factory())
    assert report.total == report.embedded == 1
    assert rows(cat)[fid]["thumb"] == rel


def test_version_or_model_change_embeds_again(
    lib40: tuple[Catalog, int], home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cat, lib = lib40
    embed_library(cat, lib, engine=Factory())
    with monkeypatch.context() as mp:
        mp.setattr(embedder_mod, "EMBEDDER_VERSION", 2)
        report = embed_library(cat, lib, engine=Factory())
        assert report.total == report.embedded == 40
        assert {r["version"] for r in rows(cat).values()} == {2}
    # The same model with an unknown protobuf field appended: another sha, the same output.
    other = tmp_path / "other.onnx"
    other.write_bytes(TINY_MODEL.read_bytes() + bytes([0xA2, 0x06, 1]) + b"x")
    data = other.read_bytes()
    spec2 = replace(models.DEFAULT, size=len(data), sha256=hashlib.sha256(data).hexdigest())
    models.install_file(other, home, spec2)
    report = embed_library(cat, lib, spec=spec2, engine=Factory())
    assert report.total == report.embedded == 40
    assert {r["model"] for r in rows(cat).values()} == {model_tag(spec2)}


def test_broken_thumbnails_get_an_error_once(lib40: tuple[Catalog, int]) -> None:
    cat, lib = lib40
    th = sorted(thumbs(cat).items())
    garbage_id, garbage = th[0]
    missing_id, missing = th[1]
    thumb_path(garbage).write_bytes(b"this is not a jpeg")
    thumb_path(missing).unlink()
    factory = Factory()
    report = embed_library(cat, lib, engine=factory)
    got = rows(cat)
    assert got[garbage_id]["vector"] is None
    assert got[garbage_id]["error"].startswith("Couldn't read the thumbnail: ")
    assert missing_id not in got  # tried again on a later update
    assert sum(r["vector"] is not None for r in got.values()) == 38
    assert report.total == 39 and report.embedded == 38 and report.errors == 1
    again = embed_library(cat, lib, engine=factory)
    assert again.total == 0


def test_missing_thumbnail_waits_and_starts_nothing(tmp_path: Path, home: Path) -> None:
    cat, lib = embed_library_fixture(tmp_path, 1)
    try:
        (rel,) = thumbs(cat).values()
        path = thumb_path(rel)
        saved = path.read_bytes()
        path.unlink()
        spec = models.DEFAULT
        assert embed_todo(cat.conn, lib, spec) == 1
        assert embed_pending(cat.conn, lib, spec, cache_dir()) == 0
        factory = Factory()
        report = embed_library(cat, lib, engine=factory)
        assert report.total == 0 and factory.engines == []
        assert rows(cat) == {}
        path.write_bytes(saved)
        assert embed_pending(cat.conn, lib, spec, cache_dir()) == 1
        report = embed_library(cat, lib, engine=factory)
        assert report.embedded == 1
        assert len(rows(cat)) == 1
    finally:
        cat.close()


def test_skips(lib40: tuple[Catalog, int], home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cat, lib = lib40
    spec = models.DEFAULT
    path = models.model_path(home, spec)
    data = path.read_bytes()

    def check(reason: str) -> None:
        factory = Factory()
        report = embed_library(cat, lib, engine=factory)
        assert report.skipped == reason
        assert factory.engines == []
        assert rows(cat) == {}

    path.unlink()
    check("no_model")
    path.write_bytes(b"x" * len(data))
    check("model_damaged")
    path.write_bytes(data)
    with monkeypatch.context() as mp:
        mp.setattr(runtime, "installed_packages", lambda *a, **k: ())
        check("no_add_on")

    class Unusable(RecordingEngine):
        def start(self, stop: threading.Event) -> str | None:
            raise EngineFailed("model_unusable", "can't open it")

    report = embed_library(cat, lib, engine=lambda m, h: Unusable(m, h))
    assert report.skipped == "model_unusable"
    assert rows(cat) == {}


def test_last_batch_is_padded(tmp_path: Path, home: Path) -> None:
    cat, lib = embed_library_fixture(tmp_path, 20)
    try:
        factory = Factory()
        embed_library(cat, lib, engine=factory)
        assert factory.sends == [(SHAPE, 16), (SHAPE, 4)]
    finally:
        cat.close()


def test_saves_every_200(lib40: tuple[Catalog, int], monkeypatch: pytest.MonkeyPatch) -> None:
    cat, lib = lib40
    monkeypatch.setattr(embed_mod, "SAVE_EVERY", 16)
    seen: list[tuple[int, int, int]] = []
    other = Catalog(cat.path)

    def progress(done: int, total: int) -> None:
        n = other.conn.execute("SELECT count(*) FROM embeddings").fetchone()[0]
        seen.append((done, total, n))

    try:
        embed_library(cat, lib, engine=Factory(), progress=progress)
    finally:
        other.close()
    assert seen[0] == (0, 40, 0)
    assert seen[1] == (16, 40, 16)
    assert seen[-1][:2] == (40, 40)


def test_stop_finishes_the_batch(lib40: tuple[Catalog, int], spec: ModelSpec) -> None:
    cat, lib = lib40
    stop = threading.Event()

    def progress(done: int, total: int) -> None:
        if done > 0:
            stop.set()

    report = embed_library(cat, lib, engine=Factory(), stop=stop, progress=progress)
    assert report.stopped
    saved = len(rows(cat))
    assert saved in (16, 32)
    assert report.embedded == saved
    assert embed_todo(cat.conn, lib, spec) == 40 - saved


def test_engine_dies_mid_run_saves_what_it_had(lib40: tuple[Catalog, int], spec: ModelSpec) -> None:
    cat, lib = lib40
    # on CPU, so no new engine takes over (whatever this computer's accelerators)
    report = embed_library(cat, lib, engine=ScriptedEngines(Script(CPU, crash_after=1)))
    assert report.skipped == "stopped_unexpectedly"
    assert len(rows(cat)) == 16 == report.embedded
    assert embed_todo(cat.conn, lib, spec) == 24


# --- A crash, a fallback, and what a run remembers (docs/CONTRIBUTING.md §2) --------------------

CUDA = "CUDAExecutionProvider"


def _device(home: Path, spec: ModelSpec) -> device.Device:
    return device.load(home, models.model_path(home, spec))


def test_a_crash_is_remembered(lib40: tuple[Catalog, int], home: Path, spec: ModelSpec) -> None:
    cat, lib = lib40
    embed_library(cat, lib, engine=ScriptedEngines(Script(COREML, crash_after=1), Script(CPU)))
    avoid = _device(home, spec).avoid
    assert list(avoid) == [COREML]
    assert avoid[COREML].why == device.CRASHED


def test_a_crash_goes_on_without_that_provider(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    cat, lib = lib40
    factory = ScriptedEngines(Script(COREML, crash_after=1), Script(CPU))
    seen: list[tuple[int, int]] = []
    report = embed_library(
        cat, lib, engine=factory, progress=lambda done, total: seen.append((done, total))
    )
    assert (report.embedded, report.total, report.errors) == (40, 40, 0)
    assert report.skipped is None and not report.stopped
    assert (report.crashed, report.provider) == ("CoreML", "CPU")
    assert len(factory.engines) == 2
    assert all(e.closed for e in factory.engines)
    assert all(done <= total == 40 for done, total in seen)
    assert seen[-1] == (40, 40)
    assert len(rows(cat)) == 40 and embed_todo(cat.conn, lib, spec) == 0
    assert _device(home, spec).used == CPU


def test_only_one_restart(lib40: tuple[Catalog, int], home: Path, spec: ModelSpec) -> None:
    cat, lib = lib40
    factory = ScriptedEngines(Script(COREML, crash_after=1), Script(CUDA, crash_after=0))
    report = embed_library(cat, lib, engine=factory)
    assert len(factory.engines) == 2
    assert report.skipped == "stopped_unexpectedly"
    assert report.crashed == "CoreML"
    remembered = _device(home, spec)
    assert set(remembered.avoid) == {COREML, CUDA}
    assert remembered.problem == "stopped_unexpectedly"
    assert len(rows(cat)) == 16 == report.embedded  # the first engine's saved batch stays


def test_two_crashes_record_no_provider_as_used(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    """The second engine crashed on CUDA too: the run didn't run on CUDA, so `used` isn't CUDA
    (the card would say "Runs on CUDA", and that CUDA stopped working)."""
    cat, lib = lib40
    factory = ScriptedEngines(Script(COREML, crash_after=1), Script(CUDA, crash_after=1))
    embed_library(cat, lib, engine=factory)
    remembered = _device(home, spec)
    assert set(remembered.avoid) == {COREML, CUDA}
    assert (remembered.used, remembered.problem) == (None, "stopped_unexpectedly")
    assert remembered.ran_at is not None


def test_a_restart_then_stop_still_records_the_run(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    """The first engine ran and crashed on Core ML; Stop ends the second one while it opens.
    The run is still recorded (it ran), with no problem (Stop isn't one)."""
    cat, lib = lib40
    factory = ScriptedEngines(
        Script(COREML, crash_after=1), Script(CPU, crash_after=0, stop_first=True)
    )
    report = embed_library(cat, lib, engine=factory)
    assert report.stopped and len(factory.engines) == 2
    remembered = _device(home, spec)
    assert list(remembered.avoid) == [COREML]
    assert remembered.ran_at is not None
    assert (remembered.used, remembered.problem) == (CPU, None)


def _crash_not_avoided(cat: Catalog, lib: int, home: Path, spec: ModelSpec, script: Script) -> None:
    factory = ScriptedEngines(script)
    report = embed_library(cat, lib, engine=factory)
    assert len(factory.engines) == 1
    assert report.skipped == "stopped_unexpectedly" and report.crashed is None
    remembered = _device(home, spec)
    assert dict(remembered.avoid) == {}
    assert (remembered.problem, remembered.used) == ("stopped_unexpectedly", script.provider)


def test_a_crash_on_cpu_is_a_problem_not_avoided(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    _crash_not_avoided(*lib40, home, spec, Script(CPU, crash_after=1))


def test_a_crash_before_any_provider(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    _crash_not_avoided(*lib40, home, spec, Script(None, crash_after=0))


def test_stop_is_not_a_crash(lib40: tuple[Catalog, int], home: Path, spec: ModelSpec) -> None:
    """Stop pressed while the child compiles ends it: that isn't the provider's fault."""
    cat, lib = lib40
    for crash_after in (0, 1):
        factory = ScriptedEngines(Script(COREML, crash_after=crash_after, stop_first=True))
        report = embed_library(cat, lib, engine=factory)
        assert report.stopped is True
        assert len(factory.engines) == 1
        assert report.crashed is None
        remembered = _device(home, spec)
        assert dict(remembered.avoid) == {}
        assert remembered.problem is None


def test_a_python_fallback_is_remembered(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    cat, lib = lib40
    script = Script(CPU, fell_back="CoreML failed: boom", fell_back_from=COREML)
    report = embed_library(cat, lib, engine=ScriptedEngines(script))
    assert report.embedded == 40 and report.fell_back == "CoreML failed: boom"
    remembered = _device(home, spec)
    assert list(remembered.avoid) == [COREML]
    assert remembered.avoid[COREML].why == "CoreML failed: boom"
    assert (remembered.used, remembered.problem) == (CPU, None)


def test_a_good_run_records_what_it_used(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    cat, lib = lib40
    factory = Factory()
    embed_library(cat, lib, engine=factory)
    remembered = _device(home, spec)
    used = factory.engines[0].current_provider
    assert used is not None and remembered.used == used
    assert remembered.problem is None and remembered.ran_at is not None
    assert dict(remembered.avoid) == {}


def test_engine_failures_are_recorded(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    cat, lib = lib40

    class Unusable(RecordingEngine):
        def start(self, stop: threading.Event) -> str | None:
            raise EngineFailed("model_unusable", "can't open it")

    embed_library(cat, lib, engine=lambda m, h: Unusable(m, h))
    remembered = _device(home, spec)
    assert (remembered.used, remembered.problem) == (None, "model_unusable")


def test_nothing_to_do_records_nothing(
    lib40: tuple[Catalog, int], home: Path, spec: ModelSpec
) -> None:
    cat, lib = lib40
    embed_library(cat, lib, engine=Factory())
    device.device_path(home).unlink()
    factory = Factory()
    report = embed_library(cat, lib, engine=factory)
    assert report.total == 0 and factory.engines == []
    assert not device.device_path(home).exists()


def test_no_model_records_nothing(lib40: tuple[Catalog, int], home: Path, spec: ModelSpec) -> None:
    cat, lib = lib40
    models.model_path(home, spec).unlink()
    assert embed_library(cat, lib, engine=Factory()).skipped == "no_model"
    assert not device.device_path(home).exists()


def test_library_scoped(tmp_path: Path, home: Path) -> None:
    cat, lib = embed_library_fixture(tmp_path, 4)
    try:
        other_root = tmp_path / "other"
        (other_root / "x").mkdir(parents=True)
        for i in range(3):
            (other_root / "x" / f"O_{i}.JPG").write_bytes(encode_jpeg(scene(50 + i, 320, 240)))
        lib2 = add_library(cat, other_root)
        scan_library(cat, lib2)
        analyze_library(cat, lib2, workers=0)
        report = embed_library(cat, lib2, engine=Factory())
        assert report.embedded == 3
        libs = {
            r[0]
            for r in cat.conn.execute(
                "SELECT f.library_id FROM embeddings e JOIN files f ON f.id = e.file_id"
            )
        }
        assert libs == {lib2}
        assert embed_todo(cat.conn, lib, models.DEFAULT) == 4
    finally:
        cat.close()


def test_embeds_in_a_unicode_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "Culler Höme"
    monkeypatch.setenv("CULLER_HOME", str(home))
    monkeypatch.setattr(models, "DEFAULT", install_tiny(home))
    cat, lib = embed_library_fixture(tmp_path, 5)
    try:
        assert cache_dir().is_relative_to(home)
        report = embed_library(cat, lib)  # the default engine
        assert report.embedded == 5 and report.skipped is None
    finally:
        cat.close()


def test_embed_text_never_says_ai() -> None:
    word = re.compile(r"\bAI\b")
    for mod in (embedder_mod, engine_mod, embed_mod):
        assert mod.__file__
        tree = ast.parse(Path(mod.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert not word.search(node.value), (mod.__name__, node.value)


def _sorted(cat: Catalog, lib: int) -> bool:
    return bool(cat.conn.execute("SELECT sorted FROM libraries WHERE id = ?", (lib,)).fetchone()[0])


def test_saving_vectors_outdates_the_piles(lib40: tuple[Catalog, int]) -> None:
    cat, lib = lib40
    with cat.write() as conn:
        conn.execute("UPDATE libraries SET sorted = 1 WHERE id = ?", (lib,))
    # a run that saves only error rows leaves the piles alone
    all_thumbs = thumbs(cat)
    first = min(all_thumbs)
    originals = {}
    for fid, rel in all_thumbs.items():
        originals[fid] = thumb_path(rel).read_bytes()
        thumb_path(rel).write_bytes(b"not an image")
    report = embed_library(cat, lib, engine=Factory())
    assert (report.embedded, report.errors) == (0, 40)
    assert _sorted(cat, lib)
    # a run that saves a vector makes them out of date
    thumb_path(all_thumbs[first]).write_bytes(originals[first])
    with cat.write() as conn:
        conn.execute("DELETE FROM embeddings WHERE file_id = ?", (first,))
    report = embed_library(cat, lib, engine=Factory())
    assert report.embedded == 1
    assert not _sorted(cat, lib)


def test_current_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    empty = tmp_path / "empty home"
    spec = tiny_spec()
    assert current_model(empty, spec) is None
    path = models.model_path(empty, spec)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"damaged")
    assert current_model(empty, spec) is None
    path.unlink()
    models.install_file(TINY_MODEL, empty, spec)
    assert current_model(empty, spec) == model_tag(spec)
    # with no spec it is the default one, looked up when called
    monkeypatch.setattr(models, "DEFAULT", spec)
    assert current_model(empty) == model_tag(spec)
    models.remove(empty, spec)
    assert current_model(empty) is None
