"""Who may make a preview now. Decoding a RAW takes a lot of memory, so only a few at a time;
and a request that waits keeps a server thread, so only a few of those, and not for long."""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

BUSY_PICTURES: Final = "Culler is still preparing pictures. Try again in a moment."


class PicturesBusy(Exception):
    def __init__(self) -> None:
        super().__init__(BUSY_PICTURES)


class PreviewQueue:
    def __init__(self, *, at_once: int = 2, waiting: int = 4, patience: float = 5.0) -> None:
        self.patience = patience  # seconds
        self._at_once = at_once
        self._most_waiting = waiting
        self._changed = threading.Condition()
        self._decoding = 0
        self._line: deque[object] = deque()  # those waiting, first come first served
        self._closed = False

    @property
    def waiting(self) -> int:
        with self._changed:
            return len(self._line)

    @contextmanager
    def turn(self) -> Iterator[None]:
        """Decode inside this. Raises PicturesBusy if too many wait already, after waiting too
        long, and once Culler is quitting."""
        me = object()

        def ready() -> bool:
            return self._closed or (self._decoding < self._at_once and self._line[0] is me)

        with self._changed:
            free = self._decoding < self._at_once and not self._line
            if self._closed or (not free and len(self._line) >= self._most_waiting):
                raise PicturesBusy
            self._line.append(me)
            try:
                if not self._changed.wait_for(ready, self.patience) or self._closed:
                    raise PicturesBusy
                self._decoding += 1
            finally:
                self._line.remove(me)
                self._changed.notify_all()  # someone else is first now
        try:
            yield
        finally:
            with self._changed:
                self._decoding -= 1
                self._changed.notify_all()

    def close(self) -> None:
        """Culler is quitting: send everyone who waits away, and let nobody else in."""
        with self._changed:
            self._closed = True
            self._changed.notify_all()
