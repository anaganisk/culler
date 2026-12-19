"""Choosing a folder, with a real Culler and real (synthetic) photos in a temp home folder."""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Locator, Page, Response, Route, expect

from culler.paths import LibraryUnreachable
from culler.server import folders, guard, jobs
from tests.browser.conftest import HELD_CULLER, new_tab, running_culler
from tests.browser.helpers import only_failed_requests, round_trip, until
from tests.browser.shots import shoot
from tests.browser.test_api import GONE
from tests.browser.test_home import HTML, _all_shown, _card, _listen, _texts
from tests.browser.test_shell import LONG_NAMES, STICKS_OUT, WIDTHS
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, scene
from tests.fixtures.library import Manifest, build_stub_library
from tests.test_server_read import _expected_photos
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser

FIRST_RUN: Final = "Start with a folder of photos"
SLOW: Final = 60_000  # ms: an update, on a busy computer
NOT_KNOWN: Final = "Not known yet. Culler hasn't finished looking."
RUNNING: Final = ("running", "stopping")

# `culler`, but an update only looks for files once the file `gate` is there.
GATED_CULLER: Final = """
import sys
import time
from pathlib import Path
from culler.server import routes_jobs
from culler.cli import main

gate = Path({gate!r})
real = routes_jobs.scan_library

def gated(*args, **kwargs):
    while not gate.exists():
        time.sleep(0.02)
    return real(*args, **kwargs)

routes_jobs.scan_library = gated
sys.exit(main(["--no-browser", "--port", sys.argv[1]]))
"""

# `culler`, but comparing possible copies whole takes three seconds a file, unless it is stopped.
SLOW_COPIES: Final = """
import sys
import time
from culler.analyze import runner
from culler.cli import main

real = runner.full_hash

def slow(path, stop=None):
    for _ in range(60):
        time.sleep(0.05)
        if stop is not None and stop.is_set():
            raise runner.HashStopped()
    return real(path, stop)

runner.full_hash = slow
runner.default_workers = lambda: 0  # in this process
sys.exit(main(["--no-browser", "--port", sys.argv[1]]))
"""


@dataclass
class App:
    """A Culler of its own. `home` is the home folder it sees."""

    page: Page
    home: Path

    def open(self, screen: str = "home") -> None:
        self.page.goto(f"/#/{screen}")
        expect(self.page.locator("main h1")).to_have_count(1)

    def get(self, path: str) -> Any:
        return self.page.request.get(path).json()

    def pick(self, *names: str) -> Locator:
        """Opens the picker and then these folders, one in the other, with the mouse."""
        self.page.locator("#choose, #add").click()
        dialog = self.page.get_by_role("dialog", name="Choose a folder")
        expect(dialog.locator(".picker-path")).not_to_be_empty()
        for name in names:
            dialog.get_by_role("button", name=name, exact=True).click()
            expect(dialog.locator(".picker-path")).to_have_text(str(self._path(dialog, name)))
            self.page.wait_for_timeout(550)  # two quick clicks on one spot count as one
        return dialog

    def _path(self, dialog: Locator, name: str) -> Any:
        until(self.page, lambda: dialog.locator(".picker-path").inner_text().endswith(name))
        return dialog.locator(".picker-path").inner_text()

    def use(self, *names: str) -> None:
        self.pick(*names).get_by_role("button", name="Use this folder").click()

    def home_is_there(self, ended: str = "done") -> None:
        """Home, and the job that was running has ended as `ended`. Home alone doesn't say the
        update is over: the page may draw it before it hears of the job."""
        expect(_card(self.page, "Libraries")).to_be_visible(timeout=SLOW)
        deadline = time.monotonic() + SLOW / 1000
        while (job := self.get("/api/job")["job"]) is None or job["state"] in RUNNING:
            assert time.monotonic() < deadline, f"the job never ended: {job}"
            round_trip(self.page)
        assert job["state"] == ended, job


@pytest.fixture
def app(
    request: pytest.FixtureRequest, tmp_path: Path, chromium: Browser, problems: list[str]
) -> Iterator[App]:
    """With "gated" as its parameter, updates wait for the `gate` file. With "held", a file
    is looked at only once the number in the `allowed` file lets it."""
    tmp_path = tmp_path.resolve()
    assert_in_temp(tmp_path)
    script = getattr(request, "param", None)
    if script == "gated":
        script = GATED_CULLER.format(gate=str(tmp_path / "gate"))
    elif script == "held":
        script = HELD_CULLER.format(allowed=str(tmp_path / "allowed"))
    with (
        running_culler(tmp_path, _free_port(), script) as address,
        new_tab(chromium, address, problems) as page,
    ):
        yield App(page, tmp_path / "home")
    assert problems == []


def _photos(folder: Path, count: int = 2) -> None:
    folder.mkdir(parents=True)
    for n in range(count):
        (folder / f"IMG_{n}.JPG").write_bytes(encode_jpeg(scene(n, 160, 128)))


# --- From the first click to Home ----------------------------------------------------------


@pytest.fixture
def gate(tmp_path: Path) -> Path:
    """Once this file is there, the gated Culler's update goes on."""
    return tmp_path.resolve() / "gate"


@pytest.mark.parametrize("app", ["gated"], indirect=True, ids=[""])
def test_from_first_run_to_home(app: App, synthetic_library: Manifest, gate: Path) -> None:
    """The counts on Home are the ones that the library was made with."""
    page, m = app.page, synthetic_library
    shutil.copytree(m.root, app.home / "Wedding copy", symlinks=True)
    app.open("copies")  # every address is First run
    expect(page.get_by_role("heading", level=1)).to_have_text(FIRST_RUN)
    page.evaluate("""() => {
      window.titles = new Set();
      new MutationObserver(() => { window.titles.add(document.querySelector("h1").textContent); })
        .observe(document.body, { childList: true, subtree: true });
    }""")
    app.use("Wedding copy")
    # The update waits until the page has seen it: then that much is certain.
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    gate.touch()
    app.home_is_there()
    assert page.url.endswith("#/home")
    # It is soon through, so which of the later steps were to be seen is a matter of luck.
    titles = page.evaluate("[...window.titles]")
    steps = [
        "Finding your photos",
        "Looking through Wedding copy",
        "Comparing copies",
        "Putting piles together",
    ]
    assert titles == [FIRST_RUN, *[step for step in steps if step in titles], "Home"]
    assert "Finding your photos" in titles
    [row] = app.get("/api/libraries")["libraries"]
    photos = len(_expected_photos(m))
    assert row["unopened"] == len(m.corrupt) > 1
    assert _texts(_card(page, "Libraries"))[1:] == [
        "Wedding copy",
        f"{photos} photos",
        f"{len(m.corrupt)} photos Culler can't open",  # damaged on purpose
        "Look again",
    ]
    assert _texts(_card(page, "Copies"))[1] == str(len(m.copy_sets))
    assert row["bursts"] >= len(m.bursts)
    assert row["lookalikes"] >= len(m.lookalikes)
    assert _texts(_card(page, "Bursts"))[1] == str(row["bursts"])
    assert _texts(_card(page, "Lookalikes"))[1] == str(row["lookalikes"])
    # One of each set of copies stays: the keeper, or without one the files are all alike.
    size = sum(
        sum(m.path(rel).stat().st_size for rel in copies.files)
        - m.path(copies.keeper or copies.files[0]).stat().st_size
        for copies in m.copy_sets
    )
    assert _texts(_card(page, "Space you'll get back"))[1] == f"{round(size / 1000)} KB"
    piles = row["bursts"] + row["lookalikes"]
    assert _texts(_card(page, "Still climbing"))[1] == f"0% done. {piles} piles to go."
    # The photos of the first piles and sets, from the real thumbnails (U14).
    for title, many in (("Copies", len(m.copy_sets)), ("Bursts", row["bursts"])):
        card = _card(page, title)
        expect(card.locator("img")).to_have_count(min(many, 4))
        _all_shown(card, page)
    shoot(page, "home-real")


@pytest.mark.parametrize("app", ["gated"], indirect=True, ids=[""])
def test_no_home_before_the_update(app: App, gate: Path) -> None:
    """The page knows of the update it started at once: Home doesn't show for a moment, with
    every count at 0, when the libraries answer before the job does (B1)."""
    page = app.page
    _photos(app.home / "Trips")
    app.open()
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text(FIRST_RUN)
    shoot(page, "first-run")
    page.evaluate("""() => {
      window.titles = new Set();
      new MutationObserver(() => { window.titles.add(document.querySelector("h1").textContent); })
        .observe(document.body, { childList: true, subtree: true });
    }""")
    dialog = app.pick("Trips")
    held: list[Route] = []  # every answer about the job waits until the libraries have answered
    let_go = False

    def hold(route: Route) -> None:
        if let_go:
            route.continue_()
        else:
            held.append(route)

    page.route("**/api/job", hold)

    def libraries(response: Response) -> bool:
        return response.request.method == "GET" and response.url.endswith("/api/libraries")

    with page.expect_response(libraries):
        dialog.get_by_role("button", name="Use this folder").click()
    expect(heading).not_to_have_text(FIRST_RUN)
    let_go = True
    for route in held:
        route.continue_()
    expect(heading).to_have_text("Finding your photos")
    shoot(page, "finding-your-photos")
    gate.touch()
    app.home_is_there()
    titles = page.evaluate("[...window.titles]")
    assert "Home" not in titles[: titles.index("Finding your photos")], titles


def test_with_the_keyboard_only(app: App) -> None:
    page = app.page
    _photos(app.home / "Trips" / "2023")
    _photos(app.home / "Trips" / "2024", 3)
    app.open()
    press = page.keyboard.press
    page.get_by_role("button", name="Dark theme").focus()
    press("Tab")
    expect(page.get_by_role("button", name="Choose a folder")).to_be_focused()
    press("Enter")
    dialog = page.get_by_role("dialog", name="Choose a folder")
    expect(dialog.get_by_role("button", name="Home")).to_be_focused()
    expect(dialog.get_by_role("button", name="Trips")).to_be_visible()
    for _ in range(3):  # Drives, Up, Trips
        press("Tab")
    expect(dialog.get_by_role("button", name="Trips")).to_be_focused()
    press("Enter")
    expect(dialog.get_by_role("button", name="2023")).to_be_focused()
    press("Tab")
    press("Enter")
    expect(dialog.locator(".picker-path")).to_have_text(str(app.home / "Trips" / "2024"))
    expect(dialog.get_by_text("No folders in here.")).to_be_visible()
    up = dialog.get_by_role("button", name="Up")
    expect(up).to_be_focused()  # there is no folder to go to
    press("Enter")
    expect(dialog.locator(".picker-path")).to_have_text(str(app.home / "Trips"))
    expect(up).to_be_focused()
    press("Tab")
    press("Tab")
    press("Enter")
    expect(dialog.get_by_text("No folders in here.")).to_be_visible()
    press("Tab")
    press("Tab")
    expect(dialog.get_by_role("button", name="Use this folder")).to_be_focused()
    press("Enter")
    app.home_is_there()
    expect(dialog).to_have_count(0)
    assert _texts(_card(page, "Libraries"))[1:3] == ["2024", "3 photos"]
    expect(page.get_by_role("heading", level=1)).to_be_focused()


@pytest.fixture
def allowed(tmp_path: Path) -> Path:
    """The held Culler looks at as many files as this file says, and waits before the next."""
    return tmp_path.resolve() / "allowed"


@pytest.mark.parametrize("app", ["held"], indirect=True, ids=[""])
def test_stop_reload_and_go_on(app: App, allowed: Path) -> None:
    page = app.page
    made = build_stub_library(app.home / "Big", 200, real_jpegs=True)
    total = sum(file.kind != "xmp" for file in made.files.values())
    allowed.write_text("20")
    app.open()
    app.use("Big")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Looking through Big", timeout=SLOW)
    # (?<!\d): the page's text runs into the number, as in "Big20 of 187 files".
    twenty_or_more = re.compile(rf"(?<!\d)([2-9]\d|[1-9]\d{{2,}}) of {total} files")
    expect(page.locator("main")).to_contain_text(twenty_or_more, timeout=SLOW)
    page.reload()
    expect(heading).to_have_text("Looking through Big")
    expect(page.locator("main")).to_contain_text(twenty_or_more)
    page.get_by_role("button", name="Stop").click()
    until(page, lambda: app.get("/api/job")["job"]["state"] == "stopping")
    allowed.write_text(str(total))  # the few files already handed out finish
    libraries = _card(page, "Libraries")
    expect(libraries).to_contain_text("still to look at", timeout=SLOW)
    [row] = app.get("/api/libraries")["libraries"]
    assert 0 < row["waiting"] < total
    expect(libraries).to_contain_text(f"{row['waiting']:,} files still to look at")
    expect(_card(page, "Copies")).to_contain_text("Not known yet")
    page.reload()
    expect(libraries).to_contain_text(f"{row['waiting']:,} files still to look at")
    allowed.write_text("0")  # the next file waits, so the update stays on screen
    page.get_by_role("button", name="Go on").click()
    expect(heading).to_have_text("Looking through Big", timeout=SLOW)
    allowed.write_text(str(total))
    app.home_is_there()
    expect(libraries).not_to_contain_text("still to look at")
    [row] = app.get("/api/libraries")["libraries"]
    assert row["waiting"] == 0
    expect(libraries).to_contain_text(f"{row['photos']:,} photos")


def test_a_second_folder_is_added_up(app: App) -> None:
    page = app.page
    for name in ("One", "Two"):
        _photos(app.home / name, 2)
    shutil.copy2(app.home / "Two" / "IMG_0.JPG", app.home / "Two" / "copy.JPG")
    shutil.copy2(app.home / "One" / "IMG_0.JPG", app.home / "One" / "copy.JPG")
    app.open()
    app.use("One")
    app.home_is_there()
    expect(_card(page, "Copies").locator(".big")).to_have_text("1")
    app.use("Two")
    expect(_card(page, "Libraries").get_by_role("listitem")).to_have_count(2, timeout=SLOW)
    expect(_card(page, "Copies").locator(".big")).to_have_text("2")
    assert _texts(_card(page, "Libraries"))[1:] == [
        "One", "3 photos", "Look again", "Two", "3 photos", "Look again",
    ]  # fmt: skip


def test_a_folder_without_photos(app: App) -> None:
    (app.home / "Empty").mkdir(parents=True)
    _photos(app.home / "Trips")
    app.open()
    app.use("Empty")
    card = _card(app.page, "No photos here")
    expect(card).to_contain_text("Culler found no photos in Empty.", timeout=SLOW)
    app.page.wait_for_timeout(550)
    app.use("Trips")
    expect(_card(app.page, "Copies")).to_be_visible(timeout=SLOW)
    expect(_card(app.page, "Libraries")).to_contain_text("2 photos")


def test_a_name_with_html_in_it(app: App) -> None:
    if sys.platform == "win32":
        pytest.skip("Windows doesn't allow such names")
    name = HTML.replace("/", "")
    _photos(app.home / name)
    app.open()
    dialog = app.pick(name)
    expect(dialog.locator(".picker-path")).to_have_text(str(app.home / name))
    dialog.get_by_role("button", name="Use this folder").click()
    app.home_is_there()
    expect(app.page.locator(".library-name")).to_have_text(name)
    expect(app.page.locator("main img, main b, dialog img")).to_have_count(0)


def test_an_unplugged_drive(app: App) -> None:
    page, root = app.page, app.home / "Drive"
    _photos(root)
    app.open()
    app.use("Drive")
    app.home_is_there()
    root.rename(app.home / "away")
    page.reload()
    libraries = _card(page, "Libraries")
    expect(libraries).to_contain_text("Can't reach its drive")
    expect(_card(page, "Copies")).to_be_visible()
    said = _listen(page)
    page.get_by_role("button", name="Look again").click()
    until(page, lambda: str(LibraryUnreachable(root)) in said())
    expect(libraries).to_contain_text("2 photos")
    expect(libraries).to_contain_text("Can't reach its drive")
    expect(libraries).not_to_contain_text(str(LibraryUnreachable(root)))
    (app.home / "away").rename(root)
    page.reload()
    expect(libraries).to_contain_text("2 photos")
    expect(libraries).not_to_contain_text("reach")  # it is back: nothing stays from before
    page.get_by_role("button", name="Look again").click()
    expect(libraries).not_to_contain_text("reach", timeout=SLOW)


def test_the_screens_when_culler_quits_and_starts_again(
    tmp_path: Path, chromium: Browser, problems: list[str]
) -> None:
    port = _free_port()
    with new_tab(chromium, f"http://127.0.0.1:{port}", problems) as page:
        with running_culler(tmp_path, port):
            App(page, tmp_path / "home").open()
            page.get_by_role("button", name="Choose a folder").click()
            expect(page.get_by_role("dialog")).to_be_visible()
            round_trip(page)
        with running_culler(tmp_path, port):
            page.get_by_role("button", name="Use this folder").click()
            expect(page.get_by_role("alert")).to_contain_text(guard.OLD_PAGE.split(". ")[0])
            page.get_by_role("button", name="Reload").click()
            expect(page.get_by_role("heading", level=1)).to_have_text(FIRST_RUN)
        page.evaluate("location.hash = '#/copies'")
        expect(page.get_by_role("alert")).to_contain_text(GONE.split(". ")[0])
    only_failed_requests(problems)


def _copies(folder: Path, count: int = 3) -> None:
    """Photos, and a copy of the first."""
    _photos(folder, count)
    shutil.copy2(folder / "IMG_0.JPG", folder / "copy.JPG")


def _comparing(page: Page) -> None:
    expect(page.get_by_role("heading", level=1)).to_have_text("Comparing copies", timeout=SLOW)


def test_stopped_while_copies_are_compared(
    tmp_path: Path, chromium: Browser, problems: list[str]
) -> None:
    """Every file was looked at, but the copies aren't known: Home doesn't say "0", not after a
    restart either, nor once another library is updated (U12, point 1)."""
    tmp_path = tmp_path.resolve()
    home, port = tmp_path / "home", _free_port()
    _copies(home / "Trips")
    _photos(home / "Other", 1)
    with new_tab(chromium, f"http://127.0.0.1:{port}", problems) as page:
        app = App(page, home)
        with running_culler(tmp_path, port, SLOW_COPIES):
            app.open()
            app.use("Trips")
            _comparing(page)
            expect(page.locator("main")).to_contain_text("of 2 files that may be copies")
            said = _listen(page)
            page.get_by_role("button", name="Stop").click()
            app.home_is_there(ended="stopped")
            until(page, lambda: said()[-1:] == ["Stopped."])
            copies, libraries = _card(page, "Copies"), _card(page, "Libraries")
            assert _texts(copies)[1] == NOT_KNOWN
            assert _texts(_card(page, "Space you'll get back"))[1] == NOT_KNOWN
            assert _texts(libraries)[1:] == ["Trips", "4 photos", "Not finished yet", "Go on"]
            shoot(page, "home-compare-stopped")
        with running_culler(tmp_path, port):
            page.reload()
            expect(libraries).to_contain_text("Not finished yet")
            assert _texts(copies)[1] == NOT_KNOWN
            app.use("Other")
            expect(libraries.get_by_role("listitem")).to_have_count(2, timeout=SLOW)
            expect(libraries).to_contain_text("1 photo", timeout=SLOW)
            app.home_is_there()
            expect(page.get_by_role("button", name="Look again")).to_have_count(1, timeout=SLOW)
            assert _texts(copies)[1] == NOT_KNOWN  # Other has none, but Trips isn't known
            [trips, other] = app.get("/api/libraries")["libraries"]
            assert (trips["sorted"], other["sorted"]) == (False, True)
            page.get_by_role("button", name="Go on").click()
            expect(page.get_by_role("button", name="Look again")).to_have_count(2, timeout=SLOW)
            expect(copies.locator(".big")).to_have_text("1")
            expect(page.get_by_text("Not finished yet")).to_have_count(0)


def test_a_drive_that_goes_away_while_copies_are_compared(
    tmp_path: Path, chromium: Browser, problems: list[str]
) -> None:
    """Point 2: not "0" either, and once it is back nothing stays of the failure but that Culler
    hasn't finished."""
    tmp_path = tmp_path.resolve()
    home, port = tmp_path / "home", _free_port()
    _copies(home / "Trips")
    with (
        new_tab(chromium, f"http://127.0.0.1:{port}", problems) as page,
        running_culler(tmp_path, port, SLOW_COPIES),
    ):
        app = App(page, home)
        app.open()
        app.use("Trips")
        _comparing(page)
        (home / "Trips").rename(home / "away")
        libraries = _card(page, "Libraries")
        expect(libraries).to_contain_text("Can't reach its drive", timeout=SLOW)
        assert _texts(_card(page, "Copies"))[1] == NOT_KNOWN
        (home / "away").rename(home / "Trips")
        page.reload()
        assert _texts(libraries)[1:] == ["Trips", "4 photos", "Not finished yet", "Go on"]
        assert _texts(_card(page, "Copies"))[1] == NOT_KNOWN


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX permissions")
def test_what_culler_couldnt_open(app: App) -> None:
    """A locked folder, a locked photo and a damaged one don't hide the numbers (U13)."""
    root = app.home / "Pics"
    _copies(root)
    _photos(root / "Locked")
    (root / "damaged.jpg").write_bytes(b"not a photo")
    (root / "locked.jpg").write_bytes(encode_jpeg(scene(9, 160, 128)))
    (root / "Locked").chmod(0)
    (root / "locked.jpg").chmod(0)
    try:
        if os.access(root / "locked.jpg", os.R_OK):
            pytest.skip("this account may open everything")
        app.open()
        app.use("Pics")
        app.home_is_there()
        expect(app.page.get_by_role("button", name="Look again")).to_be_visible(timeout=SLOW)
        assert _texts(_card(app.page, "Libraries"))[1:] == [
            "Pics",
            "6 photos",
            "2 photos Culler can't open",
            "1 folder Culler isn't allowed to open",
            "Look again",
        ]
        assert _texts(_card(app.page, "Copies"))[1] == "1"
    finally:
        (root / "Locked").chmod(0o700)
        (root / "locked.jpg").chmod(0o600)


def test_only_a_locked_folder(app: App) -> None:
    """Not "No photos here": Culler couldn't look everywhere."""
    if sys.platform == "win32":
        pytest.skip("needs POSIX permissions")
    root = app.home / "Pics"
    _photos(root / "Locked")
    (root / "Locked").chmod(0)
    try:
        if os.access(root / "Locked", os.R_OK):
            pytest.skip("this account may open everything")
        app.open()
        app.use("Pics")
        expect(_card(app.page, "Libraries")).to_contain_text(
            "1 folder Culler isn't allowed to open", timeout=SLOW
        )
        expect(app.page.get_by_text("No photos here")).to_have_count(0)
    finally:
        (root / "Locked").chmod(0o700)


# --- The folder picker ---------------------------------------------------------------------


def test_a_refused_folder_keeps_the_picker_open(app: App, problems: list[str]) -> None:
    page = app.page
    _photos(app.home / "Trips" / "2024")
    app.open()
    app.use("Trips")
    app.home_is_there()
    dialog = app.pick("Trips", "2024")
    use = dialog.get_by_role("button", name="Use this folder")
    said = _listen(page)
    use.click()
    message = folders.OVERLAPS.format(root=app.home / "Trips")
    refused = dialog.locator(".picker-message")
    expect(refused).to_have_text(message)
    round_trip(page)
    assert said() == [message]
    text, button = refused.bounding_box(), use.bounding_box()
    assert text is not None
    assert button is not None
    assert 0 < button["y"] - (text["y"] + text["height"]) < 40  # right above the buttons
    expect(use).to_be_enabled()
    expect(use).to_be_focused()
    dialog.get_by_role("button", name="Up").click()
    expect(refused).to_be_hidden()  # it was about the other folder
    assert len(app.get("/api/libraries")["libraries"]) == 1
    only_failed_requests(problems)


@pytest.mark.skipif(sys.platform == "win32", reason="needs POSIX permissions")
def test_a_folder_culler_may_not_open(app: App, problems: list[str]) -> None:
    locked = app.home / "Locked"
    _photos(locked)
    locked.chmod(0)
    if os.access(locked, os.R_OK):
        pytest.skip("this account may open everything")
    try:
        app.open()
        dialog = app.pick()
        round_trip(app.page)
        said = _listen(app.page)
        dialog.get_by_role("button", name="Locked").press("Enter")
        expect(dialog.locator(".picker-message")).to_have_text(folders.NO_ACCESS)
        assert said() == [folders.NO_ACCESS]
        expect(dialog.locator(".picker-path")).to_have_text(str(app.home))  # still there
        expect(dialog.get_by_role("button", name="Locked")).to_be_focused()
    finally:
        locked.chmod(0o700)
    only_failed_requests(problems)


# The rest needs no photos, so the answers are made up.


def _folders(path: str, *names: str) -> dict[str, object]:
    start = path.rstrip("/")
    return {
        "path": path,
        "parent": None if path == "/" else (start.rpartition("/")[0] or "/"),
        "folders": [{"name": name, "path": f"{start}/{name}"} for name in names],
    }


class Disk:
    """Folders by path, and First run on screen with the picker open. `drives` as GET
    /api/drives has them, by name and path."""

    def __init__(self, page: Page, drives: list[tuple[str, str]] | None = None) -> None:
        self.page = page
        self.asked: list[str | None] = []
        self.drives = [("Main disk", "/")] if drives is None else drives
        self.folders = {
            "/": ["Users", "Volumes"],
            "/Users": ["ana"],
            "/Users/ana": ["Music", "Pictures"],
            "/Users/ana/Pictures": ["2023", "2024", "Wedding copy"],
        }
        self.added: list[Any] = []
        page.route("**/api/folders*", self._list)
        page.route("**/api/drives", self._drives)
        page.route("**/api/libraries", self._add)

    def _drives(self, route: Route) -> None:
        self.asked.append("drives")
        drives = [{"name": name, "path": path} for name, path in self.drives]
        route.fulfill(json={"drives": drives})

    def _list(self, route: Route) -> None:
        query = self.page.evaluate(
            "(url) => new URL(url).searchParams.get('path')", route.request.url
        )
        self.asked.append(query)
        path = query or "/Users/ana"
        route.fulfill(json=_folders(path, *self.folders.get(path, [])))

    def _add(self, route: Route) -> None:
        if route.request.method == "GET":
            route.fulfill(json={"libraries": []})
        else:
            self.added.append(route.request.post_data_json)
            route.fulfill(status=201, json={"id": 1})

    def open(self) -> Locator:
        self.page.goto("/")
        self.page.get_by_role("button", name="Choose a folder").press("Enter")
        dialog = self.page.get_by_role("dialog", name="Choose a folder")
        expect(dialog.get_by_role("listitem").first).to_be_visible()
        return dialog


def _rows(dialog: Locator) -> list[str]:
    return dialog.get_by_role("listitem").all_inner_texts()


def test_finding_the_way(page: Page) -> None:
    disk = Disk(page)
    dialog = disk.open()
    said = _listen(page)
    path = dialog.locator(".picker-path")
    up = dialog.get_by_role("button", name="Up")
    expect(path).to_have_text("/Users/ana")
    assert _rows(dialog) == ["Music", "Pictures"]
    expect(
        dialog.get_by_text("Culler only looks. It never changes your photos here.")
    ).to_be_visible()
    expect(dialog.get_by_role("textbox")).to_have_count(0)  # no path to type in
    dialog.get_by_role("button", name="Pictures").press("Enter")
    expect(path).to_have_text("/Users/ana/Pictures")
    assert _rows(dialog) == ["2023", "2024", "Wedding copy"]
    expect(dialog.get_by_role("button", name="2023")).to_be_focused()
    for above in ("/Users/ana", "/Users", "/"):
        up.press("Enter")
        expect(path).to_have_text(above)
    expect(up).to_be_disabled()  # nothing is above
    expect(up).to_be_focused()
    asked = len(disk.asked)
    up.press("Enter")
    dialog.get_by_role("button", name="Home").press("Enter")
    expect(path).to_have_text("/Users/ana")
    expect(up).to_be_enabled()
    dialog.get_by_role("button", name="Drives").press("Enter")  # there is only the one
    expect(path).to_have_text("/")
    assert disk.asked[asked:] == [None, "drives", "/"]
    round_trip(page)
    assert said()[:2] == ["Pictures, 3 folders", "ana, 2 folders"]
    assert said()[-1] == "/, 2 folders"
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("button", name="Choose a folder")).to_be_focused()
    assert disk.added == []


def test_several_drives(page: Page) -> None:
    disk = Disk(page, [("C:\\", "C:\\"), ("D:\\", "D:\\")])
    dialog = disk.open()
    dialog.get_by_role("button", name="Drives").press("Enter")
    expect(dialog.locator(".picker-path")).to_have_text("Drives")
    assert _rows(dialog) == ["C:\\", "D:\\"]
    expect(dialog.get_by_role("button", name="Up")).to_be_disabled()
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    expect(dialog.locator(".picker-message")).to_have_text("Open a folder first.")
    dialog.get_by_role("button", name="D:\\").press("Enter")
    expect(dialog.get_by_text("No folders in here.")).to_be_visible()
    assert disk.asked[-1] == "D:\\"
    expect(dialog.locator(".picker-message")).to_be_hidden()
    assert disk.added == []


def test_drives_by_their_names(page: Page) -> None:
    """As on a Mac: the main disk, and the others under /Volumes (U15)."""
    disk = Disk(
        page, [("Macintosh HD", "/"), ("Backup", "/Volumes/Backup"), ("Card", "/Volumes/Card")]
    )
    disk.folders["/Volumes/Backup"] = ["Photos"]
    dialog = disk.open()
    said = _listen(page)
    dialog.get_by_role("button", name="Drives").press("Enter")
    expect(dialog.locator(".picker-path")).to_have_text("Drives")
    assert _rows(dialog) == ["Macintosh HD", "Backup", "Card"]
    until(page, lambda: said() == ["Drives, 3 drives"])
    shoot(page, "picker-drives")
    dialog.get_by_role("button", name="Backup", exact=True).press("Enter")
    expect(dialog.locator(".picker-path")).to_have_text("/Volumes/Backup")
    assert disk.asked[-1] == "/Volumes/Backup"
    assert _rows(dialog) == ["Photos"]


def test_drives_that_cant_be_listed(page: Page, problems: list[str]) -> None:
    """Words that say so, never "no drives". What is open stays."""
    disk = Disk(page)
    refusal = {"error": {"code": "no_drives", "message": folders.NO_DRIVES}}
    page.route("**/api/drives", lambda route: route.fulfill(status=503, json=refusal))
    dialog = disk.open()
    said = _listen(page)
    dialog.get_by_role("button", name="Drives").press("Enter")
    expect(dialog.locator(".picker-message")).to_have_text(folders.NO_DRIVES)
    until(page, lambda: said() == [folders.NO_DRIVES])
    shoot(page, "picker-no-drives")
    expect(dialog.locator(".picker-path")).to_have_text("/Users/ana")
    assert _rows(dialog) == ["Music", "Pictures"]
    # Adding starts an update. The fake's library isn't in the real Culler, so that is answered
    # here, and the test waits until it was: else the browser tells of it after the test.
    busy = {"error": {"code": "busy", "message": jobs.BUSY}}
    page.route("**/api/libraries/1/update", lambda route: route.fulfill(status=409, json=busy))
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    expect(page.locator(".toast")).to_have_text(f"Added ana. {jobs.BUSY}")
    assert disk.added == [{"path": "/Users/ana"}]
    until(page, lambda: len(problems) == 2)  # the drives and the update
    only_failed_requests(problems)


def test_folders_show_that_they_open(page: Page) -> None:
    """A chevron at the end, which a screen reader doesn't say, and a look under the pointer."""
    dialog = Disk(page).open()
    folder = dialog.get_by_role("button", name="Pictures", exact=True)
    after = folder.evaluate("(button) => getComputedStyle(button, '::after').content")
    assert "\u203a" in after
    assert after.endswith('/ ""')  # nothing to say
    expect(folder).to_have_accessible_name("Pictures")
    assert _rows(dialog) == ["Music", "Pictures"]
    background = "(button) => getComputedStyle(button).backgroundColor"
    assert folder.evaluate(background) == "rgba(0, 0, 0, 0)"
    folder.hover()
    until(page, lambda: folder.evaluate("(button) => button.getAnimations().length") == 0)
    bg = page.evaluate("getComputedStyle(document.documentElement).getPropertyValue('--bg')")
    assert folder.evaluate(background) == _rgb(bg)
    shoot(page, "picker-hover")


def _rgb(hex_colour: str) -> str:
    value = hex_colour.strip().lstrip("#")
    red, green, blue = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgb({red}, {green}, {blue})"


def test_odd_characters_in_a_path(page: Page) -> None:
    disk = Disk(page)
    name = "50% & more? #1 + é"
    disk.folders["/Users/ana"] = [name]
    disk.open().get_by_role("button", name=name).press("Enter")
    until(page, lambda: disk.asked[-1] == f"/Users/ana/{name}")


def test_only_the_last_folder_asked_for_is_shown(page: Page) -> None:
    disk = Disk(page)
    dialog = disk.open()
    slow: list[Route] = []
    page.route("**/api/folders?path=*Music", lambda route: slow.append(route))
    dialog.get_by_role("button", name="Music").press("Enter")
    until(page, lambda: len(slow) == 1)
    dialog.get_by_role("button", name="Pictures").press("Enter")
    expect(dialog.locator(".picker-path")).to_have_text("/Users/ana/Pictures")
    slow.pop().fulfill(json=_folders("/Users/ana/Music", "Choir"))
    round_trip(page)
    expect(dialog.locator(".picker-path")).to_have_text("/Users/ana/Pictures")
    assert _rows(dialog) == ["2023", "2024", "Wedding copy"]


def test_the_folder_on_screen_is_the_one_that_is_added(page: Page, problems: list[str]) -> None:
    """Not one that was still opening. The start is refused, but the folder is in."""
    disk = Disk(page)
    page.route(
        "**/api/libraries/1/update",
        lambda route: route.fulfill(
            status=409, json={"error": {"code": "busy", "message": jobs.BUSY}}
        ),
    )
    dialog = disk.open()
    slow: list[Route] = []
    page.route("**/api/folders?path=*Music", lambda route: slow.append(route))
    dialog.get_by_role("button", name="Music").press("Enter")
    until(page, lambda: len(slow) == 1)
    said = _listen(page)
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    expect(dialog).to_have_count(0)
    assert disk.added == [{"path": "/Users/ana"}]
    expect(page.locator(".toast")).to_have_text(f"Added ana. {jobs.BUSY}")
    slow.pop().fulfill(json=_folders("/Users/ana/Music"))
    until(page, lambda: said() == [f"Added ana. {jobs.BUSY}"])
    only_failed_requests(problems)


def test_the_folder_stays_while_it_is_being_added(page: Page, problems: list[str]) -> None:
    disk = Disk(page)
    dialog = disk.open()
    slow: list[Route] = []
    adding: list[Route] = []
    page.route("**/api/folders?path=*Music", lambda route: slow.append(route))
    page.route("**/api/libraries", lambda route: adding.append(route))
    dialog.get_by_role("button", name="Music").press("Enter")
    until(page, lambda: len(slow) == 1)
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    until(page, lambda: len(adding) == 1)
    slow.pop().fulfill(json=_folders("/Users/ana/Music", "Choir"))
    round_trip(page)
    refusal = {"error": {"code": "not_allowed", "message": folders.NOT_ALLOWED}}
    adding.pop().fulfill(status=409, json=refusal)
    expect(dialog.locator(".picker-message")).to_have_text(folders.NOT_ALLOWED)
    expect(dialog.locator(".picker-path")).to_have_text("/Users/ana")  # what was refused
    only_failed_requests(problems)


def test_the_home_folder_cant_be_opened(page: Page, problems: list[str]) -> None:
    Disk(page)
    refusal = {"error": {"code": "no_access", "message": folders.NO_ACCESS}}
    page.route("**/api/folders", lambda route: route.fulfill(status=403, json=refusal))
    page.goto("/")
    page.get_by_role("button", name="Choose a folder").click()
    message = page.locator(".picker-message")
    expect(message).to_have_text(folders.NO_ACCESS)
    page.get_by_role("button", name="Use this folder").click()
    expect(message).to_have_text("Open a folder first.")
    only_failed_requests(problems)


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("name", LONG_NAMES.values(), ids=LONG_NAMES)
def test_long_folder_names(page: Page, width: int, name: str) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    disk = Disk(page)
    disk.folders["/Users/ana"] = [f"{name}{n}" for n in range(60)]
    dialog = disk.open()
    assert page.evaluate(STICKS_OUT) == []
    expect(dialog.get_by_role("button", name="Use this folder")).to_be_in_viewport(ratio=1)
    dialog.get_by_role("button", name=f"{name}0", exact=True).press("Enter")
    expect(dialog.get_by_text("No folders in here.")).to_be_visible()
    assert page.evaluate(STICKS_OUT) == []
    expect(dialog.get_by_role("button", name="Use this folder")).to_be_in_viewport(ratio=1)


def test_screenshots_of_first_run_and_the_picker(page: Page, problems: list[str]) -> None:
    disk = Disk(page)
    disk.folders["/Users/ana/Pictures"] = [
        "2023",
        "2024",
        "Photos from the old drive, sorted once by Anna and then again by Ben, "
        "before we moved house and bought the new camera (copy 2)",
        "Wedding copy",
    ]
    page.goto("/")
    expect(page.get_by_role("heading", level=1)).to_have_text(FIRST_RUN)
    shoot(page, "first-run")
    dialog = disk.open()
    dialog.get_by_role("button", name="Pictures").press("Enter")
    expect(dialog.get_by_role("button", name="2023")).to_be_focused()
    shoot(page, "picker")
    message = folders.OVERLAPS.format(root="/Users/ana/Pictures/2024")
    refusal = {"error": {"code": "overlaps", "message": message}}
    page.route(
        "**/api/libraries",
        lambda route: (
            route.fallback()
            if route.request.method == "GET"
            else route.fulfill(status=409, json=refusal)
        ),
    )
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    expect(dialog.locator(".picker-message")).to_have_text(message)
    shoot(page, "picker-refused")
    only_failed_requests(problems)
