"""The arrow keys on the screens (6e Task 4; K7, K8, K16): Bursts and Copies move through the
pile or set, Soft goes Back and to the Next photo, Every photo and Keepers move through the
grid. A held arrow asks for one preview, where it rests. With made-up servers."""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any, Final
from urllib.parse import urlparse

import pytest
from playwright.sync_api import Locator, Page, Request, expect

from tests.browser.helpers import (
    a_library,
    focus_by_keyboard,
    listen,
    only_failed_requests,
    requests_from_now,
    round_trip,
    until,
)
from tests.browser.hold_world import a_plan
from tests.browser.holding_helpers import (
    WEDDING,
    batch_rows,
    open_holding,
    set_aside_card,
    wedding_copy,
)
from tests.browser.shots import shoot
from tests.browser.test_bursts import PileWorld, _plain, _reference
from tests.browser.test_bursts import _reference_world as _bursts_world
from tests.browser.test_compare import _five
from tests.browser.test_copies_screen import CopyWorld
from tests.browser.test_copies_screen import _reference_world as _copies_world
from tests.browser.test_every_photo import PhotoWorld, _photo
from tests.browser.test_soft import SoftWorld
from tests.browser.test_soft import _reference_world as _soft_world
from tests.browser.test_stars import ALL, _bursts, _every_photo

pytestmark = pytest.mark.browser

Json = dict[str, Any]
ARROWS: Final = ("ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown")
GONE: Final = "This photo isn't here any more."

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

    # Bursts opens with the libraries Every photo had, one, and loads again once the new list
    # of two comes. DSCF2042 is on show after the first load already, but the arrow is ignored
    # while the second is under way (K7): the place, "155 of 212", counts both libraries.
    world = PileWorld(page, *_bursts_world())
    world.open()
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 155 of 212")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF2042")
    _press(page, "ArrowRight")
    expect(page.locator("#shot-2041")).to_have_attribute("aria-pressed", "true")
    assert page.evaluate("document.getAnimations().length") == 0


# --- Screens without arrows ---------------------------------------------------------------


def _model_asks(page: Page) -> Callable[[], None]:
    """Home's model card asks GET /api/ai each time it is drawn, and if it is drawn again while
    an ask is under way, asks once more as that answer comes (docs/DESIGN.md, Finding
    lookalikes). The wait this gives ends when no ask is under way, two round trips running."""
    under_way: set[Request] = set()

    def sent(request: Request) -> None:
        if request.method == "GET" and urlparse(request.url).path == "/api/ai":
            under_way.add(request)

    page.on("request", sent)
    page.on("requestfinished", under_way.discard)
    page.on("requestfailed", under_way.discard)

    def wait() -> None:
        deadline = time.monotonic() + 10
        quiet = 0
        while quiet < 2:
            assert time.monotonic() < deadline, "the card never stopped asking"
            round_trip(page)
            quiet = 0 if under_way else quiet + 1

    return wait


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
    model_known = _model_asks(page)
    world.open("home")
    model_known()
    _no_arrows(page)
    assert world.sent == []


# --- Space and C (K9, K10) ----------------------------------------------------------------

VIEWER: Final = "dialog.viewer[open]"
KEYS_DIALOG: Final = "dialog.dialog[open]"
# What a POST may be: K20's four, and nothing else (Review Focus 1).
DECIDING: Final = re.compile(
    r"^/api/(?:photos/mark|photos/rate|piles/\d+/keep-pick|copy-sets/\d+/keep)$"
)
# Every key of DESIGN §9, as Playwright names them.
NINE: Final = ("p", "x", "u", "1", "2", "3", "4", "5", "a", "s", "Space", "c", *ARROWS)


def _sent(page: Page) -> list[tuple[str, str, Any]]:
    """Every request but a GET the page sends from now on: (method, path, body)."""
    seen: list[tuple[str, str, Any]] = []

    def record(request: Request) -> None:
        if request.method != "GET":
            body = request.post_data_json if request.post_data else None
            seen.append((request.method, urlparse(request.url).path, body))

    page.on("request", record)
    return seen


def _viewer_photo(page: Page) -> list[str]:
    """The pictures in the open viewer's panels, by their address."""
    return [
        str(one.get_attribute("src")) for one in page.locator(f"{VIEWER} .viewer-panel img").all()
    ]


def _close_viewer(page: Page) -> None:
    page.keyboard.press("Escape")
    expect(page.locator(VIEWER)).to_have_count(0)


@pytest.mark.parametrize("name", list(ALL))
def test_space_and_c(page: Page, name: str) -> None:
    """K9: Space opens Full screen with the photo on show, as the "Full screen" pill does. K10:
    C opens Compare where the "Compare" pill is (Bursts; Soft for a photo in a pile), and does
    nothing on Copies, Every photo and Keepers. Nothing is sent."""
    screen = ALL[name](page)
    sent = _sent(page)
    page.keyboard.press("Space")
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    [src] = _viewer_photo(page)
    assert f"/api/photos/{screen.photo_id}/" in src
    _close_viewer(page)

    page.keyboard.press("c")
    if name == "bursts":
        expect(page.get_by_role("dialog", name="Compare 3 photos")).to_be_visible()
        _close_viewer(page)
    elif name == "soft":
        expect(page.get_by_role("dialog", name="Compare 2 photos")).to_be_visible()
        _close_viewer(page)
        page.keyboard.press("ArrowRight")
        expect(screen.shown).to_have_text("DSCF3002")
        page.keyboard.press("ArrowRight")  # DSCF4100: in no pile, so no Compare
        expect(screen.shown).to_have_text("DSCF4100")
        expect(page.locator("#compare")).to_have_count(0)
        page.keyboard.press("c")
        round_trip(page)
        expect(page.locator("dialog[open]")).to_have_count(0)
    else:
        expect(page.locator("#compare")).to_have_count(0)
        round_trip(page)
        expect(page.locator("dialog[open]")).to_have_count(0)
    round_trip(page)
    assert sent == []


def test_space_scrolls_on_home(page: Page) -> None:
    """Home has no Full screen: Space and C are the page's, and nothing opens."""
    world = PileWorld(page, *_bursts_world())
    world.open("home")
    round_trip(page)
    page.evaluate(WATCH_KEYS)
    page.keyboard.press("Space")
    page.keyboard.press("c")
    round_trip(page)
    assert page.evaluate("window.prevented") == [False, False]
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert world.sent == []


def test_space_on_a_focused_control(page: Page) -> None:
    """Review Focus 2: with the focus on a shot, on "Keep our pick, set the rest aside" or on
    the "Keys" pill, Space opens Full screen and presses nothing; Escape gives the focus back.
    In a select Space is the select's. Enter still presses the focused button. A held Space
    opens one viewer."""
    screen = _bursts(page)
    sent = _sent(page)
    for target in ("#shot-2041", "#keep-pick", "#all-keys"):
        focus_by_keyboard(page, page.locator(target))
        page.keyboard.press("Space")
        expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
        assert f"/api/photos/{screen.photo_id}/" in _viewer_photo(page)[0]
        expect(page.locator(KEYS_DIALOG)).to_have_count(0)
        _close_viewer(page)
        expect(page.locator(target)).to_be_focused()
        expect(screen.shown).to_have_text("DSCF2042")
        expect(page.locator("#shot-2041")).to_have_attribute("aria-pressed", "false")
    round_trip(page)
    assert sent == []

    for _ in range(5):  # held: one viewer, and it stays open
        page.keyboard.down("Space")
    page.keyboard.up("Space")
    round_trip(page)
    expect(page.locator("dialog[open]")).to_have_count(1)
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    _close_viewer(page)
    assert sent == []

    focus_by_keyboard(page, page.locator("#keep-pick"))
    page.keyboard.press("Enter")
    expect(page.locator(".toast")).to_have_text("Kept DSCF2042, set aside 2 photos")
    assert [path for _, path, _ in sent] == ["/api/piles/155/keep-pick"]
    expect(page.locator("dialog[open]")).to_have_count(0)

    # In a select, Space is the select's own (a made-up press: a real one opens its list).
    page.goto("about:blank")
    _every_photo(page)
    page.locator("#filter-when").focus()
    page.evaluate(WATCH_KEYS)
    page.locator("#filter-when").dispatch_event(
        "keydown", {"key": " ", "code": "Space", "bubbles": True, "cancelable": True}
    )
    round_trip(page)
    assert page.evaluate("window.prevented") == [False]
    expect(page.locator("dialog[open]")).to_have_count(0)


# --- Keys in the viewer (K13) ---------------------------------------------------------------


def test_space_closes_the_viewer(page: Page) -> None:
    """K13: Space closes the viewer, also with the focus on "100%", which it doesn't press, and
    the screen doesn't open it again; Enter still presses "100%"."""
    _bursts(page)
    sent = _sent(page)
    page.locator("main .pile-photo #full-screen").click()
    zoom = page.locator(VIEWER).get_by_role("button", name="100%", exact=True)
    expect(zoom).to_be_focused()
    said = listen(page)
    page.keyboard.press("Space")
    expect(page.locator(VIEWER)).to_have_count(0)
    page.wait_for_timeout(100)
    round_trip(page)
    expect(page.locator("dialog[open]")).to_have_count(0)
    expect(page.locator("main .pile-photo #full-screen")).to_be_focused()
    assert "100%" not in said()

    page.keyboard.press("Space")  # the screen's: Full screen again
    expect(zoom).to_be_focused()
    page.keyboard.press("Enter")
    expect(zoom).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Space")
    expect(page.locator(VIEWER)).to_have_count(0)
    round_trip(page)
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert sent == []


def test_a_refusal_in_the_viewer(page: Page, problems: list[str]) -> None:
    """Review Focus 3: P in Full screen on a shot regrouped elsewhere (404): the refusal's
    words in the viewer, which follows the pile as the screen loads it again; when no pile is
    left, it closes and the focus goes where Escape would send it."""
    pile = _reference()
    world = PileWorld(page, (a_library(2, "Wedding copy", bursts=1), [pile]))
    world.open()
    page.locator("main .pile-photo #full-screen").click()
    viewer = page.locator(VIEWER)
    img = viewer.locator(".viewer-panel img")
    expect(img).to_have_attribute("alt", "DSCF2042, our pick")

    # Another tab regrouped the pile: DSCF2042 is in it no more.
    pile["photos"] = [one for one in pile["photos"] if one["id"] != 2042]
    pile["pick_photo_id"] = 2041
    page.keyboard.press("p")
    expect(viewer.locator(".toast")).to_have_text(GONE)
    expect(img).to_have_attribute("alt", "DSCF2041, our pick")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF2041")

    world.piles[2] = []  # and then every pile is gone
    page.keyboard.press("x")
    expect(viewer).to_have_count(0)
    expect(page.locator(".toast")).to_have_text(GONE)
    expect(page.locator("main h1:focus")).to_have_count(1)
    assert world.sent == [
        ("mark", {"photo_ids": [2042], "mark": "keep"}),
        ("mark", {"photo_ids": [2041], "mark": "set_aside"}),
    ]
    only_failed_requests(problems)  # the two 404s


def test_held_keys_in_the_viewer(page: Page) -> None:
    """U10 in Full screen: a held P sends one mark; a held right arrow at Fit goes on through the
    pile to its last shot."""
    pile = _five()
    world = PileWorld(page, (a_library(1, "2024", bursts=1), [pile]))
    world.open()
    page.locator("main .pile-photo #full-screen").click()
    img = page.locator(f"{VIEWER} .viewer-panel img")
    expect(img).to_have_attribute("alt", "DSCF2041, our pick")
    page.evaluate(HOLD, ["p", 600])
    expect(img).to_have_attribute("alt", "DSCF2042")
    round_trip(page)
    assert world.sent == [("mark", {"photo_ids": [2041], "mark": "keep"})]

    page.evaluate(HOLD, ["ArrowRight", 600])
    expect(img).to_have_attribute("alt", "DSCF2045")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF2045")
    round_trip(page)
    assert len(world.sent) == 1


def test_space_scrolls_with_no_photo_selected(page: Page) -> None:
    """K9: on Every photo Space is Full screen only with a photo selected; with none (an empty
    page) it is the page's own."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), []))
    world.open("photos")
    round_trip(page)
    page.evaluate(WATCH_KEYS)
    page.keyboard.press("Space")
    round_trip(page)
    assert page.evaluate("window.prevented") == [False]
    expect(page.locator("dialog[open]")).to_have_count(0)


def test_space_scrolls_with_no_pile_on_show(page: Page) -> None:
    """K9: on Bursts with no pile on show (every pile decided) Space is the page's own."""
    world = PileWorld(page, (a_library(1, "2023", keep=1, set_aside=1), [_plain(1, decided=True)]))
    world.open()
    expect(page.locator("main h1")).to_have_text("Every pile is decided")
    page.evaluate(WATCH_KEYS)
    page.keyboard.press("Space")
    round_trip(page)
    assert page.evaluate("window.prevented") == [False]
    expect(page.locator("dialog[open]")).to_have_count(0)


# --- The Keys dialog (sketch AD) ----------------------------------------------------------

ARROW_LINE: Final = {
    "bursts": ("\N{LEFTWARDS ARROW} \N{RIGHTWARDS ARROW}", "The shot before or after"),
    "copies": ("\N{LEFTWARDS ARROW} \N{RIGHTWARDS ARROW}", "The copy before or after"),
    "soft": ("\N{LEFTWARDS ARROW} \N{RIGHTWARDS ARROW}", "The photo before or after"),
    "photos": (
        "\N{LEFTWARDS ARROW} \N{RIGHTWARDS ARROW} \N{UPWARDS ARROW} \N{DOWNWARDS ARROW}",
        "Move through the photos",
    ),
}
ARROW_LINE["keepers"] = ARROW_LINE["photos"]
STARS_LINE: Final = ("1\N{EN DASH}5", "Stars. The same number again clears them")
KEYS_LISTED: Final = {
    "bursts": [
        ("P", "Keep the shot on show"),
        ("X", "Set it aside"),
        ("U", "Clear its mark"),
        STARS_LINE,
        ("A", "Keep our pick, set the rest aside"),
        ("S", "Show sharp areas"),
        ("Space", "Full screen"),
        ("C", "Compare"),
        ARROW_LINE["bursts"],
    ],
    "copies": [
        ("P", "Keep the copy on show"),
        ("X", "Set it aside"),
        ("U", "Clear its mark"),
        ("A", "Keep this copy, set the others aside"),
        ("Space", "Full screen"),
        ARROW_LINE["copies"],
    ],
    "soft": [
        ("P", "Keep the photo on show anyway"),
        ("X", "Set it aside"),
        ("U", "Clear its mark"),
        STARS_LINE,
        ("S", "Show sharp areas"),
        ("Space", "Full screen"),
        ("C", "Compare"),
        ARROW_LINE["soft"],
    ],
    "photos": [
        ("P", "Keep the selected photo"),
        ("X", "Set it aside"),
        ("U", "Clear its mark"),
        STARS_LINE,
        ("Space", "Full screen"),
        ARROW_LINE["photos"],
    ],
}
KEYS_LISTED["keepers"] = KEYS_LISTED["photos"]
TITLES: Final = {
    "bursts": "Bursts",
    "copies": "Copies",
    "soft": "Soft",
    "photos": "Every photo",
    "keepers": "Keepers",
}
IN_FULL_SCREEN: Final = "In Full screen: the same keys, and Esc or Space to close."


@pytest.mark.parametrize("name", list(ALL))
def test_the_keys_dialog(page: Page, name: str) -> None:
    """Sketch AD: "Keys" opens "Keys on {screen}" with the screen's keys only (K14), the focus
    on Close; the screen's keys do nothing under it; Escape closes it and the focus goes back
    to "Keys"."""
    ALL[name](page)
    sent = _sent(page)
    pill = page.get_by_role("button", name="Keys", exact=True)
    expect(pill).to_have_attribute("id", "all-keys")
    focus_by_keyboard(page, pill)
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog", name=f"Keys on {TITLES[name]}")
    expect(dialog).to_be_visible()
    listed = list(zip(dialog.locator("dt").all_inner_texts(),
                      dialog.locator("dd").all_inner_texts(), strict=True))  # fmt: skip
    assert listed == KEYS_LISTED[name]
    expect(dialog.locator(".keys-body > p")).to_have_text(IN_FULL_SCREEN)
    expect(dialog.get_by_role("button")).to_have_text(["Close"])
    expect(dialog.get_by_role("button", name="Close")).to_be_focused()

    page.evaluate("document.activeElement.blur()")
    for key in NINE:
        page.keyboard.press(key)
    round_trip(page)
    expect(page.locator("dialog[open]")).to_have_count(1)
    expect(page.locator(VIEWER)).to_have_count(0)
    assert sent == []

    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(pill).to_be_focused()
    pill.click()
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_have_count(0)


def test_the_keys_pill_keeps_the_focus(page: Page) -> None:
    """The screen is drawn again after 4, with the focus on "Keys": the pill keeps it."""
    _bursts(page)
    pill = page.locator("#all-keys")
    focus_by_keyboard(page, pill)
    page.evaluate("window.pill = document.getElementById('all-keys')")
    page.keyboard.press("4")
    expect(page.locator(".toast")).to_have_text("4 stars for DSCF2042")
    expect(page.locator("#stars-4")).to_have_attribute("aria-pressed", "true")
    expect(pill).to_be_focused()
    assert page.evaluate("window.pill === document.getElementById('all-keys')")


# --- Review Focus 1: no key reaches a file ------------------------------------------------


def _every_key(page: Page) -> None:
    """Every key of §9, plain, held and with Shift; a viewer it opens is closed again."""
    for key in NINE:
        for how in ("plain", "held", "shift"):
            if how == "plain":
                page.keyboard.press(key)
            elif how == "held":
                for _ in range(3):
                    page.keyboard.down(key)
                page.keyboard.up(key)
            else:
                page.keyboard.press(f"Shift+{key}")
            if page.locator(VIEWER).count():
                page.keyboard.press("Escape")
    page.wait_for_timeout(300)
    round_trip(page)


@pytest.mark.parametrize("name", list(ALL))
def test_no_key_reaches_a_file(page: Page, name: str) -> None:
    """Review Focus 1: on the deciding screens every key sends only GETs and K20's POSTs (a
    mark, stars, Keep our pick, Keep this copy): never a move, the Trash, a delete or a put
    back."""
    ALL[name](page)
    sent = _sent(page)
    _every_key(page)
    assert sent, "the keys decided something"
    assert [path for _, path, _ in sent if not DECIDING.match(path)] == []
    assert {method for method, _, _ in sent} == {"POST"}


def test_no_key_reaches_a_file_in_the_holding_area(page: Page) -> None:
    """Review Focus 1: the Holding area has no keys, also with the Move, Trash and delete
    dialogs open: nothing is sent, and the dialog stays open."""
    world = open_holding(page, wedding_copy(set_aside=312, set_aside_bytes=4_100_000_000))
    sent = _sent(page)
    _every_key(page)
    assert sent == []
    expect(page.locator("dialog[open]")).to_have_count(0)

    world.planned[WEDDING] = a_plan(312, first=2001)
    set_aside_card(page).get_by_role("button", name="Move them to the Holding area").click()
    move = page.locator("dialog[open]")
    expect(move.locator("h2")).to_have_text("Move 312 photos to the Holding area?")
    sent.clear()
    page.evaluate("document.activeElement.blur()")
    _every_key(page)
    assert sent == []
    expect(move).to_be_visible()
    move.get_by_role("button", name="Cancel").click()
    expect(page.locator("dialog[open]")).to_have_count(0)

    batch_rows(page).first.get_by_role("button", name="Send to Trash").click()
    trash = page.locator("dialog[open]")
    expect(trash.locator("h2")).to_have_text(re.compile(r"^Send \d+ photos to the Trash\?$"))
    for delete in (False, True):
        if delete:
            trash.get_by_label("Delete them permanently instead").check()
            expect(trash.locator("h2")).to_have_text(re.compile(r"^Delete \d+ photos permanently"))
        page.evaluate("document.activeElement.blur()")
        _every_key(page)
        assert sent == []
        expect(trash).to_be_visible()
    assert [path for path, _ in world.sent] == [f"/api/libraries/{WEDDING}/plan"]  # Move's


# --- K20: each key is its button ----------------------------------------------------------


def _click(page: Page, selector: str) -> Callable[[], None]:
    return lambda: page.locator(selector).click()


def _steps(page: Page, name: str) -> list[tuple[str, Callable[[], None], bool]]:
    """On each screen, a key and its button on two photos: (key, the button, sends)."""

    def star(n: int) -> Callable[[], None]:
        return _click(page, f"#stars-{n}")

    keep, aside = _click(page, "#keep-one"), _click(page, "#set-aside-one")
    clear = _click(page, "#clear-mark")
    if name == "bursts":
        return [("4", star(4), True), ("p", keep, True), ("x", aside, True),
                ("ArrowLeft", _click(page, "#shot-2041"), False), ("u", clear, True),
                ("2", star(2), True), ("a", _click(page, "#keep-pick"), True)]  # fmt: skip
    if name == "copies":
        return [("p", keep, True), ("x", aside, True),
                ("ArrowLeft", _click(page, "#copy-2043"), False), ("u", clear, True),
                ("a", _click(page, "#keep-pick"), True)]  # fmt: skip
    if name == "soft":
        return [("3", star(3), True), ("x", aside, True), ("p", keep, True),
                ("ArrowLeft", _click(page, "#back"), False), ("u", clear, True)]  # fmt: skip
    return [("5", star(5), True), ("p", keep, True),
            ("ArrowRight", _click(page, "#tile-2043"), False), ("x", aside, True),
            ("u", clear, True), ("1", star(1), True)]  # fmt: skip


def _decide_by(page: Page, name: str, by_key: bool) -> list[tuple[str, str, Any]]:
    ALL[name](page)
    sent = _sent(page)
    for key, button, sends in _steps(page, name):
        before = len(sent)
        if by_key:
            page.keyboard.press(key)
        else:
            button()
        if sends:
            until(page, lambda before=before: len(sent) > before)  # type: ignore[misc]
            expect(page.locator(".toast")).to_be_visible()
            page.evaluate("document.querySelectorAll('.toast').forEach((t) => t.remove())")
        page.wait_for_timeout(100)
        round_trip(page)
    done = list(sent)  # its listener stays: the next world is on the same page
    page.goto("about:blank")
    return done


@pytest.mark.parametrize("name", list(ALL))
def test_each_key_is_its_button(page: Page, name: str) -> None:
    """K20: on each screen, the keys and their buttons, on two photos, send the same requests:
    method, path and body."""
    by_key = _decide_by(page, name, by_key=True)
    by_button = _decide_by(page, name, by_key=False)
    assert by_key == by_button
    assert len(by_key) == sum(sends for _, _, sends in _steps(page, name))
    assert {path for _, path, _ in by_key if not DECIDING.match(path)} == set()


# --- Screenshots (Task 7) ------------------------------------------------------------------

# The toast stays while the four pictures are taken (the page reads --t-toast for each toast).
TOAST_STAYS: Final = "document.documentElement.style.setProperty('--t-toast', '600000ms')"


def _shot_keys(page: Page, name: str) -> None:
    if name == "keys-dialog-every-photo":
        _every_photo(page)
    else:
        _bursts(page)
    pill = page.locator("#all-keys")
    if name == "top-bar-hints":
        focus_by_keyboard(page, pill)
    elif name.startswith("keys-dialog"):
        focus_by_keyboard(page, pill)
        page.keyboard.press("Enter")
        title = "Every photo" if name.endswith("every-photo") else "Bursts"
        dialog = page.get_by_role("dialog", name=f"Keys on {title}")
        expect(dialog.get_by_role("button", name="Close")).to_be_focused()
    elif name == "full-screen-after-p":
        page.evaluate(TOAST_STAYS)
        page.keyboard.press("Space")
        viewer = page.locator(VIEWER)
        expect(viewer.locator(".viewer-panel img")).to_have_attribute("alt", "DSCF2042, our pick")
        page.keyboard.press("p")
        expect(viewer.locator(".toast")).to_have_text("Kept DSCF2042")
        expect(viewer.locator(".viewer-panel img")).to_have_attribute("alt", "DSCF2041")
        expect(viewer.get_by_role("button", name="100%", exact=True)).to_be_focused()
    else:
        page.keyboard.press("c")
        viewer = page.get_by_role("dialog", name="Compare 3 photos")
        expect(viewer.get_by_text("Close to decide.")).to_be_visible()
        expect(viewer.get_by_role("button", name="100%", exact=True)).to_be_focused()
        # In the slim strip from 1280 px, "Close to decide." has a line of its own, under the
        # help, not a narrow column beside it.
        help_box = viewer.locator(".viewer-help .hints-long").bounding_box()
        decide = viewer.locator(".viewer-decide").bounding_box()
        assert help_box is not None and decide is not None
        assert decide["y"] >= help_box["y"] + help_box["height"]
        assert decide["x"] == pytest.approx(help_box["x"], abs=1)


# The bottom edge of the picture as drawn: whole, centred in its box (object-fit: contain).
DRAWN_BOTTOM: Final = """(img) => {
  const box = img.getBoundingClientRect();
  const scale = Math.min(box.width / img.naturalWidth, box.height / img.naturalHeight);
  return box.top + (box.height + img.naturalHeight * scale) / 2;
}"""


def test_the_toast_in_full_screen_sits_above_the_bottom(page: Page) -> None:
    """In Full screen the toast is over the photos' area, at its foot: at 1024 above the strip
    (not over its help line), at 1440 clear of the strip and of a 3:2 photo's bottom edge."""
    page.set_viewport_size({"width": 1440, "height": 900})
    _bursts(page)
    page.evaluate(TOAST_STAYS)
    page.keyboard.press("Space")
    viewer = page.locator(VIEWER)
    expect(viewer.locator(".viewer-panel img")).to_have_attribute("alt", "DSCF2042, our pick")
    page.keyboard.press("p")
    toast = viewer.locator(".toast")
    expect(toast).to_have_text("Kept DSCF2042")
    for width, height in ((1440, 900), (1024, 768)):
        page.set_viewport_size({"width": width, "height": height})
        box = toast.bounding_box()
        panels = viewer.locator(".viewer-panels").bounding_box()
        strip = viewer.locator(".viewer-strip").bounding_box()
        assert box is not None and panels is not None and strip is not None
        assert panels["x"] <= box["x"] and box["x"] + box["width"] <= panels["x"] + panels["width"]
        middle = panels["x"] + panels["width"] / 2
        assert box["x"] + box["width"] / 2 == pytest.approx(middle, abs=1)
        assert box["y"] + box["height"] <= panels["y"] + panels["height"]
        assert box["y"] + box["height"] <= strip["y"] or box["x"] + box["width"] <= strip["x"]
        if width == 1440:
            assert box["y"] >= viewer.locator(".viewer-panel img").evaluate(DRAWN_BOTTOM)


@pytest.mark.parametrize(
    "name",
    [
        "top-bar-hints",
        "keys-dialog-bursts",
        "keys-dialog-every-photo",
        "full-screen-after-p",
        "compare-close-to-decide",
    ],
)
def test_screenshots_of_keys(page: Page, name: str) -> None:
    """The hints and the "Keys" pill, the Keys dialog (sketch AD), Full screen after P with the
    toast in it, and Compare's "Close to decide.", each with the keyboard focus showing, light
    and dark, 1440 and 1024 px wide."""
    _shot_keys(page, name)
    shoot(page, name)
