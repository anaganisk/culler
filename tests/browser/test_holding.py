"""The Holding area screen (H1 to H5, H12, H13, sketches M, Q and R): its batches, their photos,
the set-aside photos and moving them there, with a made-up server (hold_world.py). A real
library is in test_holding_real.py."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Final, Literal

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from culler.paths import LibraryUnreachable
from culler.safety.holding import NOT_IN_BATCH
from culler.server import jobs
from tests.browser.helpers import (
    a_library,
    card_titled,
    css_of,
    focus_by_keyboard,
    listen,
    only_failed_requests,
    requests_from_now,
    round_trip,
    shell_live_region,
    texts_of,
    toast_of,
    until,
)
from tests.browser.hold_world import HoldWorld, a_batch, a_job, a_plan
from tests.browser.holding_helpers import (
    NEWEST,
    OLDER,
    WEDDING,
    batch_pages,
    batch_rows,
    grid_title,
    held_photos,
    holding_drawn,
    open_holding,
    pictures_shown,
    put_back_button,
    reasons_in,
    set_aside_card,
    three_batches,
    wedding_copy,
)
from tests.browser.shots import SCHEMES, shoot
from tests.browser.test_shell import STICKS_OUT

pytestmark = pytest.mark.browser

Json = dict[str, Any]
PAGE: Final = 120
HTML: Final = "<img src=x onerror=\"console.error('run')\"><b>Anna & Ben</b>"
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


def _tiles(page: Page) -> Locator:
    return page.locator("main .photo-tile")


def _ids(page: Page) -> list[int]:
    return [int(str(tile.get_attribute("id")).removeprefix("tile-")) for tile in _tiles(page).all()]


def _count_line(page: Page) -> Locator:
    return page.locator("main .page-count")


def _row_button(page: Page, n: int) -> Locator:
    return batch_rows(page).nth(n).locator(".batch-title")


def _move(page: Page) -> Locator:
    return set_aside_card(page).get_by_role("button", name=re.compile("Move them|Checking"))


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
    return css_of(locator, "overflowY")


def test_the_holding_layout(page: Page) -> None:
    """Sketch M: the grid 7 columns wide beside the set-aside card and the batch list, the
    explainer across the bottom. At 1440 by 900 with three batches the page doesn't scroll: the
    tiles and the batch list scroll inside their cards."""
    world = open_holding(page)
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
    many = [
        a_batch(100 + n, NEWEST - 3600 * n, held_photos(2, 9000 + 2 * n, size=1)) for n in range(30)
    ]
    world.batches[WEDDING] = many
    page.reload()
    holding_drawn(page)
    assert page.evaluate(NO_SCROLL)
    assert _scrolls_inside(page.locator("main .batch-list"))

    world.batches[WEDDING] = three_batches()
    page.reload()
    holding_drawn(page)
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
    open_holding(page)
    expect(page.locator("main > section")).to_have_count(4)
    expect(page.locator("main h1")).to_have_text([f"Batch of {TITLES[0]}"])
    expect(page).to_have_title("Holding area · Culler")


# --- Batches -----------------------------------------------------------------------------


def test_batches_newest_first(page: Page) -> None:
    """H2: "{day}, {clock}" in the computer's time (the year only when not this year), and
    "{n} photos · {size}". The batch shown is pressed, with the bar at its left; another one
    shows its first page."""
    asked = requests_from_now(page)
    open_holding(page)
    expect(batch_rows(page).locator(".batch-title-text")).to_have_text(TITLES)
    expect(batch_rows(page).locator(".batch-line")).to_have_text(LINES)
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
    expect(grid_title(page)).to_have_text(f"Batch of {TITLES[0]}")
    assert batch_pages(asked()) == [{"batch": "12", "limit": "120"}]

    _row_button(page, 1).click()
    expect(grid_title(page)).to_have_text(f"Batch of {TITLES[1]}")
    expect(_tiles(page)).to_have_count(12)
    assert _ids(page) == list(range(1001, 1013))
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}12 of 12")
    expect(_row_button(page, 1)).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .batch-title[aria-pressed=true]")).to_have_count(1)
    assert batch_pages(asked())[-1] == {"batch": "11", "limit": "120"}
    expect(_row_button(page, 1)).to_be_focused()


def test_a_batch_page(page: Page) -> None:
    """H3: 120 tiles, the pictures at 55%, the names at full strength and not struck, named as
    shown with "in the Holding area"; nothing chosen at first; pages as on Every photo."""
    asked = requests_from_now(page)
    open_holding(page)
    expect(_tiles(page)).to_have_count(PAGE)
    assert _ids(page) == list(range(1, PAGE + 1))
    tile = page.locator("#tile-1")
    expect(tile.locator(".pile-shot-name")).to_have_text("DSCF0001")
    expect(tile).to_have_attribute("aria-label", "DSCF0001, in the Holding area")
    assert css_of(tile.locator(".pile-shot-frame"), "opacity") == "0.55"
    assert css_of(tile.locator(".pile-shot-name"), "opacity") == "1"
    assert "line-through" not in css_of(tile.locator(".pile-shot-name"), "textDecorationLine")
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

    said = listen(page)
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
    afters = [query.get("after") for query in batch_pages(asked())]
    assert afters == [None, "120", "240", "120"]


def test_contents_changed_between_pages(page: Page) -> None:
    """H4: a page whose `contents` isn't the batch row's: the batches and page 1 again."""
    asked = requests_from_now(page)
    world = open_holding(page)
    batch = world.batches[WEDDING][2]
    batch["photos"] = [photo for photo in batch["photos"] if photo["id"] != 5]  # meanwhile
    before = len(asked())
    page.get_by_role("button", name="Next page").click()
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 311")
    after = asked()[before:]
    assert after[0] == f"/api/batches/12/photos?after=120&limit={PAGE}"
    assert f"/api/libraries/{WEDDING}/holding" in after
    assert batch_pages(after)[-1] == {"batch": "12", "limit": "120"}
    expect(batch_rows(page).nth(0).locator(".batch-line")).to_have_text("311 photos · 4.1 GB")
    assert _ids(page)[:5] == [1, 2, 3, 4, 6]


def test_a_batch_page_that_stays_gone(page: Page, problems: list[str]) -> None:
    """A batch's page that keeps answering 404 loads the batches again twice at most, then
    says what the server said, with Try again."""
    asked = requests_from_now(page)
    HoldWorld(page, wedding_copy())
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
    world = open_holding(page)
    card = set_aside_card(page)
    assert texts_of(card) == [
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
    holding_drawn(page)
    assert texts_of(set_aside_card(page)) == [
        "Set aside, not moved",
        "Nothing is set aside yet.",
        "Go through bursts",
        MOVE,
        "Nothing is deleted until you say so.",
    ]
    expect(set_aside_card(page).get_by_role("link", name="Go through bursts")).to_have_attribute(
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
    holding_drawn(page)
    expect(set_aside_card(page)).to_contain_text(BUSY)
    # The busy line is centred, as the line under it is.
    for line in (BUSY, "Nothing is deleted until you say so."):
        expect(set_aside_card(page).get_by_text(line)).to_have_css("text-align", "center")
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    _move(page).click(force=True)
    round_trip(page)
    assert world.posted("plan") == []
    world.job = {**world.job, "state": "done"}
    expect(set_aside_card(page)).not_to_contain_text(BUSY)
    expect(_move(page)).not_to_have_attribute("aria-disabled", "true")


def test_moving_from_the_screen(page: Page) -> None:
    """H5: Move asks for a plan of every set-aside photo of the library shown ("Checking … "
    while it is made), the dialog confirms it, and then the batches load again with the new
    one shown."""
    world = open_holding(page, wedding_copy(set_aside=312, set_aside_bytes=4_100_000_000))
    world.planned[WEDDING] = a_plan(312, first=2001)
    held: list[Route] = []
    page.route(re.compile(r"/api/libraries/\d+/plan$"), held.append)
    asked = requests_from_now(page)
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
    expect(toast_of(page)).to_have_text("Moved 312 photos to the Holding area")
    assert world.posted("confirm") == [{"typed_count": 312}]
    expect(grid_title(page)).to_have_text("Batch of Wed 18 Dec, 3:43pm")
    expect(batch_rows(page)).to_have_count(4)
    expect(_row_button(page, 0)).to_have_attribute("aria-pressed", "true")
    assert f"/api/libraries/{WEDDING}/holding" in asked()
    assert batch_pages(asked())[-1] == {"batch": "13", "limit": "120"}
    assert _ids(page)[:3] == [2001, 2002, 2003]


def test_a_plan_refused(page: Page, problems: list[str]) -> None:
    """H5: a refused plan is a toast with the server's words; no dialog."""
    world = open_holding(page)
    world.libraries[0]["reachable"] = False
    _move(page).click()
    words = str(LibraryUnreachable(Path(world.libraries[0]["root"])))
    expect(toast_of(page)).to_have_text(words)
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(_move(page)).to_have_text(MOVE)
    only_failed_requests(problems)  # the 409


# --- Put them back (H10) ------------------------------------------------------------------

TAKEN: Final = "A file with the same name is there now."


def _chosen_line(page: Page) -> Locator:
    return page.locator("main .holding-grid .chosen-line")


def _put_this_back(page: Page) -> Locator:
    return _chosen_line(page).get_by_role("button", name="Put this one back")


def _what_didnt_happen(page: Page) -> Locator:
    return page.locator("dialog[open]")


def test_put_them_back(page: Page) -> None:
    """H10: one request for the whole batch, while it runs the button is off; then the toast,
    and the batches and the grid load again (the batch is gone, the next one is shown)."""
    world = open_holding(page)
    world.hold_jobs = True
    asked = requests_from_now(page)
    button = put_back_button(page)
    expect(button).to_have_class(re.compile(r"\bbtn\b"))
    expect(button).to_have_attribute("aria-describedby", "batch-12")
    button.dblclick()
    until(page, lambda: world.job is not None)
    round_trip(page)
    assert world.posted("put-back") == [{"photo_ids": None}]
    assert [path for path, _ in world.sent] == ["/api/batches/12/put-back"]
    expect(put_back_button(page)).to_have_attribute("aria-disabled", "true")
    expect(put_back_button(page, 1)).to_have_attribute("aria-disabled", "true")
    world.finish()
    expect(toast_of(page)).to_have_text("Put back 312 photos")
    expect(batch_rows(page)).to_have_count(2)
    expect(grid_title(page)).to_have_text(f"Batch of {TITLES[1]}")
    expect(_row_button(page, 0)).to_have_attribute("aria-pressed", "true")
    assert f"/api/libraries/{WEDDING}/holding" in asked()
    assert f"/api/libraries/{WEDDING}/notices" in asked()
    assert batch_pages(asked())[-1] == {"batch": "11", "limit": "120"}
    expect(_pill(page)).to_have_text("Holding area 13 photos")
    expect(put_back_button(page)).not_to_have_attribute("aria-disabled", "true")
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert world.posted("put-back") == [{"photo_ids": None}]


def test_put_this_one_back(page: Page) -> None:
    """H3 and H10: a chosen tile shows its name and Put this one back under the pager; that
    puts back that photo alone, and the toast names it."""
    world = open_holding(
        page, wedding_copy([a_batch(12, NEWEST, held_photos(312, 2001, size=1_000_000))])
    )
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
    expect(toast_of(page)).to_have_text("Put back DSCF2042")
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
    world = open_holding(page)
    world.stay = {3: TAKEN, 5: HTML, 7: TAKEN}
    put_back_button(page).click()
    after = _what_didnt_happen(page)
    expect(after.locator("h2")).to_have_text("Put back 309 photos")
    expect(after.locator(".dialog-body > .stack > p").first).to_have_text(
        "3 photos are still in the Holding area:"
    )
    assert reasons_in(after) == [
        (f"{TAKEN} (2)", "DSCF0003.JPG, DSCF0007.JPG"),
        (f"{HTML} (1)", "DSCF0005.JPG"),
    ]
    assert after.locator("img, b").count() == 0
    assert [b.inner_text() for b in after.locator(".dialog-actions button").all()] == ["Close"]
    expect(toast_of(page)).to_have_text("Put back 309 photos")
    after.get_by_role("button", name="Close").click()
    expect(page.locator("dialog")).to_have_count(0)
    expect(batch_rows(page).nth(0).locator(".batch-line")).to_have_text(
        re.compile("^3 photos \N{MIDDLE DOT} ")
    )

    # One photo that can't go back: no toast, only sketch P.
    page.locator("#tile-3").click()
    _put_this_back(page).click()
    after = _what_didnt_happen(page)
    expect(after.locator("h2")).to_have_text("Culler didn't put any photos back")
    expect(after.locator(".dialog-body > .stack > p").first).to_have_text(
        "1 photo wasn't put back:"
    )
    assert reasons_in(after) == [(f"{TAKEN} (1)", "DSCF0003.JPG")]
    page.wait_for_timeout(300)
    expect(toast_of(page)).to_have_count(0)
    assert world.posted("put-back")[-1] == {"photo_ids": [3]}


def test_put_this_one_back_after_another_tab_did(page: Page) -> None:
    """The photo chosen was put back meanwhile (another tab): the server says it isn't in this
    batch, and sketch P doesn't say it is still in the Holding area. The screen loads again."""
    world = open_holding(page)
    page.locator("#tile-3").click()
    batch = world.batches[WEDDING][2]
    batch["photos"] = [p for p in batch["photos"] if p["id"] != 3]  # put back elsewhere
    asked = requests_from_now(page)
    _put_this_back(page).click()
    after = _what_didnt_happen(page)
    expect(after.locator("h2")).to_have_text("Culler didn't put any photos back")
    expect(after.locator(".dialog-body > .stack > p").first).to_have_text(
        "1 photo wasn't put back:"
    )
    expect(after).not_to_contain_text("still in the Holding area")
    assert reasons_in(after) == [(f"{NOT_IN_BATCH} (1)", "DSCF0003.JPG")]
    expect(toast_of(page)).to_have_count(0)
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    after.get_by_role("button", name="Close").click()
    expect(page.locator("#tile-3")).to_have_count(0)
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 311")


def test_put_back_while_busy(page: Page, problems: list[str]) -> None:
    """H12: while any job runs, Put them back and Put this one back are off and say why. A
    busy refusal shows the server's words."""
    world = open_holding(page)
    page.locator("#tile-2").click()
    world.job = a_job(5, "update", WEDDING)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the job, asked
    expect(set_aside_card(page)).to_contain_text(BUSY)
    for button in (put_back_button(page), put_back_button(page, 1), _put_this_back(page)):
        expect(button).to_have_attribute("aria-disabled", "true")
        expect(button).to_have_class(re.compile(r"\boff\b"))
        button.click(force=True)
    round_trip(page)
    assert world.posted("put-back") == []
    world.job = {**world.job, "state": "done"}
    expect(put_back_button(page)).not_to_have_attribute("aria-disabled", "true")
    expect(set_aside_card(page)).not_to_contain_text(BUSY)

    # A job that started in another tab, not seen yet: the server says it is busy.
    world.job = a_job(6, "update", WEDDING)
    put_back_button(page).click()
    expect(toast_of(page)).to_have_text(jobs.BUSY)
    expect(put_back_button(page)).to_have_attribute("aria-disabled", "true")  # the job, asked again
    expect(page.locator("dialog[open]")).to_have_count(0)
    only_failed_requests(problems)  # the 409


def test_put_back_while_a_plan_is_made(page: Page) -> None:
    """U10: while Move's plan is being made, Put them back and Put this one back send
    nothing; the Move dialog then opens alone."""
    world = open_holding(page)
    world.planned[WEDDING] = a_plan(48, first=2001)
    page.locator("#tile-2").click()
    held: list[Route] = []
    page.route(re.compile(r"/api/libraries/\d+/plan$"), held.append)
    _move(page).click()
    until(page, lambda: len(held) == 1)
    trash = batch_rows(page).nth(0).get_by_role("button", name="Send to Trash")
    for button in (put_back_button(page), trash, _put_this_back(page)):
        expect(button).to_have_attribute("aria-disabled", "true")  # they do nothing now
        expect(button).to_have_class(re.compile(r"\boff\b"))
    put_back_button(page).click(force=True)
    _put_this_back(page).click(force=True)
    page.wait_for_timeout(300)
    round_trip(page)
    assert world.posted("put-back") == []
    held[0].fallback()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Move 48 photos to the Holding area?")
    round_trip(page)
    assert world.posted("put-back") == []


def test_a_put_back_that_failed(page: Page) -> None:
    """H7 without a dialog: a job that failed is a toast with its words, and the screen loads
    again what it shows."""
    world = open_holding(page)
    world.ending = {"state": "failed", "error": HTML}
    asked = requests_from_now(page)
    put_back_button(page).click()
    expect(toast_of(page)).to_have_text(HTML)
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    expect(page.locator("dialog[open]")).to_have_count(0)
    world.ending = {"state": "failed", "error": None}
    put_back_button(page).press("Enter")  # a second click here would be a double click's
    expect(toast_of(page)).to_have_text("Culler couldn't put them back.")


def test_a_put_back_another_job_replaced(page: Page) -> None:
    """The put back ended unseen and another job runs now: no toast, the screen loads again."""
    world = open_holding(page)
    world.hold_jobs = True
    asked = requests_from_now(page)
    put_back_button(page).click()
    until(page, lambda: world.job is not None)
    assert world.job is not None
    world.job = a_job(world.job["id"] + 1, "update", WEDDING)
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    page.wait_for_timeout(300)
    expect(toast_of(page)).to_have_count(0)
    expect(page.locator("dialog[open]")).to_have_count(0)


def test_a_put_back_without_an_answer(page: Page, problems: list[str]) -> None:
    """H7 without a dialog: the request never got an answer. The toast says so, the screen
    loads again what it shows, the button works again and nothing was put back."""
    world = open_holding(page)
    page.route(re.compile(r"/api/batches/\d+/put-back$"), lambda route: route.abort())
    asked = requests_from_now(page)
    put_back_button(page).click()
    expect(toast_of(page)).to_have_text("Culler didn't answer. Try again.")
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    expect(put_back_button(page)).not_to_have_attribute("aria-disabled", "true")
    assert len(world.batches[WEDDING][2]["photos"]) == 312
    only_failed_requests(problems)


def test_a_put_back_starting_turns_move_off(page: Page) -> None:
    """While a Put them back is sent and not answered yet, Move is off and says why (H12)."""
    world = open_holding(page)
    held: list[Route] = []
    page.route(re.compile(r"/api/batches/\d+/put-back$"), held.append)
    put_back_button(page).click()
    until(page, lambda: len(held) == 1)
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    expect(_move(page)).to_have_class(re.compile(r"\boff\b"))
    expect(set_aside_card(page)).to_contain_text(BUSY)
    page.unroute(re.compile(r"/api/batches/\d+/put-back$"), held.append)
    held[0].fallback()
    expect(toast_of(page)).to_have_text("Put back 312 photos")
    expect(_move(page)).not_to_have_attribute("aria-disabled", "true")
    expect(set_aside_card(page)).not_to_contain_text(BUSY)
    assert world.posted("put-back") == [{"photo_ids": None}]


def test_a_put_back_that_ends_while_another_job_runs(page: Page) -> None:
    """The put back ended unseen and another job runs: once it is through, its buttons stay
    off, as the running job says, even before the batches load again."""
    world = open_holding(page)
    world.hold_jobs = True
    put_back_button(page).click()
    until(page, lambda: world.job is not None)
    # What loads again after it, and would draw the screen: the libraries, batches, notices.
    again = re.compile(r"/api/libraries(/\d+/(holding|notices))?$")
    held: list[Route] = []
    page.route(again, held.append)
    assert world.job is not None
    world.job = a_job(world.job["id"] + 1, "update", WEDDING)
    until(page, lambda: len(held) == 3)
    page.wait_for_timeout(300)
    for button in (put_back_button(page), put_back_button(page, 1)):
        expect(button).to_have_attribute("aria-disabled", "true")
    expect(_move(page)).to_have_attribute("aria-disabled", "true")
    page.unroute(again)
    for route in held:
        route.fallback()
    world.job = {**world.job, "state": "done"}
    expect(put_back_button(page)).not_to_have_attribute("aria-disabled", "true")


def test_a_library_change_drops_the_chosen_photo(page: Page) -> None:
    """The chosen photo of one library never shows beside another library's batches."""
    first = (
        a_library(1, "2023", set_aside=3, set_aside_bytes=78_000_000),
        [a_batch(20, OLDER, held_photos(5, 7001, size=1_000_000))],
    )
    open_holding(page, first, wedding_copy())
    page.locator("#tile-7001").click()
    expect(_chosen_line(page)).to_have_count(1)
    held: list[Route] = []
    page.route(re.compile(r"/api/libraries/2/holding$"), held.append)
    set_aside_card(page).get_by_label("Library", exact=True).select_option(label="Wedding copy")
    until(page, lambda: len(held) == 1)
    round_trip(page)
    expect(_chosen_line(page)).to_have_count(0)
    expect(page.locator("#tile-7001")).to_have_count(0)
    held[0].fallback()
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")
    expect(_chosen_line(page)).to_have_count(0)


def _reload_after_a_job(page: Page, world: HoldWorld, job_id: int) -> None:
    """A job runs and ends, as one from another tab would: the batches load again."""
    world.job = a_job(job_id, "update", WEDDING)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the job, asked
    expect(set_aside_card(page)).to_contain_text(BUSY)
    world.job = {**world.job, "state": "done"}


def test_a_reload_keeps_the_chosen_photo(page: Page) -> None:
    """F4: the batches load again (a job ended) while a photo is chosen, and the answer comes
    late. The same batch is shown and still has the photo: the chosen line stays. Once the batch
    doesn't have it any more, the line goes."""
    world = open_holding(
        page, wedding_copy([a_batch(12, NEWEST, held_photos(312, 2001, size=1_000_000))])
    )
    batch = world.batches[WEDDING][0]
    page.locator("#tile-2042").click()
    expect(_chosen_line(page)).to_have_text("DSCF2042Put this one back")
    holding = re.compile(r"/api/libraries/\d+/holding$")
    held: list[Route] = []
    page.route(holding, held.append)
    # Another tab put back a photo on a later page: the count says the batch loaded again.
    batch["photos"] = [p for p in batch["photos"] if p["id"] != 2300]
    _reload_after_a_job(page, world, 5)
    until(page, lambda: len(held) == 1)
    page.unroute(holding, held.append)
    held[0].fallback()
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 311")
    expect(_chosen_line(page)).to_have_text("DSCF2042Put this one back")
    expect(page.locator("#tile-2042")).to_have_attribute("aria-pressed", "true")
    expect(_put_this_back(page)).not_to_have_attribute("aria-disabled", "true")
    _put_this_back(page).click()
    expect(toast_of(page)).to_have_text("Put back DSCF2042")
    assert world.posted("put-back") == [{"photo_ids": [2042]}]
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 310")
    expect(_chosen_line(page)).to_have_count(0)

    # The page that loads again doesn't have the photo chosen (another tab put it back).
    page.locator("#tile-2043").click()
    expect(_chosen_line(page).locator(".chosen-name")).to_have_text("DSCF2043")
    batch["photos"] = [p for p in batch["photos"] if p["id"] != 2043]
    _reload_after_a_job(page, world, 6)
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 309")
    expect(page.locator("#tile-2043")).to_have_count(0)
    expect(_chosen_line(page)).to_have_count(0)


def _put_back_with_a_later_load(page: Page, tile: str) -> None:
    """Put this one back on `tile`. Its load of the batches waits until the load that the job's
    end starts (the libraries, loaded again) is sent too: the later one is the one that counts."""
    holding = re.compile(r"/api/libraries/\d+/holding$")
    held: list[Route] = []
    page.route(holding, held.append)
    page.locator(tile).click()
    _put_this_back(page).click()
    until(page, lambda: len(held) == 2)
    page.unroute(holding, held.append)
    for route in held:
        route.fallback()


def test_a_put_back_that_didnt_happen_drops_the_chosen_photo(page: Page) -> None:
    """F4: a put back from this tab drops the photo chosen, even when the photo stays on the
    page (the job failed, or the photo wasn't put back) and a later load is the one that
    counts."""
    world = open_holding(
        page, wedding_copy([a_batch(12, NEWEST, held_photos(312, 2001, size=1_000_000))])
    )
    asked = requests_from_now(page)
    world.ending = {"state": "failed", "error": HTML}
    _put_back_with_a_later_load(page, "#tile-2042")
    expect(toast_of(page)).to_have_text(HTML)
    until(page, lambda: len(batch_pages(asked())) >= 1)
    expect(page.locator("#tile-2042")).to_have_attribute("aria-pressed", "false")
    expect(_chosen_line(page)).to_have_count(0)
    assert world.posted("put-back") == [{"photo_ids": [2042]}]

    # Not put back: the server says why, the photo stays, the choice goes.
    world.ending = None
    world.stay = {2043: TAKEN}
    _put_back_with_a_later_load(page, "#tile-2043")
    after = _what_didnt_happen(page)
    expect(after.locator("h2")).to_have_text("Culler didn't put any photos back")
    after.get_by_role("button", name="Close").click()
    until(page, lambda: len(batch_pages(asked())) >= 2)
    expect(page.locator("#tile-2043")).to_have_attribute("aria-pressed", "false")
    expect(_chosen_line(page)).to_have_count(0)
    assert world.posted("put-back")[-1] == {"photo_ids": [2043]}


def test_a_put_back_overtaken_by_another_batch_keeps_a_later_choice(page: Page) -> None:
    """F4: the put back's loads of the batches are answered after another batch was chosen, so
    they don't count. A photo chosen on that batch afterwards stays through the next reload."""
    world = open_holding(
        page,
        wedding_copy(
            [
                a_batch(12, NEWEST, held_photos(312, 2001, size=1_000_000)),
                a_batch(20, OLDER, held_photos(5, 7001, size=1_000_000)),
            ]
        ),
    )
    holding = re.compile(r"/api/libraries/\d+/holding$")
    held: list[Route] = []
    page.route(holding, held.append)
    page.locator("#tile-2042").click()
    _put_this_back(page).click()
    expect(toast_of(page)).to_have_text("Put back DSCF2042")
    until(page, lambda: len(held) == 2)
    _row_button(page, 1).click()
    expect(page.locator("#tile-7001")).to_be_visible()
    page.unroute(holding, held.append)
    for route in held:
        route.fallback()

    page.locator("#tile-7001").click()
    expect(_chosen_line(page).locator(".chosen-name")).to_have_text("DSCF7001")
    batch = world.batches[WEDDING][1]
    batch["photos"] = [p for p in batch["photos"] if p["id"] != 7005]
    _reload_after_a_job(page, world, 5)
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}4 of 4")
    expect(_chosen_line(page).locator(".chosen-name")).to_have_text("DSCF7001")
    expect(page.locator("#tile-7001")).to_have_attribute("aria-pressed", "true")


# --- States ------------------------------------------------------------------------------


def test_the_holding_states(page: Page) -> None:
    """Sketch Q: no batch, and nothing set aside."""
    open_holding(page, wedding_copy([], set_aside=0, set_aside_bytes=0))
    grid = page.locator("main .holding-grid")
    assert texts_of(grid) == [EMPTY_TITLE, EMPTY_TEXT]
    expect(page.locator("main .batch-list")).to_have_count(0)
    expect(set_aside_card(page)).to_contain_text("Nothing is set aside yet.")
    expect(_pill(page)).to_have_text("Holding area 0 photos")
    _boxes(page, [EMPTY_TITLE, "Set aside, not moved", "How the Holding area works"])
    assert texts_of(card_titled(page, "How the Holding area works")) == [
        "How the Holding area works",
        EXPLAINER,
    ]


def test_one_library_at_a_time(page: Page) -> None:
    """H1: the first library, or the one chosen; the select only with two."""
    first = (
        a_library(1, "2023", set_aside=3, set_aside_bytes=78_000_000),
        [a_batch(20, OLDER, held_photos(5, 7001, size=1_000_000))],
    )
    world = open_holding(
        page, first, wedding_copy([a_batch(12, NEWEST, held_photos(312, 1, size=1))])
    )
    expect(_pill(page)).to_have_text("Holding area 5 photos")
    expect(set_aside_card(page)).to_contain_text("3 photos · 78 MB")
    select = set_aside_card(page).get_by_label("Library", exact=True)
    expect(select.locator("option")).to_have_text(["2023", "Wedding copy"])
    expect(page.locator("main .grid-library")).to_have_text("2023")
    asked = requests_from_now(page)
    select.select_option(label="Wedding copy")
    expect(_pill(page)).to_have_text("Holding area 312 photos")
    expect(page.locator("main .grid-library")).to_have_text("Wedding copy")
    expect(set_aside_card(page)).to_contain_text("48 photos · 1.2 GB")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")
    expect(batch_rows(page)).to_have_count(1)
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
    world = HoldWorld(page, wedding_copy())
    world.notices[WEDDING] = [
        _notice("name_taken", 12, [3], HTML),
        _notice("files_gone", 12, [4], "DSCF0004 is gone from the Holding area."),
    ]
    waiting: list[Route] = []
    page.route(NOTICES, waiting.append)
    page.goto("/#/holding")
    holding_drawn(page)
    said = listen(page)
    until(page, lambda: len(waiting) >= 1)
    page.unroute(NOTICES, waiting.append)
    for route in waiting:
        route.fallback()
    card = card_titled(page, "Needs a look")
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
    expect(set_aside_card(page)).to_contain_text(BUSY)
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
    open_holding(page)
    expect(card_titled(page, "Needs a look")).to_have_count(0)
    _boxes(page)


# --- By keyboard (Task 7) -----------------------------------------------------------------

FOCUS_COLOUR: Final = """() => {
  const probe = document.createElement("span");
  probe.style.setProperty("color", "var(--focus)");
  document.body.append(probe);
  const colour = getComputedStyle(probe).color;
  probe.remove();
  return colour;
}"""
FOCUSED: Final = """() => {
  const el = document.activeElement;
  const css = getComputedStyle(el);
  const outline = [css.outlineStyle, css.outlineWidth, css.outlineOffset, css.outlineColor];
  return [el === document.body, el.textContent, outline];
}"""


class Keyboard:
    """Tab and Enter, with the ring (2 px of --focus, 2 px away) checked at every stop."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self._ring: list[str] | None = None

    @property
    def ring(self) -> list[str]:
        """2 px of the page's own --focus, 2 px away (read once the page is drawn)."""
        if self._ring is None:
            self._ring = ["solid", "2px", "2px", str(self.page.evaluate(FOCUS_COLOUR))]
        return self._ring

    def ring_on(self, target: Locator) -> None:
        """`target` has the focus, and the ring shows on it."""
        expect(target).to_be_focused()
        _, text, outline = self.page.evaluate(FOCUSED)
        assert outline == self.ring, text

    def tab_to(self, target: Locator, most: int = 160) -> None:
        """Tab, and only Tab, until `target` has the focus."""
        for _ in range(most):
            self.page.keyboard.press("Tab")
            if target.evaluate("(el) => el === document.activeElement"):
                self.ring_on(target)
                return
            on_body, text, outline = self.page.evaluate(FOCUSED)
            if not on_body:  # past the last stop, Tab leaves the page for a moment
                assert outline == self.ring, text
        raise AssertionError("Tab never reached it")


def _said(page: Page) -> Locator:
    """The shell's live region (a dialog has its own)."""
    return shell_live_region(page)


@pytest.mark.parametrize("scheme", SCHEMES)
def test_the_whole_flow_by_keyboard(page: Page, scheme: Literal["light", "dark"]) -> None:
    """Tab and Enter only: Move, type the number, confirm; the new batch is shown; Put this one
    back; Send to Trash, type "empty", confirm. The ring shows at each step, the focus comes
    back to what opened each dialog, and each result is said in the live region."""
    page.emulate_media(color_scheme=scheme)
    keys = Keyboard(page)
    world = open_holding(page)
    world.planned[WEDDING] = a_plan(48, first=2001)

    # Move: the button, then the dialog's field, then its Move button.
    move = page.locator("#move-to-holding")
    keys.tab_to(move)
    page.keyboard.press("Enter")
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Move 48 photos to the Holding area?")
    field = dialog.locator("input")
    keys.ring_on(field)
    page.keyboard.type("48")
    confirm = dialog.get_by_role("button", name="Move 48 photos")
    keys.tab_to(confirm, most=4)
    page.keyboard.press("Enter")
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text("Moved 48 photos to the Holding area")
    expect(_said(page)).to_have_text("Moved 48 photos to the Holding area")
    assert world.posted("confirm") == [{"typed_count": 48}]
    expect(grid_title(page)).to_have_text("Batch of Wed 18 Dec, 3:43pm")
    expect(_row_button(page, 0)).to_have_attribute("aria-pressed", "true")
    keys.ring_on(page.locator("#move-to-holding"))  # back on the opener, drawn again

    # Put this one back: a tile, chosen with Enter, then the button under the pager.
    tile = page.locator("#tile-2001")
    keys.tab_to(tile)
    page.keyboard.press("Enter")
    expect(tile).to_have_attribute("aria-pressed", "true")
    put_one = _put_this_back(page)
    keys.tab_to(put_one)
    page.keyboard.press("Enter")
    expect(toast_of(page)).to_have_text("Put back DSCF2001")
    expect(_said(page)).to_have_text("Put back DSCF2001")
    assert world.posted("put-back") == [{"photo_ids": [2001]}]
    expect(_chosen_line(page)).to_have_count(0)
    expect(batch_rows(page).nth(0)).to_contain_text("47 photos")
    # The button went with the photo: the focus is on the grid's heading, not lost.
    keys.ring_on(grid_title(page))

    # Send to Trash: the shown batch's button, the word, then the dialog's button.
    trash = batch_rows(page).nth(0).get_by_role("button", name="Send to Trash")
    keys.tab_to(trash)
    page.keyboard.press("Enter")
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Send 47 photos to the Trash?")
    field = dialog.locator("input[type=text]")
    keys.tab_to(field, most=4)
    page.keyboard.type("empty")
    confirm = dialog.get_by_role("button", name="Send to Trash")
    keys.tab_to(confirm, most=4)
    page.keyboard.press("Enter")
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text("Sent 47 photos to the Trash")
    expect(_said(page)).to_have_text("Sent 47 photos to the Trash")
    assert len(world.posted("empty")) == 1
    expect(batch_rows(page)).to_have_count(3)
    # Its batch is gone, and so is the opener: the focus is on the grid's heading.
    expect(grid_title(page)).to_have_text(f"Batch of {TITLES[0]}")
    keys.ring_on(grid_title(page))


# --- Screenshots -------------------------------------------------------------------------


def test_screenshots_of_the_holding_area(page: Page) -> None:
    """With CULLER_SHOTS set: the Holding area's seven states (sketches M, Q and R), each with
    the keyboard focus on a control reached with Tab."""
    world = open_holding(page)
    focus_by_keyboard(page, batch_rows(page).nth(0).get_by_role("button", name="Send to Trash"))
    pictures_shown(page)
    shoot(page, "holding-batches")

    page.locator("#tile-2").click()
    focus_by_keyboard(page, _put_this_back(page))
    pictures_shown(page)
    shoot(page, "holding-photo-chosen")

    world.notices[WEDDING] = [
        _notice("name_taken", 12, [3], "A file with the same name is there now."),
        _notice("files_gone", 12, [4], "DSCF0004 is gone from the Holding area."),
    ]
    page.reload()
    holding_drawn(page)
    expect(card_titled(page, "Needs a look")).to_be_visible()
    # The last row's button: at 1024 px the notices below it are in view with it.
    focus_by_keyboard(page, batch_rows(page).nth(2).get_by_role("button", name="Send to Trash"))
    pictures_shown(page)
    shoot(page, "holding-notices")

    world.notices[WEDDING] = []
    world.job = a_job(5, "update", WEDDING)
    page.reload()
    holding_drawn(page)
    expect(set_aside_card(page)).to_contain_text(BUSY)
    focus_by_keyboard(page, _move(page))
    pictures_shown(page)
    shoot(page, "holding-busy")

    world.job = None
    world.libraries[0].update(set_aside=0, set_aside_bytes=0)
    page.reload()
    holding_drawn(page)
    focus_by_keyboard(page, set_aside_card(page).get_by_role("link", name="Go through bursts"))
    pictures_shown(page)
    shoot(page, "holding-nothing-set-aside")

    world.batches[WEDDING] = []
    world.libraries[0].update(set_aside=48, set_aside_bytes=1_200_000_000, held=0)
    page.reload()
    holding_drawn(page)
    expect(grid_title(page)).to_have_text(EMPTY_TITLE)
    focus_by_keyboard(page, _move(page))
    pictures_shown(page)
    shoot(page, "holding-empty")


def test_screenshots_of_two_libraries(page: Page) -> None:
    """With CULLER_SHOTS set: the Library select, with the keyboard focus on it."""
    first = (
        a_library(1, "2023", set_aside=3, set_aside_bytes=78_000_000),
        [a_batch(20, OLDER, held_photos(5, 7001, size=1_000_000))],
    )
    open_holding(page, first, wedding_copy())
    focus_by_keyboard(page, set_aside_card(page).get_by_label("Library", exact=True))
    pictures_shown(page)
    shoot(page, "holding-two-libraries")
