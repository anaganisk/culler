"""What runs the model for the embed step: the `Engine` protocol, `SpawnedEngine`, which runs it in
one process of its own, and `InlineEngine`, which runs it in this process (for tests). The step
sends batches of 16 thumbnails and receives one vector per photo.
"""

from __future__ import annotations

import contextlib
import multiprocessing
import queue
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from multiprocessing.connection import Connection
from multiprocessing.process import BaseProcess
from pathlib import Path
from typing import Any, Final, Literal, Protocol, cast, get_args

import numpy as np
import numpy.typing as npt

from culler.ai.embedder import VECTOR_DTYPE, EmbedSession, start_session
from culler.ai.runtime import CPU, FULL, SHORT, ModelUnusable, OrtLike, first_line, load_ort
from culler.analyze.signals import ignore_the_terminal, terminal_signals_blocked

SkipReason = Literal[
    "no_add_on", "no_model", "model_damaged", "model_unusable", "stopped_unexpectedly", "failed"
]


if sys.platform == "win32":
    from multiprocessing.connection import PipeConnection

    Conn = Connection | PipeConnection  # what Pipe() gives there
else:
    Conn = Connection

POLL: Final = 0.2  # seconds between looks at `stop` and the child while waiting for it
FINISH: Final = 5.0  # seconds the child gets to finish its batch and exit before it is ended


class EngineFailed(Exception):
    """The engine can't go on. `reason` says why, for the job result."""

    def __init__(self, reason: SkipReason, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason: SkipReason = reason


class Engine(Protocol):
    @property
    def current_provider(self) -> str | None:
        """The provider (full name) the model is opening or running on, None before any."""
        ...

    @property
    def fell_back(self) -> str | None:
        """Why the engine switched to CPU during the run, or None if it didn't."""
        ...

    @property
    def fell_back_from(self) -> str | None:
        """The provider (full name) it switched to CPU from, or None."""
        ...

    def start(self, stop: threading.Event) -> str | None:
        """Open the model. Returns the provider's short name, or None if `stop` was set first.
        Raises EngineFailed."""
        ...

    def send(self, batch_id: int, pixels: npt.NDArray[np.uint8], n: int) -> None:
        """Queue a full (16, 224, 224, 3) batch whose first `n` rows are photos."""
        ...

    def receive(self) -> tuple[int, npt.NDArray[np.float16], list[int]]:
        """The oldest batch sent: its id, its `n` vectors, and the rows with no usable result.
        Raises EngineFailed."""
        ...

    def close(self, *, now: bool = False) -> None: ...


class InlineEngine:
    """The model in this process. A batch runs when it is received. A native crash in a
    provider here takes this process with it: nothing can catch it, so only SpawnedEngine can
    tell which provider crashed."""

    def __init__(self, model: Path, home: Path, ort: OrtLike | None = None) -> None:
        self._model = model
        self._home = home
        self._ort = ort
        self._session: EmbedSession | None = None
        # current_provider, fell_back and fell_back_from as they were at close
        self._ended: tuple[str | None, str | None, str | None] = (None, None, None)
        self._queue: deque[tuple[int, npt.NDArray[np.uint8], int]] = deque()

    @property
    def current_provider(self) -> str | None:
        return self._ended[0] if self._session is None else self._session.provider

    @property
    def fell_back(self) -> str | None:
        return self._ended[1] if self._session is None else self._session.fell_back

    @property
    def fell_back_from(self) -> str | None:
        return self._ended[2] if self._session is None else self._session.fell_back_from

    def start(self, stop: threading.Event) -> str | None:
        if stop.is_set():
            return None
        ort = self._ort
        if ort is None:
            add_on = load_ort()
            if add_on.ort is None:
                raise EngineFailed("no_add_on", add_on.error or "onnxruntime isn't installed")
            ort = add_on.ort
        try:
            self._session = start_session(ort, self._model, home=self._home)
        except ModelUnusable as exc:
            raise EngineFailed("model_unusable", first_line(exc)) from exc
        return SHORT.get(self._session.provider, self._session.provider)

    def send(self, batch_id: int, pixels: npt.NDArray[np.uint8], n: int) -> None:
        self._queue.append((batch_id, pixels, n))

    def receive(self) -> tuple[int, npt.NDArray[np.float16], list[int]]:
        if self._session is None or not self._queue:
            raise EngineFailed("failed", "nothing was sent")
        batch_id, pixels, n = self._queue.popleft()
        try:
            vecs, bad = self._session.run(pixels, n)
        except ModelUnusable as exc:
            raise EngineFailed("model_unusable", first_line(exc)) from exc
        return batch_id, vecs, bad

    def close(self, *, now: bool = False) -> None:
        self._queue.clear()
        if self._session is not None:
            self._ended = (self.current_provider, self.fell_back, self.fell_back_from)
        self._session = None


def peak_rss() -> int | None:
    """This process's peak memory in bytes (None on Windows, which has no `resource`)."""
    if sys.platform == "win32":
        return None
    import resource

    peak = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return peak if sys.platform == "darwin" else peak * 1024  # macOS gives bytes, Linux KB


def _read(
    conn: Conn, inbox: queue.SimpleQueue[tuple[int, npt.NDArray[np.uint8], int] | None]
) -> None:
    """Move each message from the parent into `inbox`, ending with None (also at EOF)."""
    try:
        while (message := conn.recv()) is not None:
            inbox.put(message)
    except (EOFError, OSError):
        pass
    inbox.put(None)


def serve(conn: Conn, model: str, home: str) -> None:
    """The embed process: open the model, then answer each batch until told to finish (None) or
    the parent goes away. See SpawnedEngine for the messages. It never writes to the catalog."""
    if threading.current_thread() is threading.main_thread():  # not when tests run it in a thread
        ignore_the_terminal()
    try:
        add_on = load_ort()
        if add_on.ort is None:
            conn.send(("failed", "no_add_on", add_on.error or "onnxruntime isn't installed"))
            return
        try:
            session = start_session(
                add_on.ort,
                Path(model),
                home=Path(home),
                on_try=lambda provider: conn.send(("trying", provider)),
            )
        except ModelUnusable as exc:
            conn.send(("failed", "model_unusable", first_line(exc)))
            return
        conn.send(("ready", SHORT.get(session.provider, session.provider)))
        # A thread takes each batch off the pipe as soon as it comes. Otherwise this process,
        # sending a result, and the parent, sending the next batch, could each wait for the
        # other to read (a pipe holds only a few KB). The parent keeps at most IN_FLIGHT
        # batches here, so the queue stays short.
        inbox: queue.SimpleQueue[tuple[int, npt.NDArray[np.uint8], int] | None] = (
            queue.SimpleQueue()
        )
        threading.Thread(target=_read, args=(conn, inbox), daemon=True).start()
        while True:
            message = inbox.get()
            if message is None:
                return
            batch_id, pixels, n = message
            try:
                vecs, bad = session.run(pixels, n)
            except ModelUnusable as exc:
                conn.send(("failed", "model_unusable", first_line(exc)))
                return
            vecs = vecs.astype(VECTOR_DTYPE, copy=False)
            conn.send(
                (
                    "done",
                    batch_id,
                    vecs.tobytes(),
                    vecs.shape[1],
                    bad,
                    session.fell_back,
                    session.fell_back_from,
                    peak_rss(),
                )
            )
    except (EOFError, ConnectionError):  # BrokenPipeError and the like: only the pipe says so
        return  # the parent has gone: nobody to tell
    except Exception as exc:  # an OSError reading a file, too: that is a failure, not the pipe
        with contextlib.suppress(OSError, ValueError):
            conn.send(("failed", "failed", first_line(exc)))
    finally:
        conn.close()


class SpawnedEngine:
    """The model in one process of its own, so a crash there (say, in Core ML) can't take Culler
    with it, and Stop can end it at once even while the model is still opening. Messages go over
    one duplex Pipe:
    - to the child: `(batch_id, pixels, n)`, or None to finish;
    - from it: `("trying", full provider name)` before each probe run and before each session
      it opens after the probe (CPU first, then the chosen accelerator), so if it dies,
      `current_provider` names the provider that was running; then `("ready", short provider
      name)`,
      `("done", batch_id, vectors bytes, D, bad rows, fell_back, fell_back_from,
      its peak RSS in bytes or None)` or `("failed", SkipReason, message)`.
    The child answers batches in the order they were sent. `target` is the child's function
    (tests give one that crashes)."""

    def __init__(
        self, model: Path, home: Path, *, target: Callable[[Conn, str, str], None] = serve
    ) -> None:
        self._model = model
        self._home = home
        self._target = target
        self._stop = threading.Event()
        self._conn: Conn | None = None
        self._current: str | None = None
        self._fell_back: str | None = None
        self._fell_back_from: str | None = None
        self.peak_rss: int | None = None  # the child's own peak memory, as of its last batch
        self.process: BaseProcess | None = None

    @property
    def current_provider(self) -> str | None:
        return self._current

    @property
    def fell_back(self) -> str | None:
        return self._fell_back

    @property
    def fell_back_from(self) -> str | None:
        return self._fell_back_from

    def start(self, stop: threading.Event) -> str | None:
        self._stop = stop
        context = multiprocessing.get_context("spawn")  # the same on every OS
        parent, child = context.Pipe()
        process = context.Process(
            target=self._target,
            args=(child, str(self._model), str(self._home)),
            name="culler-embed",
            daemon=True,  # never outlives Culler
        )
        with terminal_signals_blocked():
            process.start()
        child.close()  # only the child holds its end now, so its exit is an EOF here
        self._conn, self.process = parent, process
        message = self._wait(watch_stop=True)
        if message is None:
            self.close(now=True)
            return None
        if message[0] != "ready":
            raise EngineFailed("failed", f"the embed process said {message[0]!r} first")
        short = str(message[1])
        self._current = FULL.get(short, short)
        return short

    def send(self, batch_id: int, pixels: npt.NDArray[np.uint8], n: int) -> None:
        conn, process = self._conn, self.process
        if conn is None or process is None:
            raise EngineFailed("failed", "the embed process wasn't started")
        if not process.is_alive():
            raise EngineFailed("stopped_unexpectedly", "the embed process has stopped")
        try:
            conn.send((batch_id, pixels, n))
        except (OSError, ValueError) as exc:
            raise EngineFailed("stopped_unexpectedly", first_line(exc)) from exc

    def receive(self) -> tuple[int, npt.NDArray[np.float16], list[int]]:
        message = self._wait(watch_stop=False)
        if message is None or message[0] != "done":
            raise EngineFailed("failed", "the embed process answered out of turn")
        _, batch_id, data, dims, bad, fell_back, fell_back_from, peak = message
        if fell_back is not None and self._fell_back is None:
            self._current = CPU  # it switched to CPU during this batch
        self._fell_back = fell_back
        self._fell_back_from = fell_back_from
        self.peak_rss = None if peak is None else int(peak)
        vecs = np.frombuffer(data, dtype=VECTOR_DTYPE).reshape(-1, int(dims))
        return int(batch_id), vecs, [int(i) for i in bad]

    def _wait(self, *, watch_stop: bool) -> tuple[Any, ...] | None:
        """The child's next message other than "trying" (which only sets `current_provider`).
        With `watch_stop` (while the model opens), None as soon as `stop` is set. Otherwise a
        stop gives the child FINISH seconds for the batch it has.
        Raises EngineFailed if the child reports a failure, dies or takes too long after Stop."""
        conn, process = self._conn, self.process
        if conn is None or process is None:
            raise EngineFailed("failed", "the embed process wasn't started")
        stopped_at: float | None = None
        while True:
            if self._stop.is_set():
                if watch_stop:
                    return None
                stopped_at = time.monotonic() if stopped_at is None else stopped_at
                if time.monotonic() - stopped_at > FINISH:
                    raise EngineFailed("failed", "the embed process didn't finish after Stop")
            try:
                ready = conn.poll(POLL)
                message = conn.recv() if ready else None
            except (EOFError, OSError) as exc:
                raise EngineFailed("stopped_unexpectedly", "the embed process stopped") from exc
            if message is not None:
                if not isinstance(message, tuple) or not message:
                    raise EngineFailed("failed", "the embed process sent something odd")
                if message[0] == "failed":
                    reason = message[1] if message[1] in get_args(SkipReason) else "failed"
                    raise EngineFailed(cast(SkipReason, reason), str(message[2]))
                if message[0] == "trying":
                    self._current = str(message[1])
                    continue
                if watch_stop and self._stop.is_set():
                    return None  # Stop came while it was answering: Stop wins
                return message
            if not process.is_alive():
                raise EngineFailed("stopped_unexpectedly", "the embed process stopped")

    def close(self, *, now: bool = False) -> None:
        """Tell the child to finish and wait FINISH seconds for it, or with `now` end it at
        once. Either way it has exited (or been ended) when this returns."""
        conn, process = self._conn, self.process
        self._conn = None
        if process is not None and process.is_alive():
            if not now and conn is not None:
                with contextlib.suppress(OSError, ValueError):
                    conn.send(None)
                process.join(FINISH)
            if process.is_alive():
                process.terminate()
                process.join(FINISH)
            if process.is_alive():
                process.kill()
                process.join(FINISH)
        if conn is not None:
            conn.close()
