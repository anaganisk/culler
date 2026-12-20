"""The Soft screen: one soft photo at a time, with answers made up by the test (SoftWorld). A
real library is in test_soft_real.py."""

from __future__ import annotations

import copy
import re
from collections.abc import Callable
from datetime import datetime
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from tests.browser.helpers import (
    a_library,
    answer_rate,
    card_titled,
    listen,
    only_failed_requests,
    picture,
    round_trip,
    texts_of,
    until,
)
from tests.browser.shots import shoot
from tests.browser.test_bursts import _tab_to
from tests.browser.test_shell import STICKS_OUT

pytestmark = pytest.mark.browser

Json = dict[str, Any]
HINTS: Final = "Shortcuts: P keep anyway, X set aside, U clear, 1\N{EN DASH}5 stars, S sharp areas"
SHORT_HINTS: Final = "P keep · X set aside · U clear · 1\N{EN DASH}5 stars · S sharp"
LINE: Final = "Have a look, then keep it anyway or set it aside."
BURST: Final = "Soft next to the rest of its burst"
LOOKALIKES: Final = "Soft next to its lookalikes"
ALONE: Final = "Soft all over"
MISS: Final = "is blurry, probably a miss."
LITTLE: Final = "has little sharp detail anywhere."
WHY_ALONE: Final = (
    "Culler found little sharp detail anywhere in it. A clear sky, fog, a dark scene or a blur "
    "you meant can look like this too."
)
BOXES_SAY: Final = "The boxes show its sharpest parts."
NO_AREAS: Final = "Culler has no sharp areas for this photo."
SHARP: Final = "Show sharp areas"
REASSURE: Final = "Nothing is deleted until you say so."
DAY: Final = "2024-06-01"
HTML: Final = "<img src=x onerror=\"console.error('run')\">"
INVALID: Final = {"error": {"code": "invalid", "message": "Culler didn't understand that request."}}
NOT_FOUND: Final = {"error": {"code": "not_found", "message": "Culler can't find that."}}
BOOLS: Final = {"true": True, "1": True, "yes": True, "on": True, "t": True, "y": True,
                "false": False, "0": False, "no": False, "off": False, "f": False,
                "n": False}  # fmt: skip
SOFT_ONLY: Final = ("why", "line", "pile_kind", "sharpest")


# --- Made-up answers ---------------------------------------------------------------------


def _photo(photo_id: int, name: str, taken: str | None = None, **changes: object) -> Json:
    """A photo as the server has it (photo_json)."""
    return {
        "id": photo_id,
        "name": name,
        "folder": "2024/Wedding",
        "mark": "none",
        "rating": 0,
        "taken_at": taken,
        "camera": "Fujifilm X-T5",
        "width": 6240,
        "height": 4160,
        "has_raw": True,
        "has_thumb": True,
        "pile_id": None,
        "copy_set_id": None,
        "error": None,
        **changes,
    }


def _soft(
    photo_id: int,
    name: str,
    taken: str | None = f"{DAY} 07:42:14",
    *,
    kind: str | None = "burst",
    sharpest: Json | None = None,
    **changes: object,
) -> Json:
    """A soft photo, without `place` and `left` (the world adds them). `kind` None: alone."""
    if kind is not None and sharpest is None:
        sharpest = _photo(photo_id + 1, f"DSCF{photo_id + 1}.JPG", taken, pile_id=7)
    return {
        **_photo(photo_id, name, taken, pile_id=7 if kind else None, **changes),
        "why": "pile" if kind else "alone",
        "line": MISS if kind else LITTLE,
        "pile_kind": kind,
        "sharpest": sharpest,
    }


def _plain(photo_id: int, *, decided: bool = False) -> Json:
    return _soft(photo_id, f"IMG_{photo_id}.JPG", kind=None, mark="keep" if decided else "none")


def _reference_world() -> list[tuple[Json, list[Json]]]:
    """Two libraries, 310 soft photos. The 11 of the first are decided, so the first one left is
    the second's first: 12 of 310, with 58 left (the second's first 58)."""
    first = a_library(1, "2023", keep=600, set_aside=300)
    second = a_library(2, "Wedding copy", keep=494, set_aside=303)
    old = [_plain(1000 + n, decided=True) for n in range(1, 12)]
    sharpest = _photo(2042, "DSCF2042.JPG", f"{DAY} 07:42:13", pile_id=7)
    lookalike = _photo(3001, "DSCF3001.JPG", f"{DAY} 18:20:00", pile_id=8, folder="2024/Trip")
    wedding = [
        _soft(2041, "DSCF2041.JPG", sharpest=sharpest),
        _soft(3002, "DSCF3002.JPG", f"{DAY} 18:20:05", kind="lookalikes", sharpest=lookalike,
              folder="2024/Trip"),
        _soft(4100, "DSCF4100.JPG", f"{DAY} 21:00:00", kind=None),
        *[_plain(5000 + n) for n in range(55)],
        *[_plain(6000 + n, decided=True) for n in range(241)],
    ]  # fmt: skip
    return [(first, old), (second, wedding)]


class SoftWorld:
    """What the server says about libraries, soft photos and photos, until the test changes
    it. Refuses as the server does (S2)."""

    def __init__(self, page: Page, *libraries: tuple[Json, list[Json]]) -> None:
        self.page = page
        self.libraries = [row for row, _ in libraries]
        self.soft = {row["id"]: soft for row, soft in libraries}
        self.asked: list[str] = []  # the soft photos asked for, as "{library}?{query}"
        self.tiles: dict[int, list[float] | None] = {}  # sharp_tiles, else made up from the id
        self.job: Json | None = None
        self.sent: list[tuple[str, Json]] = []  # POSTs: (path, body)
        self.refusals: list[tuple[int, Json]] = []  # answers to the next marks, before any is made
        page.clock.set_fixed_time(datetime(2024, 12, 1, 10, 0))  # 2024 is this year
        page.route("**/api/libraries", self._libraries)
        page.route(re.compile(r"/api/libraries/\d+/soft(\?|$)"), self._soft)
        page.route(re.compile(r"/api/libraries/\d+/piles\?"), self._piles)
        page.route(re.compile(r"/api/libraries/\d+/copies\?"), self._copies)
        page.route(re.compile(r"/api/photos/\d+$"), self._photo)
        page.route(re.compile(r"/api/photos/\d+/(thumb|preview)$"), self._picture)
        self.fulls: list[int] = []  # GET /api/photos/{id}/full (F1): the photos asked for
        page.route(re.compile(r"/api/photos/\d+/full$"), self._full)
        page.route("**/api/job", lambda route: route.fulfill(json={"job": self.job}))
        page.route("**/api/photos/mark", self._mark)
        page.route("**/api/photos/rate", self._rate)

    def open(self, screen: str = "soft") -> None:
        self.page.goto(f"/#/{screen}")
        shown = "main h1" if screen == "home" else "main h1:not(.visually-hidden)"
        expect(self.page.locator(shown)).to_have_count(1)

    def _libraries(self, route: Route) -> None:
        route.fulfill(json={"libraries": self.libraries})

    def _soft(self, route: Route) -> None:
        url = urlparse(route.request.url)
        library_id = int(url.path.split("/")[3])
        self.asked.append(f"{library_id}?{url.query}")
        asked = {name: values[0] for name, values in parse_qs(url.query).items()}
        try:
            after = int(asked.get("after", "1"))
            limit = int(asked.get("limit", "20"))
            left_only = BOOLS[asked.get("left_only", "false").lower()]
        except (KeyError, ValueError):
            route.fulfill(status=422, json=INVALID)
            return
        if after < 1 or not 1 <= limit <= 100:  # as the server: an id is 1 or more
            route.fulfill(status=422, json=INVALID)
            return
        if library_id not in self.soft:
            route.fulfill(status=404, json=NOT_FOUND)
            return
        after = after if "after" in asked else 0
        rows = [
            {**one, "place": n + 1, "left": one["mark"] == "none"}
            for n, one in enumerate(self.soft[library_id])
        ]
        chosen = [r for r in rows if r["id"] > after and (r["left"] or not left_only)]
        page = chosen[:limit]
        route.fulfill(
            json={
                "soft": copy.deepcopy(page),
                "next": page[-1]["id"] if len(chosen) > limit else None,
                "total": len(rows),
                "left": sum(r["left"] for r in rows),
            }
        )

    def _piles(self, route: Route) -> None:
        route.fulfill(json={"piles": [], "next": None, "total": 0, "left": 0})

    def _copies(self, route: Route) -> None:
        route.fulfill(json={"sets": [], "next": None, "total": 0, "left": 0, "bytes_back": 0})

    def mark_of(self, photo_id: int) -> str:
        """The mark the world has for a soft photo it still lists."""
        one = self._find(photo_id)
        assert one is not None, f"photo {photo_id} isn't listed"
        return str(one["mark"])

    def _find(self, photo_id: int) -> Json | None:
        found = (one for soft in self.soft.values() for one in soft)
        return next((one for one in found if one["id"] == photo_id), None)

    def _photo(self, route: Route) -> None:
        photo_id = int(route.request.url.rsplit("/", 1)[1])
        one = self._find(photo_id)
        if one is None:
            route.fulfill(status=404, json=NOT_FOUND)
            return
        stem = one["name"].rsplit(".", 1)[0]
        tiles = self.tiles.get(photo_id, [float((photo_id * 7 + n * 13) % 50) for n in range(24)])
        photo = {key: value for key, value in one.items() if key not in SOFT_ONLY}
        files = [{"rel_path": f"{stem}.JPG", "role": "jpeg", "size": 7_600_000}]
        route.fulfill(json={**photo, "files": files, "noise": None, "sharp_tiles": tiles})

    def _picture(self, route: Route) -> None:
        photo_id = int(route.request.url.split("/")[-2])
        long = 600 if route.request.url.endswith("/preview") else 300
        route.fulfill(body=picture(photo_id, long, long * 2 // 3), content_type="image/jpeg")

    def _full(self, route: Route) -> None:
        """routes_read.full: a made-up picture of 3000 x 2000, sent as the server sends it, for
        a soft photo or the sharpest of its pile; 404 for a photo it doesn't know, 422 for an id
        out of range."""
        photo_id = int(route.request.url.split("/")[-2])
        if photo_id < 1:
            route.fulfill(status=422, json=INVALID)
            return
        known = {
            one["id"]
            for soft in self.soft.values()
            for listed in soft
            for one in (listed, listed.get("sharpest"))
            if one
        }
        if photo_id not in known:
            route.fulfill(status=404, json=NOT_FOUND)
            return
        self.fulls.append(photo_id)
        route.fulfill(
            body=picture(photo_id, 3000, 2000),
            content_type="image/jpeg",
            headers={"Cache-Control": "private, no-cache"},
        )

    def _mark(self, route: Route) -> None:
        body: Json = route.request.post_data_json or {}
        self.sent.append(("/api/photos/mark", body))
        if self.refusals:
            status, answer = self.refusals.pop(0)
            route.fulfill(status=status, json=answer)
            return
        if any(self._find(photo_id) is None for photo_id in body["photo_ids"]):
            route.fulfill(status=404, json=NOT_FOUND)
            return
        for photo_id in body["photo_ids"]:
            one = self._find(photo_id)
            assert one is not None
            one["mark"] = body["mark"]
        route.fulfill(json={"changed": len(body["photo_ids"])})

    def _rate(self, route: Route) -> None:
        """Stars, as the server gives them (helpers.answer_rate); `refusals` first."""
        self.sent.append(("/api/photos/rate", route.request.post_data_json or {}))
        if self.refusals:
            status, answer = self.refusals.pop(0)
            route.fulfill(status=status, json=answer)
            return
        answer_rate(route, self._find)


def _of_libraries(asked: str) -> bool:
    """libraries.js asks each sorted library for four, for its counts (S6) and Home's small
    photos (F7); the screen never asks without `left_only`."""
    return asked.partition("?")[2] == "limit=4"


def _world(page: Page) -> SoftWorld:
    return SoftWorld(page, *_reference_world())


def _title(page: Page) -> Locator:
    return page.locator("main h1")


def _meta(page: Page) -> Locator:
    return page.locator("main .pile-meta span")


def _big(page: Page) -> Locator:
    return page.locator("main .pile-photo .photo-frame img")


def _reason(page: Page) -> Locator:
    return page.locator("main .pile-photo .reason")


def _press(page: Page, name: str) -> None:
    page.get_by_role("button", name=name, exact=True).press("Enter")


def _sharp(page: Page) -> Locator:
    return page.get_by_role("button", name=SHARP, exact=True)


def _cells(page: Page) -> Locator:
    return page.locator("main .pile-photo .photo-frame .sharp-areas .sharp-cell")


def _hints_seen(page: Page) -> str:
    """The shortcut line in sight, without the "Keys" pill after it, which is always there."""
    expect(page.locator("#all-keys")).to_be_visible()
    return " ".join(page.locator(".hints > span:visible").all_inner_texts())


def _bar_is_one_row(page: Page) -> bool:
    """The logo, the nav, the hints and the theme button share one line."""
    return bool(
        page.evaluate("""() => {
          const parts = [".logo", "nav", ".hints", ".top-bar-end > .btn"]
            .map((s) => document.querySelector(s)).filter(Boolean);
          const mids = parts.map((n) => { const b = n.getBoundingClientRect();
                                          return b.top + b.height / 2; });
          return Math.max(...mids) - Math.min(...mids) < 4;
        }""")
    )


# --- Layout ------------------------------------------------------------------------------

BOXES: Final = """() => [...document.querySelectorAll("main > section")].map((card) => {
  const { left, top, right, bottom } = card.getBoundingClientRect();
  const name = card.querySelector("h1, h2").textContent;
  return [name, ...[left, top, right, bottom].map(Math.round)];
})"""
NAMES: Final = [
    "The photo on show",
    BURST,
    "Why it looks soft",
    "Decide",
    "Over the hill",
    "Up next",
]


def _boxes(page: Page) -> dict[str, tuple[int, int, int, int]]:
    boxes = {
        name: (left, top, right, bottom) for name, left, top, right, bottom in page.evaluate(BOXES)
    }
    assert list(boxes) == NAMES
    return boxes


def _nothing_sticks_out(page: Page) -> None:
    """Once the boxes have followed the picture: for a moment after the window changes size,
    they are as wide as before (inside the frame, which clips them)."""
    until(page, lambda: page.evaluate(STICKS_OUT) == [])


def _near(a: float, b: float) -> bool:
    return abs(a - b) <= 1


def test_the_soft_layout(page: Page) -> None:
    """S11, sketch T: Bursts' grid, Copies' bottom row."""
    _world(page).open()
    photo, title, why, decide, progress, up_next = _boxes(page).values()
    assert photo[0] == 22 and _near(photo[1], title[1])
    for card in (title, why, decide):
        assert _near(card[0], photo[2] + 14) and card[2] == 1418
    assert title[3] < why[1] < why[3] < decide[1] and _near(photo[3], decide[3])
    assert {progress[1], up_next[1]} == {photo[3] + 14}
    column = (1396 - 11 * 14) / 12
    widths = [progress[2] - progress[0], up_next[2] - up_next[0]]
    assert widths == pytest.approx([7 * column + 6 * 14, 5 * column + 4 * 14], abs=1)
    assert progress[0] == 22 and up_next[2] == 1418
    assert page.evaluate("document.documentElement.scrollHeight > innerHeight") is False
    assert max(progress[3], up_next[3]) <= 900 - 20
    _nothing_sticks_out(page)
    assert _hints_seen(page) == SHORT_HINTS  # the long line doesn't fit beside "Keys" (K15)
    assert _bar_is_one_row(page)

    page.set_viewport_size({"width": 1024, "height": 768})
    assert _hints_seen(page) == ""  # no line fits one row beside "Keys": the pill alone (K15)
    assert _bar_is_one_row(page)
    photo, title, why, decide, progress, up_next = _boxes(page).values()
    assert (photo[0], photo[2]) == (22, 1002)
    assert _near(title[1], why[1]) and _near(why[1], decide[1]) and title[1] > photo[3]
    assert title[0] == 22 and decide[2] == 1002 and _near(title[2] + 14, why[0])
    assert _near(progress[1], up_next[1]) and progress[1] > decide[3]
    assert (progress[0], up_next[2]) == (22, 1002) and _near(progress[2] + 14, up_next[0])
    _nothing_sticks_out(page)

    page.set_viewport_size({"width": 800, "height": 700})
    boxes = _boxes(page)
    assert {(box[0], box[2]) for box in boxes.values()} == {(22, 778)}
    order = [boxes[name][1] for name in NAMES if name != "Decide"]
    assert order == sorted(order)
    for y in (0, 200, 400):
        page.evaluate(f"scrollTo(0, {y})")
        assert _near(page.evaluate(BOXES)[3][4], 700)  # the decide card sits on the bottom
    _nothing_sticks_out(page)


@pytest.mark.parametrize("width", [1280, 1024])
def test_the_top_bar_stays_one_row(page: Page, width: int) -> None:
    """With a long count on the pill and the hints, the top bar is one row."""
    library = a_library(1, "2023")
    SoftWorld(page, (library, [_plain(n) for n in range(1, 1241)])).open()
    expect(page.locator("nav [aria-current=page]")).to_have_accessible_name("Soft 1,240 left")
    page.set_viewport_size({"width": width, "height": 800})
    assert _hints_seen(page) == (SHORT_HINTS if width >= 1280 else "")  # K15
    assert _bar_is_one_row(page)
    _nothing_sticks_out(page)
    fits = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    assert page.evaluate(fits)


def test_home_links_to_soft(page: Page) -> None:
    """F5: the Soft card on Home goes to this screen when its number is shown and above 0."""
    _world(page).open("home")
    link = card_titled(page, "Soft").get_by_role("link", name="Go through them")
    expect(link).to_have_attribute("href", "#/soft")
    expect(link).to_have_attribute("id", "go-soft")
    link.click()
    expect(page).to_have_url(re.compile(r"#/soft$"))
    expect(_title(page)).to_have_text(BURST)


# --- Words -------------------------------------------------------------------------------


def test_the_first_soft_photo_and_its_words(page: Page) -> None:
    world = _world(page)
    world.open()
    expect(_meta(page)).to_have_text(["12 of 310", "Saturday, 1 Jun"])
    expect(_title(page)).to_have_text(BURST)
    title = card_titled(page, BURST)
    expect(title.locator("p:not(.pile-meta)")).to_have_text(LINE)
    expect(title.get_by_role("button")).to_have_text(["Back", "Next photo"])
    expect(_reason(page)).to_have_text(f"DSCF2041 {MISS}")
    expect(_big(page)).to_have_attribute("alt", "DSCF2041.JPG, soft")
    expect(page.locator("main .pill")).to_have_count(0)  # never "Our pick", no mark yet
    why = card_titled(page, "Why it looks soft")
    expect(why.locator("p")).to_have_text(
        [
            "DSCF2042, the sharpest of its burst, has far more sharp detail. "
            "This one is probably a miss.",
            BOXES_SAY,
        ]
    )
    expect(why.locator("img")).to_have_attribute("alt", "DSCF2042, the sharpest")
    expect(why.locator("img")).to_have_attribute("src", "/api/photos/2042/thumb")
    expect(why.locator("button, a")).to_have_count(0)  # a picture, not a button
    decide = card_titled(page, "Decide")
    expect(decide.get_by_role("button")).to_have_text(
        ["Keep anyway", "Set aside", "", "", "", "", "", "Clear mark"]
    )
    expect(decide.locator("#keep-one")).to_have_text("Keep anyway")
    expect(decide.locator("#set-aside-one")).to_have_class(re.compile(r"\bbtn-set-aside\b"))
    expect(decide.locator(".btn-primary")).to_have_count(0)
    expect(decide.locator(".reassure")).to_have_text(REASSURE)
    assert texts_of(card_titled(page, "Over the hill")) == [
        "Over the hill",
        "81% done. Mostly quick calls from here.",
    ]
    expect(page.locator("nav [aria-current=page]")).to_have_accessible_name("Soft 58 left")
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    expect(page.locator(".hints-long b")).to_have_text(["P", "X", "U", "1\N{EN DASH}5", "S"])
    expect(page.locator(".hints-short")).to_have_text(SHORT_HINTS)
    # The first library has nothing left: it is asked, then the second.
    mine = [asked for asked in world.asked if not _of_libraries(asked)]
    assert mine[:2] == ["1?left_only=true&limit=2", "2?left_only=true&limit=2"]
    shoot(page, "soft")

    _press(page, "Next photo")
    expect(_title(page)).to_have_text(LOOKALIKES)
    expect(_meta(page)).to_have_text(["13 of 310", "Saturday, 1 Jun"])
    expect(why.locator("p").first).to_have_text(
        "DSCF3001, the sharpest of its lookalikes, has far more sharp detail. "
        "This one is probably a miss."
    )
    _press(page, "Next photo")
    expect(_title(page)).to_have_text(ALONE)
    expect(_reason(page)).to_have_text(f"DSCF4100 {LITTLE}")
    expect(why.locator("p")).to_have_text([WHY_ALONE, BOXES_SAY])
    expect(why.locator("img")).to_have_count(0)


def test_sharp_areas_are_on(page: Page) -> None:
    """Question 5: on when the screen opens; S and the button turn them off and on (B9)."""
    world = _world(page)
    world.tiles[3002] = None
    world.open()
    button = _sharp(page)
    why = card_titled(page, "Why it looks soft")
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)
    expect(why.locator("p").last).to_have_text(BOXES_SAY)
    page.keyboard.press("s")
    expect(button).to_have_attribute("aria-pressed", "false")
    expect(_cells(page)).to_have_count(0)
    expect(why.get_by_text(BOXES_SAY)).to_have_count(0)
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)
    expect(why.get_by_text(BOXES_SAY)).to_have_count(1)
    page.keyboard.press("S")
    expect(button).to_have_attribute("aria-pressed", "false")
    page.keyboard.press("s")
    expect(button).to_have_attribute("aria-pressed", "true")

    # A photo without them: greyed, and the reason line says so.
    _press(page, "Next photo")
    expect(_title(page)).to_have_text(LOOKALIKES)
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(button).to_have_attribute("aria-pressed", "false")
    expect(_reason(page)).to_have_text(f"DSCF3002 {MISS} {NO_AREAS}")
    expect(_cells(page)).to_have_count(0)
    expect(why.get_by_text(BOXES_SAY)).to_have_count(0)
    page.keyboard.press("s")
    round_trip(page)
    expect(button).to_have_attribute("aria-disabled", "true")
    # Still on for the next one that has them.
    _press(page, "Next photo")
    expect(_title(page)).to_have_text(ALONE)
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)


# --- Moving ------------------------------------------------------------------------------


def test_back_next_and_wrap(page: Page) -> None:
    """Next photo skips what is decided, goes on in the next library and round again; Back goes
    back along the visit."""
    first = [_plain(1), _plain(2, decided=True), _soft(3, "DSCF0003.JPG")]
    second = [_soft(4, "DSCF0004.JPG", kind="lookalikes")]
    SoftWorld(page, (a_library(1, "2023"), first), (a_library(2, "2024"), second)).open()
    said = listen(page)
    back = page.get_by_role("button", name="Back")
    next_photo = page.get_by_role("button", name="Next photo")
    meta = _meta(page).first
    expect(back).to_have_attribute("aria-disabled", "true")
    back.press("Enter")
    expect(meta).to_have_text("1 of 4")
    for expected in ("3 of 4", "4 of 4", "1 of 4"):  # round again
        next_photo.press("Enter")
        expect(meta).to_have_text(expected)
        expect(back).not_to_have_attribute("aria-disabled", "true")
    expect(next_photo).to_be_focused()
    until(page, lambda: len(said()) == 3)
    assert said() == [f"3 of 4. {BURST}.", f"4 of 4. {LOOKALIKES}.", f"1 of 4. {ALONE}."]
    for expected in ("4 of 4", "3 of 4", "1 of 4"):
        back.press("Enter")
        expect(meta).to_have_text(expected)
    expect(back).to_have_attribute("aria-disabled", "true")


def test_only_two_are_asked_for(page: Page) -> None:
    """Review Focus 4: the screen asks for two at a time, never more."""
    world = _world(page)
    world.open()
    for _ in range(3):
        _press(page, "Next photo")
        round_trip(page)
    _press(page, "Back")
    round_trip(page)
    mine = [asked for asked in world.asked if not _of_libraries(asked)]
    assert len(mine) >= 4
    assert all("limit=2" in asked.partition("?")[2].split("&") for asked in mine)
    assert all("left_only=" in asked for asked in mine)


def test_up_next(page: Page) -> None:
    """S7: the next soft photo's thumbnail, its name and folder; the library's name for its
    top folder; or nothing."""
    world = _world(page)
    world.open()
    up_next = card_titled(page, "Up next")
    assert texts_of(up_next) == ["Up next", "DSCF3002, in 2024/Trip"]
    expect(up_next.locator("img")).to_have_attribute("src", "/api/photos/3002/thumb")
    expect(up_next.locator("img")).to_have_attribute("alt", "DSCF3002")
    expect(up_next.locator("button, a")).to_have_count(0)

    world.libraries = [a_library(1, "Wedding copy")]
    world.soft = {1: [_plain(1), _soft(2, "DSCF0002.JPG", folder="")]}
    page.reload()
    expect(_meta(page).first).to_have_text("1 of 2")
    assert texts_of(up_next) == ["Up next", "DSCF0002, in Wedding copy"]

    world.libraries = [a_library(1, "2023")]
    world.soft = {1: [_plain(1)]}
    page.reload()
    expect(_meta(page).first).to_have_text("1 of 1")
    assert texts_of(up_next) == ["Up next", "Nothing after this one."]
    expect(up_next.locator("img")).to_have_count(0)


# --- States ------------------------------------------------------------------------------


def _state(page: Page) -> list[str]:
    return texts_of(page.locator("main .card"))


def test_the_soft_states(page: Page) -> None:
    """Sketch V."""
    world = SoftWorld(page, (a_library(1, "2023", sorted=False), [_plain(1)]))
    world.open()
    assert _state(page) == [
        "Not known yet",
        "Not known yet. Culler hasn't finished looking.",
        "Go to Home",
    ]
    expect(page.get_by_role("link", name="Go to Home")).to_have_attribute("href", "#/home")
    expect(page.locator(".hints")).to_be_hidden()
    assert world.asked == []  # a library that isn't sorted isn't asked (S5)
    shoot(page, "soft-not-known")

    world.libraries = [a_library(1, "2023")]
    world.soft = {1: []}
    page.reload()
    expect(_title(page)).to_have_text("No soft photos")
    assert _state(page) == [
        "No soft photos",
        "Culler found no photos that look soft.",
        "Go to Home",
    ]
    expect(page.locator(".hints")).to_be_hidden()
    shoot(page, "soft-none")

    decided = [_plain(1, decided=True), _plain(2, decided=True)]
    world.libraries = [a_library(1, "2023", keep=1094, set_aside=603)]
    world.soft = {1: decided}
    page.reload()
    expect(_title(page)).to_have_text("Every soft photo is decided")
    assert _state(page) == [
        "Every soft photo is decided",
        f"2 soft photos decided. {REASSURE}",
        "Go through them again",
        "Go to the Holding area",
    ]
    link = page.locator("main").get_by_role("link", name="Go to the Holding area")
    expect(link).to_have_attribute("href", "#/holding")
    expect(page.locator(".hints")).to_be_hidden()
    shoot(page, "soft-done")
    page.get_by_role("button", name="Go through them again").click()
    expect(_meta(page).first).to_have_text("1 of 2")
    expect(_big(page)).to_have_attribute("alt", "IMG_1.JPG, soft, kept")
    expect(page.locator("main .pill-mark")).to_have_text("Kept")
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    _press(page, "Next photo")
    expect(_meta(page).first).to_have_text("2 of 2")
    assert all("left_only=false" in asked for asked in world.asked[-2:])

    world.libraries = [a_library(1, "2023", keep=2, set_aside=0)]
    world.soft = {1: [_plain(1, decided=True)]}
    page.reload()
    expect(_title(page)).to_have_text("Every soft photo is decided")
    assert _state(page)[1] == f"1 soft photo decided. {REASSURE}"
    expect(page.get_by_role("button", name="Go through them again")).to_be_visible()
    expect(page.locator("main").get_by_role("link", name="Go to the Holding area")).to_have_count(0)


def test_decided_counts_soft_photos_of_every_library(page: Page) -> None:
    """The finished state counts the soft photos decided, over the libraries shown, not every
    photo kept or set aside."""
    first = (a_library(1, "2023", keep=600, set_aside=300), [_plain(1, decided=True)])
    second = (
        a_library(2, "2024", keep=4, set_aside=0),
        [_plain(n, decided=True) for n in range(2, 1242)],
    )
    SoftWorld(page, first, second).open()
    assert _state(page)[1] == f"1,241 soft photos decided. {REASSURE}"


def test_one_left_again_after_the_finished_state(page: Page) -> None:
    """Every soft photo is decided never stays while the counts say one is left: a photo put
    back elsewhere (its mark taken away) loads again, here."""
    world = SoftWorld(page, (a_library(1, "2023"), [_plain(1, decided=True), _plain(2)]))
    world.soft[1][1]["mark"] = "keep"
    world.open()
    expect(_title(page)).to_have_text("Every soft photo is decided")
    world.soft[1][1]["mark"] = "none"
    # A job that ended elsewhere: the libraries' counts are asked for again.
    world.job = {
        "id": 1, "kind": "update", "library_id": 1, "state": "done", "step": "group",
        "done": 1, "total": 1, "stoppable": False, "result": None, "error": None,
        "unreachable": False,
    }  # fmt: skip
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(_title(page)).to_have_text(ALONE)
    expect(_meta(page).first).to_have_text("2 of 2")


def test_why_words_follow_why(page: Page) -> None:
    """The words follow `why`, whatever `sharpest` says; a sharpest without a thumbnail has no
    picture there, only its words; a pile's photo without a sharpest has the alone words."""
    odd = _soft(1, "DSCF0001.JPG", kind=None, sharpest=_photo(9, "DSCF0009.JPG"))
    blank = _photo(8, "DSCF0008.JPG", has_thumb=False)
    no_thumb = _soft(2, "DSCF0002.JPG", sharpest=blank)
    no_sharpest = {**_soft(3, "DSCF0003.JPG"), "sharpest": None}
    SoftWorld(page, (a_library(1, "2023"), [odd, no_thumb, no_sharpest])).open()
    why = card_titled(page, "Why it looks soft")
    expect(why.locator("p")).to_have_text([WHY_ALONE, BOXES_SAY])
    expect(why.locator("img")).to_have_count(0)
    _press(page, "Next photo")
    expect(_title(page)).to_have_text(BURST)
    expect(why.locator("p").first).to_have_text(
        "DSCF0008, the sharpest of its burst, has far more sharp detail. "
        "This one is probably a miss."
    )
    expect(why.locator(".why-shot")).to_have_count(0)
    _press(page, "Next photo")
    expect(_meta(page).first).to_have_text("3 of 3")
    expect(why.locator("p")).to_have_text([WHY_ALONE, BOXES_SAY])
    expect(why.locator("img")).to_have_count(0)


def test_names_with_html_in_them(page: Page) -> None:
    """C11: a name, a folder and the sharpest's name reach the page as text only."""
    sharpest = _photo(3, f"{HTML}3.JPG", folder=HTML)
    soft = [
        _soft(1, f"{HTML}.JPG", folder=HTML, sharpest=sharpest),
        _soft(2, f"{HTML}2.JPG", folder=HTML, kind=None),
    ]
    SoftWorld(page, (a_library(1, HTML), soft)).open()
    expect(_reason(page)).to_have_text(f"{HTML} {MISS}")
    expect(_big(page)).to_have_attribute("alt", f"{HTML}.JPG, soft")
    why = card_titled(page, "Why it looks soft")
    expect(why.locator("p").first).to_have_text(
        f"{HTML}3, the sharpest of its burst, has far more sharp detail. "
        "This one is probably a miss."
    )
    expect(why.locator("img")).to_have_attribute("alt", f"{HTML}3, the sharpest")
    assert texts_of(card_titled(page, "Up next")) == ["Up next", f"{HTML}2, in {HTML}"]
    expect(page.locator("main img:not([src^='/api/photos/'])")).to_have_count(0)


# --- While an update runs ----------------------------------------------------------------


def test_soft_while_an_update_runs(page: Page) -> None:
    """Question 12: Soft is a screen of its own; Home shows the analysing screen meanwhile."""
    world = _world(page)
    world.job = {
        "id": 1, "kind": "update", "library_id": 1, "state": "running", "step": "analyse",
        "done": 1, "total": 4, "stoppable": True, "result": None, "error": None,
        "unreachable": False,
    }  # fmt: skip
    world.open()
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text(BURST)
    expect(page.locator("main")).not_to_contain_text("Coming soon")
    page.get_by_role("link", name="Home").click()
    expect(heading).to_have_text("Looking through 2023")
    page.go_back()
    expect(heading).to_have_text(BURST)
    expect(_meta(page).first).to_have_text("12 of 310")


# --- Deciding (S8) -----------------------------------------------------------------------

BUSY: Final = {
    "error": {"code": "busy", "message": "Culler is moving files. Try again in a moment."}
}


def _toast(page: Page) -> Locator:
    return page.locator(".toast")


def _watch_motion(page: Page) -> None:
    """Every animation that starts from now on, in `window.moved`: [name, element, duration]."""
    page.evaluate("""() => {
      window.moved = [];
      document.addEventListener("animationstart", ({ animationName, target }) => {
        const where = target.className.baseVal ?? target.className;
        window.moved.push([animationName, where, getComputedStyle(target).animationDuration]);
      });
    }""")


def _moved(page: Page) -> list[list[str]]:
    return list(page.evaluate("window.moved"))


def _slid(page: Page) -> set[str]:
    return {look for name, where, _ in _moved(page) if name == "slide-in" for look in where.split()}


def _frames(page: Page, n: int = 3) -> None:
    """`n` frames have been drawn: whatever a press or a mark started has started by then, and
    anything it sent has been seen by the test."""
    page.evaluate(
        """async (n) => {
          for (let i = 0; i < n; i += 1) await new Promise((done) => requestAnimationFrame(done));
        }""",
        n,
    )
    round_trip(page)


def _mark(photo_id: int, mark: str) -> tuple[str, Json]:
    return ("/api/photos/mark", {"photo_ids": [photo_id], "mark": mark})


def _sent(world: SoftWorld, n: int) -> Callable[[], bool]:
    return lambda: len(world.sent) == n


def _mine(world: SoftWorld) -> list[str]:
    return [asked for asked in world.asked if not _of_libraries(asked)]


def test_keep_anyway_and_set_aside(page: Page) -> None:
    """S8: the button and the key each mark the photo on show, say so, and the next one slides
    in and is announced."""
    world = _world(page)
    world.open()
    _watch_motion(page)
    said = listen(page)
    page.get_by_role("button", name="Keep anyway").click()
    expect(_toast(page)).to_have_text("Kept DSCF2041")
    assert world.sent == [_mark(2041, "keep")]
    expect(_meta(page).first).to_have_text("13 of 310")
    expect(_title(page)).to_have_text(LOOKALIKES)
    expect(_big(page)).to_have_attribute("alt", "DSCF3002.JPG, soft")
    until(page, lambda: "up-next" in _slid(page))
    assert {"pile-photo", "pile-title", "why-soft", "up-next"} <= _slid(page)
    assert "decide" not in _slid(page)
    assert {took for name, _, took in _moved(page) if name == "slide-in"} == {"0.24s"}
    until(page, lambda: len(said()) == 2)  # the toast, then where it is
    assert said() == ["Kept DSCF2041", f"13 of 310. {LOOKALIKES}."]
    expect(page.locator("nav [aria-current=page]")).to_have_accessible_name("Soft 57 left")

    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside DSCF3002")
    assert world.sent[-1] == _mark(3002, "set_aside")
    expect(_meta(page).first).to_have_text("14 of 310")
    expect(_title(page)).to_have_text(ALONE)
    until(page, lambda: len(said()) == 4)
    assert said()[2:] == ["Set aside DSCF3002", f"14 of 310. {ALONE}."]
    expect(page.locator("nav [aria-current=page]")).to_have_accessible_name("Soft 56 left")

    # Back goes to the one set aside, with its mark; Next photo on to the one after it.
    _press(page, "Back")
    expect(_meta(page).first).to_have_text("13 of 310")
    expect(_big(page)).to_have_attribute("alt", "DSCF3002.JPG, soft, set aside")
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Set aside")
    _press(page, "Next photo")
    expect(_meta(page).first).to_have_text("14 of 310")

    page.keyboard.press("p")
    expect(_toast(page)).to_have_text("Kept DSCF4100")
    assert world.sent[-1] == _mark(4100, "keep")
    expect(_meta(page).first).to_have_text("15 of 310")

    # With less motion, the next one is simply there.
    page.emulate_media(reduced_motion="reduce")
    _watch_motion(page)
    page.get_by_role("button", name="Set aside").click()
    expect(_toast(page)).to_have_text("Set aside IMG_5000")
    expect(_meta(page).first).to_have_text("16 of 310")
    _frames(page)  # animations are heard of at the next frames
    assert _slid(page) == set()
    assert len(world.sent) == 4


def test_the_last_soft_photo_decided(page: Page) -> None:
    """With nothing left, the finished state shows (sketch V)."""
    world = SoftWorld(page, (a_library(1, "2023"), [_plain(1), _plain(2)]))
    world.open()
    expect(_meta(page).first).to_have_text("1 of 2")
    page.keyboard.press("p")
    expect(_meta(page).first).to_have_text("2 of 2")
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside IMG_2")
    expect(_title(page)).to_have_text("Every soft photo is decided")
    until(page, lambda: _state(page)[1] == f"2 soft photos decided. {REASSURE}")
    expect(page.locator(".hints")).to_be_hidden()
    expect(page.locator("nav [aria-current=page]")).to_have_accessible_name("Soft 0 left")
    assert world.sent == [_mark(1, "keep"), _mark(2, "set_aside")]
    page.keyboard.press("p")  # nothing on screen to mark
    round_trip(page)
    assert len(world.sent) == 2


def test_one_press_one_mark(page: Page) -> None:
    """U10: a double click, a triple click and a held key are one press each; a key with Ctrl,
    Cmd or Alt is no press at all."""
    world = _world(page)
    world.open()
    page.get_by_role("button", name="Keep anyway").dblclick()
    expect(_toast(page)).to_have_text("Kept DSCF2041")
    expect(_meta(page).first).to_have_text("13 of 310")
    _frames(page)
    assert len(world.sent) == 1
    page.get_by_role("button", name="Set aside").click(click_count=3)
    expect(_toast(page)).to_have_text("Set aside DSCF3002")
    expect(_meta(page).first).to_have_text("14 of 310")
    _frames(page)
    assert len(world.sent) == 2
    for n, key in enumerate(("p", "x"), start=3):
        for _ in range(4):
            page.keyboard.down(key)  # held: the later ones are repeats
        page.keyboard.up(key)
        until(page, _sent(world, n))
        _frames(page)
        assert len(world.sent) == n
    for key in ("Meta+p", "Control+p", "Alt+p", "Control+x", "Meta+x", "Shift+Control+p"):
        page.keyboard.press(key)
    round_trip(page)
    assert len(world.sent) == 4
    assert [body["photo_ids"] for _, body in world.sent] == [[2041], [3002], [4100], [5000]]


def test_refusals(page: Page, problems: list[str]) -> None:
    """S8, Review Focus 3: a photo gone since (held, here) says so and the same place loads
    again, without it; busy says the server's words and nothing moves; no other mark is sent."""
    world = _world(page)
    world.open()
    expect(_meta(page).first).to_have_text("12 of 310")
    world.soft[2] = [one for one in world.soft[2] if one["id"] != 2041]
    before = len(_mine(world))
    page.get_by_role("button", name="Keep anyway").click()
    expect(_toast(page)).to_have_text("This photo isn't here any more.")
    until(page, lambda: len(_mine(world)) > before)
    assert _mine(world)[before] == "2?left_only=true&limit=2"  # the same place
    expect(_meta(page).first).to_have_text("12 of 309")
    expect(_big(page)).to_have_attribute("alt", "DSCF3002.JPG, soft")
    round_trip(page)
    assert world.sent == [_mark(2041, "keep")]
    assert world.mark_of(3002) == "none"

    world.refusals = [(409, BUSY)]
    before = len(_mine(world))
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Culler is moving files. Try again in a moment.")
    round_trip(page)
    assert len(_mine(world)) == before  # nothing moves
    expect(_meta(page).first).to_have_text("12 of 309")
    assert world.sent[-1] == _mark(3002, "set_aside")
    assert len(world.sent) == 2
    assert world.mark_of(3002) == "none"

    world.refusals = [(404, NOT_FOUND)]
    before = len(_mine(world))
    page.keyboard.press("p")
    expect(_toast(page)).to_have_text("This photo isn't here any more.")
    until(page, lambda: len(_mine(world)) > before)
    expect(_meta(page).first).to_have_text("12 of 309")
    round_trip(page)
    assert len(world.sent) == 3
    only_failed_requests(problems)


def test_decide_card_hit_targets(page: Page) -> None:
    _world(page).open()
    decide = card_titled(page, "Decide")
    buttons = decide.get_by_role("button")
    expect(buttons).to_have_text(["Keep anyway", "Set aside", "", "", "", "", "", "Clear mark"])
    expect(decide.locator(".btn-primary")).to_have_count(0)
    for button in buttons.all():
        box = button.bounding_box()
        assert box is not None
        assert box["height"] >= 40
    expect(decide.locator(".reassure")).to_have_text(REASSURE)
    lowest = max(b.bounding_box()["y"] for b in buttons.all())  # type: ignore[index]
    assert decide.locator(".reassure").bounding_box()["y"] > lowest  # type: ignore[index]


# --- Screenshots -------------------------------------------------------------------------


def _settled(page: Page, photo_id: int | None) -> None:
    """The photo's preview and every small picture are in, the sharp areas drawn if on, the
    toast gone and nothing moves any more."""
    if photo_id is not None:
        expect(_big(page)).to_have_attribute("src", f"/api/photos/{photo_id}/preview")
        if _sharp(page).get_attribute("aria-pressed") == "true":
            expect(_cells(page)).to_have_count(24)
    loaded = """() => [...document.querySelectorAll("main img")]
      .every((img) => img.complete && img.naturalWidth > 0)"""
    until(page, lambda: bool(page.evaluate(loaded)))
    expect(_toast(page)).to_have_count(0, timeout=10_000)
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)


def test_screenshots_of_soft(page: Page, problems: list[str]) -> None:
    """Every state of the screen, with the focus on a control reached with Tab. With
    CULLER_SHOTS set: 9 states, light and dark, 1440 and 1024 px wide."""
    world = _world(page)
    world.open()
    _settled(page, 2041)
    _tab_to(page, page.get_by_role("button", name="Keep anyway"))
    shoot(page, "soft-pile")

    _press(page, "Next photo")
    expect(_title(page)).to_have_text(LOOKALIKES)
    _settled(page, 3002)  # two presses within half a second are one (U10)
    _press(page, "Next photo")
    expect(_title(page)).to_have_text(ALONE)
    _settled(page, 4100)
    _tab_to(page, page.get_by_role("button", name="Set aside"))
    shoot(page, "soft-alone")

    _press(page, "Back")
    _settled(page, 3002)
    _press(page, "Back")
    expect(_title(page)).to_have_text(BURST)
    page.keyboard.press("s")
    expect(_sharp(page)).to_have_attribute("aria-pressed", "false")
    _settled(page, 2041)
    _tab_to(page, _sharp(page))
    shoot(page, "soft-sharp-off")

    page.keyboard.press("s")
    page.get_by_role("button", name="Keep anyway").click()
    expect(_meta(page).first).to_have_text("13 of 310")
    _press(page, "Back")
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Kept")
    _settled(page, 2041)
    _tab_to(page, page.get_by_role("button", name="Next photo"))
    shoot(page, "soft-kept")

    reference = _reference_world()  # nothing marked since
    world.libraries = [row for row, _ in reference]
    world.soft = {row["id"]: soft for row, soft in reference}
    world.tiles[2041] = None
    page.reload()
    expect(_reason(page)).to_have_text(f"DSCF2041 {MISS} {NO_AREAS}")
    _settled(page, 2041)
    _tab_to(page, _sharp(page))
    shoot(page, "soft-no-sharp-areas")

    world.libraries = [a_library(1, "2023", sorted=False)]
    world.soft = {1: [_plain(1)]}
    page.reload()
    expect(_title(page)).to_have_text("Not known yet")
    _settled(page, None)
    _tab_to(page, page.get_by_role("link", name="Go to Home"))
    shoot(page, "soft-not-known")

    world.libraries = [a_library(1, "2023")]
    world.soft = {1: []}
    page.reload()
    expect(_title(page)).to_have_text("No soft photos")
    _settled(page, None)
    _tab_to(page, page.get_by_role("link", name="Go to Home"))
    shoot(page, "soft-none")

    world.libraries = [a_library(1, "2023", keep=1094, set_aside=603)]
    world.soft = {1: [_plain(n, decided=True) for n in range(1, 311)]}
    page.reload()
    expect(_title(page)).to_have_text("Every soft photo is decided")
    _settled(page, None)
    _tab_to(page, page.locator("main").get_by_role("link", name="Go to the Holding area"))
    shoot(page, "soft-all-decided")

    world.libraries = [a_library(1, "2023")]
    world.soft = {1: [_plain(n) for n in range(1, 1241)]}
    page.reload()
    pill = page.locator("nav [aria-current=page]")
    expect(pill).to_have_accessible_name("Soft 1,240 left")
    _settled(page, 1)
    _tab_to(page, pill)
    shoot(page, "soft-top-bar")
    assert problems == []
