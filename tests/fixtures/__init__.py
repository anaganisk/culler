"""Synthetic test libraries. Built only inside temp folders, never on real photos."""

from __future__ import annotations

import tempfile
from pathlib import Path


def assert_in_temp(path: Path) -> None:
    """Fail loudly if `path` is not inside the system temp directory."""
    temp = Path(tempfile.gettempdir()).resolve()
    resolved = path.resolve()
    assert resolved.is_relative_to(temp), f"{resolved} is outside the temp dir {temp}"
