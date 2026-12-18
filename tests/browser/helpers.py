"""Waiting for the page, shared by the browser tests."""

from __future__ import annotations

import time
from collections.abc import Callable

from playwright.sync_api import Page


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
