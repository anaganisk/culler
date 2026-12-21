"""Home, the analysing screen and what is on screen when, with answers made up by the test.
A real library is in test_first_run.py."""

from __future__ import annotations

import functools
import re
import time
from typing import Any, Final

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from culler.ai import models
from culler.paths import LibraryUnreachable
from culler.server import errors, jobs
from tests.browser.helpers import (
    card_titled,
    css_of,
    focus_by_keyboard,
    listen,
    only_failed_requests,
    round_trip,
    texts_of,
    until,
)
from tests.browser.shots import SCHEMES, shoot
from tests.browser.test_shell import LONG_NAMES, PAIRS, STICKS_OUT, WIDTHS, _css, _luminance
from tests.fixtures.images import encode_jpeg, scene

pytestmark = pytest.mark.browser

Json = dict[str, Any]
BUSY: Final = "Culler is busy with something else. You can go on when it's done."
NOT_KNOWN: Final = "Not known yet. Culler hasn't finished looking."
NONE: Final = "None found."
GO: Final = "Go through them"
STOPPING: Final = "Stopping. Culler finishes what it has started first."
RECOVERY_FAILED: Final = (
    "Culler couldn't finish a move that was cut short. It tries again the next time Culler "
    "starts or looks through that folder."
)


Shot = tuple[int, str]  # photo id, file name


def _shots(first: int, *names: str) -> list[Shot]:
    return [(first + n, name) for n, name in enumerate(names)]


# The picks of the first piles and sets, which Home shows (U14).
SHOTS: Final = {
    "copies": _shots(100, "IMG_0001.JPG", "IMG_0002.JPG", "IMG_0003.JPG", "IMG_0004.JPG"),
    "burst": _shots(200, "DSC_0100.JPG", "DSC_0200.JPG", "DSC_0300.JPG", "DSC_0400.JPG"),
    "lookalikes": _shots(300, "Beach.jpg", "Beach 2.jpg"),
}
# The first soft photos, for a library that has some (`soft`): Home shows four (F7).
SOFT_SHOTS: Final = _shots(400, "IMG_5001.JPG", "IMG_5002.JPG", "IMG_5003.JPG", "IMG_5004.JPG",
                           "IMG_5005.JPG")  # fmt: skip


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
        "sorted": True,
        "unopened": 0,
        "heic": 0,
        "closed_folders": 0,
        "last_scan": 1.5,
        "piles": 58,  # not from GET /api/libraries, as the next three: see `World`
        "left": 58,
        "bytes_back": 1_234_000_000,
        "shots": SHOTS,  # kind ("burst", "lookalikes", "copies") to the first piles' picks
        **changes,
    }


def _never(library_id: int = 1, name: str = "Wedding copy", **changes: object) -> Json:
    """One that was added, and that is all."""
    nothing = dict.fromkeys(
        ["photos", "bursts", "lookalikes", "copy_sets", "piles", "left", "bytes_back"], 0
    )  # and no shots
    return _library(
        library_id, name, **{**nothing, "last_scan": None, "sorted": False, "shots": {}, **changes}
    )


def _empty(library_id: int = 1, name: str = "Wedding copy", **changes: object) -> Json:
    """One that was looked through to the end, and had no photos."""
    return _never(library_id, name, **{"last_scan": 1.5, "sorted": True, **changes})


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
        "unreachable": False,
        **changes,
    }


def _ai(**changes: Json) -> Json:
    """GET /api/ai: no model yet, the add-on installed, nothing run. Each change is merged
    into its block ("model", "addon" or "device")."""
    body: Json = {
        "model": {
            "id": "dinov2-small",
            "name": "DINOv2-small",
            "size": 88_532_934,
            "source": "Hugging Face, onnx-community/dinov2-small",
            "licence": "Apache-2.0",
            "licence_note": "Meta's DINOv2-small, converted to ONNX by onnx-community",
            "state": "not_downloaded",
            "done": 0,
            "total": 88_532_934,
            "partial": 0,
            "error": None,
        },
        "addon": {"installed": True},
        "device": {"runs_on": None, "ran_at": None, "fell_back": None, "problem": None},
    }
    for block, change in changes.items():
        body[block] = {**body[block], **change}
    return body


class World:
    """What the server says, until the test changes it. With `slow`, the libraries are only
    answered when the test says so (`answer`), as a server that takes its time."""

    def __init__(
        self, page: Page, *libraries: Json, job: Json | None = None, slow: bool = False
    ) -> None:
        self.page = page
        self.libraries = list(libraries)
        self.job = job
        self.sent: list[str] = []  # every change the page asked for
        self.polls = 0
        self.slow = slow
        self.held: list[tuple[float, Route]] = []  # questions about the libraries, and when
        self.asked = 0  # how many times the libraries were asked for
        self.groups: list[str] = []  # the piles, copies and soft asked for, as path?query
        self.no_picture: set[int] = set()  # photos whose thumbnail isn't there
        self.ai = _ai()  # GET /api/ai
        self.ai_gets = 0  # how many times it was asked for
        self.ai_step = 4_000_000  # bytes a download moves on at each GET
        page.route("**/api/libraries", self._libraries)
        page.route(re.compile(r"/api/libraries/\d+/(piles|copies|soft)\?"), self._library)
        page.route(re.compile(r"/api/photos/\d+/thumb$"), self._thumb)
        page.route("**/api/job", self._job)
        page.route("**/api/libraries/*/update", self._update)
        page.route("**/api/job/*/stop", self._stop)
        page.route("**/api/ai", self._ai)
        page.route("**/api/ai/download", self._download)
        page.route("**/api/ai/download/stop", self._stop_download)
        page.route("**/api/ai/model", self._remove)

    def open(self, screen: str = "home") -> None:
        self.page.goto(f"/#/{screen}")
        expect(self.page.locator("main h1")).to_have_count(1)

    def _libraries(self, route: Route) -> None:
        self.asked += 1
        if self.slow:
            self.held.append((time.monotonic(), route))
        else:
            self._answer(route)

    def lagging(self, seconds: float, lag: float = 0.8) -> None:
        """For so many seconds, the job moves on at every poll, and each question about the
        libraries is answered `lag` seconds after it came: later than the next poll."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            self.page.wait_for_timeout(100)
            if self.job is not None:
                self.job = {**self.job, "done": self.job["done"] + 1}
            while self.held and time.monotonic() - self.held[0][0] > lag:
                self._answer(self.held.pop(0)[1])

    def _answer(self, route: Route) -> None:
        extra = ("piles", "left", "bytes_back", "copies_left", "soft", "soft_left", "shots")
        rows = [{k: v for k, v in row.items() if k not in extra} for row in self.libraries]
        route.fulfill(json={"libraries": rows})

    def _library(self, route: Route) -> None:
        """All piles are bursts here, so that a test needs to give only `piles` and `left`."""
        path, _, query = route.request.url.partition("?")
        self.groups.append(f"{path.partition('/api/')[2]}?{query}")
        *_, library_id, what = path.split("/")
        asked = dict(part.split("=") for part in query.split("&"))
        [row] = [row for row in self.libraries if row["id"] == int(library_id)]
        kind = asked.get("kind", what if what == "soft" else "copies")
        shots = row["shots"].get(kind, [])[: int(asked["limit"])]
        if what == "soft":
            total = row.get("soft", 0)
            left = row.get("soft_left", total)
            soft = [_photo(photo, name) for photo, name in shots]
            route.fulfill(json={"soft": soft, "next": None, "total": total, "left": left})
            return
        if what == "piles":
            piles = [
                {
                    "id": n + 1,
                    "kind": kind,
                    "pick_photo_id": pick,
                    "left": True,
                    "photos": [_photo(pick + 1000, "other.jpg"), _photo(pick, name)],
                }
                for n, (pick, name) in enumerate(shots)
            ]
            burst = kind == "burst"
            total, left = (row["piles"], row["left"]) if burst else (0, 0)
            answer = {"piles": piles, "next": None, "total": total, "left": left}
        else:
            sets = [
                {
                    "id": n + 1,
                    "keeper_photo_id": keeper,
                    "place": n + 1,
                    "left": True,
                    "why": "is our pick. The copies are all the same.",
                    "photos": [_copy(keeper, name), _copy(keeper + 1000, name)],
                }
                for n, (keeper, name) in enumerate(shots)
            ]
            total, back = row["copy_sets"], row["bytes_back"]
            answer = {
                "sets": sets,
                "next": None,
                "total": total,
                "left": row.get("copies_left", total),
                "bytes_back": back,
            }
        route.fulfill(json=answer)

    def _thumb(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        if photo in self.no_picture:
            nothing = {"error": {"code": "no_picture", "message": "There is no picture."}}
            route.fulfill(status=404, json=nothing)
        else:
            route.fulfill(body=_picture(photo), content_type="image/jpeg")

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

    def _ai(self, route: Route) -> None:
        """GET /api/ai. While the model downloads, each answer has `ai_step` more of it."""
        self.ai_gets += 1
        model = self.ai["model"]
        if model["state"] == "downloading":
            done = min(model["done"] + self.ai_step, model["total"])
            self.ai = {**self.ai, "model": {**model, "done": done}}
        route.fulfill(json=self.ai)

    def _download(self, route: Route) -> None:
        """POST /api/ai/download as ai.download answers it, from where the partial file is."""
        self.sent.append(f"ai/download {route.request.post_data}")
        model = self.ai["model"]
        if model["state"] == "downloading":
            busy = "Culler is already downloading the model. Wait for it to finish."
            route.fulfill(status=409, json={"error": {"code": "busy", "message": busy}})
            return
        downloading = {"state": "downloading", "done": model["partial"], "error": None}
        self.ai = {**self.ai, "model": {**model, **downloading}}
        route.fulfill(status=202, json=self.ai)

    def _stop_download(self, route: Route) -> None:
        """POST /api/ai/download/stop: the download ends at once, with the server's words."""
        self.sent.append("ai/download/stop")
        model = self.ai["model"]
        if model["state"] != "downloading":
            nothing = {"error": {"code": "cant_stop", "message": "Nothing is downloading."}}
            route.fulfill(status=409, json=nothing)
            return
        error = models.STOPPED_MESSAGE.format(done=model["done"] / 1e6)
        stopped = {"state": "not_downloaded", "partial": model["done"], "error": error}
        self.ai = {**self.ai, "model": {**model, **stopped}}
        route.fulfill(json=self.ai)

    def _remove(self, route: Route) -> None:
        """DELETE /api/ai/model: the model is gone and 412 MB are free; or the server's 409."""
        self.sent.append(f"ai/remove {route.request.method}")
        if self.ai["model"]["state"] == "downloading":
            why = "The model is downloading. Stop it first, then remove it."
            route.fulfill(status=409, json={"error": {"code": "busy", "message": why}})
            return
        self.ai = _ai()
        route.fulfill(json={"freed": 412_000_000})

    def polled(self, times: int = 2) -> None:
        """So many more answers about the job have been given."""
        before = self.polls
        until(self.page, lambda: self.polls >= before + times)
        round_trip(self.page)


def _photo(photo_id: int, name: str) -> Json:
    """A photo as the piles have it, with what Home uses of it."""
    return {"id": photo_id, "name": name, "has_thumb": True}


def _copy(photo_id: int, name: str) -> Json:
    """A copy as GET /copies has it, every key (test_copies_screen_real.py checks them)."""
    return {
        "id": photo_id,
        "name": name,
        "folder": "2024",
        "mark": "none",
        "rating": 0,
        "taken_at": None,
        "camera": None,
        "width": 300,
        "height": 200,
        "has_raw": False,
        "has_thumb": True,
        "pile_id": None,
        "copy_set_id": None,
        "error": None,
        "bytes": 1_000_000,
    }


@functools.cache
def _picture(seed: int) -> bytes:
    return encode_jpeg(scene(seed, 300, 200))


# The shared ones, by the names the other test files import from here.
_card = card_titled
_texts = texts_of
_listen = listen


# --- Home --------------------------------------------------------------------------------


def test_home_when_nothing_is_decided_yet(page: Page) -> None:
    World(page, _library()).open()
    assert _texts(_card(page, "Copies")) == [
        "Copies",
        "124",
        "photos you have more than once",
        GO,
    ]
    assert _texts(_card(page, "Bursts")) == [
        "Bursts",
        "48",
        "times you took several shots in a row",
        GO,
    ]
    assert _texts(_card(page, "Lookalikes")) == [
        "Lookalikes",
        "10",
        "piles of photos that look nearly the same",
        GO,
    ]
    # Copies on their own screen, bursts and lookalikes on the Bursts screen.
    expect(page.locator("main a")).to_have_text([GO, GO, GO])
    hrefs = [link.get_attribute("href") for link in page.locator("main a").all()]
    assert hrefs == ["#/copies", "#/bursts", "#/bursts"]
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


SOFT: Final = "photos that look soft"


@pytest.mark.parametrize(
    ("libraries", "texts", "shot"),
    [
        ([_library(soft=310, shots={**SHOTS, "soft": SOFT_SHOTS})],
         ["Soft", "310", SOFT, GO], "home-soft"),
        ([_library(soft=1, shots={**SHOTS, "soft": SOFT_SHOTS[:1]})],
         ["Soft", "1", "photo that looks soft", GO], "home-soft-one"),
        ([_library()], ["Soft", "0", SOFT, NONE], "home-soft-none"),
        ([_library(soft=310), _library(2, "2024", sorted=False, soft=9)],
         ["Soft", "310", f"{SOFT}, so far", GO], None),
        ([_library(sorted=False, soft=310), _library(2, "2024", sorted=False, soft=9)],
         ["Soft", NOT_KNOWN], None),
    ],
)  # fmt: skip
def test_the_soft_card(page: Page, libraries: list[Json], texts: list[str], shot: str) -> None:
    """F5: every soft photo of the sorted libraries, decided or not, as the other cards count
    (U12). It leads to the Soft screen when there is one."""
    World(page, *libraries).open()
    card = _card(page, "Soft")
    assert _texts(card) == texts
    links = card.get_by_role("link", name=GO)
    if GO in texts:
        expect(links).to_have_attribute("href", "#/soft")
        expect(links).to_have_attribute("id", "go-soft")
    else:
        expect(links).to_have_count(0)
    if NOT_KNOWN in texts:
        expect(card.locator(".big")).to_have_count(0)
    if shot:
        _all_shown(card, page)
        shoot(page, shot)


def test_the_soft_link_by_keyboard(page: Page) -> None:
    """The Soft card's link has the focus ring. Where it goes: test_soft.py
    (`test_home_links_to_soft`), whose fake answers the Soft screen too."""
    World(page, _library(soft=310, shots={**SHOTS, "soft": SOFT_SHOTS})).open()
    link = _card(page, "Soft").get_by_role("link", name=GO)
    focus_by_keyboard(page, link)
    assert [_css(page, ":focus", f"outline-{name}") for name in ("width", "offset")] == [
        "2px",
        "2px",
    ]
    _all_shown(_card(page, "Soft"), page)
    shoot(page, "home-soft-focus")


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
    World(page, _empty(photos=1240)).open()
    for title in ("Copies", "Bursts", "Lookalikes", "Soft"):
        assert _texts(_card(page, title))[1] == "0"
        assert _texts(_card(page, title))[-1] == NONE  # muted, not a link
        expect(_card(page, title).locator(".note")).to_have_text(NONE)
        expect(_card(page, title).get_by_role("link")).to_have_count(0)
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
        assert _texts(_card(page, title)) == [title, NOT_KNOWN]
    assert _texts(_card(page, "Space you'll get back"))[1:] == [NOT_KNOWN]
    assert _texts(_card(page, "No piles yet"))[1:] == [
        "Culler puts them together once it has looked at every file."
    ]
    assert _texts(_card(page, "Libraries"))[1:] == [
        "Wedding copy",
        "1,240 photos",
        "960 files still to look at",
        "Go on",
    ]
    shoot(page, "home-stopped")


def test_what_is_known_so_far(page: Page) -> None:
    """The update of a second library was stopped: only what is final is counted (U12)."""
    other = _library(2, "2024", sorted=False, waiting=1, copy_sets=7, bursts=0, bytes_back=9)
    World(page, _library(), other).open()
    assert _texts(_card(page, "Copies"))[1:3] == ["124", "photos you have more than once, so far"]
    assert _texts(_card(page, "Bursts"))[1:3] == [
        "48",
        "times you took several shots in a row, so far",
    ]
    assert _texts(_card(page, "Space you'll get back"))[1:] == [
        "1.2 GB",
        "from extra copies, so far. Nothing is deleted until you say so.",
    ]
    assert _texts(_card(page, "Libraries"))[4:] == [
        "2024",
        "1,240 photos",
        "1 file still to look at",
        "Go on",
    ]
    shoot(page, "home-so-far")


def test_no_library_is_sorted_yet(page: Page) -> None:
    """Whatever an earlier update found, nothing is final while the copies aren't known."""
    World(page, _library(sorted=False), _library(2, "2024", sorted=False)).open()
    for title in ("Copies", "Bursts", "Lookalikes"):
        assert _texts(_card(page, title)) == [title, NOT_KNOWN]
    assert _texts(_card(page, "Space you'll get back"))[1:] == [NOT_KNOWN]
    assert _texts(_card(page, "No piles yet"))[0] == "No piles yet"
    assert _texts(_card(page, "Libraries"))[1:] == [
        "Wedding copy", "1,240 photos", "Not finished yet", "Go on",
        "2024", "1,240 photos", "Not finished yet", "Go on",
    ]  # fmt: skip
    shoot(page, "home-not-known")


@pytest.mark.parametrize(
    ("job", "sorted_", "known"),
    [
        # The library is what counts, whatever the last job says.
        (_job("stopped", step="compare", result={"group": None}), False, False),
        (_job("failed", step="analyse", error="Oh.", unreachable=True), False, False),
        (_job("done", step="group", result={"group": {"bursts": 0}}), False, False),
        (_job("stopped", step="analyse", result={"group": None}), True, True),
        (_job("failed", step="group", error=jobs.UPDATE_FAILED), True, True),
        (None, True, True),
    ],
)
def test_every_file_was_looked_at_but_no_piles_made(
    page: Page, job: Json | None, sorted_: bool, known: bool
) -> None:
    World(page, _never(photos=5, last_scan=1.5, sorted=sorted_), job=job).open()
    assert _texts(_card(page, "Copies"))[1] == ("0" if known else NOT_KNOWN)
    expect(page.get_by_text("Not finished yet")).to_have_count(0 if known else 1)
    expect(page.get_by_text("No photos here")).to_have_count(0)
    expect(page.get_by_role("button", name="Go on")).to_have_count(0 if known else 1)


def test_what_culler_couldnt_open(page: Page) -> None:
    """A line each, only when there is any (U13). The numbers are still there."""
    World(
        page,
        _library(unopened=6, closed_folders=1, heic=6),
        _library(2, "2024", unopened=1, closed_folders=3, heic=1),
        _library(3, "Phone", heic=0, unopened=0, closed_folders=0),
    ).open()
    rows = _card(page, "Libraries").get_by_role("listitem")
    assert [_texts(row)[1:-1] for row in rows.all()] == [
        [
            "1,240 photos",
            "6 photos Culler can't open",
            "1 folder Culler isn't allowed to open",
            "6 iPhone photos (HEIC) need an add-on Culler doesn't have yet",
        ],
        [
            "1,240 photos",
            "1 photo Culler can't open",
            "3 folders Culler isn't allowed to open",
            "1 iPhone photo (HEIC) needs an add-on Culler doesn't have yet",
        ],
        ["1,240 photos"],
    ]
    assert _texts(_card(page, "Copies"))[1] == "372"
    shoot(page, "home-unopened")


def test_no_photos_where_culler_could_look(page: Page) -> None:
    """Not "No photos here" while a folder stayed closed."""
    World(page, _empty(closed_folders=1)).open()
    expect(page.get_by_text("No photos here")).to_have_count(0)
    assert _texts(_card(page, "Libraries"))[1:] == [
        "Wedding copy",
        "No photos found",
        "1 folder Culler isn't allowed to open",
        "Look again",
    ]
    assert _texts(_card(page, "Copies"))[1] == "0"


def test_after_a_failed_update(page: Page) -> None:
    """The server's own words stay, also after a reload, and so does the library. Until the
    next update of that library."""
    world = World(page, _library(), _library(2, "2024"))
    world.open()
    said = _listen(page)
    page.locator("#look-1").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    world.job = _job("failed", id=1, step="group", error=jobs.UPDATE_FAILED)
    row = _card(page, "Libraries").get_by_role("listitem").first
    expect(row).to_contain_text(jobs.UPDATE_FAILED)
    assert _texts(row) == ["Wedding copy", "1,240 photos", jobs.UPDATE_FAILED, "Look again"]
    until(page, lambda: jobs.UPDATE_FAILED in said())
    round_trip(page)
    assert said().count(jobs.UPDATE_FAILED) == 1
    expect(_card(page, "Libraries").get_by_text(jobs.UPDATE_FAILED)).to_have_count(1)
    shoot(page, "home-failed")
    page.reload()
    expect(row).to_contain_text(jobs.UPDATE_FAILED)
    assert page.get_by_role("status").inner_text() == ""  # old news
    # The next update of that library takes it away. (Culler only knows of the last job, so
    # another library's update does too: a known limit.)
    world.job = _job("done", id=2, step="group")
    page.reload()
    expect(_card(page, "Libraries")).to_be_visible()
    expect(_card(page, "Libraries").get_by_text(jobs.UPDATE_FAILED)).to_have_count(0)


def test_a_drive_that_went_away_during_an_update(page: Page) -> None:
    """Whether the drive is there now decides; the failure is only said (point 3)."""
    message = str(LibraryUnreachable("/Volumes/Backup/Wedding copy"))  # type: ignore[arg-type]
    world = World(page, _library())
    world.open()
    said = _listen(page)
    page.locator("#look-1").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    world.libraries[0].update(reachable=False, sorted=False)
    world.job = _job("failed", step="analyse", error=message, unreachable=True)
    row = _card(page, "Libraries").get_by_role("listitem").first
    expect(row).to_contain_text("Can't reach its drive")
    assert _texts(row) == [
        "Wedding copy", "1,240 photos", "Not finished yet", "Can't reach its drive", "Go on",
    ]  # fmt: skip
    until(page, lambda: message in said())
    assert _texts(_card(page, "Copies"))[1] == NOT_KNOWN  # stopped before the copies were known
    shoot(page, "home-drive-away")
    world.libraries[0]["reachable"] = True  # plugged in again
    page.reload()
    assert _texts(row) == ["Wedding copy", "1,240 photos", "Not finished yet", "Go on"]
    expect(page.get_by_text(message)).to_have_count(0)


def test_a_library_that_was_never_looked_at(page: Page) -> None:
    world = World(page, _never())
    world.open()
    assert _texts(_card(page, "Libraries"))[1:] == ["Wedding copy", "Not looked at yet", "Look now"]
    assert _texts(_card(page, "Copies"))[1] == NOT_KNOWN
    expect(page.get_by_text("No photos")).to_have_count(0)
    page.get_by_role("button", name="Look now").click()
    until(page, lambda: world.sent == ["libraries/1/update"])


def test_no_photos_at_all(page: Page) -> None:
    World(page, _empty()).open()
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
    World(page, _empty()).open()
    box = _card(page, "Libraries").bounding_box()
    assert box is not None
    assert box["x"] + box["width"] == pytest.approx(width - 22, abs=1)


def test_photos_in_the_holding_area_are_still_photos(page: Page) -> None:
    World(page, _empty(held=12)).open()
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
    only_failed_requests(problems)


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
    round_trip(page)
    assert world.sent == []
    expect(page.get_by_role("dialog")).to_have_count(0)
    world.job = _job("done", kind="move")
    expect(look).to_be_enabled()
    expect(add).to_be_enabled()
    expect(page.get_by_text(BUSY)).to_have_count(0)


# --- Photos on Home (U14) -----------------------------------------------------------------


def _pictures(card: Locator) -> list[Json]:
    return list(
        card.locator("img").evaluate_all("""(images) => images.map((img) => ({
          alt: img.alt, src: new URL(img.src).pathname, loading: img.loading,
          shown: img.complete && img.naturalWidth > 0,
        }))""")
    )


def _all_shown(card: Locator, page: Page) -> None:
    until(page, lambda: all(p["shown"] for p in _pictures(card)))


def test_photos_on_home(page: Page) -> None:
    """One from each of the first piles or sets: our pick, or the copy Culler keeps. The first
    soft photos themselves."""
    world = World(page, _library(soft=310, shots={**SHOTS, "soft": SOFT_SHOTS}))
    world.open()
    copies = _card(page, "Copies")
    _all_shown(copies, page)
    assert _pictures(copies) == [
        {"alt": name, "src": f"/api/photos/{photo}/thumb", "loading": "lazy", "shown": True}
        for photo, name in SHOTS["copies"]
    ]
    assert [p["alt"] for p in _pictures(_card(page, "Bursts"))] == [
        name for _, name in SHOTS["burst"]
    ]
    assert [p["alt"] for p in _pictures(_card(page, "Lookalikes"))] == ["Beach.jpg", "Beach 2.jpg"]
    soft = _card(page, "Soft")
    _all_shown(soft, page)
    assert _pictures(soft) == [
        {"alt": name, "src": f"/api/photos/{photo}/thumb", "loading": "lazy", "shown": True}
        for photo, name in SOFT_SHOTS[:4]
    ]
    assert _texts(copies) == ["Copies", "124", "photos you have more than once", GO]
    expect(page.locator("main a img")).to_have_count(0)  # not links yet
    expect(page.locator("main img").first).not_to_have_attribute("style", re.compile("."))
    # A small limit, from the endpoints there are.
    assert sorted(set(world.groups)) == [
        "libraries/1/copies?limit=4",
        "libraries/1/piles?kind=burst&limit=4",
        "libraries/1/piles?kind=lookalikes&limit=4",
        "libraries/1/soft?limit=4",
    ]
    shoot(page, "home-photos")


# Four photos on every card, and the longest lines (", so far").
FULL: Final = {**SHOTS, "lookalikes": _shots(300, *"abcd"), "soft": SOFT_SHOTS}


@pytest.mark.parametrize("width", [1440, 1024, 800])
def test_where_the_photos_go(page: Page, width: int) -> None:
    """F6: the four cards two by two from 900 px, one column below; the photos under the text.
    3:2, radius 9, on the mat, with nothing over them. Home doesn't scroll at 1440 x 900."""
    page.set_viewport_size({"width": width, "height": 900})
    other = _library(2, "2024", sorted=False, waiting=1)
    World(page, _library(soft=310, shots=FULL), other).open()
    cards = [_card(page, title) for title in ("Copies", "Bursts", "Lookalikes", "Soft")]
    places = [card.bounding_box() for card in cards]
    assert all(places)
    xs = sorted({round(box["x"]) for box in places if box})
    ys = sorted({round(box["y"]) for box in places if box})
    assert (len(xs), len(ys)) == ((1, 4) if width == 800 else (2, 2))
    for card in cards:
        _all_shown(card, page)
        line = card.get_by_text(GO).bounding_box()
        shots = card.locator("img")
        boxes = [shots.nth(n).bounding_box() for n in range(4)]
        assert line and all(boxes)
        first = boxes[0]
        assert first is not None
        assert first["y"] > line["y"] + line["height"]  # under the text
        assert {round(b["y"]) for b in boxes if b} == {round(first["y"])}  # one row
        for box in boxes:
            assert box is not None
            assert box["width"] / box["height"] == pytest.approx(1.5, abs=0.03)
    shots = cards[0].locator("img")
    frame = shots.first.locator("xpath=..")
    assert _css_of(frame, "border-radius") == "9px"
    mat = page.evaluate("getComputedStyle(document.body).getPropertyValue('--photo-mat')")
    assert _css_of(frame, "background-color") == _rgb(mat)
    assert _css_of(shots.first, "opacity") == "1"
    assert page.evaluate(STICKS_OUT) == []
    if width == 1440:
        assert page.evaluate("document.documentElement.scrollHeight <= innerHeight")
        shoot(page, "home-four-photos")


_css_of = css_of


def _rgb(hex_colour: str) -> str:
    value = hex_colour.strip().lstrip("#")
    red, green, blue = (int(value[i : i + 2], 16) for i in (0, 2, 4))
    return f"rgb({red}, {green}, {blue})"


def test_a_missing_photo_leaves_no_gap(page: Page, problems: list[str]) -> None:
    """Not there in the cache, or never made: no broken picture, and the others close up."""
    world = World(page, _library())
    world.no_picture = {101}
    world.libraries[0]["shots"] = {
        **SHOTS,
        "burst": [(200, "DSC_0100.JPG")],
    }
    page.route(
        re.compile(r"/api/libraries/1/piles\?kind=burst"),
        lambda route: route.fulfill(
            json={
                "piles": [
                    {"id": 1, "kind": "burst", "pick_photo_id": 200, "left": True,
                     "photos": [{**_photo(200, "DSC_0100.JPG"), "has_thumb": False}]},
                ],
                "next": None, "total": 58, "left": 58,
            }
        ),
    )  # fmt: skip
    world.open()
    copies = _card(page, "Copies")
    until(page, lambda: len(_pictures(copies)) == 3)
    _all_shown(copies, page)
    assert [p["alt"] for p in _pictures(copies)] == ["IMG_0001.JPG", "IMG_0003.JPG", "IMG_0004.JPG"]
    expect(_card(page, "Bursts").locator("img")).to_have_count(0)
    expect(_card(page, "Bursts").locator(".shots")).to_have_count(0)  # no empty row either
    only_failed_requests(problems)


def test_only_photos_of_what_is_final(page: Page) -> None:
    """From the sorted libraries in order, four at most in all (U12)."""
    one = _library(shots={"copies": _shots(100, "a.jpg", "b.jpg")})
    other = _library(2, "2024", sorted=False, shots={"copies": _shots(200, "c.jpg")})
    third = _library(3, "Trips", shots={"copies": _shots(300, "d.jpg", "e.jpg", "f.jpg")})
    world = World(page, one, other, third)
    world.open()
    copies = _card(page, "Copies")
    _all_shown(copies, page)
    assert [p["alt"] for p in _pictures(copies)] == ["a.jpg", "b.jpg", "d.jpg", "e.jpg"]
    assert not any("libraries/2/" in asked for asked in world.groups)  # nothing to show
    world.libraries = [{**one, "sorted": False}, other]
    page.reload()
    expect(copies).to_contain_text(NOT_KNOWN)
    expect(page.locator("main img")).to_have_count(0)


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
        (_job(step="compare"), "Comparing copies", "Getting ready", 0),
        (_job(step="compare", done=0, total=1), "Comparing copies",
         "0 of 1 file that may be a copy", 0),
        (_job(step="compare", done=3, total=12), "Comparing copies",
         "3 of 12 files that may be copies", 0.25),
        (_job(step="embed"), "Looking for lookalikes", "Getting ready", 0),
        (_job(step="embed", done=0, total=1), "Looking for lookalikes", "0 of 1 photo", 0),
        (_job(step="embed", done=1204, total=5310), "Looking for lookalikes",
         "1,204 of 5,310 photos", 1204 / 5310),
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
    assert texts_of(_card(page, "Nothing is deleted until you say so")) == [
        "Nothing is deleted until you say so",
        "What you set aside goes to the Holding area first.",
    ]
    assert 2 <= _card(page, "What happens next").get_by_role("listitem").count() <= 3
    if heading == "Comparing copies" and share:
        shoot(page, "analysing-compare")
    if heading == "Looking for lookalikes" and share:
        focus_by_keyboard(page, stop)
        shoot(page, "analysing-embed")


@pytest.mark.parametrize("size", [(1440, 900), (1024, 768)])
def test_the_reassurance_fits(page: Page, size: tuple[int, int]) -> None:
    page.set_viewport_size({"width": size[0], "height": size[1]})
    World(page, _library(), job=_job(done=1000, total=2000)).open()
    expect(page.get_by_text("What you set aside goes to the Holding area first.")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollHeight <= innerHeight")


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
    until(page, lambda: len(said()) == 2)
    world.polled(0)
    assert said()[1:] == ["Culler has looked through Wedding copy."]
    expect(page.get_by_role("heading", level=1)).to_be_focused()


def test_stop(page: Page) -> None:
    world = World(page, _library(), job=_job(done=40, total=2000))
    world.open()
    said = _listen(page)
    stop = page.get_by_role("button", name="Stop")
    stop.press("Enter")
    stopping = page.locator("main").get_by_text(STOPPING)
    expect(stopping).to_be_visible()
    until(page, lambda: said() == [STOPPING])  # pressing it is heard
    expect(stop).to_be_disabled()
    expect(stop).to_be_focused()
    world.polled()
    expect(stop).to_be_disabled()
    stop.press("Enter")
    assert world.sent == ["job/1/stop"]
    shoot(page, "analysing-stopping")
    world.libraries[0].update(waiting=1960, sorted=False)
    world.job = _job("stopped", result={"group": None})
    expect(_card(page, "Libraries")).to_contain_text("1,960 files still to look at")
    until(page, lambda: said() == [STOPPING, "Stopped. 1,960 files still to look at."])
    expect(page.get_by_role("button", name="Look again")).to_have_count(0)
    page.get_by_role("button", name="Go on").press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Finding your photos")
    expect(page.get_by_role("button", name="Stop")).to_be_enabled()
    expect(page.get_by_text("You can stop and go on later.")).to_be_visible()


def test_the_news_that_it_stops_comes_before_the_answer(page: Page) -> None:
    world = World(page, _library(), job=_job(done=40, total=2000))
    held: list[Route] = []
    page.route("**/api/job/*/stop", lambda route: held.append(route))
    world.open()
    said = _listen(page)
    stop = page.get_by_role("button", name="Stop")
    stop.press("Enter")
    until(page, lambda: len(held) == 1)
    world.job = _job("stopping", done=40, total=2000)
    expect(page.locator("main").get_by_text("Stopping.")).to_be_visible()
    held.pop().fulfill(json=world.job)
    world.polled()
    expect(stop).to_be_disabled()
    assert said() == [STOPPING]  # once


# --- What is on screen when --------------------------------------------------------------

SCREENS: Final = ["home", "bursts", "copies", "soft", "keepers", "holding"]


@pytest.mark.parametrize("screen", SCREENS)
def test_without_a_library_it_is_always_first_run(page: Page, screen: str) -> None:
    World(page).open(screen)
    expect(page.get_by_role("heading", level=1)).to_have_text("Start with a folder of photos")


def test_a_library_from_another_tab(page: Page) -> None:
    world = World(page)
    world.open()
    world.libraries = [_library(7, "2024")]
    world.job = _job(library_id=7, done=1, total=4)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # it comes to the front
    expect(page.get_by_role("heading", level=1)).to_have_text("Looking through 2024")


def test_a_reload_while_the_libraries_come_slowly(page: Page) -> None:
    """Each answer comes after the next poll. A load under way is never thrown away for that,
    or none would ever end (point 5)."""
    world = World(page, _library(), job=_job(done=1, total=2000), slow=True)
    page.goto("/#/home")
    world.lagging(3)
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Looking through Wedding copy", timeout=100)
    assert world.asked <= 2
    world.job = _job("done", step="group", result={"group": {}})
    world.lagging(2)
    expect(_card(page, "Copies")).to_be_visible(timeout=100)


def test_first_run_while_the_first_update_starts(page: Page) -> None:
    """Started in another tab, with slow answers and moving numbers: First run doesn't stay."""
    world = World(page)
    world.open()
    expect(page.get_by_role("heading", level=1)).to_have_text("Start with a folder of photos")
    world.slow = True
    world.libraries = [_never()]
    world.job = _job(done=1, total=2000)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # it comes to the front
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Looking through your photos")  # before the name is there
    world.lagging(3)
    expect(heading).to_have_text("Looking through Wedding copy", timeout=100)


def test_a_job_for_a_library_that_isnt_in_the_list(page: Page) -> None:
    """Contradictory answers: the page asks again now and then, and shows what it can."""
    world = World(page, _library(), job=_job(library_id=7, done=1, total=4))
    world.open()
    expect(page.get_by_role("heading", level=1)).to_have_text("Looking through your photos")
    asked, polls = world.asked, world.polls
    until(page, lambda: world.asked >= asked + 2)  # not never: again and again
    assert world.asked - asked <= world.polls - polls + 2  # no faster than the job is asked
    world.libraries.append(_library(7, "2024"))
    expect(page.get_by_role("heading", level=1)).to_have_text("Looking through 2024")


def test_a_move_that_couldnt_be_finished_as_culler_started(page: Page) -> None:
    """Shown and said in words that need no Holding area screen, also if it was over before
    the page was there (point 8)."""
    failed = _job(
        "failed", kind="recover", library_id=None, step=None, stoppable=False,
        error=jobs.REMOVAL_FAILED,
    )  # fmt: skip
    World(page, _library(), job=failed).open()
    libraries = _card(page, "Libraries")
    expect(libraries).to_contain_text(RECOVERY_FAILED)
    expect(page.get_by_role("status")).to_have_text(RECOVERY_FAILED)
    expect(page.locator("main")).not_to_contain_text("Holding area")
    assert _texts(libraries)[:2] == ["Libraries", RECOVERY_FAILED]
    shoot(page, "home-recovery-failed")


def test_home_links_the_move_cut_short(page: Page) -> None:
    """Question 11: while Culler finishes a move that was cut short, the Holding area in what
    happens next is a link to it. Nothing else on Home is."""
    running = _job(kind="recover", library_id=None, step=None, stoppable=False)
    World(page, _library(), job=running).open()
    card = _card(page, "What happens next")
    expect(card.locator("li").first).to_have_text(
        "The photos of that move go to the Holding area, or back to where they were."
    )
    link = card.get_by_role("link", name="Holding area", exact=True)
    expect(link).to_have_attribute("href", "#/holding")
    expect(page.locator("main a")).to_have_count(1)
    link.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(link).to_be_focused()
    page.wait_for_timeout(600)  # the job is asked again: the link keeps the focus
    expect(link).to_be_focused()
    shoot(page, "home-move-cut-short")


def test_a_move_that_couldnt_be_finished_while_the_page_is_there(page: Page) -> None:
    running = _job(kind="recover", library_id=None, step=None, stoppable=False)
    world = World(page, _library(), job=running)
    world.open()
    expect(page.get_by_role("heading", level=1)).to_have_text("Finishing an earlier move")
    said = _listen(page)
    world.job = {**running, "state": "failed", "error": jobs.REMOVAL_FAILED}
    expect(_card(page, "Libraries")).to_contain_text(RECOVERY_FAILED)
    until(page, lambda: said() == [RECOVERY_FAILED])


def test_nothing_is_drawn_twice(page: Page) -> None:
    """Coming back to a screen asks again, but the same answer changes nothing on it."""
    world = World(page, _library())
    world.open()
    page.evaluate("window.card = document.querySelector('main .card')")
    with page.expect_response("**/copies?limit=4"):
        page.evaluate("async () => (await import('/app/js/router.js')).go('home')")
    round_trip(page)
    assert page.evaluate("window.card === document.querySelector('main .card')")
    world.libraries[0]["copy_sets"] = 3
    page.evaluate("async () => (await import('/app/js/router.js')).go('home')")
    expect(_card(page, "Copies")).to_contain_text("3")


def test_an_old_answer_never_replaces_a_newer_one(page: Page) -> None:
    world = World(page, _library())
    world.open()
    round_trip(page)
    slow: list[Route] = []
    page.route("**/api/libraries", lambda route: slow.append(route), times=1)
    go = "async () => (await import('/app/js/router.js')).go('home')"
    page.evaluate(go)
    until(page, lambda: len(slow) == 1)
    world.libraries[0]["copy_sets"] = 3
    page.evaluate(go)
    expect(_card(page, "Copies").locator(".big")).to_have_text("3")
    old = {k: v for k, v in _library().items() if k not in ("piles", "left", "bytes_back")}
    with page.expect_response("**/copies?limit=4"):
        slow.pop().fulfill(json={"libraries": [old]})
    round_trip(page)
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
    only_failed_requests(problems)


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
    until(page, lambda: f"Culler has looked through {HTML}." in said())
    world.libraries = [_empty(name=HTML)]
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
    world.libraries = [_empty(name=name)]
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
        (
            1440,
            [
                ["hero", "Libraries"],
                ["More photos?"],
                ["Still climbing", "Space", "Finding lookalikes"],
            ],
        ),
        (
            1024,
            [
                ["hero"],
                ["Libraries", "More photos?"],
                ["Still climbing", "Space"],
                ["Finding lookalikes"],
            ],
        ),
        (
            800,
            [
                ["hero"],
                ["Libraries"],
                ["More photos?"],
                ["Still climbing"],
                ["Space"],
                ["Finding lookalikes"],
            ],
        ),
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
    assert len(set(tops)) == (4 if width == 800 else 2)
    # Top-aligned: the titles of a row line up, photos or not (Soft has none here).
    titles = [(card.locator("h2").bounding_box() or {"y": 0})["y"] for card in counts.all()]
    assert len({round(y) for y in titles}) == len(set(tops))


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
    for _ in range(6):
        page.keyboard.press("Tab")
        reached.append(page.evaluate("document.activeElement.id"))
        outline = [_css(page, ":focus", f"outline-{name}") for name in ("width", "offset")]
        assert outline == ["2px", "2px"]
    assert reached == ["go-copies", "go-bursts", "go-lookalikes", "look-1", "look-2", "add"]
    page.locator("#look-1").focus()
    shoot(page, "home-focus")


def test_home_shown_again_during_a_press(page: Page) -> None:
    """go("home") with Home open sends a hashchange with the same address (router.js). New
    libraries drawn while the mouse is down wait for the press; showing Home again meanwhile
    doesn't drop them, and they come in once it is over."""
    world = World(page, _library())
    world.open()
    expect(page.locator("main")).to_contain_text("Wedding copy")
    world.libraries = [_library(name="Holiday")]
    box = page.locator("main h1").first.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    asked = world.asked
    go_home = "async () => (await import('/app/js/router.js')).go('home')"
    page.evaluate(go_home)  # the libraries again: Home's new drawing waits
    until(page, lambda: world.asked > asked)
    round_trip(page)
    expect(page.locator("main")).to_contain_text("Wedding copy")
    page.evaluate(go_home)  # Home again, the same address
    round_trip(page)
    page.mouse.up()
    expect(page.locator("main")).to_contain_text("Holiday")
