"""Removing: plan, confirm, Put them back and Empty (docs/SAFETY.md).

Thin calls to `culler/safety/`, which makes every check. Which library a plan or batch belongs
to comes from the catalog, never from the request. Jobs read the photos' names before they
start: emptying forgets files, and nothing may fail once photos have moved.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Annotated, Final

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from culler.catalog import browse
from culler.catalog.db import Catalog
from culler.paths import check_reachable
from culler.safety.checks import Blocked
from culler.safety.holding import empty_batch, put_back
from culler.safety.move import confirm_and_move, recover_interrupted
from culler.safety.plan import PLAN_TTL_S, PlanError, make_plan
from culler.server.context import ServerContext
from culler.server.errors import ApiError
from culler.server.jobs import REMOVAL_FAILED, JobControl, JobStatus
from culler.server.routes_decide import PhotoId
from culler.server.routes_read import Id, Json

TYPE_EMPTY: Final = 'Type "empty" to confirm.'  # as `empty_batch` says it
PLAN_GONE: Final = "This plan is out of date. Make a new one."
PLAN_USED: Final = "This plan was already used."  # as `confirm_and_move` says it
NOTHING_TO_MOVE: Final = "There's nothing to move."
BATCH_CHANGED: Final = "This batch changed. Look at it again."


class SomePhotos(BaseModel):
    """`photo_ids` has no default: leaving it out must not mean every photo, as null does."""

    model_config = ConfigDict(extra="forbid")

    photo_ids: Annotated[list[PhotoId], Field(max_length=100_000)] | None


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    typed_count: StrictInt


class EmptyConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    typed: StrictStr
    photo_count: StrictInt  # how many photos the user saw in the batch...
    contents: StrictStr  # ...and which, as the Holding area or the batch's photos gave it
    permanent: StrictBool = False


def _names(conn: sqlite3.Connection, photo_ids: Iterable[int]) -> dict[int, str]:
    """What each photo is called. One whose files are all gone goes by the files it had; a
    photo Culler doesn't know has no name."""
    ids = list(photo_ids)
    names = {pid: browse.main_name(files) for pid, files in browse.photo_files(conn, ids).items()}
    had: dict[int, list[browse.PhotoFile]] = {}
    for r in conn.execute(
        "SELECT photo_id, id, rel_path, role, size FROM files "
        "WHERE photo_id IN (SELECT value FROM json_each(?))",
        (json.dumps([pid for pid in ids if pid not in names]),),
    ):
        file = browse.PhotoFile(int(r[1]), str(r[2]), str(r[3]), int(r[4]))
        had.setdefault(int(r[0]), []).append(file)
    return names | {pid: browse.main_name(files) for pid, files in had.items()}


def _why(blocked: Iterable[Blocked], names: Mapping[int, str]) -> list[Json]:
    return [
        {"photo_id": b.photo_id, "name": names.get(b.photo_id), "reason": b.reason} for b in blocked
    ]


def _plan_photos(conn: sqlite3.Connection, plan_id: str) -> list[int]:
    rows = conn.execute("SELECT photo_id FROM removal_plan_photos WHERE plan_id = ?", (plan_id,))
    return [int(r[0]) for r in rows]


def _batch_photos(conn: sqlite3.Connection, batch_id: int) -> list[int]:
    """Every photo the batch holds, held or was about to hold."""
    rows = conn.execute(
        "SELECT photo_id FROM batch_files WHERE batch_id = ? "
        "UNION SELECT id FROM photos WHERE held_batch_id = ?",
        (batch_id, batch_id),
    )
    return [int(r[0]) for r in rows]


def _as_shown(conn: sqlite3.Connection, batch_id: int, body: EmptyConfirmation) -> bool:
    """Whether the batch holds exactly the photos the user saw."""
    held = browse.held_photos(conn, [batch_id])[batch_id]
    contents = browse.contents_of(batch_id, held)
    return (len(held), contents) == (body.photo_count, body.contents)


def _settle_as_shown(
    catalog: Catalog, library_id: int, batch_id: int, body: EmptyConfirmation
) -> None:
    """Finish a move that was cut short, and refuse if the batch isn't what the user saw then.
    `empty_batch` recovers too, but would go on to delete a photo that this adds."""
    conn = catalog.conn
    recover_interrupted(catalog, library_id)
    if not _as_shown(conn, batch_id, body):
        raise PlanError(BATCH_CHANGED)
    # A photo that still waits might be settled a moment later, by `empty_batch`.
    waiting = conn.execute(
        "SELECT 1 FROM batch_files WHERE batch_id = ? AND moved = 0 LIMIT 1", (batch_id,)
    )
    if waiting.fetchone() is not None:
        raise PlanError(REMOVAL_FAILED)


def router(ctx: ServerContext) -> APIRouter:
    api = APIRouter(prefix="/api")
    catalog = ctx.catalog

    def needs_drive(library_id: int) -> None:
        """Refuses (409) if the library's drive isn't connected, before anything starts. The
        checks on each photo would only say that its files are missing or behind a link."""
        row = catalog.conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,))
        check_reachable(Path(str(row.fetchone()[0])))

    def library_of_plan(plan_id: str) -> int:
        """The plan's library. Refuses a plan that can't be confirmed (any more): an update
        drops the plans made before it."""
        row = catalog.conn.execute(
            "SELECT library_id, used_at, photo_count FROM removal_plans WHERE id = ?", (plan_id,)
        ).fetchone()
        if row is None:
            raise ApiError(404, "plan_gone", PLAN_GONE)
        if row[1] is not None:
            raise PlanError(PLAN_USED)
        if row[2] == 0:  # `confirm_and_move` would still finish an interrupted move
            raise PlanError(NOTHING_TO_MOVE)
        return int(row[0])

    def library_of_batch(batch_id: int) -> int:
        row = catalog.conn.execute(
            "SELECT library_id FROM batches WHERE id = ?", (batch_id,)
        ).fetchone()
        if row is None:
            raise HTTPException(404)
        return int(row[0])

    @api.post("/libraries/{library_id}/plan")
    def plan(library_id: Id, body: SomePhotos) -> Json:
        try:
            browse.check_library(catalog.conn, library_id)
        except browse.NotFound as exc:
            raise HTTPException(404) from exc
        needs_drive(library_id)
        with ctx.jobs.planning():
            made = make_plan(catalog, library_id, body.photo_ids)
            names = _names(catalog.conn, [b.photo_id for b in made.blocked])
        return {
            "id": made.id,
            "photo_count": made.photo_count,
            "file_count": sum(len(p.files) for p in made.photos),
            "total_bytes": made.total_bytes,
            "expires_at": made.created_at + PLAN_TTL_S,
            "photos": [
                {
                    "photo_id": p.photo_id,
                    "name": browse.main_name(p.files),
                    "files": [{"rel_path": f.rel_path, "size": f.size} for f in p.files],
                }
                for p in made.photos
            ],
            "blocked": _why(made.blocked, names),
        }

    @api.post("/plans/{plan_id}/confirm", status_code=202)
    def confirm(plan_id: str, body: Confirmation) -> JobStatus:
        def work(control: JobControl) -> Json:
            names = _names(catalog.conn, _plan_photos(catalog.conn, plan_id))
            done = confirm_and_move(catalog, plan_id, body.typed_count)
            return {
                "batch_id": done.batch_id,
                "moved": done.moved,
                "skipped": _why(done.skipped, names),
            }

        def check() -> object:
            return library_of_plan(plan_id)  # again: a job may have run since the first look

        library_id = library_of_plan(plan_id)
        needs_drive(library_id)
        return ctx.jobs.start("move", library_id, work, stoppable=False, check=check)

    @api.post("/batches/{batch_id}/put-back", status_code=202)
    def put_them_back(batch_id: Id, body: SomePhotos) -> JobStatus:
        ids = body.photo_ids

        def work(control: JobControl) -> Json:
            if ids == []:  # no photos: `put_back` would still finish an interrupted move
                return {"restored": [], "not_restored": []}
            conn = catalog.conn
            names = _names(conn, _batch_photos(conn, batch_id) if ids is None else ids)
            done = put_back(catalog, batch_id, ids)
            return {"restored": done.restored, "not_restored": _why(done.not_restored, names)}

        library_id = library_of_batch(batch_id)
        needs_drive(library_id)
        return ctx.jobs.start("put_back", library_id, work, stoppable=False)

    @api.post("/batches/{batch_id}/empty", status_code=202)
    def empty(batch_id: Id, body: EmptyConfirmation) -> JobStatus:
        def work(control: JobControl) -> Json:
            names = _names(catalog.conn, _batch_photos(catalog.conn, batch_id))
            _settle_as_shown(catalog, library_id, batch_id, body)
            done = empty_batch(
                catalog, batch_id, body.typed, permanent=body.permanent, trash=ctx.trash
            )
            return {"emptied": done.emptied, "refused": _why(done.refused, names)}

        def check() -> None:
            if not _as_shown(catalog.conn, batch_id, body):
                raise ApiError(409, "batch_changed", BATCH_CHANGED)

        library_id = library_of_batch(batch_id)
        if body.typed != "empty":  # `empty_batch` checks it again
            raise PlanError(TYPE_EMPTY)
        needs_drive(library_id)
        return ctx.jobs.start("empty", library_id, work, stoppable=False, check=check)

    return api
