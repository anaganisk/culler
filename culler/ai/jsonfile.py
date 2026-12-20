"""Small JSON files under `home/ai/` written atomically (docs/CONTRIBUTING.md §2)."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from pathlib import Path

from culler.ai.runtime import first_line


def write_atomic(path: Path, data: object, *, prefix: str) -> str | None:
    """Write `data` as JSON: temp file in the same folder, then replace. Returns a note on failure
    (never raises), None on success."""
    tmp: Path | None = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=path.parent, prefix=prefix, suffix=".tmp")
        tmp = Path(name)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
        tmp.replace(path)  # os.replace underneath: atomic on every OS
    except OSError as exc:
        if tmp is not None:
            with contextlib.suppress(OSError):
                tmp.unlink()
        return f"couldn't save the result: {first_line(exc)}"
    return None
