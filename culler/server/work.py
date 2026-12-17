"""Counts the routes at work, so that Culler never closes the catalog under one of them.

Sync routes, their dependencies, background tasks and streamed answers run in worker threads.
Cancelling a request doesn't stop its thread, and closing a SQLite connection that a thread
is using can crash Python. So the count is taken inside the thread, and quitting waits for it.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import anyio.to_thread


class Work:
    def __init__(self) -> None:
        self._changed = threading.Condition()
        self._running = 0
        self._finished = False

    @property
    def running(self) -> int:
        with self._changed:
            return self._running

    def run[T](self, func: Callable[..., T], *args: Any) -> T:
        """Call `func(*args)` and count it while it runs. Refused once quitting started."""
        with self._changed:
            if self._finished:
                raise RuntimeError("Culler is quitting.")
            self._running += 1
        try:
            return func(*args)
        finally:
            with self._changed:
                self._running -= 1
                self._changed.notify_all()

    @contextmanager
    def counting(self) -> Iterator[None]:
        """Count everything the web framework runs in a thread while this is open. It all goes
        through `anyio.to_thread.run_sync`, which has no hook, so that one function is replaced
        and put back after. No route has to remember anything."""
        original = anyio.to_thread.run_sync

        async def run_sync(func: Callable[..., Any], *args: Any, **options: Any) -> Any:
            return await original(self.run, func, *args, **options)

        module: Any = anyio.to_thread
        module.run_sync = run_sync
        try:
            yield
        finally:
            module.run_sync = original

    def refuse(self) -> None:
        """Refuse new calls from now on."""
        with self._changed:
            self._finished = True

    def finish(self, on_wait: Callable[[], None], *, after: float = 1.0) -> None:
        """Refuse new calls, then wait for the running ones, however long they take. Calls
        `on_wait` once if that takes longer than `after` seconds."""

        def idle() -> bool:
            return self._running == 0

        with self._changed:
            self._finished = True
            if self._changed.wait_for(idle, timeout=after):
                return
        on_wait()
        with self._changed:
            self._changed.wait_for(idle)
