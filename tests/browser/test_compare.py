"""Compare (F8, F12, F13, F15, sketch AA): 2 to 4 photos side by side from Bursts and Soft, the
chooser, the layouts, and one view for every panel at 100%, with made-up servers. A real
library is in test_compare_real.py."""

from __future__ import annotations

import re
from itertools import pairwise
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Locator, Page, expect

from tests.browser.conftest import new_tab
from tests.browser.helpers import a_library, css_of, listen, round_trip, texts_of, until
from tests.browser.shots import shoot
from tests.browser.test_bursts import PileWorld, _photo, _pile, _plain
from tests.browser.test_bursts import _settled as bursts_settled
from tests.browser.test_bursts import _tab_to as bursts_tab_to
from tests.browser.test_bursts import _world as bursts_world
from tests.browser.test_home import _job
from tests.browser.test_soft import SoftWorld, _soft
from tests.browser.test_soft import _photo as _soft_photo
from tests.browser.test_soft import _settled as soft_settled
from tests.browser.test_soft import _world as soft_world
from tests.browser.test_viewer import _drag, _tab_in_viewer, _token, _viewer_settled

pytestmark = pytest.mark.browser

Json = dict[str, Any]
DAY: Final = "2024-11-02"
NOTES: Final = [
    "Our pick",
    "A hair softer",
    "Just as sharp",
    "Blurry, probably a miss",
    "Eyes shut",
]
LONG_LINE: Final = (
    "is the sharpest of the five, with no blown highlights, the eyes open and nothing in the "
    "way of the faces in any part of the frame."
)

# Every panel: where it is, where its photo is drawn in it, and the picture it has.
PANELS: Final = """() => [...document.querySelectorAll("dialog.viewer .viewer-panel")].map((p) => {
  const img = p.querySelector("img");
  const b = p.getBoundingClientRect();
  const i = img.getBoundingClientRect();
  return {
    panel: { left: b.left, top: b.top, width: b.width, height: b.height },
    img: { left: i.left - b.left, top: i.top - b.top, width: i.width, height: i.height },
    natural: [img.naturalWidth, img.naturalHeight],
    src: img.getAttribute("src"),
    done: img.complete && img.naturalWidth > 0,
  };
})"""


# --- Made-up worlds ----------------------------------------------------------------------


def _five(pile_id: int = 7, line: str = "is about as sharp as the sharpest.") -> Json:
    """A burst of five, DSCF2041 to DSCF2045, our pick first; `line` is each one's reason."""
    return _pile(
        pile_id,
        "burst",
        *[
            _photo(
                2041 + n,
                f"DSCF{2041 + n}.JPG",
                f"{DAY} 07:42:1{n}",
                note=NOTES[n],
                line=line,
            )
            for n in range(5)
        ],
    )


def _bursts(page: Page, *piles: Json) -> PileWorld:
    world = PileWorld(page, (a_library(1, "2024", bursts=len(piles)), list(piles)))
    world.open()
    return world


def _viewer(page: Page) -> Locator:
    return page.locator("dialog.viewer")


def _zoom(page: Page) -> Locator:
    return _viewer(page).get_by_role("button", name="100%", exact=True)


def _lines(page: Page) -> Locator:
    return _viewer(page).locator(".viewer-line")


def _choices(page: Page) -> Locator:
    return _viewer(page).locator(".viewer-chooser button")


def _choice(page: Page, alt: str) -> Locator:
    """The chooser's toggle for the photo whose alt text is `alt`, shown or not."""
    name = re.compile(rf"^{re.escape(alt)}(, shown)?$")
    return _viewer(page).locator(".viewer-chooser").get_by_role("button", name=name)


def _toggle(page: Page, alt: str) -> None:
    """By keyboard: the strip may scroll each toggle to the same spot, and two clicks on one
    spot within half a second are one press (press.js)."""
    _choice(page, alt).press("Enter")


def _panels(page: Page) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = page.evaluate(PANELS)
    return found


def _near(a: float, b: float, by: float = 1.0) -> bool:
    return abs(a - b) <= by


def _fractions(page: Page) -> list[tuple[float, float]]:
    """The fraction of each photo at the middle of its panel, read back from where it is."""
    return [
        (
            (one["panel"]["width"] / 2 - one["img"]["left"]) / one["img"]["width"],
            (one["panel"]["height"] / 2 - one["img"]["top"]) / one["img"]["height"],
        )
        for one in _panels(page)
    ]


def _all_full(page: Page) -> None:
    """Every panel has its full-size picture, and the browser knows its size."""
    until(page, lambda: all(p["done"] and p["src"].endswith("/full") for p in _panels(page)))


def _open(page: Page, button: str) -> None:
    page.locator(f"main .pile-photo #{button}").click()
    expect(_viewer(page)).to_be_visible()


def _no_mat_inside(page: Page) -> None:
    """F8: on an axis where a photo is larger than its panel, no mat shows within its reach."""
    for one in _panels(page):
        panel, img = one["panel"], one["img"]
        for start, length, room in (("left", "width", "width"), ("top", "height", "height")):
            if img[length] > panel[room]:
                assert img[start] <= 0.5, one
                assert img[start] + img[length] >= panel[room] - 0.5, one


# --- Opening it --------------------------------------------------------------------------


def test_compare_from_bursts(page: Page) -> None:
    """F12, F13, sketch AA: Compare shows our pick, the shot on show, then the pile's order, up
    to 4, 2 x 2; the strip says each in that order with its caption; the chooser has the five,
    four pressed, the fifth off."""
    _bursts(page, _five())
    page.locator("#shot-2043").click()
    expect(page.locator("main .pile-photo .reason-row #compare")).to_have_text("Compare")
    _open(page, "compare")
    viewer = page.get_by_role("dialog", name="Compare 4 photos")
    expect(viewer).to_be_visible()
    expect(_zoom(page)).to_be_focused()
    expect(viewer.locator(".viewer-panel")).to_have_count(4)
    alts = [img.get_attribute("alt") for img in viewer.locator(".viewer-panel img").all()]
    assert alts == ["DSCF2041, our pick", "DSCF2043", "DSCF2042", "DSCF2044"]
    expect(viewer.locator(".viewer-name")).to_have_text(["2041", "2043", "2042", "2044"])
    expect(viewer.locator(".viewer-panel .pill-pick")).to_have_count(1)
    expect(viewer.locator(".viewer-panel").first.locator(".pill-pick")).to_have_text("Our pick")
    # 2 x 2.
    boxes = [one["panel"] for one in _panels(page)]
    assert _near(boxes[0]["top"], boxes[1]["top"]) and _near(boxes[2]["top"], boxes[3]["top"])
    assert boxes[2]["top"] > boxes[0]["top"] + boxes[0]["height"] - 1
    assert _near(boxes[0]["left"], boxes[2]["left"]) and boxes[1]["left"] > boxes[0]["left"]

    expect(_lines(page).locator("b")).to_have_text(["DSCF2041", "DSCF2043", "DSCF2042", "DSCF2044"])
    expect(_lines(page).locator(".viewer-caption")).to_have_text(
        ["Our pick", "Just as sharp", "A hair softer", "Blurry, probably a miss"]
    )
    expect(_lines(page).first.locator(".viewer-caption.pick")).to_have_count(1)

    chooser = viewer.locator(".viewer-chooser")
    expect(chooser).to_contain_text("Photos to compare")
    expect(chooser).to_contain_text("Up to 4 at a time.")
    expect(_choices(page)).to_have_count(5)
    names = [button.get_attribute("aria-label") for button in _choices(page).all()]
    assert names == [
        "DSCF2041, our pick, shown",
        "DSCF2043, shown",
        "DSCF2042, shown",
        "DSCF2044, shown",
        "DSCF2045",
    ]
    pressed = [button.get_attribute("aria-pressed") for button in _choices(page).all()]
    assert pressed == ["true", "true", "true", "true", "false"]
    expect(_choice(page, "DSCF2045")).to_have_attribute("aria-disabled", "true")
    for alt in ("DSCF2041, our pick", "DSCF2043", "DSCF2042", "DSCF2044"):
        expect(_choice(page, alt)).not_to_have_attribute("aria-disabled", "true")
    # The toggles' pictures say nothing of their own: the button's name says it.
    expect(chooser.locator("img")).to_have_count(5)
    assert {img.get_attribute("alt") for img in chooser.locator("img").all()} == {""}


def test_the_chooser(page: Page) -> None:
    """Sketch AA, F15: a photo taken out leaves 3 in a row, announced; the fifth can come in
    then; the last one shown can't be taken out. Full screen from Bursts is one photo, and the
    chooser adds up to 3 more. A photo taken out and put back at 100% isn't asked for again."""
    world = _bursts(page, _five())
    _open(page, "compare")
    said = listen(page)
    _choice(page, "DSCF2042").click()
    expect(page.get_by_role("dialog", name="Compare 3 photos")).to_be_visible()
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(3)
    until(page, lambda: "Comparing 3 photos" in said())
    boxes = [one["panel"] for one in _panels(page)]
    assert all(_near(box["top"], boxes[0]["top"]) for box in boxes)  # in a row
    assert boxes[0]["left"] < boxes[1]["left"] < boxes[2]["left"]
    expect(_choice(page, "DSCF2042")).to_have_attribute("aria-pressed", "false")
    expect(_choice(page, "DSCF2042")).to_have_attribute("aria-label", "DSCF2042")
    expect(_choice(page, "DSCF2045")).not_to_have_attribute("aria-disabled", "true")
    expect(_lines(page).locator("b")).to_have_text(["DSCF2041", "DSCF2043", "DSCF2044"])
    expect(_choice(page, "DSCF2042")).to_be_focused()

    # At 100%, the fifth comes in and is asked for; one taken out and put back is not again.
    _zoom(page).click()
    _all_full(page)
    _toggle(page, "DSCF2045")
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(4)
    _all_full(page)
    _toggle(page, "DSCF2043")
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(3)
    _toggle(page, "DSCF2043")
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(4)
    _all_full(page)
    round_trip(page)
    assert sorted(world.fulls) == [2041, 2043, 2044, 2045]
    expect(_lines(page).locator("b")).to_have_text(["DSCF2041", "DSCF2043", "DSCF2044", "DSCF2045"])

    # Down to one: the last one shown can't be taken out.
    for alt in ("DSCF2043", "DSCF2044", "DSCF2045"):
        _toggle(page, alt)
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    until(page, lambda: said()[-1:] == ["Comparing 1 photo"])
    last = _choice(page, "DSCF2041, our pick")
    expect(last).to_have_attribute("aria-disabled", "true")
    last.press("Enter")
    round_trip(page)
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(1)
    expect(last).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)

    # Full screen from Bursts: the shot on show, and the pile to add from.
    page.locator("#shot-2044").click()
    _open(page, "full-screen")
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(1)
    expect(_viewer(page).locator(".viewer-panel img")).to_have_attribute("alt", "DSCF2044")
    expect(_choices(page)).to_have_count(5)
    expect(_choice(page, "DSCF2044")).to_have_attribute("aria-disabled", "true")
    for alt in ("DSCF2041, our pick", "DSCF2042", "DSCF2043"):
        _toggle(page, alt)
    expect(page.get_by_role("dialog", name="Compare 4 photos")).to_be_visible()
    expect(_choice(page, "DSCF2045")).to_have_attribute("aria-disabled", "true")
    _toggle(page, "DSCF2045")
    round_trip(page)
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(4)
    expect(_choice(page, "DSCF2044")).not_to_have_attribute("aria-disabled", "true")


@pytest.mark.parametrize("width", [1440, 1024, 800])
def test_compare_layouts(page: Page, width: int) -> None:
    """Sketch AA: 2 and 3 side by side, 4 in 2 x 2, parted by a --gap-2 line of --card; below
    900 px 2 and 3 stand in one column. The window and no more: nothing scrolls."""
    page.set_viewport_size({"width": width, "height": 900})
    _bursts(page, _five())
    _open(page, "full-screen")
    area = _viewer(page).locator(".viewer-panels")
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(1)
    order = ["DSCF2042", "DSCF2043", "DSCF2044"]
    for n, alt in enumerate(order, start=2):
        _toggle(page, alt)
        expect(_viewer(page).locator(".viewer-panel")).to_have_count(n)
        room = area.bounding_box()
        assert room
        boxes = [one["panel"] for one in _panels(page)]
        if n == 4:
            rows = [boxes[:2], boxes[2:]]
            columns = 2
        elif width >= 900:
            rows = [boxes]
            columns = n
        else:
            rows = [[box] for box in boxes]
            columns = 1
        for row in rows:
            assert all(_near(box["top"], row[0]["top"]) for box in row), boxes
            for one, other in pairwise(row):
                assert _near(other["left"] - (one["left"] + one["width"]), 2), boxes
            assert _near(sum(box["width"] for box in row) + 2 * (columns - 1), room["width"], 2)
        for above, below in pairwise(rows):
            assert _near(below[0]["top"] - (above[0]["top"] + above[0]["height"]), 2), boxes
        heights = sum(row[0]["height"] for row in rows) + 2 * (len(rows) - 1)
        assert _near(heights, room["height"], 2), boxes
        assert css_of(area, "backgroundColor") == _token(page, "card")
        stays = """(node) =>
          node.scrollHeight <= node.clientHeight && node.scrollWidth <= node.clientWidth"""
        assert _viewer(page).evaluate(stays)
        assert area.evaluate(stays)


# --- One view for every panel ------------------------------------------------------------


def _four_with_a_portrait(page: Page) -> PileWorld:
    """A burst of four, the last one upright (its pictures too); Compare is open."""
    pile = _pile(
        8,
        "burst",
        *[
            _photo(
                2051 + n,
                f"DSCF{2051 + n}.JPG",
                f"{DAY} 07:45:0{n}",
                width=4000 if n == 3 else 6000,
                height=6000 if n == 3 else 4000,
            )
            for n in range(4)
        ],
    )
    world = PileWorld(page, (a_library(1, "2024", bursts=1), [pile]))
    world.portrait.add(2054)
    world.open()
    _open(page, "compare")
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(4)
    return world


@pytest.mark.parametrize("scale", [1, 2])
def test_synced_zoom_and_pan(
    culler_app: str, chromium: Browser, problems: list[str], scale: int
) -> None:
    """F8, Review Focus 4: a click in panel 2 goes to 100% on that spot in every panel; a drag
    in panel 3 moves them all by its own photo's scale; the upright shot stays in step; and no
    mat shows inside any photo at the edges."""
    with new_tab(chromium, culler_app, problems, scale=scale) as page:
        world = _four_with_a_portrait(page)
        second = _panels(page)[1]
        panel, img = second["panel"], second["img"]
        page.mouse.click(
            panel["left"] + img["left"] + img["width"] * 0.35,
            panel["top"] + img["top"] + img["height"] * 0.35,
        )
        expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
        _all_full(page)
        assert sorted(world.fulls) == [2051, 2052, 2053, 2054]
        naturals = [one["natural"] for one in _panels(page)]
        assert naturals == [[3000, 2000]] * 3 + [[2000, 3000]]
        for one in _panels(page):
            assert _near(one["img"]["width"], one["natural"][0] / scale)
            assert _near(one["img"]["height"], one["natural"][1] / scale)
        for x, y in _fractions(page):
            assert _near(x, 0.35, 0.01) and _near(y, 0.35, 0.01), _fractions(page)

        # A drag of 60 x 40 CSS px in panel 3 (3,000 x 2,000): the view moves by its scale.
        third = _panels(page)[2]["panel"]
        mx = third["left"] + third["width"] / 2
        my = third["top"] + third["height"] / 2
        _drag(page, mx, my, -60, -40)
        want_x = 0.35 + 60 * scale / 3000
        want_y = 0.35 + 40 * scale / 2000
        for x, y in _fractions(page):
            assert _near(x, want_x, 0.01) and _near(y, want_y, 0.01), _fractions(page)

        # Far past the corner, from panel 4: no mat in any photo, and the way back answers.
        fourth = _panels(page)[3]["panel"]
        corner = (fourth["left"] + 20, fourth["top"] + 20)
        _drag(page, *corner, fourth["width"] - 40, fourth["height"] - 40)
        _drag(page, *corner, fourth["width"] - 40, fourth["height"] - 40)
        _no_mat_inside(page)
        before = [one["img"]["left"] for one in _panels(page)]
        _drag(page, mx, my, -30, 0)
        after = [one["img"]["left"] for one in _panels(page)]
        assert any(not _near(a, b, 0.5) for a, b in zip(before, after, strict=True)), after
        _no_mat_inside(page)
        # Shift+arrows to the far corner: every panel follows, none shows mat.
        for _ in range(20):
            page.keyboard.press("Shift+ArrowRight")
            page.keyboard.press("Shift+ArrowDown")
        _no_mat_inside(page)
        for one in _panels(page):
            panel, img = one["panel"], one["img"]
            if img["width"] > panel["width"]:
                assert _near(img["left"] + img["width"], panel["width"]), one
    assert problems == []


@pytest.mark.parametrize("scale", [2])
def test_each_panel_at_its_own_100(
    culler_app: str, chromium: Browser, problems: list[str], scale: int
) -> None:
    """F8, F9: a photo of 6,000 x 4,000 beside one of 3,000 x 2,000, each at its own 100%."""
    with new_tab(chromium, culler_app, problems, scale=scale) as page:
        pile = _pile(
            9,
            "burst",
            _photo(2061, "DSCF2061.JPG", f"{DAY} 08:00:00", width=6000, height=4000),
            _photo(2062, "DSCF2062.JPG", f"{DAY} 08:00:01", width=3000, height=2000),
        )
        world = PileWorld(page, (a_library(1, "2024", bursts=1), [pile]))
        world.full_sizes = {2061: (6000, 4000), 2062: (3000, 2000)}
        world.open()
        _open(page, "compare")
        _zoom(page).click()
        _all_full(page)
        panels = _panels(page)
        assert [one["natural"] for one in panels] == [[6000, 4000], [3000, 2000]]
        for one in panels:
            assert _near(one["img"]["width"], one["natural"][0] / scale), one
            assert _near(one["img"]["height"], one["natural"][1] / scale), one
    assert problems == []


# --- Soft, and piles with nothing to compare ---------------------------------------------


def test_compare_from_soft(page: Page) -> None:
    """F12, F13: a soft photo in a pile is compared with the sharpest, "Soft" and "The sharpest",
    and there is no chooser; Full screen is the soft photo alone; a soft photo alone has no
    Compare."""
    sharpest = _soft_photo(2042, "DSCF2042.JPG", f"{DAY} 07:42:13", pile_id=7, mark="keep")
    world = SoftWorld(
        page,
        (
            a_library(1, "2024"),
            [
                _soft(2041, "DSCF2041.JPG", sharpest=sharpest),
                _soft(4100, "DSCF4100.JPG", kind=None),
            ],
        ),
    )
    world.open()
    expect(page.locator("main .pile-photo .reason-row #compare")).to_have_text("Compare")
    _open(page, "compare")
    viewer = page.get_by_role("dialog", name="Compare 2 photos")
    expect(viewer).to_be_visible()
    expect(viewer.locator(".viewer-panel")).to_have_count(2)
    expect(_lines(page).locator("b")).to_have_text(["DSCF2041", "DSCF2042"])
    expect(_lines(page).locator(".viewer-caption")).to_have_text(["Soft", "The sharpest"])
    expect(_lines(page).nth(1).locator(".viewer-mark.kept")).to_have_text("Kept")
    expect(viewer.locator(".viewer-panel").nth(1).locator(".pill-mark.kept")).to_have_text("Kept")
    expect(viewer.locator(".pill-pick")).to_have_count(0)
    alts = [img.get_attribute("alt") for img in viewer.locator(".viewer-panel img").all()]
    assert alts == ["DSCF2041.JPG, soft", "DSCF2042, the sharpest, kept"]
    expect(viewer.locator(".viewer-chooser")).to_have_count(0)
    expect(viewer).not_to_contain_text("Photos to compare")
    strip = viewer.locator(".viewer-strip")
    expect(strip.locator(".viewer-place")).to_have_text("1 of 2")
    expect(strip.locator("h2")).to_have_text("Soft next to the rest of its burst")
    _zoom(page).click()
    _all_full(page)
    assert sorted(world.fulls) == [2041, 2042]
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)

    _open(page, "full-screen")
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(1)
    expect(_lines(page).locator(".viewer-caption")).to_have_text(["Soft"])
    expect(_viewer(page).locator(".viewer-chooser")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)

    page.get_by_role("button", name="Next photo", exact=True).press("Enter")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("DSCF4100")
    expect(page.locator("main #full-screen")).to_be_visible()
    expect(page.locator("main #compare")).to_have_count(0)
    # A click on the big picture is Full screen too.
    page.locator("main .pile-photo .photo-frame").click()
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()


def test_no_compare_for_a_pile_of_one_shot_left(page: Page) -> None:
    """A pile with one shot has nothing to compare: Full screen only, and no chooser."""
    one = _pile(5, "burst", _photo(2071, "DSCF2071.JPG", f"{DAY} 09:00:00"))
    _bursts(page, one)
    expect(page.locator("main #full-screen")).to_be_visible()
    expect(page.locator("main #compare")).to_have_count(0)
    page.locator("main .pile-photo .photo-frame").click()
    expect(page.get_by_role("dialog", name="Full screen")).to_be_visible()
    expect(_viewer(page).locator(".viewer-chooser")).to_have_count(0)


# --- The screen behind -------------------------------------------------------------------


def test_the_screen_behind_stays(page: Page) -> None:
    """F6, Review Focus 5: the pile is decided in another tab while Compare is open: the viewer
    is unchanged and sends nothing; closed, the screen shows the next pile, and the focus is on
    its Compare."""
    world = _bursts(page, _five(), _plain(9))
    _open(page, "compare")
    strip = _viewer(page).locator(".viewer-strip")
    before = texts_of(strip)
    alts = [img.get_attribute("alt") for img in _viewer(page).locator("img").all()]
    for photo in world.piles[1][0]["photos"]:
        world._set(photo["id"], "keep")
    # Another tab looked again, and this one hears of it: the screen loads its pile again.
    world.libraries[0] = {**world.libraries[0], "last_scan": world.libraries[0]["last_scan"] + 1}
    world.job = _job("done", library_id=1, step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(page.locator("main .pile-photo .reason b")).to_have_text("IMG_10090")
    assert texts_of(strip) == before
    assert [img.get_attribute("alt") for img in _viewer(page).locator("img").all()] == alts
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(4)
    round_trip(page)
    assert world.sent == []
    page.keyboard.press("Escape")
    expect(_viewer(page)).to_have_count(0)
    expect(page.locator("main #compare")).to_be_focused()


def test_compare_keys(page: Page) -> None:
    """K13: in Compare P, X, U, 1 to 5 and the left and right arrows at Fit send nothing and
    say nothing; the strip says "Close to decide."; at 100% the arrows pan; C closes Compare,
    and so does Space, the focus back on Compare."""
    world = _bursts(page, _five(), _plain(9))
    _open(page, "compare")
    strip = _viewer(page).locator(".viewer-strip")
    expect(strip.get_by_text("Close to decide.")).to_be_visible()
    alts = [img.get_attribute("alt") for img in _viewer(page).locator(".viewer-panel img").all()]
    said = listen(page)
    for key in ("p", "x", "u", "1", "2", "3", "4", "5", "ArrowLeft", "ArrowRight", "a", "s"):
        page.keyboard.press(key)
    page.wait_for_timeout(300)
    round_trip(page)
    assert world.sent == []
    assert said() == []
    expect(_viewer(page).locator(".viewer-panel")).to_have_count(4)
    assert [i.get_attribute("alt") for i in _viewer(page).locator(".viewer-panel img").all()] == (
        alts
    )
    expect(_viewer(page).locator(".toast")).to_have_count(0)

    _zoom(page).click()
    _all_full(page)
    start = _fractions(page)
    page.keyboard.press("ArrowRight")
    moved = _fractions(page)
    assert all(b[0] > a[0] for a, b in zip(start, moved, strict=True)), (start, moved)

    page.keyboard.press("c")
    expect(_viewer(page)).to_have_count(0)
    expect(page.locator("main #compare")).to_be_focused()
    page.keyboard.press("c")
    expect(page.get_by_role("dialog", name="Compare 4 photos")).to_be_visible()
    page.keyboard.press("Space")
    expect(_viewer(page)).to_have_count(0)
    round_trip(page)
    expect(_viewer(page)).to_have_count(0)
    expect(page.locator("main #compare")).to_be_focused()
    assert world.sent == []


# --- The reason row ----------------------------------------------------------------------


@pytest.mark.parametrize("width", [1024, 1440])
def test_the_reason_row_fits(page: Page, width: int) -> None:
    """F12: Show sharp areas, Full screen and Compare on one row inside the card; a long
    reason wraps above them."""
    page.set_viewport_size({"width": width, "height": 900})
    _bursts(page, _five(line=LONG_LINE))
    row = page.locator("main .pile-photo .reason-row")
    buttons = [row.locator(f"#{one}") for one in ("sharp-areas", "full-screen", "compare")]
    expect(buttons[2]).to_be_visible()
    boxes = [button.bounding_box() for button in buttons]
    card = page.locator("main .pile-photo").bounding_box()
    reason = row.locator(".reason").bounding_box()
    assert card and reason and all(boxes)
    mids = [box["y"] + box["height"] / 2 for box in boxes if box]
    assert max(mids) - min(mids) < 2, boxes
    lefts = [box["x"] for box in boxes if box]
    assert lefts == sorted(lefts)
    for box in boxes:
        assert box
        assert box["x"] >= card["x"] and box["x"] + box["width"] <= card["x"] + card["width"]
    assert reason["y"] + reason["height"] <= min(box["y"] for box in boxes if box) + 1


# --- Screenshots -------------------------------------------------------------------------


def test_screenshots_of_compare(page: Page, problems: list[str]) -> None:
    """Compare's states (sketches AA and AB) and the openers on Bursts, with the focus on a
    control reached with Tab. With CULLER_SHOTS set: 5 states, light and dark, 1440 and 1024
    px wide."""
    bursts_world(page).open()
    bursts_settled(page)
    bursts_tab_to(page, page.locator("main .pile-photo #compare"))
    shoot(page, "bursts-openers")

    page.keyboard.press("Enter")
    expect(page.get_by_role("dialog", name="Compare 3 photos")).to_be_visible()
    _viewer_settled(page)
    _tab_in_viewer(page, _zoom(page))
    shoot(page, "compare-3")
    page.keyboard.press("Escape")

    page.goto("about:blank")  # a fresh page for the other world's made-up server
    _bursts(page, _five())
    page.locator("#shot-2043").click()
    bursts_settled(page, 2043)
    _open(page, "compare")
    expect(page.get_by_role("dialog", name="Compare 4 photos")).to_be_visible()
    _viewer_settled(page)
    _tab_in_viewer(page, _choice(page, "DSCF2045"))
    shoot(page, "compare-4")

    _tab_in_viewer(page, _zoom(page))
    page.keyboard.press("Enter")
    expect(_zoom(page)).to_have_attribute("aria-pressed", "true")
    _all_full(page)
    _viewer_settled(page, "/full")
    shoot(page, "compare-4-100")
    page.keyboard.press("Escape")

    page.goto("about:blank")
    soft_world(page).open()
    soft_settled(page, 2041)
    _open(page, "compare")
    expect(page.get_by_role("dialog", name="Compare 2 photos")).to_be_visible()
    _viewer_settled(page)
    _tab_in_viewer(page, _zoom(page))
    shoot(page, "compare-2-soft")
    assert problems == []
