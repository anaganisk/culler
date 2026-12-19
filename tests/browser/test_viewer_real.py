"""The viewer with a real Culler and a copy of the synthetic library in a temp folder. It only
looks: nothing in the library folder changes, and only the RAW's full-size picture is made."""

from __future__ import annotations

import re
from typing import Any, Final

import pytest
from PIL import Image, ImageOps
from playwright.sync_api import Browser, Page, expect

from tests.browser.conftest import new_tab
from tests.browser.helpers import a_library, only_failed_requests, until
from tests.browser.test_bursts_real import _files
from tests.browser.test_copies_screen_real import NAME, culler
from tests.browser.test_every_photo import PhotoWorld, _photo
from tests.browser.test_first_run import App

pytestmark = pytest.mark.browser

__all__ = ["culler"]  # the fixture, for these tests too

# The status and the type of an answer, its body left unread.
ANSWER: Final = """async (path) => {
  const response = await fetch(path);
  return [response.status, (response.headers.get("Content-Type") ?? "").split(";")[0]];
}"""


def _find(app: App, library: int, folder: str, name: str) -> dict[str, Any]:
    photos = app.get(f"/api/libraries/{library}/photos?limit=500")["photos"]
    return next(p for p in photos if p["folder"] == folder and p["name"] == name)


def _full_screen_at_100(page: Page, photo_id: int) -> tuple[int, int]:
    """Every photo, the photo chosen, Full screen, 100%: the full-size picture's own size."""
    page.locator(f"#tile-{photo_id}").click()
    page.locator("main .selected-photo #full-screen").click()
    viewer = page.get_by_role("dialog", name="Full screen")
    expect(viewer).to_be_visible()
    viewer.get_by_role("button", name="100%", exact=True).click()
    img = viewer.locator(".viewer-panel img")
    expect(img).to_have_attribute("src", re.compile(r"/full$"), timeout=60_000)
    until(page, lambda: bool(img.evaluate("(i) => i.complete && i.naturalWidth > 0")))
    size = img.evaluate("(i) => [i.naturalWidth, i.naturalHeight]")
    viewer.get_by_role("button", name="Close").click()
    expect(viewer).to_have_count(0)
    return int(size[0]), int(size[1])


def test_full_screen_in_a_real_library(culler: tuple[App, str]) -> None:
    """A JPEG at 100% is the JPEG's own size, passed on; a RAW-only DNG is the photo's size,
    made once into cache/full/. Nothing in the library changes."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    [library] = app.get("/api/libraries")["libraries"]
    jpeg = _find(app, library["id"], "pairs", "IMG_0007.JPG")
    raw = _find(app, library["id"], "raw", "no preview.DNG")
    app.open("photos")
    expect(page.locator("main .page-count")).to_have_count(1)

    with Image.open(folder / "pairs" / "IMG_0007.JPG") as image:
        own = ImageOps.exif_transpose(image).size
    assert _full_screen_at_100(page, jpeg["id"]) == own
    assert _full_screen_at_100(page, raw["id"]) == (raw["width"], raw["height"])

    assert _files(folder) == before
    made = app.home.parent / "culler home" / "cache" / "full"
    pictures = [path for path in made.rglob("*") if path.is_file()]
    assert len(pictures) == 1, pictures  # the DNG's; the JPEG was passed on as it is
    with Image.open(pictures[0]) as image:
        assert image.size == (raw["width"], raw["height"])


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """PhotoWorld answers GET /api/photos/{id}/full with the server's status and type: a
    picture, an unknown photo, and an id out of range."""
    app, address = culler
    [library] = app.get("/api/libraries")["libraries"]
    first = app.get(f"/api/libraries/{library['id']}/photos?limit=1")["photos"][0]
    asks = [f"/api/photos/{first['id']}/full", "/api/photos/999999/full", "/api/photos/0/full"]
    real = [app.page.evaluate(ANSWER, path) for path in asks]
    only_failed_requests(problems)
    with new_tab(chromium, address, problems) as page:
        PhotoWorld(page, (a_library(library["id"], NAME), [_photo(first["id"])]))
        page.goto("/#/home")
        expect(page.locator("main h1")).to_have_count(1)
        fake = [page.evaluate(ANSWER, path) for path in asks]
        only_failed_requests(problems)
    assert real == [[200, "image/jpeg"], [404, "application/json"], [422, "application/json"]]
    assert fake == real
