"""Shared by the browser tests: waiting for the page, made-up pictures and library rows."""

from __future__ import annotations

import functools
import time
from collections.abc import Callable
from typing import Any

from playwright.sync_api import Page

from tests.fixtures.images import encode_jpeg, scene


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
