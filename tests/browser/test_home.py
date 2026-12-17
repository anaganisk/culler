"""Home, the analysing screen and what is on screen when, with answers made up by the test.
A real library is in test_first_run.py."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, Final

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from culler.paths import LibraryUnreachable
from culler.server import errors, jobs
from tests.browser.shots import SCHEMES, shoot
from tests.browser.test_api import _only_failed_requests, _round_trip, _until
from tests.browser.test_shell import LONG_NAMES, PAIRS, STICKS_OUT, WIDTHS, _css, _luminance

pytestmark = pytest.mark.browser

Json = dict[str, Any]
BUSY: Final = "Culler is busy with something else. You can go on when it's done."
NOT_KNOWN: Final = "Not known yet. Culler hasn't finished looking."


def _library(library_id: int = 1, name: str = "Wedding copy", **changes: object) -> Json:
    """A library that was looked through, with nothing decided yet."""
    return {
        "id": library_id,
        "root": f"/Users/ana/Pictures/{name}",
        "name": name,
        "reachable": True,
        "photos": 1240,
        "keep": 0,
        "set_aside": 0,
        "held": 0,
        "bursts": 48,
        "lookalikes": 10,
        "copy_sets": 124,
        "waiting": 0,
        "last_scan": 1.5,
        "piles": 58,  # not from GET /api/libraries, as the next two: see `World`
        "left": 58,
        "bytes_back": 1_234_000_000,
        **changes,
    }


def _never(library_id: int = 1, name: str = "Wedding copy", **changes: object) -> Json:
    """One that was added, and that is all."""
    nothing = dict.fromkeys(
        ["photos", "bursts", "lookalikes", "copy_sets", "piles", "left", "bytes_back"], 0
    )
    return _library(library_id, name, **{**nothing, "last_scan": None, **changes})


def _job(state: str = "running", **changes: object) -> Json:
    return {
        "id": 1,
        "kind": "update",
        "library_id": 1,
        "state": state,
        "step": "analyse",
        "done": 0,
        "total": 0,
        "stoppable": True,
        "result": None,
        "error": None,
        **changes,
    }


class World:
    """What the server says, until the test changes it."""

    def __init__(self, page: Page, *libraries: Json, job: Json | None = None) -> None:
        self.page = page
        self.libraries = list(libraries)
        self.job = job
        self.sent: list[str] = []  # every change the page asked for
        self.polls = 0
        page.route("**/api/libraries", self._libraries)
        page.route(re.compile(r"/api/libraries/\d+/(piles|copies)\?limit=1$"), self._library)
        page.route("**/api/job", self._job)
        page.route("**/api/libraries/*/update", self._update)
        page.route("**/api/job/*/stop", self._stop)

    def open(self, screen: str = "home") -> None:
        self.page.goto(f"/#/{screen}")
        expect(self.page.locator("main h1")).to_have_count(1)

    def _libraries(self, route: Route) -> None:
        extra = ("piles", "left", "bytes_back")
        rows = [{k: v for k, v in row.items() if k not in extra} for row in self.libraries]
        route.fulfill(json={"libraries": rows})

    def _library(self, route: Route) -> None:
        *_, library_id, what = route.request.url.partition("?")[0].split("/")
        [row] = [row for row in self.libraries if row["id"] == int(library_id)]
        if what == "piles":
            answer = {"piles": [], "next": None, "total": row["piles"], "left": row["left"]}
        else:
            total, back = row["copy_sets"], row["bytes_back"]
            answer = {"sets": [], "next": None, "total": total, "bytes_back": back}
        route.fulfill(json=answer)

    def _job(self, route: Route) -> None:
        self.polls += 1
        route.fulfill(json={"job": self.job})

    def _update(self, route: Route) -> None:
        self.sent.append(route.request.url.partition("/api/")[2])
        self.job = _job(id=(self.job or {"id": 0})["id"] + 1, step="scan")
        route.fulfill(status=202, json=self.job)

    def _stop(self, route: Route) -> None:
        self.sent.append(route.request.url.partition("/api/")[2])
        assert self.job is not None
        self.job = {**self.job, "state": "stopping"}
        route.fulfill(json=self.job)

    def polled(self, times: int = 2) -> None:
        """So many more answers about the job have been given."""
        before = self.polls
        _until(self.page, lambda: self.polls >= before + times)
        _round_trip(self.page)


def _card(page: Page, title: str) -> Locator:
    heading = page.get_by_role("heading", name=title, exact=True)
    return page.locator("main .card").filter(has=heading)


def _texts(card: Locator) -> list[str]:
    return [line for line in card.inner_text().split("\n") if line]


SAID: Final = """() => {
  window.said = [];
  new MutationObserver((changes) => {
    for (const { target, addedNodes } of changes) {
      if (target.matches?.(".live")) window.said.push(...[...addedNodes].map((n) => n.textContent));
    }
  }).observe(document.body, { childList: true, subtree: true });
}"""


def _listen(page: Page) -> Callable[[], list[str]]:
    """Everything that is announced from now on."""
    page.evaluate(SAID)
    return lambda: list(page.evaluate("window.said"))


# --- Home --------------------------------------------------------------------------------


def test_home_when_nothing_is_decided_yet(page: Page) -> None:
    World(page, _library()).open()
    assert _texts(_card(page, "Copies")) == [
        "Copies",
        "124",
        "photos you have more than once",
        "Coming soon",
    ]
    assert _texts(_card(page, "Bursts")) == [
        "Bursts",
        "48",
        "times you took several shots in a row",
        "Coming soon",
    ]
    assert _texts(_card(page, "Lookalikes")) == [
        "Lookalikes",
        "10",
        "piles of photos that look nearly the same",
        "Coming soon",
    ]
    expect(page.locator("main a")).to_have_count(0)  # those screens don't exist yet
    assert _texts(_card(page, "Libraries")) == [
        "Libraries",
        "Wedding copy",
        "1,240 photos",
        "Look again",
    ]
    assert _texts(_card(page, "Still climbing")) == ["Still climbing", "0% done. 58 piles to go."]
    assert _texts(_card(page, "Space you'll get back")) == [
        "Space you'll get back",
        "1.2 GB",
        "from extra copies. Nothing is deleted until you say so.",
    ]
    expect(page.get_by_role("button", name="Add a folder")).to_be_enabled()
    expect(page.get_by_text(re.compile(r"\bAI\b"))).to_have_count(0)
    assert _css(page, ".big", "font-variant-numeric") == "tabular-nums"
    shoot(page, "home-start")


def test_home_for_one_of_each(page: Page) -> None:
    one = _library(copy_sets=1, bursts=1, lookalikes=1, photos=1, piles=2, left=2, bytes_back=1)
    World(page, one).open()
    for text in (
        "photo you have more than once",
        "time you took several shots in a row",
        "pile of photos that look nearly the same",
        "1 photo",
        "1 KB",
    ):
        expect(page.locator("main").get_by_text(text, exact=True)).to_be_visible()


def test_home_when_everything_is_decided(page: Page) -> None:
    World(page, _library(left=0, keep=800, set_aside=440)).open()
    assert _texts(_card(page, "Over the hill")) == [
        "Over the hill",
        "100% done. Every pile is decided.",
    ]
    expect(_card(page, "Copies")).to_contain_text("124")  # they are still there
    shoot(page, "home-decided")


@pytest.mark.parametrize(
    ("piles", "left", "heading", "text", "dot"),
    [
        (58, 58, "Still climbing", "0% done. 58 piles to go.", (4, 62)),
        (1000, 999, "Still climbing", "1% done. 999 piles to go.", (4, 62)),
        (2400, 1201, "Still climbing", "50% done. 1,201 piles to go.", (80, 10)),
        (2, 1, "Over the hill", "50% done. Mostly quick calls from here.", (80, 10)),
        (100, 27, "Over the hill", "73% done. Mostly quick calls from here.", (112, 33)),
        (1000, 1, "Over the hill", "99% done. Mostly quick calls from here.", (156, 62)),
        (3, 0, "Over the hill", "100% done. Every pile is decided.", (156, 62)),
        (4, 3, "Still climbing", "25% done. 3 piles to go.", (45, 36)),
    ],
)
def test_the_hill(
    page: Page, piles: int, left: int, heading: str, text: str, dot: tuple[int, int]
) -> None:
    World(page, _library(piles=piles, left=left)).open()
    card = _card(page, heading)
    assert _texts(card) == [heading, text]
    expect(card.get_by_role("img", name=f"Progress: {heading}")).to_be_visible()
    circle = card.locator("circle")
    at = [float(circle.get_attribute(name) or "nan") for name in ("cx", "cy")]
    assert at == pytest.approx(dot, abs=1)


def test_home_without_piles_or_copies(page: Page) -> None:
    World(page, _never(last_scan=1.5, photos=1240)).open()
    for title in ("Copies", "Bursts", "Lookalikes"):
        assert _texts(_card(page, title))[1] == "0"
    assert _texts(_card(page, "No piles to go through")) == [
        "No piles to go through",
        "Culler found no bursts or lookalikes.",
    ]
    assert _texts(_card(page, "Space you'll get back"))[1:] == ["None: there are no extra copies."]
    expect(page.locator(".hill")).to_have_count(0)
    shoot(page, "home-no-piles")


def test_several_libraries_are_added_up(page: Page) -> None:
    World(
        page,
        _library(),
        _library(2, "2024", photos=800, copy_sets=1000, bursts=2, lookalikes=0, piles=2, left=0,
                 bytes_back=20_200_000_000),
        _library(3, "2024", root="/Volumes/Backup/2024", photos=0, copy_sets=0, bursts=0,
                 lookalikes=0, piles=0, left=0, bytes_back=0),
    ).open()  # fmt: skip
    assert _texts(_card(page, "Copies"))[1] == "1,124"
    assert _texts(_card(page, "Bursts"))[1] == "50"
    assert _texts(_card(page, "Lookalikes"))[1] == "10"
    assert _texts(_card(page, "Space you'll get back"))[1] == "21.4 GB"
    assert _texts(_card(page, "Still climbing"))[1] == "3% done. 58 piles to go."
    rows = _card(page, "Libraries").get_by_role("listitem")
    assert [_texts(row) for row in rows.all()] == [
        ["Wedding copy", "1,240 photos", "Look again"],
        # Two of the same name: where they are tells them apart.
        ["2024", "/Users/ana/Pictures/2024", "800 photos", "Look again"],
        ["2024", "/Volumes/Backup/2024", "No photos found", "Look again"],
    ]
    shoot(page, "home-several")


def test_an_unreachable_library(page: Page) -> None:
    World(page, _library(), _library(2, "Old drive", reachable=False, photos=310)).open()
    row = _card(page, "Libraries").get_by_role("listitem").nth(1)
    assert _texts(row) == ["Old drive", "310 photos", "Can't reach its drive", "Look again"]
    expect(_card(page, "Copies")).to_contain_text("248")
    shoot(page, "home-unreachable")


def test_after_the_first_update_was_stopped(page: Page) -> None:
    """Nothing is put together yet, so Home doesn't claim that there is nothing."""
    stopped = _job("stopped", result={"scan": {}, "analyse": {}, "group": None})
    World(page, _never(photos=1240, last_scan=1.5, waiting=960), job=stopped).open()
    for title in ("Copies", "Bursts", "Lookalikes"):
        assert _texts(_card(page, title)) == [title, NOT_KNOWN, "Coming soon"]
    assert _texts(_card(page, "Space you'll get back"))[1:] == [NOT_KNOWN]
    assert _texts(_card(page, "No piles yet"))[1:] == [
        "Culler puts them together once it has looked at every file."
    ]
    assert _texts(_card(page, "Libraries"))[1:] == [
        "Wedding copy",
        "1,240 photos",
        "960 files still to look at",
        "Look again",
    ]
    shoot(page, "home-stopped")


def test_what_is_known_so_far(page: Page) -> None:
    """A second update was stopped: what the first one found is still there."""
    World(page, _library(waiting=1)).open()
    expect(_card(page, "Copies")).to_contain_text("photos you have more than once, so far")
    expect(_card(page, "Space you'll get back")).to_contain_text("from extra copies, so far.")
    expect(_card(page, "Libraries")).to_contain_text("1 file still to look at")


@pytest.mark.parametrize(
    ("state", "step", "group", "known"),
    [
        ("stopped", "analyse", None, False),  # while copies were compared, say
        ("failed", "group", None, False),
        ("stopped", "group", {"bursts": 0}, True),  # it was through by then
        ("done", "group", {"bursts": 0}, True),
    ],
)
def test_every_file_was_looked_at_but_no_piles_made(
    page: Page, state: str, step: str, group: Json | None, known: bool
) -> None:
    ended = _job(state, step=step, result={"group": group}, error="Oh." if group is None else None)
    World(page, _never(photos=5, last_scan=1.5), job=ended).open()
    assert _texts(_card(page, "Copies"))[1] == ("0" if known else NOT_KNOWN)
    expect(page.get_by_text("Not finished yet")).to_have_count(0 if known else 1)


def test_after_a_failed_update(page: Page) -> None:
    """The server's own words stay, also after a reload, and so does the library."""
    message = str(LibraryUnreachable("/Volumes/Backup/Wedding copy"))  # type: ignore[arg-type]
    world = World(page, _library(), _library(2, "2024"))
    world.open()
    said = _listen(page)
    page.locator("#look-1").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    world.libraries[0]["reachable"] = False
    world.job = _job("failed", id=1, error=message)
    row = _card(page, "Libraries").get_by_role("listitem").first
    expect(row).to_contain_text(message)
    assert _texts(row) == ["Wedding copy", "1,240 photos", message, "Look again"]
    _until(page, lambda: message in said())
    _round_trip(page)
    assert said().count(message) == 1
    expect(_card(page, "Libraries").get_by_text(message)).to_have_count(1)  # not under 2024
    shoot(page, "home-failed")
    page.reload()
    expect(row).to_contain_text(message)
    assert page.get_by_role("status").inner_text() == ""  # old news


def test_a_library_that_was_never_looked_at(page: Page) -> None:
    world = World(page, _never())
    world.open()
    assert _texts(_card(page, "Libraries"))[1:] == ["Wedding copy", "Not looked at yet", "Look now"]
    assert _texts(_card(page, "Copies"))[1] == NOT_KNOWN
    expect(page.get_by_text("No photos")).to_have_count(0)
    page.get_by_role("button", name="Look now").click()
    _until(page, lambda: world.sent == ["libraries/1/update"])


def test_no_photos_at_all(page: Page) -> None:
    World(page, _never(last_scan=1.5)).open()
    card = _card(page, "No photos here")
    assert _texts(card) == [
        "No photos here",
        "Culler found no photos in Wedding copy. Try another folder.",
        "Choose another folder",
    ]
    for title in ("Copies", "Bursts", "Lookalikes", "Space you'll get back"):
        expect(_card(page, title)).to_have_count(0)
    expect(_card(page, "Libraries")).to_contain_text("No photos found")
    shoot(page, "home-empty")
    card.get_by_role("button").click()
    expect(page.get_by_role("dialog", name="Choose a folder")).to_be_visible()


@pytest.mark.parametrize("width", WIDTHS)
def test_no_photos_fills_the_window_too(page: Page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    World(page, _never(last_scan=1.5)).open()
    box = _card(page, "Libraries").bounding_box()
    assert box is not None
    assert box["x"] + box["width"] == pytest.approx(width - 22, abs=1)


def test_photos_in_the_holding_area_are_still_photos(page: Page) -> None:
    World(page, _never(last_scan=1.5, held=12)).open()
    expect(_card(page, "Copies")).to_contain_text("0")
    expect(_card(page, "Libraries")).to_contain_text("0 photos")
    expect(page.get_by_text("No photos")).to_have_count(0)


def test_look_again(page: Page, problems: list[str]) -> None:
    world = World(page, _library(), _library(2, "2024"))
    world.open()
    look = page.get_by_role("button", name="Look again").nth(1)
    expect(look).to_have_accessible_description("2024")
    look.focus()
    page.keyboard.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    expect(page.get_by_role("heading", level=1)).to_be_focused()
    assert world.sent == ["libraries/2/update"]
    assert problems == []


def test_look_again_while_culler_is_busy_elsewhere(page: Page, problems: list[str]) -> None:
    """Another tab was quicker. That job is followed from now on."""
    world = World(page, _library())
    busy = {"error": {"code": "busy", "message": jobs.BUSY}}
    page.route("**/update", lambda route: route.fulfill(status=409, json=busy))
    world.open()
    world.job = _job(step="scan")
    page.get_by_role("button", name="Look again").click()
    expect(page.locator(".toast")).to_have_text(jobs.BUSY)
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    _only_failed_requests(problems)


def test_while_another_kind_of_job_runs(page: Page) -> None:
    world = World(page, _library(), job=_job(kind="move", stoppable=False, step=None))
    world.open()
    look = page.get_by_role("button", name="Look again")
    add = page.get_by_role("button", name="Add a folder")
    for button in (look, add):
        expect(button).to_be_disabled()
        button.focus()
        expect(button).to_be_focused()  # so that nobody loses their place
        page.keyboard.press("Enter")
        button.click(force=True)
    expect(_card(page, "Libraries")).to_contain_text(BUSY)
    expect(_card(page, "More photos?")).to_contain_text(BUSY)
    shoot(page, "home-busy")
    _round_trip(page)
    assert world.sent == []
    expect(page.get_by_role("dialog")).to_have_count(0)
    world.job = _job("done", kind="move")
    expect(look).to_be_enabled()
    expect(add).to_be_enabled()
    expect(page.get_by_text(BUSY)).to_have_count(0)


# --- Analysing ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("job", "heading", "line", "share"),
    [
        (_job(step=None), "Finding your photos",
         "Culler is listing the files in Wedding copy.", None),
        (_job(step="recover"), "Finishing an earlier move",
         "It was cut short, so Culler puts that right first.", None),
        (_job(kind="recover", library_id=None, step=None, stoppable=False),
         "Finishing an earlier move",
         "It was cut short, so Culler puts that right first.", None),
        (_job(step="scan"), "Finding your photos",
         "Culler is listing the files in Wedding copy.", None),
        (_job(), "Looking through Wedding copy", "Getting ready", 0),
        (_job(done=1, total=1), "Looking through Wedding copy", "1 of 1 file", 1),
        (_job(done=1240, total=2000), "Looking through Wedding copy",
         "1,240 of 2,000 files", 0.62),
        (_job(step="group"), "Putting piles together",
         "Culler has looked at every file in Wedding copy.", 1),
    ],
)  # fmt: skip
def test_the_steps(page: Page, job: Json, heading: str, line: str, share: float | None) -> None:
    World(page, _library(), job=job).open()
    expect(page.get_by_role("heading", level=1)).to_have_text(heading)
    expect(page.locator("main").get_by_text(line, exact=True)).to_be_visible()
    bar = page.get_by_role("progressbar", name="Progress")
    expect(bar).to_be_visible()
    at = bar.evaluate("(bar) => bar.hasAttribute('value') ? bar.value : null")
    assert at == (None if share is None else pytest.approx(share))
    stop = page.get_by_role("button", name="Stop")
    expect(stop).to_have_count(1 if job["stoppable"] else 0)
    expect(page.get_by_text("You can stop and go on later.")).to_be_visible(
        visible=bool(job["stoppable"])
    )
    expect(_card(page, "Nothing is deleted until you say so")).to_be_visible()
    assert 2 <= _card(page, "What happens next").get_by_role("listitem").count() <= 3


def test_the_numbers_move_and_the_button_stays(page: Page) -> None:
    """Drawn again at each poll, Stop could vanish between pressing and letting go."""
    world = World(page, _library(), job=_job(done=1000, total=2000))
    world.open()
    said = _listen(page)
    expect(page.get_by_text("1,000 of 2,000 files")).to_be_visible()
    shoot(page, "analysing")
    stop = page.get_by_role("button", name="Stop")
    stop.focus()
    page.evaluate("window.stopButton = document.getElementById('stop')")
    for done in (1200, 1240):
        world.job = _job(done=done, total=2000)
        expect(page.get_by_text(f"{done:,} of 2,000 files")).to_be_visible()
    assert page.evaluate("window.stopButton === document.getElementById('stop')")
    expect(stop).to_be_focused()
    assert said() == []  # not at every number
    world.job = _job(step="group")
    expect(page.get_by_role("heading", level=1)).to_have_text("Putting piles together")
    world.polled()
    assert said() == ["Putting piles together"]
    world.job = _job("done", step="group", result={"group": {}})
    expect(_card(page, "Copies")).to_be_visible()
    _until(page, lambda: len(said()) == 2)
    world.polled(0)
    assert said()[1:] == ["Culler has looked through Wedding copy."]
    expect(page.get_by_role("heading", level=1)).to_be_focused()


def test_stop(page: Page) -> None:
    world = World(page, _library(), job=_job(done=40, total=2000))
    world.open()
    said = _listen(page)
    stop = page.get_by_role("button", name="Stop")
    stop.press("Enter")
    stopping = page.get_by_text("Stopping. Culler finishes what it has started first.")
    expect(stopping).to_be_visible()
    expect(stop).to_be_disabled()
    expect(stop).to_be_focused()
    world.polled()
    expect(stop).to_be_disabled()
    stop.press("Enter")
    assert world.sent == ["job/1/stop"]
    shoot(page, "analysing-stopping")
    world.libraries[0]["waiting"] = 1960
    world.job = _job("stopped", result={"group": None})
    expect(_card(page, "Libraries")).to_contain_text("1,960 files still to look at")
    _until(page, lambda: said() == ["Stopped. 1,960 files still to look at."])
    # Go on.
    page.get_by_role("button", name="Look again").press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    expect(page.get_by_role("button", name="Stop")).to_be_enabled()
    expect(page.get_by_text("You can stop and go on later.")).to_be_visible()


def test_the_news_that_it_stops_comes_before_the_answer(page: Page) -> None:
    world = World(page, _library(), job=_job(done=40, total=2000))
    held: list[Route] = []
    page.route("**/api/job/*/stop", lambda route: held.append(route))
    world.open()
    stop = page.get_by_role("button", name="Stop")
    stop.press("Enter")
    _until(page, lambda: len(held) == 1)
    world.job = _job("stopping", done=40, total=2000)
    expect(page.get_by_text("Stopping.")).to_be_visible()
    held.pop().fulfill(json=world.job)
    world.polled()
    expect(stop).to_be_disabled()


# --- What is on screen when --------------------------------------------------------------

SCREENS: Final = ["home", "bursts", "copies", "soft", "keepers", "holding"]


@pytest.mark.parametrize("screen", SCREENS)
def test_without_a_library_it_is_always_first_run(page: Page, screen: str) -> None:
    World(page).open(screen)
    expect(page.get_by_role("heading", level=1)).to_have_text("Start with a folder of photos")


def test_other_screens_are_coming_soon(page: Page) -> None:
    """Also while an update runs, which Home shows."""
    World(page, _library(), job=_job(done=1, total=4)).open("bursts")
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Bursts")
    expect(page.locator("main")).to_contain_text("Coming soon")
    shoot(page, "soon")
    page.get_by_role("link", name="Home").click()
    expect(heading).to_have_text("Looking through Wedding copy")
    page.get_by_role("link", name="Holding area").click()
    expect(heading).to_have_text("Holding area")
    page.go_back()
    expect(heading).to_have_text("Looking through Wedding copy")


def test_a_library_from_another_tab(page: Page) -> None:
    world = World(page)
    world.open()
    world.libraries = [_library(7, "2024")]
    world.job = _job(library_id=7, done=1, total=4)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # it comes to the front
    expect(page.get_by_role("heading", level=1)).to_have_text("Looking through 2024")


def test_nothing_is_drawn_twice(page: Page) -> None:
    """Coming back to a screen asks again, but the same answer changes nothing on it."""
    world = World(page, _library())
    world.open()
    page.evaluate("window.card = document.querySelector('main .card')")
    with page.expect_response("**/copies?limit=1"):
        page.evaluate("async () => (await import('/app/js/router.js')).go('home')")
    _round_trip(page)
    assert page.evaluate("window.card === document.querySelector('main .card')")
    world.libraries[0]["copy_sets"] = 3
    page.evaluate("async () => (await import('/app/js/router.js')).go('home')")
    expect(_card(page, "Copies")).to_contain_text("3")


def test_an_old_answer_never_replaces_a_newer_one(page: Page) -> None:
    world = World(page, _library())
    world.open()
    _round_trip(page)
    slow: list[Route] = []
    page.route("**/api/libraries", lambda route: slow.append(route), times=1)
    go = "async () => (await import('/app/js/router.js')).go('home')"
    page.evaluate(go)
    _until(page, lambda: len(slow) == 1)
    world.libraries[0]["copy_sets"] = 3
    page.evaluate(go)
    expect(_card(page, "Copies").locator(".big")).to_have_text("3")
    old = {k: v for k, v in _library().items() if k not in ("piles", "left", "bytes_back")}
    with page.expect_response("**/copies?limit=1"):
        slow.pop().fulfill(json={"libraries": [old]})
    _round_trip(page)
    expect(_card(page, "Copies").locator(".big")).to_have_text("3")


def test_the_libraries_cant_be_loaded(page: Page, problems: list[str]) -> None:
    world = World(page, _library())
    broken = [True]

    def libraries(route: Route) -> None:
        if broken[0]:
            route.fulfill(status=500, json={})
        else:
            route.fallback()

    page.route("**/api/libraries", libraries)
    world.open()
    expect(page.get_by_role("heading", level=1)).to_have_text("Culler can't show your libraries")
    expect(page.locator("main")).to_contain_text(errors.UNEXPECTED)
    shoot(page, "problem")
    retry = page.get_by_role("button", name="Try again")
    retry.press("Enter")
    expect(retry).to_be_enabled()
    broken[0] = False
    retry.press("Enter")
    expect(_card(page, "Copies")).to_contain_text("124")
    _only_failed_requests(problems)


# --- Names, numbers and looks ------------------------------------------------------------

HTML: Final = "<img src=x onerror=\"console.error('run')\"><b>Anna & Ben</b>"


def test_html_in_a_name_is_text(page: Page) -> None:
    world = World(page, _library(name=HTML), _library(2, HTML))
    world.open()
    expect(page.locator(".library-name").first).to_have_text(HTML)
    said = _listen(page)
    page.get_by_role("button", name="Look again").first.click()
    world.job = _job(id=1, done=1, total=4)
    expect(page.get_by_role("heading", level=1)).to_have_text(f"Looking through {HTML}")
    world.job = _job("done")
    _until(page, lambda: f"Culler has looked through {HTML}." in said())
    world.libraries = [_never(name=HTML, last_scan=1.5)]
    page.reload()
    expect(page.get_by_text(f"Culler found no photos in {HTML}.")).to_be_visible()
    expect(page.locator("main img, main b")).to_have_count(0)


@pytest.mark.parametrize(
    ("size", "text"),
    [
        (0, "0 KB"),
        (1, "1 KB"),
        (1_499, "1 KB"),
        (340_200, "340 KB"),
        (999_499, "999 KB"),
        (999_500, "1 MB"),
        (1_240_000, "1.2 MB"),
        (12_000_000, "12 MB"),
        (99_940_000, "99.9 MB"),
        (99_960_000, "100 MB"),
        (340_400_000, "340 MB"),
        (999_600_000, "1 GB"),
        (21_400_000_000, "21.4 GB"),
        (140_200_000_000, "140 GB"),
        (1_240_000_000_000, "1,240 GB"),
    ],
)
def test_sizes(page: Page, size: int, text: str) -> None:
    page.goto("/")
    script = "async (bytes) => (await import('/app/js/text.js')).size(bytes)"
    assert page.evaluate(script, size) == text


@pytest.mark.parametrize(
    ("path", "name"),
    [
        ("/Users/ana/Wedding copy", "Wedding copy"),
        ("/", "/"),
        ("/a\\b", "a\\b"),
        ("C:\\Photos\\2024", "2024"),
        ("C:\\", "C:"),
    ],
)
def test_folder_names(page: Page, path: str, name: str) -> None:
    page.goto("/")
    script = "async (path) => (await import('/app/js/text.js')).folderName(path)"
    assert page.evaluate(script, path) == name


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("name", LONG_NAMES.values(), ids=LONG_NAMES)
def test_long_names_stay_in_their_cards(page: Page, width: int, name: str) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    failed = _job("failed", error=str(LibraryUnreachable(f"/Volumes/{name}")))  # type: ignore[arg-type]
    world = World(page, _library(name=name), _library(2, name), job=failed)
    world.open()
    assert page.evaluate(STICKS_OUT) == []
    world.libraries = [_never(name=name, last_scan=1.5)]
    page.reload()
    expect(page.locator("main")).to_contain_text("No photos here")
    assert page.evaluate(STICKS_OUT) == []
    world.job = _job(done=1, total=4)
    page.reload()
    expect(page.get_by_role("button", name="Stop")).to_be_visible()
    assert page.evaluate(STICKS_OUT) == []


@pytest.mark.parametrize(
    ("width", "rows"),
    [
        (1440, [["hero", "Libraries"], ["More photos?"], ["Still climbing", "Space"]]),
        (1024, [["hero"], ["Libraries", "More photos?"], ["Still climbing", "Space"]]),
        (800, [["hero"], ["Libraries"], ["More photos?"], ["Still climbing"], ["Space"]]),
    ],
)
def test_where_the_cards_go(page: Page, width: int, rows: list[list[str]]) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    World(page, _library()).open()
    places: list[Any] = page.evaluate("""() =>
      [...document.querySelectorAll("main > :is(.hero, .card)")].map((card) => {
        const { top, right } = card.getBoundingClientRect();
        const name = card.matches(".hero") ? "hero" : card.querySelector("h2").textContent;
        return [name.replace(/ you'll.*/, ""), Math.round(top), Math.round(right)];
      })""")
    by_row: dict[int, list[str]] = {}
    for name, top, _ in places:
        by_row.setdefault(top, []).append(name)
    assert list(by_row.values()) == rows
    assert places[-1][2] == width - 22
    counts = page.locator(".hero > .card")
    tops = [(card.bounding_box() or {"y": 0})["y"] for card in counts.all()]
    assert len(set(tops)) == (1 if width == 1024 else 3)


@pytest.mark.parametrize("scheme", SCHEMES)
@pytest.mark.parametrize("which", ["first run", "busy", "stopping", "failed"])
def test_text_is_easy_to_read(page: Page, scheme: Any, which: str) -> None:
    page.emulate_media(color_scheme=scheme)
    job = {
        "first run": None,
        "busy": _job(kind="move"),
        "stopping": _job("stopping", done=1, total=4),
        "failed": _job("failed", error=jobs.UPDATE_FAILED),
    }[which]
    World(page, *([] if which == "first run" else [_library()]), job=job).open()
    low = {}
    for text, front, back in page.evaluate(PAIRS):
        dark, light = sorted((_luminance(front), _luminance(back)))
        if (ratio := (light + 0.05) / (dark + 0.05)) < 4.5:
            low[text] = ratio
    assert low == {}


def test_tab_reaches_every_button(page: Page) -> None:
    World(page, _library(), _library(2, "2024")).open()
    page.get_by_role("button", name="Dark theme").focus()
    reached = []
    for _ in range(3):
        page.keyboard.press("Tab")
        reached.append(page.evaluate("document.activeElement.id"))
        outline = [_css(page, ":focus", f"outline-{name}") for name in ("width", "offset")]
        assert outline == ["2px", "2px"]
    assert reached == ["look-1", "look-2", "add"]
