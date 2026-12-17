"""Update a library in the background, and watch or stop the running job."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from typing import Annotated, Final

from fastapi import APIRouter, HTTPException, Path

from culler.analyze.runner import AnalyzeReport, analyze_library
from culler.catalog.db import Catalog
from culler.group.stacks import GroupReport, group_library
from culler.scan.scanner import ScanReport, scan_library
from culler.server.context import ServerContext
from culler.server.errors import ApiError
from culler.server.jobs import JobControl, JobStatus

CANT_STOP: Final = "This can't be stopped partway. It will finish soon."

Id = Annotated[int, Path(ge=1, le=2**63 - 1)]  # what SQLite can hold


def _counts(report: ScanReport | AnalyzeReport | GroupReport) -> dict[str, object]:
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


def update_work(catalog: Catalog, library_id: int) -> Callable[[JobControl], dict[str, object]]:
    """Scan, analyse and group a library. A step that stopping left out is None in the
    result; what was saved before that stays saved, and the next update goes on from there.
    Removal plans go first, however the update ends."""

    def work(control: JobControl) -> dict[str, object]:
        result: dict[str, object] = {"scan": None, "analyse": None, "group": None}
        _drop_plans(catalog, library_id)
        control.step("scan")
        result["scan"] = _counts(scan_library(catalog, library_id))
        if control.stop.is_set():
            return result
        control.step("analyse")
        result["analyse"] = _counts(
            analyze_library(catalog, library_id, stop=control.stop, progress=control.progress)
        )
        if control.stop.is_set():
            return result
        control.step("group")
        result["group"] = _counts(group_library(catalog, library_id))
        return result

    return work


def router(ctx: ServerContext) -> APIRouter:
    api = APIRouter(prefix="/api")

    @api.post("/libraries/{library_id}/update", status_code=202)
    def update(library_id: Id) -> JobStatus:
        known = ctx.catalog.conn.execute("SELECT 1 FROM libraries WHERE id = ?", (library_id,))
        if known.fetchone() is None:
            raise HTTPException(404)
        work = update_work(ctx.catalog, library_id)
        return ctx.jobs.start("update", library_id, work, stoppable=True)

    @api.get("/job")
    def job() -> dict[str, JobStatus | None]:
        return {"job": ctx.jobs.current()}

    @api.post("/job/{job_id}/stop")
    def stop(job_id: Id) -> JobStatus:
        status = ctx.jobs.stop(job_id)
        if status is None:
            raise ApiError(409, "cant_stop", CANT_STOP)
        return status

    return api
