"""Compare with a real Culler and a copy of the synthetic library in a temp folder. It only
looks: nothing in the library folder changes, and nothing but GETs is sent."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Final

import pytest
from PIL import Image, ImageOps
from playwright.sync_api import Browser, Page, Request, expect

from tests.browser.conftest import new_tab
from tests.browser.helpers import a_library, only_failed_requests
from tests.browser.test_bursts import PileWorld, _photo, _pile
from tests.browser.test_bursts_real import _files, _first_pile
from tests.browser.test_compare import PANELS
from tests.browser.test_copies_screen_real import NAME, culler
from tests.browser.test_first_run import App
from tests.browser.test_soft import SoftWorld, _soft
from tests.browser.test_viewer_real import ANSWER

pytestmark = pytest.mark.browser

__all__ = ["culler"]  # the fixture, for these tests too

FULL: Final = re.compile(r"/api/photos/(\d+)/full$")


def _own_size(app: App, photo: dict[str, object]) -> tuple[int, int]:
    """The size of the full-size picture: the JPEG's own (upright), passed on as it is, or the
    photo's size when Culler makes one."""
    files = app.get(f"/api/photos/{photo['id']}")["files"]
    jpeg = next((file for file in files if file["role"] in ("jpeg", "image")), None)
    if jpeg is None:
        return int(str(photo["width"])), int(str(photo["height"]))
    with Image.open(app.home / NAME / jpeg["rel_path"]) as image:
        width, height = ImageOps.exif_transpose(image).size
    return width, height


def test_compare_in_a_real_library(culler: tuple[App, str]) -> None:
    """Bursts on a real burst, Compare, 100%: one full-size picture asked for per panel, each
    at its own size, one picture pixel to one screen pixel. Nothing in the library changes."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    _, pile, total = _first_pile(app)
    fulls: list[int] = []
    sent: list[str] = []

    def record(request: Request) -> None:
        if request.method != "GET":
            sent.append(f"{request.method} {request.url}")
        found = FULL.search(request.url)
        if found:
            fulls.append(int(found[1]))

    page.on("request", record)
    app.open("bursts")
    expect(page.locator("main .pile-meta span").first).to_have_text(f"Pile 1 of {total}")
    page.locator("main .pile-photo #compare").click()
    shown = min(len(pile["photos"]), 4)
    viewer = page.get_by_role("dialog", name=f"Compare {shown} photos")
    expect(viewer).to_be_visible()
    viewer.get_by_role("button", name="100%", exact=True).click()

    page.wait_for_function(
        """() => [...document.querySelectorAll("dialog.viewer .viewer-panel img")].every(
          (img) => /\\/full$/.test(img.getAttribute("src") ?? "") && img.complete
                   && img.naturalWidth > 0)""",
        timeout=60_000,  # a RAW may be made into a full-size picture first
    )
    panels = page.evaluate(PANELS)
    names = [line.inner_text() for line in viewer.locator(".viewer-line b").all()]
    by_stem = {p["name"].rsplit(".", 1)[0]: p for p in pile["photos"]}
    photos = [by_stem[name] for name in names]
    assert len(panels) == shown
    assert sorted(fulls) == sorted(photo["id"] for photo in photos)  # one each
    for one, photo in zip(panels, photos, strict=True):
        assert tuple(one["natural"]) == _own_size(app, photo), (one, photo)
        assert abs(one["img"]["width"] - one["natural"][0]) <= 1, one
        assert abs(one["img"]["height"] - one["natural"][1]) <= 1, one

    viewer.get_by_role("button", name="Close").click()
    expect(viewer).to_have_count(0)
    assert sent == []
    assert _files(folder) == before


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """PileWorld and SoftWorld answer GET /api/photos/{id}/full with the server's status and
    type: a picture, an unknown photo, and an id out of range."""
    app, address = culler
    _, pile, _ = _first_pile(app)
    first = pile["photos"][0]["id"]
    asks = [f"/api/photos/{first}/full", "/api/photos/999999/full", "/api/photos/0/full"]
    real = [app.page.evaluate(ANSWER, path) for path in asks]
    only_failed_requests(problems)
    assert real == [[200, "image/jpeg"], [404, "application/json"], [422, "application/json"]]
    [library] = app.get("/api/libraries")["libraries"]
    worlds: dict[str, Callable[[Page], object]] = {
        "PileWorld": lambda page: PileWorld(
            page,
            (
                a_library(library["id"], NAME),
                [_pile(1, "burst", _photo(first, "A.JPG"), _photo(first + 99_000, "B.JPG"))],
            ),
        ),
        "SoftWorld": lambda page: SoftWorld(
            page, (a_library(library["id"], NAME), [_soft(first, "A.JPG")])
        ),
    }
    for name, world in worlds.items():
        with new_tab(chromium, address, problems) as page:
            world(page)
            page.goto("/#/home")
            expect(page.locator("main h1")).to_have_count(1)
            fake = [page.evaluate(ANSWER, path) for path in asks]
            only_failed_requests(problems)
        assert fake == real, name
