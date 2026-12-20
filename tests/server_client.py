"""Shared helpers for the server tests: a context over a temp catalog, and a client for it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI
from starlette.testclient import TestClient

from culler.catalog.db import Catalog
from culler.server.app import create_app
from culler.server.context import ServerContext
from culler.server.guard import TOKEN_HEADER
from culler.server.jobs import JobRunner
from tests.fixtures import assert_in_temp

PORT = 4680
BASE_URL = f"http://127.0.0.1:{PORT}"
TOKEN = "test-token-for-this-launch"
RUN = "test-run"


def _no_real_trash(path: str) -> None:
    raise AssertionError(f"a test tried to use the real Trash: {path}")


def make_ctx(
    catalog: Catalog, trash: Callable[[str], None] = _no_real_trash, home: Path | None = None
) -> ServerContext:
    """A server context over a temp catalog. The Trash is never the real one, and the data
    folder (where the model goes) is a temp folder too."""
    assert_in_temp(catalog.path)
    home = catalog.path.parent / "home" if home is None else home
    assert_in_temp(home)
    return ServerContext(
        catalog=catalog, token=TOKEN, run=RUN, port=PORT, jobs=JobRunner(), trash=trash, home=home
    )


def client(ctx: ServerContext, app: FastAPI | None = None) -> TestClient:
    """A client that sends the right Host and token. Server errors come back as responses."""
    return TestClient(
        create_app(ctx) if app is None else app,
        base_url=BASE_URL,
        headers={TOKEN_HEADER: ctx.token},
        raise_server_exceptions=False,
    )
