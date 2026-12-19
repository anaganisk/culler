"""Stars with a real Culler and a copy of the synthetic library in a temp folder (6e Task 3).
Stars are in the catalog only: nothing in the library folder changes, nothing is moved."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.browser.conftest import new_tab
from tests.browser.helpers import a_library, only_failed_requests
from tests.browser.test_bursts import PileWorld
from tests.browser.test_bursts import _reference_world as _bursts_world
from tests.browser.test_bursts_real import _files
from tests.browser.test_copies_screen import CopyWorld
from tests.browser.test_copies_screen import _reference_world as _copies_world
from tests.browser.test_copies_screen_real import NAME, POST, culler
from tests.browser.test_every_photo import PhotoWorld, _photo
from tests.browser.test_first_run import App
from tests.browser.test_soft import SoftWorld
from tests.browser.test_soft import _reference_world as _soft_world

pytestmark = pytest.mark.browser

__all__ = ["culler"]  # the fixture, for these tests too

# A POST without the launch token, as another page would send it.
NO_TOKEN: Final = """async ([path, body]) => {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  return [response.status, await response.json()];
}"""
GET: Final = "async (path) => (await fetch(path)).json()"
Json = dict[str, Any]


def test_stars_in_a_real_library(culler: tuple[App, str]) -> None:
    """4 on Every photo is kept by the catalog: after a reload the photo has four stars, and the
    Stars filter finds it; nothing on disk changes."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}"
    first = app.get(f"{here}/photos?limit=1")["photos"][0]
    assert first["rating"] == 0
    stem = str(first["name"]).rsplit(".", 1)[0]

    app.open("photos")
    expect(page.locator("main .selected-name")).to_have_text(first["name"])
    page.keyboard.press("4")
    expect(page.locator(".toast")).to_have_text(f"4 stars for {stem}")
    expect(page.locator("#stars-4")).to_have_attribute("aria-pressed", "true")
    assert app.get(f"/api/photos/{first['id']}")["rating"] == 4

    page.reload()
    expect(page.locator("main .selected-name")).to_have_text(first["name"])
    expect(page.locator("#stars-4")).to_have_attribute("aria-pressed", "true")
    page.get_by_role("combobox", name="Stars", exact=True).select_option(
        label="4 stars or more (1)"
    )
    expect(page.locator("main .photo-tile")).to_have_count(1)
    expect(page.locator(f"#tile-{first['id']}")).to_have_attribute("aria-label", f"{stem}, 4 stars")
    assert app.get(f"{here}/photos?stars=4")["total"] == 1
    assert _files(folder) == before


def _asks(photo_id: int) -> list[dict[str, Any]]:
    """The bodies of POST /api/photos/rate: one that is done, the same again (nothing changes),
    then four refusals."""
    return [
        {"photo_ids": [photo_id], "rating": 3},
        {"photo_ids": [photo_id], "rating": 3},
        {"photo_ids": [photo_id, 999_999], "rating": 3},
        {"photo_ids": [photo_id], "rating": 6},
        {"photo_ids": [photo_id], "rating": "3"},
        {"photo_ids": [photo_id], "rating": 3, "mark": "keep"},
    ]


def _answers(page: Page, photo_id: int) -> tuple[list[Any], list[Any]]:
    with_token = [page.evaluate(POST, ["/api/photos/rate", body]) for body in _asks(photo_id)]
    without = page.evaluate(NO_TOKEN, ["/api/photos/rate", _asks(photo_id)[0]])
    return with_token, without


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """Every fake that serves photos answers POST /api/photos/rate as the server does (200
    {changed}, 404, 422, 403 without the token) and gives each photo its `rating`."""
    app, address = culler
    [library] = app.get("/api/libraries")["libraries"]
    first = app.get(f"/api/libraries/{library['id']}/photos?limit=1")["photos"][0]
    real, real_403 = _answers(app.page, first["id"])
    only_failed_requests(problems)  # the refusals
    assert real[:2] == [{"changed": 1}, {"changed": 0}]  # only a rating that changes counts
    assert [answer["status"] for answer in real[2:]] == [404, 422, 422, 422]
    assert real_403[0] == 403
    assert isinstance(first["rating"], int)

    worlds: list[tuple[str, int, Callable[[Page], object], str, Callable[[Json], list[Json]]]] = [
        ("bursts", 2042, lambda page: PileWorld(page, *_bursts_world()),
         "/api/libraries/2/piles?limit=60", lambda answer: answer["piles"][0]["photos"]),
        ("copies", 2042, lambda page: CopyWorld(page, *_copies_world()),
         "/api/libraries/2/copies?limit=20", lambda answer: answer["sets"][1]["photos"]),
        ("soft", 2041, lambda page: SoftWorld(page, *_soft_world()),
         "/api/libraries/2/soft?limit=2", lambda answer: answer["soft"]),
        ("photos", 2042,
         lambda page: PhotoWorld(page, (a_library(2, NAME), [_photo(2042), _photo(2043)])),
         "/api/libraries/2/photos?limit=2", lambda answer: answer["photos"]),
    ]  # fmt: skip
    for name, photo_id, make, listing, photos_of in worlds:
        with new_tab(chromium, address, problems) as page:
            make(page)
            page.goto("/#/home")
            expect(page.locator("main h1")).to_have_count(1)
            fake, fake_403 = _answers(page, photo_id)
            listed = photos_of(page.evaluate(GET, listing))
            only_failed_requests(problems)
        assert fake[:2] == real[:2], name
        assert fake[2:] == real[2:], name
        assert fake_403 == real_403, name
        assert listed and all(type(photo["rating"]) is int for photo in listed), name
        assert listed[0]["rating"] in (0, 3), name
