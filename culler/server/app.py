"""The FastAPI app. `create_app` is the only way to make it, so the guard is always on."""

from __future__ import annotations

import html
from typing import Final

from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from starlette.types import ASGIApp

from culler.server import errors, routes_decide, routes_jobs, routes_read, routes_remove
from culler.server.context import ServerContext
from culler.server.guard import Guard

# A stand-in until the real screens (Phase 6a). The page holds the launch token.
_PAGE: Final = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="culler-token" content="{token}">
<title>Culler is running</title>
</head>
<body>
<h1>Culler is running</h1>
<p>The screens come next. Nothing is deleted until you say so.</p>
</body>
</html>
"""


class _GuardedApp(FastAPI):
    """FastAPI with the guard outside everything. `add_middleware` would put it inside the
    handler for unexpected errors, whose answers would then skip it."""

    def __init__(self, ctx: ServerContext) -> None:
        super().__init__(
            title="Culler",
            docs_url=None,
            redoc_url=None,
            openapi_url=None,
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
    app.include_router(routes_read.router(ctx))
    app.include_router(routes_decide.router(ctx))
    app.include_router(routes_remove.router(ctx))

    @app.get("/", response_class=HTMLResponse)
    def page() -> str:
        return _PAGE.format(token=html.escape(ctx.token))

    return app
