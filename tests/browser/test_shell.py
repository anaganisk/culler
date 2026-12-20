"""The shell in a real browser: top bar, grid, themes, dialog and toast (docs/DESIGN.md)."""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Error, Page, Request, expect

from tests.browser.conftest import new_tab, shell_only
from tests.browser.helpers import round_trip, until
from tests.browser.shots import SCHEMES, shoot

pytestmark = pytest.mark.browser


@pytest.fixture(autouse=True)
def _shell_only(page: Page) -> None:
    shell_only(page)


SCREENS: Final = {
    "home": "Home",
    "bursts": "Bursts",
    "copies": "Copies",
    "soft": "Soft",
    "keepers": "Keepers",
    "holding": "Holding area",
    "photos": "Every photo",
}
WIDTHS: Final = (1440, 1024, 800)

# One of everything the shell offers, the way a later screen would use it.
SAMPLE: Final = """async () => {
  const { el } = await import("/app/js/dom.js");
  const { setActive, setHints, setScreen } = await import("/app/js/shell.js");
  const { openDialog } = await import("/app/js/ui.js");
  const ask = el("button", { class: "btn btn-set-aside", type: "button" }, "Set this one aside");
  ask.onclick = () => openDialog({
    title: "Send 3 photos to Trash?",
    body: "You can still get them back from the Trash.",
    actions: [
      { label: "Cancel" },
      { label: "Send to Trash", kind: "primary", onClick: () => { window.sent = true; } },
    ],
  });
  setActive("bursts", "58 left");
  setHints([["P", "keep"], ["X", "set aside"], ["A", "keep our pick"]],
           { screen: "Bursts", allKeys: [["P", "Keep the shot on show"]] });
  setScreen(
    el("section", { class: "card span-7" },
      el("h1", {}, "Burst of 3 at 7:42am"),
      el("p", {}, "Three shots in just over a second.")),
    el("section", { class: "card span-5 stack" },
      el("button", { class: "btn btn-primary", type: "button" }, "Keep our pick"),
      ask,
      el("p", { class: "reassure" }, "Nothing is deleted until you say so.")),
    el("section", { class: "card span-12" },
      el("h2", {}, "So far"),
      el("dl", { class: "stat-list" },
        el("dt", {}, "Kept"), el("dd", {}, "1,094"),
        el("dt", {}, "Set aside"), el("dd", {}, "603"))),
  );
}"""

TOAST: Final = "async (text) => (await import('/app/js/ui.js')).toast(text)"


def _open(page: Page, screen: str = "home", width: int = 1440) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    page.goto(f"/#/{screen}")
    expect(page.get_by_role("heading", level=1)).to_be_visible()


def _sample(page: Page, width: int = 1440) -> None:
    _open(page, "bursts", width)
    page.evaluate(SAMPLE)


def _css(page: Page, selector: str, name: str) -> str:
    script = "([s, name]) => getComputedStyle(document.querySelector(s)).getPropertyValue(name)"
    return str(page.evaluate(script, [selector, name]))


@pytest.fixture
def saved_theme(page: Page, culler_app: str) -> Iterator[None]:
    """For tests that save a theme: puts it back, because they all share one Culler."""
    yield
    with urllib.request.urlopen(culler_app, timeout=10) as answer:
        token = re.search(r'name="culler-token" content="([\w-]+)"', answer.read().decode())
    assert token is not None
    request = urllib.request.Request(
        f"{culler_app}/api/preferences",
        data=json.dumps({"theme": "system"}).encode(),
        headers={"X-Culler-Token": token[1], "Content-Type": "application/json"},
        method="PUT",
    )
    urllib.request.urlopen(request, timeout=10).close()


# --- The tests' own tools --------------------------------------------------------------


def test_problems_in_the_page_are_noticed(page: Page, problems: list[str]) -> None:
    _open(page)
    page.evaluate("console.error('one')")
    page.evaluate("setTimeout(() => { throw new Error('two'); })")
    page.wait_for_function("() => true")
    with pytest.raises(Error):
        page.goto("http://127.0.0.1:1/three")  # nothing listens there
    seen = " ".join(problems)
    assert "console: one" in seen
    assert "page: two" in seen
    assert "request: http://127.0.0.1:1/three" in seen
    problems.clear()


def test_shoot(page: Page, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _open(page)
    monkeypatch.delenv("CULLER_SHOTS", raising=False)
    shoot(page, "shell")
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setenv("CULLER_SHOTS", str(tmp_path))
    shoot(page, "shell")
    assert sorted(file.name for file in tmp_path.iterdir()) == [
        "shell-dark-1024.png",
        "shell-dark-1440.png",
        "shell-light-1024.png",
        "shell-light-1440.png",
    ]
    assert page.viewport_size == {"width": 1440, "height": 900}


# --- Type --------------------------------------------------------------------------------


def test_nunito_sans_is_really_used(page: Page) -> None:
    _sample(page)
    page.evaluate("document.fonts.ready")
    assert page.evaluate("document.fonts.check('900 32px \"Nunito Sans\"')")
    # What the letters were drawn with, not just what the styles ask for.
    devtools = page.context.new_cdp_session(page)
    devtools.send("DOM.enable")
    devtools.send("CSS.enable")
    root = devtools.send("DOM.getDocument")["root"]["nodeId"]
    for selector in ("h1", "p", ".btn", ".nav-pill", ".logo"):
        node = devtools.send("DOM.querySelector", {"nodeId": root, "selector": selector})
        used: list[Any] = devtools.send("CSS.getPlatformFontsForNode", node)["fonts"]
        assert used, selector
        for font in used:
            assert font["isCustomFont"], (selector, font)
            assert font["familyName"].startswith("Nunito Sans"), (selector, font)


@pytest.mark.parametrize(
    ("selector", "size", "weight"),
    [
        (".logo", "19px", "900"),
        (".nav-pill[aria-current]", "14.5px", "800"),
        (".nav-pill:not([aria-current])", "14.5px", "700"),
        (".hints", "13.5px", "400"),
        ("h1", "32px", "900"),
        ("h2", "15.5px", "900"),
        ("section p", "14.5px", "400"),
        (".reassure", "13px", "400"),
        (".btn-primary", "16px", "800"),
        (".btn-set-aside", "14.5px", "700"),
        (".stat-list dd", "13.5px", "700"),
    ],
)
def test_type_sizes(page: Page, selector: str, size: str, weight: str) -> None:
    _sample(page)
    assert _css(page, selector, "font-size") == size
    assert _css(page, selector, "font-weight") == weight


# --- Top bar -----------------------------------------------------------------------------


def test_top_bar(page: Page) -> None:
    _open(page)
    bar = page.get_by_role("banner")
    box = bar.bounding_box()
    assert box is not None
    assert (box["x"], box["y"], box["width"]) == (0, 0, 1440)
    assert box["height"] == pytest.approx(56, abs=4)  # 59 on the approved artboard
    expect(bar).to_contain_text("Culler")
    links = bar.get_by_role("navigation").get_by_role("link")
    expect(links).to_have_text(list(SCREENS.values()))
    hrefs = [link.get_attribute("href") for link in links.all()]
    assert hrefs == [f"#/{name}" for name in SCREENS]


def test_the_active_pill(page: Page) -> None:
    _open(page)
    active = page.locator(".nav-pill[aria-current=page]")
    for name, label in SCREENS.items():
        page.get_by_role("navigation").get_by_role("link", name=label).click()
        expect(active).to_have_text(label)
        expect(page.get_by_role("heading", level=1)).to_have_text(label)
        assert page.url.endswith(f"#/{name}")
    assert _css(page, ".nav-pill[aria-current]", "background-color") == "rgb(31, 31, 29)"
    assert _css(page, ".nav-pill[aria-current]", "color") == "rgb(255, 255, 255)"


@pytest.mark.parametrize("address", ["/", "/#/nothing", "/#/constructor", "/#home"])
def test_any_other_address_is_home(page: Page, address: str) -> None:
    page.goto(address)
    expect(page.locator(".nav-pill[aria-current=page]")).to_have_text("Home")


def test_the_count_is_on_the_active_pill_only(page: Page) -> None:
    _open(page)
    set_active = """async ([name, count]) => {
      const { setActive } = await import("/app/js/shell.js");
      setActive(name, count);
    }"""
    pills = page.locator(".nav-pill")
    page.evaluate(set_active, ["bursts", "58 left"])
    labels = list(SCREENS.values())
    expect(pills).to_have_text([labels[0], "Bursts 58 left", *labels[2:]])
    page.evaluate(set_active, ["copies", None])
    expect(pills).to_have_text(labels)
    expect(page.locator(".nav-pill[aria-current]")).to_have_text("Copies")


def test_the_shortcut_line(page: Page) -> None:
    _open(page)
    expect(page.locator(".hints")).to_be_hidden()  # no keys on this screen
    expect(page.locator("#all-keys")).to_have_count(0)
    _sample(page)
    hints = page.locator(".hints")
    expect(hints.locator(".hints-long")).to_have_text(
        "Shortcuts: P keep, X set aside, A keep our pick"
    )
    # Below 1280 px the shorter line; without a short word, the word itself.
    expect(hints.locator(".hints-short")).to_have_text("P keep · X set aside · A keep our pick")
    pill = page.locator("#all-keys")
    expect(pill).to_have_text("Keys")
    expect(pill).to_have_class("btn btn-small")
    line = hints.locator(".hints-long").bounding_box()
    keys = pill.bounding_box()
    toggle = page.get_by_role("button", name="Dark theme").bounding_box()
    left = hints.bounding_box()
    assert line is not None and keys is not None
    assert toggle is not None and left is not None
    assert line["x"] + line["width"] < keys["x"]  # after the line
    assert left["x"] + left["width"] < toggle["x"]
    assert toggle["x"] + toggle["width"] == pytest.approx(1440 - 22, abs=1)
    page.evaluate("""async () => (await import("/app/js/shell.js")).setHints()""")
    expect(hints).to_be_hidden()
    expect(page.locator("#all-keys")).to_have_count(0)


# K15: each screen's lines, long and short.
HINTS: Final = {
    "bursts": (
        "Shortcuts: P keep, X set aside, U clear, 1\N{EN DASH}5 stars, A keep our pick, "
        "S sharp areas",
        "P keep · X set aside · U clear · 1\N{EN DASH}5 stars · A our pick · S sharp",
    ),
    "copies": (
        "Shortcuts: P keep, X set aside, U clear, A keep this copy",
        "P keep · X set aside · U clear · A this copy",
    ),
    "soft": (
        "Shortcuts: P keep anyway, X set aside, U clear, 1\N{EN DASH}5 stars, S sharp areas",
        "P keep · X set aside · U clear · 1\N{EN DASH}5 stars · S sharp",
    ),
    "photos": (
        "Shortcuts: P keep, X set aside, U clear, 1\N{EN DASH}5 stars",
        "P keep · X set aside · U clear · 1\N{EN DASH}5 stars",
    ),
}
HINTS["keepers"] = HINTS["photos"]
# Measured (K15): from 900 to 1279 px no screen's shorter line fits the bar in one row beside
# the "Keys" pill, so only the pill shows there (hints-keys-only); from 1280 px the long line
# of Bursts and Soft doesn't fit either, so their short line shows there (hints-short-only).
KEYS_ONLY: Final = set(HINTS)
SHORT_ONLY: Final = {"bursts", "soft"}


@pytest.mark.parametrize("name", [*HINTS, "home", "holding"])
def test_shortcut_hints(page: Page, name: str) -> None:
    """K15: each screen's lines and the "Keys" pill after them; the top bar is one row at 900,
    1024, 1279, 1280 and 1440 px, with a line or only the pill where a line would wrap it. Home
    and the Holding area have no keys."""
    # Here, not at the top: those modules use this one's tools.
    from tests.browser.holding_helpers import open_holding
    from tests.browser.test_bursts import PileWorld, _reference_world
    from tests.browser.test_stars import ALL

    page.unroute("**/app/js/main.js")  # the real screens, with made-up servers
    page.set_viewport_size({"width": 1440, "height": 900})
    hints = page.locator(".hints")
    if name == "holding":
        open_holding(page)
    elif name == "home":
        PileWorld(page, *_reference_world()).open("home")
    else:
        ALL[name](page)
    if name not in HINTS:
        round_trip(page)
        expect(hints).to_be_hidden()
        expect(page.locator("#all-keys")).to_have_count(0)
        return
    long, short = HINTS[name]
    expect(hints.locator(".hints-long")).to_have_text(long)
    expect(hints.locator(".hints-short")).to_have_text(short)
    for width in (1440, 1280, 1279, 1024, 900):
        page.set_viewport_size({"width": width, "height": 900})
        wide = width >= 1280
        expect(page.locator("#all-keys")).to_be_visible()
        expect(hints.locator(".hints-long")).to_be_visible(visible=wide and name not in SHORT_ONLY)
        shows_short = name in SHORT_ONLY if wide else name not in KEYS_ONLY
        expect(hints.locator(".hints-short")).to_be_visible(visible=shows_short)
        assert page.evaluate(ONE_ROW), width
        bar = "document.querySelector('.top-bar')"
        assert page.evaluate(f"{bar}.scrollWidth <= {bar}.clientWidth"), width
    # The measure: without its class a line would wrap the bar, at 900 and at 1280 px.
    measure = "(name) => document.querySelector('.hints').classList.toggle(name)"
    page.evaluate(measure, "hints-keys-only")
    expect(hints.locator(".hints-short")).to_be_visible()
    assert not page.evaluate(ONE_ROW)
    page.evaluate(measure, "hints-keys-only")
    if name in SHORT_ONLY:
        page.set_viewport_size({"width": 1280, "height": 900})
        page.evaluate(measure, "hints-short-only")
        expect(hints.locator(".hints-long")).to_be_visible()
        assert not page.evaluate(ONE_ROW)


# The most a top bar holds: the longest count on any pill, and the longest shortcut lines of
# the screen (K15): those of Bursts, and on Every photo and Keepers those of the grid.
LONGEST_BAR: Final = """async ([name, count]) => {
  const { setActive, setHints } = await import("/app/js/shell.js");
  setActive(name, count);
  const grid = ["photos", "keepers"].includes(name);
  const keys = [["P", "keep"], ["X", "set aside"], ["U", "clear"], ["1\N{EN DASH}5", "stars"]];
  if (!grid) keys.push(["A", "keep our pick", "our pick"], ["S", "sharp areas", "sharp"]);
  setHints(keys, { screen: "Bursts", allKeys: [["P", "keep"]], keysOnly: true,
                   shortOnly: !grid });
}"""

ONE_ROW: Final = """() => {
  const parts = [".logo", "nav", ".hints", ".top-bar-end > .btn"]
    .map((s) => document.querySelector(s));
  const mids = parts.map((n) => { const b = n.getBoundingClientRect();
                                  return b.top + b.height / 2; });
  return Math.max(...mids) - Math.min(...mids) < 4;
}"""


@pytest.mark.parametrize("width", [1440, 1400, 1399, 1360, 1300, 1280, 1279, 1024])
def test_the_top_bar_is_one_row_on_every_screen(page: Page, width: int) -> None:
    """User's choice (18 Dec): the top bar is one row, now with Every photo in it too. Below
    1400 px the active pill shows no count, and pills are closer (ruling, 18 Dec)."""
    _open(page, width=width)
    for name in SCREENS:
        count = "52,310 photos" if name == "photos" else "52,310 left"
        page.evaluate(LONGEST_BAR, [name, count])
        expect(page.locator(".hints")).to_be_visible()
        assert page.evaluate(ONE_ROW), name
        fits = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
        assert page.evaluate(fits), name
        assert page.evaluate(STICKS_OUT) == [], name


@pytest.mark.parametrize(("width", "seen", "padding"), [
    (1440, "Bursts 58 left", "6px 13px"),
    (1400, "Bursts 58 left", "6px 13px"),
    (1399, "Bursts", "6px 8px"),
    (1360, "Bursts", "6px 8px"),
    (1280, "Bursts", "6px 8px"),
    (1279, "Bursts", "6px 8px"),
    (1024, "Bursts", "6px 8px"),
])  # fmt: skip
def test_the_count_on_the_pill_below_1400(page: Page, width: int, seen: str, padding: str) -> None:
    """Below 1400 px the count is only hidden from sight: the pill's name stays the same."""
    _open(page, width=width)
    page.evaluate(LONGEST_BAR, ["bursts", "58 left"])
    active = page.locator(".nav-pill[aria-current=page]")
    assert active.inner_text().strip() == seen
    expect(page.get_by_role("link", name="Bursts 58 left", exact=True)).to_have_count(1)
    assert _css(page, ".nav-pill", "padding") == padding
    assert _css(page, ".nav-pill[aria-current]", "padding") == padding


# --- Theme -------------------------------------------------------------------------------

LIGHT_BG: Final = "rgb(241, 240, 236)"
DARK_BG: Final = "rgb(28, 28, 27)"


def test_the_page_follows_the_computer(page: Page) -> None:
    _open(page)
    assert _css(page, "body", "background-color") == LIGHT_BG
    expect(page.get_by_role("button", name="Dark theme")).to_be_visible()
    page.emulate_media(color_scheme="dark")
    assert _css(page, "body", "background-color") == DARK_BG
    expect(page.get_by_role("button", name="Light theme")).to_be_visible()


@pytest.mark.usefixtures("saved_theme")
def test_a_chosen_theme_stays(page: Page) -> None:
    _open(page)
    with page.expect_response("**/api/preferences") as saved:
        page.get_by_role("button", name="Dark theme").click()
    assert saved.value.json() == {"theme": "dark"}
    assert _css(page, "body", "background-color") == DARK_BG
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    assert _css(page, "body", "background-color") == DARK_BG
    # Back to what the computer has: from now on the page follows it again.
    with page.expect_response("**/api/preferences") as saved:
        page.get_by_role("button", name="Light theme").click()
    assert saved.value.json() == {"theme": "system"}
    assert _css(page, "body", "background-color") == LIGHT_BG
    page.emulate_media(color_scheme="dark")
    assert _css(page, "body", "background-color") == DARK_BG


@pytest.mark.usefixtures("saved_theme")
def test_quick_clicks_save_the_last_theme(page: Page) -> None:
    """One at a time and in order, however fast the clicks are."""
    _open(page)
    seen: list[str] = []

    def is_save(request: Request) -> bool:
        return request.method == "PUT"

    page.on("request", lambda r: seen.append(r.post_data or "") if is_save(r) else None)
    page.on("requestfinished", lambda r: seen.append("answered") if is_save(r) else None)
    with page.expect_event(
        "requestfinished", predicate=lambda r: is_save(r) and seen.count("answered") == 5
    ):
        page.evaluate("for (let i = 0; i < 5; i += 1) document.querySelector('.btn-small').click()")
    dark, system = '{"theme":"dark"}', '{"theme":"system"}'
    saves = [dark, system, dark, system, dark]
    assert seen == [step for save in saves for step in (save, "answered")]
    assert page.request.get("/api/preferences").json() == {"theme": "dark"}


def test_a_theme_that_is_not_saved_says_so(page: Page, problems: list[str]) -> None:
    page.route("**/api/preferences", lambda route: route.fulfill(status=500, json={}))
    _open(page)
    page.get_by_role("button", name="Dark theme").click()
    expect(page.locator(".toast")).to_have_text("Culler couldn't save the theme.")
    assert len(problems) == 1  # the browser's own line about the 500
    problems.clear()


# --- Grid --------------------------------------------------------------------------------


@pytest.mark.parametrize(("width", "columns"), [(1440, 12), (1280, 12), (1024, 12), (800, 1)])
def test_the_grid_fills_the_window(page: Page, width: int, columns: int) -> None:
    _open(page, width=width)
    tracks = [
        float(t.removesuffix("px")) for t in _css(page, "main", "grid-template-columns").split()
    ]
    assert len(tracks) == columns
    assert sum(tracks) + 14 * (columns - 1) == pytest.approx(width - 2 * 22, abs=1)
    assert _css(page, "main", "padding") == "16px 22px 20px"
    assert _css(page, "main", "gap") == "14px"
    card = page.locator(".card").bounding_box()
    assert card is not None
    assert card["x"] == 22
    assert card["width"] == pytest.approx(width - 2 * 22, abs=1)
    assert card["y"] + card["height"] == pytest.approx(900 - 20, abs=1)


# The cards of the Bursts screen (docs/DESIGN.md §6), and how many of them share each row.
@pytest.mark.parametrize(
    ("width", "rows"),
    [
        (1440, [["7", "5"], ["5"], ["5"], ["4", "3", "3", "2"]]),
        (1280, [["7", "5"], ["5"], ["5"], ["4", "3", "3", "2"]]),
        (1279, [["7"], ["5", "5", "5"], ["4", "3"], ["3", "2"]]),
        (900, [["7"], ["5", "5", "5"], ["4", "3"], ["3", "2"]]),
        (899, [["7"], ["5"], ["5"], ["5"], ["4"], ["3"], ["3"], ["2"]]),
    ],
)
def test_where_cards_go(page: Page, width: int, rows: list[list[str]]) -> None:
    _open(page, width=width)
    places: list[Any] = page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const { setScreen } = await import("/app/js/shell.js");
      const spans = ["7", "5", "5", "5", "4", "3", "3", "2"];
      setScreen(...spans.map((n) => el("section", { class: `card span-${n}` }, n)));
      document.querySelector(".span-7").classList.add("rows-3");
      return [...document.querySelectorAll(".card")].map((card) => {
        const box = card.getBoundingClientRect();
        return [card.textContent, Math.round(box.top), Math.round(box.right)];
      });
    }""")
    by_row: dict[int, list[str]] = {}
    for text, top, _ in places:
        by_row.setdefault(top, []).append(text)
    assert list(by_row.values()) == rows
    assert places[-1][2] == width - 22  # the last row is full


@pytest.mark.parametrize("width", WIDTHS)
def test_nothing_scrolls_sideways(page: Page, width: int) -> None:
    fits = "document.documentElement.scrollWidth <= document.documentElement.clientWidth"
    for name in SCREENS:
        _open(page, name, width)
        assert page.evaluate(fits), name
    _sample(page, width)
    assert page.evaluate(fits)


LONG_NAMES: Final = {
    "45 letters": "Wedding_copy_2024_from_the_old_drive_backup_2",
    "240 letters": "IMG_" * 60,
    "240 letters with spaces": "Our wedding " * 20,
}

# The shell with a name everywhere that a name can be.
NAMES: Final = """async (name) => {
  const { el } = await import("/app/js/dom.js");
  const { setActive, setHints, setScreen } = await import("/app/js/shell.js");
  setActive("bursts", name);
  setHints([["P", name]], { screen: "Bursts", allKeys: [["P", name]] });
  setScreen(
    el("section", { class: "card span-7" },
      el("h1", {}, name), el("p", {}, name),
      el("button", { class: "btn", type: "button" }, name),
      el("button", { class: "btn btn-small", type: "button" }, name)),
    el("section", { class: "card span-5 stack" },
      el("button", { class: "btn btn-primary", type: "button" }, name),
      el("button", { class: "btn btn-set-aside", type: "button" }, name),
      el("p", { class: "reassure" }, name)),
    ...["span-5", "span-5", "span-2"].map((span) =>
      el("section", { class: `card ${span}` },
        el("h2", {}, name),
        el("dl", { class: "stat-list" },
          el("dt", {}, name), el("dd", {}, "1,094"),
          el("dt", {}, "Folder"), el("dd", {}, name)))),
  );
}"""
LONG_DIALOG: Final = """async (name) => {
  const { openDialog } = await import("/app/js/ui.js");
  openDialog({ title: name, body: name, actions: [
    { label: name, kind: "set-aside" }, { label: name, kind: "primary" }, { label: "Cancel" },
  ] });
}"""
# Whatever is wider than its own box, or reaches outside the window.
STICKS_OUT: Final = """() => [...document.querySelectorAll("html, body *")]
  .filter((el) => !el.closest(".visually-hidden") && el.getClientRects().length)
  .filter((el) => {
    const box = el.getBoundingClientRect();
    const tooWide = el.clientWidth > 0 && el.scrollWidth > el.clientWidth;
    return tooWide || box.left < 0 || box.right > document.documentElement.clientWidth;
  })
  .map((el) => `${el.tagName}.${el.className}`)"""


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("name", LONG_NAMES.values(), ids=LONG_NAMES)
def test_long_names_stay_in_their_place(page: Page, width: int, name: str) -> None:
    _open(page, width=width)
    page.evaluate(NAMES, name)
    page.evaluate(TOAST, name)
    assert page.evaluate(STICKS_OUT) == []
    page.evaluate(LONG_DIALOG, name)
    expect(page.get_by_role("dialog")).to_be_visible()
    assert page.evaluate(STICKS_OUT) == []


@pytest.mark.parametrize(
    "layout", ["display: flex", "display: grid; grid-template-columns: 1fr auto"]
)
@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("name", LONG_NAMES.values(), ids=LONG_NAMES)
def test_a_button_beside_a_long_name(page: Page, width: int, name: str, layout: str) -> None:
    """It is as large as beside a short name, and everything stays in the card."""
    _open(page, width=width)
    sizes: list[Any] = page.evaluate(
        """async ([name, layout]) => {
          const { el } = await import("/app/js/dom.js");
          const { setScreen } = await import("/app/js/shell.js");
          const row = (text) => {
            const button = el("button", { class: "btn", type: "button" }, "Look again");
            const line = el("div", {}, el("p", {}, text), button);
            line.style = layout;
            return line;
          };
          const rows = [row("A"), row(name)];
          setScreen(el("section", { class: "card span-4" }, ...rows));
          return rows.map((line) => {
            const { width, height } = line.lastChild.getBoundingClientRect();
            return [width, height];
          });
        }""",
        [name, f"{layout}; align-items: start"],
    )
    short, long = sizes
    assert long == pytest.approx(short, abs=0.1)
    assert page.evaluate(STICKS_OUT) == []


# --- Keyboard ----------------------------------------------------------------------------


@pytest.mark.parametrize("scheme", SCHEMES)
def test_tab_reaches_everything_with_a_ring(page: Page, scheme: Any) -> None:
    page.emulate_media(color_scheme=scheme)
    _sample(page)
    ring = {"light": "rgb(45, 105, 255)", "dark": "rgb(143, 176, 255)"}[scheme]
    reached = []
    for _ in range(len(SCREENS) + 4):
        page.keyboard.press("Tab")
        text, *outline = page.evaluate("""() => {
          const el = document.activeElement;
          const css = getComputedStyle(el);
          return [el.textContent, css.outlineStyle, css.outlineWidth, css.outlineOffset,
                  css.outlineColor];
        }""")
        assert outline == ["solid", "2px", "2px", ring], text
        reached.append(text)
    toggle = {"light": "Dark theme", "dark": "Light theme"}[scheme]
    assert reached == [
        "Home",
        "Bursts 58 left",
        "Copies",
        "Soft",
        "Keepers",
        "Holding area",
        "Every photo",
        "Keys",
        toggle,
        "Keep our pick",
        "Set this one aside",
    ]


# --- Dialog ------------------------------------------------------------------------------


def _focused(page: Page) -> str:
    """The text of what has the focus, or "page" if nothing has."""
    script = (
        "(document.activeElement === document.body) ? 'page' : document.activeElement.textContent"
    )
    return str(page.evaluate(script))


def test_the_dialog_keeps_the_focus_and_gives_it_back(page: Page) -> None:
    _sample(page)
    opener = page.get_by_role("button", name="Set this one aside")
    dialog = page.get_by_role("dialog", name="Send 3 photos to Trash?")
    opener.press("Enter")
    expect(dialog).to_be_visible()
    inside = []
    for _ in range(6):
        inside.append(_focused(page))
        page.keyboard.press("Tab")
    # As in every dialog of the browser's own, Tab passes through the page's body (which is
    # where the browser's address bar comes in), but never a control behind the dialog.
    assert inside == ["Cancel", "Send to Trash", "page"] * 2
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()


@pytest.mark.parametrize("close", ["Escape", "Cancel"])
def test_focus_when_the_opener_is_gone(page: Page, close: str) -> None:
    _sample(page)
    page.get_by_role("button", name="Set this one aside").press("Enter")
    page.evaluate("document.querySelector('main .btn-set-aside').remove()")
    if close == "Escape":
        page.keyboard.press("Escape")
    else:
        page.get_by_role("button", name="Cancel").press("Enter")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.get_by_role("heading", level=1)).to_be_focused()


def test_a_new_address_closes_the_dialog(page: Page) -> None:
    _sample(page)
    page.get_by_role("button", name="Set this one aside").press("Enter")
    expect(page.get_by_role("dialog")).to_be_visible()
    page.evaluate("location.hash = '#/copies'")
    expect(page.get_by_role("dialog")).to_have_count(0)
    heading = page.get_by_role("heading", level=1)
    expect(heading).to_have_text("Copies")
    expect(heading).to_be_focused()  # what had the focus is gone


@pytest.mark.parametrize("width", WIDTHS)
def test_a_long_dialog_opens_at_its_top(page: Page, width: int) -> None:
    _open(page, width=width)
    page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const { openDialog } = await import("/app/js/ui.js");
      const lines = Array.from({ length: 100 }, (_, i) => el("p", {}, `Folder ${i}`));
      const last = el("button", { class: "btn", type: "button" }, "The last one");
      openDialog({ title: "Choose a folder", body: el("div", {}, ...lines, last),
                   actions: [{ label: "Cancel" }] });
    }""")
    title = page.get_by_role("heading", name="Choose a folder")
    cancel = page.get_by_role("button", name="Cancel")
    last = page.get_by_role("button", name="The last one")
    expect(title).to_be_in_viewport(ratio=1)
    expect(page.get_by_text("Folder 0", exact=True)).to_be_in_viewport(ratio=1)
    expect(cancel).to_be_in_viewport(ratio=1)
    expect(last).not_to_be_in_viewport()
    last.focus()
    expect(last).to_be_in_viewport(ratio=1)
    expect(title).to_be_in_viewport(ratio=1)
    expect(cancel).to_be_in_viewport(ratio=1)


def test_the_dialog_buttons(page: Page) -> None:
    _sample(page)
    opener = page.get_by_role("button", name="Set this one aside")
    dialog = page.get_by_role("dialog")
    opener.click()
    dialog.get_by_role("button", name="Cancel").click()  # closes by itself
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()
    opener.click()
    dialog.get_by_role("button", name="Send to Trash").click()  # up to its own code
    assert page.evaluate("window.sent")
    expect(dialog).to_be_visible()
    page.evaluate("import('/app/js/ui.js').then((ui) => ui.closeDialog())")
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()


def test_one_dialog_at_a_time(page: Page) -> None:
    _open(page)
    page.evaluate("""async () => {
      const { openDialog, closeDialog } = await import("/app/js/ui.js");
      const { el } = await import("/app/js/dom.js");
      closeDialog();  // nothing to close
      openDialog({ title: "First", body: "One.", actions: [] });
      openDialog({ title: "<b>Second</b>", body: el("ul", {}, el("li", {}, "Two.")),
                   actions: [{ label: "Cancel" }] });
    }""")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_have_count(1)
    expect(dialog.get_by_role("heading")).to_have_text("<b>Second</b>")  # text, not HTML
    expect(dialog.get_by_role("listitem")).to_have_text("Two.")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)


@pytest.mark.parametrize("width", WIDTHS)
def test_the_dialog_looks_right(page: Page, width: int) -> None:
    _sample(page, width)
    page.get_by_role("button", name="Set this one aside").click()
    box = page.get_by_role("dialog").bounding_box()
    assert box is not None
    assert box["width"] <= 560
    assert box["x"] + box["width"] / 2 == pytest.approx(width / 2, abs=1)
    assert _css(page, "dialog", "border-radius") == "16px"
    assert _css(page, "dialog", "box-shadow") != "none"
    assert _css(page, "dialog h2", "font-size") == "22px"
    assert _css(page, "dialog h2", "font-weight") == "900"
    last = page.get_by_role("button", name="Send to Trash").bounding_box()
    assert last is not None
    assert last["x"] + last["width"] == pytest.approx(box["x"] + box["width"] - 19, abs=1)


# --- Toast and live region ---------------------------------------------------------------


def _stop_the_clock(page: Page) -> None:
    """Time in the page moves only when a test says so."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    page.clock.install(time=start)
    _sample(page)
    page.clock.pause_at(start + timedelta(hours=1))


def test_the_toast(page: Page) -> None:
    _stop_the_clock(page)
    page.evaluate(TOAST, "Kept 2042")
    toast = page.locator(".toast")
    expect(toast).to_have_text("Kept 2042")
    expect(page.get_by_role("status")).to_have_text("Kept 2042")
    box = toast.bounding_box()
    assert box is not None
    assert box["x"] + box["width"] / 2 == pytest.approx(720, abs=1)
    assert 900 - 40 < box["y"] + box["height"] < 900
    page.clock.run_for(2400)
    expect(toast).to_be_visible()
    page.clock.run_for(100)
    expect(toast).to_have_count(0)


def test_a_new_toast_takes_the_place_of_the_last(page: Page) -> None:
    _stop_the_clock(page)
    toast = page.locator(".toast")
    page.evaluate(TOAST, "Kept 2042")
    page.clock.run_for(2000)
    page.evaluate(TOAST, "Set aside 3 photos")
    expect(toast).to_have_text(["Set aside 3 photos"])
    page.clock.run_for(2400)  # the first one's time is up, the second one's isn't
    expect(toast).to_have_count(1)
    page.clock.run_for(100)
    expect(toast).to_have_count(0)


def _heard(page: Page, text: str) -> int:
    """How often `text` is there for a screen reader. Nothing behind a dialog counts."""
    devtools = page.context.new_cdp_session(page)
    nodes: list[Any] = devtools.send("Accessibility.getFullAXTree")["nodes"]
    return sum(
        not node["ignored"]
        and node["role"]["value"] == "StaticText"
        and text in node["name"]["value"]
        for node in nodes
    )


def test_a_toast_with_a_dialog_open(page: Page) -> None:
    _stop_the_clock(page)
    page.evaluate(TOAST, "Kept 2041")
    toast = page.locator(".toast")
    page.get_by_role("button", name="Set this one aside").click()
    assert page.evaluate("document.querySelector('.toast').matches('dialog[open] *')")
    page.evaluate(TOAST, "Kept 2042")
    expect(toast).to_have_text("Kept 2042")
    assert page.evaluate("document.querySelector('.toast').matches('dialog[open] *')")
    assert _heard(page, "Kept 2042") == 1
    box = toast.bounding_box()
    assert box is not None
    assert 900 - 40 < box["y"] + box["height"] < 900  # where it always is
    # The dialog closes and the toast stays for the rest of its time.
    page.keyboard.press("Escape")
    expect(page.get_by_role("dialog")).to_have_count(0)
    expect(toast).to_be_visible()
    page.clock.run_for(2500)
    expect(toast).to_have_count(0)
    page.evaluate(TOAST, "Kept 2043")
    expect(toast).to_be_visible()
    assert _heard(page, "Kept 2043") == 1


@pytest.mark.parametrize("close", ["closeDialog()", "closeDialog(); openDialog(next)"])
def test_a_toast_just_before_the_dialog_closes(page: Page, close: str) -> None:
    """It is read out, once: in a place that is still there, and nowhere else."""
    _stop_the_clock(page)
    page.get_by_role("button", name="Set this one aside").click()
    said = page.evaluate(f"""async () => {{
      const {{ closeDialog, openDialog, toast }} = await import("/app/js/ui.js");
      const next = {{ title: "Next", body: "Next.", actions: [] }};
      let said = 0;
      new MutationObserver((changes) => {{
        for (const {{ target, addedNodes }} of changes) {{
          if (target.matches(".live")) said += addedNodes.length;
        }}
      }}).observe(document.body, {{ childList: true, subtree: true }});
      toast("Kept 2042");
      {close};
      await (await fetch("/api/status")).text();  // the clock stands still, so no timer
      return said;
    }}""")
    assert said == 1
    assert _heard(page, "Kept 2042") == 1
    expect(page.locator(".toast")).to_be_visible()


def test_announcing_with_a_dialog_open(page: Page) -> None:
    _sample(page)
    announce = "async (text) => (await import('/app/js/live.js')).announce(text)"
    page.evaluate(announce, "Kept 1")
    assert _heard(page, "Kept 1") == 1
    page.get_by_role("button", name="Set this one aside").click()
    page.evaluate(announce, "Kept 2")
    assert _heard(page, "Kept 2") == 1
    page.get_by_role("button", name="Cancel").click()
    page.evaluate(announce, "Kept 3")
    assert _heard(page, "Kept 3") == 1


def test_a_new_screen_is_announced(page: Page) -> None:
    _open(page)
    region = page.get_by_role("status")
    expect(page).to_have_title("Home · Culler")
    expect(region).to_be_empty()  # a screen reader reads a new page by itself
    page.get_by_role("link", name="Holding area").click()
    expect(page).to_have_title("Holding area · Culler")
    expect(region).to_have_text("Holding area")


def test_a_new_count_is_not_a_new_screen(page: Page) -> None:
    _open(page)
    page.evaluate("""async () => {
      const { setActive } = await import("/app/js/shell.js");
      setActive("home", "3 left");
    }""")
    expect(page.get_by_role("status")).to_be_empty()


# --- Drawing a screen again ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("again", "focused"),
    [
        ("[card]", "Look again"),  # the same element
        ("[card, other()]", "Look again"),
        ("[other(), button('Looking', 'look')]", "Looking"),  # a new one with the same id
        ("[el('h1', {}, 'Home'), other()]", "Home"),  # gone: the heading
        ("[el('h1', {}, 'Home'), off(button('Looking', 'look'))]", "Home"),  # can't take it
        ("[el('h1', {}, 'Home'), off(card)]", "Home"),
    ],
)
def test_drawing_again_keeps_the_focus(page: Page, again: str, focused: str) -> None:
    _open(page)
    page.evaluate(f"""async () => {{
      const {{ el }} = await import("/app/js/dom.js");
      const {{ setScreen }} = await import("/app/js/shell.js");
      const button = (text, id) => el("button", {{ id, type: "button" }}, text);
      const other = () => button("Other", "other");
      const off = (part) => {{
        (part.querySelector("button") ?? part).disabled = true;
        return part;
      }};
      const card = el("section", {{ class: "card" }}, button("Look again", "look"));
      setScreen(card);
      document.getElementById("look").focus();
      setScreen(...{again});
    }}""")
    assert _focused(page) == focused


def test_drawing_again_leaves_the_focus_elsewhere_alone(page: Page) -> None:
    _open(page)
    link = page.get_by_role("link", name="Soft")
    link.press("Enter")
    expect(page.get_by_role("heading", level=1)).to_have_text("Soft")
    expect(link).to_be_focused()


# --- A redraw while a control is held down ---------------------------------------------------

# A screen of one card: its heading, a button that says which drawing it is and notes each
# press of it, and a list that scrolls. `draw(label)` puts it on screen with setScreen; `shown`
# has the heading of every drawing that was put in.
PRESS: Final = """async () => {
  const { el } = await import("/app/js/dom.js");
  const { setScreen } = await import("/app/js/shell.js");
  window.pressed = [];
  window.shown = [];
  window.draw = (label) => {
    const lines = Array.from({ length: 40 }, (_, i) => el("p", {}, `Line ${i}`));
    const list = el("div", { class: "press-list" }, ...lines);
    list.style.height = "60px";
    list.style.overflow = "auto";
    const go = el("button", { id: "go", type: "button" }, `Go ${label}`);
    go.onclick = () => window.pressed.push(label);
    setScreen(el("section", { class: "card" }, el("h1", {}, `Screen ${label}`), go, list));
  };
  new MutationObserver(() => window.shown.push(document.querySelector("main h1")?.textContent))
    .observe(document.querySelector("main"), { childList: true });
  window.draw("A");
}"""


def _press_screen(page: Page) -> None:
    _open(page)
    page.evaluate(PRESS)
    expect(page.locator("main h1")).to_have_text("Screen A")


def _down_on_go(page: Page) -> None:
    box = page.locator("#go").bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down()


def _pressed(page: Page) -> list[str]:
    return list(page.evaluate("window.pressed"))


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_a_redraw_during_a_press_keeps_the_click(page: Page, motion: Any) -> None:
    """The cards drawn while the mouse is down wait until it is up and the click has landed on
    the button pressed; only the last of them is put in."""
    page.emulate_media(reduced_motion=motion)
    _press_screen(page)
    _down_on_go(page)
    page.evaluate("() => { window.draw('B'); window.draw('C'); }")
    expect(page.locator("main h1")).to_have_text("Screen A")  # still: the press is on
    page.mouse.up()
    expect(page.locator("main h1")).to_have_text("Screen C")
    assert _pressed(page) == ["A"]
    assert "Screen B" not in page.evaluate("window.shown")


def test_without_a_press_a_redraw_is_at_once(page: Page) -> None:
    _press_screen(page)
    assert page.evaluate("() => { window.draw('B'); return document.querySelector('main h1')"
                         ".textContent; }") == "Screen B"  # fmt: skip


@pytest.mark.parametrize("how", ["click", "Enter", " "])
def test_a_redraw_from_the_click_itself_is_at_once(page: Page, how: str) -> None:
    """The press is over when the button acts: what it draws is there straight after, for the
    mouse and the keyboard alike."""
    _press_screen(page)
    page.evaluate("""() => {
      document.getElementById("go").onclick = () => {
        window.draw("B");
        window.straight = document.querySelector("main h1").textContent;
      };
    }""")
    if how == "click":
        page.locator("#go").click()
    else:
        page.locator("#go").press(how)
    assert page.evaluate("window.straight") == "Screen B"


@pytest.mark.parametrize("how", ["pointercancel", "outside", "Escape"])
def test_a_press_given_up_lets_the_redraw_in(page: Page, how: str) -> None:
    """Cancelled by the browser, let go of outside the screen, or a key pressed meanwhile: the
    cards come in, and nothing was pressed."""
    _press_screen(page)
    _down_on_go(page)
    page.evaluate("window.draw('B')")
    if how == "pointercancel":
        page.evaluate("window.dispatchEvent(new PointerEvent('pointercancel'))")
    elif how == "outside":
        page.mouse.move(5, 5)  # the top bar
        page.mouse.up()
    else:
        page.keyboard.press(how)
    expect(page.locator("main h1")).to_have_text("Screen B")
    if how != "outside":
        page.mouse.up()
    assert _pressed(page) == []


def test_a_press_that_never_ends_holds_nothing_back_for_long(page: Page) -> None:
    """A press whose end never comes (lost by the browser): after 1.5 s the screen isn't held
    back any more."""
    page.clock.install()
    _press_screen(page)
    _down_on_go(page)
    page.evaluate("window.draw('B')")
    page.clock.run_for(1400)
    assert page.locator("main h1").text_content() == "Screen A"
    page.clock.run_for(200)
    expect(page.locator("main h1")).to_have_text("Screen B")
    page.mouse.up()
    assert _pressed(page) == []


def test_only_the_main_button_holds_the_screen(page: Page) -> None:
    """A right click opens a menu, not a press of the button: the drawing goes in at once."""
    _press_screen(page)
    box = page.locator("#go").bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.down(button="right")
    page.evaluate("window.draw('B')")
    assert page.locator("main h1").text_content() == "Screen B"
    page.mouse.up(button="right")


@pytest.mark.parametrize("key", ["Shift", "Alt", "repeat"])  # Control-click is a menu on a Mac
def test_a_modifier_or_a_held_key_doesnt_end_the_press(page: Page, key: str) -> None:
    """Shift held for a shift-click, or a key that was down already and repeats: still the same
    press, and the click lands. The page's clock runs only when told, so a drawing let in by
    the key would be in after run_for."""
    page.clock.install()
    _press_screen(page)
    _down_on_go(page)
    page.evaluate("window.draw('B')")
    if key == "repeat":
        page.evaluate(
            "window.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', repeat: true }))"
        )
    else:
        page.keyboard.down(key)
    page.clock.run_for(100)
    assert page.locator("main h1").text_content() == "Screen A"
    page.mouse.up()
    if key != "repeat":
        page.keyboard.up(key)
    page.clock.run_for(100)
    expect(page.locator("main h1")).to_have_text("Screen B")
    assert _pressed(page) == ["A"]


def test_a_link_pressed_while_the_screen_draws_again(page: Page) -> None:
    """A link on the screen opens another screen: what was drawn for the old one during the
    press is dropped, never shown under the new one's name."""
    _press_screen(page)
    page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      document.getElementById("go").replaceWith(el("a", { id: "go", href: "#/soft" }, "Soft"));
    }""")
    _down_on_go(page)
    page.evaluate("window.draw('B')")
    page.mouse.up()
    expect(page.get_by_role("heading", level=1)).to_have_text("Soft")
    round_trip(page)
    assert "Screen B" not in page.evaluate("window.shown")


def test_after_a_press_the_focus_and_the_scroll_stay(page: Page) -> None:
    """As setScreen keeps them: the button pressed has the focus, and its new self with the same
    id gets it; a list scrolled down is as far down in the cards that take its place."""
    _press_screen(page)
    page.evaluate("document.querySelector('.press-list').scrollTop = 40")
    _down_on_go(page)
    page.evaluate("window.draw('B')")
    page.mouse.up()
    expect(page.locator("main h1")).to_have_text("Screen B")
    assert _focused(page) == "Go B"
    assert page.evaluate("document.querySelector('.press-list').scrollTop") == 40
    assert _pressed(page) == ["A"]


def test_a_tap_outlasts_a_redraw(chromium: Browser, culler_app: str, problems: list[str]) -> None:
    """On a touch screen too: the finger is down, the screen draws again, the tap still acts.
    The drawing comes as the finger lands, so the tap is quick even on a slow computer (a long
    one would be a long press, with no click)."""
    with new_tab(chromium, culler_app, problems, touch=True) as tab:
        shell_only(tab)
        _press_screen(tab)
        tab.evaluate(
            "window.addEventListener('touchstart', () => window.draw('B'), { once: true })"
        )
        box = tab.locator("#go").bounding_box()
        assert box is not None
        point = [{"x": box["x"] + box["width"] / 2, "y": box["y"] + box["height"] / 2}]
        touch = tab.context.new_cdp_session(tab)
        touch.send("Input.dispatchTouchEvent", {"type": "touchStart", "touchPoints": point})
        touch.send("Input.dispatchTouchEvent", {"type": "touchEnd", "touchPoints": []})
        expect(tab.locator("main h1")).to_have_text("Screen B")
        until(tab, lambda: _pressed(tab) == ["A"])
    assert problems == []


def test_another_screen_during_a_press_comes_in_after_it(page: Page) -> None:
    """The address changes while the mouse is down, with no click (Back, or the mouse's back
    button): the new screen's drawing waits for the press, then comes in."""
    _press_screen(page)
    _down_on_go(page)
    page.evaluate("window.draw('B')")
    page.evaluate("location.hash = '#/soft'")
    page.mouse.up()
    expect(page.get_by_role("heading", level=1)).to_have_text("Soft")


# --- Making elements -----------------------------------------------------------------------


def test_el(page: Page) -> None:
    _open(page)
    html = page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const box = el("div", { class: "box", title: null, id: undefined, hidden: false,
                              dataset: { photoId: 7 }, "aria-hidden": true },
        null, false, undefined, 0, "", "<b>",
        el("input", { list: "names", form: "main", type: "number", value: 0, disabled: false }));
      return box.outerHTML;
    }""")
    assert html == (
        '<div class="box" data-photo-id="7" aria-hidden="true">0&lt;b&gt;'
        '<input list="names" form="main" type="number"></div>'
    )


def test_svg(page: Page) -> None:
    _open(page)
    found = page.evaluate("""async () => {
      const { svg } = await import("/app/js/dom.js");
      const hill = svg("svg", { class: "hill", viewBox: "0 0 160 70", role: "img" },
        svg("circle", { cx: 112, cy: 34, r: 7, fill: null }), null);
      document.querySelector("main").append(hill);
      const dot = hill.firstChild;
      return [hill instanceof SVGSVGElement, hill.outerHTML, dot.getBBox().width];
    }""")
    assert found == [
        True,
        '<svg class="hill" viewBox="0 0 160 70" role="img">'
        '<circle cx="112" cy="34" r="7"></circle></svg>',
        14,
    ]


def test_the_same_words_are_announced_again(page: Page) -> None:
    _open(page)
    changes = page.evaluate("""async () => {
      const { announce } = await import("/app/js/live.js");
      const region = document.querySelector("[role=status]");
      let changes = 0;
      new MutationObserver((list) => { changes += list.length; })
        .observe(region, { childList: true, characterData: true, subtree: true });
      for (let i = 0; i < 2; i += 1) {
        announce("Kept 1 photo");
        await Promise.resolve();
      }
      await (await fetch("/api/status")).text();  // both are through by now
      return changes;
    }""")
    assert changes == 2
    region = page.get_by_role("status")
    expect(region).to_have_text("Kept 1 photo")
    box = region.bounding_box()
    assert box is not None
    assert box["width"] <= 1  # heard, not seen


# --- Motion ------------------------------------------------------------------------------


def test_reduced_motion_switches_every_transition_off(page: Page) -> None:
    _sample(page)
    page.evaluate("""() => {
      const card = document.querySelector(".card");
      card.style.transition = "opacity 1s 1s";
      card.style.animation = "none 1s 1s";
    }""")
    longest = """() => Math.max(...[...document.querySelectorAll("*")].flatMap((el) => {
      const css = getComputedStyle(el);
      return [css.transitionDuration, css.transitionDelay, css.animationDuration,
              css.animationDelay].flatMap((all) => all.split(",").map(parseFloat));
    }))"""
    assert page.evaluate(longest) == 1
    assert _css(page, "html", "--t-reflow") == "200ms"
    page.emulate_media(reduced_motion="reduce")
    assert page.evaluate(longest) == 0
    for name in ("--t-mark", "--t-reflow", "--t-next"):
        assert _css(page, "html", name) == "0ms"


# --- Contrast ----------------------------------------------------------------------------

# Every piece of text on the page with its colour and what is behind it, as [r, g, b].
PAIRS: Final = """() => {
  const rgb = (text) => text.match(/[\\d.]+/g).map(Number);
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  const pairs = [];
  while (walker.nextNode()) {
    const el = walker.currentNode.parentElement;
    if (!walker.currentNode.data.trim() || !el.getClientRects().length) continue;
    let behind = el;
    let opacity = 1;
    let back = [0, 0, 0, 0];
    for (; back[3] === 0; behind = behind.parentElement) {
      const css = getComputedStyle(behind);
      opacity *= Number(css.opacity);
      back = rgb(css.backgroundColor);
      if (back.length === 3) break;
    }
    const front = rgb(getComputedStyle(el).color);
    pairs.push([walker.currentNode.data.trim(),
                front.slice(0, 3).map((c, i) => c * opacity + back[i] * (1 - opacity)), back]);
  }
  return pairs;
}"""


def _luminance(colour: list[float]) -> float:
    channels = [c / 255 for c in colour]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


@pytest.mark.parametrize("scheme", SCHEMES)
def test_text_is_easy_to_read(page: Page, scheme: Any) -> None:
    page.emulate_media(color_scheme=scheme)
    _stop_the_clock(page)
    page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const pick = el("p", {}, "Our pick");
      pick.style.color = "var(--keep-text)";  // blue text, as under a shot
      document.querySelector(".card").append(pick);
    }""")
    page.evaluate(TOAST, "Kept 2042")
    page.get_by_role("button", name="Set this one aside").click()
    ratios = {}
    for text, front, back in page.evaluate(PAIRS):
        dark, light = sorted((_luminance(front), _luminance(back)))
        ratios[text] = (light + 0.05) / (dark + 0.05)
    expected = {"Culler", "Home", "58 left", "So far", "Set this one aside", "Cancel", "Kept 2042"}
    assert expected | {"Our pick", "Keep our pick", "Send to Trash"} <= set(ratios)
    assert {text: ratio for text, ratio in ratios.items() if ratio < 4.5} == {}


@pytest.mark.parametrize(
    ("scheme", "keep", "keep_text", "focus"),
    [("light", "#2d69ff", "#2d69ff", "#2d69ff"), ("dark", "#2d69ff", "#6f98ff", "#8fb0ff")],
)
@pytest.mark.parametrize("chosen", [False, True])
def test_the_blues(
    page: Page, scheme: Any, keep: str, keep_text: str, focus: str, chosen: bool
) -> None:
    """The same whether the theme is the computer's or chosen on the other kind of computer."""
    page.emulate_media(color_scheme=scheme)
    _open(page)
    if chosen:
        page.emulate_media(color_scheme="light" if scheme == "dark" else "dark")
        page.evaluate("(theme) => { document.documentElement.dataset.theme = theme; }", scheme)
    blues = [_css(page, "html", name) for name in ("--keep", "--keep-text", "--focus")]
    assert blues == [keep, keep_text, focus]


# --- Pictures to look at -----------------------------------------------------------------


def test_screenshots(page: Page) -> None:
    _open(page)
    shoot(page, "shell")
    _stop_the_clock(page)
    shoot(page, "sample")
    page.get_by_role("button", name="Set this one aside").focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    shoot(page, "focus")
    page.keyboard.press("Enter")
    shoot(page, "dialog")
    page.keyboard.press("Escape")
    page.evaluate(TOAST, "Set aside 3 photos")
    shoot(page, "toast")
    page.get_by_role("button", name="Set this one aside").press("Enter")
    page.evaluate(TOAST, "Set aside 3 photos")
    shoot(page, "toast-in-dialog")


@pytest.mark.parametrize("name", LONG_NAMES.values(), ids=LONG_NAMES)
def test_screenshots_of_long_names(page: Page, name: str) -> None:
    _stop_the_clock(page)
    page.evaluate(NAMES, name)
    shoot(page, f"names-{len(name)}-{name.count(' ')}")
    page.evaluate(LONG_DIALOG, name)
    page.evaluate(TOAST, name)
    shoot(page, f"names-dialog-{len(name)}-{name.count(' ')}")
