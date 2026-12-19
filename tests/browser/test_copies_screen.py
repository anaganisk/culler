"""The Copies screen (C4, C5, C7, C11, C12; sketches F, G, K): one set of copies at a time, looking
and deciding, with a made-up server. A real library is in test_copies_screen_real.py."""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from culler.server import errors, jobs, routes_decide
from tests.browser.helpers import (
    a_library,
    answer_rate,
    only_failed_requests,
    picture,
    round_trip,
    until,
)
from tests.browser.shots import SCHEMES, shoot
from tests.browser.test_bursts import _bar_is_one_row, _shown, _tab_to
from tests.browser.test_home import _card, _css_of, _job, _listen, _rgb, _texts
from tests.browser.test_shell import PAIRS, STICKS_OUT, _luminance

pytestmark = pytest.mark.browser

Json = dict[str, Any]
DAY: Final = "2024-11-02"
LINE: Final = "The same photo, byte for byte, in three places. Keep one and set the others aside."
HINTS: Final = "Shortcuts: P keep, X set aside, U clear, A keep this copy"
SHORT_HINTS: Final = "P keep · X set aside · U clear · A this copy"
RAW_WHY: Final = "is our pick: it has its RAW file with it."
INVALID: Final = {"error": {"code": "invalid", "message": errors.INVALID}}
COPIES_CHANGED: Final = {
    "error": {"code": "copies_changed", "message": routes_decide.COPIES_CHANGED}
}
NOT_FOUND: Final = {"error": {"code": "not_found", "message": "Culler can't find that."}}
NO_PICTURE: Final = {"error": {"code": "no_picture", "message": "There is no picture."}}
HTML: Final = "<img src=x onerror=\"console.error('run')\"><b>Anna & Ben</b>"
BOOLS: Final = {"true", "false", "1", "0", "yes", "no", "on", "off", "t", "f", "y", "n"}


# --- Made-up answers ---------------------------------------------------------------------


def _copy(
    photo_id: int,
    folder: str,
    name: str = "DSCF2042.JPG",
    *,
    size: int = 24_000_000,
    mark: str = "none",
    **changes: object,
) -> Json:
    """A copy as GET /copies has it: a photo, with the size of its files (C1)."""
    return {
        "id": photo_id,
        "name": name,
        "folder": folder,
        "mark": mark,
        "rating": 0,
        "taken_at": f"{DAY} 07:42:13.250",
        "camera": "Fujifilm X-T5",
        "width": 6240,
        "height": 4160,
        "has_raw": False,
        "has_thumb": True,
        "pile_id": None,
        "copy_set_id": None,
        "error": None,
        "bytes": size,
        **changes,
    }


def _set(set_id: int, *photos: Json, why: str = RAW_WHY) -> Json:
    """Our pick is the first, as the server ranks them."""
    for photo in photos:
        photo["copy_set_id"] = set_id
    return {"id": set_id, "keeper_photo_id": photos[0]["id"], "why": why, "photos": list(photos)}


def _plain(set_id: int, *, decided: bool = False) -> Json:
    """Two copies of 10 MB in 2023/Trip and its Backup folder."""
    first = 10_000 + set_id * 10
    marks = ("keep", "set_aside") if decided else ("none", "none")
    return _set(
        set_id,
        _copy(first, "2023/Trip", f"IMG_{first}.JPG", size=10_000_000, mark=marks[0]),
        _copy(first + 1, "2023/Trip/Backup", f"IMG_{first}.JPG", size=10_000_000, mark=marks[1]),
        why="is our pick: it is the oldest copy.",
    )


PICK: Final = 2042


def _reference(set_id: int = 1002, **marks: str) -> Json:
    """Sketch G: three copies of DSCF2042, one at the top of the library. `marks` by id, such
    as `_2043="set_aside"`."""

    def mark(photo_id: int) -> str:
        return marks.get(f"_{photo_id}", "none")

    return _set(
        set_id,
        _copy(2042, "2024/Wedding/Edited", size=48_000_000, has_raw=True, mark=mark(2042)),
        _copy(2043, "2024/Wedding", mark=mark(2043)),
        _copy(2044, "", mark=mark(2044)),
    )


def _reference_world() -> list[tuple[Json, list[Json]]]:
    """1,240 sets in two libraries. All 10 of the first and the first of the second are decided,
    so the first set left is the 12th: "12 of 1,240", with 58 left (C4)."""
    first = a_library(1, "2023", copy_sets=10, set_aside_bytes=1_000_000_000)
    second = a_library(2, "Wedding copy", copy_sets=1230, set_aside_bytes=2_100_000_000)
    left = {1003, *range(1100, 1156)}
    wedding = [
        _plain(1001, decided=True),
        _reference(),
        *[_plain(n, decided=n not in left) for n in range(1003, 2231)],
    ]
    return [(first, [_plain(n, decided=True) for n in range(1, 11)]), (second, wedding)]


def _photo_id(value: object) -> bool:
    """As routes_decide.PhotoId: a strict int (not True or False), from 1 to what SQLite holds."""
    return type(value) is int and 1 <= value <= 2**63 - 1


class CopyWorld:
    """What the server says about libraries, copies and pictures, until the test changes it.
    Its answers are the server's own (see test_copies_screen_real.py), refusals too. A library's
    `keep`, `set_aside` and `set_aside_bytes` are those of its other photos: the marks of its
    copies are added to them, as GET /api/libraries counts them."""

    def __init__(self, page: Page, *libraries: tuple[Json, list[Json]]) -> None:
        self.page = page
        self.libraries = [row for row, _ in libraries]
        self.sets = {row["id"]: sets for row, sets in libraries}
        self.asked: list[str] = []  # the copies asked for, as "{library}?{query}"
        self.previews: list[int] = []
        # Answers before the picture, by photo: (status, JSON)
        self.preview_plan: dict[int, list[tuple[int, Json]]] = {}
        self.no_thumb: set[int] = set()
        # GET /api/photos/{id}/full (F1): the photos asked for, and answers before the picture
        self.fulls: list[int] = []
        self.full_plan: dict[int, list[tuple[int, Json]]] = {}
        self.holding_full = False  # the pictures are given only on release_full()
        self.held_full: list[Route] = []
        self.job: Json | None = None
        self.sent: list[tuple[str, Json]] = []  # marks: ("mark" or "keep {set}", body)
        self.refusals: list[tuple[int, Json]] = []  # answers to the next marks, instead
        self.holding_marks = False
        self.held_marks: list[Route] = []
        # The screen's own pages of copies (with `left_only`; Home's few go on), made when asked
        # for and given only on release_lists()
        self.holding_lists = False
        self.held_lists: list[tuple[Route, Json]] = []
        page.clock.set_fixed_time(datetime(2024, 12, 1, 10, 0))  # 2024 is this year
        page.route("**/api/libraries", self._libraries)
        page.route(re.compile(r"/api/libraries/\d+/piles\?"), self._piles)
        page.route(re.compile(r"/api/libraries/\d+/copies\?"), self._copies)
        page.route(re.compile(r"/api/libraries/\d+/soft\?"), self._soft)
        page.route(re.compile(r"/api/photos/\d+/thumb$"), self._thumb)
        page.route(re.compile(r"/api/photos/\d+/preview$"), self._preview)
        page.route(re.compile(r"/api/photos/\d+/full$"), self._full)
        page.route("**/api/job", lambda route: route.fulfill(json={"job": self.job}))
        page.route("**/api/photos/mark", self._mark)
        page.route("**/api/photos/rate", self._rate)
        page.route(re.compile(r"/api/copy-sets/\d+/keep$"), self._keep)

    def open(self, screen: str = "copies") -> None:
        self.page.goto(f"/#/{screen}")
        shown = "main h1" if screen == "home" else "main h1:not(.visually-hidden)"
        expect(self.page.locator(shown)).to_have_count(1)

    def _libraries(self, route: Route) -> None:
        route.fulfill(json={"libraries": [self._counted(row) for row in self.libraries]})

    def _counted(self, row: Json) -> Json:
        photos = [photo for one in self.sets.get(row["id"], []) for photo in one["photos"]]
        aside = [photo for photo in photos if photo["mark"] == "set_aside"]
        return {
            **row,
            "keep": row["keep"] + sum(photo["mark"] == "keep" for photo in photos),
            "set_aside": row["set_aside"] + len(aside),
            "set_aside_bytes": row["set_aside_bytes"] + sum(photo["bytes"] for photo in aside),
        }

    def _seed(self, photo_id: int) -> int:
        """Copies are the same photo: each is drawn as its set's pick."""
        for sets in self.sets.values():
            for one in sets:
                if any(photo["id"] == photo_id for photo in one["photos"]):
                    return int(one["keeper_photo_id"])
        return photo_id

    @staticmethod
    def _query(route: Route) -> tuple[int, dict[str, str]] | None:
        """The library and the query, or None after a 422 as the server's for a bad value."""
        url = urlparse(route.request.url)
        asked = {name: values[0] for name, values in parse_qs(url.query).items()}
        good = (
            asked.get("after", "1").isdigit()
            and int(asked.get("after", "1")) >= 1
            and asked.get("limit", "20").isdigit()
            and 1 <= int(asked.get("limit", "20")) <= 100
            and asked.get("left_only", "false").lower() in BOOLS
        )
        if not good:
            route.fulfill(status=422, json=INVALID)
            return None
        return int(url.path.split("/")[3]), asked

    def _piles(self, route: Route) -> None:
        if self._query(route) is not None:
            route.fulfill(json={"piles": [], "next": None, "total": 0, "left": 0})

    def _soft(self, route: Route) -> None:
        if self._query(route) is not None:
            route.fulfill(json={"soft": [], "next": None, "total": 0, "left": 0})

    def _copies(self, route: Route) -> None:
        found = self._query(route)
        if found is None:
            return
        library_id, asked = found
        self.asked.append(f"{library_id}?{urlparse(route.request.url).query}")
        after = int(asked.get("after", "0"))
        left_only = asked.get("left_only", "false").lower() in {"true", "1", "yes", "on", "t", "y"}
        rows = [
            {
                **one,
                "place": n + 1,
                "left": any(photo["mark"] == "none" for photo in one["photos"]),
            }
            for n, one in enumerate(self.sets[library_id])
        ]
        chosen = [r for r in rows if r["id"] > after and (r["left"] or not left_only)]
        limit = int(asked.get("limit", "20"))
        page = chosen[:limit]
        answer = {
            "sets": copy.deepcopy(page),
            "next": page[-1]["id"] if len(chosen) > limit else None,
            "total": len(rows),
            "left": sum(r["left"] for r in rows),
            "bytes_back": sum(p["bytes"] for r in rows for p in r["photos"][1:]),
        }
        if self.holding_lists and "left_only" in asked:
            self.held_lists.append((route, answer))
        else:
            route.fulfill(json=answer)

    def release_lists(self) -> None:
        """The pages of copies held so far are given, as they were when asked for."""
        self.holding_lists = False
        while self.held_lists:
            route, answer = self.held_lists.pop(0)
            route.fulfill(json=answer)

    def _thumb(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        if photo in self.no_thumb:
            route.fulfill(status=404, json=NO_PICTURE)
        else:
            route.fulfill(body=picture(self._seed(photo)), content_type="image/jpeg")

    def _preview(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        self.previews.append(photo)
        plan = self.preview_plan.get(photo)
        if plan:
            status, answer = plan.pop(0)
            route.fulfill(status=status, json=answer)
        else:
            jpeg = picture(self._seed(photo), 600, 400)
            route.fulfill(body=jpeg, content_type="image/jpeg")

    def _full(self, route: Route) -> None:
        """routes_read.full: a made-up picture of 3000 x 2000, sent as the server sends it; 404
        for a photo it doesn't know, 422 for an id out of range."""
        photo = int(route.request.url.split("/")[-2])
        if photo < 1:
            route.fulfill(status=422, json=INVALID)
            return
        if self._find(photo) is None:
            route.fulfill(status=404, json=NOT_FOUND)
            return
        self.fulls.append(photo)
        plan = self.full_plan.get(photo)
        if plan:
            status, answer = plan.pop(0)
            route.fulfill(status=status, json=answer)
        elif self.holding_full:
            self.held_full.append(route)
        else:
            self._give_full(route)

    def _give_full(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        route.fulfill(
            body=picture(self._seed(photo), 3000, 2000),
            content_type="image/jpeg",
            headers={"Cache-Control": "private, no-cache"},
        )

    def release_full(self) -> None:
        """The full-size pictures held so far are given."""
        self.holding_full = False
        while self.held_full:
            self._give_full(self.held_full.pop(0))

    # --- Marks, as culler/server/routes_decide.py makes them ---------------------------------

    def photos_of(self, set_id: int) -> list[Json]:
        """The photos of a set, as they are now."""
        one = next(s for sets in self.sets.values() for s in sets if s["id"] == set_id)
        photos: list[Json] = one["photos"]
        return photos

    def _find(self, photo_id: int) -> Json | None:
        found = (p for sets in self.sets.values() for one in sets for p in one["photos"])
        return next((photo for photo in found if photo["id"] == photo_id), None)

    def _refused(self, route: Route) -> bool:
        if not self.refusals:
            return False
        status, answer = self.refusals.pop(0)
        route.fulfill(status=status, json=answer)
        return True

    def _mark(self, route: Route) -> None:
        body: Json = route.request.post_data_json or {}
        self.sent.append(("mark", body))
        if self.holding_marks:
            self.held_marks.append(route)
        else:
            self._make_mark(route, body)

    def _make_mark(self, route: Route, body: Json) -> None:
        """A body as NewMark has it; then all of them or, if one isn't there, none
        (catalog/marks.py)."""
        if self._refused(route):
            return
        ids = body.get("photo_ids")
        good = (
            set(body) == {"photo_ids", "mark"}
            and body["mark"] in {"keep", "none", "set_aside"}
            and isinstance(ids, list)
            and 1 <= len(ids) <= 10_000
            and all(_photo_id(one) for one in ids)
        )
        if not good:
            route.fulfill(status=422, json=INVALID)
            return
        if any(self._find(photo_id) is None for photo_id in body["photo_ids"]):
            route.fulfill(status=404, json=NOT_FOUND)
            return
        for photo_id in body["photo_ids"]:
            photo = self._find(photo_id)
            assert photo is not None
            photo["mark"] = body["mark"]
        route.fulfill(json={"changed": len(body["photo_ids"])})

    def _rate(self, route: Route) -> None:
        """Stars, as the server gives them (helpers.answer_rate); `refusals` first."""
        self.sent.append(("rate", route.request.post_data_json or {}))
        if not self._refused(route):
            answer_rate(route, self._find)

    def _keep(self, route: Route) -> None:
        body: Json = route.request.post_data_json or {}
        set_id = int(route.request.url.split("/")[-2])
        self.sent.append((f"keep {set_id}", body))
        if self.holding_marks:
            self.held_marks.append(route)
        else:
            self._make_keep(route, set_id, body)

    def _make_keep(self, route: Route, set_id: int, body: Json) -> None:
        """C2: refused, with nothing marked, if the set isn't the one the page showed; then the
        copy is kept whatever its mark was, and the others without a mark are set aside."""
        if self._refused(route):
            return
        ids = body.get("photo_ids")
        good = (
            set(body) == {"photo_id", "photo_ids"}
            and _photo_id(body["photo_id"])
            and isinstance(ids, list)
            and len(ids) >= 1
            and all(_photo_id(one) for one in ids)
        )
        if not good:
            route.fulfill(status=422, json=INVALID)
            return
        found = [s for sets in self.sets.values() for s in sets if s["id"] == set_id]
        current = [p["id"] for p in found[0]["photos"]] if found else []
        if (
            not found
            or sorted(current) != sorted(body["photo_ids"])
            or body["photo_id"] not in current
        ):
            route.fulfill(status=409, json=COPIES_CHANGED)
            return
        photos = found[0]["photos"]
        kept = [p["id"] for p in photos if p["id"] == body["photo_id"] and p["mark"] != "keep"]
        aside = [p["id"] for p in photos if p["id"] != body["photo_id"] and p["mark"] == "none"]
        for photo in photos:
            if photo["id"] in kept:
                photo["mark"] = "keep"
            elif photo["id"] in aside:
                photo["mark"] = "set_aside"
        route.fulfill(json={"kept": kept, "set_aside": aside})

    def release_marks(self) -> None:
        """The marks held so far are made and answered, in turn."""
        self.holding_marks = False
        while self.held_marks:
            route = self.held_marks.pop(0)
            body: Json = route.request.post_data_json or {}
            if route.request.url.endswith("/photos/mark"):
                self._make_mark(route, body)
            else:
                self._make_keep(route, int(route.request.url.split("/")[-2]), body)


def _world(page: Page) -> CopyWorld:
    return CopyWorld(page, *_reference_world())


def _meta(page: Page) -> Locator:
    return page.locator("main .pile-meta span")


def _title(page: Page) -> Locator:
    return page.locator("main h1")


def _rows(page: Page) -> Locator:
    return page.locator("main .copy-row")


def _labels(page: Page) -> list[str | None]:
    return [row.get_attribute("aria-label") for row in _rows(page).all()]


def _big(page: Page) -> Locator:
    return page.locator("main .pile-photo .photo-frame img")


def _reason(page: Page) -> Locator:
    return page.locator("main .pile-photo .reason")


def _press(page: Page, name: str) -> None:
    page.get_by_role("button", name=name, exact=True).press("Enter")


def _token(page: Page, name: str) -> str:
    value = page.evaluate(f"getComputedStyle(document.body).getPropertyValue('--{name}')")
    return _rgb(str(value))


def _mine(world: CopyWorld) -> list[str]:
    """The screen's own requests: Home's ask for four, with no `left_only`."""
    return [asked for asked in world.asked if "left_only=" in asked]


# --- Layout ------------------------------------------------------------------------------

BOXES: Final = """() => [...document.querySelectorAll("main > section")].map((card) => {
  const { left, top, right, bottom } = card.getBoundingClientRect();
  const name = card.querySelector("h1, h2").textContent;
  return [name, ...[left, top, right, bottom].map(Math.round)];
})"""
NAMES: Final = [
    "The photo on show",
    "Three copies of DSCF2042",
    "The three copies",
    "Decide",
    "Space you'll get back",
    "Up next",
]


def _boxes(page: Page) -> dict[str, tuple[int, int, int, int]]:
    boxes = {
        name: (left, top, right, bottom) for name, left, top, right, bottom in page.evaluate(BOXES)
    }
    assert list(boxes) == NAMES
    return boxes


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= 1


def test_the_copies_layout(page: Page) -> None:
    """C12: Bursts' grid. The photo 7 by 3, the right column of three, the bottom row 7 and 5."""
    _world(page).open()
    photo, title, copies, decide, space, up_next = _boxes(page).values()
    assert photo[0] == 22 and _near(photo[1], title[1])
    for card in (title, copies, decide):
        assert _near(card[0], photo[2] + 14) and card[2] == 1418
    assert title[3] < copies[1] < copies[3] < decide[1] and _near(photo[3], decide[3])
    assert {space[1], up_next[1]} == {photo[3] + 14}
    column = (1396 - 11 * 14) / 12
    widths = [space[2] - space[0], up_next[2] - up_next[0]]
    assert widths == pytest.approx([7 * column + 6 * 14, 5 * column + 4 * 14], abs=1)
    assert space[0] == 22 and up_next[2] == 1418
    assert page.evaluate("document.documentElement.scrollHeight > innerHeight") is False
    assert max(space[3], up_next[3]) <= 900 - 20
    assert page.evaluate(STICKS_OUT) == []
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    expect(page.locator(".hints-long")).to_be_visible()
    assert _bar_is_one_row(page)

    # Below 1280 no line fits one row beside "Keys": only the pill shows (K15, 6e Task 5).
    page.set_viewport_size({"width": 1024, "height": 768})
    expect(page.locator(".hints-short")).to_have_text(SHORT_HINTS)
    expect(page.locator(".hints > span:visible")).to_have_count(0)
    expect(page.locator("#all-keys")).to_be_visible()
    assert _bar_is_one_row(page)
    photo, title, copies, decide, space, up_next = _boxes(page).values()
    assert (photo[0], photo[2]) == (22, 1002)
    assert _near(title[1], copies[1]) and _near(copies[1], decide[1]) and title[1] > photo[3]
    assert title[0] == 22 and decide[2] == 1002 and _near(title[2] + 14, copies[0])
    assert _near(space[1], up_next[1]) and space[1] > decide[3]
    assert (space[0], up_next[2]) == (22, 1002) and _near(space[2] + 14, up_next[0])
    assert page.evaluate(STICKS_OUT) == []

    page.set_viewport_size({"width": 800, "height": 700})
    boxes = _boxes(page)
    assert {(box[0], box[2]) for box in boxes.values()} == {(22, 778)}
    order = [boxes[name][1] for name in NAMES if name != "Decide"]
    assert order == sorted(order)
    for y in (0, 200, 400):
        page.evaluate(f"scrollTo(0, {y})")
        assert _near(page.evaluate(BOXES)[3][4], 700)  # the decide card sits on the bottom
    assert page.evaluate(STICKS_OUT) == []


def test_many_copies_scroll_in_their_card(page: Page) -> None:
    many = _set(1, *[_copy(500 + n, f"Folder {n}") for n in range(12)])
    CopyWorld(page, (a_library(1, "2023", copy_sets=1), [many])).open()
    assert page.evaluate("document.documentElement.scrollHeight > innerHeight") is False
    listed = page.locator("main .copy-list")
    assert listed.evaluate("(list) => list.scrollHeight > list.clientHeight")
    assert page.evaluate(STICKS_OUT) == []


# --- Words -------------------------------------------------------------------------------


def test_the_first_set_left_and_its_words(page: Page) -> None:
    world = _world(page)
    world.open()
    expect(_meta(page)).to_have_text(["12 of 1,240", "Saturday, 2 Nov"])
    expect(_title(page)).to_have_text("Three copies of DSCF2042")
    title = _card(page, "Three copies of DSCF2042")
    expect(title.locator("p:not(.pile-meta)")).to_have_text(LINE)
    expect(page.locator("nav [aria-current=page]")).to_have_text("Copies 58 left")
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    expect(page.locator(".hints-long b")).to_have_text(["P", "X", "U", "A"])
    expect(page.locator(".hints-short")).to_have_text(SHORT_HINTS)
    expect(page.locator("main .pile-photo .pill-pick")).to_have_text("Our pick")
    expect(_reason(page)).to_have_text(f"DSCF2042.JPG {RAW_WHY}")
    expect(_big(page)).to_have_attribute("alt", "DSCF2042.JPG in 2024/Wedding/Edited, our pick")
    for name in ("Keep this copy, set the others aside", "Keep this one", "Set this one aside"):
        expect(page.get_by_role("button", name=name, exact=True)).to_be_visible()
    expect(page.get_by_text("Nothing is deleted until you say so.")).to_be_visible()
    # The first library has nothing left: it is asked, then the second.
    assert _mine(world)[:2] == ["1?left_only=true&limit=2", "2?left_only=true&limit=2"]
    expect(page).to_have_title("Copies · Culler")
    shoot(page, "copies")


def test_two_copies_and_a_set_without_a_time(page: Page) -> None:
    two = _set(1, _copy(1, "A", taken_at=None), _copy(2, "B", taken_at=None))
    CopyWorld(page, (a_library(1, "2023", copy_sets=1), [two])).open()
    expect(_meta(page)).to_have_text(["1 of 1"])
    expect(_title(page)).to_have_text("Two copies of DSCF2042")
    expect(page.locator("main .pile-title p:not(.pile-meta)")).to_have_text(
        "The same photo, byte for byte, in two places. Keep one and set the others aside."
    )


def test_the_cards_are_sections_with_headings(page: Page) -> None:
    _world(page).open()
    expect(page.locator("main > section")).to_have_count(6)
    expect(page.locator("main > section > h1")).to_have_count(1)
    expect(page.locator("main > section h2")).to_have_count(5)


# --- The copies --------------------------------------------------------------------------


def test_the_copies_list(page: Page) -> None:
    """Sketch G: a row each, in the server's order, our pick first; told apart by folder, the
    top of the library by its name (Review Focus 1)."""
    world = CopyWorld(
        page,
        (a_library(2, "Wedding copy", copy_sets=1), [_reference(1, _2043="set_aside")]),
    )
    world.open()
    expect(_rows(page)).to_have_count(3)
    lines = [_texts(row) for row in _rows(page).all()]
    assert lines == [
        ["2024/Wedding/Edited", "DSCF2042.JPG · 48 MB", "Our pick"],
        ["2024/Wedding", "DSCF2042.JPG · 24 MB", "Set aside"],
        ["Wedding copy", "DSCF2042.JPG · 24 MB"],
    ]
    assert _labels(page) == [
        "2024/Wedding/Edited, DSCF2042.JPG, 48 MB, Our pick",
        "2024/Wedding, DSCF2042.JPG, 24 MB, Set aside",
        "Wedding copy, DSCF2042.JPG, 24 MB",
    ]
    for label in _labels(page):
        expect(page.get_by_role("button", name=label, exact=True)).to_have_count(1)
    pick, aside, top = _rows(page).all()
    assert _css_of(pick.locator(".copy-folder"), "font-weight") == "800"
    assert _css_of(pick.locator(".copy-file"), "color") == _token(page, "muted")
    assert _css_of(pick.locator(".copy-caption"), "color") == _token(page, "keep-text")
    assert _css_of(aside, "opacity") == "1"  # its words aren't dimmed (ruling, 18 Dec)
    for part in (".copy-folder", ".copy-file"):
        assert "line-through" in _css_of(aside.locator(part), "text-decoration-line")
    assert _css_of(aside.locator(".copy-caption"), "color") == _token(page, "set-aside")
    assert _css_of(top, "opacity") == "1"
    assert "line-through" not in _css_of(top.locator(".copy-folder"), "text-decoration-line")
    expect(pick).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .copy-row[aria-pressed=true]")).to_have_count(1)
    bar = pick.evaluate("(row) => getComputedStyle(row, '::before').backgroundColor")
    assert bar == _token(page, "ink")
    assert pick.evaluate("(row) => getComputedStyle(row, '::before').width") == "3px"
    # The library counts its own marks, as the server does: 2043 set aside is 24 MB.
    space = _card(page, "Space you'll get back")
    expect(space.locator("dd").last).to_have_text("24 MB")
    shoot(page, "copies-set-aside")

    # Kept, by the user: "Kept" with a check, and our pick is still said.
    world.sets[2] = [_reference(1, _2042="keep", _2044="keep")]
    page.reload()
    expect(_rows(page).first).to_have_attribute(
        "aria-label", "2024/Wedding/Edited, DSCF2042.JPG, 48 MB, Kept, our pick"
    )
    assert _texts(_rows(page).nth(2)) == ["Wedding copy", "DSCF2042.JPG · 24 MB", "Kept"]
    expect(_rows(page).nth(2).locator(".copy-caption .check")).to_have_count(1)
    expect(_rows(page).nth(1).locator(".check")).to_have_count(0)


def test_choosing_a_copy(page: Page) -> None:
    world = CopyWorld(page, (a_library(2, "Wedding copy", copy_sets=1), [_reference(1)]))
    world.open()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/preview")
    _rows(page).nth(1).click()
    expect(_rows(page).nth(1)).to_have_attribute("aria-pressed", "true")
    expect(_rows(page).first).to_have_attribute("aria-pressed", "false")
    expect(_big(page)).to_have_attribute("src", "/api/photos/2043/preview")
    expect(_big(page)).to_have_attribute("alt", "DSCF2042.JPG in 2024/Wedding")
    other = "DSCF2042.JPG is the same photo as DSCF2042.JPG in 2024/Wedding/Edited."
    expect(_reason(page)).to_have_text(other)
    expect(page.locator("main .pile-photo .pill-pick")).to_have_count(0)
    _rows(page).nth(2).press("Enter")
    expect(_rows(page).nth(2)).to_have_attribute("aria-pressed", "true")
    expect(_rows(page).nth(2)).to_be_focused()
    shoot(page, "copies-focus")
    expect(_big(page)).to_have_attribute("src", "/api/photos/2044/preview")
    expect(_big(page)).to_have_attribute("alt", "DSCF2042.JPG in Wedding copy")
    expect(_reason(page)).to_have_text(other)
    _rows(page).first.press("Enter")  # Space opens Full screen wherever the focus is (K9)
    expect(_reason(page)).to_have_text(f"DSCF2042.JPG {RAW_WHY}")
    expect(page.locator("main .pile-photo .pill-pick")).to_have_text("Our pick")
    expect(page.locator("main .copy-row[aria-pressed=true]")).to_have_count(1)


@pytest.mark.parametrize("scheme", SCHEMES)
def test_text_is_easy_to_read(page: Page, scheme: Any) -> None:
    """Every text, the row of a copy set aside too: it isn't dimmed (ruling, 18 Dec)."""
    page.emulate_media(color_scheme=scheme)
    one = _set(
        1,
        _copy(2042, "2024/Wedding/Edited", size=48_000_000, has_raw=True),
        _copy(2043, "2024/Wedding", size=25_000_000, mark="set_aside"),
        _copy(2044, "", mark="keep"),
    )
    CopyWorld(page, (a_library(2, "Wedding copy", copy_sets=1), [one])).open()
    for n in range(3):
        _rows(page).nth(n).click()
        expect(_rows(page).nth(n)).to_have_attribute("aria-pressed", "true")
        low = {}
        for text, front, back in page.evaluate(PAIRS):
            dark, light = sorted((_luminance(front), _luminance(back)))
            if (ratio := (light + 0.05) / (dark + 0.05)) < 4.5:
                low[text] = ratio
        assert low == {}


@pytest.mark.parametrize(
    "why",
    [
        RAW_WHY,
        "is our pick: it has an edits file (XMP) beside it.",
        "is our pick: it is the oldest copy.",
        "is our pick. The copies are all the same.",
    ],
)
def test_why_our_pick(page: Page, why: str) -> None:
    """Each row of C3, as the server says it."""
    one = _reference(1)
    one["why"] = why
    CopyWorld(page, (a_library(2, "Wedding copy", copy_sets=1), [one])).open()
    expect(_reason(page)).to_have_text(f"DSCF2042.JPG {why}")


def test_a_pick_at_the_top_of_the_library(page: Page) -> None:
    """Another copy names the library for the folder of our pick."""
    one = _set(1, _copy(1, ""), _copy(2, "Backup"))
    CopyWorld(page, (a_library(2, "Wedding copy", copy_sets=1), [one])).open()
    _rows(page).nth(1).click()
    expect(_reason(page)).to_have_text(
        "DSCF2042.JPG is the same photo as DSCF2042.JPG in Wedding copy."
    )


# --- Space and up next -------------------------------------------------------------------


def test_space_and_up_next(page: Page) -> None:
    world = _world(page)
    world.open()
    space = _card(page, "Space you'll get back")
    # All but the copy on show (48 MB): 24 + 24. Every library's extra copies: 10 sets of the
    # first and 1,229 of the second at 10 MB, and 48 MB of this one. Set aside: 1 + 2.1 GB of
    # other photos, and a 10 MB copy of each of the 1,182 sets decided.
    assert _texts(space) == [
        "Space you'll get back",
        "From these copies",
        "48 MB",
        "From every copy",
        "12.4 GB",
        "Set aside so far",
        "14.9 GB",
    ]
    _rows(page).nth(1).click()
    expect(space.locator("dd").first).to_have_text("72 MB")  # 48 + 24
    up_next = _card(page, "Up next")
    assert _texts(up_next) == ["Up next", "2 copies, in 2023/Trip"]
    expect(up_next.locator("img")).to_have_count(1)
    expect(up_next.locator("img")).to_have_attribute("src", "/api/photos/20030/thumb")
    expect(up_next.locator("img")).to_have_attribute("alt", "IMG_20030.JPG")
    box = up_next.locator(".next-shot").bounding_box()
    assert box is not None and _near(box["width"], box["height"])

    world.sets = {1: [], 2: [_reference(1), _plain(2, decided=True)]}
    world.libraries = [a_library(2, "Wedding copy", copy_sets=2)]
    page.reload()
    expect(_title(page)).to_have_text("Three copies of DSCF2042")
    assert _texts(_card(page, "Up next")) == ["Up next", "Nothing after this one."]
    expect(_card(page, "Up next").locator("img")).to_have_count(0)


def test_up_next_at_the_top_of_the_library(page: Page) -> None:
    two = [_reference(1), _set(2, _copy(7, ""), _copy(8, "B"))]
    CopyWorld(page, (a_library(2, "Wedding copy", copy_sets=2), two)).open()
    assert _texts(_card(page, "Up next")) == ["Up next", "2 copies, in Wedding copy"]


# --- Moving ------------------------------------------------------------------------------


def _small_world(page: Page) -> CopyWorld:
    """Four sets in two libraries: 1, 3 and 4 are left."""
    return CopyWorld(
        page,
        (a_library(1, "2023", copy_sets=2), [_plain(1), _plain(2, decided=True)]),
        (a_library(2, "Wedding copy", copy_sets=2), [_plain(1001), _reference(1002)]),
    )


def test_back_next_and_wrap(page: Page) -> None:
    world = _small_world(page)
    world.open()
    back = page.get_by_role("button", name="Back", exact=True)
    expect(_meta(page).first).to_have_text("1 of 4")
    expect(back).to_have_attribute("aria-disabled", "true")
    for place in ("3 of 4", "4 of 4", "1 of 4"):  # round to the first set left
        _press(page, "Next set")
        expect(_meta(page).first).to_have_text(place)
    expect(_title(page)).to_have_text("Two copies of IMG_10010")
    expect(back).not_to_have_attribute("aria-disabled", "true")
    for place in ("4 of 4", "3 of 4", "1 of 4"):
        _press(page, "Back")
        expect(_meta(page).first).to_have_text(place)
    expect(back).to_have_attribute("aria-disabled", "true")
    expect(page.locator("main .copy-row[aria-pressed=true]")).to_have_count(1)
    assert all("limit=2" in asked for asked in _mine(world))


def test_the_last_set_left(page: Page) -> None:
    world = CopyWorld(
        page, (a_library(1, "2023", copy_sets=2), [_plain(1, decided=True), _plain(2)])
    )
    world.open()
    assert _texts(_card(page, "Up next")) == ["Up next", "Nothing after this one."]
    expect(page.get_by_role("button", name="Next set")).to_have_attribute("aria-disabled", "true")
    expect(_meta(page).first).to_have_text("2 of 2")


# --- States ------------------------------------------------------------------------------


def _state(page: Page) -> list[str]:
    return _texts(page.locator("main .card"))


def test_decided_states_link_here(page: Page) -> None:
    """Sketch S: with photos set aside in a sorted library, a way to the Holding area."""
    world = CopyWorld(page, (a_library(1, "2023", copy_sets=1), [_plain(1, decided=True)]))
    world.open()
    expect(_title(page)).to_have_text("Every copy is decided")
    link = page.locator("main").get_by_role("link", name="Go to the Holding area")
    expect(link).to_have_attribute("href", "#/holding")
    assert _state(page)[-2:] == ["Go through them again", "Go to the Holding area"]
    for photo in world.sets[1][0]["photos"]:
        photo["mark"] = "keep"
    page.reload()
    expect(_title(page)).to_have_text("Every copy is decided")
    expect(page.get_by_role("button", name="Go through them again")).to_be_visible()
    expect(link).to_have_count(0)


def test_the_copies_states(page: Page) -> None:
    """Sketch K."""
    world = CopyWorld(page, (a_library(1, "2023", sorted=False), [_plain(1)]))
    world.open()
    assert _state(page) == [
        "Not known yet",
        "Not known yet. Culler hasn't finished looking.",
        "Go to Home",
    ]
    expect(page.get_by_role("link", name="Go to Home")).to_have_attribute("href", "#/home")
    expect(page.locator("main > section.card.span-12")).to_have_count(1)
    expect(page.locator(".hints")).to_be_hidden()
    expect(page.locator("nav [aria-current=page]")).to_have_text("Copies")
    shoot(page, "copies-not-known")

    world.libraries = [a_library(1, "2023")]
    world.sets = {1: []}
    page.reload()
    expect(_title(page)).to_have_text("No copies")
    assert _state(page) == [
        "No copies",
        "Culler found no photos you have more than once.",
        "Go to Home",
    ]
    expect(page.locator(".hints")).to_be_hidden()
    expect(page.locator("nav [aria-current=page]")).to_have_text("Copies 0 left")
    shoot(page, "copies-none")

    world.libraries = [a_library(1, "2023", keep=1094, set_aside=603, copy_sets=2)]
    world.sets = {1: [_plain(1, decided=True), _reference(2, _2042="keep", _2043="set_aside",
                                                         _2044="set_aside")]}  # fmt: skip
    page.reload()
    expect(_title(page)).to_have_text("Every copy is decided")
    assert _state(page) == [
        "Every copy is decided",
        "Kept 1,096, set aside 606. Nothing is deleted until you say so.",
        "Go through them again",
        "Go to the Holding area",
    ]
    expect(page.locator(".hints")).to_be_hidden()
    shoot(page, "copies-done")
    world.asked.clear()
    page.get_by_role("button", name="Go through them again").click()
    expect(_meta(page).first).to_have_text("1 of 2")
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    _press(page, "Next set")
    expect(_meta(page).first).to_have_text("2 of 2")
    expect(_title(page)).to_have_text("Three copies of DSCF2042")
    assert _mine(world) and all("left_only=false" in asked for asked in _mine(world))

    page.get_by_role("link", name="Home").click()
    expect(page.locator("main h1")).to_have_text("Home")
    expect(page.locator(".hints")).to_be_hidden()


def test_some_libraries_not_sorted_yet(page: Page) -> None:
    """Only sorted libraries' sets are there (U12); with none in them, it isn't known yet."""
    world = CopyWorld(
        page,
        (a_library(1, "2023", copy_sets=0), []),
        (a_library(2, "Wedding copy", sorted=False), [_plain(1)]),
    )
    world.open()
    expect(_title(page)).to_have_text("Not known yet")
    assert all(asked.startswith("1?") for asked in world.asked)


def test_home_links_to_copies(page: Page) -> None:
    """Sketch K: the Copies card goes to this screen when its number is shown and above 0."""
    _world(page).open("home")
    link = _card(page, "Copies").get_by_role("link", name="Go through them")
    expect(link).to_have_attribute("href", "#/copies")
    expect(link).to_have_attribute("id", "go-copies")
    link.click()
    expect(_title(page)).to_have_text("Three copies of DSCF2042")
    expect(page.locator("nav [aria-current=page]")).to_have_text("Copies 58 left")


def test_home_without_copies_has_no_link(page: Page) -> None:
    CopyWorld(page, (a_library(1, "2023", copy_sets=0), [])).open("home")
    expect(_card(page, "Copies").get_by_role("link")).to_have_count(0)
    expect(_card(page, "Copies")).to_contain_text("photos you have more than once")


# --- Pictures ----------------------------------------------------------------------------


def test_pictures_that_are_slow_or_broken(page: Page, problems: list[str]) -> None:
    """B6 on Copies: a 503 keeps the thumbnail and asks again, a 422 says why in words, a
    missing thumbnail leaves the mat."""
    world = CopyWorld(
        page,
        (a_library(2, "Wedding copy", copy_sets=2), [_reference(1), _set(2, _copy(7, "A"),
                                                                       _copy(8, "B"))]),
    )  # fmt: skip
    busy = {"error": {"code": "busy_pictures", "message": "Culler is busy with pictures."}}
    world.preview_plan[PICK] = [(503, busy)] * 2
    broken = {"error": {"code": "unreadable", "message": "Couldn't read the file: it is damaged."}}
    world.preview_plan[2043] = [(422, broken)] * 20
    world.preview_plan[2044] = [(422, broken)] * 20
    world.no_thumb = {2044, 7}
    world.open()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/thumb")
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/preview", timeout=8000)
    assert world.preview_plan[PICK] == []  # it asked again after each

    _rows(page).nth(1).click()
    expect(_reason(page)).to_have_text("DSCF2042.JPG Couldn't read the file: it is damaged.")
    expect(_big(page)).to_have_attribute("src", "/api/photos/2043/thumb")
    page.wait_for_timeout(1500)
    assert world.previews.count(2043) <= 2  # no asking again for a file that can't be read

    # Neither a thumbnail nor a preview: the mat, and the reason why. The next set's pick has
    # no thumbnail either. Each failed request is answered before the test ends. The reason
    # comes with a new draw, which puts in a new frame: its style is read after that.
    _rows(page).nth(2).click()
    expect(_big(page)).to_be_hidden()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2044/thumb")
    expect(_reason(page)).to_have_text("DSCF2042.JPG Couldn't read the file: it is damaged.")
    until(page, lambda: world.previews.count(2044) == 2)
    frame = page.locator("main .pile-photo .photo-frame")
    assert _css_of(frame, "background-color") == _token(page, "photo-mat")
    shot = _card(page, "Up next").locator(".next-shot")
    expect(shot.locator("img")).to_have_count(0)
    assert _css_of(shot, "background-color") == _token(page, "photo-mat")
    only_failed_requests(problems)


# --- Safety of names ---------------------------------------------------------------------


def test_names_and_folders_with_html_in_them(page: Page, problems: list[str]) -> None:
    """Review Focus 1: as text, everywhere, and told apart by folder."""
    library = "<i>Ana</i> & co"
    one = _set(1, _copy(1, HTML, f"{HTML}.JPG"), _copy(2, "", f"{HTML}.JPG"))
    nxt = _set(2, _copy(3, HTML, "a.jpg"), _copy(4, "B", "a.jpg"))
    world = CopyWorld(page, (a_library(1, library, copy_sets=2), [one, nxt]))
    world.open()
    expect(_title(page)).to_have_text(f"Two copies of {HTML}")
    assert [_texts(row)[0] for row in _rows(page).all()] == [HTML, library]
    assert _labels(page) == [
        f"{HTML}, {HTML}.JPG, 24 MB, Our pick",
        f"{library}, {HTML}.JPG, 24 MB",
    ]
    expect(page.locator("main b", has_text=re.compile("^Anna & Ben$"))).to_have_count(0)
    expect(page.locator("main i")).to_have_count(0)
    expect(_reason(page)).to_have_text(f"{HTML}.JPG {RAW_WHY}")
    _rows(page).nth(1).click()
    expect(_reason(page)).to_have_text(f"{HTML}.JPG is the same photo as {HTML}.JPG in {HTML}.")
    expect(_big(page)).to_have_attribute("alt", f"{HTML}.JPG in {library}")
    assert _texts(_card(page, "Up next")) == ["Up next", f"2 copies, in {HTML}"]
    # Toasts tell them apart by folder too, as text.
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text(f"Set aside the copy in {library}")
    _rows(page).first.click()
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text(f"Kept the copy in {HTML}")
    expect(page.locator(".toast b, .toast img, main i")).to_have_count(0)
    expect(page.locator("img[src=x]")).to_have_count(0)
    round_trip(page)
    assert problems == []


# --- Requests ----------------------------------------------------------------------------


def test_only_two_sets_are_asked_for(page: Page) -> None:
    """C4: each request of the screen asks for the set on screen and the one after it."""
    world = _world(page)
    world.open()
    for _ in range(3):
        _press(page, "Next set")
        round_trip(page)
    _press(page, "Back")
    round_trip(page)
    mine = _mine(world)
    assert len(mine) >= 5
    assert all("limit=2" in asked for asked in mine)
    others = [asked for asked in world.asked if asked not in mine]
    assert others and all(asked.endswith("?limit=4") for asked in others)  # Home's


def test_copies_are_the_same_picture(page: Page) -> None:
    """Byte for byte the same photo: the made-up server draws each copy as its set's pick."""
    _world(page).open()
    same = """async (ids) => Promise.all(ids.map(async (id) => {
      const answer = await fetch(`/api/photos/${id}/preview`);
      return [...new Uint8Array(await answer.arrayBuffer())].join();
    }))"""
    one, two, three, other = page.evaluate(same, [2042, 2043, 2044, 20030])
    assert one == two == three != other


def test_the_made_up_server_refuses_as_the_real_one_does(page: Page, problems: list[str]) -> None:
    """Faithful fakes: after=0, a limit out of range and a bad left_only are 422."""
    _world(page).open()
    ask = "async (path) => { const a = await fetch(path); return [a.status, await a.json()]; }"
    for query in ("after=0&limit=2", "limit=0", "limit=101", "left_only=maybe&limit=2"):
        assert page.evaluate(ask, f"/api/libraries/2/copies?{query}") == [422, INVALID]
    status, answer = page.evaluate(ask, "/api/libraries/2/copies?left_only=true&limit=2")
    assert status == 200
    assert set(answer) == {"sets", "next", "total", "left", "bytes_back"}
    assert [one["id"] for one in answer["sets"]] == [1002, 1003]
    only_failed_requests(problems)


# --- Deciding: marks only, nothing moves on disk -------------------------------------------

KEEP_COPY: Final = "Keep this copy, set the others aside"


def _toast(page: Page) -> Locator:
    return page.locator(".toast")


def _sent(world: CopyWorld, n: int) -> Callable[[], bool]:
    return lambda: len(world.sent) >= n


def _watch_motion(page: Page) -> None:
    """Every animation that starts from now on, in `window.moved`: [name, element, duration].
    The listener goes on the page once, the first time; later calls only empty the list."""
    page.evaluate("""() => {
      window.moved = [];
      if (window.watchingMotion) return;
      window.watchingMotion = true;
      document.addEventListener("animationstart", ({ animationName, target }) => {
        const where = target.className.baseVal ?? target.className;
        window.moved.push([animationName, where, getComputedStyle(target).animationDuration]);
      });
    }""")


def _motion_over(page: Page) -> None:
    """No animation runs, and two frames have passed, so every event already due has come."""
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)
    page.evaluate("() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))")


def _moved(page: Page) -> list[list[str]]:
    return list(page.evaluate("window.moved"))


def _slid(page: Page) -> set[str]:
    return {look for name, where, _ in _moved(page) if name == "slide-in" for look in where.split()}


def _set_aside_so_far(page: Page) -> Locator:
    return _card(page, "Space you'll get back").locator("dd").last


def test_keep_this_copy(page: Page) -> None:
    """C7: one request with the set as shown and the copy on show, a toast, and the next set
    slides in."""
    world = _world(page)
    world.open()
    said = _listen(page)
    _watch_motion(page)
    expect(_set_aside_so_far(page)).to_have_text("14.9 GB")
    page.get_by_role("button", name=KEEP_COPY).click()
    words = "Kept the copy in 2024/Wedding/Edited, set aside 2 copies"
    expect(_toast(page)).to_have_text(words)
    assert world.sent == [("keep 1002", {"photo_id": 2042, "photo_ids": [2042, 2043, 2044]})]
    assert [photo["mark"] for photo in world.photos_of(1002)] == ["keep", "set_aside", "set_aside"]
    expect(_title(page)).to_have_text("Two copies of IMG_20030")
    expect(_meta(page).first).to_have_text("13 of 1,240")
    until(page, lambda: "13 of 1,240. Two copies of IMG_20030." in said())
    assert words in said()
    # The space and what is left move: 48 MB more set aside.
    expect(_set_aside_so_far(page)).to_have_text("15 GB")
    expect(page.locator("nav [aria-current=page]")).to_have_text("Copies 57 left")
    shoot(page, "copies-kept")
    until(page, lambda: "up-next" in _slid(page))
    assert {"pile-photo", "pile-title", "shots-card", "up-next"} <= _slid(page)
    assert "decide" not in _slid(page)
    assert {took for name, _, took in _moved(page) if name == "slide-in"} == {"0.24s"}
    expect(page.get_by_role("button", name="Back", exact=True)).not_to_have_attribute(
        "aria-disabled", "true"
    )

    # A does the same, for the copy on show: here another one than our pick.
    _rows(page).nth(1).click()
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("Kept the copy in 2023/Trip/Backup, set aside 1 copy")
    assert world.sent[-1] == ("keep 1003", {"photo_id": 20031, "photo_ids": [20030, 20031]})
    expect(_meta(page).first).to_have_text("110 of 1,240")
    assert [photo["mark"] for photo in world.photos_of(1003)] == ["set_aside", "keep"]

    # With less motion, the next set is simply there.
    _motion_over(page)
    page.emulate_media(reduced_motion="reduce")
    _watch_motion(page)
    page.keyboard.press("a")
    expect(_meta(page).first).to_have_text("111 of 1,240")
    _motion_over(page)
    assert _moved(page) == []
    assert page.evaluate("document.getAnimations().length") == 0


def test_keep_this_copy_when_it_is_kept_already(page: Page) -> None:
    world = _world(page)
    world.open()
    page.keyboard.press("p")
    expect(_toast(page)).to_have_text("Kept the copy in 2024/Wedding/Edited")
    _rows(page).first.click()
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("Set aside 2 copies")
    expect(_title(page)).to_have_text("Two copies of IMG_20030")


def test_keep_this_copy_when_nothing_changes(page: Page) -> None:
    """Every copy has a mark, and the one on show is kept: nothing to say; the next set comes.
    Kept, a copy set aside is kept now (C2), and so it is said."""
    world = CopyWorld(page, (a_library(2, "Wedding copy", copy_sets=2), [_reference(1), _plain(2)]))
    world.open()
    for key, words in (
        ("p", "Kept the copy in 2024/Wedding/Edited"),
        ("x", "Set aside the copy in 2024/Wedding"),
        ("x", "Set aside the copy in Wedding copy"),
    ):
        page.keyboard.press(key)
        expect(_toast(page)).to_have_text(words)
    _rows(page).first.click()
    page.evaluate("document.querySelector('.toast').remove()")
    page.keyboard.press("a")
    expect(_title(page)).to_have_text("Two copies of IMG_10020")
    expect(_toast(page)).to_have_count(0)
    assert world.sent[-1] == ("keep 1", {"photo_id": 2042, "photo_ids": [2042, 2043, 2044]})

    _press(page, "Back")
    expect(_title(page)).to_have_text("Three copies of DSCF2042")
    _rows(page).nth(2).click()  # set aside: kept now, and the others stay as they are
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("Kept the copy in Wedding copy")
    assert [photo["mark"] for photo in world.photos_of(1)] == ["keep", "set_aside", "keep"]


def test_the_last_set_kept(page: Page) -> None:
    world = CopyWorld(
        page,
        (
            a_library(1, "2023", keep=5, set_aside=7, copy_sets=2),
            [_plain(1, decided=True), _plain(2)],
        ),
    )
    world.open()
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("Kept the copy in 2023/Trip, set aside 1 copy")
    expect(_title(page)).to_have_text("Every copy is decided")
    expect(page.locator("main .card p")).to_have_text(
        "Kept 7, set aside 9. Nothing is deleted until you say so."
    )
    expect(page.locator(".hints")).to_be_hidden()


def test_keep_and_set_aside_this_one(page: Page) -> None:
    """C7: only the copy on show is marked, then the next copy without a mark; the set stays."""
    world = _world(page)
    world.open()
    _watch_motion(page)
    page.get_by_role("button", name="Keep this one").click()
    expect(_toast(page)).to_have_text("Kept the copy in 2024/Wedding/Edited")
    assert world.sent == [("mark", {"photo_ids": [2042], "mark": "keep"})]
    expect(_rows(page).nth(1)).to_have_attribute("aria-pressed", "true")
    expect(_rows(page).first.locator(".copy-caption")).to_have_text("Kept")
    expect(_meta(page).first).to_have_text("12 of 1,240")
    expect(_big(page)).to_have_attribute("alt", "DSCF2042.JPG in 2024/Wedding")
    until(page, lambda: any(name == "mark-in" for name, _, _ in _moved(page)))

    page.get_by_role("button", name="Set this one aside").click()
    expect(_toast(page)).to_have_text("Set aside the copy in 2024/Wedding")
    assert world.sent[-1] == ("mark", {"photo_ids": [2043], "mark": "set_aside"})
    expect(_rows(page).nth(2)).to_have_attribute("aria-pressed", "true")
    expect(_rows(page).nth(1).locator(".copy-caption")).to_have_text("Set aside")

    # P and X do the same. The last copy without a mark stays on show.
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside the copy in Wedding copy")
    assert world.sent[-1] == ("mark", {"photo_ids": [2044], "mark": "set_aside"})
    expect(_rows(page).nth(2)).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Set aside")
    shoot(page, "copies-marked")
    page.keyboard.press("p")
    expect(_toast(page)).to_have_text("Kept the copy in Wedding copy")
    assert world.sent[-1] == ("mark", {"photo_ids": [2044], "mark": "keep"})
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Kept")
    expect(_meta(page).first).to_have_text("12 of 1,240")
    expect(page.locator("nav [aria-current=page]")).to_have_text("Copies 57 left")
    expect(_set_aside_so_far(page)).to_have_text("14.9 GB")
    assert len(world.sent) == 4

    # With less motion, a mark is simply there.
    _motion_over(page)
    page.emulate_media(reduced_motion="reduce")
    _watch_motion(page)
    _rows(page).first.click()
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside the copy in 2024/Wedding/Edited")
    expect(_rows(page).first.locator(".copy-caption")).to_have_text("Set aside")
    _motion_over(page)
    assert _moved(page) == []
    assert page.evaluate("document.getAnimations().length") == 0


def test_one_press_one_mark(page: Page) -> None:
    """U10: a double click, a triple click and a held key are one press each; a key with Ctrl,
    Cmd or Alt is no press at all."""
    world = _world(page)
    world.open()
    page.get_by_role("button", name="Keep this one").dblclick()
    expect(_toast(page)).to_have_text("Kept the copy in 2024/Wedding/Edited")
    page.wait_for_timeout(600)
    page.get_by_role("button", name="Set this one aside").click(click_count=3)
    expect(_toast(page)).to_have_text("Set aside the copy in 2024/Wedding")
    round_trip(page)
    assert len(world.sent) == 2
    for n, key in enumerate(("p", "x"), start=3):
        for _ in range(4):
            page.keyboard.down(key)  # held: the later ones are repeats
        page.keyboard.up(key)
        until(page, _sent(world, n))
        page.wait_for_timeout(300)
        round_trip(page)
        assert len(world.sent) == n
    for key in ("Meta+a", "Control+a", "Alt+a", "Control+x", "Meta+p", "Shift+Control+p"):
        page.keyboard.press(key)
    round_trip(page)
    assert len(world.sent) == 4
    for _ in range(4):
        page.keyboard.down("a")
    page.keyboard.up("a")
    expect(_meta(page).first).to_have_text("13 of 1,240")
    page.wait_for_timeout(300)
    round_trip(page)
    assert [what for what, _ in world.sent].count("keep 1002") == 1
    assert len(world.sent) == 5
    page.get_by_role("button", name=KEEP_COPY).dblclick()
    expect(_meta(page).first).to_have_text("110 of 1,240")
    page.wait_for_timeout(300)
    round_trip(page)
    assert len(world.sent) == 6


def test_refusals(page: Page, problems: list[str]) -> None:
    """C7, Review Focus 2: the server's words; changed copies are asked for again, at the same
    place; no other mark is sent."""
    world = _world(page)
    world.open()
    before = len(_mine(world))
    world.refusals = [(409, COPIES_CHANGED)]
    page.get_by_role("button", name=KEEP_COPY).click()
    expect(_toast(page)).to_have_text("These copies changed. Look at them again.")
    until(page, lambda: len(_mine(world)) > before)
    assert _mine(world)[before] == "2?left_only=true&limit=2"  # the same place
    expect(_meta(page).first).to_have_text("12 of 1,240")
    round_trip(page)
    assert len(world.sent) == 1

    before = len(_mine(world))
    world.refusals = [(404, NOT_FOUND)]
    page.get_by_role("button", name="Keep this one").click()
    expect(_toast(page)).to_have_text("This photo isn't here any more.")
    until(page, lambda: len(_mine(world)) > before)
    assert _mine(world)[before] == "2?left_only=true&limit=2"  # the set loads again
    expect(_rows(page).first.locator(".copy-caption")).to_have_text("Our pick")

    busy = {"error": {"code": "busy", "message": jobs.BUSY}}
    world.refusals = [(409, busy), (409, busy)]
    before = len(_mine(world))
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text(jobs.BUSY)
    page.evaluate("document.querySelector('.toast').remove()")
    page.keyboard.press("a")  # refused the same way
    expect(_toast(page)).to_have_text(jobs.BUSY)
    assert world.refusals == []
    round_trip(page)
    assert len(_mine(world)) == before  # nothing loads again, and nothing moves
    expect(_meta(page).first).to_have_text("12 of 1,240")
    assert len(world.sent) == 4
    assert all(photo["mark"] == "none" for photo in world.photos_of(1002))
    only_failed_requests(problems)


def test_copies_changed_behind_the_screens_back(page: Page, problems: list[str]) -> None:
    """Review Focus 2, with no refusal made up: a copy went in another tab's Look again. The
    made-up server refuses on its own, as the real one does, and the set comes again."""
    world = _world(page)
    world.open()
    expect(_rows(page)).to_have_count(3)
    reference = world.sets[2][1]
    reference["photos"] = reference["photos"][:2]
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("These copies changed. Look at them again.")
    expect(_rows(page)).to_have_count(2)
    expect(_title(page)).to_have_text("Two copies of DSCF2042")
    assert [photo["mark"] for photo in world.photos_of(1002)] == ["none", "none"]
    assert len(world.sent) == 1
    page.keyboard.press("a")  # now it is the set as it is
    expect(_toast(page)).to_have_text("Kept the copy in 2024/Wedding/Edited, set aside 1 copy")
    only_failed_requests(problems)


def test_a_new_scan_while_a_copy_is_marked(page: Page) -> None:
    """The set came again, from before the mark was made: the screen shows the mark."""
    world = _world(page)
    world.open()
    world.holding_marks = True
    page.keyboard.press("p")
    until(page, _sent(world, 1))
    before = len(_mine(world))
    world.libraries[1] = {**world.libraries[1], "last_scan": world.libraries[1]["last_scan"] + 1}
    world.job = _job("done", library_id=2, step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    until(page, lambda: len(_mine(world)) > before)  # asked for before the mark is in
    page.wait_for_timeout(300)
    world.release_marks()
    expect(_toast(page)).to_have_text("Kept the copy in 2024/Wedding/Edited")
    expect(_rows(page).first.locator(".copy-caption")).to_have_text("Kept")
    expect(_rows(page).nth(1)).to_have_attribute("aria-pressed", "true")  # the next one


def test_a_copy_marked_while_its_set_is_on_its_way_again(page: Page) -> None:
    """The mark is made while the set, asked for again before it was made, is still on its
    way: that answer is left behind, and the screen shows the mark (deciding.js, overtaken)."""
    world = _world(page)
    world.open()
    world.holding_marks = True
    page.keyboard.press("p")
    until(page, _sent(world, 1))
    world.holding_lists = True
    world.libraries[1] = {**world.libraries[1], "last_scan": world.libraries[1]["last_scan"] + 1}
    world.job = _job("done", library_id=2, step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    until(page, lambda: len(world.held_lists) > 0)  # the set, as it was before the mark
    world.holding_lists = False
    world.release_marks()
    expect(_toast(page)).to_have_text("Kept the copy in 2024/Wedding/Edited")
    expect(_rows(page).first.locator(".copy-caption")).to_have_text("Kept")
    world.release_lists()
    page.wait_for_timeout(300)
    round_trip(page)
    expect(_rows(page).first.locator(".copy-caption")).to_have_text("Kept")
    expect(_rows(page).nth(1)).to_have_attribute("aria-pressed", "true")  # the next one
    assert [what for what, _ in world.sent] == ["mark"]


def test_decide_card_hit_targets(page: Page) -> None:
    _world(page).open()
    decide = _card(page, "Decide")
    buttons = decide.get_by_role("button")
    expect(buttons).to_have_text([KEEP_COPY, "Keep this one", "Set this one aside", "Clear mark"])
    for button in buttons.all():
        box = button.bounding_box()
        assert box is not None
        assert box["height"] >= 40
    expect(decide.locator(".reassure")).to_have_text("Nothing is deleted until you say so.")
    lowest = max(b.bounding_box()["y"] for b in buttons.all())  # type: ignore[index]
    assert decide.locator(".reassure").bounding_box()["y"] > lowest  # type: ignore[index]


def test_the_made_up_server_refuses_marks_as_the_real_one_does(
    page: Page, problems: list[str]
) -> None:
    """Without `refusals`: copies that aren't the set shown, a copy not in it, a set that isn't
    there and a photo that isn't there are refused, and nothing is marked
    (culler/server/routes_decide.py)."""
    world = _world(page)
    world.open()
    send = """async ([path, body]) => {
      const answer = await fetch(path, {method: "POST", body: JSON.stringify(body),
                                        headers: {"Content-Type": "application/json"}});
      return [answer.status, await answer.json()];
    }"""
    for path, body in (
        ("/api/copy-sets/1002/keep", {"photo_id": 2042, "photo_ids": [2042, 2043]}),
        ("/api/copy-sets/1002/keep", {"photo_id": 99, "photo_ids": [2042, 2043, 2044]}),
        ("/api/copy-sets/9999/keep", {"photo_id": 2042, "photo_ids": [2042]}),
    ):
        assert page.evaluate(send, [path, body]) == [409, COPIES_CHANGED]
    bad: list[Json] = [
        {"photo_id": 2042, "photo_ids": [2042, 2043, 2044], "pick": 1},
        {"photo_ids": [2042, 2043, 2044]},
        {"photo_id": 2042, "photo_ids": []},
    ]
    for body in bad:
        assert page.evaluate(send, ["/api/copy-sets/1002/keep", body]) == [422, INVALID]
    for body in (
        {"photo_id": True, "photo_ids": [2042, 2043, 2044]},  # strict, as PhotoId
        {"photo_id": 0, "photo_ids": [2042, 2043, 2044]},
        {"photo_id": 2042, "photo_ids": [2042, 2043, "2044"]},
    ):
        assert page.evaluate(send, ["/api/copy-sets/1002/keep", body]) == [422, INVALID]
    bad_marks: list[Json] = [
        {"photo_ids": [2042], "mark": "keep", "why": 1},  # as NewMark
        {"photo_ids": [], "mark": "keep"},
        {"photo_ids": list(range(1, 10_002)), "mark": "keep"},
        {"photo_ids": [2042], "mark": "maybe"},
        {"photo_ids": [True], "mark": "keep"},
        {"photo_ids": [0], "mark": "keep"},
        {"mark": "keep"},
    ]
    for body in bad_marks:
        assert page.evaluate(send, ["/api/photos/mark", body]) == [422, INVALID]
    mark = {"photo_ids": [2042, 99], "mark": "keep"}
    assert page.evaluate(send, ["/api/photos/mark", mark]) == [404, NOT_FOUND]
    assert all(photo["mark"] == "none" for photo in world.photos_of(1002))
    keep = {"photo_id": 2043, "photo_ids": [2044, 2042, 2043]}  # in any order
    answer = page.evaluate(send, ["/api/copy-sets/1002/keep", keep])
    assert answer == [200, {"kept": [2043], "set_aside": [2042, 2044]}]
    only_failed_requests(problems)


def test_a_new_scan_while_a_copy_is_kept(page: Page) -> None:
    """A is on its way when another tab's Look again loads the set again: the next set still
    slides in, Back leads to this one, and no second keep is sent."""
    world = _world(page)
    world.open()
    world.holding_marks = True
    page.keyboard.press("a")
    until(page, _sent(world, 1))
    before = len(_mine(world))
    world.libraries[1] = {**world.libraries[1], "last_scan": world.libraries[1]["last_scan"] + 1}
    world.job = _job("done", library_id=2, step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    until(page, lambda: len(_mine(world)) > before)  # the set, asked for again meanwhile
    page.wait_for_timeout(300)
    _watch_motion(page)
    world.release_marks()
    expect(_toast(page)).to_have_text("Kept the copy in 2024/Wedding/Edited, set aside 2 copies")
    expect(_meta(page).first).to_have_text("13 of 1,240")
    until(page, lambda: "up-next" in _slid(page))
    page.wait_for_timeout(300)
    round_trip(page)
    assert [what for what, _ in world.sent] == ["keep 1002"]
    _press(page, "Back")
    expect(_meta(page).first).to_have_text("12 of 1,240")
    expect(_rows(page).first.locator(".copy-caption")).to_have_text("Kept")


# --- Screenshots -------------------------------------------------------------------------


def _settled(page: Page, photo_id: int | None = PICK) -> None:
    """The preview is in, and nothing moves any more."""
    if photo_id is not None:
        expect(_big(page)).to_have_attribute("src", f"/api/photos/{photo_id}/preview")
        _shown(page, _big(page))
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)


def test_screenshots_of_copies(page: Page, problems: list[str]) -> None:
    """Every state of the screen and Home's link, with the focus on a control reached with Tab.
    With CULLER_SHOTS set: 9 states, light and dark, 1440 and 1024 px wide."""
    world = _world(page)
    world.open()
    _settled(page)
    _tab_to(page, page.get_by_role("button", name=KEEP_COPY))
    shoot(page, "copies-set")

    # Another copy on show, kept by the user.
    world.sets[2][1] = _reference(_2043="keep")
    page.reload()
    _settled(page)
    _rows(page).nth(1).click()
    _settled(page, 2043)
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Kept")
    _tab_to(page, _rows(page).nth(1))
    shoot(page, "copies-other-copy")

    # Decided, and come back to with Back.
    page.keyboard.press("a")
    expect(_meta(page).first).to_have_text("13 of 1,240")
    _press(page, "Back")
    expect(_meta(page).first).to_have_text("12 of 1,240")
    _settled(page)
    expect(_rows(page).nth(2).locator(".copy-caption")).to_have_text("Set aside")
    expect(_toast(page)).to_have_count(0)  # gone by itself: it would cover Up next
    _tab_to(page, page.get_by_role("button", name="Next set"))
    shoot(page, "copies-decided")

    folders = ["2024/Wedding", "2024/Wedding/Edited", "Backup/2024", "Backup/2024/Wedding",
               "Phone/DCIM/100APPLE", "Desktop/To sort", "", "Old laptop/Pictures"]  # fmt: skip
    many = _set(
        1,
        _copy(600, folders[0], size=48_000_000, has_raw=True),
        *[_copy(600 + n, folder) for n, folder in enumerate(folders[1:], start=1)],
    )
    world.libraries = [a_library(1, "2023", copy_sets=2)]
    world.sets = {1: [many, _plain(2)]}
    page.reload()
    expect(_title(page)).to_have_text("Eight copies of DSCF2042")
    _settled(page, 600)
    assert page.locator("main .copy-list").evaluate("(l) => l.scrollHeight > l.clientHeight")
    _tab_to(page, _rows(page).nth(2))
    page.locator("main .copy-list").evaluate("(list) => { list.scrollTop = 0; }")  # from Tab
    shoot(page, "copies-many")

    broken = {"error": {"code": "unreadable", "message": "Couldn't read the file: it is damaged."}}
    world.libraries = [row for row, _ in _reference_world()]
    world.sets = {row["id"]: sets for row, sets in _reference_world()}
    world.preview_plan[PICK] = [(422, broken)] * 20
    world.no_thumb = {PICK}
    page.reload()
    expect(_reason(page)).to_have_text("DSCF2042.JPG Couldn't read the file: it is damaged.")
    _settled(page, None)
    _tab_to(page, _rows(page).nth(1))
    shoot(page, "copies-broken-picture")
    world.preview_plan = {}
    world.no_thumb = set()

    world.libraries = [a_library(1, "2023", sorted=False)]
    world.sets = {1: [_plain(1)]}
    page.reload()
    expect(_title(page)).to_have_text("Not known yet")
    _tab_to(page, page.get_by_role("link", name="Go to Home"))
    shoot(page, "copies-not-known")

    world.libraries = [a_library(1, "2023")]
    world.sets = {1: []}
    page.reload()
    expect(_title(page)).to_have_text("No copies")
    _tab_to(page, page.get_by_role("link", name="Go to Home"))
    shoot(page, "copies-none")

    world.libraries = [a_library(1, "2023", keep=1094, set_aside=603, copy_sets=2)]
    world.sets = {1: [_plain(1, decided=True), _reference(2, _2042="keep", _2043="set_aside",
                                                         _2044="set_aside")]}  # fmt: skip
    page.reload()
    expect(_title(page)).to_have_text("Every copy is decided")
    _tab_to(page, page.get_by_role("button", name="Go through them again"))
    shoot(page, "copies-all-decided")

    world.libraries = [row for row, _ in _reference_world()]
    world.sets = {row["id"]: sets for row, sets in _reference_world()}
    world.open("home")
    link = _card(page, "Copies").get_by_role("link", name="Go through them")
    expect(link).to_have_attribute("href", "#/copies")
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)
    _tab_to(page, link)
    shoot(page, "home-copies-link")
    only_failed_requests(problems)
