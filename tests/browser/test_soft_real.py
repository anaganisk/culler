"""The Soft screen with a real Culler and a copy of the synthetic library in a temp folder.
Marks only: nothing in the library folder changes, and nothing is moved or emptied."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.browser.conftest import new_tab, running_culler
from tests.browser.helpers import a_library, only_failed_requests, shape_of
from tests.browser.test_bursts_real import _files
from tests.browser.test_first_run import App
from tests.browser.test_soft import SoftWorld, _photo, _soft
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser

NAME = "Wedding copy"
ANSWER: Final = """async (path) => {
  const response = await fetch(path);
  return [response.status, await response.json()];
}"""
# The synthetic library's own holding area, one a scan skips: nothing is ever put in it here.
HOLDING: Final = [
    ".culler-holding/20240601-0001",
    ".culler-holding/20240601-0001/should not be scanned.jpg",
]


@pytest.fixture
def culler(
    tmp_path: Path, chromium: Browser, problems: list[str], synthetic_library: Manifest
) -> Iterator[tuple[App, str]]:
    """A Culler of its own, with a copy of the synthetic library added and looked through, and
    the address it is at."""
    root = tmp_path.resolve()
    assert_in_temp(root)
    with (
        running_culler(root, _free_port()) as address,
        new_tab(chromium, address, problems) as page,
    ):
        app = App(page, root / "home")
        shutil.copytree(synthetic_library.root, app.home / NAME, symlinks=True)
        app.open()
        app.use(NAME)
        app.home_is_there()
        yield app, address
    assert problems == []


def _stem(photo: Any) -> str:
    return str(photo["name"]).rsplit(".", 1)[0]


def _meta(page: Page) -> Any:
    return page.locator("main .pile-meta span").first


def _big(page: Page) -> Any:
    return page.locator("main .pile-photo .photo-frame img")


def _first_soft(app: App) -> tuple[int, list[Any], int]:
    """The library's id, its first two soft photos without a mark, and how many it has."""
    [library] = app.get("/api/libraries")["libraries"]
    answer = app.get(f"/api/libraries/{library['id']}/soft?left_only=true&limit=2")
    return library["id"], answer["soft"], answer["total"]


def _every_soft(app: App, library_id: int) -> list[Any]:
    """Every soft photo of the library, a page of 100 at a time."""
    every: list[Any] = []
    after = ""
    while True:
        answer = app.get(f"/api/libraries/{library_id}/soft?limit=100{after}")
        every += answer["soft"]
        if answer["next"] is None:
            return every
        after = f"&after={answer['next']}"


def test_soft_photos_in_a_real_library(culler: tuple[App, str]) -> None:
    """The first soft photo on screen is the API's first without a mark; Keep anyway makes it
    Keep and the next one comes; nothing on disk changes."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    _, [first, second], total = _first_soft(app)

    app.open("soft")
    expect(_meta(page)).to_have_text(f"{first['place']} of {total}")
    expect(_big(page)).to_have_attribute("alt", f"{first['name']}, soft")
    expect(page.locator("main .pile-photo .reason")).to_have_text(f"{_stem(first)} {first['line']}")
    page.get_by_role("button", name="Keep anyway").click()
    expect(page.locator(".toast")).to_have_text(f"Kept {_stem(first)}")
    expect(_meta(page)).to_have_text(f"{second['place']} of {total}")
    expect(_big(page)).to_have_attribute("alt", f"{second['name']}, soft")
    assert app.get(f"/api/photos/{first['id']}")["mark"] == "keep"
    assert app.get(f"/api/photos/{second['id']}")["mark"] == "none"

    # Marks only: nothing on disk changed, and nothing was put in a holding area.
    assert _files(folder) == before
    assert sorted(rel for rel in before if rel.startswith(".culler-holding/")) == HOLDING


def test_decided_on_bursts_meanwhile(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """Review Focus 3: another tab sets the next soft photo aside on Bursts. Next photo here
    skips it, and nothing else is marked."""
    app, address = culler
    page = app.page
    library_id, [first, second], total = _first_soft(app)
    every = _every_soft(app, library_id)
    later = [one for one in every if one["id"] > second["id"]] + every
    after = next(one for one in later if one["id"] != second["id"])  # round again, if need be
    app.open("soft")
    expect(_meta(page)).to_have_text(f"{first['place']} of {total}")
    expect(page.locator("main .up-next img")).to_have_attribute("alt", _stem(second))

    with new_tab(chromium, address, problems) as other:
        other.goto("/#/bursts")
        shot = other.locator(f"#shot-{second['id']}")
        for _ in range(app.get(f"/api/libraries/{library_id}/piles?limit=1")["total"]):
            expect(other.locator("main .pile-meta span").first).not_to_be_empty()
            if shot.count():
                break
            other.get_by_role("button", name="Next pile").click()
        shot.click()
        other.keyboard.press("x")
        expect(other.locator(".toast")).to_have_text(f"Set aside {_stem(second)}")
    assert app.get(f"/api/photos/{second['id']}")["mark"] == "set_aside"

    page.get_by_role("button", name="Next photo").click()
    expect(_big(page)).to_have_attribute("alt", f"{after['name']}, soft")
    expect(_meta(page)).to_have_text(f"{after['place']} of {total}")
    marked = _every_soft(app, library_id)
    assert [one["id"] for one in marked if one["mark"] != "none"] == [second["id"]]


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """SoftWorld answers GET /soft with the server's keys at every level, and refuses after=0,
    a limit out of range, a bad left_only and an unknown library with the server's answers."""
    app, address = culler
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}/soft"
    asks = [f"{here}?limit=2", f"{here}?left_only=true&limit=2"]
    refusals = [
        f"{here}?after=0",
        f"{here}?limit=0",
        f"{here}?limit=101",
        f"{here}?left_only=maybe",
        "/api/libraries/999/soft",
    ]
    real: list[Any] = [app.page.evaluate(ANSWER, path) for path in asks]
    real_refusals = [app.page.evaluate(ANSWER, path) for path in refusals]
    only_failed_requests(problems)  # the refusals
    assert all(answer["soft"] for _, answer in real), "the synthetic library has soft photos"
    with new_tab(chromium, address, problems) as page:
        sharpest = _photo(9, "DSCF0009.JPG", pile_id=7)
        soft = [_soft(n, f"DSCF000{n}.JPG", sharpest=sharpest) for n in range(1, 4)]
        SoftWorld(page, (a_library(library["id"], NAME), soft))
        page.goto("/#/home")
        expect(page.locator("main h1")).to_have_count(1)
        fake = [page.evaluate(ANSWER, path) for path in asks]
        fake_refusals = [page.evaluate(ANSWER, path) for path in refusals]
        only_failed_requests(problems)
    for (real_status, real_json), (fake_status, fake_json) in zip(real, fake, strict=True):
        assert (fake_status, shape_of(fake_json)) == (real_status, shape_of(real_json))
    assert fake_refusals == real_refusals
    assert [status for status, _ in real_refusals] == [422] * 4 + [404]
