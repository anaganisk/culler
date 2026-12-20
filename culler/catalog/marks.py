"""Photo flags: Keep, none, Set aside (stored in `photos.flag`); and stars, 0 to 5
(`photos.rating`), which are apart from them."""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from culler.catalog import browse
from culler.catalog.db import Catalog
from culler.catalog.flags import KEEP as KEEP  # `as`: other modules import them from here
from culler.catalog.flags import MOST_STARS, NO_STARS
from culler.catalog.flags import NONE as NONE
from culler.catalog.flags import SET_ASIDE as SET_ASIDE


class PileChanged(Exception):
    """The pile isn't what the user was looking at when they decided."""


class CopiesChanged(Exception):
    """The copies aren't what the user was looking at when they decided."""


class PickSetAside(Exception):
    """The user had set Our pick aside."""


@dataclass(frozen=True)
class KeepPickResult:
    """The photos whose mark changed."""

    kept: list[int]
    set_aside: list[int]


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


def mark_photos(catalog: Catalog, photo_ids: Iterable[int], flag: int) -> int:
    """Set one flag on photos the user can see, all or none of them. Returns how many changed.
    Raises browse.NotFound if any is unknown, gone or in the holding area."""
    if flag not in (KEEP, NONE, SET_ASIDE):
        raise ValueError(f"Not a flag: {flag}")
    wanted = set(photo_ids)
    ids = json.dumps(list(wanted))
    with catalog.write() as conn:
        found = conn.execute(
            "SELECT count(*) FROM photos p WHERE p.id IN (SELECT value FROM json_each(?)) "
            f"AND {browse.CURRENT_SQL}",
            (ids,),
        ).fetchone()[0]
        if found != len(wanted):
            raise browse.NotFound("Not every photo is there to mark")
        return conn.execute(
            "UPDATE photos SET flag = ? WHERE id IN (SELECT value FROM json_each(?)) AND flag != ?",
            (flag, ids, flag),
        ).rowcount


def rate_photos(catalog: Catalog, photo_ids: Iterable[int], rating: int) -> int:
    """Give photos the user can see this many stars (0 for none), all or none of them. Their
    marks stay as they are. Returns how many changed. Raises browse.NotFound if any is unknown,
    gone or in the holding area."""
    if not NO_STARS <= rating <= MOST_STARS:
        raise ValueError(f"Not a rating: {rating}")
    wanted = set(photo_ids)
    ids = json.dumps(list(wanted))
    with catalog.write() as conn:
        found = conn.execute(
            "SELECT count(*) FROM photos p WHERE p.id IN (SELECT value FROM json_each(?)) "
            f"AND {browse.CURRENT_SQL}",
            (ids,),
        ).fetchone()[0]
        if found != len(wanted):
            raise browse.NotFound("Not every photo is there to rate")
        return conn.execute(
            "UPDATE photos SET rating = ? WHERE id IN (SELECT value FROM json_each(?)) "
            "AND rating != ?",
            (rating, ids, rating),
        ).rowcount


def keep_pick(
    catalog: Catalog, pile_id: int, pick_photo_id: int, photo_ids: Sequence[int]
) -> KeepPickResult:
    """Keep Our pick and set aside the rest of the pile, except photos that have a mark already.

    `pick_photo_id` and `photo_ids` (in any order) are what the user saw. Raises PileChanged if
    the pile isn't exactly that any more: grouping rebuilds piles and can give a new one an old
    id. Raises PickSetAside if the user had set the pick aside. Either way no mark changes.
    """
    with catalog.write() as conn:  # compared and marked in one transaction
        pile = browse.current_pile(conn, pile_id)
        if (
            pile is None
            or pile.pick_photo_id != pick_photo_id
            or sorted(pile.photo_ids) != sorted(photo_ids)
        ):
            raise PileChanged
        flags = {
            int(r[0]): int(r[1])
            for r in conn.execute(
                "SELECT id, flag FROM photos WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(pile.photo_ids),),
            )
        }
        if flags[pick_photo_id] == SET_ASIDE:
            raise PickSetAside
        unmarked = [pid for pid in pile.photo_ids if flags[pid] == NONE]
        result = KeepPickResult(
            kept=[pid for pid in unmarked if pid == pick_photo_id],
            set_aside=[pid for pid in unmarked if pid != pick_photo_id],
        )
        conn.executemany(
            "UPDATE photos SET flag = ? WHERE id = ?",
            [(KEEP, pid) for pid in result.kept] + [(SET_ASIDE, pid) for pid in result.set_aside],
        )
        return result


def keep_copy(
    catalog: Catalog, set_id: int, photo_id: int, photo_ids: Sequence[int]
) -> KeepPickResult:
    """Keep this copy, whatever its mark was, and set aside the other copies that have no mark.

    `photo_ids` (in any order) are the copies the user saw; `photo_id` is one of them. Raises
    CopiesChanged if the set isn't exactly that any more, or `photo_id` isn't in it. Then no
    mark changes.
    """
    with catalog.write() as conn:  # compared and marked in one transaction
        current = browse.current_copy_set(conn, set_id)
        if current is None or sorted(current) != sorted(photo_ids) or photo_id not in current:
            raise CopiesChanged
        flags = {
            int(r[0]): int(r[1])
            for r in conn.execute(
                "SELECT id, flag FROM photos WHERE id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(current)),),
            )
        }
        result = KeepPickResult(
            kept=[photo_id] if flags[photo_id] != KEEP else [],
            set_aside=[pid for pid in current if pid != photo_id and flags[pid] == NONE],
        )
        conn.executemany(
            "UPDATE photos SET flag = ? WHERE id = ?",
            [(KEEP, pid) for pid in result.kept] + [(SET_ASIDE, pid) for pid in result.set_aside],
        )
        return result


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
