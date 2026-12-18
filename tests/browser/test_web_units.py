"""The small shared pieces of the web page: shortcut keys, camera times, number words."""

from __future__ import annotations

from typing import Any

import pytest
from playwright.sync_api import Browser, Page

from tests.browser.conftest import shell_only

pytestmark = pytest.mark.browser

FORMATS = """async (taken) => {
  const w = await import("/app/js/when.js");
  const t = w.parseTaken(taken);
  return [w.clock(t), w.clockSeconds(t), w.dayName(t, 2024), w.dayName(t, 2026)];
}"""


def ready(page: Page) -> None:
    shell_only(page)
    page.goto("/")
    page.wait_for_selector("main")


def call(page: Page, name: str, *args: Any) -> Any:
    return page.evaluate(
        "async ([name, args]) => (await import('/app/js/when.js'))[name](...args)",
        [name, list(args)],
    )


def test_clock_and_day(page: Page) -> None:
    ready(page)
    assert page.evaluate(FORMATS, "2024-11-02 07:42:13.250") == [
        "7:42am",
        "7:42:13am",
        "Saturday, 2 Nov",
        "Saturday, 2 Nov 2024",
    ]
    assert page.evaluate(FORMATS, "2024-11-02 00:05:00")[0] == "12:05am"
    assert page.evaluate(FORMATS, "2024-11-02 12:00:00")[:2] == ["12:00pm", "12:00:00pm"]
    assert page.evaluate(FORMATS, "2024-11-02 23:59:59")[0] == "11:59pm"
    t = call(page, "parseTaken", "2024-11-02 07:42:13.25")
    assert t == {
        "year": 2024,
        "month": 11,
        "day": 2,
        "hour": 7,
        "minute": 42,
        "second": 13,
        "ms": 250,
    }


@pytest.mark.parametrize("zone", ["Pacific/Kiritimati", "America/Adak"])
def test_times_are_the_cameras_in_any_time_zone(
    chromium: Browser, culler_app: str, problems: list[str], zone: str
) -> None:
    context = chromium.new_context(base_url=culler_app, timezone_id=zone)
    try:
        page = context.new_page()
        ready(page)
        assert page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone") == zone
        assert page.evaluate(FORMATS, "2024-11-02 07:42:13.250") == [
            "7:42am",
            "7:42:13am",
            "Saturday, 2 Nov",
            "Saturday, 2 Nov 2024",
        ]
        assert (
            call(page, "spanWords", ["2024-03-10 01:30:00", "2024-03-10 03:30:00"])
            == "over 2 hours"
        )
    finally:
        context.close()


@pytest.mark.parametrize("text", [None, "", "~", "2024-13-40 99:00:00", "2024-02-30 10:00:00"])
def test_bad_times_are_none(page: Page, text: str | None) -> None:
    ready(page)
    assert call(page, "parseTaken", text) is None


SPANS = [
    # (seconds from the first shot, words)
    (0, "in under a second"),
    (0.999, "in under a second"),
    (1, "in just over a second"),
    (1.999, "in just over a second"),
    (2, "in 2 seconds"),
    (59.4, "in 59 seconds"),
    (59.999, "in 59 seconds"),
    (60, "over 1 minute"),
    (89, "over 1 minute"),
    (150, "over 3 minutes"),
    (3599, "over 59 minutes"),
    (3600, "over 1 hour"),
    (7200, "over 2 hours"),
    (86399, "over 23 hours"),
    (86400, "over 1 day"),
    (3 * 86400 + 5000, "over 3 days"),
]


def at(seconds: float) -> str:
    whole, frac = divmod(seconds, 1)
    day, rest = divmod(int(whole), 86400)
    h, rest = divmod(rest, 3600)
    m, s = divmod(rest, 60)
    return f"2024-11-{1 + day:02d} {h:02d}:{m:02d}:{s:02d}.{round(frac * 1000):03d}"


def test_span_words(page: Page) -> None:
    ready(page)
    for seconds, words in SPANS:
        assert call(page, "spanWords", [at(0), at(seconds)]) == words, seconds
    # In any order, with unknown times left out; fewer than two known times: nothing to say.
    assert call(page, "spanWords", [at(5), None, at(0), "~", at(2)]) == "in 5 seconds"
    assert call(page, "spanWords", [at(0), None]) is None
    assert call(page, "spanWords", []) is None


def test_part_of_day(page: Page) -> None:
    ready(page)
    expected = {4: "night", 5: "morning", 11: "morning", 12: "afternoon", 16: "afternoon"}
    expected |= {17: "evening", 20: "evening", 21: "night", 0: "night", 23: "night"}
    for hour, part in expected.items():
        assert call(page, "partOfDay", {"hour": hour}) == part, hour


def test_count_word(page: Page) -> None:
    ready(page)
    assert call(page, "countWord", 2) == "two"
    assert call(page, "countWord", 3, True) == "Three"
    assert call(page, "countWord", 10) == "ten"
    assert call(page, "countWord", 11) == "11"
    assert call(page, "countWord", 14, True) == "14"


SET_UP_KEYS = """async () => {
  const { onKeys } = await import("/app/js/keys.js");
  document.body.insertAdjacentHTML(
    "beforeend", "<input id='field'><div id='edit' contenteditable></div>");
  window.pressed = [];
  window.stop = onKeys({ P: () => window.pressed.push("p"), x: () => window.pressed.push("x") });
}"""


def pressed(page: Page) -> list[str]:
    return page.evaluate("window.pressed")  # type: ignore[no-any-return]


def test_keys(page: Page) -> None:
    ready(page)
    page.evaluate(SET_UP_KEYS)
    page.keyboard.press("p")
    assert pressed(page) == ["p"]
    page.keyboard.press("Shift+P")  # the case doesn't matter
    page.keyboard.press("X")
    assert pressed(page) == ["p", "p", "x"]
    page.evaluate("window.pressed.length = 0")
    # A held key: the browser sends repeat events after the first.
    page.evaluate(
        "document.dispatchEvent("
        "new KeyboardEvent('keydown', {key: 'p', repeat: true, bubbles: true}))"
    )
    for combo in ("Meta+p", "Control+x", "Alt+x", "Control+p"):
        page.keyboard.press(combo)
    page.keyboard.press("q")  # no binding
    assert pressed(page) == []
    # Typed in a field.
    page.focus("#field")
    page.keyboard.press("p")
    page.focus("#edit")
    page.keyboard.press("x")
    page.evaluate("document.activeElement.blur()")
    assert pressed(page) == []
    assert page.input_value("#field") == "p"
    # A dialog is open.
    page.evaluate("document.body.insertAdjacentHTML('beforeend', '<dialog id=d open>x</dialog>')")
    page.keyboard.press("p")
    assert pressed(page) == []
    page.evaluate("document.getElementById('d').remove()")
    page.keyboard.press("p")
    assert pressed(page) == ["p"]
    # Once stopped, nothing does.
    page.evaluate("window.stop()")
    page.keyboard.press("p")
    page.keyboard.press("x")
    assert pressed(page) == ["p"]


def test_the_hill_is_the_same_on_any_screen(page: Page) -> None:
    ready(page)
    got = page.evaluate(
        """async () => {
          const { progressCard } = await import("/app/js/hill.js");
          const card = progressCard({ piles: 10, left: 4, known: "final", span: 5 });
          const empty = progressCard({ piles: 0, left: 0, known: "final", span: 5 });
          return [card.className, card.querySelector("h2").textContent,
                  card.querySelector(".note").textContent, empty.querySelector("h2").textContent,
                  card.querySelector(".hill-dot") !== null];
        }"""
    )
    assert got == [
        "card span-5 half progress",
        "Over the hill",
        "60% done. Mostly quick calls from here.",
        "No piles to go through",
        True,
    ]
