"""Shared by the browser tests: waiting for the page, made-up pictures and library rows, what
the fakes and the server answer, the files of a folder, and the Holding area's screen."""

from __future__ import annotations

import functools
import hashlib
import os
import re
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import Locator, Page, Request, expect

from culler.server.jobs import JobRunner, JobStatus
from tests.browser import hold_world  # a module: hold_world uses `picture` from here
from tests.fixtures.images import encode_jpeg, scene

Json = dict[str, Any]


def round_trip(page: Page) -> None:
    """Whatever the page has sent by now has been seen by the test, answered or not."""
    page.evaluate("""async () => {
      try { await (await fetch("/api/preferences")).text(); } catch { /* refused */ }
    }""")


def until(page: Page, true: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not true():
        assert time.monotonic() < deadline, "it never happened"
        round_trip(page)


def only_failed_requests(problems: list[str]) -> None:
    """The browser's own lines about requests that failed, and nothing else."""
    assert problems
    assert [p for p in problems if not p.startswith("console: Failed to load resource")] == []
    problems.clear()


@functools.cache
def picture(seed: int, width: int = 300, height: int = 200) -> bytes:
    """A made-up JPEG, the same for the same seed."""
    return encode_jpeg(scene(seed, width, height))


def a_library(library_id: int, name: str, **changes: object) -> dict[str, Any]:
    """A row of GET /api/libraries."""
    return {
        "id": library_id,
        "root": f"/Users/ana/Pictures/{name}",
        "name": name,
        "reachable": True,
        "photos": 1240,
        "keep": 0,
        "set_aside": 0,
        "set_aside_bytes": 0,
        "held": 0,
        "bursts": 0,
        "lookalikes": 0,
        "copy_sets": 0,
        "waiting": 0,
        "sorted": True,
        "unopened": 0,
        "heic": 0,
        "closed_folders": 0,
        "last_scan": 1.5,
        **changes,
    }


def shape_of(value: Any) -> Any:
    """The keys at every level: a dict's keys with theirs, a list's items' together."""
    if isinstance(value, dict):
        return {key: shape_of(item) for key, item in value.items()}
    if isinstance(value, list):
        shapes = [shape_of(item) for item in value]
        return [shapes[0]] if shapes and all(one == shapes[0] for one in shapes) else shapes
    return None


def snapshot(folder: Path, leave_out: Path | None = None) -> dict[str, tuple[int, int, str]]:
    """Every file under `folder`, but those under `leave_out`: its size, when it was last
    changed, and a hash of what is in it."""
    found = {}
    for top, folders, names in os.walk(folder):
        folders[:] = [name for name in folders if Path(top, name) != leave_out]
        for name in names:
            path = Path(top, name)
            info = path.stat()
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            found[path.relative_to(folder).as_posix()] = (info.st_size, info.st_mtime_ns, digest)
    return found


def ended_job(jobs: JobRunner) -> JobStatus:
    """The job of `jobs`, once it has ended."""
    deadline = time.monotonic() + 60
    while True:
        status = jobs.current()
        if status and status.state not in ("running", "stopping"):
            return status
        assert time.monotonic() < deadline, "gave up waiting for the job to end"
        time.sleep(0.005)


# --- The Holding area, with HoldWorld ------------------------------------------------------

WEDDING: Final = 2
# When the batches were made, in the computer's own time; the page's clock says 18 Dec 2024.
NEWEST: Final = datetime(2024, 12, 18, 15, 42).timestamp()
OLDER: Final = datetime(2024, 12, 17, 9, 10).timestamp()
LAST_YEAR: Final = datetime(2023, 11, 30, 20, 5).timestamp()


def held_photos(n: int, first: int, *, size: int) -> list[Json]:
    return [hold_world.held_photo(photo_id, size=size) for photo_id in range(first, first + n)]


def three_batches() -> list[Json]:
    """Sketch M's batches, the oldest first: the server gives them newest first."""
    return [
        hold_world.a_batch(10, LAST_YEAR, held_photos(1, 5000, size=26_000_000)),
        hold_world.a_batch(11, OLDER, held_photos(12, 1001, size=25_833_334)),
        hold_world.a_batch(12, NEWEST, held_photos(312, 1, size=13_150_000)),
    ]


def wedding_copy(batches: list[Json] | None = None, **changes: object) -> tuple[Json, list[Json]]:
    """The library "Wedding copy" with its batches: sketch M's three unless `batches`."""
    row = a_library(WEDDING, "Wedding copy", set_aside=48, set_aside_bytes=1_200_000_000)
    return {**row, **changes}, three_batches() if batches is None else batches


def open_holding(page: Page, *libraries: tuple[Json, list[Json]]) -> hold_world.HoldWorld:
    """The Holding area of a HoldWorld of `libraries` ("Wedding copy" if none), drawn."""
    world = hold_world.HoldWorld(page, *(libraries or (wedding_copy(),)))
    page.goto("/#/holding")
    holding_drawn(page)
    return world


def holding_drawn(page: Page) -> None:
    """The screen is drawn: its grid card, and its batch's page if it has one."""
    expect(page.locator("main .holding-grid")).to_have_count(1)
    expect(
        page.locator("main .holding-grid .page-count, main .holding-grid .nothing")
    ).to_have_count(1)


def requests_from_now(page: Page) -> Callable[[], list[str]]:
    """The GETs the page sends from now on, as path?query."""
    seen: list[str] = []

    def record(request: Request) -> None:
        if request.method == "GET" and "/api/" in request.url and "/thumb" not in request.url:
            url = urlparse(request.url)
            seen.append(f"{url.path}?{url.query}" if url.query else url.path)

    page.on("request", record)
    return lambda: list(seen)


def batch_pages(asked: list[str]) -> list[dict[str, str]]:
    """The batch pages asked for: the batch as `batch`, then the query."""
    found = []
    for one in asked:
        match = re.fullmatch(r"/api/batches/(\d+)/photos\?(.*)", one)
        if match:
            query = {k: v[0] for k, v in parse_qs(match[2]).items()}
            found.append({"batch": match[1], **query})
    return found


def card_titled(page: Page, title: str) -> Locator:
    heading = page.get_by_role("heading", name=title, exact=True)
    return page.locator("main .card").filter(has=heading)


def grid_title(page: Page) -> Locator:
    return page.locator("main .holding-grid h1")


def batch_rows(page: Page) -> Locator:
    return page.locator("main .batch-row")


def set_aside_card(page: Page) -> Locator:
    return card_titled(page, "Set aside, not moved")


def put_back_button(page: Page, n: int = 0) -> Locator:
    return batch_rows(page).nth(n).get_by_role("button", name="Put them back")


def toast_of(page: Page) -> Locator:
    return page.locator(".toast")


def focus_by_keyboard(page: Page, target: Locator) -> None:
    """The keyboard focus on `target`, as Tab leaves it (the ring shows)."""
    target.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(target).to_be_focused()


def reasons_in(dialog: Locator) -> list[tuple[str, str]]:
    """Sketch P's or the Move dialog's reasons: each one's words and its names."""
    return [
        (r.locator(".reason-why").inner_text(), r.locator(".reason-names").inner_text())
        for r in dialog.locator(".reason").all()
    ]
