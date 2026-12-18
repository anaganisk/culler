"""The Copies screen with a real Culler and a copy of the synthetic library in a temp folder.
Marks only: nothing in the library folder changes, and nothing is moved or emptied."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.browser.conftest import new_tab, running_culler
from tests.browser.helpers import only_failed_requests, until
from tests.browser.test_bursts import _library
from tests.browser.test_bursts_real import _files, _rel
from tests.browser.test_copies_screen import CopyWorld, _reference
from tests.browser.test_first_run import App
from tests.browser.test_home import World
from tests.browser.test_home import _library as _home_library
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser

NAME = "Wedding copy"
# A POST as the page makes it, with the launch token: its JSON, or the refusal's.
POST: Final = """async ([path, body]) => {
  const api = await import("/app/js/api.js");
  try {
    return await api.post(path, body);
  } catch (error) {
    return { status: error.status, code: error.code, message: error.message };
  }
}"""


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


def _shape(value: Any) -> Any:
    """The keys at every level: a dict's keys with theirs, a list's items' together."""
    if isinstance(value, dict):
        return {key: _shape(item) for key, item in value.items()}
    if isinstance(value, list):
        shapes = [_shape(item) for item in value]
        return [shapes[0]] if shapes and all(one == shapes[0] for one in shapes) else shapes
    return None


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """The screen's fake (CopyWorld) and Home's (World) answer GET /copies with the keys the
    server has, at every level; CopyWorld answers Keep this copy and a mark that way too, and
    refuses changed copies with the same code."""
    app, address = culler
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}/copies"
    for query in ("left_only=true&limit=2", "limit=4"):
        real = app.get(f"{here}?{query}")
        assert real["sets"], "the synthetic library has copies"
        with new_tab(chromium, address, problems) as page:
            CopyWorld(page, (_library(library["id"], NAME, copy_sets=1), [_reference(1)]))
            page.goto("/#/home")
            fake = page.evaluate("async (path) => (await fetch(path)).json()", f"{here}?{query}")
            assert _shape(fake) == _shape(real)
        with new_tab(chromium, address, problems) as page:
            World(page, _home_library(library["id"]))
            page.goto("/#/home")
            fake = page.evaluate("async (path) => (await fetch(path)).json()", f"{here}?{query}")
            assert _shape(fake) == _shape(real)

    # Keep this copy (C2) and a mark, after the copies: they change what the copies are.
    first = app.get(f"/api/libraries/{library['id']}/copies?limit=1")["sets"][0]
    ids = [photo["id"] for photo in first["photos"]]
    keep = f"/api/copy-sets/{first['id']}/keep"
    changed = {"photo_id": ids[0], "photo_ids": ids[:-1]}
    real_changed = app.page.evaluate(POST, [keep, changed])
    real = app.page.evaluate(POST, [keep, {"photo_id": ids[1], "photo_ids": ids}])
    real_mark = app.page.evaluate(POST, ["/api/photos/mark", {"photo_ids": ids, "mark": "none"}])
    missing = {"photo_ids": [ids[0], 999_999], "mark": "keep"}
    real_missing = app.page.evaluate(POST, ["/api/photos/mark", missing])
    assert real["kept"] and real["set_aside"]
    only_failed_requests(problems)  # the 409 and the 404
    with new_tab(chromium, address, problems) as page:
        world = CopyWorld(page, (_library(library["id"], NAME, copy_sets=1), [_reference(1)]))
        page.goto("/#/home")
        expect(page.locator("main h1")).to_have_count(1)
        seen = {"photo_id": 2042, "photo_ids": [2042, 2043]}  # one copy short
        fake_changed = page.evaluate(POST, ["/api/copy-sets/1/keep", seen])
        body = {"photo_id": 2043, "photo_ids": [2042, 2043, 2044]}
        fake = page.evaluate(POST, ["/api/copy-sets/1/keep", body])
        mark = {"photo_ids": [2042], "mark": "none"}
        fake_mark = page.evaluate(POST, ["/api/photos/mark", mark])
        fake_missing = page.evaluate(
            POST, ["/api/photos/mark", {**missing, "photo_ids": [2042, 99]}]
        )
        assert world.sent[1] == ("keep 1", body)
        only_failed_requests(problems)  # the 409 and the 404
    assert fake_changed == real_changed
    assert real_changed["status"] == 409 and real_changed["code"] == "copies_changed"
    assert fake_missing == real_missing
    assert real_missing["status"] == 404 and real_missing["code"] == "not_found"
    assert _shape(fake) == _shape(real)
    assert _shape(fake_mark) == _shape(real_mark)


def test_the_first_set_of_a_real_library(
    culler: tuple[App, str], synthetic_library: Manifest
) -> None:
    """The first set is a copy set of the manifest, with the manifest's keeper as our pick."""
    app, _ = culler
    page = app.page
    [library] = app.get("/api/libraries")["libraries"]
    answer = app.get(f"/api/libraries/{library['id']}/copies?limit=1")
    first = answer["sets"][0]
    rel = {f"{p['folder']}/{p['name']}" if p["folder"] else p["name"] for p in first["photos"]}
    [manifest_set] = [one for one in synthetic_library.copy_sets if set(one.files) == rel]
    pick = first["photos"][0]
    assert pick["id"] == first["keeper_photo_id"]
    assert manifest_set.keeper is not None  # the set with a rule for its keeper comes first
    assert f"{pick['folder']}/{pick['name']}" == manifest_set.keeper
    app.open("copies")
    expect(page.locator("main .pile-meta span").first).to_have_text(f"1 of {answer['total']}")
    expect(page.locator("main .copy-row")).to_have_count(len(first["photos"]))
    expect(page.locator("main .copy-row").first).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .pile-photo .reason")).to_have_text(f"{pick['name']} {first['why']}")
    expect(page.locator("nav [aria-current=page]")).to_have_text(f"Copies {answer['left']} left")


def _meta(page: Page) -> Any:
    return page.locator("main .pile-meta span").first


def test_keeping_copies_in_a_real_library(
    culler: tuple[App, str], synthetic_library: Manifest
) -> None:
    """A keeps the manifest's keeper and sets the other copies aside, checked through the API;
    the page then opens at the next set left; nothing on disk changes."""
    app, _ = culler
    page = app.page
    folder = app.home / NAME
    before = _files(folder)
    [library] = app.get("/api/libraries")["libraries"]
    answer = app.get(f"/api/libraries/{library['id']}/copies?limit=1")
    first, total = answer["sets"][0], answer["total"]
    pick = first["photos"][0]
    [manifest_set] = [
        one
        for one in synthetic_library.copy_sets
        if set(one.files) == {_rel(p) for p in first["photos"]}
    ]
    assert _rel(pick) == manifest_set.keeper  # our pick is the manifest's keeper

    app.open("copies")
    expect(_meta(page)).to_have_text(f"1 of {total}")
    expect(page.locator("main .pile-photo .pill-pick")).to_have_text("Our pick")
    page.keyboard.press("a")
    others = len(first["photos"]) - 1
    expect(page.locator(".toast")).to_have_text(
        f"Kept the copy in {pick['folder']}, set aside {others} copies"
    )
    expect(_meta(page)).to_have_text(f"2 of {total}")

    here = f"/api/libraries/{library['id']}/photos"
    aside = {p["id"] for p in app.get(f"{here}?show=set_aside")["photos"]}
    assert aside == {p["id"] for p in first["photos"]} - {pick["id"]}
    assert [p["id"] for p in app.get(f"{here}?show=keep")["photos"]] == [pick["id"]]

    page.reload()  # opens at the next set left
    expect(_meta(page)).to_have_text(f"2 of {total}")
    expect(page.locator("nav [aria-current=page]")).to_have_text(
        f"Copies {answer['left'] - 1} left"
    )
    # Marks only: nothing on disk changed, and nothing was put in a holding area.
    assert _files(folder) == before
    holding = sorted(rel for rel in before if rel.startswith(".culler-holding/"))
    assert holding == [
        ".culler-holding/20240601-0001",
        ".culler-holding/20240601-0001/should not be scanned.jpg",
    ]


def test_a_set_changed_by_look_again(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """Review Focus 2: Look again in another tab finds a copy of the set on screen gone. The
    next A is refused, nothing is marked, and the set is loaded again at the same place."""
    app, address = culler
    page = app.page
    [library] = app.get("/api/libraries")["libraries"]
    answer = app.get(f"/api/libraries/{library['id']}/copies?limit=1")
    first, total = answer["sets"][0], answer["total"]
    assert len(first["photos"]) == 3
    app.open("copies")
    expect(_meta(page)).to_have_text(f"1 of {total}")
    rows = page.locator("main .copy-row")
    expect(rows).to_have_count(3)

    gone = first["photos"][-1]
    for file in app.get(f"/api/photos/{gone['id']}")["files"]:
        path = app.home / NAME / file["rel_path"]
        assert_in_temp(path)
        path.unlink()
    with new_tab(chromium, address, problems) as other:
        last = app.get("/api/job")["job"]["id"]
        other.goto("/#/home")
        other.get_by_role("button", name="Look again").click()

        def done() -> bool:
            job = other.request.get("/api/job").json()["job"]
            return bool(job["id"] != last and job["state"] == "done")

        until(other, done)

    expect(page.locator(f"#copy-{gone['id']}")).to_have_count(1)  # the set as it was
    page.keyboard.press("a")
    expect(page.locator(".toast")).to_have_text("These copies changed. Look at them again.")
    expect(rows).to_have_count(2)
    expect(page.locator(f"#copy-{gone['id']}")).to_have_count(0)
    expect(_meta(page)).to_have_text(f"1 of {total}")
    here = f"/api/libraries/{library['id']}/photos"
    assert app.get(f"{here}?show=set_aside")["photos"] == []
    assert app.get(f"{here}?show=keep")["photos"] == []
    only_failed_requests(problems)  # the refusal
