"""The embed step in its own process (SpawnedEngine and its child), and in the update job."""

from __future__ import annotations

import multiprocessing
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import culler.ai.engine as engine_mod
import culler.analyze.embed as embed_mod
from culler.ai import models, runtime
from culler.ai.embedder import prepare
from culler.ai.engine import EngineFailed, InlineEngine, SpawnedEngine, serve
from culler.ai.runtime import COREML, CPU
from culler.analyze import runner
from culler.analyze.cache import cache_dir
from culler.catalog.db import Catalog
from culler.server import routes_jobs
from culler.server.jobs import JobControl, JobRunner, JobStatus
from culler.server.routes_jobs import EMBED, update_work
from tests.fake_children import crash_after_ready, crash_opening_cpu, crash_while_trying
from tests.fixtures.thumbs import embed_library_fixture, install_tiny
from tests.server_client import client, make_ctx

pytest.importorskip("onnxruntime")

SHAPE = (16, 224, 224, 3)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Culler's data folder for this test only, with spaces and an ö (the child gets it as a
    string), and the tiny model in it, which is also `models.DEFAULT`."""
    path = tmp_path / "culler hö me"
    monkeypatch.setenv("CULLER_HOME", str(path))
    monkeypatch.setattr(models, "DEFAULT", install_tiny(path))
    return path


@pytest.fixture
def model(home: Path) -> Path:
    return models.status(home, models.DEFAULT).path


@pytest.fixture
def engine(model: Path, home: Path) -> Iterator[SpawnedEngine]:
    eng = SpawnedEngine(model, home)
    yield eng
    eng.close(now=True)


def _batch(tmp_path: Path, home: Path) -> np.ndarray[Any, np.dtype[np.uint8]]:
    """Real thumbnails of a small library, as one full batch of 16 (the last rows padding)."""
    cat, _ = embed_library_fixture(tmp_path, 12)
    rels = [str(r[0]) for r in cat.conn.execute("SELECT thumb FROM analysis ORDER BY file_id")]
    cat.close()
    pixels = np.zeros(SHAPE, dtype=np.uint8)
    for i, rel in enumerate(rels[:16]):
        pixels[i] = prepare(cache_dir().joinpath(*rel.split("/")))
    return pixels


def _until(check: Callable[[], bool], seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


# --- SpawnedEngine ---------------------------------------------------------------------------


def test_spawned_engine_matches_inline(
    tmp_path: Path, home: Path, model: Path, engine: SpawnedEngine
) -> None:
    pixels = _batch(tmp_path, home)
    inline = InlineEngine(model, home)
    stop = threading.Event()
    assert inline.start(stop) is not None
    provider = engine.start(stop)
    assert isinstance(provider, str) and provider
    for eng in (inline, engine):
        eng.send(0, pixels, 12)
        eng.send(1, pixels, 5)
    got = [engine.receive(), engine.receive()]
    want = [inline.receive(), inline.receive()]
    for (gid, gvec, gbad), (wid, wvec, wbad) in zip(got, want, strict=True):
        assert gid == wid
        assert gvec.dtype == np.dtype("<f2") and gvec.shape == wvec.shape
        assert np.array_equal(gvec, wvec)
        assert gbad == wbad
    assert [g[1].shape[0] for g in got] == [12, 5]
    assert engine.fell_back is None
    process = engine.process
    assert process is not None
    engine.close()
    assert not process.is_alive()
    assert process.exitcode == 0


def test_stop_during_start_terminates_the_child(engine: SpawnedEngine) -> None:
    stop = threading.Event()
    stop.set()
    began = time.monotonic()
    assert engine.start(stop) is None
    process = engine.process
    assert process is None or _until(lambda: not process.is_alive(), 1.0)
    assert time.monotonic() - began < 5  # never waited for the model to open


def test_stop_while_the_model_opens_terminates_the_child(engine: SpawnedEngine) -> None:
    """Stop arriving while the child is still starting (as during a long first compile)."""
    stop = threading.Event()
    started = threading.Event()
    a, b = multiprocessing.get_context("spawn").Pipe()
    kind = type(a)  # PipeConnection on Windows
    a.close()
    b.close()
    real_poll = kind.poll

    def poll(self: Any, timeout: float | None = 0.0) -> bool:
        started.set()  # the child is running: Stop now, before its answer is read
        stop.set()
        return real_poll(self, timeout)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(kind, "poll", poll)
        assert engine.start(stop) is None
    assert started.is_set()
    process = engine.process
    assert process is not None
    assert _until(lambda: not process.is_alive(), 1.0)


def test_spawned_child_killed_is_engine_failed(
    tmp_path: Path, home: Path, engine: SpawnedEngine
) -> None:
    pixels = _batch(tmp_path, home)
    assert engine.start(threading.Event()) is not None
    process = engine.process
    assert process is not None
    process.kill()
    process.join(5)
    began = time.monotonic()
    with pytest.raises(EngineFailed) as sent:
        engine.send(0, pixels, 16)
    assert sent.value.reason == "stopped_unexpectedly"
    with pytest.raises(EngineFailed) as received:
        engine.receive()
    assert received.value.reason == "stopped_unexpectedly"
    assert time.monotonic() - began < 2


def test_child_dies_while_a_batch_is_with_it(
    tmp_path: Path, home: Path, engine: SpawnedEngine
) -> None:
    pixels = _batch(tmp_path, home)
    assert engine.start(threading.Event()) is not None
    engine.send(0, pixels, 16)
    process = engine.process
    assert process is not None
    process.kill()
    with pytest.raises(EngineFailed) as failed:
        engine.receive()
    assert failed.value.reason == "stopped_unexpectedly"


def test_child_with_a_bad_model_reports_it(tmp_path: Path, home: Path) -> None:
    bad = tmp_path / "not a model ö.onnx"
    bad.write_bytes(b"this isn't ONNX at all" * 100)
    eng = SpawnedEngine(bad, home)
    try:
        with pytest.raises(EngineFailed) as failed:
            eng.start(threading.Event())
        assert failed.value.reason == "model_unusable"
        assert str(failed.value)
    finally:
        eng.close(now=True)
    process = eng.process
    assert process is not None
    assert _until(lambda: not process.is_alive(), 5.0)


def test_serve_without_the_add_on_says_so(
    model: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(engine_mod, "load_ort", lambda: runtime.AddOn(None, (), "DLL failed"))
    parent, child = multiprocessing.Pipe()
    worker = threading.Thread(target=serve, args=(child, str(model), str(home)))
    worker.start()
    assert parent.poll(10)
    assert parent.recv() == ("failed", "no_add_on", "DLL failed")
    worker.join(10)
    assert not worker.is_alive()


def test_serve_runs_batches_until_told_to_finish(tmp_path: Path, model: Path, home: Path) -> None:
    pixels = _batch(tmp_path, home)
    parent, child = multiprocessing.Pipe()
    worker = threading.Thread(target=serve, args=(child, str(model), str(home)))
    worker.start()
    kind, provider = _after_trying(parent)
    assert (kind, isinstance(provider, str)) == ("ready", True)
    parent.send((7, pixels, 3))
    assert parent.poll(30)
    kind, batch_id, data, dims, bad, fell_back, fell_back_from, peak = parent.recv()
    assert (kind, batch_id, len(data), bad) == ("done", 7, 3 * dims * 2, [])
    assert (fell_back, fell_back_from) == (None, None)
    assert peak is None or peak > 1_000_000
    parent.send(None)
    worker.join(10)
    assert not worker.is_alive()


def _after_trying(parent: Any) -> tuple[Any, ...]:
    """The first message after the child's "trying" ones."""
    while True:
        assert parent.poll(30)
        message = parent.recv()
        if message[0] != "trying":
            return tuple(message)


def test_serve_names_each_provider_first(model: Path, home: Path) -> None:
    """The child says which provider it is about to try before each probe run (the CPU
    reference first) and before opening the chosen one, so the parent knows who crashed."""
    parent, child = multiprocessing.Pipe()
    worker = threading.Thread(target=serve, args=(child, str(model), str(home)))
    worker.start()
    messages: list[tuple[Any, ...]] = []
    while not messages or messages[-1][0] == "trying":
        assert parent.poll(30)
        messages.append(parent.recv())
    parent.send(None)
    worker.join(10)
    assert not worker.is_alive()
    trying = [m[1] for m in messages[:-1]]
    assert trying[0] == CPU
    assert all(m[0] == "trying" and m[1] in runtime.SHORT for m in messages[:-1])
    ready = messages[-1]
    assert ready[0] == "ready"
    ort = runtime.load_ort().ort
    assert ort is not None
    if runtime.candidates(ort)[0] == [CPU]:  # CPU-only, as in CI
        assert messages == [("trying", CPU), ("trying", CPU), ("ready", "CPU")]
    else:
        assert runtime.FULL[ready[1]] == CPU or runtime.FULL[ready[1]] in trying


def test_crash_while_opening_names_the_provider(model: Path, home: Path) -> None:
    """A native crash during the first Core ML compile: the parent knows it was Core ML."""
    eng = SpawnedEngine(model, home, target=crash_while_trying)
    try:
        with pytest.raises(EngineFailed) as failed:
            eng.start(threading.Event())
        assert failed.value.reason == "stopped_unexpectedly"
        assert eng.current_provider == COREML
    finally:
        eng.close(now=True)
    process = eng.process
    assert process is not None
    assert _until(lambda: not process.is_alive(), 5.0)
    assert process.exitcode != 0


def test_a_crash_opening_the_cpu_session_is_not_blamed_on_core_ml(model: Path, home: Path) -> None:
    """The probe picked Core ML; the child dies opening the CPU session that comes first. The
    parent knows it was on CPU, so Core ML isn't avoided for it."""
    eng = SpawnedEngine(model, home, target=crash_opening_cpu)
    try:
        with pytest.raises(EngineFailed) as failed:
            eng.start(threading.Event())
        assert failed.value.reason == "stopped_unexpectedly"
        assert eng.current_provider == CPU
    finally:
        eng.close(now=True)


def test_crash_after_ready_names_the_provider(model: Path, home: Path) -> None:
    eng = SpawnedEngine(model, home, target=crash_after_ready)
    try:
        assert eng.start(threading.Event()) == "CoreML"
        assert eng.current_provider == COREML
        eng.send(0, np.zeros(SHAPE, dtype=np.uint8), 16)
        with pytest.raises(EngineFailed) as failed:
            eng.receive()
        assert failed.value.reason == "stopped_unexpectedly"
        assert eng.current_provider == COREML
    finally:
        eng.close(now=True)
    process = eng.process
    assert process is not None and process.exitcode != 0


def test_stop_while_a_batch_is_with_the_child(
    tmp_path: Path, home: Path, engine: SpawnedEngine
) -> None:
    """Stop after sending: the batch the child has still comes back, and it exits cleanly."""
    pixels = _batch(tmp_path, home)
    stop = threading.Event()
    assert engine.start(stop) is not None
    engine.send(0, pixels, 12)
    stop.set()
    batch_id, vecs, bad = engine.receive()
    assert (batch_id, vecs.shape[0], bad) == (0, 12, [])
    process = engine.process
    assert process is not None
    engine.close()
    assert process.exitcode == 0


def test_a_child_that_does_not_finish_after_stop_is_given_up(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A child that is alive but never answers gets FINISH seconds after Stop, then fails."""
    monkeypatch.setattr(engine_mod, "FINISH", 0.5)
    context = multiprocessing.get_context("spawn")
    parent, child = context.Pipe()
    silent = context.Process(target=time.sleep, args=(60,), daemon=True)
    silent.start()
    eng = SpawnedEngine(tmp_path / "unused.onnx", home)
    stop = threading.Event()
    eng._conn, eng.process, eng._stop = parent, silent, stop
    try:
        stop.set()
        began = time.monotonic()
        with pytest.raises(EngineFailed) as failed:
            eng.receive()
        assert failed.value.reason == "failed"
        assert 0.4 < time.monotonic() - began < 3
    finally:
        eng.close(now=True)
        child.close()
    assert not silent.is_alive()


def test_serve_reports_a_file_error_as_a_failure(
    model: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An OSError that isn't the pipe (say, a file that vanished) is a failure with its message,
    not the parent going away."""

    def vanished(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError(2, "No such file or directory", "probe.json")

    monkeypatch.setattr(engine_mod, "start_session", vanished)
    parent, child = multiprocessing.Pipe()
    worker = threading.Thread(target=serve, args=(child, str(model), str(home)))
    worker.start()
    assert parent.poll(30)
    kind, reason, message = parent.recv()
    assert (kind, reason) == ("failed", "failed")
    assert "No such file or directory" in message
    worker.join(10)
    assert not worker.is_alive()


def test_runner_still_ignores_the_terminal() -> None:
    from culler.analyze import signals

    assert vars(runner)["terminal_signals_blocked"] is signals.terminal_signals_blocked
    assert vars(runner)["ignore_the_terminal"] is signals.ignore_the_terminal


# --- The update job --------------------------------------------------------------------------


@pytest.fixture
def lib12(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Catalog, int]]:
    monkeypatch.setattr(runner, "default_workers", lambda: 0)
    cat, lib = embed_library_fixture(tmp_path, 12)
    yield cat, lib
    cat.close()


def _ended(jobs: JobRunner) -> JobStatus:
    assert _until(
        lambda: (s := jobs.current()) is not None and s.state not in ("running", "stopping"), 120
    )
    status = jobs.current()
    assert status is not None
    return status


def _update(
    cat: Catalog, lib: int, home: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[JobStatus, list[str]]:
    steps: list[str] = []
    real_step = JobControl.step

    def step(self: JobControl, name: str) -> None:
        steps.append(name)
        real_step(self, name)

    monkeypatch.setattr(JobControl, "step", step)
    jobs = JobRunner()
    try:
        jobs.start("update", lib, update_work(cat, lib, home=home), stoppable=True)
        status = _ended(jobs)
    finally:
        jobs.shutdown()
    return status, steps


def test_update_embeds_between_compare_and_group(
    lib12: tuple[Catalog, int], home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cat, lib = lib12
    status, steps = _update(cat, lib, home, monkeypatch)
    assert (status.state, status.error) == ("done", None)
    assert steps[:2] == ["scan", "analyse"]
    assert steps[-2:] == [EMBED, "group"]
    assert steps.count(EMBED) == 1
    assert status.result is not None
    assert list(status.result) == ["scan", "analyse", "embed", "group"]
    embed = status.result["embed"]
    assert isinstance(embed, dict)
    assert (embed["embedded"], embed["errors"], embed["skipped"]) == (12, 0, None)
    assert status.result["group"] is not None
    count = cat.conn.execute("SELECT count(*) FROM embeddings WHERE vector IS NOT NULL")
    assert count.fetchone()[0] == 12


def test_update_without_model_shows_no_embed_step(
    lib12: tuple[Catalog, int], home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cat, lib = lib12
    models.remove(home, models.DEFAULT)
    status, steps = _update(cat, lib, home, monkeypatch)
    assert status.state == "done"
    assert EMBED not in steps and steps[-1] == "group"
    assert status.result is not None
    embed = status.result["embed"]
    assert isinstance(embed, dict) and embed["skipped"] == "no_model"
    assert status.result["group"] is not None


def test_update_survives_an_embed_failure(
    lib12: tuple[Catalog, int],
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    cat, lib = lib12

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("a bug in the embed step")

    monkeypatch.setattr(routes_jobs, "embed_library", broken)
    status, steps = _update(cat, lib, home, monkeypatch)
    assert (status.state, status.error) == ("done", None)
    assert steps[-1] == "group"
    assert status.result is not None
    embed = status.result["embed"]
    assert isinstance(embed, dict) and embed["skipped"] == "failed"
    assert status.result["group"] is not None
    assert "a bug in the embed step" in caplog.text


def test_stop_during_embed_skips_group(
    lib12: tuple[Catalog, int], home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cat, lib = lib12
    real = embed_mod.embed_library

    def stopped(*args: Any, **kwargs: Any) -> Any:
        kwargs["stop"].set()  # Stop pressed as the step begins
        return real(*args, **kwargs)

    monkeypatch.setattr(routes_jobs, "embed_library", stopped)
    status, steps = _update(cat, lib, home, monkeypatch)
    assert status.state == "stopped"
    assert status.result is not None
    assert status.result["group"] is None
    embed = status.result["embed"]
    assert isinstance(embed, dict) and embed["stopped"] is True
    assert "group" not in steps


def test_update_route_uses_the_servers_data_folder(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The update started from the page looks for the model where /api/ai puts it (the
    server's data folder), not in Culler's default one."""
    monkeypatch.setattr(runner, "default_workers", lambda: 0)
    cat, lib = embed_library_fixture(tmp_path, 6)
    server_home = tmp_path / "server home ö"
    install_tiny(server_home)
    models.remove(home, models.DEFAULT)  # the default folder has none
    ctx = make_ctx(cat, home=server_home)
    try:
        with client(ctx) as c:
            assert c.post(f"/api/libraries/{lib}/update").status_code == 202
            status = _ended(ctx.jobs)
    finally:
        ctx.jobs.shutdown()
        cat.close()
    assert (status.state, status.error) == ("done", None)
    assert status.result is not None
    embed = status.result["embed"]
    assert isinstance(embed, dict)
    assert (embed["embedded"], embed["skipped"]) == (6, None)
