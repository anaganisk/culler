"""What runs the model for the embed step: the `Engine` protocol, and `InlineEngine`, which runs it
in this process. The step sends batches of 16 thumbnails and receives one vector per photo.
"""

from __future__ import annotations

import threading
from collections import deque
from pathlib import Path
from typing import Literal, Protocol

import numpy as np
import numpy.typing as npt

from culler.ai.embedder import EmbedSession, start_session
from culler.ai.runtime import SHORT, ModelUnusable, OrtLike, first_line, load_ort

SkipReason = Literal[
    "no_add_on", "no_model", "model_damaged", "model_unusable", "stopped_unexpectedly", "failed"
]


class EngineFailed(Exception):
    """The engine can't go on. `reason` says why, for the job result."""

    def __init__(self, reason: SkipReason, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason: SkipReason = reason


class Engine(Protocol):
    @property
    def fell_back(self) -> str | None:
        """Why the engine switched to CPU during the run, or None if it didn't."""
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
    """The model in this process. A batch runs when it is received."""

    def __init__(self, model: Path, home: Path, ort: OrtLike | None = None) -> None:
        self._model = model
        self._home = home
        self._ort = ort
        self._session: EmbedSession | None = None
        self._queue: deque[tuple[int, npt.NDArray[np.uint8], int]] = deque()

    @property
    def fell_back(self) -> str | None:
        return self._session.fell_back if self._session else None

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
        self._session = None
