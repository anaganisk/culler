"""The Every photo screen with a real Culler and a copy of the synthetic library in a temp
folder. It only looks: nothing in the library folder changes."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, expect

from tests.browser.conftest import new_tab, running_culler
from tests.browser.helpers import only_failed_requests
from tests.browser.test_bursts import _library
from tests.browser.test_bursts_real import _files
from tests.browser.test_copies_screen_real import NAME, _shape, culler
from tests.browser.test_every_photo import PhotoWorld, _photo
from tests.browser.test_first_run import App
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, scene
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser

__all__ = ["culler"]  # the fixture, for these tests too

ANSWER: Final = """async (path) => {
  const response = await fetch(path);
  return [response.status, await response.json()];
}"""


def _month_name(month: str) -> str:
    names = ["January", "February", "March", "April", "May", "June", "July", "August"]
    names += ["September", "October", "November", "December"]
    year, number = month.split("-")
    return f"{names[int(number) - 1]} {year}"


def test_browsing_a_real_library(culler: tuple[App, str]) -> None:
    """The count line is the server's `total`; a month from photo-filters narrows the grid;
    nothing on disk changes."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}"
    total = app.get(f"{here}/photos?limit=120")["total"]
    assert total > 0
    app.open("photos")
    shown = min(total, 120)
    expect(page.locator("main .page-count")).to_have_text(f"Photos 1\N{EN DASH}{shown} of {total}")
    expect(page.locator("main .photo-tile")).to_have_count(shown)
    expect(page.locator("nav [aria-current=page]")).to_have_text(
        f"Every photo {library['photos']} photos"
    )

    filters = app.get(f"{here}/photo-filters")
    month = max(filters["months"], key=lambda one: one["count"])
    assert month["count"] < total
    option = f"{_month_name(month['month'])} ({month['count']})"
    page.get_by_label("When", exact=True).select_option(label=option)
    n = month["count"]
    expect(page.locator("main .page-count")).to_have_text(
        f"Photos 1\N{EN DASH}{min(n, 120)} of {n}"
    )
    expect(page.locator("main .photo-tile")).to_have_count(min(n, 120))
    listed = app.get(f"{here}/photos?month={month['month']}&limit=120")["photos"]
    ids = [f"tile-{photo['id']}" for photo in listed]
    assert [t.get_attribute("id") for t in page.locator("main .photo-tile").all()] == ids
    page.locator("main .photo-tile").nth(1).click()
    expect(page.locator("main .selected-name")).to_have_text(listed[1]["name"])
    assert _files(folder) == before


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """PhotoWorld answers GET /photos, /photo-filters and /api/photos/{id} with the server's
    keys at every level, and refuses after=0, a limit out of range, a bad month or show, and a
    cursor that isn't there with the server's own answers."""
    app, address = culler
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}"
    first = app.get(f"{here}/photos?limit=1")["photos"][0]
    month = app.get(f"{here}/photo-filters")["months"][0]["month"]
    asks = [
        f"{here}/photos?limit=120",
        f"{here}/photos?show=none&limit=2",
        f"{here}/photos?month={month}&limit=5",
        f"{here}/photo-filters",
    ]
    refusals = [
        f"{here}/photos?after=0",
        f"{here}/photos?limit=0",
        f"{here}/photos?limit=501",
        f"{here}/photos?month=2024-13",
        f"{here}/photos?month=June",
        f"{here}/photos?show=x",
        f"{here}/photos?after=999999",
        "/api/libraries/999/photos",
        "/api/libraries/999/photo-filters",
        "/api/photos/999999",
    ]
    real: list[Any] = [app.page.evaluate(ANSWER, path) for path in asks]
    real_photo = app.page.evaluate(ANSWER, f"/api/photos/{first['id']}")
    real_refusals = [app.page.evaluate(ANSWER, path) for path in refusals]
    only_failed_requests(problems)  # the refusals
    with new_tab(chromium, address, problems) as page:
        # Taken in the server's first month, so that its filter finds them too.
        photos = [
            _photo(first["id"] + n, taken_at=f"{month}-15 10:{n // 60:02d}:{n % 60:02d}.000")
            for n in range(130)
        ]
        PhotoWorld(page, (_library(library["id"], NAME), photos))
        page.goto("/#/home")
        expect(page.locator("main h1")).to_have_count(1)
        fake = [page.evaluate(ANSWER, path) for path in asks]
        fake_photo = page.evaluate(ANSWER, f"/api/photos/{first['id']}")
        fake_refusals = [page.evaluate(ANSWER, path) for path in refusals]
        only_failed_requests(problems)
    for (real_status, real_json), (fake_status, fake_json) in zip(real, fake, strict=True):
        assert (fake_status, _shape(fake_json)) == (real_status, _shape(real_json))
    assert real_photo[0] == fake_photo[0] == 200
    assert _shape(fake_photo[1]) == _shape(real_photo[1])
    assert fake_refusals == real_refusals
    assert [status for status, _ in real_refusals] == [422] * 6 + [404] * 4


MANY: Final = 250


@pytest.fixture
def culler_with_many(
    tmp_path: Path, chromium: Browser, problems: list[str]
) -> Iterator[tuple[App, Path]]:
    """A Culler of its own, with a temp folder of 250 small, different photos added and looked
    through: more than two pages."""
    root = tmp_path.resolve()
    assert_in_temp(root)
    with (
        running_culler(root, _free_port()) as address,
        new_tab(chromium, address, problems) as page,
    ):
        app = App(page, root / "home")
        folder = app.home / "Many"
        folder.mkdir(parents=True)
        for n in range(MANY):
            (folder / f"IMG_{n:04d}.jpg").write_bytes(encode_jpeg(scene(1000 + n, 300, 200)))
        app.open()
        app.use("Many")
        app.home_is_there()
        yield app, folder
    assert problems == []


def test_paging_a_real_library(culler_with_many: tuple[App, Path]) -> None:
    """Next, Next and Previous move by exactly one page of the server's order, and Previous
    shows the same photos as before."""
    app, folder = culler_with_many
    page = app.page
    before = _files(folder)
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}/photos"
    every: list[int] = []
    after = ""
    while True:
        answer = app.get(f"{here}?limit=120{after}")
        every += [photo["id"] for photo in answer["photos"]]
        if answer["next"] is None:
            break
        after = f"&after={answer['next']}"
    assert len(every) == answer["total"] == MANY

    def shown() -> list[int]:
        tiles = page.locator("main .photo-tile").all()
        return [int(str(tile.get_attribute("id")).removeprefix("tile-")) for tile in tiles]

    def on(first: int, last: int) -> None:
        line = f"Photos {first}\N{EN DASH}{last} of {MANY}"
        expect(page.locator("main .page-count")).to_have_text(line)
        expect(page.locator("main .photo-tile")).to_have_count(last - first + 1)
        assert shown() == every[first - 1 : last]

    app.open("photos")
    on(1, 120)
    page.get_by_role("button", name="Next page").press("Enter")
    on(121, 240)
    second = shown()
    page.get_by_role("button", name="Next page").press("Enter")
    on(241, 250)
    expect(page.get_by_role("button", name="Next page")).to_have_attribute("aria-disabled", "true")
    page.get_by_role("button", name="Previous page").press("Enter")
    on(121, 240)
    assert shown() == second
    page.get_by_role("button", name="Previous page").press("Enter")
    on(1, 120)
    expect(page.get_by_role("button", name="Previous page")).to_have_attribute(
        "aria-disabled", "true"
    )
    assert _files(folder) == before
