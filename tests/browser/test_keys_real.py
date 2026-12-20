"""The keys with a real Culler and a copy of the synthetic library in a temp folder (6e Task
5): a cull by keyboard only. Marks and stars are in the catalog only: nothing in the library
folder changes, and nothing is moved, sent to the Trash or deleted."""

from __future__ import annotations

import re
from typing import Any, Final

import pytest
from playwright.sync_api import Page, Request, expect

from tests.browser.helpers import round_trip, until
from tests.browser.test_bursts_real import _files, _first_pile, _meta
from tests.browser.test_copies_screen_real import NAME, culler
from tests.browser.test_first_run import App

pytestmark = pytest.mark.browser

__all__ = ["culler"]  # the fixture, for these tests too

SHOWN: Final = "main .pile-photo .reason b"
ROW: Final = """() => {
  const tiles = [...document.querySelectorAll("main .photo-tiles > li")];
  return tiles.filter((one) => one.offsetTop === tiles[0].offsetTop).length;
}"""


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0]


def _posts(page: Page) -> list[str]:
    """The path of every request but a GET from now on."""
    seen: list[str] = []

    def record(request: Request) -> None:
        if request.method != "GET":
            seen.append(request.url.split("/", 3)[3])

    page.on("request", record)
    return seen


def _toast(page: Page, text: str) -> None:
    expect(page.locator(".toast")).to_have_text(text)
    page.evaluate("document.querySelectorAll('.toast').forEach((t) => t.remove())")


def test_a_cull_by_keyboard_only(culler: tuple[App, str]) -> None:
    """Bursts by keys only: P, X, an arrow, U, 4, Space and Escape, A; then Every photo ↓ and X.
    The catalog has the marks and stars as pressed, only marks and stars were sent, and the
    library folder is as it was."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    library_id, pile, total = _first_pile(app)
    photos: list[Any] = pile["photos"]
    assert len(photos) >= 3
    by_stem = {_stem(photo["name"]): photo["id"] for photo in photos}
    order = [photo["id"] for photo in photos]
    pick = pile["pick_photo_id"]

    def shown() -> int:
        return int(by_stem[page.locator(SHOWN).inner_text()])

    def photo(photo_id: int) -> Any:
        return app.get(f"/api/photos/{photo_id}")

    app.open("bursts")
    expect(_meta(page)).to_have_text(f"Pile 1 of {total}")
    expect(page.locator(SHOWN)).to_have_count(1)
    assert shown() == pick
    sent = _posts(page)

    page.keyboard.press("p")
    _toast(page, f"Kept {_stem(next(p['name'] for p in photos if p['id'] == pick))}")
    aside = shown()
    assert aside != pick
    page.keyboard.press("x")
    until(page, lambda: shown() != aside)
    assert photo(pick)["mark"] == "keep"
    assert photo(aside)["mark"] == "set_aside"

    # Back to the shot set aside, by arrow.
    steps = order.index(aside) - order.index(shown())
    for _ in range(abs(steps)):
        page.keyboard.press("ArrowLeft" if steps < 0 else "ArrowRight")
    until(page, lambda: shown() == aside)
    page.keyboard.press("u")
    _toast(page, f"Cleared the mark on {page.locator(SHOWN).inner_text()}")
    assert photo(aside)["mark"] == "none"
    page.keyboard.press("4")
    _toast(page, f"4 stars for {page.locator(SHOWN).inner_text()}")
    assert photo(aside)["rating"] == 4
    assert shown() == aside

    page.keyboard.press("Space")
    viewer = page.get_by_role("dialog", name="Full screen")
    expect(viewer).to_be_visible()
    expect(viewer.locator(".viewer-panel img")).to_have_attribute(
        "src", re.compile(rf"^/api/photos/{aside}/")
    )
    page.keyboard.press("Escape")
    expect(viewer).to_have_count(0)

    page.keyboard.press("a")
    expect(_meta(page)).to_have_text(f"Pile 2 of {total}")
    assert photo(pick)["mark"] == "keep"
    for other in order:
        if other != pick:
            assert photo(other)["mark"] == "set_aside", other
    assert photo(aside)["rating"] == 4  # stars and marks are apart
    assert photo(pick)["rating"] == 0

    # Every photo: ↓ by a row, then X.
    app.open("photos")
    first = app.get(f"/api/libraries/{library_id}/photos?limit=200")["photos"]
    expect(page.locator(f"#tile-{first[0]['id']}")).to_have_attribute("aria-pressed", "true")
    row = int(page.evaluate(ROW))
    below = first[row]
    page.keyboard.press("ArrowDown")
    expect(page.locator(f"#tile-{below['id']}")).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("x")
    _toast(page, f"Set aside {_stem(below['name'])}")
    assert photo(below["id"])["mark"] == "set_aside"

    round_trip(page)
    assert set(sent) <= {"api/photos/mark", "api/photos/rate", f"api/piles/{pile['id']}/keep-pick"}
    assert sent.count(f"api/piles/{pile['id']}/keep-pick") == 1
    assert _files(folder) == before
