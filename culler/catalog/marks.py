"""Photo flags: Keep, none, Set aside (stored in `photos.flag`)."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable

from culler.catalog.db import Catalog

KEEP = 1
NONE = 0
SET_ASIDE = -1


def set_flag(catalog: Catalog, photo_ids: Iterable[int], flag: int) -> int:
    """Set one flag on many photos. Returns how many rows changed."""
    if flag not in (KEEP, NONE, SET_ASIDE):
        raise ValueError(f"Not a flag: {flag}")
    rows = [(flag, int(pid), flag) for pid in photo_ids]
    changed = 0
    with catalog.write() as conn:
        for params in rows:
            changed += conn.execute(
                "UPDATE photos SET flag = ? WHERE id = ? AND flag != ?", params
            ).rowcount
    return changed


def set_aside_ids(conn: sqlite3.Connection, library_id: int) -> list[int]:
    """Present photos set aside and not already in the holding area, in id order."""
    return [
        int(r[0])
        for r in conn.execute(
            "SELECT id FROM photos WHERE library_id = ? AND flag = ? AND status = 'present' "
            "AND held_batch_id IS NULL ORDER BY id",
            (library_id, SET_ASIDE),
        )
    ]
