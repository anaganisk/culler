"""Counting the routes at work in threads, so that quitting can wait for them."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator

import anyio.to_thread
import pytest
from fastapi import APIRouter, BackgroundTasks, Depends
from fastapi.responses import StreamingResponse

from culler.catalog.db import Catalog
from culler.server.app import create_app
from culler.server.work import Work
from tests.server_client import client, make_ctx


def test_every_kind_of_sync_code_is_counted(catalog: Catalog) -> None:
    work = Work()
    seen: dict[str, int] = {}

    def see(name: str) -> None:
        seen[name] = work.running

    def dependency() -> None:
        see("dependency")

    def with_cleanup() -> Iterator[None]:
        see("before")
        yield
        see("cleanup")

    ctx = make_ctx(catalog)
    app = create_app(ctx)
    router = APIRouter(prefix="/api", dependencies=[Depends(dependency)])

    @router.get("/route", dependencies=[Depends(with_cleanup)])
    def route(later: BackgroundTasks) -> None:
        see("route")
        later.add_task(see, "later")

    @router.get("/stream")
    def stream() -> StreamingResponse:
        def parts() -> Iterator[bytes]:
            see("stream")
            yield b"x"

        return StreamingResponse(parts())

    app.include_router(router)
    before = anyio.to_thread.run_sync
    with work.counting(), client(ctx, app) as c:
        assert c.get("/api/route").status_code == 200
        assert c.get("/api/stream").status_code == 200
    assert anyio.to_thread.run_sync is before
    names = ("dependency", "before", "route", "cleanup", "later", "stream")
    assert seen == dict.fromkeys(names, 1)
    assert work.running == 0


def _in_thread(call: Callable[[], object]) -> threading.Thread:
    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    return thread


def test_finish_waits_for_what_runs_and_refuses_the_rest() -> None:
    work = Work()
    entered, leave = threading.Event(), threading.Event()
    ended: list[str] = []
    ran: list[str] = []

    def slow() -> None:
        entered.set()
        leave.wait(30)
        ended.append("slow")

    _in_thread(lambda: work.run(slow))
    assert entered.wait(30)
    waits: list[str] = []

    def on_wait() -> None:
        waits.append("told")
        with pytest.raises(RuntimeError, match="quitting"):
            work.run(ran.append, "late")
        assert ended == []
        leave.set()

    work.finish(on_wait, after=0.05)
    assert ended == ["slow"]
    assert waits == ["told"]
    assert ran == []


def test_a_failing_call_is_not_counted_for_ever() -> None:
    work = Work()

    def fail() -> None:
        raise ValueError("x")

    with pytest.raises(ValueError, match="x"):
        work.run(fail)
    assert work.running == 0
    start = time.monotonic()
    work.finish(lambda: pytest.fail("nothing to wait for"))
    assert time.monotonic() - start < 1
