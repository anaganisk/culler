"""The Bursts screen: one pile at a time, looking and deciding, with answers made up by the
test. A real library is in test_bursts_real.py."""

from __future__ import annotations

import copy
import os
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from tests.browser.helpers import (
    a_library,
    answer_rate,
    only_failed_requests,
    picture,
    round_trip,
    until,
)
from tests.browser.shots import SCHEMES, SIZES, shoot
from tests.browser.test_home import _card, _css_of, _job, _listen, _rgb, _texts
from tests.browser.test_shell import PAIRS, STICKS_OUT, _luminance

pytestmark = pytest.mark.browser

Json = dict[str, Any]
HINTS: Final = (
    "Shortcuts: P keep, X set aside, U clear, 1\N{EN DASH}5 stars, A keep our pick, S sharp areas"
)
LINE: Final = "Three shots in just over a second. Keep a favourite and set the others aside."
DAY: Final = "2024-11-02"
SORRY: Final = {
    "error": {"code": "unexpected", "message": "Something went wrong in Culler. Try again."}
}
HTML: Final = "<img src=x onerror=\"console.error('run')\">"


# --- Made-up answers ---------------------------------------------------------------------


def _photo(
    photo_id: int,
    name: str,
    taken: str | None = None,
    *,
    mark: str = "none",
    note: str = "Just as sharp",
    line: str = "is about as sharp as the sharpest.",
    **changes: object,
) -> Json:
    """A photo as a pile has it (B1)."""
    return {
        "id": photo_id,
        "name": name,
        "folder": "2024/11",
        "mark": mark,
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
        "score": 0.5,
        "sharpness": 100.0,
        "highlights": 0.0,
        "shadows": 0.0,
        "note": note,
        "line": line,
        **changes,
    }


def _pile(pile_id: int, kind: str, *photos: Json) -> Json:
    """Our pick is the first."""
    return {"id": pile_id, "kind": kind, "pick_photo_id": photos[0]["id"], "photos": list(photos)}


def _plain(pile_id: int, *, hour: int = 9, decided: bool = False, kind: str = "burst") -> Json:
    """A pile of two, taken at `hour` o'clock."""
    mark = "keep" if decided else "none"
    other = "set_aside" if decided else "none"
    first = 10_000 + pile_id * 10
    return _pile(
        pile_id,
        kind,
        _photo(first, f"IMG_{first}.JPG", f"{DAY} {hour:02}:00:00", mark=mark, note="Our pick"),
        _photo(first + 1, f"IMG_{first + 1}.JPG", f"{DAY} {hour:02}:00:01", mark=other),
    )


# The pile of the reference layout (docs/DESIGN.md §6), best first as the server has it.
PICK: Final = 2042


def _reference(pile_id: int = 155, **marks: str) -> Json:
    """`marks` by short name, such as `_2043="set_aside"`."""

    def mark(short: int) -> str:
        return marks.get(f"_{short}", "none")

    return _pile(
        pile_id,
        "burst",
        _photo(2042, "DSCF2042.JPG", f"{DAY} 07:42:13.250", mark=mark(2042), note="Our pick",
               line="is the sharpest of the three, with no blown highlights."),
        _photo(2041, "DSCF2041.JPG", f"{DAY} 07:42:14.100", mark=mark(2041), note="A hair softer",
               line="is a hair softer than the sharpest.", camera="Fujifilm X100V",
               width=None, height=None),
        _photo(2043, "DSCF2043.JPG", f"{DAY} 07:42:14.400", mark=mark(2043),
               note="Blurry, probably a miss", line="is blurry, probably a miss."),
    )  # fmt: skip


def _burst_of_four(pile_id: int = 156) -> Json:
    return _pile(
        pile_id,
        "burst",
        *[_photo(2050 + n, f"DSCF{2050 + n}.JPG", f"{DAY} 07:45:0{n}") for n in range(4)],
    )


def _evening(pile_id: int = 157) -> Json:
    return _pile(
        pile_id,
        "lookalikes",
        *[_photo(3000 + n, f"Beach {n}.jpg", f"{DAY} 18:2{n}:00") for n in range(3)],
    )


def _reference_world() -> list[tuple[Json, list[Json]]]:
    """Two libraries, 212 piles. All of the first and 54 of the second are decided, so the first
    pile left is the 55th of the second: pile 155 of 212, with 58 left (B3)."""
    first = a_library(1, "2023", keep=600, set_aside=300, set_aside_bytes=10_400_000_000)
    second = a_library(2, "Wedding copy", keep=494, set_aside=303, set_aside_bytes=11_000_000_000)
    old = [_plain(n, decided=True) for n in range(1, 101)]
    wedding = [
        *[_plain(n, decided=True) for n in range(101, 155)],
        _reference(),
        _burst_of_four(),
        _evening(),
        *[_plain(n) for n in range(158, 213)],
    ]
    return [(first, old), (second, wedding)]


class PileWorld:
    """What the server says about libraries, piles and photos, until the test changes it."""

    def __init__(self, page: Page, *libraries: tuple[Json, list[Json]]) -> None:
        self.page = page
        self.libraries = [row for row, _ in libraries]
        self.piles = {row["id"]: piles for row, piles in libraries}
        self.asked: list[str] = []  # the piles asked for, as "{library}?{query}"
        self.previews: list[int] = []  # the photos whose preview was asked for, in turn
        # Answers before the picture: JSON, or bytes as a JPEG
        self.preview_plan: dict[int, list[tuple[int, Json | bytes]]] = {}
        self.holding = False  # previews wait until `release`
        self.held: list[Route] = []
        self.no_thumb: set[int] = set()
        self.files: dict[int, list[Json]] = {}
        self.tiles: dict[int, list[float] | None] = {}  # sharp_tiles, else made up from the id
        self.portrait: set[int] = set()  # photos whose pictures stand upright
        self.details_fail: set[int] = set()  # GET /api/photos/{id} answers 500 for these
        self.holding_details = False  # GET /api/photos/{id} waits until `release_details`
        self.held_details: list[Route] = []
        page.clock.set_fixed_time(datetime(2024, 12, 1, 10, 0))  # 2024 is this year
        page.route("**/api/libraries", self._libraries)
        page.route(re.compile(r"/api/libraries/\d+/piles\?"), self._piles)
        page.route(re.compile(r"/api/libraries/\d+/copies\?"), self._copies)
        page.route(re.compile(r"/api/libraries/\d+/soft\?"), self._soft)
        page.route(re.compile(r"/api/photos/\d+$"), self._photo)
        page.route(re.compile(r"/api/photos/\d+/thumb$"), self._thumb)
        page.route(re.compile(r"/api/photos/\d+/preview$"), self._preview)
        # GET /api/photos/{id}/full (F1): the photos asked for, and the size of each picture,
        # 3000 x 2000 (upright for a portrait photo) unless `full_sizes` says otherwise
        self.fulls: list[int] = []
        self.full_sizes: dict[int, tuple[int, int]] = {}
        page.route(re.compile(r"/api/photos/\d+/full$"), self._full)
        self.job: Json | None = None
        page.route("**/api/job", lambda route: route.fulfill(json={"job": self.job}))
        self.sent: list[tuple[str, Json]] = []  # marks: ("mark" or "keep-pick {id}", body)
        self.refusals: list[tuple[int, Json]] = []  # answers to the next marks, before any is made
        page.route("**/api/photos/mark", self._mark)
        page.route("**/api/photos/rate", self._rate)
        page.route(re.compile(r"/api/piles/\d+/keep-pick$"), self._keep_pick)
        self.holding_marks = False  # marks wait, unmade, until `release_marks`
        self.held_marks: list[Route] = []
        self.holding_piles = False  # piles answered as they are now, but at `release_piles`
        self.held_piles: list[tuple[Route, Json]] = []

    def open(self, screen: str = "bursts") -> None:
        self.page.goto(f"/#/{screen}")
        shown = "main h1" if screen == "home" else "main h1:not(.visually-hidden)"
        expect(self.page.locator(shown)).to_have_count(1)

    def photo(self, photo_id: int) -> Json:
        return next(
            photo
            for piles in self.piles.values()
            for pile in piles
            for photo in pile["photos"]
            if photo["id"] == photo_id
        )

    def _libraries(self, route: Route) -> None:
        route.fulfill(json={"libraries": self.libraries})

    def _piles(self, route: Route) -> None:
        url = urlparse(route.request.url)
        library_id = int(url.path.split("/")[3])
        self.asked.append(f"{library_id}?{url.query}")
        asked = {name: values[0] for name, values in parse_qs(url.query).items()}
        if asked.get("after") == "0":  # as the server: an id is 1 or more
            invalid = {"error": {"code": "invalid", "message": "Culler didn't understand that."}}
            route.fulfill(status=422, json=invalid)
            return
        kind = asked.get("kind")
        after = int(asked.get("after", "0"))
        left_only = asked.get("left_only") == "true"
        piles = [p for p in self.piles[library_id] if kind is None or p["kind"] == kind]
        rows = [
            {**pile, "left": any(p["mark"] == "none" for p in pile["photos"]), "place": n + 1}
            for n, pile in enumerate(piles)
        ]
        chosen = [r for r in rows if r["id"] > after and (r["left"] or not left_only)]
        limit = int(asked["limit"])
        page = chosen[:limit]
        answer = {
            "piles": copy.deepcopy(page),  # as they are now, even if answered later
            "next": page[-1]["id"] if len(chosen) > limit else None,
            "total": len(rows),
            "left": sum(r["left"] for r in rows),
        }
        if self.holding_piles and kind is None:  # the screen's, not Home's
            self.held_piles.append((route, answer))
        else:
            route.fulfill(json=answer)

    def _copies(self, route: Route) -> None:
        route.fulfill(json={"sets": [], "next": None, "total": 0, "left": 0, "bytes_back": 0})

    def _soft(self, route: Route) -> None:
        route.fulfill(json={"soft": [], "next": None, "total": 0, "left": 0})

    def _photo(self, route: Route) -> None:
        if self.holding_details:
            self.held_details.append(route)
        else:
            self._answer_photo(route)

    def release_details(self) -> None:
        """The photos held so far are answered, as they are now."""
        self.holding_details = False
        while self.held_details:
            self._answer_photo(self.held_details.pop(0))

    def _answer_photo(self, route: Route) -> None:
        if int(route.request.url.rsplit("/", 1)[1]) in self.details_fail:
            route.fulfill(status=500, json=SORRY)
            return
        photo = self._find(int(route.request.url.rsplit("/", 1)[1]))
        if photo is None:
            route.fulfill(status=404, json=NOT_FOUND)
            return
        stem = photo["name"].rsplit(".", 1)[0]
        files = self.files.get(photo["id"]) or [
            {"rel_path": f"{stem}.JPG", "role": "jpeg", "size": 7_600_000},
            {"rel_path": f"{stem}.xmp", "role": "xmp", "size": 400_000},
            {"rel_path": f"{stem}.RAF", "role": "raw", "size": 40_000_000},
        ]
        route.fulfill(
            json={**photo, "files": files, "noise": None, "sharp_tiles": self._tiles(photo["id"])},
        )

    def _tiles(self, photo_id: int) -> list[float] | None:
        if photo_id in self.tiles:
            return self.tiles[photo_id]
        return [float((photo_id * 7 + n * 13) % 50) for n in range(24)]

    def _size(self, photo_id: int, long: int) -> tuple[int, int]:
        short = long * 2 // 3
        return (short, long) if photo_id in self.portrait else (long, short)

    def _thumb(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        if photo in self.no_thumb:
            nothing = {"error": {"code": "no_picture", "message": "There is no picture."}}
            route.fulfill(status=404, json=nothing)
        else:
            route.fulfill(body=picture(photo, *self._size(photo, 300)), content_type="image/jpeg")

    def _preview(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        self.previews.append(photo)
        plan = self.preview_plan.get(photo)
        if plan:
            status, answer = plan.pop(0)
            if isinstance(answer, bytes):
                route.fulfill(status=status, body=answer, content_type="image/jpeg")
            else:
                route.fulfill(status=status, json=answer)
        elif self.holding:
            self.held.append(route)
        else:
            route.fulfill(body=picture(photo, *self._size(photo, 600)), content_type="image/jpeg")

    def _full(self, route: Route) -> None:
        """routes_read.full: a made-up picture, sent as the server sends it; 404 for a photo it
        doesn't know, 422 for an id out of range."""
        photo = int(route.request.url.split("/")[-2])
        if photo < 1:
            invalid = {"error": {"code": "invalid", "message": "Culler didn't understand that."}}
            route.fulfill(status=422, json=invalid)
            return
        if self._find(photo) is None:
            route.fulfill(status=404, json=NOT_FOUND)
            return
        self.fulls.append(photo)
        width, height = self.full_sizes.get(photo) or self._size(photo, 3000)
        route.fulfill(
            body=picture(photo, width, height),
            content_type="image/jpeg",
            headers={"Cache-Control": "private, no-cache"},
        )

    def _set(self, photo_id: int, mark: str) -> None:
        """Marks a photo, and counts it in its library as GET /api/libraries does."""
        for library in self.libraries:
            for pile in self.piles[library["id"]]:
                for photo in pile["photos"]:
                    if photo["id"] != photo_id:
                        continue
                    for was, sign in ((photo["mark"], -1), (mark, 1)):
                        if was != "none":
                            library[was] = library[was] + sign
                    photo["mark"] = mark

    def _refused(self, route: Route) -> bool:
        if not self.refusals:
            return False
        status, answer = self.refusals.pop(0)
        route.fulfill(status=status, json=answer)
        return True

    def _find(self, photo_id: int) -> Json | None:
        found = (p for piles in self.piles.values() for pile in piles for p in pile["photos"])
        return next((photo for photo in found if photo["id"] == photo_id), None)

    def _mark(self, route: Route) -> None:
        body: Json = route.request.post_data_json or {}
        self.sent.append(("mark", body))
        if self.holding_marks:
            self.held_marks.append(route)
        else:
            self._make_mark(route, body)

    def _make_mark(self, route: Route, body: Json) -> None:
        """As the server: all of them or, if one isn't there, none (catalog/marks.py)."""
        if self._refused(route):
            return
        if any(self._find(photo_id) is None for photo_id in body["photo_ids"]):
            route.fulfill(status=404, json=NOT_FOUND)
            return
        for photo_id in body["photo_ids"]:
            self._set(photo_id, body["mark"])
        route.fulfill(json={"changed": len(body["photo_ids"])})

    def _rate(self, route: Route) -> None:
        """Stars, as the server gives them (helpers.answer_rate); `refusals` first."""
        self.sent.append(("rate", route.request.post_data_json or {}))
        if not self._refused(route):
            answer_rate(route, self._find)

    def _keep_pick(self, route: Route) -> None:
        body: Json = route.request.post_data_json or {}
        pile_id = int(route.request.url.split("/")[-2])
        self.sent.append((f"keep-pick {pile_id}", body))
        if self.holding_marks:
            self.held_marks.append(route)
        else:
            self._make_keep_pick(route, pile_id, body)

    def _make_keep_pick(self, route: Route, pile_id: int, body: Json) -> None:
        """As the server: refused, with nothing marked, if the pile isn't the one the page
        showed, or if our pick was set aside (catalog/marks.py keep_pick)."""
        if self._refused(route):
            return
        pile = next((p for piles in self.piles.values() for p in piles if p["id"] == pile_id), None)
        ids = sorted(p["id"] for p in pile["photos"]) if pile else []
        if (
            pile is None
            or body["pick_photo_id"] != pile["pick_photo_id"]
            or sorted(body["photo_ids"]) != ids
        ):
            route.fulfill(status=409, json=PILE_CHANGED)
            return
        marks = {p["id"]: p["mark"] for p in pile["photos"]}
        if marks[pile["pick_photo_id"]] == "set_aside":
            route.fulfill(status=409, json=PICK_SET_ASIDE)
            return
        unmarked = [p["id"] for p in pile["photos"] if p["mark"] == "none"]
        kept = [i for i in unmarked if i == pile["pick_photo_id"]]
        aside = [i for i in unmarked if i != pile["pick_photo_id"]]
        for photo_id in kept:
            self._set(photo_id, "keep")
        for photo_id in aside:
            self._set(photo_id, "set_aside")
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
                self._make_keep_pick(route, int(route.request.url.split("/")[-2]), body)

    def release_piles(self) -> None:
        """The piles held so far are answered, as they were when they were asked for."""
        self.holding_piles = False
        while self.held_piles:
            route, answer = self.held_piles.pop(0)
            route.fulfill(json=answer)

    def photos_of(self, pile_id: int) -> list[Json]:
        """The photos of a pile, as they are now."""
        pile = next(p for piles in self.piles.values() for p in piles if p["id"] == pile_id)
        photos: list[Json] = pile["photos"]
        return photos

    def release(self) -> None:
        self.holding = False
        while self.held:
            route = self.held.pop(0)
            photo = int(route.request.url.split("/")[-2])
            route.fulfill(body=picture(photo, *self._size(photo, 600)), content_type="image/jpeg")


def _world(page: Page) -> PileWorld:
    return PileWorld(page, *_reference_world())


def _title(page: Page) -> Locator:
    return page.locator("main h1")


def _shots(page: Page) -> Locator:
    return page.locator("main .pile-shot")


def _labels(page: Page) -> list[str | None]:
    """What each shot's button is called: one name, what it shows first (C11)."""
    return [shot.get_attribute("aria-label") for shot in _shots(page).all()]


def _per_row(page: Page) -> int:
    """How many shots stand in the first row of the shots card."""
    tops = _shots(page).evaluate_all("(shots) => shots.map((s) => s.getBoundingClientRect().top)")
    return sum(1 for top in tops if abs(top - tops[0]) < 1)


SHORT_HINTS: Final = "P keep · X set aside · U clear · 1\N{EN DASH}5 stars · A our pick · S sharp"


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


def _shot(page: Page, short: str) -> Locator:
    return _shots(page).filter(has=page.locator(".pile-shot-name", has_text=short))


def _big(page: Page) -> Locator:
    return page.locator("main .pile-photo .photo-frame img")


def _reason(page: Page) -> Locator:
    return page.locator("main .pile-photo .reason")


def _token(page: Page, name: str) -> str:
    value = page.evaluate(f"getComputedStyle(document.body).getPropertyValue('--{name}')")
    return _rgb(str(value))


def _press(page: Page, name: str) -> None:
    """By keyboard: two clicks on one spot within half a second are one press (U10)."""
    page.get_by_role("button", name=name, exact=True).press("Enter")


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


def _motion(page: Page, name: str, look: str) -> set[str]:
    """How long the animations `name` of elements with the class `look` took."""
    return {took for was, where, took in _moved(page) if was == name and look in where.split()}


def _shown(page: Page, locator: Locator) -> None:
    until(page, lambda: bool(locator.evaluate("(img) => img.complete && img.naturalWidth > 0")))


# --- Layout ------------------------------------------------------------------------------

BOXES: Final = """() => [...document.querySelectorAll("main > section")].map((card) => {
  const { left, top, right, bottom } = card.getBoundingClientRect();
  const name = card.querySelector("h1, h2").textContent;
  return [name, ...[left, top, right, bottom].map(Math.round)];
})"""
NAMES: Final = [
    "The photo on show",
    "Burst of 3 at 7:42am",
    "The three shots",
    "Decide",
    "Over the hill",
    "So far",
    "About this shot",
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


def test_the_reference_layout(page: Page) -> None:
    """B12, at the three widths of docs/DESIGN.md §6."""
    _world(page).open()
    photo, title, shots, decide, progress, so_far, about, up_next = _boxes(page).values()
    # Wide: the photo 7 columns by 3 rows, the right column of three, the bottom row 4 3 3 2.
    assert photo[0] == 22 and _near(photo[1], title[1])
    for card in (title, shots, decide):
        assert _near(card[0], photo[2] + 14) and card[2] == 1418
    assert title[3] < shots[1] < shots[3] < decide[1] and _near(photo[3], decide[3])
    bottom = (progress, so_far, about, up_next)
    assert {card[1] for card in bottom} == {photo[3] + 14}
    widths = [card[2] - card[0] for card in bottom]
    column = (1396 - 11 * 14) / 12
    assert widths == pytest.approx([4 * column + 42, 3 * column + 28, 3 * column + 28,
                                    2 * column + 14], abs=1)  # fmt: skip
    assert progress[0] == 22 and up_next[2] == 1418
    scrolls = "document.documentElement.scrollHeight > innerHeight"
    assert page.evaluate(scrolls) is False
    assert max(card[3] for card in bottom) <= 900 - 20
    assert page.evaluate(STICKS_OUT) == []

    assert _per_row(page) == 3
    assert _hints_seen(page) == SHORT_HINTS  # the long line doesn't fit beside "Keys" (K15)
    assert _bar_is_one_row(page)

    page.set_viewport_size({"width": 1024, "height": 768})
    # Below 1280 the shorter line doesn't fit one row with U and 1-5 in it (K15): the bar keeps
    # only the keys behind "Keys" (6e Task 5), and stays one row; two shots a row.
    assert _hints_seen(page) == ""
    expect(page.locator(".hints b:visible")).to_have_count(0)
    expect(page.locator(".hints-short")).to_have_text(SHORT_HINTS)
    assert _bar_is_one_row(page)
    assert _per_row(page) == 2
    photo, title, shots, decide, progress, so_far, about, up_next = _boxes(page).values()
    assert (photo[0], photo[2]) == (22, 1002)
    assert _near(title[1], shots[1]) and _near(shots[1], decide[1]) and title[1] > photo[3]
    assert title[0] == 22 and decide[2] == 1002 and _near(title[2] + 14, shots[0])
    assert _near(progress[1], so_far[1]) and _near(about[1], up_next[1])
    assert about[1] > progress[3] and progress[1] > decide[3]
    assert (progress[0], so_far[2], about[0], up_next[2]) == (22, 1002, 22, 1002)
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


@pytest.mark.parametrize("width", [1279, 1024])
def test_the_top_bar_stays_one_row(page: Page, width: int) -> None:
    """User's choice (18 Dec): below 1280 the top bar is one row. Bursts' shorter line doesn't
    fit it beside "Keys", so only the pill shows there (K15)."""
    _world(page).open()
    page.set_viewport_size({"width": width, "height": 800})
    assert _hints_seen(page) == ""
    assert _bar_is_one_row(page)
    assert page.evaluate(STICKS_OUT) == []
    fits = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    assert page.evaluate(fits)


def test_the_first_pile_left_and_its_words(page: Page) -> None:
    world = _world(page)
    world.open()
    meta = page.locator("main .pile-meta span")
    expect(meta).to_have_text(["Pile 155 of 212", "Saturday, 2 Nov"])
    expect(_title(page)).to_have_text("Burst of 3 at 7:42am")
    title = _card(page, "Burst of 3 at 7:42am")
    expect(title.locator("p:not(.pile-meta)")).to_have_text(LINE)
    expect(page.locator("nav [aria-current=page]")).to_have_text("Bursts 58 left")
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    expect(page.locator(".hints-long b")).to_have_text(["P", "X", "U", "1\N{EN DASH}5", "A", "S"])
    assert _texts(_card(page, "So far")) == [
        "So far", "Kept", "1,094", "Set aside", "603", "Space back", "21.4 GB",
    ]  # fmt: skip
    assert _texts(_card(page, "Over the hill")) == [
        "Over the hill",
        "73% done. Mostly quick calls from here.",
    ]
    about = _card(page, "About this shot")
    expect(about).to_contain_text("RAW + JPEG, 48 MB")
    assert _texts(about) == [
        "About this shot",
        "Fujifilm X-T5",
        "Taken at 7:42:13am",
        "6,240 \N{MULTIPLICATION SIGN} 4,160 pixels",
        "RAW + JPEG, 48 MB",
    ]
    up_next = _card(page, "Up next")
    assert _texts(up_next) == ["Up next", "Burst of 4, morning"]
    expect(up_next.locator("img")).to_have_count(2)
    assert [img.get_attribute("src") for img in up_next.locator("img").all()] == [
        "/api/photos/2050/thumb",
        "/api/photos/2051/thumb",
    ]
    expect(_reason(page)).to_have_text(
        "DSCF2042 is the sharpest of the three, with no blown highlights."
    )
    expect(page.locator("main .pile-photo .pill-pick")).to_have_text("Our pick")
    expect(page.get_by_role("button", name="Keep our pick, set the rest aside")).to_be_visible()
    expect(page.get_by_text("Nothing is deleted until you say so.")).to_be_visible()
    # The first library has nothing left: it is asked, then the second.
    mine = [asked for asked in world.asked if "kind=" not in asked]
    assert mine[:2] == ["1?left_only=true&limit=2", "2?left_only=true&limit=2"]
    shoot(page, "bursts")


def test_the_cards_are_sections_with_headings(page: Page) -> None:
    _world(page).open()
    expect(page.locator("main > section")).to_have_count(8)
    expect(page.locator("main > section > h1")).to_have_count(1)
    expect(page.locator("main > section h2")).to_have_count(7)


# --- The shots ---------------------------------------------------------------------------


def test_shots_and_captions(page: Page) -> None:
    world = _world(page)
    world.open()
    expect(_shots(page).locator(".pile-shot-name")).to_have_text(["2042", "2041", "2043"])
    expect(_shots(page).locator(".pile-shot-note")).to_have_text(
        ["Our pick", "A hair softer", "Blurry, probably a miss"]
    )
    pick = _shot(page, "2042").locator(".pile-shot-frame")
    assert [_css_of(pick, f"outline-{n}") for n in ("style", "width", "offset")] == [
        "solid", "3px", "2px",
    ]  # fmt: skip
    assert _css_of(pick, "outline-color") == _token(page, "keep")
    pick_note = _shot(page, "2042").locator(".pile-shot-note")
    assert _css_of(pick_note, "color") == _token(page, "keep-text")
    for short in ("2042", "2041", "2043"):
        assert int(_css_of(_shot(page, short).locator(".pile-shot-name"), "font-weight")) >= 700
    for short in ("2041", "2043"):  # a suggestion is no decision
        shot = _shot(page, short)
        assert _css_of(shot.locator(".pile-shot-frame"), "opacity") == "1"
        assert _css_of(shot.locator(".pile-shot-note"), "color") == _token(page, "muted")
        assert _css_of(shot.locator(".pile-shot-frame"), "outline-style") == "none"
        assert "line-through" not in _css_of(shot, "text-decoration-line")
    for img in _shots(page).locator("img").all():
        expect(img).to_have_attribute("src", re.compile(r"/thumb$"))
    assert _labels(page) == [
        "2042, Our pick, DSCF2042",
        "2041, A hair softer, DSCF2041",
        "2043, Blurry, probably a miss, DSCF2043",
    ]
    # One name each, said once: the picture inside says nothing of its own.
    assert [img.get_attribute("alt") for img in _shots(page).locator("img").all()] == [""] * 3
    for name in (
        "2042, Our pick, DSCF2042",
        "2041, A hair softer, DSCF2041",
        "2043, Blurry, probably a miss, DSCF2043",
    ):
        expect(page.get_by_role("button", name=name, exact=True)).to_have_count(1)
    expect(page.locator("main .shot-badge")).to_have_count(0)

    world.piles[2][54] = _reference(_2041="keep", _2043="set_aside")
    page.reload()
    expect(_shot(page, "2043").locator(".pile-shot-frame")).to_have_css("opacity", "0.55")
    aside = _shot(page, "2043")
    assert _css_of(aside.locator(".pile-shot-name"), "text-decoration-line") == "line-through"
    assert _css_of(aside.locator(".pile-shot-note"), "color") == _token(page, "set-aside")
    expect(aside.locator(".pile-shot-note")).to_have_text("Blurry, probably a miss")
    kept = _shot(page, "2041")
    expect(kept.locator(".shot-badge")).to_be_visible()
    assert _css_of(kept.locator(".shot-badge"), "background-color") == _token(page, "keep")
    assert _css_of(kept.locator(".pile-shot-frame"), "opacity") == "1"
    expect(page.locator("main .shot-badge")).to_have_count(1)
    assert _labels(page) == [
        "2042, Our pick, DSCF2042",
        "2041, A hair softer, DSCF2041, kept",
        "2043, Blurry, probably a miss, DSCF2043, set aside",
    ]
    shoot(page, "bursts-marks")


def test_choosing_a_shot(page: Page) -> None:
    _world(page).open()

    def pressed() -> list[str | None]:
        return [shot.get_attribute("aria-pressed") for shot in _shots(page).all()]

    assert pressed() == ["true", "false", "false"]
    bar = _shot(page, "2042").locator(".pile-shot-bar")
    assert _css_of(bar, "background-color") == _token(page, "ink")
    assert _css_of(bar, "height") == "3px"
    assert _css_of(_shot(page, "2041").locator(".pile-shot-bar"), "background-color") in (
        "rgba(0, 0, 0, 0)",
        "transparent",
    )

    _shot(page, "2041").click()
    expect(_big(page)).to_have_attribute("alt", "DSCF2041")
    expect(_big(page)).to_have_attribute("src", re.compile(r"/api/photos/2041/(thumb|preview)$"))
    assert pressed() == ["false", "true", "false"]
    expect(_reason(page)).to_have_text("DSCF2041 is a hair softer than the sharpest.")
    expect(page.locator("main .pile-photo .pill-pick")).to_have_count(0)
    about = _card(page, "About this shot")
    expect(about).to_contain_text("RAW + JPEG, 48 MB")
    assert _texts(about) == [
        "About this shot",
        "Fujifilm X100V",
        "Taken at 7:42:14am",  # no pixels: the size isn't known
        "RAW + JPEG, 48 MB",
    ]

    page.keyboard.press("Tab")
    expect(_shot(page, "2043")).to_be_focused()
    outline = [_css_of(_shot(page, "2043"), f"outline-{n}") for n in ("width", "offset")]
    assert outline == ["2px", "2px"]
    page.keyboard.press("Enter")
    expect(_reason(page)).to_have_text("DSCF2043 is blurry, probably a miss.")
    assert pressed() == ["false", "false", "true"]
    expect(_shot(page, "2043")).to_be_focused()  # drawn again, the focus stays
    shoot(page, "bursts-focus")

    _shot(page, "2042").click()
    expect(page.locator("main .pile-photo .pill-pick")).to_have_text("Our pick")
    expect(_big(page)).to_have_attribute("alt", "DSCF2042, our pick")
    assert _css_of(_big(page), "opacity") == "1"


def test_the_mark_pill(page: Page) -> None:
    """Sketch C: once the user has decided, top right on the photo. Never dimmed."""
    world = _world(page)
    world.piles[2][54] = _reference(_2041="keep", _2043="set_aside")
    world.open()
    expect(page.locator("main .pile-photo .pill-mark")).to_have_count(0)  # our pick: no mark
    _shot(page, "2041").click()
    kept = page.locator("main .pile-photo .pill-mark")
    expect(kept).to_have_text("Kept")
    expect(kept.locator("svg")).to_have_count(1)
    # Waited for: the card may be drawn again when About this shot comes in.
    expect(kept).to_have_css("background-color", _token(page, "keep"))
    expect(kept).to_have_css("color", _token(page, "keep-ink"))
    _shot(page, "2043").click()
    aside = page.locator("main .pile-photo .pill-mark")
    expect(aside).to_have_text("Set aside")
    expect(aside).to_have_css("background-color", _token(page, "set-aside-fill"))
    expect(aside).to_have_css("color", _token(page, "ink"))
    expect(_big(page)).to_have_css("opacity", "1")
    expect(page.locator("main .pile-photo .photo-frame")).to_have_css("opacity", "1")
    expect(_big(page)).to_have_attribute("alt", "DSCF2043, set aside")
    shoot(page, "bursts-set-aside")
    # In the dark the ink is light: the words stay dark on the orange, and easy to read.
    for theme in ("dark", "system dark"):
        if theme == "dark":
            page.evaluate("document.documentElement.dataset.theme = 'dark'")
        else:
            page.evaluate("delete document.documentElement.dataset.theme")
            page.emulate_media(color_scheme="dark")
        expect(aside).to_have_css("color", _token(page, "bg"))
        front = _luminance(_channels(_token(page, "bg")))
        back = _luminance(_channels(_token(page, "set-aside-fill")))
        assert (max(front, back) + 0.05) / (min(front, back) + 0.05) >= 4.5, theme


def _channels(css: str) -> list[float]:
    return [float(n) for n in re.findall(r"[\d.]+", css)[:3]]


@pytest.mark.parametrize("scheme", SCHEMES)
def test_text_is_easy_to_read(page: Page, scheme: Any) -> None:
    page.emulate_media(color_scheme=scheme)
    world = _world(page)
    world.piles[2][54] = _reference(_2041="keep", _2043="set_aside")
    world.open()
    for short in ("2042", "2041", "2043"):
        _shot(page, short).click()
        expect(page.locator("main .pile-photo .reason b")).to_have_text(f"DSCF{short}")
        low = {}
        for text, front, back in page.evaluate(PAIRS):
            dark, light = sorted((_luminance(front), _luminance(back)))
            if (ratio := (light + 0.05) / (dark + 0.05)) < 4.5:
                low[text] = ratio
        assert low == {}


# --- Lookalikes, Back and Next pile ------------------------------------------------------


def test_lookalikes_piles(page: Page) -> None:
    days = _pile(
        1,
        "lookalikes",
        *[_photo(500 + n, f"Hill {n}.jpg", f"2024-10-{30 + n} 08:00:00") for n in range(2)],
        _photo(502, "Hill 2.jpg", f"{DAY} 07:30:00"),
        _photo(503, "Hill 3.jpg", None),
    )
    no_time = _pile(3, "burst", *[_photo(700 + n, f"IMG_{700 + n}.JPG") for n in range(3)])
    world = PileWorld(page, (a_library(1, "Trips"), [days, _evening(2), no_time]))
    world.open()
    expect(_title(page)).to_have_text("4 lookalikes")
    line = _card(page, "4 lookalikes").locator("p:not(.pile-meta)")
    expect(line).to_have_text(
        "Four photos that look nearly the same, taken over 3 days. "
        "Keep a favourite and set the others aside."
    )
    expect(page.locator("main .pile-meta span")).to_have_text(["Pile 1 of 3", "Wednesday, 30 Oct"])
    assert _texts(_card(page, "Up next")) == ["Up next", "3 lookalikes, evening"]
    _press(page, "Next pile")
    expect(_title(page)).to_have_text("3 lookalikes")
    assert _texts(_card(page, "Up next")) == ["Up next", "Burst of 3"]
    _press(page, "Next pile")
    expect(_title(page)).to_have_text("Burst of 3")
    expect(_card(page, "Burst of 3").locator("p:not(.pile-meta)")).to_have_text(
        "Three shots. Keep a favourite and set the others aside."
    )
    expect(page.locator("main .pile-meta span")).to_have_text(["Pile 3 of 3"])
    pixels = "6,240 \N{MULTIPLICATION SIGN} 4,160 pixels"
    assert _texts(_card(page, "About this shot"))[1:3] == ["Fujifilm X-T5", pixels]
    assert _texts(_card(page, "Up next")) == ["Up next", "4 lookalikes, morning"]  # round again


def test_back_and_next_pile(page: Page) -> None:
    """Next pile skips what is decided, goes on in the next library and round again; Back goes
    back along the visit."""
    first = [_plain(1, hour=9), _plain(2, hour=10, decided=True), _plain(3, hour=11)]
    world = PileWorld(
        page, (a_library(1, "2023"), first), (a_library(2, "2024"), [_plain(4, hour=12)])
    )
    world.open()
    said = _listen(page)
    back = page.get_by_role("button", name="Back")
    next_pile = page.get_by_role("button", name="Next pile")
    meta = page.locator("main .pile-meta span").first
    expect(back).to_have_attribute("aria-disabled", "true")
    back.press("Enter")
    expect(meta).to_have_text("Pile 1 of 4")
    for expected in ("Pile 3 of 4", "Pile 4 of 4", "Pile 1 of 4"):  # round again
        next_pile.press("Enter")
        expect(meta).to_have_text(expected)
        expect(back).not_to_have_attribute("aria-disabled", "true")
    expect(next_pile).to_be_focused()
    until(page, lambda: len(said()) == 3)
    assert said() == [
        "Pile 3 of 4. Burst of 2 at 11:00am.",
        "Pile 4 of 4. Burst of 2 at 12:00pm.",
        "Pile 1 of 4. Burst of 2 at 9:00am.",
    ]
    for expected in ("Pile 4 of 4", "Pile 3 of 4", "Pile 1 of 4"):
        back.press("Enter")
        expect(meta).to_have_text(expected)
    expect(back).to_have_attribute("aria-disabled", "true")
    back.press("Enter")
    round_trip(page)
    expect(meta).to_have_text("Pile 1 of 4")


def test_the_last_pile_left(page: Page) -> None:
    world = PileWorld(page, (a_library(1, "2023"), [_plain(1, decided=True), _plain(2)]))
    world.open()
    assert _texts(_card(page, "Up next")) == ["Up next", "Nothing after this one."]
    expect(_card(page, "Up next").locator("img")).to_have_count(0)
    _press(page, "Next pile")
    round_trip(page)
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 2 of 2")


# --- States ------------------------------------------------------------------------------


def _state(page: Page) -> list[str]:
    return _texts(page.locator("main .card"))


def test_decided_states_link_here(page: Page) -> None:
    """Sketch S: with photos set aside in a sorted library, a way to the Holding area."""
    world = PileWorld(page, (a_library(1, "2023", keep=1, set_aside=1), [_plain(1, decided=True)]))
    world.open()
    expect(_title(page)).to_have_text("Every pile is decided")
    link = page.locator("main").get_by_role("link", name="Go to the Holding area")
    expect(link).to_have_attribute("href", "#/holding")
    assert _state(page)[-2:] == ["Go through them again", "Go to the Holding area"]
    _tab_to(page, link)
    shoot(page, "bursts-decided-holding-link")
    world.libraries = [a_library(1, "2023", keep=2, set_aside=0)]
    page.reload()
    expect(_title(page)).to_have_text("Every pile is decided")
    expect(page.get_by_role("button", name="Go through them again")).to_be_visible()
    expect(link).to_have_count(0)


def test_the_states(page: Page) -> None:
    """Sketch D."""
    world = PileWorld(page, (a_library(1, "2023", sorted=False), [_plain(1)]))
    world.open()
    assert _state(page) == [
        "Not known yet",
        "Not known yet. Culler hasn't finished looking.",
        "Go to Home",
    ]
    expect(page.get_by_role("link", name="Go to Home")).to_have_attribute("href", "#/home")
    expect(page.locator("main > section.card.span-12")).to_have_count(1)
    expect(page.locator(".hints")).to_be_hidden()  # no pile, nothing for the keys to do
    shoot(page, "bursts-not-known")

    world.libraries = [a_library(1, "2023")]
    world.piles = {1: []}
    page.reload()
    expect(_title(page)).to_have_text("No bursts or lookalikes")
    assert _state(page) == [
        "No bursts or lookalikes",
        "Culler found no bursts or lookalikes.",
        "Go to Home",
    ]
    expect(page.locator(".hints")).to_be_hidden()
    shoot(page, "bursts-none")

    world.libraries = [a_library(1, "2023", keep=1094, set_aside=603)]
    world.piles = {1: [_plain(1, decided=True), _reference(2, _2042="keep", _2041="keep",
                                                            _2043="set_aside")]}  # fmt: skip
    page.reload()
    expect(_title(page)).to_have_text("Every pile is decided")
    assert _state(page) == [
        "Every pile is decided",
        "Kept 1,094, set aside 603. Nothing is deleted until you say so.",
        "Go through them again",
        "Go to the Holding area",
    ]
    expect(page.locator(".hints")).to_be_hidden()
    shoot(page, "bursts-done")
    page.get_by_role("button", name="Go through them again").click()
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 1 of 2")
    expect(page.locator(".hints-long")).to_have_text(HINTS)
    expect(_shots(page).first).to_have_attribute("aria-label", "10010, Our pick, IMG_10010, kept")
    _press(page, "Next pile")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 2 of 2")
    assert _labels(page) == [
        "2042, Our pick, DSCF2042, kept",
        "2041, A hair softer, DSCF2041, kept",
        "2043, Blurry, probably a miss, DSCF2043, set aside",
    ]
    assert all("left_only=false" in asked for asked in world.asked[-2:])

    page.get_by_role("link", name="Home").click()
    expect(page.locator("main h1")).to_have_text("Home")
    expect(page.locator(".hints")).to_be_hidden()


# --- Pictures ----------------------------------------------------------------------------


def test_the_preview_replaces_the_thumbnail(page: Page) -> None:
    world = _world(page)
    world.holding = True
    world.open()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/thumb")
    _shown(page, _big(page))
    until(page, lambda: PICK in world.previews)
    world.release()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/preview")
    _shown(page, _big(page))
    # Once the pile is drawn, the next pile's pick is asked for, so that it is there at once.
    until(page, lambda: 2050 in world.previews)
    world.release()


def test_pictures_that_are_slow_or_broken(page: Page, problems: list[str]) -> None:
    """Review Focus 5: a 503 keeps the thumbnail and asks again, a 422 says why in words, a
    missing thumbnail leaves the mat."""
    world = _world(page)
    busy = {"error": {"code": "busy_pictures", "message": "Culler is busy with pictures."}}
    world.preview_plan[PICK] = [(503, busy)] * 3
    broken = {"error": {"code": "unreadable", "message": "Couldn't read the file: it is damaged."}}
    world.preview_plan[2041] = [(422, broken)] * 20
    world.no_thumb = {2043}
    world.open()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/thumb")
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/preview", timeout=8000)
    assert world.preview_plan[PICK] == []  # it asked again after each

    _shot(page, "2041").click()
    expect(_reason(page)).to_have_text("DSCF2041 Couldn't read the file: it is damaged.")
    expect(_big(page)).to_have_attribute("src", "/api/photos/2041/thumb")
    page.wait_for_timeout(1500)
    assert world.previews.count(2041) <= 2  # no asking again for a file that can't be read

    frame = _shot(page, "2043").locator(".pile-shot-frame")
    expect(frame.locator("img")).to_be_hidden()
    assert _css_of(frame, "background-color") == _token(page, "photo-mat")
    _shot(page, "2043").click()
    expect(_reason(page)).to_have_text("DSCF2043 is blurry, probably a miss.")
    # The big photo asks for the missing thumbnail too: its 404 is in only once the preview is
    # shown, and the browser tells of it after the test otherwise.
    expect(_big(page)).to_have_attribute("src", "/api/photos/2043/preview")
    expect(_big(page)).to_be_visible()
    only_failed_requests(problems)


def test_a_pile_without_any_pictures(page: Page, problems: list[str]) -> None:
    pile = _pile(1, "burst", *[_photo(800 + n, f"IMG_{n}.JPG", has_thumb=False) for n in range(2)])
    world = PileWorld(page, (a_library(1, "2023"), [pile]))
    world.preview_plan = {
        800 + n: [(404, {"error": {"code": "no_picture", "message": "No."}})] * 5 for n in range(2)
    }
    world.open()
    expect(_shots(page).locator("img")).to_have_count(0)
    expect(page.locator("main .pile-photo .photo-frame")).to_be_visible()
    round_trip(page)
    expect(_big(page)).to_be_hidden()
    only_failed_requests(problems)


def test_a_preview_that_cant_be_decoded_isnt_asked_for_again(page: Page) -> None:
    """It answered, but with no picture in it: asking again at once would get the same."""
    world = _world(page)
    world.preview_plan[PICK] = [(200, b"not a picture")] * 20
    world.open()
    until(page, lambda: world.previews.count(PICK) >= 4)
    page.wait_for_timeout(1500)
    # The picture and the same request to learn why, twice: the second time is for a picture
    # that came between the two.
    assert world.previews.count(PICK) == 4
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/thumb")


def test_pictures_are_asked_for_again_after_a_new_scan(page: Page, problems: list[str]) -> None:
    """A file that couldn't be read may have been put right since."""
    world = _world(page)
    broken = {"error": {"code": "unreadable", "message": "Couldn't read the file: it is damaged."}}
    world.preview_plan[PICK] = [(422, broken)] * 2
    world.open()
    expect(_reason(page)).to_have_text("DSCF2042 Couldn't read the file: it is damaged.")
    world.libraries[1] = {**world.libraries[1], "last_scan": 2.5}
    world.job = _job("done", library_id=2, step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/preview")
    expect(_reason(page)).to_have_text(
        "DSCF2042 is the sharpest of the three, with no blown highlights."
    )
    only_failed_requests(problems)


def test_a_next_pile_that_cant_be_loaded_isnt_a_step_back(page: Page, problems: list[str]) -> None:
    """Back goes only to piles that were shown."""
    world = _world(page)
    sorry = {
        "error": {"code": "unexpected", "message": "Something went wrong in Culler. Try again."}
    }
    failing = re.compile(r"/api/libraries/2/piles\?left_only=true&after=155&")
    world.open()
    page.route(failing, lambda route: route.fulfill(status=500, json=sorry))
    _press(page, "Next pile")
    expect(page.locator("main")).to_contain_text("Something went wrong in Culler. Try again.")
    page.unroute(failing)
    page.get_by_role("button", name="Try again").click()
    expect(_title(page)).to_have_text("Burst of 3 at 7:42am")
    expect(page.get_by_role("button", name="Back")).to_have_attribute("aria-disabled", "true")
    only_failed_requests(problems)


def _forty(page: Page) -> PileWorld:
    many = _pile(
        1,
        "burst",
        *[_photo(900 + n, f"DSCF{900 + n}.JPG", f"{DAY} 07:00:{n:02}") for n in range(40)],
    )
    world = PileWorld(page, (a_library(1, "2023"), [many]))
    world.open()
    return world


def test_choosing_a_shot_low_down_keeps_the_list_where_it_is(page: Page) -> None:
    _forty(page)
    shots = page.locator("main .pile-shots")
    low = page.locator("#shot-930")
    low.evaluate("(shot) => shot.scrollIntoView({ block: 'center' })")
    top = shots.evaluate("(list) => list.scrollTop")
    assert top > 100
    low.click()
    expect(low).to_have_attribute("aria-pressed", "true")
    expect(_reason(page)).to_contain_text("DSCF930")
    assert shots.evaluate("(list) => list.scrollTop") == top
    expect(low).to_be_in_viewport()
    page.keyboard.press("Shift+Tab")
    top = shots.evaluate("(list) => list.scrollTop")  # the browser shows what has the focus
    page.keyboard.press("Enter")
    expect(page.locator("#shot-929")).to_have_attribute("aria-pressed", "true")
    assert shots.evaluate("(list) => list.scrollTop") == top


def test_a_running_job_doesnt_draw_the_pile_again(page: Page) -> None:
    """Polled twice a second, the same libraries change nothing on screen."""
    world = _forty(page)
    page.evaluate("window.shots = document.querySelector('main .pile-shots')")
    world.job = _job(library_id=7, done=1, total=4)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(1500)
    assert page.evaluate("window.shots === document.querySelector('main .pile-shots')")
    world.libraries[0] = {**world.libraries[0], "keep": 7}  # new counts are drawn
    expect(_card(page, "So far").locator("dd").first).to_have_text("7")


@pytest.mark.parametrize("width", [1440, 1024, 800])
def test_a_pile_of_40_shots(page: Page, width: int) -> None:
    """Review Focus 5: the shots card scrolls in itself, nothing scrolls sideways."""
    page.set_viewport_size({"width": width, "height": 900})
    many = _pile(
        1,
        "burst",
        *[_photo(900 + n, f"DSCF{900 + n}.JPG", f"{DAY} 07:00:{n:02}") for n in range(40)],
    )
    PileWorld(page, (a_library(1, "2023"), [many])).open()
    expect(_shots(page)).to_have_count(40)
    assert _per_row(page) == (2 if width == 1024 else 3)
    shots = page.locator("main .pile-shots")
    assert shots.evaluate("(list) => list.scrollHeight > list.clientHeight + 10")
    fits = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    assert page.evaluate(fits)
    assert page.evaluate(STICKS_OUT) == []
    if width == 1440:
        assert page.evaluate("document.documentElement.scrollHeight <= innerHeight")
        expect(_title(page)).to_have_text("Burst of 40 at 7:00am")
        expect(_card(page, "Burst of 40 at 7:00am").locator("p:not(.pile-meta)")).to_contain_text(
            "40 shots in 39 seconds."
        )
        shoot(page, "bursts-40")


def test_names_with_html_in_them(page: Page) -> None:
    pile = _pile(
        1,
        "burst",
        _photo(1, f"{HTML}.JPG", f"{DAY} 07:00:00", note="Our pick", line="is our best guess."),
        _photo(2, f"{HTML}2.JPG", f"{DAY} 07:00:01"),
    )
    world = PileWorld(page, (a_library(1, HTML), [pile, _plain(2)]))
    world.open()
    expect(_reason(page)).to_have_text(f"{HTML} is our best guess.")
    expect(_shots(page).locator(".pile-shot-name")).to_have_text([HTML, f"{HTML}2"])
    expect(_shots(page).first).to_have_attribute("aria-label", f"{HTML}, Our pick")
    expect(_big(page)).to_have_attribute("alt", f"{HTML}, our pick")
    _press(page, "Next pile")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 2 of 2")
    _press(page, "Back")
    expect(_reason(page)).to_have_text(f"{HTML} is our best guess.")
    expect(page.locator("main img:not([src^='/api/photos/'])")).to_have_count(0)


def test_short_names(page: Page) -> None:
    """B10: the digits at the end when every name has the same text before them."""
    mixed = _pile(
        1, "burst", _photo(1, "DSCF0001.JPG"), _photo(2, "IMG_0002.JPG"), _photo(3, "DSCF.JPG")
    )
    PileWorld(page, (a_library(1, "2023"), [mixed])).open()
    expect(_shots(page).locator(".pile-shot-name")).to_have_text(["DSCF0001", "IMG_0002", "DSCF"])


# --- Home, and what is asked -------------------------------------------------------------


def test_home_links_to_bursts(page: Page) -> None:
    """Sketch E: Bursts and Lookalikes go to the Bursts screen when there is something there."""
    first, second = _reference_world()
    first[0].update(bursts=40, lookalikes=0)
    second[0].update(bursts=48, lookalikes=10)
    PileWorld(page, first, second).open("home")
    for title in ("Bursts", "Lookalikes"):
        link = _card(page, title).get_by_role("link", name="Go through them")
        expect(link).to_have_attribute("href", "#/bursts")
    copies = _card(page, "Copies")
    expect(copies.get_by_role("link")).to_have_count(0)
    expect(copies).to_contain_text("None found.")
    expect(copies.locator(".note")).to_have_text("None found.")
    _card(page, "Bursts").get_by_role("link", name="Go through them").click()
    expect(_title(page)).to_have_text("Burst of 3 at 7:42am")


def test_home_without_bursts_has_no_link(page: Page) -> None:
    PileWorld(page, (a_library(1, "2023", bursts=0, lookalikes=3), [])).open("home")
    expect(_card(page, "Bursts").get_by_role("link")).to_have_count(0)
    expect(_card(page, "Lookalikes").get_by_role("link", name="Go through them")).to_have_count(1)


def test_only_piles_on_screen_and_next_are_asked_for(page: Page) -> None:
    world = _world(page)
    world.open()
    for _ in range(3):
        _press(page, "Next pile")
        round_trip(page)
    _press(page, "Back")
    round_trip(page)
    mine = [asked for asked in world.asked if "kind=" not in asked]  # Home's are by kind
    assert mine
    assert all("limit=2" in asked for asked in mine)
    assert all("left_only=" in asked for asked in mine)


def test_a_new_scan_loads_the_pile_again(page: Page) -> None:
    """Another tab looked again: the pile on screen is asked for again."""
    world = _world(page)
    world.open()
    _shot(page, "2043").click()
    world.piles[2][54] = _reference(_2043="set_aside")
    world.libraries[1] = {**world.libraries[1], "last_scan": 2.5}
    world.job = _job("done", library_id=2, step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # it comes to the front
    expect(_shot(page, "2043").locator(".pile-shot-frame")).to_have_css("opacity", "0.55")
    expect(_shot(page, "2043")).to_have_attribute("aria-pressed", "true")  # the same shot


def test_new_counts_alone_dont_load_the_pile_again(page: Page) -> None:
    world = _world(page)
    world.open()
    before = [asked for asked in world.asked if "kind=" not in asked]
    world.libraries[1] = {**world.libraries[1], "keep": 500}
    world.job = _job("done", library_id=2, kind="move", step=None)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(_card(page, "So far").locator("dd").first).to_have_text("1,100")
    assert [asked for asked in world.asked if "kind=" not in asked] == before


def test_leaving_stops_the_timers(page: Page, problems: list[str]) -> None:
    world = _world(page)
    busy = {"error": {"code": "busy_pictures", "message": "Busy."}}
    world.preview_plan[PICK] = [(503, busy)] * 20
    world.open()
    until(page, lambda: world.previews.count(PICK) >= 2)
    page.get_by_role("link", name="Home").click()
    expect(page.locator("main h1")).to_have_text("Home")
    asked = world.previews.count(PICK)
    page.wait_for_timeout(2500)
    assert world.previews.count(PICK) == asked
    only_failed_requests(problems)


def test_a_pile_that_cant_be_loaded(page: Page, problems: list[str]) -> None:
    world = _world(page)
    sorry = {
        "error": {"code": "unexpected", "message": "Something went wrong in Culler. Try again."}
    }
    page.route(
        re.compile(r"/api/libraries/\d+/piles\?left_only"),
        lambda route: route.fulfill(status=500, json=sorry),
    )
    world.open()
    expect(page.locator("main")).to_contain_text("Something went wrong in Culler. Try again.")
    page.unroute(re.compile(r"/api/libraries/\d+/piles\?left_only"))
    page.get_by_role("button", name="Try again").click()
    expect(_title(page)).to_have_text("Burst of 3 at 7:42am")
    only_failed_requests(problems)


# --- Deciding ----------------------------------------------------------------------------

KEEP_PICK: Final = "Keep our pick, set the rest aside"
PILE_CHANGED: Final = {
    "error": {"code": "pile_changed", "message": "This pile changed. Look at it again."}
}
PICK_SET_ASIDE: Final = {
    "error": {
        "code": "pick_set_aside",
        "message": "You set our pick aside. Choose one to keep first.",
    }
}
NOT_FOUND: Final = {"error": {"code": "not_found", "message": "Culler can't find that."}}


def _sent(world: PileWorld, n: int) -> Callable[[], bool]:
    return lambda: len(world.sent) >= n


def _mine(world: PileWorld) -> list[str]:
    return [asked for asked in world.asked if "kind=" not in asked]


def _dot(page: Page) -> str:
    return str(page.locator("main .hill-dot").get_attribute("cx"))


def test_keep_our_pick(page: Page) -> None:
    """B5, B10: one request with the pile as shown, a toast, and the next pile slides in."""
    world = _world(page)
    world.open()
    said = _listen(page)
    _watch_motion(page)
    dot = _dot(page)
    page.get_by_role("button", name=KEEP_PICK).click()
    expect(_toast(page)).to_have_text("Kept DSCF2042, set aside 2 photos")
    assert world.sent == [
        ("keep-pick 155", {"pick_photo_id": 2042, "photo_ids": [2042, 2041, 2043]})
    ]
    expect(_title(page)).to_have_text("Burst of 4 at 7:45am")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 156 of 212")
    until(page, lambda: "Pile 156 of 212. Burst of 4 at 7:45am." in said())
    assert "Kept DSCF2042, set aside 2 photos" in said()
    # So far and the hill move.
    expect(_card(page, "So far").locator("dd")).to_have_text(["1,095", "605", "21.4 GB"])
    expect(page.locator("nav [aria-current=page]")).to_have_text("Bursts 57 left")
    assert _dot(page) != dot
    shoot(page, "bursts-kept-pick")
    until(page, lambda: _motion(page, "slide-in", "up-next") != set())
    slid = {look for name, where, _ in _moved(page) if name == "slide-in" for look in where.split()}
    assert {"pile-photo", "pile-title", "shots-card", "up-next"} <= slid
    assert "decide" not in slid
    assert {took for name, _, took in _moved(page) if name == "slide-in"} == {"0.24s"}

    # A does the same.
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("Kept DSCF2050, set aside 3 photos")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 157 of 212")
    assert world.sent[-1][0] == "keep-pick 156"
    assert page.get_by_role("button", name="Back").get_attribute("aria-disabled") is None

    # With less motion, the next pile is simply there.
    page.emulate_media(reduced_motion="reduce")
    _watch_motion(page)
    page.keyboard.press("a")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 158 of 212")
    page.wait_for_timeout(500)  # animations are heard of at the next frames
    assert [name for name, _, _ in _moved(page)] == []


def test_keep_our_pick_when_the_pick_is_kept_already(page: Page) -> None:
    world = _world(page)
    world.open()
    page.keyboard.press("p")
    expect(_toast(page)).to_have_text("Kept DSCF2042")
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("Set aside 2 photos")
    expect(_title(page)).to_have_text("Burst of 4 at 7:45am")


def test_keep_our_pick_when_nothing_changes(page: Page) -> None:
    """Every shot has a mark: nothing to say, and the next pile comes."""
    world = PileWorld(page, (a_library(1, "2023"), [_reference(1), _burst_of_four(2)]))
    world.open()
    for key, said in (
        ("p", "Kept DSCF2042"),
        ("x", "Set aside DSCF2041"),
        ("x", "Set aside DSCF2043"),
    ):
        page.keyboard.press(key)
        expect(_toast(page)).to_have_text(said)
    page.evaluate("document.querySelector('.toast').remove()")
    page.keyboard.press("a")
    expect(_title(page)).to_have_text("Burst of 4 at 7:45am")
    expect(_toast(page)).to_have_count(0)


def test_keep_and_set_aside_this_one(page: Page) -> None:
    """B5: only the shot on show is marked, then the next shot without a mark; the pile stays."""
    world = _world(page)
    world.open()
    _watch_motion(page)
    meta = page.locator("main .pile-meta span").first
    page.get_by_role("button", name="Keep this one").click()
    expect(_toast(page)).to_have_text("Kept DSCF2042")
    assert world.sent == [("mark", {"photo_ids": [2042], "mark": "keep"})]
    expect(_shot(page, "2041")).to_have_attribute("aria-pressed", "true")
    expect(_shot(page, "2042")).to_have_class(re.compile(r"\bkept\b"))
    expect(_shot(page, "2042").locator(".shot-badge")).to_have_count(1)
    expect(meta).to_have_text("Pile 155 of 212")
    expect(_card(page, "So far").locator("dd").first).to_have_text("1,095")
    until(page, lambda: _motion(page, "mark-in", "shot-badge") == {"0.15s"})

    page.get_by_role("button", name="Set this one aside").click()
    expect(_toast(page)).to_have_text("Set aside DSCF2041")
    assert world.sent[-1] == ("mark", {"photo_ids": [2041], "mark": "set_aside"})
    expect(_shot(page, "2043")).to_have_attribute("aria-pressed", "true")
    expect(_shot(page, "2041").locator(".pile-shot-frame")).to_have_css("opacity", "0.55")
    until(page, lambda: _motion(page, "set-aside-in", "pile-shot-frame") == {"0.15s"})

    # P and X do the same. The last shot without a mark stays on show.
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside DSCF2043")
    assert world.sent[-1] == ("mark", {"photo_ids": [2043], "mark": "set_aside"})
    expect(_shot(page, "2043")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Set aside")
    shoot(page, "bursts-marked")
    page.keyboard.press("p")
    expect(_toast(page)).to_have_text("Kept DSCF2043")
    assert world.sent[-1] == ("mark", {"photo_ids": [2043], "mark": "keep"})
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Kept")
    until(page, lambda: _motion(page, "mark-in", "pill-mark") == {"0.15s"})
    expect(meta).to_have_text("Pile 155 of 212")
    expect(page.locator("nav [aria-current=page]")).to_have_text("Bursts 57 left")
    assert len(world.sent) == 4

    # With less motion, a mark is simply there.
    page.emulate_media(reduced_motion="reduce")
    _watch_motion(page)
    _shot(page, "2042").click()
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside DSCF2042")
    page.wait_for_timeout(500)  # animations are heard of at the next frames
    assert _moved(page) == []


def test_one_press_one_mark(page: Page) -> None:
    """U10, Review Focus 2: a double click, a triple click and a held key are one press each; a
    key with Ctrl, Cmd or Alt is no press at all."""
    world = _world(page)
    world.open()
    page.get_by_role("button", name="Keep this one").dblclick()
    expect(_toast(page)).to_have_text("Kept DSCF2042")
    page.wait_for_timeout(600)
    page.get_by_role("button", name="Set this one aside").click(click_count=3)
    expect(_toast(page)).to_have_text("Set aside DSCF2041")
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
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 156 of 212")
    page.wait_for_timeout(300)
    round_trip(page)
    assert [what for what, _ in world.sent].count("keep-pick 155") == 1
    assert len(world.sent) == 5
    page.get_by_role("button", name=KEEP_PICK).dblclick()
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 157 of 212")
    page.wait_for_timeout(300)
    round_trip(page)
    assert len(world.sent) == 6


def test_refusals(page: Page, problems: list[str]) -> None:
    """B11, Review Focus 1: the server's words; a changed pile is asked for again, at the same
    place; no other mark is sent."""
    world = _world(page)
    world.open()
    meta = page.locator("main .pile-meta span").first
    before = len(_mine(world))
    world.refusals = [(409, PILE_CHANGED)]
    page.get_by_role("button", name=KEEP_PICK).click()
    expect(_toast(page)).to_have_text("This pile changed. Look at it again.")
    until(page, lambda: len(_mine(world)) > before)
    assert _mine(world)[before] == "2?left_only=true&limit=2"  # the same place
    expect(meta).to_have_text("Pile 155 of 212")
    round_trip(page)
    assert len(world.sent) == 1

    world.refusals = [(409, PICK_SET_ASIDE)]
    before = len(_mine(world))
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("You set our pick aside. Choose one to keep first.")
    round_trip(page)
    assert len(_mine(world)) == before  # nothing moves
    expect(meta).to_have_text("Pile 155 of 212")
    expect(_shot(page, "2042")).to_have_attribute("aria-pressed", "true")

    missing = {"error": {"code": "not_found", "message": "Culler can't find that."}}
    world.refusals = [(404, missing)]
    page.get_by_role("button", name="Keep this one").click()
    expect(_toast(page)).to_have_text("This photo isn't here any more.")
    until(page, lambda: len(_mine(world)) > before)
    assert _mine(world)[before] == "2?left_only=true&limit=2"  # the pile loads again
    expect(_shot(page, "2042")).not_to_have_class(re.compile("kept"))

    busy = {"error": {"code": "busy", "message": "Culler is moving files. Try again in a moment."}}
    world.refusals = [(409, busy)]
    before = len(_mine(world))
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Culler is moving files. Try again in a moment.")
    round_trip(page)
    assert len(_mine(world)) == before
    assert len(world.sent) == 4
    assert all(photo["mark"] == "none" for photo in world.photos_of(155))
    only_failed_requests(problems)


def test_decide_card_hit_targets(page: Page) -> None:
    _world(page).open()
    decide = _card(page, "Decide")
    buttons = decide.get_by_role("button")
    expect(buttons).to_have_text(
        [KEEP_PICK, "Keep this one", "Set this one aside", "", "", "", "", "", "Clear mark"]
    )  # five stars, named by aria-label
    for button in buttons.all():
        box = button.bounding_box()
        assert box is not None
        assert box["height"] >= 40
    expect(decide.locator(".reassure")).to_have_text("Nothing is deleted until you say so.")
    lowest = max(b.bounding_box()["y"] for b in buttons.all())  # type: ignore[index]
    assert decide.locator(".reassure").bounding_box()["y"] > lowest  # type: ignore[index]


def _a_new_scan(page: Page, world: PileWorld) -> None:
    """Another tab looked again, and this one hears of it: the pile on screen loads again."""
    world.libraries[1] = {**world.libraries[1], "last_scan": world.libraries[1]["last_scan"] + 1}
    world.job = _job("done", library_id=2, step="group")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")


def test_the_made_up_server_refuses_as_the_real_one_does(page: Page, problems: list[str]) -> None:
    """Without `refusals`: a pile that isn't the one shown, our pick set aside, and a photo that
    isn't there are refused, and nothing is marked (culler/server/routes_decide.py)."""
    world = _world(page)
    world.open()
    send = """async ([path, body]) => {
      const answer = await fetch(path, {method: "POST", body: JSON.stringify(body),
                                        headers: {"Content-Type": "application/json"}});
      return [answer.status, await answer.json()];
    }"""
    for path, body in (
        ("/api/piles/155/keep-pick", {"pick_photo_id": 2042, "photo_ids": [2042, 2041]}),
        ("/api/piles/155/keep-pick", {"pick_photo_id": 2041, "photo_ids": [2042, 2041, 2043]}),
        ("/api/piles/9999/keep-pick", {"pick_photo_id": 2042, "photo_ids": [2042]}),
    ):
        assert page.evaluate(send, [path, body]) == [409, PILE_CHANGED]
    assert page.evaluate(send, ["/api/photos/mark", {"photo_ids": [2042, 99], "mark": "keep"}]) == [
        404,
        NOT_FOUND,
    ]
    assert all(photo["mark"] == "none" for photo in world.photos_of(155))

    # Set aside by the user, our pick can't be kept with the rest set aside.
    page.keyboard.press("x")
    expect(_toast(page)).to_have_text("Set aside DSCF2042")
    page.keyboard.press("a")
    expect(_toast(page)).to_have_text("You set our pick aside. Choose one to keep first.")
    assert [photo["mark"] for photo in world.photos_of(155)] == ["set_aside", "none", "none"]
    only_failed_requests(problems)


def test_a_new_scan_while_a_mark_is_made(page: Page) -> None:
    """The pile came again, from before the mark was made: the screen shows the mark."""
    world = _world(page)
    world.open()
    world.holding_marks = True
    page.keyboard.press("p")
    until(page, _sent(world, 1))
    before = len(_mine(world))
    _a_new_scan(page, world)
    until(page, lambda: len(_mine(world)) > before)  # asked for before the mark is in
    page.wait_for_timeout(300)
    world.release_marks()
    expect(_toast(page)).to_have_text("Kept DSCF2042")
    expect(_shot(page, "2042")).to_have_class(re.compile(r"\bkept\b"))
    expect(_shot(page, "2041")).to_have_attribute("aria-pressed", "true")  # the next one
    expect(page.locator("main .pile-photo .pill-mark")).to_have_count(0)


def test_a_new_scan_whose_answer_comes_after_the_mark(page: Page) -> None:
    """The pile was asked for before the mark was made, and its answer comes after: that answer
    is old, and the pile is asked for again."""
    world = _world(page)
    world.open()
    world.holding_marks = True
    page.keyboard.press("p")
    until(page, _sent(world, 1))
    world.holding_piles = True
    _a_new_scan(page, world)
    until(page, lambda: len(world.held_piles) == 1)
    world.release_marks()
    expect(_toast(page)).to_have_text("Kept DSCF2042")
    round_trip(page)
    assert len(world.held_piles) == 2  # the old answer, and the pile asked for again
    world.release_piles()
    page.wait_for_timeout(300)
    expect(_shot(page, "2042")).to_have_class(re.compile(r"\bkept\b"))


def test_a_new_scan_while_our_pick_is_kept(page: Page) -> None:
    """Keep our pick still moves on to the next pile, and Back leads to this one."""
    world = _world(page)
    world.open()
    world.holding_marks = True
    page.keyboard.press("a")
    until(page, _sent(world, 1))
    before = len(_mine(world))
    _a_new_scan(page, world)
    until(page, lambda: len(_mine(world)) > before)
    page.wait_for_timeout(300)
    world.release_marks()
    expect(_toast(page)).to_have_text("Kept DSCF2042, set aside 2 photos")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 156 of 212")
    expect(page.get_by_role("button", name="Back")).not_to_have_attribute("aria-disabled", "true")
    _press(page, "Back")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 155 of 212")
    expect(_shot(page, "2042")).to_have_class(re.compile(r"\bkept\b"))


# --- Show sharp areas --------------------------------------------------------------------

SHARP: Final = "Show sharp areas"
NO_AREAS: Final = "Culler has no sharp areas for this photo."
# The sharpest tile is the 10th (50); then the 4th (43, 86% of it); the 6th and the 21st tie
# at 40, and the earlier one is boxed.
TILES: Final = [
    43.0 if n == 3 else 50.0 if n == 9 else 40.0 if n in (5, 20) else 10.0 + n / 10
    for n in range(24)
]
# Where the picture is drawn in its img: as big as it fits, in the middle (object-fit: contain).
DRAWN: Final = """(img) => {
  const box = img.getBoundingClientRect();
  const scale = Math.min(box.width / img.naturalWidth, box.height / img.naturalHeight);
  const width = img.naturalWidth * scale;
  const height = img.naturalHeight * scale;
  const left = box.left + (box.width - width) / 2;
  const top = box.top + (box.height - height) / 2;
  return [left, top, left + width, top + height];
}"""
EDGES: Final = """(node) => {
  const { left, top, right, bottom } = node.getBoundingClientRect();
  return [left, top, right, bottom];
}"""


def _sharp(page: Page) -> Locator:
    return page.get_by_role("button", name=SHARP, exact=True)


def _overlay(page: Page) -> Locator:
    return page.locator("main .pile-photo .photo-frame .sharp-areas")


def _cells(page: Page) -> Locator:
    return _overlay(page).locator(".sharp-cell")


def _boxed(page: Page) -> list[int]:
    """Which tiles have a box, counted from 0, row by row."""
    return list(
        _overlay(page).evaluate(
            "(grid) => [...grid.children].flatMap((cell, n) => "
            "cell.classList.contains('sharpest') ? [n] : [])"
        )
    )


def _numbers_seen(page: Page) -> list[str]:
    return list(
        _overlay(page).evaluate(
            "(grid) => [...grid.querySelectorAll('.sharp-score')]"
            ".filter((n) => getComputedStyle(n).visibility === 'visible').map((n) => n.textContent)"
        )
    )


def test_sharp_areas(page: Page) -> None:
    """B9: the button and S switch the overlay; the three sharpest tiles have a 3 px blue box;
    a number only on the tile under the pointer."""
    world = _world(page)
    world.tiles[PICK] = TILES
    world.open()
    button = _sharp(page)
    expect(button).to_have_attribute("aria-pressed", "false")
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(_overlay(page)).to_have_count(0)
    button.click()
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(button).to_have_text(SHARP)  # the same words, on or off
    expect(button).to_be_focused()
    expect(_cells(page)).to_have_count(24)
    expect(_overlay(page)).to_have_attribute("aria-hidden", "true")
    assert _boxed(page) == [3, 5, 9]  # the tie at 40 goes to the earlier tile
    keep = _token(page, "keep")
    for n in (3, 5, 9):
        cell = _cells(page).nth(n)
        for side in ("top", "right", "bottom", "left"):
            # The 10th tile is under the 4th: they share one 3 px edge, the 4th's, not two.
            width = "0px" if (n, side) == (9, "top") else "3px"
            expect(cell).to_have_css(f"border-{side}-width", width)
            expect(cell).to_have_css(f"border-{side}-color", keep)
            expect(cell).to_have_css(f"border-{side}-style", "solid")
    expect(_cells(page).nth(0)).to_have_css("border-top-width", "0px")
    # No numbers, until the pointer is on a tile.
    page.mouse.move(0, 0)
    assert _numbers_seen(page) == []
    _cells(page).nth(3).hover()
    score = _cells(page).nth(3).locator(".sharp-score")
    expect(score).to_be_visible()
    expect(score).to_have_text("86%")
    assert _numbers_seen(page) == ["86%"]
    expect(score).to_have_css(
        "font-size",
        page.evaluate("getComputedStyle(document.body).getPropertyValue('--fs-caption').trim()"),
    )
    expect(score).to_have_css("color", _token(page, "ink"))
    expect(score).to_have_css("background-color", _token(page, "card"))
    _cells(page).nth(9).hover()
    assert _numbers_seen(page) == ["100%"]
    _cells(page).nth(0).hover()
    assert _numbers_seen(page) == ["20%"]
    assert _overlay(page).evaluate("(grid) => grid.querySelector('[title]')") is None

    # S does what the button does.
    page.mouse.move(0, 0)
    page.keyboard.press("s")
    expect(button).to_have_attribute("aria-pressed", "false")
    expect(_overlay(page)).to_have_count(0)
    page.keyboard.press("S")
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)
    for key in ("Meta+s", "Control+s", "Alt+s"):
        page.keyboard.press(key)
    round_trip(page)
    expect(button).to_have_attribute("aria-pressed", "true")
    for _ in range(4):
        page.keyboard.down("s")  # held: one press
    page.keyboard.up("s")
    expect(button).to_have_attribute("aria-pressed", "false")
    page.wait_for_timeout(600)  # not a second click of the first one
    button.dblclick()  # one press too
    page.wait_for_timeout(100)
    expect(button).to_have_attribute("aria-pressed", "true")


def _fits(page: Page) -> None:
    """The overlay is where the picture is drawn, not on the mat around it, to a pixel."""
    _shown(page, _big(page))

    def fitted() -> bool:
        # Both asked at once: while the pile slides in, the picture moves.
        got, want = page.evaluate(
            f"([grid, img]) => [({EDGES})(grid), ({DRAWN})(img)]",
            [_overlay(page).element_handle(), _big(page).element_handle()],
        )
        cells = _cells(page)
        first, last = cells.first.evaluate(EDGES), cells.last.evaluate(EDGES)
        return all(
            _near(a, b) for a, b in zip([*got, *first[:2], *last[2:]], want * 2, strict=True)
        )

    until(page, fitted)


@pytest.mark.parametrize("upright", [False, True], ids=["landscape", "portrait"])
def test_the_boxes_sit_on_the_picture(page: Page, upright: bool) -> None:
    """Review Focus 4: at 1440 and 1024, and after the window is made 1100 wide while on."""
    world = _world(page)
    if upright:
        world.portrait = {PICK}
    world.open()
    _sharp(page).click()
    expect(_cells(page)).to_have_count(24)
    expect(_big(page)).to_have_attribute("src", "/api/photos/2042/preview")
    for width, height in ((1440, 900), (1024, 768), (1100, 800)):
        page.set_viewport_size({"width": width, "height": height})
        _fits(page)
        frame = page.locator("main .pile-photo .photo-frame").evaluate(EDGES)
        got = _overlay(page).evaluate(EDGES)
        if upright:  # the mat is left and right of it, and the boxes aren't there
            assert got[0] > frame[0] + 20 and got[2] < frame[2] - 20
        assert frame[0] - 1 <= got[0] and got[2] <= frame[2] + 1
        assert frame[1] - 1 <= got[1] and got[3] <= frame[3] + 1
    # A new shot, and the thumbnail before the preview: still on the picture.
    world.holding = True
    _shot(page, "2041").click()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2041/thumb")
    _fits(page)
    world.release()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2041/preview")
    _fits(page)


def test_it_stays_on_across_shots_and_piles(page: Page) -> None:
    """B9: as set while the screen is open; off again when it is opened again."""
    world = _world(page)
    world.open()
    page.keyboard.press("s")
    expect(_cells(page)).to_have_count(24)
    _shot(page, "2041").click()
    expect(_sharp(page)).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)
    _fits(page)
    _press(page, "Next pile")
    expect(_title(page)).to_have_text("Burst of 4 at 7:45am")
    expect(_sharp(page)).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)
    _fits(page)
    page.keyboard.press("a")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 157 of 212")
    expect(_sharp(page)).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)
    _fits(page)
    page.get_by_role("link", name="Home").click()
    expect(page.locator("main h1")).to_have_text("Home")
    page.get_by_role("link", name=re.compile("Bursts")).first.click()
    expect(_sharp(page)).to_have_attribute("aria-pressed", "false")
    expect(_overlay(page)).to_have_count(0)


def test_a_photo_without_sharp_areas(page: Page) -> None:
    world = _world(page)
    world.tiles[PICK] = None
    world.tiles[2043] = [0.0] * 24  # nothing sharp anywhere: nothing to box either
    world.open()
    button = _sharp(page)
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(_reason(page)).to_have_text(
        f"DSCF2042 is the sharpest of the three, with no blown highlights. {NO_AREAS}"
    )
    page.keyboard.press("s")
    button.click(force=True)  # aria-disabled: Playwright wouldn't click it otherwise
    round_trip(page)
    expect(button).to_have_attribute("aria-pressed", "false")
    expect(_overlay(page)).to_have_count(0)

    # On for a shot that has them; off, and greyed, for one that hasn't; on again after.
    _shot(page, "2041").click()
    expect(button).not_to_have_attribute("aria-disabled", "true")
    expect(_reason(page)).to_have_text("DSCF2041 is a hair softer than the sharpest.")
    page.keyboard.press("s")
    expect(_cells(page)).to_have_count(24)
    _shot(page, "2043").click()
    expect(button).to_have_attribute("aria-disabled", "true")
    expect(button).to_have_attribute("aria-pressed", "false")
    expect(_overlay(page)).to_have_count(0)
    expect(_reason(page)).to_have_text(f"DSCF2043 is blurry, probably a miss. {NO_AREAS}")
    _shot(page, "2041").click()
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)


def test_s_while_the_details_are_on_their_way(page: Page) -> None:
    """The button says on at once; the boxes come with the scores, on the picture."""
    world = _world(page)
    world.tiles[PICK] = TILES
    world.holding_details = True
    world.open()
    until(page, lambda: len(world.held_details) == 1)
    page.keyboard.press("s")
    expect(_sharp(page)).to_have_attribute("aria-pressed", "true")
    expect(_overlay(page)).to_have_count(0)
    world.release_details()
    expect(_cells(page)).to_have_count(24)
    assert _boxed(page) == [3, 5, 9]
    _fits(page)


def test_details_that_cant_be_loaded(page: Page, problems: list[str]) -> None:
    """S was pressed, then the scores couldn't be had: the button isn't left on with nothing
    drawn, the reason line says so, and the next time the shot is on show they are asked for
    again."""
    world = _world(page)
    world.holding_details = True
    world.details_fail = {PICK}
    world.open()
    until(page, lambda: len(world.held_details) == 1)
    page.keyboard.press("s")
    expect(_sharp(page)).to_have_attribute("aria-pressed", "true")
    world.release_details()
    expect(_sharp(page)).to_have_attribute("aria-pressed", "false")
    expect(_sharp(page)).to_have_attribute("aria-disabled", "true")
    expect(_overlay(page)).to_have_count(0)
    expect(_reason(page)).to_have_text(
        f"DSCF2042 is the sharpest of the three, with no blown highlights. {NO_AREAS}"
    )
    world.details_fail = set()
    _shot(page, "2041").click()
    expect(_cells(page)).to_have_count(24)  # still on, as set
    _shot(page, "2042").click()
    expect(_sharp(page)).not_to_have_attribute("aria-disabled", "true")
    expect(_sharp(page)).to_have_attribute("aria-pressed", "true")
    expect(_cells(page)).to_have_count(24)
    expect(_reason(page)).to_have_text(
        "DSCF2042 is the sharpest of the three, with no blown highlights."
    )
    only_failed_requests(problems)


def test_a_new_scan_keeps_the_boxes_until_new_ones_come(page: Page) -> None:
    """No flicker: the old boxes stay on show while the photo's scores are asked for again,
    then the new ones take their place."""
    world = _world(page)
    world.open()
    page.keyboard.press("s")
    expect(_cells(page)).to_have_count(24)
    old = _boxed(page)
    assert old != [3, 5, 9]
    page.evaluate("""() => {
      window.gone = 0;
      new MutationObserver((changes) => {
        for (const change of changes) {
          for (const node of change.removedNodes) {
            if (node.classList?.contains("sharp-areas") && !node.isConnected) window.gone += 1;
          }
        }
      }).observe(document.querySelector("main"), { childList: true, subtree: true });
    }""")
    world.tiles[PICK] = TILES
    world.holding_details = True
    asked = len(_mine(world))
    _a_new_scan(page, world)
    until(page, lambda: len(_mine(world)) > asked)
    until(page, lambda: len(world.held_details) >= 1)
    page.wait_for_timeout(300)
    expect(_cells(page)).to_have_count(24)
    assert _boxed(page) == old
    assert page.evaluate("window.gone") == 0
    world.release_details()
    until(page, lambda: _boxed(page) == [3, 5, 9])
    expect(_sharp(page)).to_have_attribute("aria-pressed", "true")
    _fits(page)


def test_a_mark_made_during_a_new_scan_moves_in(page: Page) -> None:
    """The pile came again while the mark was made: the mark still moves in (--t-mark)."""
    world = _world(page)
    world.open()
    _watch_motion(page)
    world.holding_marks = True
    page.keyboard.press("p")
    until(page, _sent(world, 1))
    before = len(_mine(world))
    _a_new_scan(page, world)
    until(page, lambda: len(_mine(world)) > before)
    page.wait_for_timeout(300)
    world.release_marks()
    expect(_shot(page, "2042")).to_have_class(re.compile(r"\bkept\b"))
    until(page, lambda: _motion(page, "mark-in", "shot-badge") == {"0.15s"})


# --- Screenshots (docs/CONTRIBUTING.md §4) ----------------------------------------------------------


def _tab_to(page: Page, target: Locator) -> None:
    """Moves the keyboard focus to `target` with Tab alone, as a user would."""
    page.locator("body").focus()
    page.evaluate("document.activeElement?.blur()")
    for _ in range(80):
        page.keyboard.press("Tab")
        if target.evaluate("(node) => node === document.activeElement"):
            expect(target).to_be_focused()
            return
    raise AssertionError("Tab never got there")


def _settled(page: Page, photo_id: int | None = PICK) -> None:
    """The preview is in, the details are drawn and nothing moves any more."""
    if photo_id is not None:
        expect(_big(page)).to_have_attribute("src", f"/api/photos/{photo_id}/preview")
        _shown(page, _big(page))
        expect(_card(page, "About this shot")).to_contain_text("MB")
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)


def _shoot_hovering(page: Page, name: str, target: Locator) -> None:
    """As shoot(), with the pointer put on `target` again at each size."""
    folder = os.environ.get("CULLER_SHOTS")
    if not folder:
        return
    for scheme in SCHEMES:
        page.emulate_media(color_scheme=scheme)
        for width, height in SIZES:
            page.set_viewport_size({"width": width, "height": height})
            _fits(page)
            target.hover()
            page.screenshot(path=Path(folder) / f"{name}-{scheme}-{width}.png")
    page.emulate_media(color_scheme="light")
    page.set_viewport_size({"width": 1440, "height": 900})


def _start_again(world: PileWorld) -> None:
    """The reference libraries, with nothing marked since."""
    reference = _reference_world()
    world.libraries = [row for row, _ in reference]
    world.piles = {row["id"]: piles for row, piles in reference}


def test_screenshots_of_bursts(page: Page, problems: list[str]) -> None:
    """Every state of the screen, with the focus on a control reached with Tab. With
    CULLER_SHOTS set: 11 states, light and dark, 1440 and 1024 px wide."""
    world = _world(page)
    world.piles[2][54] = _reference(_2041="keep")
    world.open()
    _settled(page)
    keep_pick = page.get_by_role("button", name=KEEP_PICK)
    _tab_to(page, keep_pick)
    shoot(page, "bursts-pile")

    _shot(page, "2041").click()
    _settled(page, 2041)
    _tab_to(page, _shot(page, "2041"))
    expect(page.locator("main .pile-photo .pill-mark")).to_have_text("Kept")
    shoot(page, "bursts-other-shot")

    _shot(page, "2042").click()
    page.keyboard.press("a")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 156 of 212")
    _press(page, "Back")
    expect(page.locator("main .pile-meta span").first).to_have_text("Pile 155 of 212")
    _settled(page)
    expect(_shot(page, "2043").locator(".pile-shot-frame")).to_have_css("opacity", "0.55")
    _tab_to(page, page.get_by_role("button", name="Next pile"))
    shoot(page, "bursts-decided")

    _start_again(world)
    world.tiles[PICK] = TILES
    page.reload()
    _settled(page)
    _sharp(page).click()
    expect(_cells(page)).to_have_count(24)
    _tab_to(page, _sharp(page))
    _shoot_hovering(page, "bursts-sharp-areas", _cells(page).nth(3))

    world.portrait = {PICK}
    page.reload()
    _settled(page)
    _sharp(page).click()
    expect(_cells(page)).to_have_count(24)
    page.mouse.move(0, 0)
    _tab_to(page, _sharp(page))
    shoot(page, "bursts-portrait")

    many = _pile(
        1,
        "lookalikes",
        _photo(900, "Beach 900.jpg", f"{DAY} 18:00:00", note="Our pick",
               line="has the best mix of sharpness, light and detail."),
        *[_photo(900 + n, f"Beach {900 + n}.jpg", f"{DAY} 18:{n:02}:00") for n in range(1, 40)],
    )  # fmt: skip
    world.libraries = [a_library(1, "Trips")]
    world.piles = {1: [many, _plain(2)]}
    page.reload()
    expect(_title(page)).to_have_text("40 lookalikes")
    _settled(page, 900)
    _tab_to(page, _shot(page, "901"))
    shoot(page, "bursts-lookalikes-40")

    broken = {"error": {"code": "unreadable", "message": "Couldn't read the file: it is damaged."}}
    _start_again(world)
    world.preview_plan[PICK] = [(422, broken)] * 20
    world.no_thumb = {PICK, 2043}
    page.reload()
    expect(_reason(page)).to_have_text("DSCF2042 Couldn't read the file: it is damaged.")
    _settled(page, None)
    _tab_to(page, _shot(page, "2043"))
    shoot(page, "bursts-broken-picture")
    world.preview_plan = {}
    world.no_thumb = set()

    world.libraries = [a_library(1, "2023", sorted=False)]
    world.piles = {1: [_plain(1)]}
    page.reload()
    expect(_title(page)).to_have_text("Not known yet")
    _tab_to(page, page.get_by_role("link", name="Go to Home"))
    shoot(page, "bursts-not-known")

    world.libraries = [a_library(1, "2023")]
    world.piles = {1: []}
    page.reload()
    expect(_title(page)).to_have_text("No bursts or lookalikes")
    _tab_to(page, page.get_by_role("link", name="Go to Home"))
    shoot(page, "bursts-none")

    world.libraries = [a_library(1, "2023", keep=1094, set_aside=603)]
    world.piles = {1: [_plain(1, decided=True), _reference(2, _2042="keep", _2041="keep",
                                                            _2043="set_aside")]}  # fmt: skip
    page.reload()
    expect(_title(page)).to_have_text("Every pile is decided")
    _tab_to(page, page.get_by_role("button", name="Go through them again"))
    shoot(page, "bursts-all-decided")

    first, second = _reference_world()
    first[0].update(bursts=40, lookalikes=0)
    second[0].update(bursts=48, lookalikes=10)
    world.libraries = [first[0], second[0]]
    world.piles = {1: first[1], 2: second[1]}
    world.open("home")
    link = _card(page, "Bursts").get_by_role("link", name="Go through them")
    expect(link).to_have_attribute("href", "#/bursts")
    until(page, lambda: page.evaluate("document.getAnimations().length") == 0)
    _tab_to(page, link)
    shoot(page, "home-with-links")
    only_failed_requests(problems)
