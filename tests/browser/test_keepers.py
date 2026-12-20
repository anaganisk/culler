"""The Keepers screen (S9 to S11; sketches W and X): Every photo's grid fixed to the kept
photos, a page of 120 at a time, the selected photo, filters and the Lightroom note, with a
made-up server. A real library is in test_keepers_real.py."""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Final
from urllib.parse import parse_qs

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.browser.helpers import (
    a_library,
    card_titled,
    css_of,
    round_trip,
    texts_of,
    until,
)
from tests.browser.shots import shoot
from tests.browser.test_bursts import _bar_is_one_row
from tests.browser.test_every_photo import (
    BOXES,
    CHOOSE,
    FITS,
    NOTHING,
    PAGE,
    Json,
    PhotoWorld,
    _ids,
    _near,
    _photo,
    _queries,
    _scrolls_inside,
    _settled,
    _tab_to,
    _tiles_from_the_top,
)
from tests.browser.test_shell import STICKS_OUT

pytestmark = pytest.mark.browser

HINTS: Final = "Shortcuts: P keep, X set aside, U clear, 1\N{EN DASH}5 stars"
NOTE_TITLE: Final = "Using Lightroom or another editor?"
NOTE: Final = (
    "Culler keeps your marks in its own catalog for now. Lightroom, Capture One and darktable "
    "can't see them until Culler writes XMP files, which comes in a later version."
)
NONE_KEPT: Final = "No photos kept yet."
COME_HERE: Final = "Photos you keep on Bursts, Copies, Soft or Every photo come here."
NAMES: Final = ["Keepers", "Selected photo", "Filters", NOTE_TITLE]
FIRST: Final = 2042  # the first kept photo, in the API's order


def _kept(n: int, first: int = FIRST) -> list[Json]:
    return [_photo(photo_id, mark="keep") for photo_id in range(first, first + n)]


def _wedding(kept: int = 312) -> tuple[Json, list[Json]]:
    """`kept` photos kept, and 88 without a mark (taken before them) and 40 set aside after."""
    plain = [_photo(photo_id) for photo_id in range(FIRST - 88, FIRST)]
    aside = [_photo(photo_id, mark="set_aside") for photo_id in range(5000, 5040)]
    return a_library(2, "Wedding copy"), plain + _kept(kept) + aside


def _open(page: Page, world: PhotoWorld) -> None:
    world.open("keepers")
    expect(page.locator("main .page-count, main .nothing")).to_have_count(1)


def _tile(page: Page, photo_id: int) -> Locator:
    return page.locator(f"#tile-{photo_id}")


def _tiles(page: Page) -> Locator:
    return page.locator("main .photo-tile")


def _count_line(page: Page) -> Locator:
    return page.locator("main .page-count")


def _pill(page: Page) -> Locator:
    return page.locator("nav [aria-current=page]")


def _grid(page: Page) -> Locator:
    return card_titled(page, "Keepers")


def _boxes(page: Page) -> list[tuple[int, int, int, int]]:
    boxes = page.evaluate(BOXES)
    assert [name for name, *_ in boxes] == NAMES
    return [tuple(box) for _, *box in boxes]


def _filter_queries(world: PhotoWorld) -> list[dict[str, str]]:
    found = []
    for asked in world.filter_queries:
        library, _, query = asked.partition("?")
        found.append({"library": library} | {k: v[0] for k, v in parse_qs(query).items()})
    return found


# --- Layout ------------------------------------------------------------------------------


def test_the_keepers_layout(page: Page) -> None:
    """Sketch W, S11: Every photo's grid and selected photo; below, the filters (7 columns)
    beside the note (5) from 1280 px, both full width below it."""
    _open(page, PhotoWorld(page, _wedding()))
    grid, selected, filters, note = _boxes(page)
    column = (1396 - 11 * 14) / 12
    assert grid[0] == 22 and _near(grid[2] - grid[0], 7 * column + 6 * 14)
    assert _near(selected[0], grid[2] + 14) and selected[2] == 1418
    assert _near(grid[1], selected[1])
    assert filters[0] == 22 and _near(filters[2], grid[2])
    assert _near(note[0], selected[0]) and note[2] == 1418
    assert _near(filters[1], note[1]) and filters[1] >= max(grid[3], selected[3])
    assert grid[3] - grid[1] <= 0.75 * 900 + 1
    assert _scrolls_inside(page)
    assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    assert _bar_is_one_row(page)
    shoot(page, "keepers")

    for width, height in ((1024, 768), (800, 700)):
        page.set_viewport_size({"width": width, "height": height})
        cards = _boxes(page)
        for card in cards:
            assert (card[0], card[2]) == (22, width - 22)
        for above, below in pairwise(cards):
            assert above[3] < below[1]
        assert _scrolls_inside(page)
        assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []
        # As Every photo's layout test: one row at 1440 and 1024. At 800 the bar wraps on
        # both screens, so neither asks it there.
        if width == 1024:
            assert _bar_is_one_row(page)


def test_the_cards_are_sections_with_headings(page: Page) -> None:
    _open(page, PhotoWorld(page, _wedding()))
    expect(page.locator("main > section")).to_have_count(4)
    expect(page.locator("main > section h1")).to_have_text(["Keepers"])
    expect(page).to_have_title("Keepers · Culler")


# --- A page ------------------------------------------------------------------------------


def test_kept_photos_a_page_at_a_time(page: Page) -> None:
    """S9, S10: only kept photos, asked for and counted with show=keep, 120 a page, each tile
    with the check; no Show select."""
    world = PhotoWorld(page, _wedding())
    _open(page, world)
    expect(page.locator("main h1")).to_have_text("Keepers")
    expect(page.locator("main .grid-library")).to_have_text("Wedding copy")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")
    expect(_tiles(page)).to_have_count(PAGE)
    assert _ids(page) == list(range(FIRST, FIRST + PAGE))
    expect(page.locator("main .photo-tile .shot-badge .check")).to_have_count(PAGE)
    expect(_tile(page, FIRST)).to_have_attribute("aria-label", "DSCF2042, kept")
    expect(_tile(page, FIRST)).to_have_attribute("aria-pressed", "true")
    expect(_pill(page)).to_have_text("Keepers 312 photos")
    expect(_pill(page)).to_have_accessible_name("Keepers 312 photos")
    expect(page.get_by_label("Show", exact=True)).to_have_count(0)
    expect(page.get_by_label("When", exact=True)).to_be_visible()
    expect(page.get_by_label("Camera", exact=True)).to_be_visible()
    selected = card_titled(page, "Selected photo")
    expect(selected.locator(".selected-name")).to_have_text("DSCF2042.JPG")
    expect(selected.locator(".pill-mark")).to_have_text("Kept")

    # By keyboard: two clicks on one spot within half a second are one press (U10).
    page.get_by_role("button", name="Next page").press("Enter")
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 312")
    assert _ids(page) == list(range(FIRST + PAGE, FIRST + 2 * PAGE))
    page.get_by_role("button", name="Next page").press("Enter")
    expect(_count_line(page)).to_have_text("Photos 241\N{EN DASH}312 of 312")
    expect(_tiles(page)).to_have_count(72)
    page.get_by_role("button", name="Previous page").press("Enter")
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 312")

    assert len(world.listed) == 4
    assert all(query["show"] == "keep" for query in _queries(world))
    assert [query.get("after") for query in _queries(world)] == [None, "2161", "2281", "2161"]
    assert world.filter_queries
    assert all(query == {"library": "2", "show": "keep"} for query in _filter_queries(world))


def test_setting_a_keeper_aside(page: Page) -> None:
    """Review Focus 5: X sets the selected photo aside; its tile changes in place and stays;
    the pill drops after the refresh; Next page from a cursor photo that is no longer kept
    still goes on."""
    world = PhotoWorld(page, _wedding())
    _open(page, world)
    page.keyboard.press("x")
    expect(page.locator(".toast")).to_have_text("Set aside DSCF2042")
    assert world.sent == [("mark", {"photo_ids": [FIRST], "mark": "set_aside"})]
    tile = _tile(page, FIRST)
    expect(tile).to_have_attribute("aria-label", "DSCF2042, set aside")
    expect(tile).to_have_attribute("aria-pressed", "true")
    expect(tile.locator(".shot-badge")).to_have_count(0)
    frame = tile.locator(".pile-shot-frame")
    until(page, lambda: css_of(frame, "opacity") == "0.55")  # once the mark has animated in
    assert "line-through" in css_of(tile.locator(".pile-shot-name"), "textDecorationLine")
    expect(_tiles(page)).to_have_count(PAGE)
    assert _ids(page)[0] == FIRST
    expect(_pill(page)).to_have_text("Keepers 311 photos")
    expect(card_titled(page, "Selected photo").locator(".pill-mark")).to_have_text("Set aside")

    # The page's last photo, the next page's cursor, is set aside too.
    last = FIRST + PAGE - 1
    _tile(page, last).click()
    card_titled(page, "Selected photo").get_by_role("button", name="Set aside").click()
    expect(_tile(page, last)).to_have_attribute("aria-label", "DSCF2161, set aside")
    expect(_pill(page)).to_have_text("Keepers 310 photos")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")  # until a new page
    assert len(world.listed) == 1
    page.get_by_role("button", name="Next page").press("Enter")
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 310")
    assert _ids(page) == list(range(last + 1, last + 1 + PAGE))
    assert _queries(world)[-1] == {"library": "2", "show": "keep", "after": "2161", "limit": "120"}
    page.get_by_role("button", name="Previous page").press("Enter")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 310")
    expect(_tile(page, FIRST)).to_have_count(0)
    assert len(world.sent) == 2


# --- States and the note -----------------------------------------------------------------


def test_the_keepers_states(page: Page) -> None:
    """Sketch X: no kept photo in the library, then filters that match nothing."""
    photos = [_photo(1), _photo(2, mark="set_aside")]
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), photos))
    _open(page, world)
    grid = _grid(page)
    assert texts_of(grid) == ["Keepers", "Wedding copy", NONE_KEPT, COME_HERE, "Go through bursts"]
    link = grid.get_by_role("link", name="Go through bursts")
    expect(link).to_have_attribute("href", "#/bursts")
    # A neutral link, not the Holding area's set-aside one, with the same look.
    expect(link).not_to_have_class(re.compile(r"set-aside"))
    ink = page.evaluate("getComputedStyle(document.body).color")
    assert (css_of(link, "color"), css_of(link, "fontWeight")) == (ink, "700")
    assert css_of(link, "alignSelf") != "auto"  # Chromium names flex-start "flow-start"
    expect(_tiles(page)).to_have_count(0)
    expect(_count_line(page)).to_have_count(0)
    assert texts_of(card_titled(page, "Selected photo")) == ["Selected photo", CHOOSE]
    expect(page.locator(".hints")).to_be_hidden()
    expect(_pill(page)).to_have_text("Keepers 0 photos")
    page.keyboard.press("x")
    round_trip(page)
    assert world.sent == []
    shoot(page, "keepers-none")

    link.click()
    expect(page).to_have_url(re.compile(r"#/bursts$"))


def test_a_library_without_photos(page: Page) -> None:
    _open(page, PhotoWorld(page, (a_library(2, "Wedding copy", photos=0), [])))
    expect(_grid(page).locator(".nothing")).to_have_text(NONE_KEPT)
    expect(_grid(page).get_by_role("link", name="Go through bursts")).to_be_visible()


def test_the_lightroom_note(page: Page) -> None:
    _open(page, PhotoWorld(page, _wedding()))
    note = card_titled(page, NOTE_TITLE)
    assert texts_of(note) == [NOTE_TITLE, NOTE]
    expect(note.get_by_role("heading", level=2)).to_have_text(NOTE_TITLE)
    expect(note.locator("a, button")).to_have_count(0)


# --- Filters -----------------------------------------------------------------------------


def _filter_world(page: Page) -> PhotoWorld:
    """A first library with nothing kept; the second with 312 photos in June 2024 (78 kept),
    24 in July (6 kept, from an iPhone; the others half without a camera) and 4 with no date
    (1 kept)."""
    june = [_photo(n, mark="keep" if n % 4 == 0 else "none") for n in range(1, 313)]
    july = [
        _photo(
            n,
            taken_at=f"2024-07-0{1 + n % 9} 10:00:{n % 60:02d}.000",
            camera=None if n % 2 else "iPhone 15",
            mark="keep" if n % 4 == 0 else "set_aside",
        )
        for n in range(313, 337)
    ]
    undated = [
        _photo(n, taken_at=None, mark="keep" if n % 4 == 0 else "none") for n in range(337, 341)
    ]
    return PhotoWorld(
        page,
        (a_library(1, "2023"), [_photo(n) for n in range(5001, 5011)]),
        (a_library(2, "Wedding copy"), june + july + undated),
    )


def _options(select: Locator) -> list[str]:
    return [str(text).strip() for text in select.locator("option").all_inner_texts()]


def test_keepers_filters(page: Page) -> None:
    """When and Camera count kept photos only (photo-filters?show=keep); nothing that matches
    says so."""
    world = _filter_world(page)
    _open(page, world)
    expect(_grid(page).locator(".nothing")).to_have_text(NONE_KEPT)
    expect(_pill(page)).to_have_text("Keepers 0 photos")
    library = page.get_by_label("Library", exact=True)
    when, camera = (page.get_by_label(name, exact=True) for name in ("When", "Camera"))
    assert _options(library) == ["2023", "Wedding copy"]
    library.select_option(label="Wedding copy")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}85 of 85")
    expect(_pill(page)).to_have_text("Keepers 85 photos")
    expect(when.locator("option")).to_have_count(4)
    assert _options(when) == ["Any time", "June 2024 (78)", "July 2024 (6)", "No date (1)"]
    assert _options(camera) == ["Any camera", "FUJIFILM X-T5 (79)", "iPhone 15 (6)"]
    labels = page.locator("main .filters label")
    expect(labels).to_have_text(["Library", "When", "Camera", "Stars"])
    shoot(page, "keepers-filters")

    when.select_option(label="July 2024 (6)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}6 of 6")
    assert _queries(world)[-1] == {
        "library": "2",
        "show": "keep",
        "month": "2024-07",
        "limit": "120",
    }
    camera.select_option(label="FUJIFILM X-T5 (79)")
    expect(_grid(page).locator(".nothing")).to_have_text(NOTHING)
    expect(_grid(page).get_by_role("link")).to_have_count(0)
    expect(_tiles(page)).to_have_count(0)
    expect(when.locator("option:checked")).to_have_text("July 2024 (6)")
    shoot(page, "keepers-no-match")
    until(page, lambda: len(_filter_queries(world)) >= 2)
    assert {query["library"] for query in _filter_queries(world)} == {"1", "2"}
    assert all(query["show"] == "keep" for query in _filter_queries(world))


def test_keepers_filter_counts_follow_marks(page: Page) -> None:
    """Setting a keeper aside asks for the filters again (they count kept photos only); the
    choices made stay chosen."""
    world = _filter_world(page)
    _open(page, world)
    page.get_by_label("Library", exact=True).select_option(label="Wedding copy")
    when, camera = (page.get_by_label(name, exact=True) for name in ("When", "Camera"))
    expect(when.locator("option")).to_have_count(4)
    when.select_option(label="July 2024 (6)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}6 of 6")
    asked = len(world.filter_queries)
    page.keyboard.press("x")
    expect(page.locator(".toast")).to_have_text(re.compile(r"^Set aside "))
    expect(_pill(page)).to_have_text("Keepers 84 photos")
    until(page, lambda: len(world.filter_queries) > asked)
    assert _filter_queries(world)[-1] == {"library": "2", "show": "keep"}
    expect(when.locator("option:checked")).to_have_text("July 2024 (5)")
    assert _options(when) == ["Any time", "June 2024 (78)", "July 2024 (5)", "No date (1)"]
    assert _options(camera) == ["Any camera", "FUJIFILM X-T5 (79)", "iPhone 15 (5)"]
    expect(camera.locator("option:checked")).to_have_text("Any camera")


# --- Screenshots -------------------------------------------------------------------------


def test_screenshots_of_keepers(page: Page, problems: list[str]) -> None:
    """Every state of the screen, with the focus on a control reached with Tab. With
    CULLER_SHOTS set: 6 states, light and dark, 1440 and 1024 px wide."""
    world = PhotoWorld(page, _wedding())
    _open(page, world)
    _settled(page)
    _tab_to(page, _tile(page, FIRST + 1))
    _tiles_from_the_top(page)
    shoot(page, "keepers-page")

    _tile(page, FIRST + 3).click()
    page.keyboard.press("x")
    expect(_tile(page, FIRST + 3)).to_have_attribute("aria-label", "DSCF2045, set aside")
    expect(page.locator(".toast")).to_have_count(0, timeout=10_000)
    _settled(page)
    selected = card_titled(page, "Selected photo")
    _tab_to(page, selected.get_by_role("button", name="Keep", exact=True))
    _tiles_from_the_top(page)
    shoot(page, "keepers-set-aside")

    world = _filter_world(page)
    page.reload()
    expect(_grid(page).locator(".nothing")).to_have_text(NONE_KEPT)
    _settled(page)
    _tab_to(page, _grid(page).get_by_role("link", name="Go through bursts"))
    shoot(page, "keepers-none")

    page.get_by_label("Library", exact=True).select_option(label="Wedding copy")
    page.get_by_label("When", exact=True).select_option(label="June 2024 (78)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}78 of 78")
    _settled(page)
    _tab_to(page, page.get_by_label("When", exact=True))
    _tiles_from_the_top(page)
    shoot(page, "keepers-filters")

    page.get_by_label("When", exact=True).select_option(label="July 2024 (6)")
    page.get_by_label("Camera", exact=True).select_option(label="FUJIFILM X-T5 (79)")
    expect(_grid(page).locator(".nothing")).to_have_text(NOTHING)
    _settled(page)
    _tab_to(page, page.get_by_label("Camera", exact=True))
    shoot(page, "keepers-no-match")

    first, second = a_library(1, "2023"), a_library(2, "Wedding copy")
    world.libraries = [first, second]
    trip = [_photo(n, mark="keep", folder="Trip") for n in range(7001, 7011)]
    world.photos = {1: trip, 2: _wedding()[1]}
    page.reload()
    page.get_by_label("Library", exact=True).select_option(label="2023")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}10 of 10")
    _settled(page)
    _tab_to(page, page.get_by_label("Library", exact=True))
    shoot(page, "keepers-two-libraries")
    assert problems == []
