"""Removal plans: SAFETY.md step 1. A plan lists what would move and what won't, and why.

Building a plan moves nothing. It is stored in the catalog (S3) so that confirming it can
be single-use and time-limited.
"""

from __future__ import annotations

import secrets
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from culler.catalog.db import Catalog
from culler.catalog.marks import set_aside_ids
from culler.safety.checks import Blocked, PhotoFile, check_photo, last_in_stack, photo_files

PLAN_TTL_S: Final = 900


class PlanError(Exception):
    """A plan can't be made or used. The message is plain words for the user."""


@dataclass(frozen=True)
class PlannedPhoto:
    photo_id: int
    files: list[PhotoFile]


@dataclass(frozen=True)
class Plan:
    id: str
    library_id: int
    created_at: float
    photos: list[PlannedPhoto]
    blocked: list[Blocked]
    total_bytes: int

    @property
    def photo_count(self) -> int:
        return len(self.photos)


def make_plan(
    catalog: Catalog,
    library_id: int,
    photo_ids: Iterable[int] | None = None,
    *,
    now: Callable[[], float] = time.time,
) -> Plan:
    """Check each photo and store a plan of the ones that may move. Moves nothing.

    `photo_ids=None` means every set-aside photo in the library. Blocked photos come back
    in the order given, each with its reason; they aren't stored in the plan.
    """
    conn = catalog.conn
    row = conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,)).fetchone()
    if row is None:
        raise PlanError("That library isn't in Culler any more.")
    root = Path(str(row[0]))

    wanted = set_aside_ids(conn, library_id) if photo_ids is None else photo_ids
    ids = list(dict.fromkeys(int(p) for p in wanted))

    reasons: dict[int, str] = {}
    survivors: list[int] = []
    for pid in ids:
        reason = check_photo(conn, root, library_id, pid)
        if reason is None:
            survivors.append(pid)
        else:
            reasons[pid] = reason
    reasons.update(last_in_stack(conn, survivors))

    photos = [PlannedPhoto(pid, photo_files(conn, pid)) for pid in ids if pid not in reasons]
    blocked = [Blocked(pid, reasons[pid]) for pid in ids if pid in reasons]
    total = sum(f.size for p in photos for f in p.files)

    plan_id = secrets.token_urlsafe(16)
    created = now()
    with catalog.write() as w:
        w.execute(
            "INSERT INTO removal_plans (id, library_id, created_at, photo_count) "
            "VALUES (?, ?, ?, ?)",
            (plan_id, library_id, created, len(photos)),
        )
        w.executemany(
            "INSERT INTO removal_plan_photos (plan_id, photo_id) VALUES (?, ?)",
            [(plan_id, p.photo_id) for p in photos],
        )
    return Plan(plan_id, library_id, created, photos, blocked, total)
