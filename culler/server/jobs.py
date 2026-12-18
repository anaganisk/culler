"""Long work, off the request threads: one job at a time, with progress and stop.

Each job runs on its own non-daemon thread. One lock covers every decision, so checking that
nothing is in the way and starting a job, a mark or a plan happen together with no gap between.
"""

from __future__ import annotations

import itertools
import logging
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Any, Final, Literal

from culler.paths import LibraryUnreachable
from culler.safety.plan import PlanError

log = logging.getLogger(__name__)

JobKind = Literal["update", "move", "put_back", "empty", "recover"]
JobState = Literal["running", "stopping", "done", "stopped", "failed"]
REMOVALS: Final = frozenset({"move", "put_back", "empty", "recover"})
RECOVER: Final = "recover"  # the step of an update that moves photos, as a removal does

BUSY: Final = "Culler is busy with something else. Wait for it to finish, then try again."
UPDATE_FAILED: Final = "Culler couldn't finish this. Try again."
REMOVAL_FAILED: Final = (
    "Culler couldn't finish this. Check the Holding area for notices, then try again."
)


@dataclass(frozen=True)
class JobStatus:
    id: int  # unique within one run of Culler
    kind: JobKind
    library_id: int | None  # None: every library that needs it (`recover`)
    state: JobState
    step: str | None
    done: int
    total: int
    stoppable: bool
    result: dict[str, object] | None
    error: str | None
    unreachable: bool  # it failed because the library's drive wasn't there, or went away


class JobBusy(Exception):
    def __init__(self) -> None:
        super().__init__(BUSY)


class JobControl:
    """What a job's work gets: how to report, and whether it was asked to stop."""

    def __init__(self, change: Callable[..., None]) -> None:
        self.stop = threading.Event()
        self._change = change

    def step(self, name: str) -> None:
        self._change(step=name, done=0, total=0)

    def progress(self, done: int, total: int) -> None:
        self._change(done=done, total=total)


class JobRunner:
    def __init__(self) -> None:
        self._lock = threading.Condition()  # told when a mark or plan is done, and on shutdown
        self._ids = itertools.count(1)
        self._status: JobStatus | None = None  # the running job, else the last one
        self._control: JobControl | None = None
        self._thread: threading.Thread | None = None
        self._marking: list[int] = []  # the threads inside `marking`
        self._planning: list[int] = []  # the threads inside `planning`
        self._closed = False

    def start(
        self,
        kind: JobKind,
        library_id: int | None,
        work: Callable[[JobControl], dict[str, object]],
        *,
        stoppable: bool,
        check: Callable[[], object] | None = None,
    ) -> JobStatus:
        """Run `work` in the background. Raises JobBusy while another job runs and once Culler
        is quitting. Every job first waits for the plans being made, and a removal also for the
        marks being saved. So never call this inside `catalog.write()`: they may need it.

        `check` runs last, when nothing is in the way any more. If it raises, there is no job.
        Everyone waits for it, so it may only read the catalog, and briefly."""
        with self._lock:
            while True:
                if self._closed or self._running():
                    raise JobBusy
                in_the_way = self._planning + (self._marking if kind in REMOVALS else [])
                if not in_the_way:
                    break
                if threading.get_ident() in in_the_way:
                    raise RuntimeError(f"A {kind} job can't start inside marking() or planning().")
                self._lock.wait()  # then look again: another job may have started
            if check is not None:
                check()
            status = JobStatus(
                id=next(self._ids),
                kind=kind,
                library_id=library_id,
                state="running",
                step=None,
                done=0,
                total=0,
                stoppable=stoppable,
                result=None,
                error=None,
                unreachable=False,
            )
            control = JobControl(self._change)
            thread = threading.Thread(
                target=self._run, args=(kind, work, control), name=f"culler-{kind}", daemon=False
            )
            thread.start()  # first: if it fails, there is no job. The job can't report yet.
            self._status, self._control, self._thread = status, control, thread
            return status

    def current(self) -> JobStatus | None:
        """The running job, else the last one that ended."""
        with self._lock:
            return self._status

    def stop(self, job_id: int) -> JobStatus | None:
        """Ask this job to stop. Its status, or None if it isn't running or can't be stopped."""
        with self._lock:
            if self._status is None or self._status.id != job_id or not self._ask_to_stop():
                return None
            return self._status

    @contextmanager
    def planning(self) -> Iterator[None]:
        """Hold this while making a removal plan. Raises JobBusy while any job runs and once
        Culler is quitting. No job starts inside it: an update would change the files that the
        plan is reading, and a removal would move them."""
        thread = threading.get_ident()
        with self._lock:
            if self._closed or self._running():
                raise JobBusy
            self._planning.append(thread)
        try:
            yield
        finally:
            with self._lock:
                self._planning.remove(thread)
                self._lock.notify_all()

    def removal_running(self) -> bool:
        with self._lock:
            return self._removing()

    @contextmanager
    def marking(self) -> Iterator[None]:
        """Hold this while changing marks. Raises JobBusy while a removal runs, and no removal
        starts inside it. Keep it short."""
        thread = threading.get_ident()
        with self._lock:
            if self._removing():
                raise JobBusy
            self._marking.append(thread)
        try:
            yield
        finally:
            with self._lock:
                self._marking.remove(thread)
                self._lock.notify_all()

    def shutdown(self, on_wait: Callable[[], None] | None = None, *, after: float = 1.0) -> None:
        """Refuse new jobs, ask the running one to stop if it can, and wait until its thread
        has ended, however long that takes. Calls `on_wait` once if that takes longer than
        `after` seconds."""
        with self._lock:
            self._closed = True
            self._lock.notify_all()
            self._ask_to_stop()
            thread = self._thread
        if thread is None:
            return
        thread.join(after)
        if thread.is_alive():
            if on_wait is not None:
                on_wait()
            thread.join()

    # --- With the lock held ---

    def _running(self) -> bool:
        return self._status is not None and self._status.state in ("running", "stopping")

    def _removing(self) -> bool:
        status = self._status
        return self._running() and (
            status is not None and (status.kind in REMOVALS or status.step == RECOVER)
        )

    def _ask_to_stop(self) -> bool:
        if self._status is None or self._control is None:
            return False
        if not (self._running() and self._status.stoppable):
            return False
        self._control.stop.set()
        self._status = replace(self._status, state="stopping")
        return True

    # --- On the job's thread ---

    def _change(self, **changes: Any) -> None:
        with self._lock:
            assert self._status is not None
            self._status = replace(self._status, **changes)

    def _run(
        self,
        kind: JobKind,
        work: Callable[[JobControl], dict[str, object]],
        control: JobControl,
    ) -> None:
        result: dict[str, object] | None = None
        error: str | None = None
        unreachable = False
        try:
            result = work(control)
        except (PlanError, LibraryUnreachable) as exc:  # a refusal, in plain words
            error = str(exc)
            unreachable = isinstance(exc, LibraryUnreachable)
        except BaseException as exc:  # whatever it was, the job must not look running for ever
            log.error("The %s job failed", kind, exc_info=exc)
            error = REMOVAL_FAILED if kind in REMOVALS else UPDATE_FAILED
        with self._lock:
            assert self._status is not None
            # Stopped even if the work got to its end first: that is what the user asked for.
            ended: JobState = (
                "failed" if error is not None else "stopped" if control.stop.is_set() else "done"
            )
            self._status = replace(
                self._status, state=ended, result=result, error=error, unreachable=unreachable
            )
