"""The Holding area screen (H1 to H5, H12, H13, sketches M, Q and R): its batches, their photos,
the set-aside photos and moving them there, with a made-up server (hold_world.py). A real
library is in test_holding_real.py."""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Locator, Page, Request, Route, expect

from culler.paths import LibraryUnreachable
from culler.server import jobs
from tests.browser.helpers import a_library, only_failed_requests, round_trip, until
from tests.browser.hold_world import HoldWorld, a_batch, a_job, a_plan, held_photo
from tests.browser.shots import shoot
from tests.browser.test_home import _card, _css_of, _listen, _texts
from tests.browser.test_shell import STICKS_OUT

pytestmark = pytest.mark.browser

Json = dict[str, Any]
WEDDING: Final = 2
PAGE: Final = 120
HTML: Final = "<img src=x onerror=\"console.error('run')\"><b>Anna & Ben</b>"
# When the batches were made, in the computer's own time; the page's clock says 18 Dec 2024.
NEWEST: Final = datetime(2024, 12, 18, 15, 42).timestamp()
OLDER: Final = datetime(2024, 12, 17, 9, 10).timestamp()
LAST_YEAR: Final = datetime(2023, 11, 30, 20, 5).timestamp()
TITLES: Final = ["Wed 18 Dec, 3:42pm", "Tue 17 Dec, 9:10am", "Thu 30 Nov 2023, 8:05pm"]
LINES: Final = ["312 photos · 4.1 GB", "12 photos · 310 MB", "1 photo · 26 MB"]
EMPTY_TITLE: Final = "The Holding area is empty"
EMPTY_TEXT: Final = (
    "Photos you set aside come here when you move them. Nothing is deleted until you say so."
)
BUSY: Final = "Culler is busy with something else. Wait for it to finish."
MOVE: Final = "Move them to the Holding area"
EXPLAINER: Final = (
    "Photos you move wait in a folder named .culler-holding inside the library. Put them back "
    "returns them to exactly where they were. Send to Trash moves them to your computer's "
    "Trash. Nothing is deleted until you say so."
)


def _held(n: int, first: int, *, size: int) -> list[Json]:
    return [held_photo(photo_id, size=size) for photo_id in range(first, first + n)]


def _three() -> list[Json]:
    """Sketch M's batches, the oldest first: the server gives them newest first."""
    return [
        a_batch(10, LAST_YEAR, _held(1, 5000, size=26_000_000)),
        a_batch(11, OLDER, _held(12, 1001, size=25_833_334)),
        a_batch(12, NEWEST, _held(312, 1, size=13_150_000)),
    ]


def _wedding(batches: list[Json] | None = None, **changes: object) -> tuple[Json, list[Json]]:
    row = a_library(WEDDING, "Wedding copy", set_aside=48, set_aside_bytes=1_200_000_000)
    return {**row, **changes}, _three() if batches is None else batches


def _open(page: Page, *libraries: tuple[Json, list[Json]]) -> HoldWorld:
    world = HoldWorld(page, *(libraries or (_wedding(),)))
    page.goto("/#/holding")
    _settled(page)
    return world


def _settled(page: Page) -> None:
    """The screen is drawn: its grid card, and its batch's page if it has one."""
    expect(page.locator("main .holding-grid")).to_have_count(1)
    expect(
        page.locator("main .holding-grid .page-count, main .holding-grid .nothing")
    ).to_have_count(1)


def _asked(page: Page) -> Callable[[], list[str]]:
    """The GETs the page sends from now on, as path?query."""
    seen: list[str] = []

    def record(request: Request) -> None:
        if request.method == "GET" and "/api/" in request.url and "/thumb" not in request.url:
            url = urlparse(request.url)
            seen.append(f"{url.path}?{url.query}" if url.query else url.path)

    page.on("request", record)
    return lambda: list(seen)


def _pages(asked: list[str]) -> list[dict[str, str]]:
    """The batch pages asked for: the batch as `batch`, then the query."""
    found = []
    for one in asked:
        match = re.fullmatch(r"/api/batches/(\d+)/photos\?(.*)", one)
        if match:
            query = {k: v[0] for k, v in parse_qs(match[2]).items()}
            found.append({"batch": match[1], **query})
    return found


def _tiles(page: Page) -> Locator:
    return page.locator("main .photo-tile")


def _ids(page: Page) -> list[int]:
    return [int(str(tile.get_attribute("id")).removeprefix("tile-")) for tile in _tiles(page).all()]


def _count_line(page: Page) -> Locator:
    return page.locator("main .page-count")


def _grid_title(page: Page) -> Locator:
    return page.locator("main .holding-grid h1")


def _rows(page: Page) -> Locator:
    return page.locator("main .batch-row")


def _row_button(page: Page, n: int) -> Locator:
    return _rows(page).nth(n).locator(".batch-title")


def _set_aside(page: Page) -> Locator:
    return _card(page, "Set aside, not moved")


def _move(page: Page) -> Locator:
    return _set_aside(page).get_by_role("button", name=re.compile("Move them|Checking"))


def _toast(page: Page) -> Locator:
    return page.locator(".toast")


def _pill(page: Page) -> Locator:
    return page.locator("nav [aria-current=page]")


def _bar_is_one_row(page: Page) -> bool:
    """The logo, the nav and the theme button share one line (there are no hints here)."""
    return bool(
        page.evaluate("""() => {
          const mids = [".logo", "nav", ".top-bar-end .btn"].map((s) => {
            const b = document.querySelector(s).getBoundingClientRect();
            return b.top + b.height / 2;
          });
          return Math.max(...mids) - Math.min(...mids) < 4;
        }""")
    )


def _focus(page: Page, target: Locator) -> None:
    """The keyboard focus on `target`, as Tab leaves it (the ring shows)."""
    target.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(target).to_be_focused()


def _notice(kind: str, batch_id: int, photo_ids: list[int], message: str) -> Json:
    """A notice as GET /notices has it (culler/safety/notices.Notice)."""
    return {"kind": kind, "batch_id": batch_id, "photo_ids": photo_ids, "message": message}


# --- Layout ------------------------------------------------------------------------------

BOXES: Final = """() => [...document.querySelectorAll("main > section")].map((card) => {
  const { left, top, right, bottom } = card.getBoundingClientRect();
  const name = card.querySelector("h1, h2").textContent;
  return [name, ...[left, top, right, bottom].map(Math.round)];
})"""
NAMES: Final = [
    f"Batch of {TITLES[0]}",
    "Set aside, not moved",
    "In the Holding area",
    "How the Holding area works",
]
FITS: Final = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
NO_SCROLL: Final = "document.documentElement.scrollHeight <= document.documentElement.clientHeight"


def _boxes(page: Page, names: list[str] = NAMES) -> list[tuple[int, int, int, int]]:
    boxes = page.evaluate(BOXES)
    assert [name for name, *_ in boxes] == names
    return [tuple(box) for _, *box in boxes]


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= 1


def _scrolls_inside(locator: Locator) -> bool:
    return bool(locator.evaluate("(list) => list.scrollHeight > list.clientHeight"))


def _overflow(locator: Locator) -> str:
    return _css_of(locator, "overflowY")


def test_the_holding_layout(page: Page) -> None:
    """Sketch M: the grid 7 columns wide beside the set-aside card and the batch list, the
    explainer across the bottom. At 1440 by 900 with three batches the page doesn't scroll: the
    tiles and the batch list scroll inside their cards."""
    world = _open(page)
    grid, aside, batches, explainer = _boxes(page)
    column = (1396 - 11 * 14) / 12
    assert grid[0] == 22 and _near(grid[2] - grid[0], 7 * column + 6 * 14)
    assert _near(aside[0], grid[2] + 14) and aside[2] == 1418
    assert (batches[0], batches[2]) == (aside[0], aside[2])
    assert _near(grid[1], aside[1]) and _near(batches[1], aside[3] + 14)
    assert _near(grid[3], batches[3])
    assert (explainer[0], explainer[2]) == (22, 1418) and _near(explainer[1], grid[3] + 14)
    assert page.evaluate(NO_SCROLL)
    assert _scrolls_inside(page.locator("main .photo-tiles"))
    assert _overflow(page.locator("main .batch-list")) == "auto"
    assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []
    assert _bar_is_one_row(page)
    expect(page.locator(".hints")).to_be_hidden()  # no keys here (question 10)

    # Many batches: the list scrolls inside its card, and the page still doesn't.
    many = [a_batch(100 + n, NEWEST - 3600 * n, _held(2, 9000 + 2 * n, size=1)) for n in range(30)]
    world.batches[WEDDING] = many
    page.reload()
    _settled(page)
    assert page.evaluate(NO_SCROLL)
    assert _scrolls_inside(page.locator("main .batch-list"))

    world.batches[WEDDING] = _three()
    page.reload()
    _settled(page)
    page.set_viewport_size({"width": 1024, "height": 768})
    grid, aside, batches, explainer = _boxes(page)
    assert (grid[0], grid[2]) == (22, 1002) and (explainer[0], explainer[2]) == (22, 1002)
    half = (1002 - 22 - 14) / 2
    assert aside[0] == 22 and _near(aside[2] - aside[0], half)
    assert _near(batches[0], aside[2] + 14) and batches[2] == 1002
    assert grid[3] < aside[1] and _near(aside[1], batches[1])
    assert max(aside[3], batches[3]) < explainer[1]
    assert grid[3] - grid[1] <= 0.75 * 768 + 1
    assert _scrolls_inside(page.locator("main .photo-tiles"))
    assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []
    assert _bar_is_one_row(page)

    page.set_viewport_size({"width": 800, "height": 700})
    boxes = _boxes(page)
    for card in boxes:
        assert (card[0], card[2]) == (22, 778)
    assert [box[1] for box in boxes] == sorted(box[1] for box in boxes)
    assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []


def test_the_cards_are_sections_with_headings(page: Page) -> None:
    _open(page)
    expect(page.locator("main > section")).to_have_count(4)
    expect(page.locator("main h1")).to_have_text([f"Batch of {TITLES[0]}"])
    expect(page).to_have_title("Holding area · Culler")


# --- Batches -----------------------------------------------------------------------------


def test_batches_newest_first(page: Page) -> None:
    """H2: "{day}, {clock}" in the computer's time (the year only when not this year), and
    "{n} photos · {size}". The batch shown is pressed, with the bar at its left; another one
    shows its first page."""
    asked = _asked(page)
    _open(page)
    expect(_rows(page).locator(".batch-title-text")).to_have_text(TITLES)
    expect(_rows(page).locator(".batch-line")).to_have_text(LINES)
    expect(_row_button(page, 0)).to_have_attribute("aria-pressed", "true")
    expect(_row_button(page, 1)).to_have_attribute("aria-pressed", "false")
    bar = _row_button(page, 0).evaluate(
        "(b) => [getComputedStyle(b, '::before').backgroundColor,"
        " getComputedStyle(b, '::before').width]"
    )
    ink = page.evaluate("getComputedStyle(document.body).color")
    assert bar == [ink, "3px"]
    none = _row_button(page, 1).evaluate("(b) => getComputedStyle(b, '::before').backgroundColor")
    assert none == "rgba(0, 0, 0, 0)"
    expect(_row_button(page, 0)).to_have_accessible_name(f"{TITLES[0]}, {LINES[0]}")
    expect(_grid_title(page)).to_have_text(f"Batch of {TITLES[0]}")
    assert _pages(asked()) == [{"batch": "12", "limit": "120"}]

    _row_button(page, 1).click()
    expect(_grid_title(page)).to_have_text(f"Batch of {TITLES[1]}")
    expect(_tiles(page)).to_have_count(12)
    assert _ids(page) == list(range(1001, 1013))
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}12 of 12")
    expect(_row_button(page, 1)).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .batch-title[aria-pressed=true]")).to_have_count(1)
    assert _pages(asked())[-1] == {"batch": "11", "limit": "120"}
    expect(_row_button(page, 1)).to_be_focused()


def test_a_batch_page(page: Page) -> None:
    """H3: 120 tiles, the pictures at 55%, the names at full strength and not struck, named as
    shown with "in the Holding area"; nothing chosen at first; pages as on Every photo."""
    asked = _asked(page)
    _open(page)
    expect(_tiles(page)).to_have_count(PAGE)
    assert _ids(page) == list(range(1, PAGE + 1))
    tile = page.locator("#tile-1")
    expect(tile.locator(".pile-shot-name")).to_have_text("DSCF0001")
    expect(tile).to_have_attribute("aria-label", "DSCF0001, in the Holding area")
    assert _css_of(tile.locator(".pile-shot-frame"), "opacity") == "0.55"
    assert _css_of(tile.locator(".pile-shot-name"), "opacity") == "1"
    assert "line-through" not in _css_of(tile.locator(".pile-shot-name"), "textDecorationLine")
    expect(tile.locator(".shot-badge")).to_have_count(0)
    img = tile.locator("img")
    expect(img).to_have_attribute("src", "/api/photos/1/thumb")
    expect(img).to_have_attribute("loading", "lazy")
    expect(page.locator("main .photo-tile[aria-pressed=true]")).to_have_count(0)
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")
    expect(page.locator("main .grid-library")).to_have_text("Wedding copy")
    expect(_pill(page)).to_have_text("Holding area 325 photos")

    tile.click()
    expect(tile).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .photo-tile[aria-pressed=true]")).to_have_count(1)

    said = _listen(page)
    next_page = page.get_by_role("button", name="Next page")
    previous = page.get_by_role("button", name="Previous page")
    expect(previous).to_have_attribute("aria-disabled", "true")
    next_page.press("Enter")
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 312")
    assert _ids(page) == list(range(121, 241))
    next_page.press("Enter")
    expect(_count_line(page)).to_have_text("Photos 241\N{EN DASH}312 of 312")
    expect(_tiles(page)).to_have_count(72)
    expect(next_page).to_have_attribute("aria-disabled", "true")
    previous.press("Enter")
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 312")
    until(page, lambda: "Photos 121\N{EN DASH}240 of 312" in said())
    afters = [query.get("after") for query in _pages(asked())]
    assert afters == [None, "120", "240", "120"]


def test_contents_changed_between_pages(page: Page) -> None:
    """H4: a page whose `contents` isn't the batch row's: the batches and page 1 again."""
    asked = _asked(page)
    world = _open(page)
    batch = world.batches[WEDDING][2]
    batch["photos"] = [photo for photo in batch["photos"] if photo["id"] != 5]  # meanwhile
    before = len(asked())
    page.get_by_role("button", name="Next page").click()
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 311")
    after = asked()[before:]
    assert after[0] == f"/api/batches/12/photos?after=120&limit={PAGE}"
    assert f"/api/libraries/{WEDDING}/holding" in after
    assert _pages(after)[-1] == {"batch": "12", "limit": "120"}
    expect(_rows(page).nth(0).locator(".batch-line")).to_have_text("311 photos · 4.1 GB")
    assert _ids(page)[:5] == [1, 2, 3, 4, 6]


def test_a_batch_page_that_stays_gone(page: Page, problems: list[str]) -> None:
    """A batch's page that keeps answering 404 loads the batches again twice at most, then
    says what the server said, with Try again."""
    asked = _asked(page)
    HoldWorld(page, _wedding())
    page.route(
        re.compile(r"/api/batches/12/photos"),
        lambda route: route.fulfill(
            status=404, json={"error": {"code": "not_found", "message": "Culler can't find that."}}
        ),
    )
    page.goto("/#/holding")
    expect(page.locator("main")).to_contain_text("Culler can't find that.")
    page.wait_for_timeout(500)
    round_trip(page)
    assert asked().count(f"/api/libraries/{WEDDING}/holding") == 3
    only_failed_requests(problems)


# --- Moving: the set-aside card ----------------------------------------------------------


def test_the_set_aside_card(page: Page) -> None:
    """H5, H12 and sketch Q: what is set aside and not moved yet, and the Move button."""
    world = _open(page)
    card = _set_aside(page)
    assert _texts(card) == [
        "Set aside, not moved",
        "48 photos · 1.2 GB",
        MOVE,
        "Nothing is deleted until you say so.",
    ]
    move = _move(page)
    expect(move).to_have_class(re.compile(r"\bbtn-set-aside\b"))
    expect(move).not_to_have_attribute("aria-disabled", "true")
    inside = card.evaluate("(c) => c.clientWidth - parseFloat(getComputedStyle(c).paddingLeft) * 2")
    box = move.bounding_box()
    assert box is not None and _near(box["width"], inside)
    expect(card.get_by_label("Library")).to_have_count(0)  # one library

    world.libraries[0].update(set_aside=0, set_aside_bytes=0)
    page.reload()
    _settled(page)
    assert _texts(_set_aside(page)) == [
        "Set aside, not moved",
        "Nothing is set aside yet.",
        "Go through bursts",
        MOVE,
        "Nothing is deleted until you say so.",
    ]
    expect(_set_aside(page).get_by_role("link", name="Go through bursts")).to_have_attribute(
        "href", "#/bursts"
    )
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    _move(page).click(force=True)
    round_trip(page)
    assert world.posted("plan") == []

    # Any job: Move waits, and says why.
    world.libraries[0].update(set_aside=48, set_aside_bytes=1_200_000_000)
    world.job = a_job(5, "update", WEDDING)
    page.reload()
    _settled(page)
    expect(_set_aside(page)).to_contain_text(BUSY)
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    _move(page).click(force=True)
    round_trip(page)
    assert world.posted("plan") == []
    world.job = {**world.job, "state": "done"}
    expect(_set_aside(page)).not_to_contain_text(BUSY)
    expect(_move(page)).not_to_have_attribute("aria-disabled", "true")


def test_moving_from_the_screen(page: Page) -> None:
    """H5: Move asks for a plan of every set-aside photo of the library shown ("Checking … "
    while it is made), the dialog confirms it, and then the batches load again with the new
    one shown."""
    world = _open(page, _wedding(set_aside=312, set_aside_bytes=4_100_000_000))
    world.planned[WEDDING] = a_plan(312, first=2001)
    held: list[Route] = []
    page.route(re.compile(r"/api/libraries/\d+/plan$"), held.append)
    asked = _asked(page)
    _move(page).click()
    until(page, lambda: len(held) == 1)
    expect(_move(page)).to_have_text("Checking 312 photos\N{HORIZONTAL ELLIPSIS}")
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    held[0].fallback()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Move 312 photos to the Holding area?")
    expect(_move(page)).to_have_text(MOVE)
    assert world.posted("plan") == [{"photo_ids": None}]
    assert [path for path, _ in world.sent] == [f"/api/libraries/{WEDDING}/plan"]
    dialog.locator("input").fill("312")
    dialog.get_by_role("button", name="Move 312 photos").click()
    expect(dialog).to_have_count(0)
    expect(_toast(page)).to_have_text("Moved 312 photos to the Holding area")
    assert world.posted("confirm") == [{"typed_count": 312}]
    expect(_grid_title(page)).to_have_text("Batch of Wed 18 Dec, 3:43pm")
    expect(_rows(page)).to_have_count(4)
    expect(_row_button(page, 0)).to_have_attribute("aria-pressed", "true")
    assert f"/api/libraries/{WEDDING}/holding" in asked()
    assert _pages(asked())[-1] == {"batch": "13", "limit": "120"}
    assert _ids(page)[:3] == [2001, 2002, 2003]


def test_a_plan_refused(page: Page, problems: list[str]) -> None:
    """H5: a refused plan is a toast with the server's words; no dialog."""
    world = _open(page)
    world.libraries[0]["reachable"] = False
    _move(page).click()
    words = str(LibraryUnreachable(Path(world.libraries[0]["root"])))
    expect(_toast(page)).to_have_text(words)
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(_move(page)).to_have_text(MOVE)
    only_failed_requests(problems)  # the 409


# --- Put them back (H10) ------------------------------------------------------------------

TAKEN: Final = "A file with the same name is there now."


def _put_back(page: Page, n: int = 0) -> Locator:
    return _rows(page).nth(n).get_by_role("button", name="Put them back")


def _chosen_line(page: Page) -> Locator:
    return page.locator("main .holding-grid .chosen-line")


def _put_this_back(page: Page) -> Locator:
    return _chosen_line(page).get_by_role("button", name="Put this one back")


def _what_didnt_happen(page: Page) -> Locator:
    return page.locator("dialog[open]")


def _reasons(dialog: Locator) -> list[tuple[str, str]]:
    return [
        (r.locator(".reason-why").inner_text(), r.locator(".reason-names").inner_text())
        for r in dialog.locator(".reason").all()
    ]


def test_put_them_back(page: Page) -> None:
    """H10: one request for the whole batch, while it runs the button is off; then the toast,
    and the batches and the grid load again (the batch is gone, the next one is shown)."""
    world = _open(page)
    world.hold_jobs = True
    asked = _asked(page)
    button = _put_back(page)
    expect(button).to_have_class(re.compile(r"\bbtn\b"))
    expect(button).to_have_attribute("aria-describedby", "batch-12")
    button.dblclick()
    until(page, lambda: world.job is not None)
    round_trip(page)
    assert world.posted("put-back") == [{"photo_ids": None}]
    assert [path for path, _ in world.sent] == ["/api/batches/12/put-back"]
    expect(_put_back(page)).to_have_attribute("aria-disabled", "true")
    expect(_put_back(page, 1)).to_have_attribute("aria-disabled", "true")
    world.finish()
    expect(_toast(page)).to_have_text("Put back 312 photos")
    expect(_rows(page)).to_have_count(2)
    expect(_grid_title(page)).to_have_text(f"Batch of {TITLES[1]}")
    expect(_row_button(page, 0)).to_have_attribute("aria-pressed", "true")
    assert f"/api/libraries/{WEDDING}/holding" in asked()
    assert f"/api/libraries/{WEDDING}/notices" in asked()
    assert _pages(asked())[-1] == {"batch": "11", "limit": "120"}
    expect(_pill(page)).to_have_text("Holding area 13 photos")
    expect(_put_back(page)).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert world.posted("put-back") == [{"photo_ids": None}]


def test_put_this_one_back(page: Page) -> None:
    """H3 and H10: a chosen tile shows its name and Put this one back under the pager; that
    puts back that photo alone, and the toast names it."""
    world = _open(page, _wedding([a_batch(12, NEWEST, _held(312, 2001, size=1_000_000))]))
    expect(_chosen_line(page)).to_have_count(0)  # nothing chosen, nothing shown
    page.locator("#tile-2042").click()
    expect(_chosen_line(page)).to_have_text("DSCF2042Put this one back")
    expect(_chosen_line(page).locator(".chosen-name")).to_have_text("DSCF2042")
    pager = page.locator("main .holding-grid .pager").bounding_box()
    line = _chosen_line(page).bounding_box()
    assert pager is not None and line is not None and line["y"] >= pager["y"] + pager["height"]
    page.locator("#tile-2043").click()
    expect(_chosen_line(page).locator(".chosen-name")).to_have_text("DSCF2043")
    page.locator("#tile-2042").click()
    _put_this_back(page).click()
    expect(_toast(page)).to_have_text("Put back DSCF2042")
    assert world.posted("put-back") == [{"photo_ids": [2042]}]
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 311")
    expect(page.locator("#tile-2042")).to_have_count(0)
    expect(_chosen_line(page)).to_have_count(0)
    # On another page, the chosen line goes with the page.
    page.locator("#tile-2001").click()
    expect(_chosen_line(page)).to_have_count(1)
    page.get_by_role("button", name="Next page").click()
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 311")
    expect(_chosen_line(page)).to_have_count(0)


def test_photos_that_couldnt_go_back(page: Page) -> None:
    """H8 and H9: sketch P lists the photos still in the Holding area, grouped by why, with the
    toast for those put back; with none put back, no toast."""
    world = _open(page)
    world.stay = {3: TAKEN, 5: HTML, 7: TAKEN}
    _put_back(page).click()
    after = _what_didnt_happen(page)
    expect(after.locator("h2")).to_have_text("Put back 309 photos")
    expect(after.locator(".dialog-body > .stack > p").first).to_have_text(
        "3 photos are still in the Holding area:"
    )
    assert _reasons(after) == [
        (f"{TAKEN} (2)", "DSCF0003.JPG, DSCF0007.JPG"),
        (f"{HTML} (1)", "DSCF0005.JPG"),
    ]
    assert after.locator("img, b").count() == 0
    assert [b.inner_text() for b in after.locator(".dialog-actions button").all()] == ["Close"]
    expect(_toast(page)).to_have_text("Put back 309 photos")
    shoot(page, "put-back-stayed")
    after.get_by_role("button", name="Close").click()
    expect(page.locator("dialog")).to_have_count(0)
    expect(_rows(page).nth(0).locator(".batch-line")).to_have_text(
        re.compile("^3 photos \N{MIDDLE DOT} ")
    )

    # One photo that can't go back: no toast, only sketch P.
    page.locator("#tile-3").click()
    _put_this_back(page).click()
    after = _what_didnt_happen(page)
    expect(after.locator("h2")).to_have_text("Culler didn't put any photos back")
    expect(after.locator(".dialog-body > .stack > p").first).to_have_text(
        "1 photo is still in the Holding area:"
    )
    assert _reasons(after) == [(f"{TAKEN} (1)", "DSCF0003.JPG")]
    page.wait_for_timeout(300)
    expect(_toast(page)).to_have_count(0)
    assert world.posted("put-back")[-1] == {"photo_ids": [3]}


def test_put_back_while_busy(page: Page, problems: list[str]) -> None:
    """H12: while any job runs, Put them back and Put this one back are off and say why. A
    busy refusal shows the server's words."""
    world = _open(page)
    page.locator("#tile-2").click()
    world.job = a_job(5, "update", WEDDING)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the job, asked
    expect(_set_aside(page)).to_contain_text(BUSY)
    for button in (_put_back(page), _put_back(page, 1), _put_this_back(page)):
        expect(button).to_have_attribute("aria-disabled", "true")
        expect(button).to_have_class(re.compile(r"\boff\b"))
        button.click(force=True)
    round_trip(page)
    assert world.posted("put-back") == []
    world.job = {**world.job, "state": "done"}
    expect(_put_back(page)).not_to_have_attribute("aria-disabled", "true")
    expect(_set_aside(page)).not_to_contain_text(BUSY)

    # A job that started in another tab, not seen yet: the server says it is busy.
    world.job = a_job(6, "update", WEDDING)
    _put_back(page).click()
    expect(_toast(page)).to_have_text(jobs.BUSY)
    expect(_put_back(page)).to_have_attribute("aria-disabled", "true")  # the job, asked again
    expect(page.locator("dialog[open]")).to_have_count(0)
    only_failed_requests(problems)  # the 409


def test_a_put_back_that_failed(page: Page) -> None:
    """H7 without a dialog: a job that failed is a toast with its words, and the screen loads
    again what it shows."""
    world = _open(page)
    world.ending = {"state": "failed", "error": HTML}
    asked = _asked(page)
    _put_back(page).click()
    expect(_toast(page)).to_have_text(HTML)
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    expect(page.locator("dialog[open]")).to_have_count(0)
    world.ending = {"state": "failed", "error": None}
    _put_back(page).press("Enter")  # a second click here would be a double click's
    expect(_toast(page)).to_have_text("Culler couldn't put them back.")


def test_a_put_back_another_job_replaced(page: Page) -> None:
    """The put back ended unseen and another job runs now: no toast, the screen loads again."""
    world = _open(page)
    world.hold_jobs = True
    asked = _asked(page)
    _put_back(page).click()
    until(page, lambda: world.job is not None)
    assert world.job is not None
    world.job = a_job(world.job["id"] + 1, "update", WEDDING)
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    page.wait_for_timeout(300)
    expect(_toast(page)).to_have_count(0)
    expect(page.locator("dialog[open]")).to_have_count(0)


def test_a_put_back_without_an_answer(page: Page, problems: list[str]) -> None:
    """H7 without a dialog: the request never got an answer. The toast says so, the screen
    loads again what it shows, the button works again and nothing was put back."""
    world = _open(page)
    page.route(re.compile(r"/api/batches/\d+/put-back$"), lambda route: route.abort())
    asked = _asked(page)
    _put_back(page).click()
    expect(_toast(page)).to_have_text("Culler didn't answer. Try again.")
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    expect(_put_back(page)).not_to_have_attribute("aria-disabled", "true")
    assert len(world.batches[WEDDING][2]["photos"]) == 312
    only_failed_requests(problems)


def test_a_put_back_starting_turns_move_off(page: Page) -> None:
    """While a Put them back is sent and not answered yet, Move is off and says why (H12)."""
    world = _open(page)
    held: list[Route] = []
    page.route(re.compile(r"/api/batches/\d+/put-back$"), held.append)
    _put_back(page).click()
    until(page, lambda: len(held) == 1)
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    expect(_move(page)).to_have_class(re.compile(r"\boff\b"))
    expect(_set_aside(page)).to_contain_text(BUSY)
    page.unroute(re.compile(r"/api/batches/\d+/put-back$"), held.append)
    held[0].fallback()
    expect(_toast(page)).to_have_text("Put back 312 photos")
    expect(_move(page)).not_to_have_attribute("aria-disabled", "true")
    expect(_set_aside(page)).not_to_contain_text(BUSY)
    assert world.posted("put-back") == [{"photo_ids": None}]


def test_a_put_back_that_ends_while_another_job_runs(page: Page) -> None:
    """The put back ended unseen and another job runs: once it is through, its buttons stay
    off, as the running job says, even before the batches load again."""
    world = _open(page)
    world.hold_jobs = True
    _put_back(page).click()
    until(page, lambda: world.job is not None)
    # What loads again after it, and would draw the screen: the libraries, batches, notices.
    again = re.compile(r"/api/libraries(/\d+/(holding|notices))?$")
    held: list[Route] = []
    page.route(again, held.append)
    assert world.job is not None
    world.job = a_job(world.job["id"] + 1, "update", WEDDING)
    until(page, lambda: len(held) == 3)
    page.wait_for_timeout(300)
    for button in (_put_back(page), _put_back(page, 1)):
        expect(button).to_have_attribute("aria-disabled", "true")
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    page.unroute(again)
    for route in held:
        route.fallback()
    world.job = {**world.job, "state": "done"}
    expect(_put_back(page)).not_to_have_attribute("aria-disabled", "true")


def test_a_library_change_drops_the_chosen_photo(page: Page) -> None:
    """The chosen photo of one library never shows beside another library's batches."""
    first = (
        a_library(1, "2023", set_aside=3, set_aside_bytes=78_000_000),
        [a_batch(20, OLDER, _held(5, 7001, size=1_000_000))],
    )
    _open(page, first, _wedding())
    page.locator("#tile-7001").click()
    expect(_chosen_line(page)).to_have_count(1)
    held: list[Route] = []
    page.route(re.compile(r"/api/libraries/2/holding$"), held.append)
    _set_aside(page).get_by_label("Library", exact=True).select_option(label="Wedding copy")
    until(page, lambda: len(held) == 1)
    round_trip(page)
    expect(_chosen_line(page)).to_have_count(0)
    expect(page.locator("#tile-7001")).to_have_count(0)
    held[0].fallback()
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")
    expect(_chosen_line(page)).to_have_count(0)


# --- States ------------------------------------------------------------------------------


def test_the_holding_states(page: Page) -> None:
    """Sketch Q: no batch, and nothing set aside."""
    _open(page, _wedding([], set_aside=0, set_aside_bytes=0))
    grid = page.locator("main .holding-grid")
    assert _texts(grid) == [EMPTY_TITLE, EMPTY_TEXT]
    expect(page.locator("main .batch-list")).to_have_count(0)
    expect(_set_aside(page)).to_contain_text("Nothing is set aside yet.")
    expect(_pill(page)).to_have_text("Holding area 0 photos")
    _boxes(page, [EMPTY_TITLE, "Set aside, not moved", "How the Holding area works"])
    assert _texts(_card(page, "How the Holding area works")) == [
        "How the Holding area works",
        EXPLAINER,
    ]


def test_one_library_at_a_time(page: Page) -> None:
    """H1: the first library, or the one chosen; the select only with two."""
    first = (
        a_library(1, "2023", set_aside=3, set_aside_bytes=78_000_000),
        [a_batch(20, OLDER, _held(5, 7001, size=1_000_000))],
    )
    world = _open(page, first, _wedding([a_batch(12, NEWEST, _held(312, 1, size=1))]))
    expect(_pill(page)).to_have_text("Holding area 5 photos")
    expect(_set_aside(page)).to_contain_text("3 photos · 78 MB")
    select = _set_aside(page).get_by_label("Library", exact=True)
    expect(select.locator("option")).to_have_text(["2023", "Wedding copy"])
    expect(page.locator("main .grid-library")).to_have_text("2023")
    asked = _asked(page)
    select.select_option(label="Wedding copy")
    expect(_pill(page)).to_have_text("Holding area 312 photos")
    expect(page.locator("main .grid-library")).to_have_text("Wedding copy")
    expect(_set_aside(page)).to_contain_text("48 photos · 1.2 GB")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")
    expect(_rows(page)).to_have_count(1)
    assert f"/api/libraries/{WEDDING}/holding" in asked()
    assert f"/api/libraries/{WEDDING}/notices" in asked()
    world.planned[WEDDING] = a_plan(48)
    _move(page).click()
    expect(page.locator("dialog[open]")).to_be_visible()
    assert world.sent[-1][0] == f"/api/libraries/{WEDDING}/plan"


# --- Notices -----------------------------------------------------------------------------


NOTICES: Final = re.compile(r"/api/libraries/\d+/notices$")


def test_notices(page: Page) -> None:
    """Sketch R and Review Focus 4: each notice's words, in the server's order, as text, said
    when they first come. A busy answer keeps the card as it was, and the screen asks again."""
    world = HoldWorld(page, _wedding())
    world.notices[WEDDING] = [
        _notice("name_taken", 12, [3], HTML),
        _notice("files_gone", 12, [4], "DSCF0004 is gone from the Holding area."),
    ]
    waiting: list[Route] = []
    page.route(NOTICES, waiting.append)
    page.goto("/#/holding")
    _settled(page)
    said = _listen(page)
    until(page, lambda: len(waiting) >= 1)
    page.unroute(NOTICES, waiting.append)
    for route in waiting:
        route.fallback()
    card = _card(page, "Needs a look")
    expect(card.locator("p")).to_have_text([HTML, "DSCF0004 is gone from the Holding area."])
    assert card.locator("img, b").count() == 0
    until(page, lambda: any(HTML in line for line in said()))
    _boxes(page, [*NAMES, "Needs a look"])
    explainer = page.locator("main > section").nth(3).bounding_box()
    box = card.bounding_box()
    assert explainer is not None and box is not None
    assert _near(explainer["y"], box["y"]) and explainer["x"] + explainer["width"] < box["x"]

    # Asked again at a library load while a job runs: busy, so the card stays as it was, and
    # it isn't asked again until the job ends (sketch R).
    busy: list[str] = []

    def answer_busy(route: Route) -> None:
        busy.append(route.request.url)
        route.fulfill(json={"busy": True, "notices": []})

    page.route(NOTICES, answer_busy)
    world.job = a_job(7, "put_back", WEDDING)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the job, asked
    page.evaluate("async () => (await import('/app/js/router.js')).go('holding')")
    until(page, lambda: len(busy) >= 1)
    expect(_set_aside(page)).to_contain_text(BUSY)
    page.wait_for_timeout(1500)
    round_trip(page)
    assert len(busy) == 1
    expect(card.locator("p")).to_have_count(2)
    # The job ends: asked again. What was said isn't said again.
    world.notices[WEDDING] = [
        _notice("name_taken", 12, [3], HTML),
        _notice("files_gone", 12, [4], "Only this one is new."),
    ]
    page.unroute(NOTICES, answer_busy)
    world.job = {**world.job, "state": "done"}
    expect(card.locator("p")).to_have_text([HTML, "Only this one is new."])
    until(page, lambda: "Only this one is new." in said())
    page.evaluate("async () => (await import('/app/js/router.js')).go('holding')")
    round_trip(page)
    page.wait_for_timeout(300)
    assert said().count("Only this one is new.") == 1
    assert sum(HTML in line for line in said()) == 1


def test_no_notices_no_card(page: Page) -> None:
    _open(page)
    expect(_card(page, "Needs a look")).to_have_count(0)
    _boxes(page)


# --- Screenshots -------------------------------------------------------------------------


def test_screenshots_of_the_holding_area(page: Page) -> None:
    """With CULLER_SHOTS set: the screen with three batches, with notices, busy, and empty."""
    world = _open(page)
    _focus(page, _move(page))
    shoot(page, "holding")
    page.locator("#tile-2").click()
    _focus(page, _row_button(page, 1))
    shoot(page, "holding-chosen")
    world.notices[WEDDING] = [
        _notice("name_taken", 12, [3], "A file with the same name is there now.")
    ]
    world.job = a_job(5, "update", WEDDING)
    page.reload()
    _settled(page)
    expect(_card(page, "Needs a look")).to_be_visible()
    shoot(page, "holding-notices-busy")
    world.job = None
    world.notices[WEDDING] = []
    world.batches[WEDDING] = []
    world.libraries[0].update(set_aside=0, set_aside_bytes=0)
    page.reload()
    _settled(page)
    _focus(page, _set_aside(page).get_by_role("link", name="Go through bursts"))
    shoot(page, "holding-empty")
