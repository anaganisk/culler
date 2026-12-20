"""Shared by the browser tests: waiting for the page, made-up pictures and library rows, what
the fakes and the server answer, the files of a folder, cards, styles and what is announced.
The Holding area's own are in holding_helpers.py."""

from __future__ import annotations

import functools
import hashlib
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlparse

from playwright.sync_api import Locator, Page, Request, Route, expect

from culler.server import errors, guard
from culler.server.jobs import JobRunner, JobStatus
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
        time.sleep(0.05)


# --- Cards, styles and what is announced ---------------------------------------------------


def texts_of(card: Locator) -> list[str]:
    """The lines of `card`'s text, without the empty ones."""
    return [line for line in card.inner_text().split("\n") if line]


def css_of(locator: Locator, name: str) -> str:
    """The computed value of the style `name` (as in JavaScript, such as "overflowY")."""
    return str(locator.evaluate("(node, name) => getComputedStyle(node)[name]", name))


SAID: Final = """() => {
  window.said = [];
  new MutationObserver((changes) => {
    for (const { target, addedNodes } of changes) {
      if (target.matches?.(".live")) window.said.push(...[...addedNodes].map((n) => n.textContent));
    }
  }).observe(document.body, { childList: true, subtree: true });
}"""


def listen(page: Page) -> Callable[[], list[str]]:
    """Everything that is announced from now on."""
    page.evaluate(SAID)
    return lambda: list(page.evaluate("window.said"))


def shell_live_region(page: Page) -> Locator:
    """The shell's own live region (a dialog has its own)."""
    return page.locator("#app > .live")


def requests_from_now(page: Page) -> Callable[[], list[str]]:
    """The GETs the page sends from now on, as path?query."""
    seen: list[str] = []

    def record(request: Request) -> None:
        if request.method == "GET" and "/api/" in request.url and "/thumb" not in request.url:
            url = urlparse(request.url)
            seen.append(f"{url.path}?{url.query}" if url.query else url.path)

    page.on("request", record)
    return lambda: list(seen)


def card_titled(page: Page, title: str) -> Locator:
    heading = page.get_by_role("heading", name=title, exact=True)
    return page.locator("main .card").filter(has=heading)


def toast_of(page: Page) -> Locator:
    return page.locator(".toast")


def focus_by_keyboard(page: Page, target: Locator) -> None:
    """The keyboard focus on `target`, as Tab leaves it (the ring shows)."""
    target.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(target).to_be_focused()


RATE_INVALID: Final = {"error": {"code": "invalid", "message": errors.INVALID}}
RATE_NOT_FOUND: Final = {"error": {"code": "not_found", "message": "Culler can't find that."}}
OLD_PAGE: Final = {"error": {"code": "old_page", "message": guard.OLD_PAGE}}


def answer_rate(route: Route, find: Callable[[int], Json | None]) -> None:
    """POST /api/photos/rate as the server answers it (routes_decide.rate): 403 without the
    launch token, 422 for a body NewRating refuses, 404 with nothing changed if a photo isn't
    there (`find` gives None), else every photo gets the stars and 200 {changed}: how many
    photos had other stars before (marks.rate_photos counts only the rows it changes)."""
    if "x-culler-token" not in route.request.headers:
        route.fulfill(status=403, json=OLD_PAGE)
        return
    body: Json = route.request.post_data_json or {}
    ids: Any = body.get("photo_ids")
    good = (
        set(body) == {"photo_ids", "rating"}
        and type(body["rating"]) is int
        and 0 <= body["rating"] <= 5
        and isinstance(ids, list)
        and 1 <= len(ids) <= 1_000
        and all(type(one) is int and 1 <= one <= 2**63 - 1 for one in ids)
    )
    if not good:
        route.fulfill(status=422, json=RATE_INVALID)
        return
    photos = [find(photo_id) for photo_id in dict.fromkeys(ids)]  # each photo once
    if any(photo is None for photo in photos):
        route.fulfill(status=404, json=RATE_NOT_FOUND)
        return
    changed = 0
    for photo in photos:
        assert photo is not None
        changed += photo["rating"] != body["rating"]
        photo["rating"] = body["rating"]
    route.fulfill(json={"changed": changed})
