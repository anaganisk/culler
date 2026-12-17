"""Choosing a folder, with a real Culler and real (synthetic) photos in a temp home folder."""

from __future__ import annotations

import os
import shutil
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Locator, Page, Route, expect

from culler.paths import LibraryUnreachable
from culler.server import folders, guard, jobs
from tests.browser.conftest import SLOW_CULLER, new_tab, running_culler
from tests.browser.shots import shoot
from tests.browser.test_api import GONE, _only_failed_requests, _round_trip, _until
from tests.browser.test_home import HTML, _card, _listen, _texts
from tests.browser.test_shell import LONG_NAMES, STICKS_OUT, WIDTHS
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_jpeg, scene
from tests.fixtures.library import Manifest, build_stub_library
from tests.test_server_read import _expected_photos
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser

FIRST_RUN: Final = "Start with a folder of photos"
SLOW: Final = 60_000  # ms: an update, on a busy computer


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
        _until(self.page, lambda: dialog.locator(".picker-path").inner_text().endswith(name))
        return dialog.locator(".picker-path").inner_text()

    def use(self, *names: str) -> None:
        self.pick(*names).get_by_role("button", name="Use this folder").click()

    def home_is_there(self) -> None:
        expect(_card(self.page, "Libraries")).to_be_visible(timeout=SLOW)


@pytest.fixture
def app(
    request: pytest.FixtureRequest, tmp_path: Path, chromium: Browser, problems: list[str]
) -> Iterator[App]:
    """With `SLOW_CULLER` as its parameter, updates take a while."""
    tmp_path = tmp_path.resolve()
    assert_in_temp(tmp_path)
    with (
        running_culler(tmp_path, _free_port(), getattr(request, "param", None)) as address,
        new_tab(chromium, address, problems) as page,
    ):
        yield App(page, tmp_path / "home")
    assert problems == []


def _photos(folder: Path, count: int = 2) -> None:
    folder.mkdir(parents=True)
    for n in range(count):
        (folder / f"IMG_{n}.JPG").write_bytes(encode_jpeg(scene(n, 160, 128)))


# --- From the first click to Home ----------------------------------------------------------


def test_from_first_run_to_home(app: App, synthetic_library: Manifest) -> None:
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
    app.home_is_there()
    assert page.url.endswith("#/home")
    # It is soon through, so which of the steps were to be seen is a matter of luck.
    titles = page.evaluate("[...window.titles]")
    steps = ["Finding your photos", "Looking through Wedding copy", "Putting piles together"]
    assert titles == [FIRST_RUN, *[step for step in steps if step in titles], "Home"]
    assert len(titles) > 2
    [row] = app.get("/api/libraries")["libraries"]
    photos = len(_expected_photos(m))
    assert _texts(_card(page, "Libraries"))[1:] == [
        "Wedding copy",
        f"{photos} photos",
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
    shoot(page, "home-real")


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


@pytest.mark.parametrize("app", [SLOW_CULLER], indirect=True, ids=[""])
def test_stop_reload_and_go_on(app: App) -> None:
    page = app.page
    made = build_stub_library(app.home / "Big", 200, real_jpegs=True)
    total = sum(file.kind != "xmp" for file in made.files.values())
    app.open()
    app.use("Big")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Looking through Big", timeout=SLOW)
    page.reload()
    expect(heading).to_have_text("Looking through Big")
    expect(page.locator("main")).to_contain_text(f" of {total} files")
    page.get_by_role("button", name="Stop").click()
    libraries = _card(page, "Libraries")
    expect(libraries).to_contain_text("still to look at", timeout=SLOW)
    [row] = app.get("/api/libraries")["libraries"]
    assert 0 < row["waiting"] < total
    expect(libraries).to_contain_text(f"{row['waiting']:,} files still to look at")
    expect(_card(page, "Copies")).to_contain_text("Not known yet")
    page.reload()
    expect(libraries).to_contain_text(f"{row['waiting']:,} files still to look at")
    page.get_by_role("button", name="Look again").click()
    expect(heading).to_have_text("Looking through Big", timeout=SLOW)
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
    page.get_by_role("button", name="Look again").click()
    expect(libraries).to_contain_text(str(LibraryUnreachable(root)), timeout=SLOW)
    expect(libraries).to_contain_text("2 photos")
    (app.home / "away").rename(root)
    page.wait_for_timeout(550)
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
            _round_trip(page)
        with running_culler(tmp_path, port):
            page.get_by_role("button", name="Use this folder").click()
            expect(page.get_by_role("alert")).to_contain_text(guard.OLD_PAGE.split(". ")[0])
            page.get_by_role("button", name="Reload").click()
            expect(page.get_by_role("heading", level=1)).to_have_text(FIRST_RUN)
        page.evaluate("location.hash = '#/copies'")
        expect(page.get_by_role("alert")).to_contain_text(GONE.split(". ")[0])
    _only_failed_requests(problems)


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
    _round_trip(page)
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
    _only_failed_requests(problems)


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
        _round_trip(app.page)
        said = _listen(app.page)
        dialog.get_by_role("button", name="Locked").press("Enter")
        expect(dialog.locator(".picker-message")).to_have_text(folders.NO_ACCESS)
        assert said() == [folders.NO_ACCESS]
        expect(dialog.locator(".picker-path")).to_have_text(str(app.home))  # still there
        expect(dialog.get_by_role("button", name="Locked")).to_be_focused()
    finally:
        locked.chmod(0o700)
    _only_failed_requests(problems)


# The rest needs no photos, so the answers are made up.


def _folders(path: str, *names: str, **more: object) -> dict[str, object]:
    start = path.rstrip("/")
    return {
        "path": path,
        "parent": None if path == "/" else (start.rpartition("/")[0] or "/"),
        "places": ["/Users/ana", "/"],
        "folders": [{"name": name, "path": f"{start}/{name}"} for name in names],
        **more,
    }


class Disk:
    """Folders by path, and First run on screen with the picker open."""

    def __init__(self, page: Page, **more: object) -> None:
        self.page = page
        self.asked: list[str | None] = []
        self.more = more
        self.folders = {
            "/": ["Users", "Volumes"],
            "/Users": ["ana"],
            "/Users/ana": ["Music", "Pictures"],
            "/Users/ana/Pictures": ["2023", "2024", "Wedding copy"],
        }
        self.added: list[Any] = []
        page.route("**/api/folders*", self._list)
        page.route("**/api/libraries", self._add)

    def _list(self, route: Route) -> None:
        query = self.page.evaluate(
            "(url) => new URL(url).searchParams.get('path')", route.request.url
        )
        self.asked.append(query)
        path = query or "/Users/ana"
        route.fulfill(json=_folders(path, *self.folders.get(path, []), **self.more))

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
    assert disk.asked[asked:] == [None, "/"]
    _round_trip(page)
    assert said()[:2] == ["Pictures, 3 folders", "ana, 2 folders"]
    assert said()[-1] == "/, 2 folders"
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(page.get_by_role("button", name="Choose a folder")).to_be_focused()
    assert disk.added == []


def test_several_drives(page: Page) -> None:
    disk = Disk(page, places=["C:\\Users\\ana", "C:\\", "D:\\"])
    dialog = disk.open()
    dialog.get_by_role("button", name="Drives").press("Enter")
    assert _rows(dialog) == ["C:\\", "D:\\"]
    expect(dialog.locator(".picker-path")).to_have_text("Drives")
    expect(dialog.get_by_role("button", name="Up")).to_be_disabled()
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    expect(dialog.locator(".picker-message")).to_have_text("Open a folder first.")
    dialog.get_by_role("button", name="D:\\").press("Enter")
    expect(dialog.get_by_text("No folders in here.")).to_be_visible()
    assert disk.asked[-1] == "D:\\"
    expect(dialog.locator(".picker-message")).to_be_hidden()
    assert disk.added == []


def test_odd_characters_in_a_path(page: Page) -> None:
    disk = Disk(page)
    name = "50% & more? #1 + é"
    disk.folders["/Users/ana"] = [name]
    disk.open().get_by_role("button", name=name).press("Enter")
    _until(page, lambda: disk.asked[-1] == f"/Users/ana/{name}")


def test_only_the_last_folder_asked_for_is_shown(page: Page) -> None:
    disk = Disk(page)
    dialog = disk.open()
    slow: list[Route] = []
    page.route("**/api/folders?path=*Music", lambda route: slow.append(route))
    dialog.get_by_role("button", name="Music").press("Enter")
    _until(page, lambda: len(slow) == 1)
    dialog.get_by_role("button", name="Pictures").press("Enter")
    expect(dialog.locator(".picker-path")).to_have_text("/Users/ana/Pictures")
    slow.pop().fulfill(json=_folders("/Users/ana/Music", "Choir"))
    _round_trip(page)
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
    _until(page, lambda: len(slow) == 1)
    said = _listen(page)
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    expect(dialog).to_have_count(0)
    assert disk.added == [{"path": "/Users/ana"}]
    expect(page.locator(".toast")).to_have_text(f"Added ana. {jobs.BUSY}")
    slow.pop().fulfill(json=_folders("/Users/ana/Music"))
    _until(page, lambda: said() == [f"Added ana. {jobs.BUSY}"])
    _only_failed_requests(problems)


def test_the_folder_stays_while_it_is_being_added(page: Page, problems: list[str]) -> None:
    disk = Disk(page)
    dialog = disk.open()
    slow: list[Route] = []
    adding: list[Route] = []
    page.route("**/api/folders?path=*Music", lambda route: slow.append(route))
    page.route("**/api/libraries", lambda route: adding.append(route))
    dialog.get_by_role("button", name="Music").press("Enter")
    _until(page, lambda: len(slow) == 1)
    dialog.get_by_role("button", name="Use this folder").press("Enter")
    _until(page, lambda: len(adding) == 1)
    slow.pop().fulfill(json=_folders("/Users/ana/Music", "Choir"))
    _round_trip(page)
    refusal = {"error": {"code": "not_allowed", "message": folders.NOT_ALLOWED}}
    adding.pop().fulfill(status=409, json=refusal)
    expect(dialog.locator(".picker-message")).to_have_text(folders.NOT_ALLOWED)
    expect(dialog.locator(".picker-path")).to_have_text("/Users/ana")  # what was refused
    _only_failed_requests(problems)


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
    _only_failed_requests(problems)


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
    _only_failed_requests(problems)
