"""The Copies screen with a real Culler and a copy of the synthetic library in a temp folder.
Looking only: nothing in the library folder changes, and nothing is moved or emptied."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser, expect

from tests.browser.conftest import new_tab, running_culler
from tests.browser.test_bursts import _library
from tests.browser.test_copies_screen import CopyWorld, _reference
from tests.browser.test_first_run import App
from tests.browser.test_home import World
from tests.browser.test_home import _library as _home_library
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
    server has, at every level."""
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
