"""The viewer with one photo (F6 to F16, sketches Z and AB): Full screen from Every photo, Keepers
and Copies, Fit and 100%, panning, the focus, and pictures that can't be had, with a made-up
server. A real library is in test_viewer_real.py."""

from __future__ import annotations

import re
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Locator, Page, Request, expect

from tests.browser.conftest import new_tab
from tests.browser.helpers import (
    a_library,
    css_of,
    listen,
    only_failed_requests,
    round_trip,
    texts_of,
    until,
)
from tests.browser.shots import shoot
from tests.browser.test_bursts import PileWorld
from tests.browser.test_bursts import _reference_world as _bursts_reference
from tests.browser.test_copies_screen import (
    HTML,
    NO_PICTURE,
    CopyWorld,
    _copy,
    _reference,
    _set,
)
from tests.browser.test_every_photo import (
    PhotoWorld,
    _photo,
    _settled,
    _tab_to,
    _tiles_from_the_top,
)
from tests.browser.test_home import _rgb
from tests.browser.test_soft import SoftWorld, _soft

pytestmark = pytest.mark.browser

Json = dict[str, Any]
LONG_HELP: Final = "Esc or Space closes. Drag, scroll or use the arrow keys to look around at 100%."
SHORT_HELP: Final = "Esc or Space closes."
LOADING: Final = "Loading full size…"
BROKEN: Final = {
    "error": {"code": "unreadable", "message": "Couldn't read the file: it is damaged."}
}
BUSY_WORDS: Final = "Culler is still preparing pictures. Try again in a moment."
BUSY: Final = {"error": {"code": "busy_pictures", "message": BUSY_WORDS}}
FULL_W: Final = 3000  # the fakes' full-size picture
FULL_H: Final = 2000

# Where the photo is drawn in its panel, in CSS px, and the panel itself.
BOXES: Final = """() => {
  const panel = document.querySelector("dialog.viewer .viewer-panel");
  const img = panel.querySelector("img");
  const p = panel.getBoundingClientRect();
  const i = img.getBoundingClientRect();
  return {
    panel: { left: p.left, top: p.top, width: p.width, height: p.height },
    img: { left: i.left - p.left, top: i.top - p.top, width: i.width, height: i.height },
  };
}"""


# --- Helpers -----------------------------------------------------------------------------


def _viewer(page: Page) -> Locator:
    return page.locator("dialog.viewer")


def _zoom(page: Page) -> Locator:
    return _viewer(page).get_by_role("button", name="100%", exact=True)


def _img(page: Page) -> Locator:
    return _viewer(page).locator(".viewer-panel img")


def _line(page: Page) -> Locator:
    return _viewer(page).locator(".viewer-line")


def _boxes(page: Page) -> dict[str, dict[str, float]]:
    found: dict[str, dict[str, float]] = page.evaluate(BOXES)
    return found


def _fraction(page: Page) -> tuple[float, float]:
    """The fraction of the photo at the middle of the panel, read back from where it is drawn."""
    boxes = _boxes(page)
    panel, img = boxes["panel"], boxes["img"]
    return (
        (panel["width"] / 2 - img["left"]) / img["width"],
        (panel["height"] / 2 - img["top"]) / img["height"],
    )


def _near(a: float, b: float, by: float = 1.0) -> bool:
    return abs(a - b) <= by


def _full_shown(page: Page) -> None:
    """The full-size picture is in the panel and the browser knows its size."""
    expect(_img(page)).to_have_attribute("src", re.compile(r"/full$"))
    until(page, lambda: bool(_img(page).evaluate("(i) => i.complete && i.naturalWidth > 0")))


def _every_photo(page: Page, *photos: Json) -> PhotoWorld:
    world = PhotoWorld(page, (a_library(1, "Wedding"), list(photos) or [_photo(1), _photo(2)]))
    world.open("photos")
    return world


def _open_from_selected(page: Page) -> None:
    page.locator("main .selected-photo #full-screen").click()
    expect(_viewer(page)).to_be_visible()


def _token(page: Page, name: str) -> str:
    value = page.evaluate(f"getComputedStyle(document.body).getPropertyValue('--{name}')")
    return _rgb(str(value))


def _drag(page: Page, x: float, y: float, dx: float, dy: float) -> None:
    page.mouse.move(x, y)
    page.mouse.down()
    steps = 8
    for n in range(1, steps + 1):
        page.mouse.move(x + dx * n / steps, y + dy * n / steps)
    page.mouse.up()


def _middle(page: Page) -> tuple[float, float]:
    panel = _boxes(page)["panel"]
    return panel["left"] + panel["width"] / 2, panel["top"] + panel["height"] / 2


# --- Opening it --------------------------------------------------------------------------


def test_full_screen_from_every_photo(page: Page) -> None:
    """Sketch Z: "Full screen" in the selected card opens a dialog of that name over the whole
    window, the photo at Fit on the mat, the strip's title, photo line and size, the focus on
    "100%", and no full-size picture asked for yet."""
    world = _every_photo(page)
    _open_from_selected(page)
    viewer = page.get_by_role("dialog", name="Full screen")
    expect(viewer).to_be_visible()
    box = viewer.bounding_box()
    assert box == {"x": 0, "y": 0, "width": 1440, "height": 900}
    expect(_zoom(page)).to_be_focused()
    expect(_zoom(page)).to_have_attribute("aria-pressed", "false")
    panel = _viewer(page).locator(".viewer-panel")
    assert css_of(panel, "backgroundColor") == _token(page, "photo-mat")
    expect(_img(page)).to_have_attribute("alt", "DSCF0001.JPG")
    # Fit: 6,240 x 4,160 in a panel of 1,200 x 900 is 1,200 x 800, in the middle.
    boxes = _boxes(page)
    assert _near(boxes["panel"]["width"], 1200)
    img = boxes["img"]
    assert _near(img["width"], 1200) and _near(img["height"], 800), img
    assert _near(img["left"], 0) and _near(img["top"], 50), img
    strip = _viewer(page).locator(".viewer-strip")
    expect(strip.locator("h2")).to_have_text("DSCF0001.JPG")
    expect(_line(page).locator("b")).to_have_text("DSCF0001")
    expect(_line(page)).to_contain_text("6,240 \N{MULTIPLICATION SIGN} 4,160 pixels")
    expect(strip.get_by_role("button", name="Close")).to_be_visible()
    expect(strip).to_contain_text(LONG_HELP)
    name_pill = _viewer(page).locator(".viewer-name")
    expect(name_pill).to_have_text("0001")
    expect(name_pill).to_have_attribute("aria-hidden", "true")
    round_trip(page)
    assert world.fulls == []


@pytest.mark.parametrize("width", [1440, 1024, 800])
def test_the_viewer_layout(page: Page, width: int) -> None:
    """F11: from 1280 px the panels take 10 of 12 columns and the strip 2, the window and no
    more; below it the strip is a row at the bottom, with the short help."""
    page.set_viewport_size({"width": width, "height": 900})
    _every_photo(page)
    _open_from_selected(page)
    panels = _viewer(page).locator(".viewer-panels")
    strip = _viewer(page).locator(".viewer-strip")
    p = panels.bounding_box()
    s = strip.bounding_box()
    assert p and s
    if width >= 1280:
        assert _near(p["x"], 0) and _near(p["width"], width * 10 / 12)
        assert _near(s["x"], width * 10 / 12) and _near(s["width"], width * 2 / 12)
        assert _near(p["height"], 900) and _near(s["height"], 900)
        assert css_of(strip, "borderLeftWidth") == "1px"
        expect(strip.locator(".hints-long")).to_be_visible()
        expect(strip.locator(".hints-short")).to_be_hidden()
    else:
        assert _near(p["width"], width) and _near(s["width"], width)
        assert _near(s["y"], p["y"] + p["height"])
        assert _near(s["y"] + s["height"], 900)
        assert css_of(strip, "borderTopWidth") == "1px"
        expect(strip.locator(".hints-short")).to_have_text(SHORT_HELP)
        expect(strip.locator(".hints-short")).to_be_visible()
        expect(strip.locator(".hints-long")).to_be_hidden()
    assert css_of(strip, "backgroundColor") == _token(page, "card")
    stays = """(node) =>
      node.scrollHeight <= node.clientHeight && node.scrollWidth <= node.clientWidth"""
    assert _viewer(page).evaluate(stays)
    assert panels.evaluate(stays)


@pytest.mark.parametrize("scale", [1, 2])
def test_one_hundred_percent(
    culler_app: str, chromium: Browser, problems: list[str], scale: int
) -> None:
    """F7 to F10: "100%" asks for the full-size picture once, is pressed, says "100%", and draws
    one photo pixel per device pixel, its middle in the middle of the panel. Until the picture
    is there the preview is stretched to the photo's size and the strip says it is loading."""
    with new_tab(chromium, culler_app, problems, scale=scale) as page:
        world = _every_photo(page)
        world.holding_full = True
        _open_from_selected(page)
        said = listen(page)
        _zoom(page).click()
        expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
        until(page, lambda: world.fulls == [1])
        expect(_line(page)).to_contain_text(LOADING)
        until(page, lambda: "100%" in said())
        # The photo's own size until the picture is there (F9).
        img = _boxes(page)["img"]
        assert _near(img["width"], 6240 / scale) and _near(img["height"], 4160 / scale)
        x, y = _fraction(page)
        assert _near(x, 0.5, 0.01) and _near(y, 0.5, 0.01)

        world.release_full()
        _full_shown(page)
        expect(_line(page)).not_to_contain_text(LOADING)
        natural = _img(page).evaluate("(i) => [i.naturalWidth, i.naturalHeight]")
        assert natural == [FULL_W, FULL_H]
        img = _boxes(page)["img"]
        assert _near(img["width"], FULL_W / scale) and _near(img["height"], FULL_H / scale)
        x, y = _fraction(page)
        assert _near(x, 0.5, 0.01) and _near(y, 0.5, 0.01)

        # Fit and back: the picture is not asked for again in this opening.
        _zoom(page).click()
        expect(_zoom(page)).to_have_attribute("aria-pressed", "false")
        page.wait_for_timeout(600)  # two clicks this close are one double click (press.js)
        _zoom(page).click()
        expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
        round_trip(page)
        assert world.fulls == [1]
    assert problems == []


def test_click_to_zoom_where_clicked(page: Page) -> None:
    """F7: a click at Fit goes to 100% with the clicked point in the middle; a click at 100%
    goes back to Fit; a drag is not a click."""
    world = _every_photo(page)
    _open_from_selected(page)
    said = listen(page)
    boxes = _boxes(page)
    panel, img = boxes["panel"], boxes["img"]
    x = panel["left"] + img["left"] + img["width"] / 4
    y = panel["top"] + img["top"] + img["height"] / 4
    page.mouse.click(x, y)
    expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
    _full_shown(page)
    fx, fy = _fraction(page)
    assert _near(fx, 0.25, 0.01) and _near(fy, 0.25, 0.01), (fx, fy)
    assert world.fulls == [1]

    mx, my = _middle(page)
    page.mouse.click(mx, my)
    expect(_zoom(page)).to_have_attribute("aria-pressed", "false")
    until(page, lambda: said()[-1:] == ["Fit"])
    assert _near(_boxes(page)["img"]["width"], 1200)

    # A drag of 40 px at Fit switches nothing, nor at 100%.
    _drag(page, mx, my, 40, 0)
    expect(_zoom(page)).to_have_attribute("aria-pressed", "false")
    _zoom(page).click()
    expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
    _drag(page, mx, my, 40, 0)
    expect(_zoom(page)).to_have_attribute("aria-pressed", "true")


def test_drag_scroll_and_arrows_pan(page: Page) -> None:
    """F8 at 100%: the photo follows a drag, a scroll shows what is further along, the arrows
    step a tenth of the panel (Shift half), and each stops at the photo's edge; at Fit the
    up and down arrows do nothing (left and right move: test_keys_in_full_screen); a held arrow
    keeps moving."""
    _every_photo(page)
    _open_from_selected(page)
    _zoom(page).click()
    _full_shown(page)

    def left() -> float:
        return _boxes(page)["img"]["left"]

    def top() -> float:
        return _boxes(page)["img"]["top"]

    # 3,000 x 2,000 in 1,200 x 900, in the middle.
    assert _near(left(), 600 - 1500) and _near(top(), 450 - 1000)
    mx, my = _middle(page)

    _drag(page, mx, my, 100, 50)
    assert _near(left(), -800) and _near(top(), -500)
    page.mouse.move(mx, my)
    page.mouse.wheel(0, 120)
    until(page, lambda: _near(top(), -620))
    page.mouse.wheel(60, 0)
    until(page, lambda: _near(left(), -860))

    page.keyboard.press("ArrowRight")
    assert _near(left(), -980)
    page.keyboard.press("ArrowDown")
    assert _near(top(), -710)
    page.keyboard.press("Shift+ArrowLeft")
    assert _near(left(), -380)
    page.keyboard.press("ArrowUp")
    assert _near(top(), -620)

    # The edges: no mat inside the photo, and the way back answers at once.
    panel = _boxes(page)["panel"]
    _drag(page, panel["left"] + 50, panel["top"] + 50, 1100, 800)
    assert _near(left(), 0) and _near(top(), 0)
    _drag(page, mx, my, -50, -30)
    assert _near(left(), -50) and _near(top(), -30)
    for _ in range(20):
        page.keyboard.press("Shift+ArrowRight")
        page.keyboard.press("Shift+ArrowDown")
    assert _near(left(), 1200 - 3000) and _near(top(), 900 - 2000)

    # A held arrow keeps moving (each repeat is a step).
    page.keyboard.press("Shift+ArrowLeft")
    page.keyboard.press("Shift+ArrowLeft")
    before = left()
    page.keyboard.down("ArrowLeft")
    page.keyboard.down("ArrowLeft")
    page.keyboard.down("ArrowLeft")
    page.keyboard.up("ArrowLeft")
    assert _near(left(), before + 360)

    # At Fit up and down do nothing.
    _zoom(page).click()
    expect(_zoom(page)).to_have_attribute("aria-pressed", "false")
    fit = _boxes(page)["img"]
    for key in ("ArrowUp", "ArrowDown"):
        page.keyboard.press(key)
    assert _boxes(page)["img"] == fit


def test_a_wheel_that_counts_in_pages(page: Page) -> None:
    """F8: a wheel that counts in pages (deltaMode 2) moves a page of the panel's width across
    and of its height down."""
    _every_photo(page)
    _open_from_selected(page)
    _zoom(page).click()
    _full_shown(page)
    boxes = _boxes(page)
    panel, img = boxes["panel"], boxes["img"]
    # 3,000 x 2,000 in 1,200 x 900, in the middle.
    assert _near(img["left"], 600 - 1500) and _near(img["top"], 450 - 1000)
    assert _near(panel["width"], 1200) and _near(panel["height"], 900)
    _viewer(page).locator(".viewer-panel").evaluate(
        """(panel) => panel.dispatchEvent(new WheelEvent("wheel", {
          deltaX: 0.1, deltaY: 0.1, deltaMode: 2, bubbles: true, cancelable: true,
        }))"""
    )
    img = _boxes(page)["img"]
    assert _near(img["left"], -900 - 120) and _near(img["top"], -550 - 90), img


# Headless Chromium changes `devicePixelRatio` through CDP, its size the same, but sends no
# "change" to a `(resolution: …)` query (tried): the page's `matchMedia` is stood in for, for
# those queries only, and the test sends the change itself.
RATIO_QUERIES: Final = """() => {
  window.ratioQueries = [];
  const real = window.matchMedia.bind(window);
  window.matchMedia = (media) => {
    if (!media.startsWith("(resolution")) return real(media);
    const listeners = new Set();
    const query = {
      media,
      matches: true,
      listeners,
      addEventListener: (type, f) => type === "change" && listeners.add(f),
      removeEventListener: (type, f) => type === "change" && listeners.delete(f),
      change: () => [...listeners].forEach((f) => f({ media, matches: false })),
    };
    window.ratioQueries.push(query);
    return query;
  };
}"""
QUERIES: Final = "() => window.ratioQueries.map((q) => [q.media, q.listeners.size])"


def test_a_new_pixel_ratio_draws_it_again(page: Page) -> None:
    """F8: the window moved to a screen with another pixel ratio, its size the same, draws the
    photo again at one photo pixel per device pixel. A query matches one ratio, so each change
    asks for the next one and lets go of the last; closing lets go of all."""
    _every_photo(page)
    page.evaluate(RATIO_QUERIES)
    _open_from_selected(page)
    _zoom(page).click()
    _full_shown(page)
    assert _near(_boxes(page)["img"]["width"], FULL_W)
    assert page.evaluate(QUERIES) == [["(resolution: 1dppx)", 1]]
    size = page.viewport_size
    assert size is not None
    cdp = page.context.new_cdp_session(page)
    cdp.send(
        "Emulation.setDeviceMetricsOverride",
        {"width": size["width"], "height": size["height"], "deviceScaleFactor": 2, "mobile": False},
    )
    until(page, lambda: page.evaluate("devicePixelRatio") == 2)
    round_trip(page)
    assert _near(_boxes(page)["img"]["width"], FULL_W)  # no resize: nothing else draws it

    page.evaluate("() => window.ratioQueries.at(-1).change()")
    until(page, lambda: _near(_boxes(page)["img"]["width"], FULL_W / 2))
    assert _near(_boxes(page)["img"]["height"], FULL_H / 2)
    assert page.evaluate(QUERIES) == [["(resolution: 1dppx)", 0], ["(resolution: 2dppx)", 1]]

    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)
    assert page.evaluate(QUERIES) == [["(resolution: 1dppx)", 0], ["(resolution: 2dppx)", 0]]
    cdp.send("Emulation.clearDeviceMetricsOverride")
    cdp.detach()


# --- Closing it --------------------------------------------------------------------------


def test_escape_and_close_give_the_focus_back(page: Page) -> None:
    """F6, Review Focus 5: Escape and Close give the focus back to "Full screen", to the new
    one if the screen drew its card again meanwhile, which leaves the viewer as it was. A new
    address closes it."""
    world = _every_photo(page)
    button = page.locator("main #full-screen")
    expect(page.locator("main .about-lines")).to_contain_text("MB")  # the files are in
    button.focus()
    page.keyboard.press("Enter")
    expect(_viewer(page)).to_be_visible()
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)
    expect(button).to_be_focused()

    button.click()
    _viewer(page).get_by_role("button", name="Close").click()
    expect(_viewer(page)).to_have_count(0)
    expect(button).to_be_focused()

    # The screen draws its cards again while the viewer is open: a new "Full screen".
    world.holding = {"details"}
    page.locator("#tile-2").click()
    expect(page.locator("main .selected-name")).to_have_text("DSCF0002.JPG")
    old = page.locator("main #full-screen").element_handle()
    page.locator("main #full-screen").click()
    expect(_viewer(page)).to_be_visible()
    lines = texts_of(_viewer(page).locator(".viewer-strip"))
    world.release()
    expect(page.locator("main .about-lines")).to_contain_text("MB")
    assert old.evaluate("(node) => !node.isConnected")
    assert texts_of(_viewer(page).locator(".viewer-strip")) == lines
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)
    expect(page.locator("main #full-screen")).to_be_focused()

    page.wait_for_timeout(600)  # two clicks this close are one double click (press.js)
    page.locator("main #full-screen").click()
    expect(_viewer(page)).to_be_visible()
    page.evaluate("location.hash = '#/home'")
    expect(_viewer(page)).to_have_count(0)


def _bursts_in_full_screen(page: Page) -> PileWorld:
    """Bursts' reference pile (DSCF2042 our pick, DSCF2041, DSCF2043), in Full screen on our
    pick. DSCF2041 has a size here, so that it has a 100% before its full size comes."""
    world = PileWorld(page, *_bursts_reference())
    world.photo(2041).update(width=6240, height=4160)
    world.open()
    page.locator("main .pile-photo #full-screen").click()
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    return world


def _mark(photo_id: int, mark: str) -> tuple[str, Json]:
    return ("mark", {"photo_ids": [photo_id], "mark": mark})


def test_keys_in_full_screen(page: Page) -> None:
    """K13: in Full screen P, X, U and 1 to 5 send what their buttons send, with the toast and
    the announcement in the viewer. P and X show the next shot without a mark there, as the
    screen does; U and the stars stay on the photo. C does nothing with one photo. At Fit the
    left and right arrows go through the pile; at 100% they pan, and the view keeps its place
    when P shows the next shot."""
    world = _bursts_in_full_screen(page)
    viewer = _viewer(page)
    shown = page.locator("main .pile-photo .reason b")
    said = listen(page)
    expect(_img(page)).to_have_attribute("alt", "DSCF2042, our pick")
    expect(viewer.get_by_text("Close to decide.")).to_be_hidden()

    page.keyboard.press("p")
    expect(viewer.locator(".toast")).to_have_text("Kept DSCF2042")
    expect(_img(page)).to_have_attribute("alt", "DSCF2041")
    expect(_line(page).locator("b")).to_have_text("DSCF2041")
    expect(shown).to_have_text("DSCF2041")
    until(page, lambda: said()[-2:] == ["Kept DSCF2042", "DSCF2041"])
    expect(viewer.locator(".live")).to_have_text("DSCF2041")

    page.keyboard.press("x")
    expect(viewer.locator(".toast")).to_have_text("Set aside DSCF2041")
    expect(_img(page)).to_have_attribute("alt", "DSCF2043")
    until(page, lambda: said()[-1:] == ["DSCF2043"])

    # The stars stay on the photo, said once: by the toast.
    page.keyboard.press("3")
    expect(viewer.locator(".toast")).to_have_text("3 stars for DSCF2043")
    expect(_line(page).locator(".viewer-stars")).to_have_text("3 stars")
    expect(_img(page)).to_have_attribute("alt", "DSCF2043")
    expect(shown).to_have_text("DSCF2043")

    # U on a shot without a mark: nothing is sent, nothing said.
    before = len(said())
    page.keyboard.press("u")
    round_trip(page)
    assert len(world.sent) == 3
    assert said()[before:] == []

    page.keyboard.press("ArrowLeft")
    expect(_img(page)).to_have_attribute("alt", "DSCF2041, set aside")
    expect(_line(page).locator(".viewer-mark.set-aside")).to_have_text("Set aside")
    expect(shown).to_have_text("DSCF2041")
    page.keyboard.press("u")
    expect(viewer.locator(".toast")).to_have_text("Cleared the mark on DSCF2041")
    expect(_img(page)).to_have_attribute("alt", "DSCF2041")
    expect(_line(page).locator(".viewer-mark")).to_have_count(0)
    assert world.sent == [
        _mark(2042, "keep"),
        _mark(2041, "set_aside"),
        ("rate", {"photo_ids": [2043], "rating": 3}),
        _mark(2041, "none"),
    ]

    page.keyboard.press("c")  # one photo: no Compare
    round_trip(page)
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    expect(viewer.locator(".viewer-panel")).to_have_count(1)

    page.keyboard.press("ArrowLeft")
    expect(_img(page)).to_have_attribute("alt", "DSCF2042, our pick, kept")
    page.keyboard.press("ArrowLeft")  # the first shot: nothing before it
    round_trip(page)
    expect(_img(page)).to_have_attribute("alt", "DSCF2042, our pick, kept")

    # At 100% the arrows pan, and P keeps the view where it is.
    _zoom(page).click()
    _full_shown(page)
    start = _fraction(page)
    page.keyboard.press("ArrowRight")
    moved = _fraction(page)
    assert moved[0] > start[0] + 0.01, (start, moved)
    expect(_img(page)).to_have_attribute("alt", "DSCF2042, our pick, kept")
    page.keyboard.press("p")
    expect(viewer.locator(".toast")).to_have_text("Kept DSCF2042")
    expect(_img(page)).to_have_attribute("alt", "DSCF2041")
    expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
    expect(_img(page)).to_have_attribute("src", "/api/photos/2041/full")
    _full_shown(page)
    x, y = _fraction(page)
    assert _near(x, moved[0], 0.01) and _near(y, moved[1], 0.01), ((x, y), moved)
    assert world.sent[-1] == _mark(2042, "keep")


def test_full_screen_follows_the_screen(page: Page) -> None:
    """K13: on Soft, P moves on to the next soft photo in Full screen too; on the last one the
    viewer closes and the focus goes where Escape would send it. On Every photo, P keeps the
    selection and the viewer stays on it with its new mark; an arrow at Fit moves both; the
    stars are said once, by the toast."""
    first = _soft(2041, "DSCF2041.JPG")
    last = _soft(3002, "DSCF3002.JPG", kind=None)
    world = SoftWorld(page, (a_library(1, "2024", soft=2, soft_left=2), [first, last]))
    world.open()
    page.locator("main .pile-photo #full-screen").click()
    viewer = _viewer(page)
    expect(_img(page)).to_have_attribute("alt", "DSCF2041.JPG, soft")
    page.keyboard.press("p")
    expect(viewer.locator(".toast")).to_have_text("Kept DSCF2041")
    expect(_img(page)).to_have_attribute("alt", "DSCF3002.JPG, soft")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF3002")
    page.keyboard.press("x")
    expect(viewer).to_have_count(0)
    expect(page.locator(".toast")).to_have_text("Set aside DSCF3002")
    expect(page.locator("main h1")).to_have_text("Every soft photo is decided")
    expect(page.locator("main h1:focus")).to_have_text("Every soft photo is decided")
    assert world.sent == [
        ("/api/photos/mark", {"photo_ids": [2041], "mark": "keep"}),
        ("/api/photos/mark", {"photo_ids": [3002], "mark": "set_aside"}),
    ]

    page.goto("about:blank")  # a fresh page for the other screen's made-up server
    grid = _every_photo(page)
    _open_from_selected(page)
    said = listen(page)
    page.keyboard.press("p")
    expect(viewer.locator(".toast")).to_have_text("Kept DSCF0001")
    expect(_img(page)).to_have_attribute("alt", "DSCF0001.JPG, kept")
    expect(_line(page).locator(".viewer-mark.kept")).to_have_text("Kept")
    expect(page.locator("main .selected-name")).to_have_text("DSCF0001.JPG")
    page.keyboard.press("ArrowRight")
    expect(_img(page)).to_have_attribute("alt", "DSCF0002.JPG")
    expect(page.locator("main .selected-name")).to_have_text("DSCF0002.JPG")
    page.keyboard.press("4")
    expect(viewer.locator(".toast")).to_have_text("4 stars for DSCF0002")
    expect(_img(page)).to_have_attribute("alt", "DSCF0002.JPG, 4 stars")
    round_trip(page)
    assert [one for one in said() if "4 stars" in one] == ["4 stars for DSCF0002"]
    assert [kind for kind, _ in grid.sent] == ["mark", "rate"]
    page.keyboard.press("Escape")
    expect(viewer).to_have_count(0)
    expect(page.locator("main #full-screen")).to_be_focused()


def test_the_viewer_sends_nothing(page: Page) -> None:
    """Look only: through every control of the viewer, nothing but GETs."""
    _every_photo(page)
    sent: list[str] = []

    def record(request: Request) -> None:
        if request.method != "GET":
            sent.append(f"{request.method} {request.url}")

    page.on("request", record)
    _open_from_selected(page)
    mx, my = _middle(page)
    page.mouse.click(mx, my)
    _full_shown(page)
    _drag(page, mx, my, 80, 40)
    page.mouse.wheel(30, 30)
    for key in ("ArrowLeft", "Shift+ArrowUp", "a", "s"):  # P and X decide (K13)
        page.keyboard.press(key)
    _zoom(page).click()
    _zoom(page).click()
    _viewer(page).get_by_role("button", name="Close").click()
    expect(_viewer(page)).to_have_count(0)
    round_trip(page)
    assert sent == []


# --- Pictures ----------------------------------------------------------------------------


def test_pictures_that_cant_be_had(page: Page, problems: list[str]) -> None:
    """Sketch AB: a full size that can't be read keeps the preview and says why; one that stays
    busy says so after ten tries; a photo with no picture at all leaves the mat."""
    no_picture = _photo(3, has_thumb=False)
    world = _every_photo(page, _photo(1), _photo(2), no_picture)
    world.full_plan[1] = [(422, BROKEN)] * 3
    world.full_plan[2] = [(503, BUSY)] * 40
    world.preview_plan[3] = [(404, NO_PICTURE)] * 40
    world.full_plan[3] = [(404, NO_PICTURE)] * 3

    _open_from_selected(page)
    expect(_img(page)).to_have_attribute("src", re.compile(r"/preview$"))
    _zoom(page).click()
    expect(_line(page)).to_contain_text(
        "Full size isn't available. Couldn't read the file: it is damaged."
    )
    expect(_img(page)).to_have_attribute("src", re.compile(r"/preview$"))
    expect(_img(page)).to_be_visible()
    _viewer(page).get_by_role("button", name="Close").click()

    page.locator("#tile-2").click()
    expect(page.locator("main .selected-name")).to_have_text("DSCF0002.JPG")
    _open_from_selected(page)
    _zoom(page).click()
    expect(_line(page)).to_contain_text(LOADING)
    expect(_line(page)).to_contain_text(f"Full size isn't available. {BUSY_WORDS}", timeout=20_000)
    expect(_line(page)).not_to_contain_text(LOADING)
    assert world.fulls.count(2) == 20  # ten tries, each a picture and the words of why
    expect(_img(page)).to_be_visible()
    _viewer(page).get_by_role("button", name="Close").click()

    page.locator("#tile-3").click()
    expect(page.locator("main .selected-name")).to_have_text("DSCF0003.JPG")
    _open_from_selected(page)
    expect(_line(page)).to_contain_text("Culler has no picture of this photo.")
    expect(_img(page)).to_be_hidden()
    panel = _viewer(page).locator(".viewer-panel")
    assert css_of(panel, "backgroundColor") == _token(page, "photo-mat")
    expect(_viewer(page).locator(".viewer-name")).to_be_visible()
    _zoom(page).click()
    expect(_line(page)).to_contain_text("Culler has no picture of this photo.")
    until(page, lambda: world.fulls.count(3) >= 1)
    only_failed_requests(problems)


def test_a_preview_that_fails_once_shown(page: Page) -> None:
    """Sketch AB: a preview already shown that the browser then can't show, with no thumbnail
    to fall back on, leaves the mat and says so."""
    _every_photo(page, _photo(1, has_thumb=False), _photo(2))
    _open_from_selected(page)
    expect(_img(page)).to_have_attribute("src", re.compile(r"/preview$"))
    expect(_img(page)).to_be_visible()
    expect(_line(page)).not_to_contain_text("Culler has no picture of this photo.")
    _img(page).evaluate("(img) => img.dispatchEvent(new Event('error'))")
    expect(_img(page)).to_be_hidden()
    expect(_line(page)).to_contain_text("Culler has no picture of this photo.")


# --- Copies and Keepers ------------------------------------------------------------------


def _copies(page: Page) -> CopyWorld:
    world = CopyWorld(page, (a_library(2, "Wedding copy", copy_sets=1), [_reference(1)]))
    world.open()
    return world


def test_full_screen_from_copies_and_keepers(page: Page) -> None:
    """F12, F13: on Copies the copy on show, our pick saying so; on Keepers the photo and its
    mark. One photo each, and no chooser."""
    _copies(page)
    page.locator("main .pile-photo #full-screen").click()
    expect(_viewer(page)).to_be_visible()
    strip = _viewer(page).locator(".viewer-strip")
    expect(strip.locator(".viewer-place")).to_have_text("1 of 1")
    expect(strip.locator("h2")).to_have_text("Three copies of DSCF2042")
    expect(_line(page).locator(".viewer-caption")).to_have_text("Our pick")
    expect(_viewer(page).locator(".viewer-panel .pill-pick")).to_have_text("Our pick")
    expect(_img(page)).to_have_attribute("alt", "DSCF2042.JPG in 2024/Wedding/Edited, our pick")
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(1)
    expect(_viewer(page)).not_to_contain_text("Photos to compare")
    page.keyboard.press("Escape")

    # Another copy: no "Our pick".
    page.locator("#copy-2043").click()
    page.locator("main .pile-photo #full-screen").click()
    expect(_viewer(page)).to_be_visible()
    expect(_line(page).locator(".viewer-caption")).to_have_count(0)
    expect(_viewer(page).locator(".pill-pick")).to_have_count(0)
    page.keyboard.press("Escape")

    keepers = [_photo(7, mark="keep"), _photo(8, mark="keep")]
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), keepers))  # the same library
    world.open("keepers")
    expect(page.locator("main .page-count")).to_have_count(1)
    page.locator("main .selected-photo #full-screen").click()
    expect(_viewer(page)).to_be_visible()
    expect(_viewer(page).locator(".viewer-strip h2")).to_have_text("DSCF0007.JPG")
    expect(_line(page).locator(".viewer-mark.kept")).to_have_text("Kept")
    expect(_line(page).locator(".viewer-mark .check")).to_have_count(1)
    expect(_viewer(page).locator(".viewer-panel .pill-mark.kept")).to_have_text("Kept")
    expect(_viewer(page).locator(".pill-pick")).to_have_count(0)
    expect(_img(page)).to_have_attribute("alt", "DSCF0007.JPG, kept")
    expect(_viewer(page)).not_to_contain_text("Photos to compare")


def test_a_click_on_the_big_photo_opens_it(page: Page) -> None:
    """F12, question 11: a click on Copies' big picture is Full screen."""
    _copies(page)
    page.locator("main .pile-photo .photo-frame").click()
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    expect(_viewer(page).locator(".viewer-strip h2")).to_have_text("Three copies of DSCF2042")


def test_names_with_html_in_them(page: Page) -> None:
    """Names, folders and titles reach the viewer as text only."""
    odd = _photo(1, name=f"{HTML}.JPG", folder=HTML)
    _every_photo(page, odd)
    _open_from_selected(page)
    expect(_viewer(page).locator(".viewer-strip h2")).to_have_text(f"{HTML}.JPG")
    expect(_line(page).locator("b")).to_have_text(HTML)  # the stem: no extension
    expect(_img(page)).to_have_attribute("alt", f"{HTML}.JPG")
    expect(_viewer(page).locator("i, b b, img[src='x']")).to_have_count(0)
    page.keyboard.press("Escape")

    world = CopyWorld(
        page,
        (
            a_library(1, "<i>Ana</i> & co", copy_sets=1),
            [_set(1, _copy(1, HTML, f"{HTML}.JPG"), _copy(2, "", f"{HTML}.JPG"))],
        ),
    )
    world.open()
    page.locator("main .pile-photo #full-screen").click()
    expect(_viewer(page).locator(".viewer-strip h2")).to_have_text(f"Two copies of {HTML}")
    expect(_img(page)).to_have_attribute("alt", f"{HTML}.JPG in {HTML}, our pick")
    expect(_viewer(page).locator("i, b b, img[src='x']")).to_have_count(0)


def test_a_double_click_opens_it_and_no_more(page: Page) -> None:
    """One press, one action: a double click on a big picture opens Full screen at Fit; the
    second click does not go on to 100%."""
    _copies(page)
    page.locator("main .pile-photo .photo-frame").dblclick()
    expect(_viewer(page)).to_be_visible()
    round_trip(page)
    expect(_zoom(page)).to_have_attribute("aria-pressed", "false")
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)

    page.goto("about:blank")  # a fresh page for the other screen's made-up server
    _every_photo(page)
    page.locator("main .selected-photo .photo-frame").dblclick()
    expect(_viewer(page)).to_be_visible()
    round_trip(page)
    expect(_zoom(page)).to_have_attribute("aria-pressed", "false")


# --- Screenshots -------------------------------------------------------------------------

# The viewer's pictures are in: each panel's has come (or it has none), the chooser's too.
VIEWER_SETTLED: Final = """() => [...document.querySelectorAll("dialog.viewer img")]
  .every((img) => img.hidden || !img.getAttribute("src")
    || (img.complete && img.naturalWidth > 0))"""


def _viewer_settled(page: Page, src: str = "/preview") -> None:
    """Every panel shows its `src` picture (those with one), and nothing moves any more."""
    for img in _viewer(page).locator(".viewer-panel img:visible").all():
        expect(img).to_have_attribute("src", re.compile(rf"{re.escape(src)}$"))
    until(page, lambda: bool(page.evaluate(VIEWER_SETTLED)))
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)


def _tab_in_viewer(page: Page, target: Locator) -> None:
    """Moves the keyboard focus to `target` with Tab alone, round the viewer's controls."""
    for _ in range(40):
        page.keyboard.press("Tab")
        if target.evaluate("(node) => node === document.activeElement"):
            expect(target).to_be_focused()
            return
    raise AssertionError("Tab never got there")


def test_screenshots_of_full_screen(page: Page, problems: list[str]) -> None:
    """Full screen's states (sketches Z and AB) and its opener on Every photo, with the focus on
    a control reached with Tab. With CULLER_SHOTS set: 7 states, light and dark, 1440 and 1024
    px wide."""
    world = _every_photo(
        page,
        _photo(1, mark="keep"),
        _photo(2),
        _photo(3, mark="set_aside"),
        _photo(4),
    )
    _settled(page)
    _tab_to(page, page.locator("main .selected-photo #full-screen"))
    _tiles_from_the_top(page)
    shoot(page, "every-photo-opener")

    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    _viewer_settled(page)
    _tab_in_viewer(page, _zoom(page))
    shoot(page, "full-fit")

    page.keyboard.press("Enter")
    expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
    _full_shown(page)
    _viewer_settled(page, "/full")
    expect(_line(page)).not_to_contain_text(LOADING)
    _tab_in_viewer(page, _zoom(page))
    shoot(page, "full-100")
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)

    world.holding_full = True
    page.locator("#tile-2").click()
    expect(page.locator("main .selected-name")).to_have_text("DSCF0002.JPG")
    _settled(page)
    _open_from_selected(page)
    _viewer_settled(page)
    _tab_in_viewer(page, _zoom(page))
    page.keyboard.press("Enter")
    expect(_line(page)).to_contain_text(LOADING)
    until(page, lambda: world.fulls.count(2) == 1)
    _viewer_settled(page)
    shoot(page, "full-loading")
    world.release_full()
    _full_shown(page)
    page.keyboard.press("Escape")

    world.full_plan[3] = [(422, BROKEN)] * 3
    page.locator("#tile-3").click()
    expect(page.locator("main .selected-name")).to_have_text("DSCF0003.JPG")
    _settled(page)
    _open_from_selected(page)
    _viewer_settled(page)
    _tab_in_viewer(page, _zoom(page))
    page.keyboard.press("Enter")
    expect(_line(page)).to_contain_text(
        "Full size isn't available. Couldn't read the file: it is damaged."
    )
    _viewer_settled(page)
    shoot(page, "full-unavailable")
    page.keyboard.press("Escape")

    page.goto("about:blank")  # a fresh page for the other screen's made-up server
    _copies(page)
    page.locator("main .pile-photo #full-screen").click()
    expect(_viewer(page)).to_be_visible()
    _viewer_settled(page)
    _tab_in_viewer(page, _viewer(page).get_by_role("button", name="Close"))
    shoot(page, "full-copies")
    page.keyboard.press("Escape")

    page.goto("about:blank")
    keepers = [_photo(7, mark="keep"), _photo(8, mark="keep")]
    PhotoWorld(page, (a_library(2, "Wedding copy"), keepers)).open("keepers")
    expect(page.locator("main .page-count")).to_have_count(1)
    _settled(page)
    page.locator("main .selected-photo #full-screen").click()
    expect(_viewer(page)).to_be_visible()
    _viewer_settled(page)
    _tab_in_viewer(page, _zoom(page))
    shoot(page, "full-keepers")
    only_failed_requests(problems)
