"""The arrow keys on the screens (6e Task 4; K7, K8, K16): Bursts and Copies move through the
pile or set, Soft goes Back and to the Next photo, Every photo and Keepers move through the
grid. A held arrow asks for one preview, where it rests. With made-up servers."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.browser.helpers import (
    a_library,
    focus_by_keyboard,
    listen,
    requests_from_now,
    round_trip,
    until,
)
from tests.browser.holding_helpers import open_holding
from tests.browser.test_bursts import PileWorld
from tests.browser.test_bursts import _reference_world as _bursts_world
from tests.browser.test_copies_screen import CopyWorld
from tests.browser.test_copies_screen import _reference_world as _copies_world
from tests.browser.test_every_photo import PhotoWorld, _photo
from tests.browser.test_soft import SoftWorld
from tests.browser.test_soft import _reference_world as _soft_world

pytestmark = pytest.mark.browser

Json = dict[str, Any]
ARROWS: Final = ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown")

# Presses `key` as many times as asked, in the page and in one go: no time passes between the
# presses, so an arrow can never have rested in between.
PRESS: Final = """([key, times]) => {
  for (let i = 0; i < times; i += 1) {
    const target = document.activeElement ?? document.body;
    target.dispatchEvent(new KeyboardEvent("keydown", { key, code: key, bubbles: true,
      cancelable: true }));
    target.dispatchEvent(new KeyboardEvent("keyup", { key, code: key, bubbles: true,
      cancelable: true }));
  }
}"""

# ArrowRight held: a keydown every 30 ms for 2 s, all but the first a repeat, then its keyup.
# The page's own timers run in the order they are due, so the arrow's 200 ms rest never comes
# while it is held, however slow the computer.
HOLD: Final = """async ([key, ms]) => {
  const target = () => document.activeElement ?? document.body;
  for (let i = 0; i * 30 < ms; i += 1) {
    target().dispatchEvent(new KeyboardEvent("keydown", { key, code: key, bubbles: true,
      cancelable: true, repeat: i > 0 }));
    await new Promise((done) => setTimeout(done, 30));
  }
  target().dispatchEvent(new KeyboardEvent("keyup", { key, code: key, bubbles: true }));
}"""

# Whether the last key was let do what it does (nothing called preventDefault on it).
WATCH_KEYS: Final = """() => {
  if (!window.prevented) {
    window.addEventListener("keydown", (event) => window.prevented.push(event.defaultPrevented));
  }
  window.prevented = [];
}"""

# Whether the selected tile is inside what its list shows.
IN_VIEW: Final = """(id) => {
  const tile = document.getElementById(id).getBoundingClientRect();
  const list = document.querySelector("main .photo-tiles").getBoundingClientRect();
  return tile.top >= list.top - 1 && tile.bottom <= list.bottom + 1;
}"""

# The number of tiles in the first row, as laid out.
ROW: Final = """() => {
  const tiles = [...document.querySelectorAll("main .photo-tiles > li")];
  return tiles.filter((one) => one.offsetTop === tiles[0].offsetTop).length;
}"""


def _press(page: Page, key: str, times: int = 1) -> None:
    page.evaluate(PRESS, [key, times])


def _big_alt(page: Page) -> str:
    return str(page.locator("main .pile-photo .photo-frame img").get_attribute("alt"))


def _said_since(said: Callable[[], list[str]], before: int) -> list[str]:
    return said()[before:]


# --- Bursts and Copies: the shot or copy before or after ----------------------------------


def test_arrows_on_bursts(page: Page) -> None:
    """← → move the shot on show in the shots card's order, without wrapping round. The preview
    and the details are asked for once the arrow rests: two arrows in a row ask for nothing for
    the shot passed by. With the focus on a shot it moves along; elsewhere the move is said."""
    world = PileWorld(page, *_bursts_world())
    world.open()
    shown = page.locator("main .pile-photo .reason b")
    expect(shown).to_have_text("DSCF2042")
    until(page, lambda: 2042 in world.previews)
    asked = requests_from_now(page)
    said = listen(page)

    _press(page, "ArrowRight", 2)  # past DSCF2041, to DSCF2043
    expect(shown).to_have_text("DSCF2043")
    expect(page.locator("#shot-2043")).to_have_attribute("aria-pressed", "true")
    until(page, lambda: 2043 in world.previews and "/api/photos/2043" in asked())
    expect(page.locator("main .pile-photo .photo-frame img")).to_have_attribute(
        "src", "/api/photos/2043/preview"
    )
    assert 2041 not in world.previews
    assert not [one for one in asked() if one.startswith("/api/photos/2041")]
    assert said()[-1] == "DSCF2043. 3 of 3."

    before = len(said())
    page.keyboard.press("ArrowRight")  # the last shot: no wrapping round
    round_trip(page)
    expect(shown).to_have_text("DSCF2043")
    assert _said_since(said, before) == []

    page.keyboard.press("ArrowLeft")
    expect(shown).to_have_text("DSCF2041")
    expect(page.locator("#shot-2041")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#shot-2043")).to_have_attribute("aria-pressed", "false")
    until(page, lambda: _said_since(said, before) == [f"{_big_alt(page)}. 2 of 3."])
    assert _big_alt(page) == "DSCF2041"

    page.keyboard.press("ArrowLeft")
    expect(shown).to_have_text("DSCF2042")
    until(page, lambda: said()[-1] == "DSCF2042, our pick. 1 of 3.")
    before = len(said())
    page.keyboard.press("ArrowLeft")  # the first shot
    round_trip(page)
    expect(shown).to_have_text("DSCF2042")

    focus_by_keyboard(page, page.locator("#shot-2042"))
    page.keyboard.press("ArrowRight")
    expect(page.locator("#shot-2041")).to_be_focused()
    expect(shown).to_have_text("DSCF2041")
    round_trip(page)
    assert _said_since(said, before) == []  # the focused shot says its own name
    assert world.sent == []


def test_arrows_on_copies(page: Page) -> None:
    """← → the copy before or after, as a press on its row shows it: the copy, its preview once
    the arrow rests, the focus moving along or the move said."""
    world = CopyWorld(page, *_copies_world())
    world.open()
    expect(page.locator("#copy-2042")).to_have_attribute("aria-pressed", "true")
    said = listen(page)

    page.keyboard.press("ArrowLeft")  # our pick is the first: nothing before it
    round_trip(page)
    expect(page.locator("#copy-2042")).to_have_attribute("aria-pressed", "true")
    assert said() == []

    page.keyboard.press("ArrowRight")
    expect(page.locator("#copy-2043")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#copy-2042")).to_have_attribute("aria-pressed", "false")
    until(page, lambda: 2043 in world.previews)
    alt = _big_alt(page)
    assert alt.startswith("DSCF2042.JPG in 2024/Wedding")
    until(page, lambda: said() == [f"{alt}. 2 of 3."])

    page.keyboard.press("ArrowRight")
    expect(page.locator("#copy-2044")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("ArrowRight")  # the last: no wrapping round
    round_trip(page)
    expect(page.locator("#copy-2044")).to_have_attribute("aria-pressed", "true")
    until(page, lambda: len(said()) == 2)
    assert said()[1].endswith(". 3 of 3.")

    focus_by_keyboard(page, page.locator("#copy-2044"))
    page.keyboard.press("ArrowLeft")
    expect(page.locator("#copy-2043")).to_be_focused()
    expect(page.locator("#copy-2043")).to_have_attribute("aria-pressed", "true")
    round_trip(page)
    assert len(said()) == 2
    assert world.sent == []


# --- Soft: Back and Next photo ------------------------------------------------------------


def _soft_move(page: Page, world: SoftWorld, move: Callable[[], None]) -> tuple[list[str], str]:
    """What `move` asks for, and what is said, from the first soft photo to the second."""
    world.open()
    shown = page.locator("main .pile-photo .reason b")
    expect(shown).to_have_text("DSCF2041")
    round_trip(page)
    asked = requests_from_now(page)
    said = listen(page)
    move()
    expect(shown).to_have_text("DSCF3002")
    until(page, lambda: len(said()) == 1 and "/api/photos/4100/preview" in asked())  # the next
    round_trip(page)
    return sorted(asked()), said()[0]


def test_arrows_on_soft(page: Page) -> None:
    """→ is Next photo and ← is Back: the same requests and the same words as the buttons."""
    world = SoftWorld(page, *_soft_world())
    by_key = _soft_move(page, world, lambda: page.keyboard.press("ArrowRight"))
    page.goto("about:blank")
    by_button = _soft_move(
        page, world, lambda: page.get_by_role("button", name="Next photo", exact=True).click()
    )
    assert by_key == by_button
    assert by_key[1].startswith("13 of 310. ")

    page.evaluate("window.said = []")  # still listening, since _soft_move

    def said() -> list[str]:
        return list(page.evaluate("window.said"))

    page.keyboard.press("ArrowLeft")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF2041")
    until(page, lambda: len(said()) == 1)
    back_by_key = said()[0]
    # Not a click: a second click there this soon would be taken for a double click (press.js).
    page.get_by_role("button", name="Next photo", exact=True).press("Enter")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF3002")
    page.get_by_role("button", name="Back", exact=True).click()
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF2041")
    until(page, lambda: len(said()) == 3)
    assert said()[2] == back_by_key
    assert back_by_key.startswith("12 of 310. ")

    page.keyboard.press("ArrowLeft")  # nothing before the first: as Back, which isn't there
    round_trip(page)
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF2041")
    assert world.sent == []


# --- Every photo and Keepers: the grid ----------------------------------------------------


def _grid(page: Page, screen: str, n: int = 120) -> PhotoWorld:
    mark = "keep" if screen == "keepers" else "none"
    photos = [_photo(photo_id, mark=mark) for photo_id in range(1, n + 1)]
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), photos))
    world.open(screen)
    expect(page.locator("main .page-count")).to_have_count(1)
    expect(_tile(page, 1)).to_have_attribute("aria-pressed", "true")
    return world


def _tile(page: Page, photo_id: int) -> Locator:
    return page.locator(f"#tile-{photo_id}")


def _selected(page: Page) -> list[str]:
    return [
        str(one.get_attribute("id"))
        for one in page.locator("main .photo-tile[aria-pressed='true']").all()
    ]


@pytest.mark.parametrize("width", [1440, 1024])
@pytest.mark.parametrize("screen", ["photos", "keepers"])
def test_arrows_in_the_grid(page: Page, screen: str, width: int) -> None:
    """← → by one tile, ↑ ↓ by a row as it is laid out; nothing before the page's first photo or
    after its last, and no page turn. The tile moved to is scrolled into view; the move is said
    when the focus isn't on the tile, and the focus moves along when it is."""
    page.set_viewport_size({"width": width, "height": 900})
    world = _grid(page, screen)
    row = int(page.evaluate(ROW))
    assert 2 <= row < 120
    pages = len(world.listed)
    said = listen(page)
    kept = ", kept" if screen == "keepers" else ""

    for key in ("ArrowLeft", "ArrowUp"):  # the first photo: nothing before it
        page.keyboard.press(key)
    round_trip(page)
    assert _selected(page) == ["tile-1"]
    assert said() == []

    def assert_selected(photo_id: int) -> None:
        expect(_tile(page, photo_id)).to_have_attribute("aria-pressed", "true")

    page.keyboard.press("ArrowRight")
    assert_selected(2)
    expect(page.locator("main .selected-name")).to_have_text("DSCF0002.JPG")
    until(page, lambda: said() == [f"DSCF0002.JPG{kept}. 2 of 120."])
    page.keyboard.press("ArrowDown")
    assert_selected(2 + row)
    page.keyboard.press("ArrowUp")
    assert_selected(2)
    page.keyboard.press("ArrowLeft")
    assert_selected(1)
    assert _selected(page) == ["tile-1"]

    for _ in range(120 // row + 1):  # down to the last row, and once more
        page.keyboard.press("ArrowDown")
    last_row = 1 + (119 // row) * row
    assert_selected(last_row)
    assert page.evaluate(IN_VIEW, f"tile-{last_row}")
    assert page.locator("main .photo-tiles").evaluate("(list) => list.scrollTop") > 0

    _tile(page, 120).click()  # the page's last photo
    assert_selected(120)
    expect(_tile(page, 120)).to_be_focused()
    for key in ("ArrowRight", "ArrowDown"):
        page.keyboard.press(key)
    round_trip(page)
    assert _selected(page) == ["tile-120"]
    expect(_tile(page, 120)).to_be_focused()

    before = len(said())
    page.keyboard.press("ArrowUp")
    assert_selected(120 - row)
    expect(_tile(page, 120 - row)).to_be_focused()
    assert page.evaluate(IN_VIEW, f"tile-{120 - row}")
    page.keyboard.press("ArrowLeft")
    expect(_tile(page, 119 - row)).to_be_focused()
    round_trip(page)
    assert said()[before:] == []  # the focused tile says its own name
    assert len(world.listed) == pages  # no page turn
    assert world.sent == []


def test_a_held_arrow_asks_for_one_preview(page: Page) -> None:
    """Review Focus 4: ArrowRight held for 2 s on a page of 120 tiles moves the selection along,
    then asks for one preview and one photo's details, those of where it rests; the tile list is
    the same element, and no page is asked for."""
    world = _grid(page, "photos")
    until(page, lambda: 1 in world.details and 1 in world.previews)
    page.evaluate("window.tiles = document.querySelector('main .photo-tiles')")
    pages, details, previews = len(world.listed), len(world.details), len(world.previews)

    page.evaluate(HOLD, ["ArrowRight", 2000])
    [selected] = _selected(page)
    rest = int(selected.removeprefix("tile-"))
    assert rest > 20  # it moved on while held
    until(page, lambda: rest in world.details and rest in world.previews)
    page.wait_for_timeout(400)  # longer than the rest: nothing else comes
    round_trip(page)
    assert world.details[details:] == [rest]
    assert world.previews[previews:] == [rest]
    assert len(world.listed) == pages
    assert page.evaluate("window.tiles === document.querySelector('main .photo-tiles')")
    assert _selected(page) == [f"tile-{rest}"]


def test_arrows_in_a_select_are_the_selects(page: Page) -> None:
    """In the Filters' selects the arrows are the select's own: the selection stays."""
    _grid(page, "photos", n=30)
    _tile(page, 3).click()
    expect(_tile(page, 3)).to_have_attribute("aria-pressed", "true")
    page.locator("#filter-when").focus()
    for key in ("ArrowLeft", "ArrowRight", "ArrowDown", "ArrowUp"):
        page.keyboard.press(key)
    round_trip(page)
    expect(_tile(page, 3)).to_have_attribute("aria-pressed", "true")
    assert _selected(page) == ["tile-3"]


def test_arrows_with_reduced_motion(page: Page) -> None:
    """With less motion asked for nothing animates when an arrow moves, and the tile is in view
    at once: no smooth scrolling."""
    page.emulate_media(reduced_motion="reduce")
    page.set_viewport_size({"width": 1024, "height": 900})
    _grid(page, "photos")
    row = int(page.evaluate(ROW))
    moved = page.evaluate(
        """(row) => {
          const arrow = (key) => {
            const target = document.activeElement ?? document.body;
            target.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true,
              cancelable: true }));
          };
          for (let i = 0; i < 100 / row; i += 1) arrow("ArrowDown");
          const tile = document.querySelector("main .photo-tile[aria-pressed='true']");
          const box = tile.getBoundingClientRect();
          const list = document.querySelector("main .photo-tiles").getBoundingClientRect();
          return {
            id: tile.id,
            inView: box.top >= list.top - 1 && box.bottom <= list.bottom + 1,
            animations: document.getAnimations().length,
          };
        }""",
        row,
    )
    assert moved["id"] != "tile-1"
    assert moved["inView"], "scrolled into view at once"
    assert moved["animations"] == 0

    world = PileWorld(page, *_bursts_world())
    world.open()
    _press(page, "ArrowRight")
    expect(page.locator("#shot-2041")).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("document.getAnimations().length") == 0


# --- Screens without arrows ---------------------------------------------------------------


def _no_arrows(page: Page) -> None:
    page.evaluate(WATCH_KEYS)
    asked = requests_from_now(page)
    for key in ARROWS:
        page.keyboard.press(key)
    round_trip(page)
    assert [one for one in asked() if one != "/api/preferences"] == []
    assert page.evaluate("window.prevented") == [False] * len(ARROWS)  # the page's to scroll


def test_no_arrows_on_holding_and_home(page: Page) -> None:
    """The Holding area and Home have no arrow keys: nothing is asked for, and the arrows are
    left to the page, which scrolls as usual."""
    open_holding(page)
    _no_arrows(page)

    world = PileWorld(page, *_bursts_world())
    world.open("home")
    round_trip(page)
    _no_arrows(page)
    assert world.sent == []
