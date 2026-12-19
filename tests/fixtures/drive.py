"""Unplugging a test library's drive by moving its folder away. Temp folders only."""

from __future__ import annotations

import os
import time
from pathlib import Path

from tests.fixtures import assert_in_temp

_WINDOWS = os.name == "nt"


def unplug(root: Path, away: Path, *, retry: bool = _WINDOWS, deadline: float = 10.0) -> None:
    """Move `root` to `away`, as if its drive were pulled out.

    Windows refuses to rename a folder while a file inside it is open, and analysis keeps
    one photo open while it reads it. So there (`retry`), a PermissionError is tried again
    every 10 ms until `deadline` seconds have passed, then raised. Elsewhere it is one rename.
    """
    assert_in_temp(root)
    assert_in_temp(away)
    end = time.monotonic() + deadline
    while True:
        try:
            root.rename(away)
            return
        except PermissionError:
            if not retry or time.monotonic() >= end:
                raise
            time.sleep(0.01)  # waits on the OS closing a file, not on our own code
