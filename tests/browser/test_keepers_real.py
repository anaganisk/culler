"""The Keepers screen with a real Culler and a copy of the synthetic library in a temp folder.
Marks only: nothing in the library folder changes, and nothing is moved or emptied."""

from __future__ import annotations

from typing import Any, Final

import pytest
from playwright.sync_api import Browser, expect

from tests.browser.conftest import new_tab
from tests.browser.helpers import a_library, only_failed_requests, shape_of
from tests.browser.test_bursts_real import _files
from tests.browser.test_copies_screen_real import NAME, POST, culler
from tests.browser.test_every_photo import PhotoWorld, _photo
from tests.browser.test_first_run import App

pytestmark = pytest.mark.browser

__all__ = ["culler"]  # the fixture, for these tests too

ANSWER: Final = """async (path) => {
  const response = await fetch(path);
  return [response.status, await response.json()];
}"""


def _keep_two(app: App) -> tuple[str, list[Any]]:
    """The library's address and two of its photos, marked Keep through the API."""
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}"
    assert app.get(f"{here}/photos?show=keep&limit=1")["total"] == 0
    two = app.get(f"{here}/photos?limit=120")["photos"][3:5]
    ids = [photo["id"] for photo in two]
    marked = app.page.evaluate(POST, ["/api/photos/mark", {"photo_ids": ids, "mark": "keep"}])
    assert marked == {"changed": 2}
    return here, two


def test_keepers_in_a_real_library(culler: tuple[App, str]) -> None:
    """Exactly the two photos kept through the API are on Keepers; Set aside from the screen
    changes the mark; nothing on disk changes."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    here, two = _keep_two(app)

    app.open("keepers")
    expect(page.locator("main .page-count")).to_have_text("Photos 1\N{EN DASH}2 of 2")
    tiles = page.locator("main .photo-tile")
    expect(tiles).to_have_count(2)
    kept = app.get(f"{here}/photos?show=keep&limit=120")["photos"]
    assert [tile.get_attribute("id") for tile in tiles.all()] == [f"tile-{p['id']}" for p in kept]
    assert {photo["id"] for photo in kept} == {photo["id"] for photo in two}
    expect(page.locator("nav [aria-current=page]")).to_have_text("Keepers 2 photos")

    first = kept[0]
    page.get_by_role("button", name="Set aside", exact=True).click()
    stem = str(first["name"]).rsplit(".", 1)[0]
    expect(page.locator(".toast")).to_have_text(f"Set aside {stem}")
    expect(page.locator(f"#tile-{first['id']}")).to_have_attribute(
        "aria-label", f"{stem}, set aside"
    )
    expect(page.locator("nav [aria-current=page]")).to_have_text("Keepers 1 photo")
    assert app.get(f"/api/photos/{first['id']}")["mark"] == "set_aside"
    assert app.get(f"{here}/photos?show=keep&limit=120")["total"] == 1
    assert _files(folder) == before


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """PhotoWorld answers /photos?show=keep and /photo-filters?show=keep with the server's keys
    at every level, and refuses /photo-filters?show=x with the server's answer."""
    app, address = culler
    here, two = _keep_two(app)
    library_id = int(here.rsplit("/", 1)[1])
    asks = [f"{here}/photos?show=keep&limit=120", f"{here}/photo-filters?show=keep"]
    refusals = [f"{here}/photo-filters?show=x", "/api/libraries/999/photo-filters?show=keep"]
    real: list[Any] = [app.page.evaluate(ANSWER, path) for path in asks]
    real_refusals = [app.page.evaluate(ANSWER, path) for path in refusals]
    only_failed_requests(problems)  # the refusals
    assert real[0][1]["total"] == 2
    month = real[1][1]["months"][0]["month"]
    with new_tab(chromium, address, problems) as page:
        photos = [
            _photo(two[0]["id"] + n, taken_at=f"{month}-15 10:00:{n:02d}.000", mark="keep")
            for n in range(3)
        ]
        PhotoWorld(page, (a_library(library_id, NAME), photos))
        page.goto("/#/home")
        expect(page.locator("main h1")).to_have_count(1)
        fake = [page.evaluate(ANSWER, path) for path in asks]
        fake_refusals = [page.evaluate(ANSWER, path) for path in refusals]
        only_failed_requests(problems)
    for (real_status, real_json), (fake_status, fake_json) in zip(real, fake, strict=True):
        assert (fake_status, shape_of(fake_json)) == (real_status, shape_of(real_json))
    assert fake_refusals == real_refusals
    assert [status for status, _ in real_refusals] == [422, 404]
