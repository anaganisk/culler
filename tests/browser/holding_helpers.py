"""The Holding area's screen in the browser tests: sketch M's library and batches, opening the
screen with a HoldWorld, and finding its cards, rows and buttons."""

from __future__ import annotations

import re
import time
from datetime import datetime
from typing import Any, Final
from urllib.parse import parse_qs

from playwright.sync_api import Locator, Page, expect

from tests.browser import hold_world
from tests.browser.helpers import a_library, card_titled

Json = dict[str, Any]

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


def batch_pages(asked: list[str]) -> list[dict[str, str]]:
    """The batch pages asked for: the batch as `batch`, then the query."""
    found = []
    for one in asked:
        match = re.fullmatch(r"/api/batches/(\d+)/photos\?(.*)", one)
        if match:
            query = {k: v[0] for k, v in parse_qs(match[2]).items()}
            found.append({"batch": match[1], **query})
    return found


def grid_title(page: Page) -> Locator:
    return page.locator("main .holding-grid h1")


def batch_rows(page: Page) -> Locator:
    return page.locator("main .batch-row")


def set_aside_card(page: Page) -> Locator:
    return card_titled(page, "Set aside, not moved")


def put_back_button(page: Page, n: int = 0) -> Locator:
    return batch_rows(page).nth(n).get_by_role("button", name="Put them back")


def reasons_in(dialog: Locator) -> list[tuple[str, str]]:
    """Sketch P's or the Move dialog's reasons: each one's words, then its names and the count
    of photos Culler no longer knows, a line each."""
    return [
        (
            r.locator(".reason-why").inner_text(),
            "\n".join(r.locator(".reason-names").all_inner_texts()),
        )
        for r in dialog.locator(".reason").all()
    ]


PICTURES_IN_VIEW: Final = """() => [...document.querySelectorAll("main img")]
  .filter((img) => img.getBoundingClientRect().top < innerHeight)
  .every((img) => img.complete && img.naturalWidth > 0)"""


def pictures_shown(page: Page) -> None:
    """Every picture of the screen that is in the window has come (a screenshot waits)."""
    deadline = time.monotonic() + 10
    while not page.evaluate(PICTURES_IN_VIEW):
        assert time.monotonic() < deadline, "the pictures never came"
        page.wait_for_timeout(50)
