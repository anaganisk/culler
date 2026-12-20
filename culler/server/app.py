"""The FastAPI app. `create_app` is the only way to make it, so the guard is always on."""

from __future__ import annotations

import logging
import sqlite3

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse, Response
from starlette.types import ASGIApp

from culler.catalog import preferences
from culler.server import ai, errors, routes_decide, routes_jobs, routes_read, routes_remove
from culler.server.context import ServerContext
from culler.server.guard import Guard
from culler.server.page import WEB, WebFiles, render_page

log = logging.getLogger(__name__)


class _GuardedApp(FastAPI):
    """FastAPI with the guard outside everything. `add_middleware` would put it inside the
    handler for unexpected errors, whose answers would then skip it."""

    def __init__(self, ctx: ServerContext) -> None:
        super().__init__(
            title="Culler",
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
            redirect_slashes=False,  # an address is right or it is a 404
            # FastAPI can export traces, metrics and logs if environment variables ask for
            # it. Culler sends nothing anywhere (docs/CONTRIBUTING.md §3).
            telemetry={
                "auto_configure": False,
                "tracing": False,
                "metrics": False,
                "logs": False,
                "operation_spans": False,
            },
        )
        self.state.ctx = ctx

    def build_middleware_stack(self) -> ASGIApp:
        ctx: ServerContext = self.state.ctx
        return Guard(super().build_middleware_stack(), port=ctx.port, token=ctx.token)


def create_app(ctx: ServerContext) -> FastAPI:
    app = _GuardedApp(ctx)
    errors.install(app)
    app.include_router(routes_jobs.router(ctx))
    app.include_router(ai.router(ctx))
    app.include_router(routes_read.router(ctx))
    app.include_router(routes_decide.router(ctx))
    app.include_router(routes_remove.router(ctx))

    web_files = WebFiles(WEB)

    @app.get("/", response_class=HTMLResponse)
    def page() -> str:
        try:
            theme = preferences.load(ctx.catalog).theme
        except sqlite3.Error:  # the page can still say what is wrong
            log.exception("can't read the preferences")
            theme = preferences.Preferences.theme
        return render_page(WEB, ctx.token, ctx.run, theme)

    @app.get("/app/{path:path}")
    def web_file(path: str) -> Response:
        found = web_files.find(path)
        if found is None:
            raise HTTPException(404)
        try:
            content = found.read_bytes()
        except FileNotFoundError as exc:  # gone since the start
            raise HTTPException(404) from exc
        headers = {"Cache-Control": "no-cache"}  # a new version of Culler has new files
        return Response(content, media_type=web_files.media_type(path), headers=headers)

    return app
