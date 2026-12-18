"""The Copies screen, looking (C4, C5, C11, C12; sketches F, G, K): one set of copies at a time,
with a made-up server. Deciding is in its own tests."""

from __future__ import annotations

import copy
import re
from datetime import datetime
from typing import Any, Final
from urllib.parse import parse_qs, urlparse

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from tests.browser.shots import SCHEMES, shoot
from tests.browser.test_api import _only_failed_requests, _round_trip, _until
from tests.browser.test_bursts import _bar_is_one_row, _library, _picture
from tests.browser.test_home import _card, _css_of, _rgb, _texts
from tests.browser.test_shell import PAIRS, STICKS_OUT, _luminance

pytestmark = pytest.mark.browser

Json = dict[str, Any]
DAY: Final = "2024-11-02"
LINE: Final = "The same photo, byte for byte, in three places. Keep one and set the others aside."
HINTS: Final = "Shortcuts: P keep, X set aside, A keep this copy"
SHORT_HINTS: Final = "P keep · X set aside · A this copy"
RAW_WHY: Final = "is our pick: it has its RAW file with it."
INVALID: Final = {"error": {"code": "invalid", "message": "Culler didn't understand that."}}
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
    first = _library(1, "2023", copy_sets=10, set_aside_bytes=1_000_000_000)
    second = _library(2, "Wedding copy", copy_sets=1230, set_aside_bytes=2_100_000_000)
    left = {1003, *range(1100, 1156)}
    wedding = [
        _plain(1001, decided=True),
        _reference(),
        *[_plain(n, decided=n not in left) for n in range(1003, 2231)],
    ]
    return [(first, [_plain(n, decided=True) for n in range(1, 11)]), (second, wedding)]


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
        self.job: Json | None = None
        page.clock.set_fixed_time(datetime(2024, 12, 1, 10, 0))  # 2024 is this year
        page.route("**/api/libraries", self._libraries)
        page.route(re.compile(r"/api/libraries/\d+/piles\?"), self._piles)
        page.route(re.compile(r"/api/libraries/\d+/copies\?"), self._copies)
        page.route(re.compile(r"/api/photos/\d+/thumb$"), self._thumb)
        page.route(re.compile(r"/api/photos/\d+/preview$"), self._preview)
        page.route("**/api/job", lambda route: route.fulfill(json={"job": self.job}))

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
        route.fulfill(
            json={
                "sets": copy.deepcopy(page),
                "next": page[-1]["id"] if len(chosen) > limit else None,
                "total": len(rows),
                "left": sum(r["left"] for r in rows),
                "bytes_back": sum(p["bytes"] for r in rows for p in r["photos"][1:]),
            }
        )

    def _thumb(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        if photo in self.no_thumb:
            route.fulfill(status=404, json=NO_PICTURE)
        else:
            route.fulfill(body=_picture(self._seed(photo)), content_type="image/jpeg")

    def _preview(self, route: Route) -> None:
        photo = int(route.request.url.split("/")[-2])
        self.previews.append(photo)
        plan = self.preview_plan.get(photo)
        if plan:
            status, answer = plan.pop(0)
            route.fulfill(status=status, json=answer)
        else:
            picture = _picture(self._seed(photo), 600, 400)
            route.fulfill(body=picture, content_type="image/jpeg")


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
    assert page.locator(".hints").inner_text() == HINTS
    assert _bar_is_one_row(page)

    page.set_viewport_size({"width": 1024, "height": 768})
    assert page.locator(".hints").inner_text() == SHORT_HINTS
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
    CopyWorld(page, (_library(1, "2023", copy_sets=1), [many])).open()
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
    expect(page.locator(".hints-long b")).to_have_text(["P", "X", "A"])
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
    CopyWorld(page, (_library(1, "2023", copy_sets=1), [two])).open()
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
        (_library(2, "Wedding copy", copy_sets=1), [_reference(1, _2043="set_aside")]),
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
    world = CopyWorld(page, (_library(2, "Wedding copy", copy_sets=1), [_reference(1)]))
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
    _rows(page).first.press("Space")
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
    CopyWorld(page, (_library(2, "Wedding copy", copy_sets=1), [one])).open()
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
    CopyWorld(page, (_library(2, "Wedding copy", copy_sets=1), [one])).open()
    expect(_reason(page)).to_have_text(f"DSCF2042.JPG {why}")


def test_a_pick_at_the_top_of_the_library(page: Page) -> None:
    """Another copy names the library for the folder of our pick."""
    one = _set(1, _copy(1, ""), _copy(2, "Backup"))
    CopyWorld(page, (_library(2, "Wedding copy", copy_sets=1), [one])).open()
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
    world.libraries = [_library(2, "Wedding copy", copy_sets=2)]
    page.reload()
    expect(_title(page)).to_have_text("Three copies of DSCF2042")
    assert _texts(_card(page, "Up next")) == ["Up next", "Nothing after this one."]
    expect(_card(page, "Up next").locator("img")).to_have_count(0)


def test_up_next_at_the_top_of_the_library(page: Page) -> None:
    two = [_reference(1), _set(2, _copy(7, ""), _copy(8, "B"))]
    CopyWorld(page, (_library(2, "Wedding copy", copy_sets=2), two)).open()
    assert _texts(_card(page, "Up next")) == ["Up next", "2 copies, in Wedding copy"]


# --- Moving ------------------------------------------------------------------------------


def _small_world(page: Page) -> CopyWorld:
    """Four sets in two libraries: 1, 3 and 4 are left."""
    return CopyWorld(
        page,
        (_library(1, "2023", copy_sets=2), [_plain(1), _plain(2, decided=True)]),
        (_library(2, "Wedding copy", copy_sets=2), [_plain(1001), _reference(1002)]),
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
        page, (_library(1, "2023", copy_sets=2), [_plain(1, decided=True), _plain(2)])
    )
    world.open()
    assert _texts(_card(page, "Up next")) == ["Up next", "Nothing after this one."]
    expect(page.get_by_role("button", name="Next set")).to_have_attribute("aria-disabled", "true")
    expect(_meta(page).first).to_have_text("2 of 2")


# --- States ------------------------------------------------------------------------------


def _state(page: Page) -> list[str]:
    return _texts(page.locator("main .card"))


def test_the_copies_states(page: Page) -> None:
    """Sketch K."""
    world = CopyWorld(page, (_library(1, "2023", sorted=False), [_plain(1)]))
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

    world.libraries = [_library(1, "2023")]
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

    world.libraries = [_library(1, "2023", keep=1094, set_aside=603, copy_sets=2)]
    world.sets = {1: [_plain(1, decided=True), _reference(2, _2042="keep", _2043="set_aside",
                                                         _2044="set_aside")]}  # fmt: skip
    page.reload()
    expect(_title(page)).to_have_text("Every copy is decided")
    assert _state(page) == [
        "Every copy is decided",
        "Kept 1,096, set aside 606. Nothing is deleted until you say so.",
        "Go through them again",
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
        (_library(1, "2023", copy_sets=0), []),
        (_library(2, "Wedding copy", sorted=False), [_plain(1)]),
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
    CopyWorld(page, (_library(1, "2023", copy_sets=0), [])).open("home")
    expect(_card(page, "Copies").get_by_role("link")).to_have_count(0)
    expect(_card(page, "Copies")).to_contain_text("photos you have more than once")


# --- Pictures ----------------------------------------------------------------------------


def test_pictures_that_are_slow_or_broken(page: Page, problems: list[str]) -> None:
    """B6 on Copies: a 503 keeps the thumbnail and asks again, a 422 says why in words, a
    missing thumbnail leaves the mat."""
    world = CopyWorld(
        page,
        (_library(2, "Wedding copy", copy_sets=2), [_reference(1), _set(2, _copy(7, "A"),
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
    # no thumbnail either. Each failed request is answered before the test ends.
    _rows(page).nth(2).click()
    expect(_big(page)).to_be_hidden()
    expect(_big(page)).to_have_attribute("src", "/api/photos/2044/thumb")
    frame = page.locator("main .pile-photo .photo-frame")
    assert _css_of(frame, "background-color") == _token(page, "photo-mat")
    expect(_reason(page)).to_have_text("DSCF2042.JPG Couldn't read the file: it is damaged.")
    _until(page, lambda: world.previews.count(2044) == 2)
    shot = _card(page, "Up next").locator(".next-shot")
    expect(shot.locator("img")).to_have_count(0)
    assert _css_of(shot, "background-color") == _token(page, "photo-mat")
    _only_failed_requests(problems)


# --- Safety of names ---------------------------------------------------------------------


def test_names_and_folders_with_html_in_them(page: Page, problems: list[str]) -> None:
    """Review Focus 1: as text, everywhere, and told apart by folder."""
    library = "<i>Ana</i> & co"
    one = _set(1, _copy(1, HTML, f"{HTML}.JPG"), _copy(2, "", f"{HTML}.JPG"))
    nxt = _set(2, _copy(3, HTML, "a.jpg"), _copy(4, "B", "a.jpg"))
    world = CopyWorld(page, (_library(1, library, copy_sets=2), [one, nxt]))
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
    expect(page.locator("main img[src=x]")).to_have_count(0)
    _round_trip(page)
    assert problems == []


# --- Requests ----------------------------------------------------------------------------


def test_only_two_sets_are_asked_for(page: Page) -> None:
    """C4: each request of the screen asks for the set on screen and the one after it."""
    world = _world(page)
    world.open()
    for _ in range(3):
        _press(page, "Next set")
        _round_trip(page)
    _press(page, "Back")
    _round_trip(page)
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
    _only_failed_requests(problems)
