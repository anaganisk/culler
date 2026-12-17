"""A real `culler` and a real browser. Everything is in temp folders, the home folder too."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

import pytest
from playwright.sync_api import Browser, ConsoleMessage, Page, sync_playwright

from tests.fixtures import assert_in_temp
from tests.test_server_run import _free_port, _running

WIDE = 1440


@contextmanager
def running_culler(root: Path, port: int) -> Iterator[str]:
    """The address of a `culler --no-browser` with its data and its home folder in `root`.
    Stopped at the end. Another one can then start with the same folder and port."""
    assert_in_temp(root)
    (root / "home").mkdir(exist_ok=True)
    with ExitStack() as stack:
        with pytest.MonkeyPatch.context() as env:  # only while it starts: the browser needs ours
            env.setenv("HOME", str(root / "home"))
            env.setenv("USERPROFILE", str(root / "home"))
            stack.enter_context(_running(root / "culler home", port))
        yield f"http://127.0.0.1:{port}"


@pytest.fixture(scope="package")
def culler_app(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """The address of one Culler, shared by the tests and stopped after them."""
    with running_culler(tmp_path_factory.mktemp("browser"), _free_port()) as address:
        yield address


@pytest.fixture(scope="package")
def chromium() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        yield browser
        browser.close()


@pytest.fixture
def problems() -> list[str]:
    """What went wrong in the page. A test that causes a problem on purpose clears it."""
    return []


@contextmanager
def new_tab(
    chromium: Browser, address: str, problems: list[str], *, touch: bool = False
) -> Iterator[Page]:
    """An empty tab of its own, 1440 px wide, on a light computer. Every console error, page
    error, and request to another origin goes into `problems`."""
    context = chromium.new_context(
        base_url=address,
        viewport={"width": WIDE, "height": 900},
        color_scheme="light",
        has_touch=touch,
    )
    context.set_default_timeout(10_000)

    def on_console(message: ConsoleMessage) -> None:
        if message.type == "error":
            problems.append(f"console: {message.text}")

    def on_request(url: str) -> None:
        if not url.startswith(f"{address}/"):
            problems.append(f"request: {url}")

    try:
        page = context.new_page()
        page.on("console", on_console)
        page.on("pageerror", lambda error: problems.append(f"page: {error}"))
        page.on("request", lambda request: on_request(request.url))
        yield page
    finally:
        context.close()


@pytest.fixture
def page(culler_app: str, chromium: Browser, problems: list[str]) -> Iterator[Page]:
    """A tab for the shared Culler. The test fails if there are any problems."""
    with new_tab(chromium, culler_app, problems) as page:
        yield page
    assert problems == []
