"""U and stars on the screens (6e Task 3; K11, K12, K15 to K20; sketch AC): the Stars row with
"Clear mark", 1 to 5 and U, the stars in names, and the Stars filter, with made-up servers. A
real library is in test_stars_real.py."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Locator, Page, Request, Route, expect

from tests.browser.helpers import (
    a_library,
    card_titled,
    focus_by_keyboard,
    listen,
    only_failed_requests,
    round_trip,
    until,
)
from tests.browser.shots import shoot
from tests.browser.test_bursts import PileWorld
from tests.browser.test_bursts import _reference_world as _bursts_world
from tests.browser.test_copies_screen import CopyWorld
from tests.browser.test_copies_screen import _reference_world as _copies_world
from tests.browser.test_every_photo import PhotoWorld, _photo
from tests.browser.test_soft import SoftWorld
from tests.browser.test_soft import _reference_world as _soft_world

pytestmark = pytest.mark.browser

Json = dict[str, Any]
FOCUSED: Final = """() => {
  const css = getComputedStyle(document.activeElement);
  return [css.outlineStyle, css.outlineWidth, css.outlineOffset];
}"""
SCROLLS: Final = "document.documentElement.scrollHeight > innerHeight"


@dataclass
class Screen:
    """A screen with a photo on show: its world, the photo's id and stem, and where its name is
    drawn."""

    name: str
    world: Any
    photo_id: int
    stem: str
    shown: Locator


def _bursts(page: Page, kept: bool = False) -> Screen:
    world = PileWorld(page, *_bursts_world())
    if kept:
        world.photos_of(155)[0]["mark"] = "keep"
    world.open()
    return Screen("bursts", world, 2042, "DSCF2042", page.locator("main .pile-photo .reason b"))


def _copies(page: Page, kept: bool = False) -> Screen:
    world = CopyWorld(page, *_copies_world())
    if kept:
        world.photos_of(1002)[0]["mark"] = "keep"
    world.open()
    return Screen("copies", world, 2042, "DSCF2042", page.locator("main .pile-photo .reason b"))


def _soft(page: Page, kept: bool = False) -> Screen:
    world = SoftWorld(page, *_soft_world())
    world.open()
    if kept:  # a kept soft photo isn't left: Back shows it again
        page.keyboard.press("p")
        expect(page.locator(".toast")).to_have_text("Kept DSCF2041")
        expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF3002")
        page.get_by_role("button", name="Back", exact=True).click()
        expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF2041")
        page.evaluate("document.querySelectorAll('.toast').forEach((t) => t.remove())")
    return Screen("soft", world, 2041, "DSCF2041", page.locator("main .pile-photo .reason b"))


def _grid_photos(mark: str) -> list[Json]:
    return [_photo(photo_id, mark=mark) for photo_id in range(2042, 2052)]


def _every_photo(page: Page, kept: bool = False) -> Screen:
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _grid_photos("none")))
    if kept:
        world.photos[2][0]["mark"] = "keep"
    world.open("photos")
    return Screen("photos", world, 2042, "DSCF2042", page.locator("main .selected-name"))


def _keepers(page: Page, kept: bool = True) -> Screen:
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _grid_photos("keep")))
    world.open("keepers")
    expect(page.locator("main .page-count")).to_have_count(1)
    return Screen("keepers", world, 2042, "DSCF2042", page.locator("main .selected-name"))


STARRED: Final = {"bursts": _bursts, "soft": _soft, "photos": _every_photo, "keepers": _keepers}
ALL: Final = {**STARRED, "copies": _copies}


def _posts(page: Page) -> list[tuple[str, Json]]:
    """Every POST the page sends from now on: (path, body)."""
    sent: list[tuple[str, Json]] = []

    def seen(request: Request) -> None:
        if request.method == "POST":
            sent.append((urlparse(request.url).path, request.post_data_json or {}))

    page.on("request", seen)
    return sent


def _toast(page: Page) -> Locator:
    return page.locator(".toast")


def _clear_toasts(page: Page) -> None:
    page.evaluate("document.querySelectorAll('.toast').forEach((t) => t.remove())")


def _star(page: Page, n: int) -> Locator:
    return page.locator(f"#stars-{n}")


def _filled(page: Page) -> list[bool]:
    return ["filled" in str(_star(page, n).get_attribute("class")).split() for n in range(1, 6)]


def _pressed(page: Page) -> list[str | None]:
    return [_star(page, n).get_attribute("aria-pressed") for n in range(1, 6)]


def _rate(photo_id: int, rating: int) -> tuple[str, Json]:
    return ("/api/photos/rate", {"photo_ids": [photo_id], "rating": rating})


# --- The Stars row ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", list(STARRED))
def test_stars_by_key_and_button(page: Page, name: str) -> None:
    """K12, K16, K19, K20: 4 gives four stars, 4 again none; the photo stays on show; a star
    button sends what its key sends."""
    screen = STARRED[name](page)
    sent = _posts(page)
    said = listen(page)
    row = page.get_by_role("group", name="Stars", exact=True)
    expect(row.get_by_role("button")).to_have_count(5)
    expect(_star(page, 1)).to_have_attribute("aria-label", "1 star")
    expect(_star(page, 4)).to_have_attribute("aria-label", "4 stars")
    assert _pressed(page) == ["false"] * 5

    page.keyboard.press("4")
    expect(_toast(page)).to_have_text(f"4 stars for {screen.stem}")
    assert sent == [_rate(screen.photo_id, 4)]
    expect(_star(page, 4)).to_have_attribute("aria-pressed", "true")
    assert _filled(page) == [True, True, True, True, False]
    assert _pressed(page) == ["false", "false", "false", "true", "false"]
    expect(screen.shown).to_contain_text(screen.stem)
    until(page, lambda: f"4 stars for {screen.stem}" in said())

    _clear_toasts(page)
    page.keyboard.press("4")  # the same number again: none
    expect(_toast(page)).to_have_text(f"No stars for {screen.stem}")
    assert sent[-1] == _rate(screen.photo_id, 0)
    assert _filled(page) == [False] * 5
    assert _pressed(page) == ["false"] * 5
    expect(screen.shown).to_contain_text(screen.stem)

    # The button and its key: the same request.
    _clear_toasts(page)
    _star(page, 2).click()
    expect(_toast(page)).to_have_text(f"2 stars for {screen.stem}")
    _clear_toasts(page)
    page.keyboard.press("1")
    expect(_toast(page)).to_have_text(f"1 star for {screen.stem}")
    _clear_toasts(page)
    page.keyboard.press("2")
    expect(_toast(page)).to_have_text(f"2 stars for {screen.stem}")
    assert sent[2:] == [_rate(screen.photo_id, 2), _rate(screen.photo_id, 1),
                        _rate(screen.photo_id, 2)]  # fmt: skip
    expect(screen.shown).to_contain_text(screen.stem)


@pytest.mark.parametrize("name", list(ALL))
def test_u_clears_the_mark(page: Page, name: str) -> None:
    """K11: U and "Clear mark" send `none` for the photo on show, which stays on show; with no
    mark, nothing is sent or said, and "Clear mark" is off."""
    screen = ALL[name](page, kept=True)
    clear = page.locator("#clear-mark")
    expect(clear).to_have_text("Clear mark")
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    sent = _posts(page)
    said = listen(page)

    page.keyboard.press("u")
    expect(_toast(page)).to_have_text(f"Cleared the mark on {screen.stem}")
    assert sent == [("/api/photos/mark", {"photo_ids": [screen.photo_id], "mark": "none"})]
    until(page, lambda: f"Cleared the mark on {screen.stem}" in said())
    expect(screen.shown).to_contain_text(screen.stem)
    expect(clear).to_have_attribute("aria-disabled", "true")
    expect(page.locator("main .pill-mark")).to_have_count(0)

    # No mark: nothing is sent, nothing is said.
    _clear_toasts(page)
    before = len(said())
    page.keyboard.press("u")
    clear.dispatch_event("click")  # off, but a click still reaches it
    round_trip(page)
    page.wait_for_timeout(200)
    round_trip(page)
    assert len(sent) == 1
    expect(_toast(page)).to_have_count(0)
    assert len(said()) == before

    # "Clear mark" sends what U sends.
    page.keyboard.press("p")
    if name in ("bursts", "copies", "soft"):  # P went on to another one: back to this one
        if name == "soft":
            expect(screen.shown).not_to_contain_text(screen.stem)
            page.get_by_role("button", name="Back", exact=True).click()
        elif name == "bursts":
            page.locator(f"#shot-{screen.photo_id}").click()
        else:
            page.locator(f"#copy-{screen.photo_id}").click()
    expect(screen.shown).to_contain_text(screen.stem)
    expect(clear).not_to_have_attribute("aria-disabled", "true")
    _clear_toasts(page)
    clear.click()
    expect(_toast(page)).to_have_text(f"Cleared the mark on {screen.stem}")
    assert sent[-1] == ("/api/photos/mark", {"photo_ids": [screen.photo_id], "mark": "none"})
    expect(screen.shown).to_contain_text(screen.stem)
    expect(clear).to_have_attribute("aria-disabled", "true")


def test_copies_has_no_stars(page: Page) -> None:
    """Question 9: copies are the same bytes; Copies has "Clear mark" alone."""
    screen = _copies(page, kept=True)
    sent = _posts(page)
    expect(page.get_by_role("group", name="Stars")).to_have_count(0)
    expect(page.locator("[id^=stars-]")).to_have_count(0)
    for key in "12345":
        page.keyboard.press(key)
    round_trip(page)
    assert sent == []
    page.keyboard.press("u")
    expect(_toast(page)).to_have_text(f"Cleared the mark on {screen.stem}")
    assert sent == [("/api/photos/mark", {"photo_ids": [2042], "mark": "none"})]


@pytest.mark.parametrize("name", ["bursts", "photos"])
def test_one_at_a_time(page: Page, name: str) -> None:
    """Review Focus 3, U10: P then 4 while the mark is on its way: never two at once; 4 is
    dropped as a second decision is."""
    STARRED[name](page)
    sent = _posts(page)
    held: list[Route] = []
    page.route("**/api/photos/mark", lambda route: held.append(route))
    page.keyboard.press("p")
    until(page, lambda: len(held) == 1)
    page.keyboard.press("4")
    page.keyboard.press("u")
    page.wait_for_timeout(300)
    round_trip(page)
    assert [path for path, _ in sent] == ["/api/photos/mark"]
    held[0].fallback()
    expect(_toast(page)).to_have_text(re.compile(r"^Kept "))
    page.wait_for_timeout(300)
    round_trip(page)
    assert [path for path, _ in sent] == ["/api/photos/mark"]


# --- Stars in names --------------------------------------------------------------------------


def test_stars_in_names(page: Page) -> None:
    """Sketch AC: a tile says its stars in its name; the viewer's strip says them."""
    _every_photo(page, kept=True)
    page.keyboard.press("4")
    expect(_toast(page)).to_have_text("4 stars for DSCF2042")
    expect(page.locator("#tile-2042")).to_have_attribute("aria-label", "DSCF2042, kept, 4 stars")
    expect(page.locator("#tile-2043")).to_have_attribute("aria-label", "DSCF2043")
    page.get_by_role("button", name="Full screen", exact=True).click()
    line = page.locator("dialog.viewer .viewer-line")
    expect(line.locator(".viewer-stars")).to_have_text("4 stars")
    page.keyboard.press("Escape")
    expect(page.locator("dialog.viewer")).to_have_count(0)
    page.keyboard.press("1")
    expect(page.locator("#tile-2042")).to_have_attribute("aria-label", "DSCF2042, kept, 1 star")


def test_stars_in_the_shots_names(page: Page) -> None:
    """Bursts' shots say their stars too (buttonName)."""
    _bursts(page)
    page.keyboard.press("3")
    expect(_toast(page)).to_have_text("3 stars for DSCF2042")
    expect(page.locator("#shot-2042")).to_have_attribute(
        "aria-label", "2042, Our pick, DSCF2042, 3 stars"
    )


# --- The Stars filter ------------------------------------------------------------------------


def _stars_world(page: Page, mark: str = "none") -> PhotoWorld:
    ratings = [5, 5, 4, 4, 4, 3, 1, 0, 0, 0]
    photos = [
        _photo(photo_id, mark=mark, rating=rating)
        for photo_id, rating in zip(range(2042, 2052), ratings, strict=True)
    ]
    return PhotoWorld(page, (a_library(2, "Wedding copy"), photos))


@pytest.mark.parametrize("screen", ["photos", "keepers"])
def test_the_stars_filter(page: Page, screen: str) -> None:
    """K18, sketch AC: the choices with their counts; a choice starts at page 1 and says how
    many photos there are."""
    world = _stars_world(page, mark="keep" if screen == "keepers" else "none")
    world.open(screen)
    expect(page.locator("main .page-count")).to_have_count(1)
    select = page.get_by_role("combobox", name="Stars", exact=True)
    expect(select.locator("option")).to_have_text(
        [
            "Any stars",
            "5 stars (2)",
            "4 stars or more (5)",
            "3 stars or more (6)",
            "2 stars or more (6)",
            "1 star or more (7)",
            "No stars (3)",
        ]
    )
    labels = [page.locator(".filter label").nth(n).inner_text() for n in range(3)]
    assert labels[1:3] == ["Camera", "Stars"]
    said = listen(page)
    select.select_option(label="4 stars or more (5)")
    expect(page.locator("main .photo-tile")).to_have_count(5)
    until(page, lambda: "5 photos" in said())
    asked = parse_qs(world.listed[-1].partition("?")[2])
    assert asked["stars"] == ["4"] and "after" not in asked
    select.select_option(label="No stars (3)")
    expect(page.locator("main .photo-tile")).to_have_count(3)
    assert parse_qs(world.listed[-1].partition("?")[2])["stars"] == ["0"]
    select.select_option(label="Any stars")
    expect(page.locator("main .photo-tile")).to_have_count(10)
    assert "stars" not in parse_qs(world.listed[-1].partition("?")[2])


@pytest.mark.parametrize("screen", ["photos", "keepers"])
def test_the_stars_filter_counts_follow_a_rating(page: Page, screen: str) -> None:
    """A rating changes the Stars filter's counts: 5 stars for a photo with 3, and "5 stars"
    goes from 2 to 3."""
    world = _stars_world(page, mark="keep" if screen == "keepers" else "none")
    world.open(screen)
    expect(page.locator("main .page-count")).to_have_count(1)
    select = page.get_by_role("combobox", name="Stars", exact=True)
    expect(select.locator("option").nth(1)).to_have_text("5 stars (2)")
    page.locator("#tile-2047").click()
    expect(page.locator("main .selected-name")).to_have_text("DSCF2047.JPG")
    page.keyboard.press("5")
    expect(_toast(page)).to_have_text("5 stars for DSCF2047")
    expect(select.locator("option").nth(1)).to_have_text("5 stars (3)")
    expect(select.locator("option").nth(3)).to_have_text("3 stars or more (6)")


def test_the_fake_takes_the_stars_filter(page: Page, problems: list[str]) -> None:
    """PhotoWorld refuses a Stars value the server refuses."""
    world = _stars_world(page)
    world.open("photos")
    answer = """async (path) => (await fetch(path)).status"""
    for value, status in (("5", 200), ("0", 200), ("6", 422), ("-1", 422), ("x", 422)):
        assert page.evaluate(answer, f"/api/libraries/2/photos?stars={value}") == status
    only_failed_requests(problems)  # the 422s


# --- Keys ------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["bursts", "soft", "photos"])
def test_a_held_digit_is_one_press(page: Page, name: str) -> None:
    """K6, U10: a held 3 is one press."""
    screen = STARRED[name](page)
    sent = _posts(page)
    for _ in range(5):
        page.keyboard.down("3")
    page.keyboard.up("3")
    expect(_toast(page)).to_have_text(f"3 stars for {screen.stem}")
    page.wait_for_timeout(300)
    round_trip(page)
    assert sent == [_rate(screen.photo_id, 3)]


@pytest.mark.parametrize("name", list(ALL))
def test_the_hints_say_u_and_stars(page: Page, name: str) -> None:
    """K15: "U clear" after X everywhere with P; "1 to 5 stars" where there are stars."""
    ALL[name](page)
    keys = page.locator(".hints .hints-long b")
    if name == "copies":
        expect(keys).to_have_text(["P", "X", "U", "A"])
    elif name == "bursts":
        expect(keys).to_have_text(["P", "X", "U", "1\N{EN DASH}5", "A", "S"])
    elif name == "soft":
        expect(keys).to_have_text(["P", "X", "U", "1\N{EN DASH}5", "S"])
    else:
        expect(keys).to_have_text(["P", "X", "U", "1\N{EN DASH}5"])
    expect(page.locator(".hints .hints-long")).to_contain_text("U clear")
    if name != "copies":
        expect(page.locator(".hints .hints-long")).to_contain_text("1\N{EN DASH}5 stars")


# --- Layout ----------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["bursts", "soft"])
def test_the_row_at_1440_and_1024(page: Page, name: str) -> None:
    """§11: 40 px targets; Bursts and Soft still fit 1440 x 900; the ring shows on a star; the
    row sits under Keep and Set aside, in the Decide card."""
    page.set_viewport_size({"width": 1440, "height": 900})
    STARRED[name](page)
    assert page.evaluate(SCROLLS) is False
    decide = card_titled(page, "Decide")
    expect(decide.get_by_role("group", name="Stars")).to_have_count(1)
    expect(decide.locator("#clear-mark")).to_have_count(1)
    pair = decide.locator(".decide-pair").bounding_box()
    row = decide.locator(".stars-row").bounding_box()
    assert pair is not None and row is not None and row["y"] >= pair["y"] + pair["height"]
    for width, height in ((1440, 900), (1024, 768)):
        page.set_viewport_size({"width": width, "height": height})
        for n in range(1, 6):
            box = _star(page, n).bounding_box()
            assert box is not None and box["height"] >= 40 and box["width"] >= 40
        focus_by_keyboard(page, _star(page, 3))
        assert page.evaluate(FOCUSED) == ["solid", "2px", "2px"]
    page.set_viewport_size({"width": 1440, "height": 900})
    assert page.evaluate(SCROLLS) is False


def test_the_row_on_every_photo(page: Page) -> None:
    """Sketch AC: above Keep and Set aside in the selected card."""
    _every_photo(page)
    card = card_titled(page, "Selected photo")
    row = card.locator(".stars-row").bounding_box()
    pair = card.locator(".decide-pair").bounding_box()
    assert row is not None and pair is not None and row["y"] + row["height"] <= pair["y"]


def test_clear_mark_on_copies_is_alone_on_the_right(page: Page) -> None:
    _copies(page)
    decide = card_titled(page, "Decide")
    clear = decide.locator("#clear-mark").bounding_box()
    pair = decide.locator(".decide-pair").bounding_box()
    assert clear is not None and pair is not None
    assert abs((clear["x"] + clear["width"]) - (pair["x"] + pair["width"])) <= 1


SCROLLBAR_RULE: Final = """() => [...document.styleSheets].flatMap((sheet) => [...sheet.cssRules])
  .filter((rule) => rule.selectorText === ".copy-list::-webkit-scrollbar")
  .map((rule) => rule.style.width)"""


def test_the_copies_list_shows_it_scrolls(page: Page) -> None:
    """At 1440 x 900 the Clear mark row leaves the list too short for three copies (sketch AC's
    row kept: three in a row would wrap at 1024). The page doesn't scroll; the list does, with
    its scrollbar always drawn (the test browser hides scrollbars, so the rule is checked), and
    the third copy can be scrolled fully into view inside it."""
    page.set_viewport_size({"width": 1440, "height": 900})
    _copies(page, kept=True)
    assert page.evaluate(SCROLLS) is False
    assert page.evaluate(SCROLLBAR_RULE) == ["var(--gap-6)"]
    copies = page.locator("main .copy-list")
    third = page.locator("main .copy-row").nth(2)
    third.scroll_into_view_if_needed()
    inside = copies.bounding_box()
    row = third.bounding_box()
    assert inside is not None and row is not None
    assert inside["y"] <= row["y"] and row["y"] + row["height"] <= inside["y"] + inside["height"]
    assert page.evaluate(SCROLLS) is False


# --- Screenshots (Task 7) --------------------------------------------------------------------


def _grid_with_stars(page: Page, screen: str) -> None:
    """Every photo or Keepers with twenty photos, some with stars; the keyboard focus moved by
    the down arrow from the first tile to the one below it, then kept with four stars."""
    mark = "keep" if screen == "keepers" else "none"
    ratings = [0, 2, 0, 5, 0, 1, 0, 3, 0, 0] * 2
    photos = [
        _photo(photo_id, mark=mark, rating=rating)
        for photo_id, rating in zip(range(2042, 2062), ratings, strict=True)
    ]
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), photos))
    world.open(screen)
    expect(page.locator("main .page-count")).to_have_count(1)
    row = page.evaluate(
        """() => {
      const tiles = [...document.querySelectorAll("main .photo-tile")];
      return tiles.filter((tile) => tile.offsetTop === tiles[0].offsetTop).length;
    }"""
    )
    focus_by_keyboard(page, page.locator("#tile-2042"))
    page.keyboard.press("ArrowDown")
    tile = page.locator(f"#tile-{2042 + row}")
    expect(tile).to_be_focused()
    expect(tile).to_have_attribute("aria-pressed", "true")
    if screen == "photos":
        page.keyboard.press("p")
        expect(_toast(page)).to_have_text(f"Kept DSCF{2042 + row}")
    page.keyboard.press("4")
    expect(_toast(page)).to_have_text(f"4 stars for DSCF{2042 + row}")
    _clear_toasts(page)
    expect(tile).to_be_focused()
    expect(page.get_by_role("combobox", name="Stars", exact=True)).to_be_visible()
    expect(_star(page, 4)).to_have_attribute("aria-pressed", "true")


def _shot_stars(page: Page, name: str) -> None:
    if name == "bursts-stars":
        _bursts(page)
        page.keyboard.press("3")
        expect(_toast(page)).to_have_text("3 stars for DSCF2042")
        _clear_toasts(page)
        focus_by_keyboard(page, _star(page, 3))
    elif name == "bursts-clear-mark":
        _bursts(page, kept=True)
        focus_by_keyboard(page, page.locator("#clear-mark"))
    elif name == "copies-clear-mark":
        _copies(page, kept=True)
        focus_by_keyboard(page, page.locator("#clear-mark"))
    elif name == "soft-stars":
        _soft(page)
        page.keyboard.press("4")
        expect(_toast(page)).to_have_text("4 stars for DSCF2041")
        _clear_toasts(page)
        focus_by_keyboard(page, _star(page, 4))
    else:
        _grid_with_stars(page, "keepers" if name == "keepers-stars" else "photos")


@pytest.mark.parametrize(
    "name",
    [
        "bursts-stars",
        "bursts-clear-mark",
        "copies-clear-mark",
        "soft-stars",
        "every-photo-stars",
        "keepers-stars",
    ],
)
def test_screenshots_of_stars(page: Page, name: str) -> None:
    """The Stars row and "Clear mark" (sketch AC), each with the keyboard focus on it, and the
    grid with the focus moved there by an arrow, light and dark, 1440 and 1024 px wide."""
    _shot_stars(page, name)
    shoot(page, name)
