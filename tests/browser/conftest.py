"""A real `culler` and a real browser. Everything is in temp folders, the home folder too."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Final

import pytest
from playwright.sync_api import Browser, ConsoleMessage, Page, Route, sync_playwright

from tests.fixtures import assert_in_temp
from tests.test_server_run import _free_port, _running

WIDE = 1440

# What `new_tab` refuses, unless told otherwise: Empty on a real Culler would reach the real
# Trash. Only the in-process server (inproc.py), whose Trash is a fake, may be sent it.
EMPTY: Final = re.compile(r"/empty(\?|$)")
EMPTY_SENT: Final = "request: Empty sent to a real Culler"


# `culler`, but it looks at one file after the other, and the n-th file waits while n is above
# the number in the file `allowed` (none: 0), so that a test can be there while it does.
# The count carries across Stop and Go on: safe, since each file is looked at once.
HELD_CULLER: Final = """
import itertools
import sys
import threading
import time
from pathlib import Path
from culler.analyze import runner
from culler.cli import main

allowed = Path({allowed!r})
real = runner.run
looked_at = itertools.count(1)
lock = threading.Lock()

def let_through():
    try:
        return int(allowed.read_text())
    except (OSError, ValueError):
        return 0

def held(task):
    with lock:
        n = next(looked_at)
    while n > let_through():
        time.sleep(0.02)
    return real(task)

runner.run = held
runner.default_workers = lambda: 0  # in this process
sys.exit(main(["--no-browser", "--port", sys.argv[1]]))
"""


@contextmanager
def running_culler(root: Path, port: int, script: str | None = None) -> Iterator[str]:
    """The address of a `culler --no-browser` with its data and its home folder in `root`.
    Stopped at the end. Another one can then start with the same folder and port. `script`
    can start it in another way, such as HELD_CULLER."""
    assert_in_temp(root)
    (root / "home").mkdir(exist_ok=True)
    with ExitStack() as stack:
        with pytest.MonkeyPatch.context() as env:  # only while it starts: the browser needs ours
            env.setenv("HOME", str(root / "home"))
            env.setenv("USERPROFILE", str(root / "home"))
            stack.enter_context(_running(root / "culler home", port, script))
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
    chromium: Browser,
    address: str,
    problems: list[str],
    *,
    touch: bool = False,
    allow_empty: bool = False,
    scale: float = 1,
) -> Iterator[Page]:
    """An empty tab of its own, 1440 px wide, on a light computer. Every console error, page
    error, and request to another origin goes into `problems`. Unless `allow_empty`, a request
    to Empty never leaves the tab, and goes into `problems` too. A fake routed later answers
    it first. `scale`: device pixels per CSS pixel."""
    context = chromium.new_context(
        base_url=address,
        viewport={"width": WIDE, "height": 900},
        color_scheme="light",
        has_touch=touch,
        device_scale_factor=scale,
    )
    context.set_default_timeout(10_000)

    def on_console(message: ConsoleMessage) -> None:
        if message.type == "error":
            problems.append(f"console: {message.text}")

    def on_request(url: str) -> None:
        if not url.startswith(f"{address}/"):
            problems.append(f"request: {url}")

    def refuse_empty(route: Route) -> None:
        problems.append(EMPTY_SENT)
        route.abort()

    try:
        if not allow_empty:
            context.route(EMPTY, refuse_empty)
        page = context.new_page()
        page.on("console", on_console)
        page.on("pageerror", lambda error: problems.append(f"page: {error}"))
        page.on("request", lambda request: on_request(request.url))
        yield page
    finally:
        context.close()


# js/main.js without the screens: the shell, and "Coming soon" at every address.
SHELL_ONLY: Final = """
import { onLost } from "./api.js";
import { showNotice } from "./notice.js";
import "./press.js";
import { onRoute } from "./router.js";
import { soon } from "./screens/soon.js";
import { renderShell, SCREENS, setActive, setScreen } from "./shell.js";

renderShell(document.getElementById("app"));
const stopRoutes = onRoute((name) => {
  setActive(name);
  setScreen(...soon(SCREENS.get(name)));
});
onLost((error) => {
  stopRoutes();
  showNotice(error);
});
"""


def shell_only(page: Page) -> None:
    """For tests of what the screens are made of: nothing but the test asks the server for
    anything, or draws. How it all works together is tested with the screens."""
    page.route(
        "**/app/js/main.js",
        lambda route: route.fulfill(body=SHELL_ONLY, content_type="text/javascript"),
    )


@pytest.fixture
def page(culler_app: str, chromium: Browser, problems: list[str]) -> Iterator[Page]:
    """A tab for the shared Culler. The test fails if there are any problems."""
    with new_tab(chromium, culler_app, problems) as page:
        yield page
    assert problems == []
