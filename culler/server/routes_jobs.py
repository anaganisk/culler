"""Update a library in the background, finish moves that were cut short, and watch or stop the
running job."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Final

from fastapi import APIRouter, HTTPException

from culler.ai.embedder import EMBEDDER_VERSION
from culler.analyze.embed import EmbedReport, current_model, embed_library
from culler.analyze.runner import AnalyzeReport, analyze_library
from culler.catalog import names
from culler.catalog.db import Catalog
from culler.group.stacks import GroupReport, group_library
from culler.paths import check_reachable
from culler.safety.move import recover_interrupted
from culler.scan.scanner import ScanReport, scan_library
from culler.server.context import ServerContext
from culler.server.errors import ApiError
from culler.server.jobs import RECOVER, JobControl, JobStatus
from culler.server.routes_read import Id

log = logging.getLogger(__name__)

COMPARE: Final = "compare"  # the step of an update that compares possible copies whole
EMBED: Final = "embed"  # the step of an update that looks for lookalikes (one vector per photo)
CANT_STOP: Final = "This can't be stopped partway. It will finish soon."


def _counts(report: ScanReport | AnalyzeReport | EmbedReport | GroupReport) -> dict[str, object]:
    """The report with how many, not which: its lists can name thousands of files."""
    return {k: len(v) if isinstance(v, list) else v for k, v in asdict(report).items()}


def _drop_plans(catalog: Catalog, library_id: int) -> None:
    """Forget this library's unused removal plans. Confirming one moves whatever files the
    catalog has for its photos by then, and the scan may add or change files that the user
    was never shown."""
    with catalog.write() as conn:
        conn.execute(
            "DELETE FROM removal_plans WHERE library_id = ? AND used_at IS NULL", (library_id,)
        )


def _interrupted(catalog: Catalog) -> list[int]:
    """The libraries with a batch whose move, or way back, was cut short, or with photos that
    are back but not paired yet."""
    conn = catalog.conn
    moving = {
        int(r[0]) for r in conn.execute("SELECT library_id FROM batches WHERE state = 'moving'")
    }
    libraries = [int(r[0]) for r in conn.execute("SELECT id FROM libraries ORDER BY id")]
    return [i for i in libraries if i in moving or names.unpaired(conn, i)]


def recover_work(
    catalog: Catalog, library_ids: list[int]
) -> Callable[[JobControl], dict[str, object]]:
    """Finish or undo what was cut short in these libraries. A library that can't be reached
    waits, and its notice says so."""

    def work(control: JobControl) -> dict[str, object]:
        unsettled: list[int] = []
        failed: Exception | None = None
        for library_id in library_ids:
            try:
                unsettled += recover_interrupted(catalog, library_id)
            except Exception as exc:  # the other libraries still get their turn
                log.error("Recovering library %s failed", library_id, exc_info=exc)
                failed = exc
        if failed is not None:
            raise failed
        return {"unsettled": unsettled}

    return work


def start_recovery(ctx: ServerContext) -> None:
    """Called once when Culler starts: a job in the background, if a move was cut short. Until
    it is finished or undone, its photos can be missing from every list. Never raises, because
    Culler must start whatever state a library is in."""
    try:
        library_ids = _interrupted(ctx.catalog)
        if library_ids:
            ctx.jobs.start("recover", None, recover_work(ctx.catalog, library_ids), stoppable=False)
    except Exception as exc:
        log.error("Can't finish the moves that were cut short", exc_info=exc)


def update_work(
    catalog: Catalog, library_id: int, *, home: Path | None = None
) -> Callable[[JobControl], dict[str, object]]:
    """Scan, analyse (which ends in comparing possible copies whole), embed and group a library.
    A step that stopping left out is None in the result; what was saved before that stays
    saved, and the next update goes on from there. Embedding never fails an update: if it
    can't run, or goes wrong, the result says why and grouping still runs. `home` is Culler's
    data folder, where the model is (the default one if None).
    Removal plans go first, however the update ends. Then moves that were cut short are
    finished or undone, or the scan would miss those photos. Fails with LibraryUnreachable
    if the library's drive isn't there, or goes away meanwhile."""

    def work(control: JobControl) -> dict[str, object]:
        result: dict[str, object] = {"scan": None, "analyse": None, "embed": None, "group": None}
        _drop_plans(catalog, library_id)
        if library_id in _interrupted(catalog):
            control.step(RECOVER)
            recover_interrupted(catalog, library_id)
            if control.stop.is_set():
                return result
        row = catalog.conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,))
        check_reachable(Path(str(row.fetchone()[0])))
        control.step("scan")
        result["scan"] = _counts(scan_library(catalog, library_id))
        if control.stop.is_set():
            return result
        control.step("analyse")

        def comparing(done: int, total: int) -> None:
            if done == 0:
                control.step(COMPARE)
            control.progress(done, total)

        result["analyse"] = _counts(
            analyze_library(
                catalog,
                library_id,
                stop=control.stop,
                progress=control.progress,
                comparing=comparing,
            )
        )
        if control.stop.is_set():
            return result
        result["embed"] = _embed(catalog, library_id, home, control)
        if control.stop.is_set():
            return result
        control.step("group")
        tag = current_model(home)  # vectors count only while their model is ready
        vectors_from = None if tag is None else (tag, EMBEDDER_VERSION)
        result["group"] = _counts(group_library(catalog, library_id, vectors_from=vectors_from))
        return result

    return work


def _embed(
    catalog: Catalog, library_id: int, home: Path | None, control: JobControl
) -> dict[str, object]:
    """The embed step's counts. Its step shows only once there is something to embed, so a
    skipped step never does. Never raises."""

    def embedding(done: int, total: int) -> None:
        if done == 0:
            control.step(EMBED)
        control.progress(done, total)

    try:
        report = embed_library(
            catalog, library_id, home=home, stop=control.stop, progress=embedding
        )
    except Exception as exc:
        log.error("Looking for lookalikes failed in library %s", library_id, exc_info=exc)
        report = EmbedReport(skipped="failed")
    return _counts(report)


def router(ctx: ServerContext) -> APIRouter:
    api = APIRouter(prefix="/api")

    @api.post("/libraries/{library_id}/update", status_code=202)
    def update(library_id: Id) -> JobStatus:
        known = ctx.catalog.conn.execute("SELECT 1 FROM libraries WHERE id = ?", (library_id,))
        if known.fetchone() is None:
            raise HTTPException(404)
        work = update_work(ctx.catalog, library_id, home=ctx.home)
        return ctx.jobs.start("update", library_id, work, stoppable=True)

    @api.get("/job")
    def job() -> dict[str, str | JobStatus | None]:
        return {"run": ctx.run, "job": ctx.jobs.current()}

    @api.post("/job/{job_id}/stop")
    def stop(job_id: Id) -> JobStatus:
        status = ctx.jobs.stop(job_id)
        if status is None:
            raise ApiError(409, "cant_stop", CANT_STOP)
        return status

    return api
