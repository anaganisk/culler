"""Stand-ins for the embed process.

The functions are top-level so a spawned child can import them as `SpawnedEngine`'s `target`;
they end the child the way a native crash in an accelerator would (a segfault, which Python
can't catch). `ScriptedEngines` is an in-process engine factory for `embed_library` whose
engines say which provider they run on and "die" when the script says so.
"""

from __future__ import annotations

import faulthandler
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

from culler.ai.embedder import start_session
from culler.ai.engine import Conn, Engine, EngineFailed, InlineEngine
from culler.ai.runtime import COREML, CPU, SHORT
from tests.fake_ort import FakeOrt, FakeSession


def _segfault() -> None:
    faulthandler.disable()  # no Python traceback on the test's stderr
    faulthandler._sigsegv()  # type: ignore[attr-defined]  # a real SIGSEGV (an access violation on Windows)


def crash_while_trying(conn: Conn, model: str, home: str) -> None:
    """Says it is trying Core ML, then dies, as during a first Core ML compile."""
    conn.send(("trying", COREML))
    _segfault()


def crash_after_ready(conn: Conn, model: str, home: str) -> None:
    """Opens "on Core ML", takes one batch, then dies before answering it."""
    conn.send(("trying", COREML))
    conn.send(("ready", "CoreML"))
    conn.recv()
    _segfault()


class _CpuCrashOrt(FakeOrt):
    """Core ML passes the probe; then opening a CPU session dies natively."""

    def __init__(self) -> None:
        super().__init__([COREML, CPU])
        self.opened_coreml = False

    def InferenceSession(self, path: str, *args: Any, **kwargs: Any) -> FakeSession:
        session = super().InferenceSession(path, *args, **kwargs)
        if session.get_providers()[0] == COREML:
            self.opened_coreml = True
        elif self.opened_coreml:
            _segfault()
        return session


def crash_opening_cpu(conn: Conn, model: str, home: str) -> None:
    """The real start_session (a fresh probe that picks Core ML), dying when it opens the CPU
    session it reads the model's dimensions from, before the Core ML one."""
    start_session(
        _CpuCrashOrt(),
        Path(model),
        home=Path(home),
        on_try=lambda provider: conn.send(("trying", provider)),
    )


@dataclass(frozen=True)
class Script:
    """One engine's part. `provider` is its `current_provider` (full name, or None). With
    `crash_after` it raises EngineFailed("stopped_unexpectedly") after answering that many
    batches (0: while opening); with `stop_first` it sets the step's stop just before."""

    provider: str | None
    crash_after: int | None = None
    stop_first: bool = False
    fell_back: str | None = None
    fell_back_from: str | None = None


class ScriptedEngine:
    """An InlineEngine (the real vectors) that follows a Script."""

    def __init__(self, model: Path, home: Path, script: Script) -> None:
        self.inner = InlineEngine(model, home)
        self.script = script
        self.answered = 0
        self.closed = False
        self._stop = threading.Event()

    @property
    def current_provider(self) -> str | None:
        return self.script.provider

    @property
    def fell_back(self) -> str | None:
        return self.script.fell_back

    @property
    def fell_back_from(self) -> str | None:
        return self.script.fell_back_from

    def _die(self) -> None:
        if self.script.stop_first:
            self._stop.set()
        raise EngineFailed("stopped_unexpectedly", "the embed process stopped")

    def start(self, stop: threading.Event) -> str | None:
        self._stop = stop
        if self.script.crash_after == 0:
            self._die()
        if self.inner.start(stop) is None:
            return None
        provider = self.script.provider
        return None if provider is None else SHORT.get(provider, provider)

    def send(self, batch_id: int, pixels: npt.NDArray[np.uint8], n: int) -> None:
        self.inner.send(batch_id, pixels, n)

    def receive(self) -> tuple[int, npt.NDArray[np.float16], list[int]]:
        if self.answered == self.script.crash_after:
            self._die()
        self.answered += 1
        return self.inner.receive()

    def close(self, *, now: bool = False) -> None:
        self.closed = True
        self.inner.close(now=now)


class ScriptedEngines:
    """A factory for `embed_library(engine=...)`: engine i follows `scripts[i]` (the last
    script again for any later one)."""

    def __init__(self, *scripts: Script) -> None:
        self.scripts = scripts
        self.engines: list[ScriptedEngine] = []

    def __call__(self, model: Path, home: Path) -> Engine:
        script = self.scripts[min(len(self.engines), len(self.scripts) - 1)]
        engine = ScriptedEngine(model, home, script)
        self.engines.append(engine)
        return engine
