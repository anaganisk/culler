"""The Bursts screen with a real Culler and a copy of the synthetic library in a temp folder.
Marks only: nothing in the library folder changes, and nothing is moved or emptied."""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.browser.conftest import new_tab, running_culler
from tests.browser.test_api import _only_failed_requests, _until
from tests.browser.test_first_run import App
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser

NAME = "Wedding copy"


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


def _files(folder: Path) -> dict[str, tuple[int, int] | None]:
    """Every file under `folder`, with its size and when it was last changed, and every folder
    (None)."""
    found: dict[str, tuple[int, int] | None] = {}
    for top, folders, names in os.walk(folder):
        for name in folders:
            found[Path(top, name).relative_to(folder).as_posix()] = None
        for name in names:
            path = Path(top, name)
            info = path.lstat()
            found[path.relative_to(folder).as_posix()] = (info.st_size, info.st_mtime_ns)
    return found


def _stem(rel: str) -> str:
    return rel.rsplit(".", 1)[0]


def _rel(photo: Any) -> str:
    return f"{photo['folder']}/{photo['name']}" if photo["folder"] else photo["name"]


def _first_pile(app: App) -> tuple[int, Any, int]:
    [library] = app.get("/api/libraries")["libraries"]
    page = app.get(f"/api/libraries/{library['id']}/piles?limit=1")
    return library["id"], page["piles"][0], page["total"]


def _meta(page: Page) -> Any:
    return page.locator("main .pile-meta span").first


def test_culling_a_real_library(culler: tuple[App, str], synthetic_library: Manifest) -> None:
    app, _ = culler
    page, m = app.page, synthetic_library
    library = app.home / NAME
    before = _files(library)
    library_id, pile, total = _first_pile(app)
    # The first pile is a burst of the manifest, and our pick is the manifest's.
    stems = {_stem(_rel(photo)) for photo in pile["photos"]}
    [burst] = [b for b in m.bursts if {_stem(rel) for rel in b.frames} == stems]
    pick = next(photo for photo in pile["photos"] if photo["id"] == pile["pick_photo_id"])
    assert _stem(_rel(pick)) == _stem(burst.pick)
    pick_stem = _stem(pick["name"])

    app.open("bursts")
    expect(_meta(page)).to_have_text(f"Pile 1 of {total}")
    expect(page.locator("main .pile-photo .pill-pick")).to_have_text("Our pick")
    expect(page.locator("main .pile-photo .reason b")).to_have_text(pick_stem)
    page.keyboard.press("a")
    others = len(pile["photos"]) - 1
    expect(page.locator(".toast")).to_have_text(f"Kept {pick_stem}, set aside {others} photos")
    expect(_meta(page)).to_have_text(f"Pile 2 of {total}")

    here = f"/api/libraries/{library_id}/photos"
    aside = {p["id"] for p in app.get(f"{here}?show=set_aside")["photos"]}
    assert aside == {p["id"] for p in pile["photos"]} - {pick["id"]}
    assert [p["id"] for p in app.get(f"{here}?show=keep")["photos"]] == [pick["id"]]

    page.reload()  # opens at the next pile left
    expect(_meta(page)).to_have_text(f"Pile 2 of {total}")
    # Marks only: nothing on disk changed. The synthetic library has a holding area of its own
    # (one that a scan skips): nothing was put in it.
    assert _files(library) == before
    holding = sorted(rel for rel in before if rel.startswith(".culler-holding/"))
    assert holding == [
        ".culler-holding/20240601-0001",
        ".culler-holding/20240601-0001/should not be scanned.jpg",
    ]


def test_a_pile_regrouped_by_look_again(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """Review Focus 1: Look again in another tab regroups the pile on screen here. The next
    decision is refused, nothing is marked, and the new pile is loaded at the same place."""
    app, address = culler
    page = app.page
    library_id, pile, total = _first_pile(app)
    app.open("bursts")
    expect(_meta(page)).to_have_text(f"Pile 1 of {total}")
    shots = page.locator("main .pile-shot")
    expect(shots).to_have_count(len(pile["photos"]))

    # One shot of the pile goes from the copy of the library: then the pile is another one.
    gone = next(photo for photo in pile["photos"] if photo["id"] != pile["pick_photo_id"])
    for file in app.get(f"/api/photos/{gone['id']}")["files"]:
        path = app.home / NAME / file["rel_path"]
        assert_in_temp(path)
        path.unlink()
    with new_tab(chromium, address, problems) as other:
        last = app.get("/api/job")["job"]["id"]
        # This tab knows of no running job, so it doesn't ask for one (U5): it learns of the
        # regrouping only when A is refused, not before.
        polls: list[str] = []
        page.on("request", lambda r: polls.append(r.url) if r.url.endswith("/api/job") else None)
        other.goto("/#/home")
        other.get_by_role("button", name="Look again").click()

        def done() -> bool:
            job = other.request.get("/api/job").json()["job"]
            return bool(job["id"] != last and job["state"] == "done")

        _until(other, done)

    assert polls == []
    expect(page.locator(f"#shot-{gone['id']}")).to_have_count(1)  # the pile as it was
    page.keyboard.press("a")
    expect(page.locator(".toast")).to_have_text("This pile changed. Look at it again.")
    expect(shots).to_have_count(len(pile["photos"]) - 1)
    expect(page.locator(f"#shot-{gone['id']}")).to_have_count(0)
    here = f"/api/libraries/{library_id}/photos"
    assert app.get(f"{here}?show=set_aside")["photos"] == []
    assert app.get(f"{here}?show=keep")["photos"] == []
    _only_failed_requests(problems)  # the refusal
