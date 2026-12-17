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
from playwright.sync_api import Error, Page, expect

from tests.browser.shots import SCHEMES, shoot

pytestmark = pytest.mark.browser

SCREENS: Final = {
    "home": "Home",
    "bursts": "Bursts",
    "copies": "Copies",
    "soft": "Soft",
    "keepers": "Keepers",
    "holding": "Holding area",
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
  setHints(["P", "keep"], ["X", "set aside"], ["A", "keep our pick"]);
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


def test_shortcut_hints(page: Page) -> None:
    _open(page)
    expect(page.locator(".hints")).to_be_hidden()  # no keys on this screen
    _sample(page)
    hints = page.locator(".hints")
    expect(hints).to_have_text("Shortcuts: P keep, X set aside, A keep our pick")
    left = hints.bounding_box()
    toggle = page.get_by_role("button", name="Dark theme").bounding_box()
    assert left is not None
    assert toggle is not None
    assert left["x"] + left["width"] < toggle["x"]
    assert toggle["x"] + toggle["width"] == pytest.approx(1440 - 22, abs=1)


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
def test_quick_clicks_save_the_last_theme(page: Page, culler_app: str) -> None:
    _open(page)
    for _ in range(5):
        page.get_by_role("button", name=re.compile("theme")).click()
    page.wait_for_load_state("networkidle")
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
    page.evaluate("document.querySelector('h1').textContent = 'IMG_'.repeat(200)")
    assert page.evaluate(fits)


# --- Keyboard ----------------------------------------------------------------------------


@pytest.mark.parametrize("scheme", SCHEMES)
def test_tab_reaches_everything_with_a_ring(page: Page, scheme: Any) -> None:
    page.emulate_media(color_scheme=scheme)
    _sample(page)
    ring = {"light": "rgb(47, 107, 255)", "dark": "rgb(143, 176, 255)"}[scheme]
    reached = []
    for _ in range(len(SCREENS) + 3):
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
        toggle,
        "Keep our pick",
        "Set this one aside",
    ]


# --- Dialog ------------------------------------------------------------------------------


def test_the_dialog_keeps_the_focus_and_gives_it_back(page: Page) -> None:
    _sample(page)
    opener = page.get_by_role("button", name="Set this one aside")
    dialog = page.get_by_role("dialog", name="Send 3 photos to Trash?")
    opener.press("Enter")
    expect(dialog).to_be_visible()
    inside = []
    for _ in range(6):
        inside.append(page.evaluate("document.activeElement.textContent"))
        assert not page.evaluate("document.activeElement.matches('.top-bar *, main *')")
        page.keyboard.press("Tab")
    assert {"Cancel", "Send to Trash"} <= set(inside)
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    expect(opener).to_be_focused()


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

TOAST: Final = "async (text) => (await import('/app/js/ui.js')).toast(text)"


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


def test_the_same_words_are_announced_again(page: Page) -> None:
    _open(page)
    changes = page.evaluate("""async () => {
      const { announce } = await import("/app/js/shell.js");
      const region = document.querySelector("[role=status]");
      let changes = 0;
      new MutationObserver((list) => { changes += list.length; })
        .observe(region, { childList: true, characterData: true, subtree: true });
      for (let i = 0; i < 2; i += 1) {
        announce("Kept 1 photo");
        await Promise.resolve();
      }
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
    pairs.push([walker.currentNode.data.trim(), el.closest(".btn-primary") !== null,
                front.slice(0, 3).map((c, i) => c * opacity + back[i] * (1 - opacity)), back]);
  }
  return pairs;
}"""


def _luminance(colour: list[float]) -> float:
    channels = [c / 255 for c in colour]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _contrast(page: Page, *, primary: bool) -> dict[str, float]:
    """The contrast of every text in the shell, or of the primary buttons alone."""
    _stop_the_clock(page)
    page.evaluate(TOAST, "Kept 2042")
    page.get_by_role("button", name="Set this one aside").click()
    ratios = {}
    for text, is_primary, front, back in page.evaluate(PAIRS):
        if is_primary == primary:
            dark, light = sorted((_luminance(front), _luminance(back)))
            ratios[text] = (light + 0.05) / (dark + 0.05)
    return ratios


@pytest.mark.parametrize("scheme", SCHEMES)
def test_text_is_easy_to_read(page: Page, scheme: Any) -> None:
    page.emulate_media(color_scheme=scheme)
    ratios = _contrast(page, primary=False)
    expected = {"Culler", "Home", "58 left", "So far", "Set this one aside", "Cancel", "Kept 2042"}
    assert expected <= set(ratios)
    assert {text: ratio for text, ratio in ratios.items() if ratio < 4.5} == {}


@pytest.mark.xfail(
    strict=True,
    reason="white on the approved --keep blue is 4.499:1, not 4.5:1; changing it is up to the user",
)
@pytest.mark.parametrize("scheme", SCHEMES)
def test_primary_buttons_are_easy_to_read(page: Page, scheme: Any) -> None:
    page.emulate_media(color_scheme=scheme)
    ratios = _contrast(page, primary=True)
    assert min(ratios.values()) >= 4.5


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
