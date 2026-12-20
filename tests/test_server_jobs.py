"""Background jobs: one at a time, with progress, stop, and an orderly end when quitting."""

from __future__ import annotations

import http.client
import json
import logging
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import closing, suppress
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import pytest

from culler import instance
from culler.ai import models
from culler.ai.engine import InlineEngine
from culler.ai.runtime import COREML, CPU
from culler.analyze import embed as embed_mod
from culler.analyze import hashing, runner
from culler.analyze.runner import analyze_library
from culler.catalog.db import Catalog
from culler.group.stacks import group_library
from culler.paths import catalog_path
from culler.safety.plan import PlanError
from culler.scan import pairing, walk
from culler.scan.scanner import add_library, scan_library
from culler.server import routes_jobs, run
from culler.server.jobs import REMOVALS, JobBusy, JobControl, JobKind, JobRunner, JobStatus
from culler.server.work import Work
from tests.fake_children import Script, ScriptedEngines
from tests.fixtures import assert_in_temp
from tests.fixtures.drive import unplug
from tests.fixtures.images import encode_jpeg, scene
from tests.fixtures.library import Manifest, os_path
from tests.fixtures.thumbs import install_tiny
from tests.server_client import client, make_ctx
from tests.test_server_run import FINISHING, _free_port, _running, _token

BUSY = "Culler is busy with something else. Wait for it to finish, then try again."
REMOVAL_KINDS: list[JobKind] = ["move", "put_back", "empty", "recover"]


def _until[T](value: Callable[[], T | None], what: str) -> T:
    """Wait for `value` to return something true."""
    deadline = time.monotonic() + 60
    while not (got := value()):
        assert time.monotonic() < deadline, f"gave up waiting for {what}"
        time.sleep(0.005)
    return got


def _ended(jobs: JobRunner) -> JobStatus:
    def ended() -> JobStatus | None:
        status = jobs.current()
        return status if status and status.state not in ("running", "stopping") else None

    return _until(ended, "the job to end")


class Slow:
    """Work that says when it started and goes on until `leave` is set."""

    def __init__(self) -> None:
        self.entered = threading.Event()
        self.leave = threading.Event()
        self.ended = threading.Event()

    def __call__(self, control: JobControl) -> dict[str, object]:
        self.entered.set()
        assert self.leave.wait(30)
        self.ended.set()
        return {"moved": 3}


def _quick(control: JobControl) -> dict[str, object]:
    return {}


def _until_stopped(control: JobControl) -> dict[str, object]:
    assert control.stop.wait(30)
    return {"saved": 1}


@pytest.fixture
def jobs() -> Iterator[JobRunner]:
    runner = JobRunner()
    yield runner
    runner.shutdown()


@pytest.fixture
def slow() -> Iterator[Slow]:
    work = Slow()
    yield work
    work.leave.set()


# --- One at a time -------------------------------------------------------------------------


def test_a_job_runs_and_reports(jobs: JobRunner, slow: Slow) -> None:
    assert jobs.current() is None
    started = jobs.start("move", 7, slow, stoppable=False)
    assert started == JobStatus(
        id=started.id,
        kind="move",
        library_id=7,
        state="running",
        step=None,
        done=0,
        total=0,
        stoppable=False,
        result=None,
        error=None,
        unreachable=False,
    )
    assert jobs.current() == started
    slow.leave.set()
    ended = _ended(jobs)
    assert (ended.id, ended.state, ended.result) == (started.id, "done", {"moved": 3})
    assert ended.error is None


def test_a_second_job_is_refused_until_the_first_ends(jobs: JobRunner, slow: Slow) -> None:
    first = jobs.start("update", 1, slow, stoppable=True)
    for kind in ("update", *REMOVAL_KINDS):
        with pytest.raises(JobBusy) as info:
            jobs.start(kind, 1, _quick, stoppable=False)
        assert str(info.value) == BUSY
    slow.leave.set()
    _ended(jobs)
    assert jobs.start("move", 1, _quick, stoppable=False).id != first.id


def test_only_one_of_many_racing_starts_wins(jobs: JobRunner, slow: Slow) -> None:
    count = 8
    together = threading.Barrier(count)

    def start(_: int) -> bool:
        together.wait(30)
        try:
            jobs.start("move", 1, slow, stoppable=False)
        except JobBusy:
            return False
        return True

    with ThreadPoolExecutor(count) as pool:
        assert sum(pool.map(start, range(count))) == 1


def test_a_job_has_its_own_thread_that_is_not_a_daemon(jobs: JobRunner) -> None:
    seen: list[threading.Thread] = []

    def work(control: JobControl) -> dict[str, object]:
        seen.append(threading.current_thread())
        return {}

    jobs.start("update", 1, work, stoppable=True)
    _ended(jobs)
    assert seen[0] is not threading.current_thread()
    assert not seen[0].daemon


def test_a_thread_that_will_not_start_leaves_no_job(
    jobs: JobRunner, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(self: threading.Thread) -> None:
        raise RuntimeError("can't start new thread")

    with monkeypatch.context() as patch:
        patch.setattr(threading.Thread, "start", fail)
        with pytest.raises(RuntimeError, match="new thread"):
            jobs.start("move", 1, _quick, stoppable=False)
    assert jobs.current() is None
    jobs.start("move", 1, _quick, stoppable=False)


def test_step_and_progress_show_while_it_runs(jobs: JobRunner) -> None:
    at, go = threading.Barrier(2), threading.Barrier(2)

    def work(control: JobControl) -> dict[str, object]:
        control.step("analyse")
        control.progress(2, 5)
        at.wait(30)
        go.wait(30)
        control.step("group")  # counts belong to a step
        at.wait(30)
        go.wait(30)
        return {}

    def seen() -> tuple[str | None, int, int, str]:
        at.wait(30)
        status = jobs.current()
        go.wait(30)
        assert status is not None
        return status.step, status.done, status.total, status.state

    jobs.start("update", 1, work, stoppable=True)
    assert seen() == ("analyse", 2, 5, "running")
    assert seen() == ("group", 0, 0, "running")


# --- Stop ----------------------------------------------------------------------------------


def test_stop_ends_a_stoppable_job_as_stopped(jobs: JobRunner) -> None:
    go = threading.Event()

    def work(control: JobControl) -> dict[str, object]:
        assert control.stop.wait(30)
        assert go.wait(30)
        return {"saved": 1}

    job = jobs.start("update", 1, work, stoppable=True)
    stopping = jobs.stop(job.id)
    assert stopping is not None and (stopping.id, stopping.state) == (job.id, "stopping")
    assert jobs.current() == stopping
    with pytest.raises(JobBusy):  # stopping still counts as running
        jobs.start("update", 1, _quick, stoppable=True)
    assert jobs.stop(job.id)  # asking twice is fine
    go.set()
    ended = _ended(jobs)
    assert (ended.state, ended.result, ended.error) == ("stopped", {"saved": 1}, None)
    assert not jobs.stop(job.id)
    assert jobs.current() == ended


def test_a_removal_is_not_stoppable(jobs: JobRunner, slow: Slow) -> None:
    job = jobs.start("move", 1, slow, stoppable=False)
    assert not jobs.stop(job.id)
    assert jobs.current() == job
    slow.leave.set()
    assert _ended(jobs).state == "done"


def test_an_old_id_never_stops_a_newer_job(jobs: JobRunner) -> None:
    old = jobs.start("update", 1, _quick, stoppable=True)
    _ended(jobs)
    new = jobs.start("update", 1, _until_stopped, stoppable=True)
    assert not jobs.stop(old.id)
    assert not jobs.stop(new.id + 1)
    assert jobs.current() == new
    assert jobs.stop(new.id)


# --- Failures ------------------------------------------------------------------------------


def _raising(exc: BaseException) -> Callable[[JobControl], dict[str, object]]:
    def work(control: JobControl) -> dict[str, object]:
        raise exc

    return work


def test_a_refused_plan_fails_with_its_own_message(
    jobs: JobRunner, caplog: pytest.LogCaptureFixture
) -> None:
    jobs.start("move", 1, _raising(PlanError("This plan is too old.")), stoppable=False)
    ended = _ended(jobs)
    assert (ended.state, ended.error, ended.result) == ("failed", "This plan is too old.", None)
    assert caplog.records == []  # a plain refusal, not a fault


REMOVAL_FAILED = "Culler couldn't finish this. Check the Holding area for notices, then try again."


@pytest.mark.parametrize(
    ("kind", "message"),
    [
        ("update", "Culler couldn't finish this. Try again."),
        *((kind, REMOVAL_FAILED) for kind in REMOVAL_KINDS),
    ],
)
@pytest.mark.parametrize("exc", [ValueError("secret detail"), SystemExit(4)])
def test_an_unexpected_error_is_logged_and_kept_from_the_user(
    jobs: JobRunner,
    caplog: pytest.LogCaptureFixture,
    kind: JobKind,
    message: str,
    exc: BaseException,
) -> None:
    jobs.start(kind, 1, _raising(exc), stoppable=False)
    ended = _ended(jobs)
    assert (ended.state, ended.error) == ("failed", message)
    [record] = caplog.records
    assert record.levelno == logging.ERROR
    assert record.exc_info is not None and record.exc_info[1] is exc
    jobs.start("move", 1, _quick, stoppable=False)  # and the next one may run


def test_a_failure_while_stopping_is_still_a_failure(jobs: JobRunner) -> None:
    def work(control: JobControl) -> dict[str, object]:
        assert control.stop.wait(30)
        raise ValueError("x")

    jobs.stop(jobs.start("update", 1, work, stoppable=True).id)
    assert _ended(jobs).state == "failed"


# --- Marks and removals exclude each other -------------------------------------------------


def test_removal_kinds() -> None:
    assert frozenset(REMOVAL_KINDS) == REMOVALS


@pytest.mark.parametrize("kind", REMOVAL_KINDS)
def test_no_marking_while_a_removal_runs(jobs: JobRunner, slow: Slow, kind: JobKind) -> None:
    assert not jobs.removal_running()
    jobs.start(kind, 1, slow, stoppable=False)
    assert jobs.removal_running()
    with pytest.raises(JobBusy), jobs.marking():
        pytest.fail("marked during a removal")
    slow.leave.set()
    _ended(jobs)
    assert not jobs.removal_running()
    with jobs.marking():
        pass


def _starting(jobs: JobRunner, kind: JobKind, work: Any) -> Future[JobStatus]:
    """Start a removal on another thread, which has to wait because something is being marked."""
    answer: Future[JobStatus] = Future()

    def start() -> None:
        try:
            answer.set_result(jobs.start(kind, 1, work, stoppable=False))
        except BaseException as exc:
            answer.set_exception(exc)

    threading.Thread(target=start, daemon=True).start()
    with pytest.raises(FutureTimeout):
        answer.result(timeout=0.1)
    return answer


@pytest.mark.parametrize("kind", REMOVAL_KINDS)
def test_a_removal_waits_for_marks_being_saved(jobs: JobRunner, kind: JobKind) -> None:
    marking = [0]
    seen: list[int] = []

    def work(control: JobControl) -> dict[str, object]:
        seen.append(marking[0])
        return {}

    with jobs.marking():
        marking[0] += 1
        with pytest.raises(ValueError, match="x"), jobs.marking():  # two pages may mark at once
            answer = _starting(jobs, kind, work)
            raise ValueError("x")
        with pytest.raises(FutureTimeout):  # the other mark is still being saved
            answer.result(timeout=0.1)
        assert jobs.current() is None
        marking[0] -= 1
    assert answer.result(timeout=30).kind == kind
    assert _ended(jobs).state == "done"
    assert seen == [0]


def test_only_one_of_two_waiting_removals_starts(jobs: JobRunner, slow: Slow) -> None:
    with jobs.marking():
        answers = [_starting(jobs, "move", slow), _starting(jobs, "empty", slow)]
    errors = [answer.exception(timeout=30) for answer in answers]
    assert sorted(type(e).__name__ for e in errors) == ["JobBusy", "NoneType"]


def test_shutdown_releases_a_waiting_removal(jobs: JobRunner) -> None:
    with jobs.marking():
        answer = _starting(jobs, "move", _quick)
        jobs.shutdown()
        with pytest.raises(JobBusy):  # while the mark is still being saved
            answer.result(timeout=30)
    assert jobs.current() is None


def test_a_removal_started_inside_its_own_mark_is_an_error(jobs: JobRunner) -> None:
    with jobs.marking(), pytest.raises(RuntimeError, match="marking"):  # or it waits for ever
        jobs.start("move", 1, _quick, stoppable=False)


def test_marking_and_an_update_go_together(jobs: JobRunner, slow: Slow) -> None:
    with jobs.marking():
        jobs.start("update", 1, slow, stoppable=True)
    with jobs.marking():
        assert not jobs.removal_running()


def test_marking_and_removals_never_overlap_in_a_race(jobs: JobRunner) -> None:
    inside = {"marking": 0, "removal": 0}
    overlaps: list[str] = []
    done = {"marking": 0, "removal": 0}
    end = time.monotonic() + 0.5

    def removal(control: JobControl) -> dict[str, object]:
        inside["removal"] += 1
        if inside["marking"]:
            overlaps.append("removal")
        done["removal"] += 1
        inside["removal"] -= 1
        return {}

    def mark() -> None:
        while time.monotonic() < end:
            try:
                with jobs.marking():
                    inside["marking"] += 1
                    if inside["removal"]:
                        overlaps.append("marking")
                    done["marking"] += 1
                    inside["marking"] -= 1
            except JobBusy:
                pass

    def remove() -> None:
        while time.monotonic() < end:
            with suppress(JobBusy):
                jobs.start("move", 1, removal, stoppable=False)

    with ThreadPoolExecutor(2) as pool:
        for future in [pool.submit(mark), pool.submit(remove)]:
            future.result(timeout=30)
    assert overlaps == []
    assert all(done.values())


# --- No job while a plan is being made, and no plan while a job runs -------------------------

ALL_KINDS: list[JobKind] = ["update", *REMOVAL_KINDS]


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_no_planning_while_a_job_runs(jobs: JobRunner, slow: Slow, kind: JobKind) -> None:
    jobs.start(kind, 1, slow, stoppable=True)
    for _ in ("running", "stopping"):
        with pytest.raises(JobBusy), jobs.planning():
            pytest.fail("planned while a job runs")
        jobs.stop(1)
    slow.leave.set()
    _ended(jobs)
    with jobs.planning():
        pass


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_every_job_waits_for_a_plan_being_made(jobs: JobRunner, kind: JobKind) -> None:
    with jobs.planning():
        with pytest.raises(ValueError, match="x"), jobs.planning():  # two pages may plan at once
            answer = _starting(jobs, kind, _quick)
            raise ValueError("x")
        with pytest.raises(FutureTimeout):  # the other plan is still being made
            answer.result(timeout=0.1)
        assert jobs.current() is None
    assert answer.result(timeout=30).kind == kind
    assert _ended(jobs).state == "done"


def test_marking_and_planning_go_together(jobs: JobRunner) -> None:
    with jobs.marking(), jobs.planning():
        pass
    with jobs.planning(), jobs.marking():
        answer = _starting(jobs, "move", _quick)
    assert answer.result(timeout=30).kind == "move"


def test_shutdown_releases_a_job_waiting_for_a_plan(jobs: JobRunner) -> None:
    with jobs.planning():
        answer = _starting(jobs, "update", _quick)
        jobs.shutdown()
        with pytest.raises(JobBusy):  # while the plan is still being made
            answer.result(timeout=30)
    assert jobs.current() is None
    with pytest.raises(JobBusy), jobs.planning():
        pytest.fail("planned while quitting")


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_a_job_started_inside_its_own_plan_is_an_error(jobs: JobRunner, kind: JobKind) -> None:
    with jobs.planning(), pytest.raises(RuntimeError, match="planning"):  # or it waits for ever
        jobs.start(kind, 1, _quick, stoppable=False)


def test_the_last_check_is_made_when_nothing_is_in_the_way(jobs: JobRunner) -> None:
    """What it looks at can't change between the check and the start of the job."""
    planning, refuse = [False], [False]
    seen: list[bool] = []

    def check() -> None:
        seen.append(planning[0])
        if refuse[0]:
            raise PlanError("No.")

    def start() -> JobStatus:
        return jobs.start("move", 1, _quick, stoppable=False, check=check)

    with ThreadPoolExecutor(1) as pool:
        with jobs.planning():
            planning[0] = True
            answer = pool.submit(start)
            with pytest.raises(FutureTimeout):
                answer.result(timeout=0.1)
            planning[0] = False
        first = answer.result(timeout=30)
    assert seen == [False]
    ended = _ended(jobs)
    refuse[0] = True
    with pytest.raises(PlanError, match="No"):
        start()
    assert (jobs.current(), ended.id) == (ended, first.id)  # no new job
    refuse[0] = False
    start()


# --- Quitting ------------------------------------------------------------------------------


def test_shutdown_waits_for_a_removal_and_refuses_new_jobs(jobs: JobRunner, slow: Slow) -> None:
    jobs.start("move", 1, slow, stoppable=False)
    told: list[bool] = []

    def on_wait() -> None:
        told.append(slow.ended.is_set())
        status = jobs.current()
        assert status is not None and status.state == "running"  # not asked to stop
        slow.leave.set()

    jobs.shutdown(on_wait, after=0.05)
    assert slow.ended.is_set()
    assert told == [False]
    status = jobs.current()
    assert status is not None and status.state == "done"
    with pytest.raises(JobBusy):
        jobs.start("update", 1, _quick, stoppable=True)
    jobs.shutdown()  # again is fine


def test_shutdown_asks_an_update_to_stop(jobs: JobRunner) -> None:
    jobs.start("update", 1, _until_stopped, stoppable=True)
    jobs.shutdown(lambda: pytest.fail("it stops at once"), after=30)
    status = jobs.current()
    assert status is not None and status.state == "stopped"


def test_quitting_refuses_routes_before_waiting_for_a_job(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = Work()
    refused: list[str] = []

    def shutdown(self: JobRunner, *args: Any, **kwargs: Any) -> None:
        with pytest.raises(RuntimeError, match="quitting"):
            work.run(lambda: None)
        refused.append("routes")

    monkeypatch.setattr(run, "Work", lambda: work)
    monkeypatch.setattr(run, "_run", lambda *args, **kwargs: None)
    monkeypatch.setattr(JobRunner, "shutdown", shutdown)
    assert run.serve(_free_port(), open_browser=False) == 0
    assert refused == ["routes"]


def test_shutdown_with_no_job(jobs: JobRunner) -> None:
    jobs.shutdown(lambda: pytest.fail("nothing to wait for"))


# --- Routes --------------------------------------------------------------------------------


@pytest.fixture
def library(tmp_path: Path, synthetic_library: Manifest) -> Path:
    root = tmp_path / "my photos é"
    assert_in_temp(root)
    shutil.copytree(os_path(Path(synthetic_library.root)), os_path(root), symlinks=True)
    return root


@pytest.fixture
def in_process(monkeypatch: pytest.MonkeyPatch) -> None:
    """Analyse without worker processes. The real-process tests below use them."""
    monkeypatch.setattr(runner, "default_workers", lambda: 0)


def _counts(report: Any) -> dict[str, object]:
    values = {k: len(v) if isinstance(v, list) else v for k, v in asdict(report).items()}
    return {k: v for k, v in values.items() if k not in ("seconds", "library_id")}


def test_update_scans_analyses_and_groups(
    catalog: Catalog,
    library: Path,
    in_process: None,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps: list[str] = []
    progress: list[tuple[int, int]] = []
    real_step, real_progress = JobControl.step, JobControl.progress

    def step(self: JobControl, name: str) -> None:
        steps.append(name)
        real_step(self, name)

    def note(self: JobControl, done: int, total: int) -> None:
        progress.append((done, total))
        real_progress(self, done, total)

    monkeypatch.setattr(JobControl, "step", step)
    monkeypatch.setattr(JobControl, "progress", note)
    # The model is in Culler's default data folder, but not in this server's: the update
    # looks only in the server's, so there is no embed step.
    default_home = tmp_path / "default home"
    monkeypatch.setenv("CULLER_HOME", str(default_home))
    monkeypatch.setattr(models, "DEFAULT", install_tiny(default_home))
    library_id = add_library(catalog, library)
    ctx = make_ctx(catalog)
    assert ctx.home != default_home and models.status(default_home, models.DEFAULT).state == "ready"
    with client(ctx) as c:
        assert c.get("/api/job").json()["job"] is None
        answer = c.post(f"/api/libraries/{library_id}/update")
        assert answer.status_code == 202
        job = answer.json()
        assert (job["kind"], job["library_id"], job["state"]) == ("update", library_id, "running")
        assert job["stoppable"] is True
        _ended(ctx.jobs)
        ended = c.get("/api/job").json()["job"]
    ctx.jobs.shutdown()
    assert (ended["id"], ended["state"], ended["error"]) == (job["id"], "done", None)
    assert steps == ["scan", "analyse", "compare", "group"]

    with closing(Catalog(tmp_path / "same" / "catalog.sqlite")) as other:
        other_id = add_library(other, library)
        scan = scan_library(other, other_id)
        analysis = analyze_library(other, other_id)
        groups = group_library(other, other_id)
    result = ended["result"]
    assert list(result) == ["scan", "analyse", "embed", "group"]
    assert result["embed"]["skipped"] == "no_model"  # the server's home has no model
    for name, report in (("scan", scan), ("analyse", analysis), ("group", groups)):
        expected = _counts(report)
        assert {k: result[name][k] for k in expected} == expected
        assert any(expected.values())
    assert (analysis.total, analysis.total) in progress
    assert progress[-1] == (analysis.full_hashed, analysis.full_hashed)  # comparing copies


def _update(ctx: Any, catalog: Catalog, library_id: int) -> dict[str, Any]:
    with client(ctx) as c:
        assert c.post(f"/api/libraries/{library_id}/update").status_code == 202
        _ended(ctx.jobs)
        ended = c.get("/api/job").json()["job"]
    ctx.jobs.shutdown()
    assert ended["state"] == "done", ended
    result: dict[str, Any] = ended["result"]
    return result


def _piles(catalog: Catalog, library_id: int) -> list[tuple[str, int, list[int]]]:
    out = []
    for s in catalog.conn.execute(
        "SELECT id, kind, pick_photo_id FROM stacks WHERE library_id = ?", (library_id,)
    ).fetchall():
        members = sorted(
            int(r[0])
            for r in catalog.conn.execute(
                "SELECT photo_id FROM stack_members WHERE stack_id = ?", (s["id"],)
            )
        )
        out.append((str(s["kind"]), int(s["pick_photo_id"]), members))
    return sorted(out)


def _is_sorted(catalog: Catalog, library_id: int) -> bool:
    row = catalog.conn.execute("SELECT sorted FROM libraries WHERE id = ?", (library_id,))
    return bool(row.fetchone()[0])


def test_update_groups_with_vectors(
    catalog: Catalog, library: Path, in_process: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("onnxruntime")
    ctx = make_ctx(catalog)
    monkeypatch.setattr(models, "DEFAULT", install_tiny(ctx.home))
    monkeypatch.setattr(embed_mod, "SpawnedEngine", InlineEngine)  # no process in a test
    library_id = add_library(catalog, library)
    result = _update(ctx, catalog, library_id)
    group = result["group"]
    assert result["embed"]["embedded"] > 0
    assert group["with_vectors"] == result["embed"]["embedded"]
    # the other counters reach the result too
    assert {"vetoed", "burst_help", "vector_links"} <= set(group)
    assert all(isinstance(group[k], int) for k in ("vetoed", "burst_help", "vector_links"))
    assert _is_sorted(catalog, library_id)


def test_update_survives_an_unwritable_device_file(
    catalog: Catalog, library: Path, in_process: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`home/ai` is a file, so neither the probe's answer nor what the run used can be saved:
    the update still embeds and groups."""
    pytest.importorskip("onnxruntime")
    ctx = make_ctx(catalog)
    monkeypatch.setattr(models, "DEFAULT", install_tiny(ctx.home))
    monkeypatch.setattr(embed_mod, "SpawnedEngine", InlineEngine)
    (ctx.home / "ai").write_bytes(b"not a folder")
    library_id = add_library(catalog, library)
    result = _update(ctx, catalog, library_id)
    assert result["embed"]["skipped"] is None and result["embed"]["embedded"] > 0
    assert result["group"]["with_vectors"] == result["embed"]["embedded"]
    assert (ctx.home / "ai").read_bytes() == b"not a folder"


def test_update_after_a_crash_groups_with_vectors(
    catalog: Catalog, library: Path, in_process: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("onnxruntime")
    ctx = make_ctx(catalog)
    monkeypatch.setattr(models, "DEFAULT", install_tiny(ctx.home))
    factory = ScriptedEngines(Script(COREML, crash_after=0), Script(CPU))
    monkeypatch.setattr(embed_mod, "SpawnedEngine", factory)
    library_id = add_library(catalog, library)
    result = _update(ctx, catalog, library_id)
    embed = result["embed"]
    assert (embed["crashed"], embed["skipped"], embed["provider"]) == ("CoreML", None, "CPU")
    assert embed["embedded"] == embed["total"] > 0
    assert result["group"]["with_vectors"] > 0
    assert len(factory.engines) == 2


def test_update_without_model_groups_by_phash(
    catalog: Catalog, library: Path, in_process: None
) -> None:
    ctx = make_ctx(catalog)
    library_id = add_library(catalog, library)
    result = _update(ctx, catalog, library_id)
    group = result["group"]
    assert result["embed"]["skipped"] == "no_model"
    assert (group["with_vectors"], group["vetoed"], group["burst_help"]) == (0, 0, 0)
    assert group["vector_links"] == 0
    assert _is_sorted(catalog, library_id)
    made = _piles(catalog, library_id)
    assert made
    group_library(catalog, library_id, vectors_from=None)
    assert _piles(catalog, library_id) == made


@pytest.mark.parametrize("step", ["scan", "analyse", "group"])
def test_stopping_an_update(
    catalog: Catalog,
    library: Path,
    in_process: None,
    monkeypatch: pytest.MonkeyPatch,
    step: str,
) -> None:
    name = {"scan": "scan_library", "analyse": "analyze_library", "group": "group_library"}[step]
    real = getattr(routes_jobs, name)
    entered, leave = threading.Event(), threading.Event()

    def held(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert leave.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(routes_jobs, name, held)
    library_id = add_library(catalog, library)
    ctx = make_ctx(catalog)
    with client(ctx) as c:
        job = c.post(f"/api/libraries/{library_id}/update").json()
        assert entered.wait(30)
        busy = c.post(f"/api/libraries/{library_id}/update")
        assert busy.status_code == 409
        assert busy.json() == {"error": {"code": "busy", "message": BUSY}}
        answer = c.post(f"/api/job/{job['id']}/stop")
        assert (answer.status_code, answer.json()["state"]) == (200, "stopping")
        assert (answer.json()["id"], answer.json()["step"]) == (job["id"], step)
        leave.set()
        ended = _ended(ctx.jobs)
    ctx.jobs.shutdown()
    assert ended.state == "stopped"
    assert ended.result is not None
    ran = ["scan", "analyse", "embed", "group"]
    ran = ran[: ran.index(step) + 1]
    assert [k for k, v in ended.result.items() if v is not None] == ran


def test_what_cannot_be_stopped(catalog: Catalog, slow: Slow) -> None:
    ctx = make_ctx(catalog)
    job = ctx.jobs.start("move", 1, slow, stoppable=False)
    with client(ctx) as c:
        for job_id in (job.id, job.id + 1):
            answer = c.post(f"/api/job/{job_id}/stop")
            assert answer.status_code == 409
            assert answer.json() == {
                "error": {
                    "code": "cant_stop",
                    "message": "This can't be stopped partway. It will finish soon.",
                }
            }
    slow.leave.set()
    ctx.jobs.shutdown()


def test_stop_answers_with_the_job_it_stopped(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = make_ctx(catalog)
    job = ctx.jobs.start("update", 1, _until_stopped, stoppable=True)
    newer = replace(job, id=job.id + 1)  # as if another had started since
    monkeypatch.setattr(ctx.jobs, "current", lambda: newer)
    with client(ctx) as c:
        assert c.post(f"/api/job/{job.id}/stop").json()["id"] == job.id
    ctx.jobs.shutdown()


def test_connections_stay_few_over_many_jobs(catalog: Catalog, jobs: JobRunner) -> None:
    def work(control: JobControl) -> dict[str, object]:
        return {"libraries": catalog.conn.execute("SELECT count(*) FROM libraries").fetchone()[0]}

    for _ in range(50):
        jobs.start("update", 1, work, stoppable=True)
        assert _ended(jobs).result == {"libraries": 0}
    assert len(catalog._all) <= 3  # this thread's and those of the last jobs


def test_update_of_an_unknown_library(catalog: Catalog) -> None:
    ctx = make_ctx(catalog)
    with client(ctx) as c:
        for library_id in (1, 2**63 - 1):
            answer = c.post(f"/api/libraries/{library_id}/update")
            assert (answer.status_code, answer.json()["error"]["code"]) == (404, "not_found")
        for bad in ("0", "-1", str(2**63), "x"):
            assert c.post(f"/api/libraries/{bad}/update").status_code == 422
            assert c.post(f"/api/job/{bad}/stop").status_code == 422
    assert ctx.jobs.current() is None


# --- An unplugged drive --------------------------------------------------------------------


class Drive:
    """A library that can be unplugged, and what Culler says about it."""

    def __init__(self, catalog: Catalog, root: Path) -> None:
        assert_in_temp(root)
        self.catalog = catalog
        self.root = root
        self.away = root.with_name("unplugged")
        self.id = add_library(catalog, root)
        self.ctx = make_ctx(catalog)
        self.http = client(self.ctx)

    def unplug(self) -> None:
        if self.root.exists():
            unplug(self.root, self.away)

    def plug_in(self) -> None:
        self.away.rename(self.root)

    def update(self) -> JobStatus:
        assert self.http.post(f"/api/libraries/{self.id}/update").status_code == 202
        return _ended(self.ctx.jobs)

    def refused(self) -> None:
        ended = self.update()
        message = f"Culler can't reach {self.root}. Connect the drive and try again."
        assert (ended.state, ended.error, ended.unreachable) == ("failed", message, True)
        assert ended.step != "group"

    def summary(self) -> Any:
        [row] = self.http.get("/api/libraries").json()["libraries"]
        return row

    def unreadable(self) -> set[str]:
        rows = self.catalog.conn.execute(
            "SELECT f.rel_path FROM analysis a JOIN files f ON f.id = a.file_id "
            "WHERE a.error IS NOT NULL"
        )
        return {str(r[0]) for r in rows}

    def queued(self) -> int:
        row = self.catalog.conn.execute(
            "SELECT count(*) FROM files WHERE needs_analysis = 1 AND role != 'xmp' "
            "AND state = 'present'"
        ).fetchone()
        return int(row[0])

    def whole(self, m: Manifest) -> None:
        """Everything is found, as if the drive had never been away."""
        ended = self.update()
        assert (ended.state, ended.error) == ("done", None)
        assert (self.unreadable(), self.queued()) == (set(m.corrupt), 0)
        assert self.summary()["sorted"]
        here = f"/api/libraries/{self.id}"
        photos = self.http.get(f"{here}/photos?limit=500").json()["photos"]
        assert photos and all(p["has_thumb"] != (p["error"] is not None) for p in photos)
        assert self.http.get(f"{here}/copies").json()["total"] == len(m.copy_sets)


@pytest.fixture
def drive(catalog: Catalog, library: Path, in_process: None) -> Iterator[Drive]:
    drive = Drive(catalog, library)
    yield drive
    drive.ctx.jobs.shutdown()


def test_an_update_of_an_unplugged_drive_marks_nothing_unreadable(
    drive: Drive, synthetic_library: Manifest, monkeypatch: pytest.MonkeyPatch
) -> None:
    def then_stop(catalog: Catalog, library_id: int) -> Any:
        report = scan_library(catalog, library_id)
        job = drive.ctx.jobs.current()
        assert job is not None and drive.ctx.jobs.stop(job.id)
        return report

    with monkeypatch.context() as patch:
        patch.setattr(routes_jobs, "scan_library", then_stop)
        assert drive.update().state == "stopped"
    waiting = drive.queued()
    assert waiting > 0
    drive.unplug()
    for _ in range(2):
        drive.refused()
        assert (drive.unreadable(), drive.queued()) == (set(), waiting)
    assert drive.catalog.conn.execute("SELECT count(*) FROM scans").fetchone()[0] == 1
    drive.plug_in()
    drive.whole(synthetic_library)


def test_a_drive_pulled_while_it_is_scanned(
    drive: Drive, synthetic_library: Manifest, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folders were listed, but their files can't be looked at any more."""
    drive.whole(synthetic_library)
    before, names = list(drive.catalog.conn.iterdump()), 0

    def role_of(name: str) -> Any:
        nonlocal names
        names += 1
        if names == 4:
            drive.unplug()
        return pairing.role_of(name)

    with monkeypatch.context() as patch:
        patch.setattr(walk, "role_of", role_of)
        drive.refused()
    assert names >= 4
    assert list(drive.catalog.conn.iterdump()) == before
    drive.plug_in()
    drive.whole(synthetic_library)


@pytest.mark.parametrize("when", ["scan", "analyse", "copies"])
def test_a_drive_unplugged_during_an_update(
    drive: Drive, synthetic_library: Manifest, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    real_progress = JobControl.progress

    def scan(catalog: Catalog, library_id: int) -> Any:
        report = scan_library(catalog, library_id)
        drive.unplug()
        return report

    def progress(self: JobControl, done: int, total: int) -> None:
        if done == 10:
            drive.unplug()
        real_progress(self, done, total)

    def full_hash(*args: Any) -> bytes:
        drive.unplug()
        return hashing.full_hash(*args)

    with monkeypatch.context() as patch:
        if when == "scan":
            patch.setattr(routes_jobs, "scan_library", scan)
        elif when == "analyse":
            patch.setattr(JobControl, "progress", progress)
        else:
            patch.setattr(runner, "full_hash", full_hash)
        drive.refused()
    assert drive.unreadable() <= set(synthetic_library.corrupt)
    assert not drive.summary()["sorted"]  # whatever it found is not all there is
    drive.plug_in()
    drive.whole(synthetic_library)


def test_stopping_while_copies_are_compared(
    drive: Drive, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, synthetic_library: Manifest
) -> None:
    """Every file was looked at by then, but the copies aren't known. That isn't forgotten when
    another library is updated."""

    def full_hash(path: Path, stop: threading.Event | None = None) -> bytes:
        job = drive.ctx.jobs.current()
        assert job is not None
        assert (job.step, job.done) == ("compare", 0)
        assert job.total > 0
        drive.ctx.jobs.stop(job.id)
        return hashing.full_hash(path, stop)

    with monkeypatch.context() as patch:
        patch.setattr(runner, "full_hash", full_hash)
        assert drive.update().state == "stopped"
    assert (drive.summary()["sorted"], drive.summary()["waiting"]) == (False, 0)
    other = tmp_path / "other"
    other.mkdir()
    other_id = add_library(drive.catalog, other)
    drive.http.post(f"/api/libraries/{other_id}/update")
    assert _ended(drive.ctx.jobs).state == "done"
    rows = drive.http.get("/api/libraries").json()["libraries"]
    assert [row["sorted"] for row in rows] == [False, True]
    drive.catalog.conn.execute("DELETE FROM libraries WHERE id = ?", (other_id,))
    drive.whole(synthetic_library)


# --- A real `culler`, stopped while a job runs ---------------------------------------------


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "culler home"
    monkeypatch.setenv("CULLER_HOME", str(folder))
    return folder


# `culler` with a removal job and a route that each go on until the test lets them end.
WITH_SLOW_REMOVAL = """
import sys, time
from culler.cli import main
from culler.paths import data_dir
from culler.server import run

real = run.create_app

def create_app(ctx):
    app = real(ctx)
    with ctx.catalog.write() as conn:
        conn.execute("CREATE TABLE probe (note TEXT)")

    def slow(name):
        def note(text):
            with ctx.catalog.write() as conn:
                conn.execute("INSERT INTO probe VALUES (?)", (f"{name} {text}",))

        note("starts")
        (data_dir() / f"{name} started").touch()
        end = time.monotonic() + 60
        while not (data_dir() / f"{name} may end").exists() and time.monotonic() < end:
            time.sleep(0.01)
        note("ends")
        (data_dir() / f"{name} ended").touch()
        return {}

    @app.get("/api/slow-removal")
    def slow_removal():
        ctx.jobs.start("move", 1, lambda control: slow("job"), stoppable=False)

    @app.get("/api/slow-route")
    def slow_route():
        slow("route")

    return app

run.create_app = create_app
raise SystemExit(main(["--no-browser", "--port", sys.argv[1]]))
"""


def _ask(port: int, method: str, path: str, token: str = "") -> Any:
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as conn:
        conn.request(method, path, headers={"X-Culler-Token": token})
        answer = conn.getresponse()
        body = json.loads(answer.read())
        assert answer.status < 300, body
        return body


def _until_finishing(proc: subprocess.Popen[str]) -> list[str]:
    """What the terminal shows up to the line that says Culler waits for something."""
    assert proc.stdout is not None
    shown = [proc.stdout.readline()]
    while FINISHING not in shown[-1]:
        assert shown[-1], f"culler quit under running work: {shown}"
        shown.append(proc.stdout.readline())
    return shown


def _notes(home: Path) -> list[str]:
    with closing(sqlite3.connect(home / "catalog.sqlite")) as conn:
        return [row[0] for row in conn.execute("SELECT note FROM probe ORDER BY rowid")]


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
def test_quitting_lets_a_running_removal_finish(home: Path) -> None:
    port = _free_port()
    with _running(home, port, WITH_SLOW_REMOVAL) as proc:
        assert proc.stdout is not None
        _ask(port, "GET", "/api/slow-removal")
        _until((home / "job started").exists, "the job to start")
        proc.send_signal(signal.SIGINT)
        shown = _until_finishing(proc)
        for sig in (signal.SIGINT, signal.SIGTERM):  # impatience changes nothing
            proc.send_signal(sig)
        with pytest.raises(instance.AlreadyRunning):
            instance.acquire(home)
        (home / "job may end").touch()
        assert proc.wait(timeout=30) == 0
        shown.append(proc.stdout.read())
    assert _notes(home) == ["job starts", "job ends"]
    assert "".join(shown) == FINISHING + "\n"


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
def test_waiting_for_a_job_and_then_a_route_is_said_once(home: Path) -> None:
    port = _free_port()
    with (
        _running(home, port, WITH_SLOW_REMOVAL) as proc,
        closing(http.client.HTTPConnection("127.0.0.1", port, timeout=10)) as route,
    ):
        assert proc.stdout is not None
        _ask(port, "GET", "/api/slow-removal")
        _until((home / "job started").exists, "the job to start")
        route.request("GET", "/api/slow-route")
        _until((home / "route started").exists, "the route to start")
        proc.send_signal(signal.SIGINT)
        shown = _until_finishing(proc)
        (home / "job may end").touch()
        _until((home / "job ended").exists, "the job to end")
        time.sleep(1.5)  # waiting for a route is announced after one second
        assert proc.poll() is None
        (home / "route may end").touch()
        assert proc.wait(timeout=30) == 0
        shown.append(proc.stdout.read())
    assert _notes(home) == ["job starts", "route starts", "job ends", "route ends"]
    assert "".join(shown).count(FINISHING) == 1
    assert "Traceback" not in "".join(shown)


# `culler` with two worker processes that saves often, and says how its job ended.
WITH_TWO_WORKERS = """
import sys
from culler.analyze import hashing, runner
from culler.cli import main
from culler.server import run

runner.default_workers = lambda: 2
runner.BATCH = 10
real = run.create_app
contexts = []

def create_app(ctx):
    contexts.append(ctx)
    return real(ctx)

run.create_app = create_app
code = main(["--no-browser", "--port", sys.argv[1]])
print("The job ended as", contexts[0].jobs.current().state)
raise SystemExit(code)
"""


@pytest.mark.skipif(sys.platform == "win32", reason="signals to a child are POSIX only")
@pytest.mark.parametrize("when", ["workers are starting", "some are saved"])
@pytest.mark.parametrize("name", ["SIGINT", "SIGHUP"])
def test_a_terminal_stops_an_update(home: Path, tmp_path: Path, when: str, name: str) -> None:
    """Ctrl+C and closing the terminal reach every process of its foreground group, workers
    too."""
    photos = tmp_path / "photos"
    photos.mkdir()
    assert_in_temp(photos)
    jpeg = encode_jpeg(scene(1, 1500, 1000))
    count = 600
    for n in range(count):
        (photos / f"IMG_{n:04}.jpg").write_bytes(jpeg + str(n).encode())
    with closing(Catalog(catalog_path())) as catalog:
        library_id = add_library(catalog, photos)
    port = _free_port()
    enough = 30 if when == "some are saved" else 0
    with _running(home, port, WITH_TWO_WORKERS) as proc:
        token = _token(port)
        _ask(port, "POST", f"/api/libraries/{library_id}/update", token)

        def far_enough() -> bool:
            job = _ask(port, "GET", "/api/job")["job"]
            assert job["state"] == "running", job
            return bool(job["step"] == "analyse" and job["done"] >= enough)

        _until(far_enough, "the update to get going")
        if sys.platform != "win32":  # for mypy: this test never runs there
            os.killpg(proc.pid, signal.Signals[name])
        assert proc.wait(timeout=60) == 0
        assert proc.stdout is not None
        shown = proc.stdout.read()
    assert shown.replace(FINISHING + "\n", "", 1) == "The job ended as stopped\n"
    with closing(sqlite3.connect(home / "catalog.sqlite")) as conn:
        saved = conn.execute("SELECT count(*) FROM analysis WHERE error IS NULL").fetchone()[0]
    assert max(enough - 10, 1) <= saved < count
    instance.release(instance.acquire(home))
