"""The Every photo screen (C6, C8, C9, C11, C12; sketches H, I, J): a page of 120 photos at a
time, the selected photo, filters, and marks, with a made-up server. A real library is in
test_every_photo_real.py."""

from __future__ import annotations

import copy
import re
from datetime import datetime, timedelta
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from tests.browser.helpers import a_library, only_failed_requests, round_trip, until
from tests.browser.shots import shoot
from tests.browser.test_bursts import _bar_is_one_row
from tests.browser.test_copies_screen import INVALID, NOT_FOUND, CopyWorld
from tests.browser.test_home import _card, _css_of, _job, _listen, _texts
from tests.browser.test_shell import STICKS_OUT

pytestmark = pytest.mark.browser

Json = dict[str, Any]
PAGE: Final = 120
HINTS: Final = "Shortcuts: P keep, X set aside, U clear, 1\N{EN DASH}5 stars"
SHORT_HINTS: Final = "P keep · X set aside · U clear · 1\N{EN DASH}5 stars"
NOTHING: Final = "No photos match these filters."
CHOOSE: Final = "Choose a photo to see it here."
HTML: Final = "<img src=x onerror=\"console.error('run')\"><b>Anna & Ben</b>"
MONTH: Final = re.compile(r"(\d{4}-(0[1-9]|1[0-2]))?")
SHOWS: Final = {"all", "keep", "set_aside", "none"}
STARS: Final = {"0", "1", "2", "3", "4", "5"}
START: Final = datetime(2024, 6, 1, 7, 42, 13, 250_000)


# --- Made-up answers ---------------------------------------------------------------------


def _photo(photo_id: int, **changes: object) -> Json:
    """A photo as GET /photos has it (routes_read.photo_json)."""
    return {
        "id": photo_id,
        "name": f"DSCF{photo_id:04d}.JPG",
        "folder": "2024/Wedding",
        "mark": "none",
        "rating": 0,
        "taken_at": (START + timedelta(seconds=photo_id)).strftime("%Y-%m-%d %H:%M:%S.250"),
        "camera": "FUJIFILM X-T5",
        "width": 6240,
        "height": 4160,
        "has_raw": False,
        "has_thumb": True,
        "pile_id": None,
        "copy_set_id": None,
        "error": None,
        **changes,
    }


def _many(n: int, first: int = 1) -> list[Json]:
    return [_photo(photo_id) for photo_id in range(first, first + n)]


def _order(photo: Json) -> tuple[bool, str, int]:
    """The API's order: time taken, then id; photos without a time (or month) last."""
    taken = photo["taken_at"] or ""
    timed = bool(taken) and MONTH.fullmatch(taken[:7]) is not None and len(taken) >= 7
    return (not timed, taken if timed else "", photo["id"])


def _month(photo: Json) -> str:
    """`YYYY-MM`, or "" without a time."""
    return "" if _order(photo)[0] else str(photo["taken_at"][:7])


def _has_stars(photo: Json, stars: str | None) -> bool:
    """The Stars filter (K4): "0" none, "1" to "5" at least that many, None any."""
    if stars is None:
        return True
    return bool(photo["rating"] == 0 if stars == "0" else photo["rating"] >= int(stars))


class PhotoWorld(CopyWorld):
    """CopyWorld, without copies, with each library's photos: GET /photos, /photo-filters and
    /api/photos/{id} as the server answers them, refusals too (see test_every_photo_real.py).
    Marks change the photos, and the library's `photos`, `keep` and `set_aside` are counted
    from them. GET /api/photos/{id}/full is CopyWorld's, for these photos."""

    def __init__(self, page: Page, *libraries: tuple[Json, list[Json]]) -> None:
        super().__init__(page, *[(row, []) for row, _ in libraries])
        self.photos = {row["id"]: photos for row, photos in libraries}
        self.listed: list[str] = []  # the pages asked for, as "{library}?{query}"
        self.details: list[int] = []  # the photos asked for one by one
        self.filter_queries: list[str] = []  # the filters asked for, as "{library}?{query}"
        # A photo's files, by id (GET /api/photos/{id}); one JPEG of 24 MB if not here
        self.files: dict[int, list[Json]] = {}
        # Answers made when asked for, and given only on release(): "details", "filters"
        self.holding: set[str] = set()
        self.held: list[tuple[Route, Json]] = []
        page.route(re.compile(r"/api/libraries/\d+/photos(\?|$)"), self._page)
        page.route(re.compile(r"/api/libraries/\d+/photo-filters(\?|$)"), self._filters)
        page.route(re.compile(r"/api/photos/\d+$"), self._photo)

    @property
    def filters_asked(self) -> list[int]:
        """The libraries whose filters were asked for, in order."""
        return [int(asked.partition("?")[0]) for asked in self.filter_queries]

    def open(self, screen: str = "photos") -> None:
        self.page.goto(f"/#/{screen}")
        expect(self.page.locator("main h1:not(.visually-hidden)")).to_have_count(1)
        if screen == "photos":
            expect(self.page.locator("main .page-count, main .nothing")).to_have_count(1)

    def _answer(self, kind: str, route: Route, answer: Json) -> None:
        if kind in self.holding:
            self.held.append((route, answer))
        else:
            route.fulfill(json=answer)

    def release(self) -> None:
        """The answers held so far are given, as they were when asked for."""
        self.holding = set()
        while self.held:
            route, answer = self.held.pop(0)
            route.fulfill(json=answer)

    def _counted(self, row: Json) -> Json:
        photos = self.photos.get(row["id"], [])
        return {
            **row,
            "photos": len(photos),
            "keep": sum(photo["mark"] == "keep" for photo in photos),
            "set_aside": sum(photo["mark"] == "set_aside" for photo in photos),
        }

    def _find(self, photo_id: int) -> Json | None:
        found = (photo for photos in self.photos.values() for photo in photos)
        return next((photo for photo in found if photo["id"] == photo_id), None)

    def _library_of(self, route: Route) -> int | None:
        library_id = int(urlparse(route.request.url).path.split("/")[3])
        if library_id not in self.photos:
            route.fulfill(status=404, json=NOT_FOUND)
            return None
        return library_id

    def _page(self, route: Route) -> None:
        """routes_read.photos and browse.photos_page."""
        url = urlparse(route.request.url)
        asked = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        good = (
            asked.get("show", "all") in SHOWS
            and MONTH.fullmatch(asked.get("month", "")) is not None
            and asked.get("after", "1").isdigit()
            and int(asked.get("after", "1")) >= 1
            and asked.get("limit", "200").isdigit()
            and 1 <= int(asked.get("limit", "200")) <= 500
            and asked.get("stars", "0") in STARS
        )
        if not good:
            route.fulfill(status=422, json=INVALID)
            return
        library_id = self._library_of(route)
        if library_id is None:
            return
        self.listed.append(f"{library_id}?{url.query}")
        photos = self.photos[library_id]
        start: tuple[bool, str, int] = (False, "", 0)
        if "after" in asked:
            after = next((p for p in photos if p["id"] == int(asked["after"])), None)
            if after is None:
                route.fulfill(status=404, json=NOT_FOUND)
                return
            start = _order(after)
        show = asked.get("show", "all")
        chosen = sorted(
            (
                photo
                for photo in photos
                if (show == "all" or photo["mark"] == show)
                and ("month" not in asked or _month(photo) == asked["month"])
                and ("camera" not in asked or (photo["camera"] or "") == asked["camera"])
                and _has_stars(photo, asked.get("stars"))
            ),
            key=_order,
        )
        after_start = [photo for photo in chosen if _order(photo) > start]
        limit = int(asked.get("limit", "200"))
        listed = after_start[:limit]
        route.fulfill(
            json={
                "photos": copy.deepcopy(listed),
                "next": listed[-1]["id"] if len(after_start) > limit else None,
                "total": len(chosen),
            }
        )

    def _filters(self, route: Route) -> None:
        """browse.photo_filters: months oldest first, cameras most photos first, then name;
        only the photos with the mark `show` asks for (S3)."""
        url = urlparse(route.request.url)
        asked = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
        show = asked.get("show", "all")
        if show not in SHOWS:
            route.fulfill(status=422, json=INVALID)
            return
        library_id = self._library_of(route)
        if library_id is None:
            return
        self.filter_queries.append(f"{library_id}?{url.query}")
        months: dict[str, int] = {}
        cameras: dict[str, int] = {}
        no_time = no_camera = 0
        ratings = dict.fromkeys(range(6), 0)
        for photo in self.photos[library_id]:
            if show != "all" and photo["mark"] != show:
                continue
            ratings[photo["rating"]] += 1
            month = _month(photo)
            if month:
                months[month] = months.get(month, 0) + 1
            else:
                no_time += 1
            if photo["camera"]:
                cameras[photo["camera"]] = cameras.get(photo["camera"], 0) + 1
            else:
                no_camera += 1
        self._answer(
            "filters",
            route,
            {
                "months": [{"month": m, "count": n} for m, n in sorted(months.items())],
                "no_time": no_time,
                "cameras": [
                    {"camera": c, "count": n}
                    for c, n in sorted(cameras.items(), key=lambda item: (-item[1], item[0]))
                ],
                "no_camera": no_camera,
                "ratings": [{"rating": r, "count": n} for r, n in ratings.items()],
            },
        )

    def _photo(self, route: Route) -> None:
        photo_id = int(urlparse(route.request.url).path.split("/")[-1])
        self.details.append(photo_id)
        photo = self._find(photo_id)
        if photo is None:
            route.fulfill(status=404, json=NOT_FOUND)
            return
        rel = f"{photo['folder']}/{photo['name']}" if photo["folder"] else photo["name"]
        files = self.files.get(photo_id, [{"rel_path": rel, "role": "jpeg", "size": 24_000_000}])
        answer = {
            **copy.deepcopy(photo),
            "files": copy.deepcopy(files),
            "sharpness": 0.5,
            "highlights": 0.0,
            "shadows": 0.0,
            "noise": 0.1,
            "sharp_tiles": [0.5] * 24,
        }
        self._answer("details", route, answer)


def _wedding(n: int = 300) -> tuple[Json, list[Json]]:
    """`n` photos taken one second apart, the last taken first: the API's order is not the
    ids'."""
    photos = [
        _photo(
            photo_id,
            taken_at=(START + timedelta(seconds=n - photo_id)).strftime("%Y-%m-%d %H:%M:%S.250"),
        )
        for photo_id in range(1, n + 1)
    ]
    return a_library(2, "Wedding copy"), photos


def _tiles(page: Page) -> Locator:
    return page.locator("main .photo-tile")


def _tile(page: Page, photo_id: int) -> Locator:
    return page.locator(f"#tile-{photo_id}")


def _count_line(page: Page) -> Locator:
    return page.locator("main .page-count")


def _selected(page: Page) -> Locator:
    return _card(page, "Selected photo")


def _toast(page: Page) -> Locator:
    return page.locator(".toast")


def _queries(world: PhotoWorld) -> list[dict[str, str]]:
    """The pages asked for, their library as `library`."""
    found = []
    for asked in world.listed:
        library, _, query = asked.partition("?")
        found.append(
            {"library": library}
            | {k: v[0] for k, v in parse_qs(query, keep_blank_values=True).items()}
        )
    return found


def _ids(page: Page) -> list[int]:
    return [int(str(tile.get_attribute("id")).removeprefix("tile-")) for tile in _tiles(page).all()]


# --- Layout ------------------------------------------------------------------------------

BOXES: Final = """() => [...document.querySelectorAll("main > section")].map((card) => {
  const { left, top, right, bottom } = card.getBoundingClientRect();
  const name = card.querySelector("h1, h2").textContent;
  return [name, ...[left, top, right, bottom].map(Math.round)];
})"""
NAMES: Final = ["Every photo", "Selected photo", "Filters"]
FITS: Final = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"


def _boxes(page: Page) -> list[tuple[int, int, int, int]]:
    boxes = page.evaluate(BOXES)
    assert [name for name, *_ in boxes] == NAMES
    return [tuple(box) for _, *box in boxes]


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= 1


def _scrolls_inside(page: Page) -> bool:
    tiles = page.locator("main .photo-tiles")
    return bool(tiles.evaluate("(list) => list.scrollHeight > list.clientHeight"))


def test_the_every_photo_layout(page: Page) -> None:
    """C12: the grid 7 columns by 3 rows, the selected photo 5 by 3, filters across the bottom.
    The grid scrolls inside itself, at most 75% of the window high; the page is never wider
    than the window."""
    PhotoWorld(page, _wedding()).open()
    grid, selected, filters = _boxes(page)
    column = (1396 - 11 * 14) / 12
    assert grid[0] == 22 and _near(grid[2] - grid[0], 7 * column + 6 * 14)
    assert _near(selected[0], grid[2] + 14) and selected[2] == 1418
    assert _near(grid[1], selected[1])
    assert (filters[0], filters[2]) == (22, 1418) and filters[1] >= max(grid[3], selected[3])
    assert grid[3] - grid[1] <= 0.75 * 900 + 1
    assert _scrolls_inside(page)
    assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    assert _bar_is_one_row(page)
    shoot(page, "every-photo")

    page.set_viewport_size({"width": 1024, "height": 768})
    expect(page.locator(".hints-short")).to_have_text(SHORT_HINTS)
    assert _bar_is_one_row(page)
    grid, selected, filters = _boxes(page)
    for card in (grid, selected, filters):
        assert (card[0], card[2]) == (22, 1002)
    assert grid[3] < selected[1] < selected[3] < filters[1]
    assert grid[3] - grid[1] <= 0.75 * 768 + 1
    assert _scrolls_inside(page)
    assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []

    page.set_viewport_size({"width": 800, "height": 700})
    grid, selected, filters = _boxes(page)
    for card in (grid, selected, filters):
        assert (card[0], card[2]) == (22, 778)
    assert grid[3] < selected[1] < selected[3] < filters[1]
    assert _scrolls_inside(page)
    assert page.evaluate(FITS) and page.evaluate(STICKS_OUT) == []


def test_the_cards_are_sections_with_headings(page: Page) -> None:
    PhotoWorld(page, _wedding()).open()
    expect(page.locator("main > section")).to_have_count(3)
    expect(page.locator("main > section h1")).to_have_text(["Every photo"])
    expect(page).to_have_title("Every photo · Culler")


# --- A page ------------------------------------------------------------------------------


def test_a_page_of_photos(page: Page) -> None:
    """120 tiles in the API's order, the file name under each, the user's marks as in §7, the
    tiles named as they are shown (C11), and where the page is."""
    world = PhotoWorld(page, _wedding())
    photos = world.photos[2]
    photos[299]["mark"] = "keep"  # the first in the API's order
    photos[298]["mark"] = "set_aside"
    photos[0]["taken_at"] = None  # no time: the last
    world.open()
    expect(_tiles(page)).to_have_count(PAGE)
    assert _ids(page) == list(range(300, 300 - PAGE, -1))
    expect(page.locator("main .photo-tile .pile-shot-name").first).to_have_text("DSCF0300")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 300")
    expect(page.locator("main .grid-library")).to_have_text("Wedding copy")
    expect(page.locator("nav [aria-current=page]")).to_have_text("Every photo 300 photos")

    kept, aside, plain = _tile(page, 300), _tile(page, 299), _tile(page, 298)
    expect(kept).to_have_attribute("aria-label", "DSCF0300, kept")
    expect(aside).to_have_attribute("aria-label", "DSCF0299, set aside")
    expect(plain).to_have_attribute("aria-label", "DSCF0298")
    expect(kept.locator(".shot-badge .check")).to_have_count(1)
    expect(aside.locator(".shot-badge")).to_have_count(0)
    assert _css_of(aside.locator(".pile-shot-frame"), "opacity") == "0.55"
    assert "line-through" in _css_of(aside.locator(".pile-shot-name"), "text-decoration-line")
    assert _css_of(plain.locator(".pile-shot-frame"), "opacity") == "1"
    assert "line-through" not in _css_of(kept.locator(".pile-shot-name"), "text-decoration-line")
    for label in ("DSCF0300, kept", "DSCF0299, set aside", "DSCF0298"):
        expect(page.get_by_role("button", name=label, exact=True)).to_have_count(1)
    img = plain.locator("img")
    expect(img).to_have_attribute("src", "/api/photos/298/thumb")
    expect(img).to_have_attribute("loading", "lazy")
    expect(img).to_have_attribute("alt", "")
    frame = plain.locator(".pile-shot-frame").bounding_box()
    assert frame is not None and _near(frame["width"] / frame["height"], 1.5)
    # The first is selected, and nothing else.
    expect(kept).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .photo-tile[aria-pressed=true]")).to_have_count(1)
    expect(page.get_by_role("button", name="Previous page")).to_have_attribute(
        "aria-disabled", "true"
    )
    expect(page.get_by_role("button", name="Next page")).not_to_have_attribute(
        "aria-disabled", "true"
    )
    assert _queries(world)[-1] == {"library": "2", "limit": "120"}


def test_a_photo_without_a_thumbnail_leaves_the_mat(page: Page) -> None:
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), [_photo(1, has_thumb=False)]))
    world.open()
    expect(_tile(page, 1).locator(".pile-shot-frame")).to_be_visible()
    expect(_tile(page, 1).locator("img")).to_have_count(0)


def test_paging_a_big_library(page: Page, problems: list[str]) -> None:
    """Review Focus 3: 52,310 photos. Next and Previous move by exactly one page, never more
    than 120 tiles, and a cursor that has left the library goes back to page 1."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(52_310)))
    world.open()
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 52,310")
    expect(page.locator("nav [aria-current=page]")).to_have_text("Every photo 52,310 photos")
    said = _listen(page)
    next_page = page.get_by_role("button", name="Next page")
    previous = page.get_by_role("button", name="Previous page")
    # By keyboard: two clicks on one spot within half a second are one press (U10).
    for n in (2, 3, 4):
        next_page.press("Enter")
        first = (n - 1) * PAGE + 1
        expect(_count_line(page)).to_have_text(
            f"Photos {first:,}\N{EN DASH}{first + PAGE - 1:,} of 52,310"
        )
        expect(_tiles(page)).to_have_count(PAGE)
        assert _ids(page) == list(range(first, first + PAGE))
        expect(next_page).to_be_focused()
    assert "Photos 361\N{EN DASH}480 of 52,310" in said()
    for first in (241, 121):
        previous.press("Enter")
        expect(_count_line(page)).to_have_text(
            f"Photos {first}\N{EN DASH}{first + PAGE - 1} of 52,310"
        )
        assert _ids(page) == list(range(first, first + PAGE))
    afters = [query.get("after") for query in _queries(world)]
    assert afters == [None, "120", "240", "360", "240", "120"]
    assert page.locator("main .photo-tile").count() == PAGE
    expect(page.locator("main .photo-tiles")).to_have_js_property("scrollTop", 0)

    # The photo the next page starts after has left the library: page 1, not a dead screen.
    world.photos[2] = [photo for photo in world.photos[2] if photo["id"] != 240]
    next_page.press("Enter")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 52,309")
    assert _ids(page) == list(range(1, PAGE + 1))
    assert [query.get("after") for query in _queries(world)][-2:] == ["240", None]
    only_failed_requests(problems)  # the 404
    expect(previous).to_have_attribute("aria-disabled", "true")
    next_page.press("Enter")
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 52,309")
    assert _queries(world)[-1].get("after") == "120"


def test_the_last_page(page: Page) -> None:
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(130)))
    world.open()
    page.get_by_role("button", name="Next page").click()
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}130 of 130")
    expect(_tiles(page)).to_have_count(10)
    expect(page.get_by_role("button", name="Next page")).to_have_attribute("aria-disabled", "true")
    page.get_by_role("button", name="Next page").press("Enter")
    round_trip(page)
    assert len(world.listed) == 2


def test_a_library_looked_through_again(page: Page) -> None:
    """C8: the page is loaded again from its cursor, and the selection stays if it is there."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(300)))
    world.open()
    page.get_by_role("button", name="Next page").click()
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 300")
    _tile(page, 130).click()
    world.photos[2] = [photo for photo in world.photos[2] if photo["id"] != 125]
    world.libraries[0]["last_scan"] = 2.5
    page.keyboard.press("p")  # a mark has the libraries loaded again
    until(page, lambda: len(world.listed) == 3)
    expect(_tile(page, 125)).to_have_count(0)
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 299")
    assert _queries(world)[-1].get("after") == "120"
    expect(_tile(page, 130)).to_have_attribute("aria-pressed", "true")
    assert world.filters_asked == [2, 2]


def _new_scan(page: Page, world: PhotoWorld) -> None:
    """Another tab's Look again has ended: the libraries are loaded again."""
    world.job = _job("done", library_id=world.libraries[0]["id"], step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def test_files_asked_for_before_a_new_scan(page: Page) -> None:
    """B7's files asked for before a new scan and answered after it are left behind: the files
    are asked for again, as they are now."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(5)))
    world.holding = {"details"}
    world.open()
    until(page, lambda: len(world.held) == 1)  # photo 1's files, as they were
    world.files[1] = [
        {"rel_path": "2024/Wedding/DSCF0001.RAF", "role": "raw", "size": 30_000_000},
        {"rel_path": "2024/Wedding/DSCF0001.JPG", "role": "jpeg", "size": 18_000_000},
    ]
    world.libraries[0]["last_scan"] = 2.5
    _new_scan(page, world)
    until(page, lambda: len(world.listed) == 2 and world.filters_asked == [2, 2])
    round_trip(page)
    world.release()
    expect(_selected(page).locator(".about-lines p").last).to_have_text("RAW + JPEG, 48 MB")
    page.wait_for_timeout(300)
    round_trip(page)
    expect(_selected(page).locator(".about-lines p").last).to_have_text("RAW + JPEG, 48 MB")
    assert world.details == [1, 1]


def test_the_library_shown_has_gone(page: Page) -> None:
    """Removed in another tab: the first library is shown, and its filters offer none of the
    other's months or cameras while its own are on their way."""
    world = _filter_world(page)
    world.open()
    when, camera = (page.get_by_label(name, exact=True) for name in ("When", "Camera"))
    expect(when.locator("option")).to_have_text(["Any time", "June 2024 (10)"])
    world.holding = {"filters"}
    world.libraries = world.libraries[1:]
    _new_scan(page, world)
    expect(page.locator("main .grid-library")).to_have_text("Wedding copy")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 340")
    until(page, lambda: len(world.held) == 1)
    assert _options(when) == ["Any time"]
    assert _options(camera) == ["Any camera"]
    world.release()
    expect(when.locator("option")).to_have_count(4)
    assert _options(when) == ["Any time", "June 2024 (312)", "July 2024 (24)", "No date (4)"]


WATCH_CARDS: Final = """() => {
  window.taken = [];
  new MutationObserver((changes) => {
    for (const change of changes) window.taken.push(...change.removedNodes);
  }).observe(document.querySelector("main"), { childList: true });
  window.filters = document.querySelector("main .filters");
}"""


def test_the_filters_stay_put(page: Page) -> None:
    """A mark, B7's files and a preview draw the screen again, but the filters card is never
    taken off the page: a list the user has open stays open."""
    world = _filter_world(page)
    world.open()
    expect(page.get_by_label("When", exact=True).locator("option")).to_have_count(2)
    page.evaluate(WATCH_CARDS)
    page.keyboard.press("p")
    expect(_tile(page, 5001)).to_have_attribute("aria-label", "DSCF5001, kept")
    _tile(page, 5003).click()
    expect(_selected(page).locator(".about-lines p").last).to_have_text("JPEG, 24 MB")
    round_trip(page)
    assert page.evaluate("window.taken.length") > 0  # the screen was drawn again
    assert page.evaluate("window.taken.includes(window.filters)") is False
    assert page.evaluate("document.querySelector('main .filters') === window.filters")
    # A changed filter is a new card, with what is chosen.
    page.get_by_label("Show", exact=True).select_option(label="Kept")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}1 of 1")
    assert page.evaluate("document.querySelector('main .filters') !== window.filters")
    expect(page.get_by_label("Show", exact=True).locator("option:checked")).to_have_text("Kept")


# --- The selected photo ------------------------------------------------------------------


def _about(page: Page) -> list[str]:
    return [p.inner_text() for p in _selected(page).locator(".about-lines p").all()]


def test_choosing_a_photo(page: Page) -> None:
    """Sketch I: the picture, the mark, the name and folder, B7's lines, Keep and Set aside."""
    world = PhotoWorld(
        page,
        (
            a_library(2, "Wedding copy"),
            [
                _photo(1, taken_at="2024-11-02 07:42:13.250", has_raw=True),
                _photo(2, folder="", camera=None, taken_at=None, width=None, height=None),
                _photo(3, mark="set_aside", taken_at="2024-11-03 09:00:00.000"),
            ],
        ),
    )
    world.files[1] = [
        {"rel_path": "2024/Wedding/DSCF0001.RAF", "role": "raw", "size": 30_000_000},
        {"rel_path": "2024/Wedding/DSCF0001.JPG", "role": "jpeg", "size": 18_000_000},
        {"rel_path": "2024/Wedding/DSCF0001.xmp", "role": "sidecar", "size": 4_000},
    ]
    world.open()
    selected = _selected(page)
    expect(selected.locator(".selected-name")).to_have_text("DSCF0001.JPG")
    expect(selected.locator(".selected-folder")).to_have_text("2024/Wedding")
    expect(selected.locator(".about-lines p")).to_have_text(
        [
            "FUJIFILM X-T5",
            "Taken at 7:42:13am",
            "6,240 \N{MULTIPLICATION SIGN} 4,160 pixels",
            "RAW + JPEG, 48 MB",
        ]
    )
    picture = selected.locator(".photo-frame img")
    expect(picture).to_have_attribute("src", "/api/photos/1/preview")
    expect(picture).to_have_attribute("alt", "DSCF0001.JPG")
    assert _css_of(picture, "opacity") == "1"
    expect(selected.locator(".pill")).to_have_count(0)
    for name in ("Keep", "Set aside"):
        expect(selected.get_by_role("button", name=name, exact=True)).to_be_visible()
    expect(selected.get_by_text("Nothing is deleted until you say so.")).to_be_visible()

    _tile(page, 2).press("Enter")
    expect(_tile(page, 2)).to_have_attribute("aria-pressed", "true")
    expect(_tile(page, 2)).to_be_focused()
    expect(selected.locator(".selected-name")).to_have_text("DSCF0002.JPG")
    expect(selected.locator(".selected-folder")).to_have_text("Wedding copy")
    expect(selected.locator(".about-lines p")).to_have_text(["Camera not known", "JPEG, 24 MB"])
    shoot(page, "every-photo-focus")

    _tile(page, 3).click()
    expect(_tile(page, 1)).to_have_attribute("aria-pressed", "false")
    expect(selected.locator(".pill-mark")).to_have_text("Set aside")
    expect(picture).to_have_count(1)
    expect(selected.locator(".photo-frame img")).to_have_attribute("alt", "DSCF0003.JPG, set aside")
    assert _css_of(selected.locator(".photo-frame img"), "opacity") == "1"  # never dimmed
    assert world.details == [1, 2, 3]
    expect(page.locator("main .photo-tile[aria-pressed=true]")).to_have_count(1)


def test_nothing_to_choose(page: Page) -> None:
    PhotoWorld(page, (a_library(2, "Wedding copy", photos=0), [])).open()
    assert _texts(_selected(page)) == ["Selected photo", CHOOSE]
    expect(page.locator("main .nothing")).to_have_text("No photos found.")
    expect(_tiles(page)).to_have_count(0)
    expect(page.locator(".hints")).to_be_hidden()
    page.keyboard.press("p")
    round_trip(page)


# --- Marking -----------------------------------------------------------------------------


def _sent(world: PhotoWorld, n: int) -> Any:
    return lambda: len(world.sent) >= n


def test_marking_from_every_photo(page: Page) -> None:
    """Keep, Set aside, P and X mark the selected photo, one request each; the tile changes
    in place and the selection stays."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(300)))
    world.open()
    selected = _selected(page)
    selected.get_by_role("button", name="Keep", exact=True).click()
    expect(_toast(page)).to_have_text("Kept DSCF0001")
    expect(_tile(page, 1)).to_have_attribute("aria-label", "DSCF0001, kept")
    expect(_tile(page, 1).locator(".shot-badge")).to_have_count(1)
    expect(selected.locator(".pill-mark")).to_have_text("Kept")
    expect(_tile(page, 1)).to_have_attribute("aria-pressed", "true")
    assert world.sent == [("mark", {"photo_ids": [1], "mark": "keep"})]

    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside DSCF0001")
    expect(_tile(page, 1)).to_have_attribute("aria-label", "DSCF0001, set aside")
    expect(_tile(page, 1)).to_have_attribute("aria-pressed", "true")
    expect(selected.locator(".pill-mark")).to_have_text("Set aside")

    _tile(page, 7).click()
    page.keyboard.press("p")
    expect(_tile(page, 7)).to_have_attribute("aria-label", "DSCF0007, kept")
    page.wait_for_timeout(600)
    selected.get_by_role("button", name="Set aside", exact=True).dblclick()
    expect(_tile(page, 7)).to_have_attribute("aria-label", "DSCF0007, set aside")
    round_trip(page)
    assert world.sent == [
        ("mark", {"photo_ids": [1], "mark": "keep"}),
        ("mark", {"photo_ids": [1], "mark": "set_aside"}),
        ("mark", {"photo_ids": [7], "mark": "keep"}),
        ("mark", {"photo_ids": [7], "mark": "set_aside"}),
    ]
    for _ in range(4):
        page.keyboard.down("p")  # held: the later ones are repeats
    page.keyboard.up("p")
    until(page, _sent(world, 5))
    page.wait_for_timeout(300)
    round_trip(page)
    assert len(world.sent) == 5
    for key in ("Meta+p", "Control+x", "Alt+p"):
        page.keyboard.press(key)
    round_trip(page)
    assert len(world.sent) == 5
    assert len(world.listed) == 1  # the page kept its photos
    expect(_tile(page, 7)).to_have_attribute("aria-pressed", "true")
    assert world.filters_asked == [2]  # marks don't change Every photo's filter counts


def test_marking_under_no_mark_yet(page: Page) -> None:
    """Review Focus 5: the marked tile stays where it is with its new mark, the page doesn't
    jump or lose the selection, and the count is right when the next page loads."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(300)))
    world.open()
    page.get_by_label("Show", exact=True).select_option(label="No mark yet")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 300")
    tiles = page.locator("main .photo-tiles")
    tiles.evaluate("(list) => { list.scrollTop = 200; }")
    _tile(page, 30).click()
    top = tiles.evaluate("(list) => list.scrollTop")
    assert top > 0
    page.keyboard.press("x")
    expect(_tile(page, 30)).to_have_attribute("aria-label", "DSCF0030, set aside")
    expect(_tile(page, 30)).to_have_attribute("aria-pressed", "true")
    expect(_tiles(page)).to_have_count(PAGE)
    assert _ids(page) == list(range(1, PAGE + 1))
    assert tiles.evaluate("(list) => list.scrollTop") == top
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 300")
    page.get_by_role("button", name="Next page").click()
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 299")
    assert _ids(page) == list(range(121, 241))
    assert _queries(world)[-1] == {"library": "2", "show": "none", "after": "120", "limit": "120"}


def test_a_photo_that_has_gone(page: Page, problems: list[str]) -> None:
    """404 on a mark: the toast says so, and the page loads again from its cursor."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(5)))
    world.open()
    world.photos[2] = world.photos[2][1:]
    page.keyboard.press("p")
    expect(_toast(page)).to_have_text("This photo isn't here any more.")
    expect(_tiles(page)).to_have_count(4)
    expect(_tile(page, 2)).to_have_attribute("aria-pressed", "true")
    only_failed_requests(problems)


# --- Filters -----------------------------------------------------------------------------


def _filter_world(page: Page) -> PhotoWorld:
    """312 photos in June 2024 and 24 in July (12 with no camera, 12 from an iPhone), 4 with no
    date; a second library."""
    june = [_photo(n) for n in range(1, 313)]
    july = [
        _photo(
            n,
            taken_at=f"2024-07-0{1 + n % 9} 10:00:{n % 60:02d}.000",
            camera=None if n % 2 else "iPhone 15",
        )
        for n in range(313, 337)
    ]
    undated = [_photo(n, taken_at=None) for n in range(337, 341)]
    return PhotoWorld(
        page,
        (a_library(1, "2023"), _many(10, first=5001)),
        (a_library(2, "Wedding copy"), june + july + undated),
    )


def _options(select: Locator) -> list[str]:
    return [str(text).strip() for text in select.locator("option").all_inner_texts()]


def test_filters(page: Page, problems: list[str]) -> None:
    """Sketch J and Review Focus 4."""
    world = _filter_world(page)
    world.open()
    library = page.get_by_label("Library", exact=True)
    when, camera, show = (page.get_by_label(n, exact=True) for n in ("When", "Camera", "Show"))
    assert _options(library) == ["2023", "Wedding copy"]
    expect(library.locator("option:checked")).to_have_text("2023")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}10 of 10")
    library.select_option(label="Wedding copy")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 340")
    expect(page.locator("main .grid-library")).to_have_text("Wedding copy")
    expect(page.locator("nav [aria-current=page]")).to_have_text("Every photo 340 photos")
    assert _options(when) == ["Any time", "June 2024 (312)", "July 2024 (24)", "No date (4)"]
    assert _options(camera) == [
        "Any camera",
        "FUJIFILM X-T5 (316)",
        "iPhone 15 (12)",
        "Camera not known (12)",
    ]
    assert _options(show) == ["Everything", "Kept", "Set aside", "No mark yet"]
    for name in ("Library", "When", "Camera", "Show"):
        expect(page.locator("main .filters label").filter(has_text=name)).to_have_count(1)
    shoot(page, "every-photo-filters")

    page.get_by_role("button", name="Next page").click()
    expect(_count_line(page)).to_have_text("Photos 121\N{EN DASH}240 of 340")
    said = _listen(page)
    when.select_option(label="June 2024 (312)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")
    until(page, lambda: "312 photos" in said())
    assert _queries(world)[-1] == {"library": "2", "month": "2024-06", "limit": "120"}

    when.select_option(label="No date (4)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}4 of 4")
    assert _queries(world)[-1] == {"library": "2", "month": "", "limit": "120"}
    assert _ids(page) == [337, 338, 339, 340]

    when.select_option(label="Any time")
    camera.select_option(label="Camera not known (12)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}12 of 12")
    assert _queries(world)[-1] == {"library": "2", "camera": "", "limit": "120"}

    # Nothing: the words, and the filters stay as chosen.
    when.select_option(label="June 2024 (312)")
    expect(page.locator("main .nothing")).to_have_text(NOTHING)
    expect(_tiles(page)).to_have_count(0)
    expect(_count_line(page)).to_have_count(0)
    until(page, lambda: "0 photos" in said())
    expect(when.locator("option:checked")).to_have_text("June 2024 (312)")
    expect(camera.locator("option:checked")).to_have_text("Camera not known (12)")
    assert _texts(_selected(page)) == ["Selected photo", CHOOSE]
    expect(page.locator(".hints")).to_be_hidden()
    shoot(page, "every-photo-nothing")

    camera.select_option(label="Any camera")
    show.select_option(label="Kept")
    expect(page.locator("main .nothing")).to_have_text(NOTHING)
    assert _queries(world)[-1] == {
        "library": "2",
        "show": "keep",
        "month": "2024-06",
        "limit": "120",
    }
    show.select_option(label="Everything")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}120 of 312")

    # A key typed in a select is the select's.
    show.focus()
    page.keyboard.press("p")
    page.keyboard.press("x")
    round_trip(page)
    assert world.sent == []
    assert problems == []


def test_one_library_has_no_library_filter(page: Page) -> None:
    PhotoWorld(page, (a_library(2, "Wedding copy"), _many(3))).open()
    expect(page.get_by_label("When", exact=True)).to_be_visible()
    expect(page.get_by_label("Library", exact=True)).to_have_count(0)


def test_camera_names_with_html_in_them(page: Page, problems: list[str]) -> None:
    """Review Focus 4: a camera's name is text, in the option, the request and the page."""
    photos = [_photo(1, camera=HTML), _photo(2, camera="Ünïcode 相机 «X»"), _photo(3)]
    world = PhotoWorld(page, (a_library(2, HTML), photos))
    world.open()
    camera = page.get_by_label("Camera", exact=True)
    assert _options(camera) == [
        "Any camera",
        f"{HTML} (1)",
        "FUJIFILM X-T5 (1)",
        "Ünïcode 相机 «X» (1)",
    ]
    camera.select_option(label=f"{HTML} (1)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}1 of 1")
    assert _queries(world)[-1]["camera"] == HTML
    expect(_selected(page).locator(".about-lines p").first).to_have_text(HTML)
    expect(page.locator("main .grid-library")).to_have_text(HTML)
    camera.select_option(label="Ünïcode 相机 «X» (1)")
    expect(_tiles(page)).to_have_count(1)
    assert _queries(world)[-1]["camera"] == "Ünïcode 相机 «X»"
    expect(page.locator("main b")).to_have_count(0)
    expect(page.locator("img[src=x]")).to_have_count(0)
    assert problems == []


def test_the_fake_refuses_like_the_server(page: Page, problems: list[str]) -> None:
    """after=0, a limit out of range and a bad month: 422, as the server (compared with it in
    test_every_photo_real.py)."""
    PhotoWorld(page, (a_library(2, "Wedding copy"), _many(3))).open()
    here = "/api/libraries/2/photos"
    for query in ("after=0", "limit=0", "limit=501", "month=2024-13", "month=June", "show=x"):
        answer = page.evaluate(
            "async (path) => { const r = await fetch(path); return [r.status, await r.json()]; }",
            f"{here}?{query}",
        )
        assert answer == [422, INVALID], query
    only_failed_requests(problems)


# --- Screenshots -------------------------------------------------------------------------


def _tab_to(page: Page, target: Locator) -> None:
    """Moves the keyboard focus to `target` with Tab alone, as a user would: past a page of
    120 tiles if need be."""
    page.locator("body").focus()
    page.evaluate("document.activeElement?.blur()")
    for _ in range(PAGE + 60):
        page.keyboard.press("Tab")
        if target.evaluate("(node) => node === document.activeElement"):
            expect(target).to_be_focused()
            return
    raise AssertionError("Tab never got there")


def _settled(page: Page) -> None:
    """The selected photo's preview and files are in, the tiles' pictures too, and nothing
    moves any more."""
    big = _selected(page).locator(".photo-frame img")
    if big.count():
        expect(big).to_have_attribute("src", re.compile(r"/preview$"))
        until(page, lambda: bool(big.evaluate("(img) => img.complete && img.naturalWidth > 0")))
        expect(_selected(page).locator(".about-lines p").last).to_contain_text("MB")
    seen = """() => [...document.querySelectorAll("main .photo-tile img")]
      .filter((img) => img.getBoundingClientRect().top < innerHeight)
      .every((img) => img.complete)"""
    until(page, lambda: bool(page.evaluate(seen)))
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)


def _tiles_from_the_top(page: Page) -> None:
    """Tabbing past the tiles scrolled their list to its end: back to its first row."""
    page.locator("main .photo-tiles").evaluate("(list) => { list.scrollTop = 0; }")


def _marked(photos: list[Json]) -> list[Json]:
    """Some kept and some set aside, as on a library half gone through."""
    for photo in photos:
        if photo["id"] % 7 == 3:
            photo["mark"] = "set_aside"
        elif photo["id"] % 5 == 1:
            photo["mark"] = "keep"
    return photos


def test_screenshots_of_every_photo(page: Page, problems: list[str]) -> None:
    """Every state of the screen and its pill, with the focus on a control reached with Tab.
    With CULLER_SHOTS set: 7 states, light and dark, 1440 and 1024 px wide."""
    row, photos = _wedding()
    world = PhotoWorld(page, (row, _marked(photos)))
    world.open()
    _settled(page)
    _tab_to(page, _tile(page, 298))
    shoot(page, "photos-page")

    aside = 297  # the fourth tile
    _tile(page, aside).click()
    expect(_selected(page).locator(".pill-mark")).to_have_text("Set aside")
    _settled(page)
    _tab_to(page, _selected(page).get_by_role("button", name="Keep", exact=True))
    _tiles_from_the_top(page)
    shoot(page, "photos-selected-set-aside")

    world = _filter_world(page)
    for photo in world.photos[2]:
        photo["mark"] = "keep" if photo["id"] % 4 == 0 else photo["mark"]
    page.reload()
    page.get_by_label("Library", exact=True).select_option(label="Wedding copy")
    page.get_by_label("When", exact=True).select_option(label="July 2024 (24)")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}24 of 24")
    _settled(page)
    _tab_to(page, page.get_by_label("Camera", exact=True))
    shoot(page, "photos-filters-open")

    page.get_by_label("Show", exact=True).select_option(label="Set aside")
    expect(page.locator("main .nothing")).to_have_text(NOTHING)
    _settled(page)
    _tab_to(page, page.get_by_label("Show", exact=True))
    shoot(page, "photos-no-match")

    page.get_by_label("Show", exact=True).select_option(label="Everything")
    page.get_by_label("When", exact=True).select_option(label="Any time")
    page.get_by_label("Library", exact=True).select_option(label="2023")
    expect(_count_line(page)).to_have_text("Photos 1\N{EN DASH}10 of 10")
    _settled(page)
    _tab_to(page, page.get_by_label("Library", exact=True))
    shoot(page, "photos-two-libraries")

    big = _marked(_many(52_310))
    world.libraries = [a_library(2, "Wedding copy")]
    world.photos = {2: big}
    page.reload()
    for shown in ("1\N{EN DASH}120", "121\N{EN DASH}240"):
        expect(_count_line(page)).to_have_text(f"Photos {shown} of 52,310")
        _settled(page)
        page.get_by_role("button", name="Next page").press("Enter")  # two clicks: one press
    expect(_count_line(page)).to_have_text("Photos 241\N{EN DASH}360 of 52,310")
    expect(_tiles(page)).to_have_count(PAGE)
    _settled(page)
    _tab_to(page, page.get_by_role("button", name="Next page"))
    _tiles_from_the_top(page)
    shoot(page, "photos-big-library-page-3")

    pill = page.get_by_role("navigation").get_by_role("link", name=re.compile("^Every photo"))
    expect(pill).to_have_attribute("aria-current", "page")
    expect(pill).to_have_attribute("aria-label", "Every photo 52,310 photos")
    _tab_to(page, pill)
    _tiles_from_the_top(page)
    shoot(page, "nav-every-photo")
    assert problems == []


# The details of a photo, once the screen has had them: a flag set after the code that waited
# for them has run (it draws in the same task).
DETAILS_HEARD: Final = """() => {
  window.heard = [];
  const fetchFirst = window.fetch;
  window.fetch = async (...asked) => {
    const answer = await fetchFirst(...asked);
    const found = String(asked[0]).match(/\\/api\\/photos\\/(\\d+)$/);
    if (found) {
      const text = answer.text.bind(answer);
      answer.text = async () => {
        const value = await text();
        setTimeout(() => window.heard.push(Number(found[1])));
        return value;
      };
    }
    return answer;
  };
}"""


def test_a_tile_pressed_while_the_screen_draws_again(page: Page) -> None:
    """The tiles are kept from one drawing to the next. A drawing that comes while a tile is
    held down doesn't take them off the screen: the tile pressed is chosen, it has the focus,
    and the list is as far down as it was."""
    world = PhotoWorld(page, (a_library(2, "Wedding copy"), _many(300)))
    world.open()
    page.evaluate(DETAILS_HEARD)
    tiles = page.locator("main .photo-tiles")
    tiles.evaluate("(list) => { list.scrollTop = 200; }")
    world.holding = {"details"}
    _tile(page, 30).click()  # its details wait
    until(page, lambda: bool(world.held))
    top = tiles.evaluate("(list) => list.scrollTop")
    assert top > 0
    box = _tile(page, 31).bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()
    world.release()  # 30's details come: the screen draws again
    until(page, lambda: 30 in page.evaluate("window.heard"))
    assert _tiles(page).count() == PAGE  # still on screen, now
    page.mouse.up()
    expect(_tile(page, 31)).to_have_attribute("aria-pressed", "true")
    expect(_tile(page, 31)).to_be_focused()
    assert tiles.evaluate("(list) => list.scrollTop") == top
