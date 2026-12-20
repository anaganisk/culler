"""A Culler in this process, on a port of its own, whose Trash is whatever the test gives it
(`tests.test_safety_holding.FakeTrash`). The only Culler a browser test may send Empty to."""

from __future__ import annotations

import secrets
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn

from culler.analyze import runner
from culler.catalog.db import Catalog
from culler.server.app import create_app
from culler.server.context import ServerContext
from culler.server.jobs import JobRunner
from tests.fixtures import assert_in_temp
from tests.test_server_run import _free_port


@dataclass
class InProcess:
    address: str
    catalog: Catalog
    jobs: JobRunner


@contextmanager
def serve_in_process(
    root: Path, trash: Callable[[str], None], *, home: Path | None = None
) -> Iterator[InProcess]:
    """A Culler with its catalog in `root / "data"`, analysing in its own thread. Stopped at the
    end: the server, then the jobs, then the catalog."""
    assert_in_temp(root)
    (root / "data").mkdir(parents=True, exist_ok=True)
    catalog = Catalog(root / "data" / "catalog.sqlite")
    jobs = JobRunner()
    port = _free_port()
    ctx = ServerContext(catalog, secrets.token_urlsafe(32), port, jobs, trash=trash)
    if home is not None:
        assert_in_temp(home)
        ctx.home = home
    config = uvicorn.Config(
        create_app(ctx),
        host="127.0.0.1",
        port=port,
        lifespan="off",
        workers=1,
        timeout_graceful_shutdown=3,
        proxy_headers=False,
        server_header=False,
        access_log=False,
        log_level="warning",
    )
    server = uvicorn.Server(config)  # not on the main thread: it installs no signal handlers
    thread = threading.Thread(target=server.run, daemon=True)
    try:
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(runner, "default_workers", lambda: 0)  # analysis in this process
            thread.start()
            deadline = time.monotonic() + 10
            while not server.started:
                assert thread.is_alive(), "the in-process Culler never started"
                assert time.monotonic() < deadline, "the in-process Culler never started"
                time.sleep(0.01)
            yield InProcess(f"http://127.0.0.1:{port}", catalog, jobs)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        ctx.previews.close()
        jobs.shutdown()
        catalog.close()
    assert not thread.is_alive(), "the in-process Culler never stopped"
