"""Keeping the terminal's signals away from Culler's helper processes.

Ctrl+C in a terminal, and closing it (SIGHUP), reach the helper processes too (the analyser's
workers, the embed step's process). That would kill them and fail the run, but whoever started
them decides what it means (`stop`), so they never see it.
"""

from __future__ import annotations

import signal
import sys
from collections.abc import Iterator
from contextlib import contextmanager


def ignore_the_terminal() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if sys.platform != "win32":
        signal.signal(signal.SIGHUP, signal.SIG_IGN)


@contextmanager
def terminal_signals_blocked() -> Iterator[None]:
    """A process started in here begins with those signals blocked, which covers the moments
    before `ignore_the_terminal` runs in it, and Python's own helper process, where nothing of
    ours runs. Only this thread is affected. Windows has no such thing."""
    if sys.platform == "win32":
        yield
        return
    before = signal.pthread_sigmask(signal.SIG_BLOCK, ())  # only reads it
    try:  # blocking can itself end in KeyboardInterrupt, once the block is in place
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGHUP})
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)
