"""The small shared pieces of the web page: shortcut keys, camera times, number words."""

from __future__ import annotations

import re
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, expect

from tests.browser.conftest import shell_only
from tests.browser.helpers import only_failed_requests, until
from tests.fixtures.images import encode_jpeg, scene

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


KEY_NAMES: Final = """async (events) => {
  const { keyName, isPlainPress } = await import("/app/js/keys.js");
  return events.map((init) => {
    const event = new KeyboardEvent("keydown", init);
    return [keyName(event), isPlainPress(event)];
  });
}"""

LISTEN_TO_NAMES: Final = """async () => {
  const { keyName, isPlainPress } = await import("/app/js/keys.js");
  window.named = [];
  document.addEventListener("keydown", (event) => {
    if (["Shift", "Control", "Meta", "Alt"].includes(event.key)) return; // held for the next
    window.named.push([keyName(event), isPlainPress(event)]);
    event.preventDefault();
  });
}"""


def test_key_names(page: Page) -> None:
    """K5: a key's name, the same on any keyboard layout; Shift is still a plain press."""
    ready(page)
    page.evaluate(LISTEN_TO_NAMES)
    for key in ("Space", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "P", "p", "Shift+1"):
        page.keyboard.press(key)
    for combo in ("Control+p", "Meta+x", "Alt+1"):
        page.keyboard.press(combo)
    assert page.evaluate("window.named") == [
        ["space", True],
        ["arrowleft", True],
        ["arrowright", True],
        ["arrowup", True],
        ["arrowdown", True],
        ["p", True],
        ["p", True],
        ["1", True],
        ["p", False],
        ["x", False],
        ["1", False],
    ]
    # Other layouts: Cyrillic, AZERTY's digits without Shift, the number pad.
    events = [
        {"key": "з", "code": "KeyP"},
        {"key": "&", "code": "Digit1"},
        {"key": "4", "code": "Numpad4"},
        {"key": "ArrowLeft", "code": "Numpad4"},
        {"key": "Escape", "code": "Escape"},
        {"key": "é", "code": "Digit2"},
    ]
    assert page.evaluate(KEY_NAMES, events) == [
        ["p", True],
        ["1", True],
        ["4", True],
        ["arrowleft", True],
        ["escape", True],
        ["2", True],
    ]


SET_UP_HELD_KEYS: Final = """async () => {
  const { onKeys } = await import("/app/js/keys.js");
  window.pressed = [];
  window.stop = onKeys(
    { arrowright: () => window.pressed.push("arrowright"), p: () => window.pressed.push("p") },
    { repeat: ["arrowright"] },
  );
}"""


def test_only_named_keys_repeat(page: Page) -> None:
    """K6: a held arrow runs each time the browser repeats it; a held P only once (U10)."""
    ready(page)
    page.evaluate(SET_UP_HELD_KEYS)
    for _ in range(3):
        page.keyboard.down("ArrowRight")  # the second and third have `repeat` set
    page.keyboard.up("ArrowRight")
    for _ in range(3):
        page.keyboard.down("p")
    page.keyboard.up("p")
    assert pressed(page) == ["arrowright", "arrowright", "arrowright", "p"]
    page.evaluate("window.stop()")


SET_UP_SPACE: Final = """async () => {
  const { onKeys } = await import("/app/js/keys.js");
  document.body.insertAdjacentHTML(
    "beforeend", "<button id='pressme' type='button'>Keep</button><input id='field'>");
  window.clicks = 0;
  document.getElementById("pressme").addEventListener("click", () => (window.clicks += 1));
  window.pressed = [];
  window.stop = onKeys({ space: () => window.pressed.push("space") });
}"""


def test_space_presses_no_button(page: Page) -> None:
    """K9: Space runs its binding wherever the focus is but a field, and a focused button is
    not pressed by it, held or not; Enter still presses the button."""
    ready(page)
    page.evaluate(SET_UP_SPACE)
    page.focus("#pressme")
    page.keyboard.press("Space")
    assert pressed(page) == ["space"]
    assert page.evaluate("window.clicks") == 0
    for _ in range(3):
        page.keyboard.down("Space")  # held: one press
    page.keyboard.up("Space")
    assert pressed(page) == ["space", "space"]
    assert page.evaluate("window.clicks") == 0
    page.keyboard.press("Enter")
    assert page.evaluate("window.clicks") == 1
    page.focus("#field")  # a field's own
    page.keyboard.press("Space")
    assert page.input_value("#field") == " "
    assert pressed(page) == ["space", "space"]
    page.evaluate("window.stop()")
    page.focus("#pressme")  # unbound: the button is pressed as usual
    page.keyboard.press("Space")
    assert page.evaluate("window.clicks") == 2


TOAST_IN_A_VIEWER: Final = """async () => {
  const { toast } = await import("/app/js/ui.js");
  const { liveRegion } = await import("/app/js/live.js");
  const viewer = document.createElement("dialog");
  viewer.className = "viewer";
  viewer.append(liveRegion());
  document.body.append(viewer);
  viewer.showModal();
  toast("Kept DSCF2042.JPG");
}"""


def test_a_toast_shows_in_an_open_viewer(page: Page) -> None:
    """K16, question 12 b: a dialog that isn't ui.js's own, such as the viewer, covers the
    screen: the toast shows inside it and is said in its live region. Once it closes, the
    toast is on the page again."""
    ready(page)
    page.evaluate(TOAST_IN_A_VIEWER)
    expect(page.locator("dialog.viewer .toast")).to_have_text("Kept DSCF2042.JPG")
    expect(page.locator("dialog.viewer .live")).to_have_text("Kept DSCF2042.JPG")
    page.evaluate("document.querySelector('dialog.viewer').close()")
    expect(page.locator("body > .toast")).to_have_text("Kept DSCF2042.JPG")


STUB_SCREEN: Final = """
  const { openDeciding } = await import("/app/js/deciding.js");
  const said = [];
  let item = { photos: [
    { id: 7, name: "DSCF2042.JPG", mark: "keep", rating: 0 },
    { id: 8, name: "DSCF2043.JPG", mark: "none", rating: 3 },
  ] };
  let shown = 7;
  const deciding = openDeciding({
    closed: () => false, moving: () => false, showing: () => true, settled: () => true,
    item: () => item, photos: (one) => one.photos,
    setPhotos: (one, photos) => { item = { ...one, photos }; said.push(["setPhotos"]); },
    shown: () => shown, show: (id) => { shown = id; said.push(["show", id]); },
    marked: (id) => said.push(["marked", id]),
    reload: async () => said.push(["reload"]),
    redraw: () => said.push(["redraw"]),
    changed: () => said.push(["changed"]),
  });
  const toastText = () => document.querySelector(".toast")?.textContent ?? null;
"""

MARK_SHOWN_STAYS: Final = (
    "async () => {"
    + STUB_SCREEN
    + """
  await deciding.decide("clear-mark", () => deciding.markShown(
    "none", (one) => `Cleared the mark on ${one.name}`, { stay: true }));
  return [said, shown, item.photos.map((one) => one.mark), toastText()];
}"""
)

RATE_SHOWN: Final = (
    "async () => {"
    + STUB_SCREEN
    + """
  const words = (one, n) => (n ? `${n} stars for ${one.name}` : `No stars for ${one.name}`);
  const result = [];
  for (const [id, n] of [[7, 4], [8, 3], [7, 5]]) {
    shown = id;
    said.length = 0;
    await deciding.decide(`stars-${n}`, () => deciding.rateShown(n, words));
    result.push([[...said], shown, item.photos.map((one) => one.rating), toastText()]);
  }
  return result;
}"""
)


def test_mark_shown_can_stay(page: Page) -> None:
    """K11: with `stay`, the photo on show gets its mark and stays on show."""
    ready(page)
    sent: list[Any] = []

    def mark(route: Any) -> None:
        sent.append(route.request.post_data_json)
        route.fulfill(json={"marked": 1})

    page.route("**/api/photos/mark", mark)
    said, shown, marks, words = page.evaluate(MARK_SHOWN_STAYS)
    assert sent == [{"photo_ids": [7], "mark": "none"}]
    assert said == [["changed"], ["setPhotos"], ["marked", 7], ["redraw"]]
    assert shown == 7
    assert marks == ["none", "none"]
    assert words == "Cleared the mark on DSCF2042.JPG"


def test_rate_shown(page: Page, problems: list[str]) -> None:
    """K12: a number gives the photo on show that many stars, or none when it has them
    already; the photo stays on show and its words are said. A photo that has gone: its
    words, and the same place again."""
    ready(page)
    sent: list[Any] = []
    answers: list[tuple[int, dict[str, Any]]] = [(200, {"changed": 1}), (200, {"changed": 1})]
    answers.append((404, {"error": {"code": "not_found", "message": "No."}}))

    def rate(route: Any) -> None:
        sent.append(route.request.post_data_json)
        status, body = answers.pop(0)
        route.fulfill(status=status, json=body)

    page.route("**/api/photos/rate", rate)
    four, again, gone = page.evaluate(RATE_SHOWN)
    assert sent == [
        {"photo_ids": [7], "rating": 4},
        {"photo_ids": [8], "rating": 0},  # it had three: the same number clears them
        {"photo_ids": [7], "rating": 5},
    ]
    assert four == [[["changed"], ["setPhotos"], ["redraw"]], 7, [4, 3], "4 stars for DSCF2042.JPG"]
    assert again == [
        [["changed"], ["setPhotos"], ["redraw"]],
        8,
        [4, 0],
        "No stars for DSCF2043.JPG",
    ]
    assert gone == [[["changed"], ["reload"]], 7, [4, 0], "This photo isn't here any more."]
    only_failed_requests(problems)  # the 404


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


PROGRESS_WORDS: Final = """async ([piles, left]) => {
  const { progressCard } = await import("/app/js/hill.js");
  const card = progressCard({ piles, left, known: "final", unit: "soft photo" });
  return [card.className, card.querySelector(".note").textContent];
}"""


def test_progress_card_counts_soft_photos(page: Page) -> None:
    """The same hill, counting what the screen counts: soft photos instead of piles."""
    ready(page)
    assert page.evaluate(PROGRESS_WORDS, [4, 3]) == [
        "card span-7 half progress",
        "25% done. 3 soft photos to go.",
    ]
    assert page.evaluate(PROGRESS_WORDS, [4, 1])[1] == "75% done. Mostly quick calls from here."
    assert page.evaluate(PROGRESS_WORDS, [4, 0])[1] == "100% done. Every soft photo is decided."


BUTTON_NAME: Final = """async ([visible, extra]) =>
  (await import("/app/js/screens/pile_cards.js")).buttonName(visible, extra)"""


def test_button_name(page: Page) -> None:
    """C11: what is shown, in order, then what isn't said yet (WCAG 2.5.3 label in name)."""
    ready(page)
    cases = [
        (["2042", "Our pick"], ["DSCF2042", "our pick", "kept"], "2042, Our pick, DSCF2042, kept"),
        (["DSCF2042", "A hair softer"], ["DSCF2042"], "DSCF2042, A hair softer"),
        (["2043", "Softer"], ["DSCF2043", "Set aside", "SET ASIDE"],
         "2043, Softer, DSCF2043, Set aside"),
        (["Wedding"], [], "Wedding"),
    ]  # fmt: skip
    for visible, extra, name in cases:
        assert page.evaluate(BUTTON_NAME, [visible, extra]) == name


DECIDE_WORDS: Final = """async (labels) => {
  const { decideCard } = await import("/app/js/screens/pile_cards.js");
  const card = decideCard(labels === null ? {} : { labels });
  return [...card.querySelectorAll("button")].map((b) => [b.id, b.textContent]);
}"""


def test_decide_card_labels(page: Page) -> None:
    """Bursts' words unless a screen gives its own; the ids, and so the keys, stay."""
    ready(page)
    assert page.evaluate(DECIDE_WORDS, None) == [
        ["keep-pick", "Keep our pick, set the rest aside"],
        ["keep-one", "Keep this one"],
        ["set-aside-one", "Set this one aside"],
    ]
    labels = {"primary": "Keep this copy, set the others aside"}
    assert page.evaluate(DECIDE_WORDS, labels) == [
        ["keep-pick", "Keep this copy, set the others aside"],
        ["keep-one", "Keep this one"],
        ["set-aside-one", "Set this one aside"],
    ]


DECIDE_PARTS: Final = """async () => {
  const { decideCard } = await import("/app/js/screens/pile_cards.js");
  const labels = { primary: null, keep: "Keep anyway", setAside: "Set aside" };
  const card = decideCard({ labels });
  return [[...card.querySelectorAll("button")].map((b) => [b.id, b.textContent]),
          card.querySelector(".reassure").textContent];
}"""


def test_decide_card_without_a_primary_button(page: Page) -> None:
    """A screen without a primary decision (Soft) leaves the button out; the pair stays."""
    ready(page)
    assert page.evaluate(DECIDE_PARTS) == [
        [["keep-one", "Keep anyway"], ["set-aside-one", "Set aside"]],
        "Nothing is deleted until you say so.",
    ]


MARK_AND_MOVE_ON: Final = """async () => {
  const { openDeciding } = await import("/app/js/deciding.js");
  const said = [];
  let target = { library: 1, after: 7 };
  const photo = { id: 7, name: "DSCF2042.JPG", mark: "none" };
  const deciding = openDeciding({
    closed: () => false, moving: () => false, showing: () => true,
    item: () => photo, photos: (item) => [item], shown: () => 7,
    leaving: () => {
      said.push(["leaving"]);
      return { from: { library: 1, after: 6, id: 7 }, target };
    },
    changed: () => said.push(["changed"]),
    reload: async () => said.push(["reload"]),
    moveOn: async (to, from) => said.push(["moveOn", to, from]),
  });
  const pending = deciding.markAndMoveOn(
    "set_aside", (one, mark) => `${mark === "keep" ? "Kept" : "Set aside"} ${one.name}`);
  target = { library: 2, after: 0 }; // taken before the answer comes
  await pending;
  return [said, document.querySelector(".toast")?.textContent ?? null];
}"""


def test_mark_and_move_on(page: Page, problems: list[str]) -> None:
    """S8: the photo on show gets the mark, then on to the one that was next when the user
    decided. A photo that has gone: its words, and the same place again."""
    ready(page)
    sent: list[Any] = []
    answers = [(200, {"marked": 1}), (404, {"error": {"code": "not_found", "message": "No."}})]

    def mark(route: Any) -> None:
        sent.append(route.request.post_data_json)
        status, body = answers.pop(0)
        route.fulfill(status=status, json=body)

    page.route("**/api/photos/mark", mark)
    said, words = page.evaluate(MARK_AND_MOVE_ON)
    assert sent == [{"photo_ids": [7], "mark": "set_aside"}]
    assert said == [
        ["leaving"],
        ["changed"],
        ["moveOn", {"library": 1, "after": 7}, {"library": 1, "after": 6, "id": 7}],
    ]
    assert words == "Set aside DSCF2042.JPG"
    said, words = page.evaluate(MARK_AND_MOVE_ON)
    assert len(sent) == 2
    assert said == [["leaving"], ["changed"], ["reload"]]
    assert words == "This photo isn't here any more."
    only_failed_requests(problems)  # the 404


LIBRARIES: Final = """async () => {
  const { loadLibraries } = await import("/app/js/libraries.js");
  return (await loadLibraries()).map((one) => [one.id, one.soft, one.soft_left, one.shots]);
}"""


def test_libraries_count_soft_photos(page: Page) -> None:
    """S6 and F7: a sorted library is asked for four soft photos, for its counts and Home's
    small photos (those with a thumbnail); one that isn't sorted has none and isn't asked."""
    ready(page)
    asked: list[str] = []
    rows = [{"id": 1, "sorted": True}, {"id": 2, "sorted": False}]
    empty = {"next": None, "total": 0, "left": 0}
    soft = [
        {"id": 41, "name": "a.jpg", "has_thumb": True, "place": 1},
        {"id": 42, "name": "b.jpg", "has_thumb": False, "place": 2},
        {"id": 43, "name": "c.jpg", "has_thumb": True, "place": 3},
    ]

    def group(route: Any) -> None:
        asked.append(route.request.url.split("/api/")[1])
        if "/soft?" in route.request.url:
            route.fulfill(json={"soft": soft, "next": 9, "total": 12, "left": 5})
        elif "/copies?" in route.request.url:
            route.fulfill(json={"sets": [], **empty, "bytes_back": 0})
        else:
            route.fulfill(json={"piles": [], **empty})

    page.route("**/api/libraries", lambda route: route.fulfill(json={"libraries": rows}))
    page.route(re.compile(r"/api/libraries/\d+/(piles|copies|soft)\?"), group)
    shown = {
        "burst": [],
        "lookalikes": [],
        "copies": [],
        "soft": [{"id": 41, "name": "a.jpg"}, {"id": 43, "name": "c.jpg"}],
    }
    assert page.evaluate(LIBRARIES) == [[1, 12, 5, shown], [2, 0, 0, {}]]
    assert sorted(asked) == [
        "libraries/1/copies?limit=4",
        "libraries/1/piles?kind=burst&limit=4",
        "libraries/1/piles?kind=lookalikes&limit=4",
        "libraries/1/soft?limit=4",
    ]


WALK_SETS: Final = """async () => {
  const { openWalk } = await import("/app/js/walk.js");
  const libraries = [{ id: 7, copy_sets: 3 }, { id: 8, copy_sets: 2 }];
  const walk = openWalk({ list: "sets", libraries: () => libraries });
  const found = await walk.find(null, false);
  return [found.place, found.item.one.id, found.item.place, found.item.total, found.next];
}"""


def test_walking_copy_sets(page: Page) -> None:
    """C10: the same walk over copy sets, from their own address, two at a time."""
    ready(page)
    asked: list[str] = []

    def answer(route: Any) -> None:
        asked.append(route.request.url.split("/api/")[1])
        if "/libraries/7/" in route.request.url:  # the second of its three sets is left
            route.fulfill(json={"sets": [{"id": 30, "place": 2, "left": True}], "total": 3})
        else:
            route.fulfill(json={"sets": [{"id": 80, "place": 1, "left": True}], "total": 2})

    page.route("**/api/libraries/*/copies?*", answer)
    assert page.evaluate(WALK_SETS) == [
        {"library": 7, "after": 0},
        30,
        2,
        5,
        {"one": {"id": 80, "place": 1, "left": True}, "after": 0, "library": 8},
    ]
    assert asked == [
        "libraries/7/copies?left_only=true&limit=2",
        "libraries/8/copies?left_only=true&limit=2",
    ]


def test_a_walk_with_nothing_shown_goes_nowhere(page: Page) -> None:
    ready(page)
    got = page.evaluate("""async () => {
      const { openWalk } = await import("/app/js/walk.js");
      const walk = openWalk({ list: "piles", libraries: () => [] });
      return [walk.next(), walk.back()];
    }""")
    assert got == [{"from": None, "to": None}, None]


class SetsFake:
    """GET /copies as the server answers it, for the walk only: sets in id order, `place` among
    all of the library's, `left_only`, `after`, `limit`, and the whole library's `total`."""

    def __init__(self, page: Page, sets: dict[int, list[int]]) -> None:
        self.sets = sets  # library id -> its set ids
        self.decided: set[int] = set()
        self.asked: list[str] = []
        page.route("**/api/libraries/*/copies?*", self._answer)

    def _answer(self, route: Any) -> None:
        url = route.request.url
        self.asked.append(url.split("/api/libraries/")[1])
        query = dict(part.split("=") for part in url.split("?")[1].split("&"))
        mine = self.sets[int(url.split("/api/libraries/")[1].split("/")[0])]
        after = int(query.get("after", 0))
        assert query["limit"] == "2"
        shown = [
            {"id": one, "place": n, "left": one not in self.decided}
            for n, one in enumerate(mine, 1)
            if one > after and (query["left_only"] == "false" or one not in self.decided)
        ]
        route.fulfill(json={"sets": shown[:2], "total": len(mine)})


WALK_STEPS: Final = """async (steps) => {
  const { openWalk } = await import("/app/js/walk.js");
  window.walk ??= openWalk({ list: "sets", libraries: () => window.libraries });
  const out = [];
  for (const [step, arg] of steps) {
    if (step === "find") {
      const found = await window.walk.find(arg, false);
      window.found = found;
      out.push(found && [found.item.one.id, found.item.place, found.item.total,
                         found.next?.one.id ?? null]);
    } else if (step === "exact") {
      const found = await window.walk.find(arg, true);
      window.found = found;
      out.push(found && [found.item.one.id, found.item.place, found.next?.one.id ?? null]);
    } else if (step === "show") {
      window.walk.show(window.found, window.from ?? null);
      out.push(window.walk.history.map((one) => one.id));
    } else if (step === "next") {
      const { from, to } = window.walk.next();
      window.from = from;
      window.to = to;
      out.push([from, to]);
    } else if (step === "back") {
      window.to = window.walk.back();
      out.push(window.to);
    } else if (step === "review") {
      window.walk.review(arg);
      out.push(window.walk.history.length);
    }
  }
  return out;
}"""


def _steps(page: Page, *steps: tuple[str, Any]) -> list[Any]:
    return page.evaluate(WALK_STEPS, [list(step) for step in steps])  # type: ignore[no-any-return]


def test_walking_copy_sets_on_back_and_again(page: Page) -> None:
    """C4 and C10 for sets: next goes to the next set left and wraps round, Back to the very
    set shown before, decided or not, and "Go through them again" walks every set."""
    ready(page)
    fake = SetsFake(page, {7: [30, 31, 32], 8: [80, 81]})
    fake.decided = {31}
    page.evaluate("window.libraries = [{ id: 7, copy_sets: 3 }, { id: 8, copy_sets: 2 }]")
    to = "window.to"
    # 30, then 32 (31 is decided), then 80 in the next library.
    assert _steps(page, ("find", None), ("show", None)) == [[30, 1, 5, 32], []]
    assert _steps(page, ("next", None)) == [
        [{"library": 7, "after": 29, "id": 30}, {"library": 7, "after": 30}]
    ]
    assert _steps(page, ("find", page.evaluate(to)), ("show", None)) == [[32, 3, 5, 80], [30]]
    assert _steps(page, ("next", None)) == [
        [{"library": 7, "after": 31, "id": 32}, {"library": 8, "after": 0}]
    ]
    assert _steps(page, ("find", page.evaluate(to)), ("show", None)) == [[80, 4, 5, 81], [30, 32]]
    # Off the end of the last library: round to the first set left.
    _steps(page, ("next", None))
    assert _steps(page, ("find", page.evaluate(to)), ("show", None))[0] == [81, 5, 5, 30]
    assert _steps(page, ("next", None))[0][1] == {"library": 7, "after": 0}

    # Back: the very set, even once it is decided, then the one before it.
    fake.decided |= {32}
    assert _steps(page, ("back", None)) == [{"library": 8, "after": 79, "id": 80}]
    assert _steps(page, ("back", None)) == [{"library": 7, "after": 31, "id": 32}]
    assert _steps(page, ("exact", page.evaluate(to))) == [[32, 3, 80]]
    assert fake.asked[-2] == "7/copies?left_only=false&after=31&limit=2"
    # A set that has gone: the first one left after where it was.
    fake.sets[7] = [30, 31]
    gone = {"library": 7, "after": 31, "id": 32}
    assert _steps(page, ("exact", gone)) == [[80, 4, 81]]
    assert _steps(page, ("back", None)) == [{"library": 7, "after": 29, "id": 30}]
    assert _steps(page, ("back", None)) == [None]

    # Go through them again: every set from the first, decided or not; Back starts again.
    fake.decided = {30, 31, 80, 81}
    fake.asked.clear()
    assert _steps(page, ("find", None)) == [None]  # nothing left
    assert _steps(page, ("review", True), ("find", None)) == [0, [30, 1, 4, 31]]
    assert fake.asked[-1] == "7/copies?left_only=false&limit=2"
    assert _steps(page, ("show", None), ("next", None))[1][1] == {"library": 7, "after": 30}
    assert _steps(page, ("review", False), ("back", None)) == [0, None]


NAMED_SHOTS: Final = """async (pile) => {
  const { shotsCard } = await import("/app/js/screens/pile_cards.js");
  const card = shotsCard({ pile, shown: pile.pick_photo_id, onChoose: () => {} });
  return [...card.querySelectorAll("button")].map((b) => [
    b.getAttribute("aria-label"), b.querySelector(".pile-shot-note").textContent]);
}"""


def test_button_names_of_a_pick_with_another_note(page: Page) -> None:
    """C11: "our pick" is said once the note isn't exactly "Our pick", and a pick without a
    note (a 422 for its file) is still named by its name and that it is our pick."""
    ready(page)
    cases = [
        (["2042", "Our pick."], ["DSCF2042", "our pick"], "2042, Our pick., DSCF2042, our pick"),
        (["2042", "Culler couldn't open it"], ["DSCF2042", "our pick", "kept"],
         "2042, Culler couldn't open it, DSCF2042, our pick, kept"),
        (["2042", None], ["DSCF2042", "our pick"], "2042, DSCF2042, our pick"),
        (["2042", ""], ["DSCF2042", "our pick"], "2042, DSCF2042, our pick"),
    ]  # fmt: skip
    for visible, extra, name in cases:
        assert page.evaluate(BUTTON_NAME, [visible, extra]) == name

    def photo(photo_id: int, note: str | None, mark: str = "none") -> dict[str, Any]:
        return {"id": photo_id, "name": f"DSCF{photo_id}.JPG", "note": note, "mark": mark,
                "has_thumb": False}  # fmt: skip

    pile = {
        "pick_photo_id": 2042,
        "photos": [photo(2042, "Culler couldn't open it", "keep"), photo(2043, None)],
    }
    assert page.evaluate(NAMED_SHOTS, pile) == [
        ["2042, Culler couldn't open it, DSCF2042, our pick, kept", "Culler couldn't open it"],
        ["2043, DSCF2043", ""],
    ]
    pile = {"pick_photo_id": 2042, "photos": [photo(2042, None), photo(2043, "Softer")]}
    assert page.evaluate(NAMED_SHOTS, pile)[0] == ["2042, DSCF2042, our pick", ""]


PREVIEWS: Final = """async (id) => {
  const { openPreviews } = await import("/app/js/previews.js");
  window.told = [];
  window.previews = openPreviews({ onMessage: (one) => window.told.push(one) });
  const img = window.previews.bigPicture({ id, has_thumb: true }, "DSCF2042, our pick");
  document.body.append(img);
  window.previews.load(id);
  return [img.getAttribute("src"), img.alt];
}"""


def test_the_big_picture_shared_by_the_screens(page: Page, problems: list[str]) -> None:
    """B6, once for Bursts and Copies: the thumbnail, then the preview; busy is asked again;
    a file that can't be read says why; nothing is asked for once closed."""
    ready(page)
    asked: list[int] = []
    plan: dict[int, list[tuple[int, Any]]] = {
        1: [(503, {"error": {"code": "busy_pictures", "message": "Busy."}})],
        2: [(422, {"error": {"code": "unreadable", "message": "It is damaged."}})] * 2,
    }

    def answer(route: Any) -> None:
        photo = int(route.request.url.split("/")[-2])
        asked.append(photo)
        if plan.get(photo):
            status, body = plan[photo].pop(0)
            route.fulfill(status=status, json=body)
        else:
            route.fulfill(body=_picture(), content_type="image/jpeg")

    page.route("**/api/photos/*/preview", answer)
    page.route("**/api/photos/*/thumb", lambda route: route.fulfill(body=_picture()))
    assert page.evaluate(PREVIEWS, 1) == ["/api/photos/1/thumb", "DSCF2042, our pick"]
    until(
        page, lambda: page.evaluate("document.querySelector('body > img').src").endswith("/preview")
    )
    assert asked == [1, 1, 1]  # the picture and why, then again a second later

    page.evaluate(PREVIEWS, 2)
    until(page, lambda: page.evaluate("window.told.length") == 1)
    assert page.evaluate("[window.told, window.previews.message(2)]") == [[2], "It is damaged."]
    page.evaluate("window.previews.load(2)")  # asked once only, until clear()
    page.evaluate("window.previews.clear(); window.previews.close(); window.previews.load(3)")
    page.wait_for_timeout(200)
    assert asked == [1, 1, 1, 2, 2]
    only_failed_requests(problems)  # the 503 and the 422s


def test_closing_stops_a_busy_preview_from_being_asked_again(
    page: Page, problems: list[str]
) -> None:
    """A preview refused as busy is asked again a second later, unless the screen is closed
    meanwhile: then nothing is asked for."""
    ready(page)
    asked: list[int] = []

    def answer(route: Any) -> None:
        asked.append(int(route.request.url.split("/")[-2]))
        busy = {"error": {"code": "busy_pictures", "message": "Busy."}}
        route.fulfill(status=503, json=busy)

    page.route("**/api/photos/*/preview", answer)
    page.route("**/api/photos/*/thumb", lambda route: route.fulfill(body=_picture()))
    page.evaluate(PREVIEWS, 4)
    until(page, lambda: asked == [4, 4])  # the picture, and why: busy
    page.wait_for_timeout(200)  # the answer is heard of, and the timer set
    page.evaluate("window.previews.close()")
    page.wait_for_timeout(1500)  # past the second it would have waited
    assert asked == [4, 4]
    only_failed_requests(problems)  # the two 503s


def _picture() -> bytes:
    return encode_jpeg(scene(7, 300, 200))


MOTION: Final = """async () => {
  const { openMotion } = await import("/app/js/motion.js");
  // A long motion, so that it is still running whenever a slow runner gets to look at it: the
  // 240 ms of --t-next can be over by then, and the animation gone (that is right).
  document.documentElement.style.setProperty("--t-next", "60000ms");
  const moves = openMotion();
  const card = document.createElement("div");
  document.querySelector("main").append(card);
  const wait = (ms) => new Promise((done) => setTimeout(done, ms));
  const frame = () => new Promise((done) => requestAnimationFrame(done));
  // How far into its run the animation is, in ms, against how long ago it began. A busy page
  // starts an animation at its next frame, so it may be behind the clock, never ahead.
  const along = (since) => {
    const [running] = card.getAnimations();
    const into = running.currentTime - running.effect.getComputedTiming().delay;
    return [Math.round(into), Math.round(performance.now() - since)];
  };
  const slid = performance.now();
  moves.inMotion(card, "slide-in", slid, "--t-next");
  const [first] = card.getAnimations();
  await first.ready;
  const began = [first.startTime, first.effect.getComputedTiming().delay];
  await wait(100);
  moves.inMotion(card, "slide-in", slid, "--t-next"); // drawn again, in place
  await frame();
  const [still] = card.getAnimations();
  const left = still === first && still.startTime === began[0]
    && still.effect.getComputedTiming().delay === began[1];
  const kept = along(slid);
  const again = performance.now();
  moves.inMotion(card, "slide-in", again, "--t-next"); // another one, on the same card
  await frame();
  const result = [left, kept, along(again)];
  card.remove();
  document.documentElement.style.removeProperty("--t-next");
  return result;
}"""


def test_motion_goes_on_where_it_was_on_a_card_drawn_again_in_place(page: Page) -> None:
    """A card that stays on the page while the screen is drawn again goes on from where its
    motion was, not twice as far; a new motion on it starts from the beginning."""
    ready(page)
    left, (kept_at, kept_since), (new_at, new_since) = page.evaluate(MOTION)
    assert left  # the same run, from the same start: it goes on where it was
    assert kept_at <= kept_since + 40, (kept_at, kept_since)  # not twice as far
    assert new_at <= new_since + 40, (new_at, new_since)  # the new one from its beginning


# --- Removal: what was typed, reasons, batch titles, waiting for a job (6c-2) ---------------

REMOVAL: Final = """async ([name, args]) => (await import("/app/js/removal.js"))[name](...args)"""


def removal(page: Page, name: str, *args: Any) -> Any:
    return page.evaluate(REMOVAL, [name, list(args)])


def test_typed_count(page: Page) -> None:
    """H6: the digits of the count, with commas and spaces left out; nothing else, and never
    for no photos."""
    ready(page)
    accepted = [("312", 312), ("3,12", 312), (" 312 ", 312), ("1,240", 1240), ("1\u00a0240", 1240)]
    for text, n in accepted:
        assert removal(page, "typedCount", text, n) is True, (text, n)
    for text, n in [
        ("31", 312),
        ("3120", 312),
        ("312.0", 312),
        ("", 0),
        ("0", 0),
        ("-312", 312),
        ("\uff13\uff11\uff12", 312),  # full-width digits
        ("3\t12", 312),
        ("312\n", 312),
        ("3\n12", 312),
    ]:
        assert removal(page, "typedCount", text, n) is False, (text, n)


def test_typed_empty(page: Page) -> None:
    """H11: "empty" in any case, with spaces around it; nothing else."""
    ready(page)
    for text in ["empty", "Empty", " EMPTY "]:
        assert removal(page, "typedEmpty", text) is True, text
    for text in ["empt", "empty!", "emptyy", "e m p t y", ""]:
        assert removal(page, "typedEmpty", text) is False, text


REASONS_LIST: Final = """async (groups) => {
  const list = (await import("/app/js/removal.js")).reasonsList(groups);
  document.querySelector("main").append(list);
  return [list.textContent, list.querySelectorAll("b").length];
}"""


REASON_LINES: Final = """async (groups) => {
  const list = (await import("/app/js/removal.js")).reasonsList(groups);
  return [...list.querySelectorAll(".reason")].map((r) =>
    [...r.querySelectorAll("p")].map((p) => p.textContent));
}"""


def test_group_reasons(page: Page) -> None:
    """H9: by reason in first-seen order, at most 5 names each, and how many more; the photos
    without a name are counted once, as photos Culler no longer knows. Names and reasons stay
    text."""
    ready(page)
    changed = "It changed since Culler last looked. Scan again first."
    last = "It's the last photo left in its burst or lookalikes."
    items = [
        {"name": "A.JPG", "reason": changed},
        {"name": "B.JPG", "reason": last},
        *({"name": f"C{n}.JPG", "reason": changed} for n in range(5)),
        {"name": None, "reason": changed},
        {"name": None, "reason": changed},
    ]
    groups = removal(page, "groupReasons", items)
    assert groups == [
        {
            "reason": changed,
            "count": 8,
            "names": ["A.JPG", "C0.JPG", "C1.JPG", "C2.JPG", "C3.JPG"],
            "more": 1,
            "unknown": 2,
        },
        {"reason": last, "count": 1, "names": ["B.JPG"], "more": 0, "unknown": 0},
    ]
    assert removal(page, "groupReasons", items[-1:]) == [
        {"reason": changed, "count": 1, "names": [], "more": 0, "unknown": 1}
    ]
    assert removal(page, "groupReasons", items, 2)[0]["names"] == ["A.JPG", "C0.JPG"]
    lines = page.evaluate(REASON_LINES, removal(page, "groupReasons", items))
    assert lines == [
        [
            f"{changed} (8)",
            "A.JPG, C0.JPG, C1.JPG, C2.JPG, C3.JPG and 1 more",
            "2 photos Culler no longer knows",
        ],
        [f"{last} (1)", "B.JPG"],
    ]
    many = [{"name": None, "reason": changed}] * 1240
    lines = page.evaluate(REASON_LINES, removal(page, "groupReasons", many))
    assert lines == [[f"{changed} (1,240)", "1,240 photos Culler no longer knows"]]
    lines = page.evaluate(REASON_LINES, removal(page, "groupReasons", items[-1:]))
    assert lines == [[f"{changed} (1)", "1 photo Culler no longer knows"]]
    html = [{"reason": "<i>why</i>", "count": 1, "names": ["<b>x</b>"], "more": 0}]
    text, bold = page.evaluate(REASONS_LIST, html)
    assert "<b>x</b>" in text
    assert "<i>why</i> (1)" in text
    assert bold == 0


BATCH_TITLE: Final = """async ([made, now]) => {
  const { batchTitle } = await import("/app/js/removal.js");
  return batchTitle(new Date(...made).getTime() / 1000, new Date(...now));
}"""


def test_batch_title(page: Page) -> None:
    """H2: the computer's own time of `created_at`; the year only when it isn't this one."""
    ready(page)
    assert page.evaluate(BATCH_TITLE, [[2025, 11, 18, 15, 42], [2025, 5, 1]]) == (
        "Thu 18 Dec, 3:42pm"
    )
    assert page.evaluate(BATCH_TITLE, [[2025, 11, 17, 9, 10], [2026, 0, 2]]) == (
        "Wed 17 Dec 2025, 9:10am"
    )
    assert page.evaluate(BATCH_TITLE, [[2025, 0, 5, 0, 5], [2025, 0, 5]]) == "Sun 5 Jan, 12:05am"


RUN_JOB: Final = """async () => {
  const { runJob } = await import("/app/js/job.js");
  return runJob("/api/batches/3/put-back", { photo_ids: null });
}"""


def test_run_job_waits_for_its_own_job(page: Page) -> None:
    """H7: the request starts job 7; an older job that ended, then 7 running, are passed by;
    it resolves with job 7 once that has ended, failed or not."""
    ready(page)
    sent: list[Any] = []
    answers: list[dict[str, Any]] = [
        {"id": 6, "kind": "update", "state": "done", "error": None, "result": {}},
        {"id": 7, "kind": "put_back", "state": "running", "error": None, "result": None},
        {"id": 7, "kind": "put_back", "state": "failed", "error": "It went wrong.", "result": None},
    ]
    asked: list[int] = []

    def start(route: Any) -> None:
        sent.append([route.request.method, route.request.post_data_json])
        route.fulfill(status=202, json=answers[1])

    def job(route: Any) -> None:
        one = answers[min(len(asked), len(answers) - 1)]
        asked.append(one["id"])
        route.fulfill(json={"job": one})

    page.route("**/api/batches/3/put-back", start)
    page.route(re.compile(r"/api/job$"), job)
    assert page.evaluate(RUN_JOB) == answers[2]
    assert sent == [["POST", {"photo_ids": None}]]
    assert asked[:3] == [6, 7, 7]


GRID_TILES: Final = """async () => {
  const { pager, photoTile } = await import("/app/js/screens/grid_cards.js");
  const photo = { id: 4, name: "DSCF2042.JPG", mark: "keep", has_thumb: false };
  const chosen = [];
  const look = (item) => {
    const tile = item.querySelector("button");
    return [tile.className, tile.getAttribute("aria-label"), tile.getAttribute("aria-pressed"),
            tile.querySelector(".shot-badge") !== null];
  };
  const onChoose = (id) => chosen.push(id);
  const kept = photoTile({ photo, pressed: true, extra: ["kept"], onChoose });
  const held = photoTile({ photo: { ...photo, mark: "set_aside" }, pressed: false, dim: true,
                           extra: ["in the Holding area"], onChoose: () => {} });
  kept.querySelector("button").click();
  const moves = pager({ first: 121, last: 240, total: 52310, onPrevious: () => {}, onNext: false });
  return [kept.tagName, look(kept), look(held), chosen, moves.textContent,
          [...moves.querySelectorAll("button")].map((b) => b.ariaDisabled)];
}"""


def test_grid_tiles_and_pager(page: Page) -> None:
    """The tiles and pager Every photo and the Holding area share: a Holding tile is dimmed,
    without a mark, and named "in the Holding area"."""
    ready(page)
    assert page.evaluate(GRID_TILES) == [
        "LI",
        ["pile-shot photo-tile kept", "DSCF2042, kept", "true", True],
        ["pile-shot photo-tile dim", "DSCF2042, in the Holding area", "false", False],
        [4],
        "Photos 121\u2013240 of 52,310Previous pageNext page",
        [None, "true"],
    ]


# The same, but a promise that never ends fails the test instead of hanging it.
RUN_JOB_OR_STUCK: Final = """async () => {
  const { runJob } = await import("/app/js/job.js");
  const stuck = new Promise((done) => setTimeout(() => done("still waiting"), 5000));
  return Promise.race([runJob("/api/batches/3/put-back", { photo_ids: null }), stuck]);
}"""


def test_run_job_gives_up_when_another_job_took_over(page: Page) -> None:
    """Job ids only grow (jobs.py). Once a newer job is the one asked for, job 7 ended unseen:
    it resolves as "lost", so its dialog never stays locked."""
    ready(page)
    started = {"id": 7, "kind": "put_back", "state": "running", "error": None, "result": None}
    answers: list[dict[str, Any]] = [started, {**started, "id": 8, "kind": "update"}]
    asked: list[int] = []

    def job(route: Any) -> None:
        one = answers[min(len(asked), len(answers) - 1)]
        asked.append(one["id"])
        route.fulfill(json={"job": one})

    page.route("**/api/batches/3/put-back", lambda route: route.fulfill(status=202, json=started))
    page.route(re.compile(r"/api/job$"), job)
    assert page.evaluate(RUN_JOB_OR_STUCK) == {**started, "state": "lost", "result": None}
    assert asked[:2] == [7, 8]


# --- The viewer's arithmetic, its pictures and its captions (6d) -----------------------------

ZOOM: Final = """async ([name, args]) => (await import("/app/js/zoom.js"))[name](...args)"""


def zoom(page: Page, name: str, *args: Any) -> Any:
    return page.evaluate(ZOOM, [name, list(args)])


def _near(box: dict[str, float], **expected: float) -> None:
    assert box.keys() >= expected.keys()
    for key, value in expected.items():
        assert box[key] == pytest.approx(value, abs=1e-6), (key, box)


def test_fit_box(page: Page) -> None:
    """The whole photo, as large as the panel lets it be, in the middle (`contain`)."""
    ready(page)
    landscape, portrait = {"w": 6000, "h": 4000}, {"w": 4000, "h": 6000}
    box = zoom(page, "fitBox", landscape, {"w": 400, "h": 800})
    _near(box, left=0, top=800 / 2 - 400 / 3, width=400, height=800 / 3)
    box = zoom(page, "fitBox", portrait, {"w": 900, "h": 600})
    _near(box, left=250, top=0, width=400, height=600)
    box = zoom(page, "fitBox", {"w": 3000, "h": 2000}, {"w": 300, "h": 200})
    _near(box, left=0, top=0, width=300, height=200)


PHOTO: Final = {"w": 6000, "h": 4000}
PANEL: Final = {"w": 1000, "h": 800}


def test_full_box_is_one_pixel_per_device_pixel(page: Page) -> None:
    ready(page)
    middle = {"zoom": "full", "x": 0.5, "y": 0.5}
    _near(zoom(page, "fullBox", PHOTO, PANEL, middle, 1), width=6000, height=4000)
    _near(zoom(page, "fullBox", PHOTO, PANEL, middle, 2), width=3000, height=2000)


def test_full_box_centres_the_view(page: Page) -> None:
    """The view's point of the photo is in the middle of the panel."""
    ready(page)
    box = zoom(page, "fullBox", PHOTO, PANEL, {"zoom": "full", "x": 0.5, "y": 0.5}, 1)
    _near(box, left=500 - 3000, top=400 - 2000)
    box = zoom(page, "fullBox", PHOTO, PANEL, {"zoom": "full", "x": 0.25, "y": 0.75}, 1)
    _near(box, left=500 - 1500, top=400 - 3000)
    box = zoom(page, "fullBox", PHOTO, PANEL, {"zoom": "full", "x": 0.25, "y": 0.75}, 2)
    _near(box, left=500 - 750, top=400 - 1500)


def test_full_box_never_shows_mat_inside_the_photo(page: Page) -> None:
    """At an edge the photo's edge meets the panel's; a photo smaller than its panel, on an
    axis, is in the middle on that axis whatever the view."""
    ready(page)
    box = zoom(page, "fullBox", PHOTO, PANEL, {"zoom": "full", "x": 0, "y": 0}, 1)
    _near(box, left=0, top=0)
    box = zoom(page, "fullBox", PHOTO, PANEL, {"zoom": "full", "x": 1, "y": 1}, 1)
    _near(box, left=1000 - 6000, top=800 - 4000)
    small = {"w": 600, "h": 400}
    for x, y in [(0, 0), (0.5, 0.5), (1, 1)]:
        box = zoom(page, "fullBox", small, PANEL, {"zoom": "full", "x": x, "y": y}, 1)
        _near(box, left=200, top=200, width=600, height=400)
    wide = {"w": 2000, "h": 400}  # larger across, smaller down
    box = zoom(page, "fullBox", wide, PANEL, {"zoom": "full", "x": 0.5, "y": 0}, 1)
    _near(box, left=-500, top=200)


def test_pan_moves_the_same_fraction(page: Page) -> None:
    """One drag in the panel of the larger photo: one view for both, so the same place of each
    is in the middle, each picture moved by its own scale."""
    ready(page)
    big, half = {"w": 6000, "h": 4000}, {"w": 3000, "h": 2000}
    view = {"zoom": "full", "x": 0.5, "y": 0.5}
    moved = zoom(page, "panBy", view, 600, -400, big, 1)
    assert moved == pytest.approx({"zoom": "full", "x": 0.4, "y": 0.6})
    for photo, scale in [(big, 1), (half, 0.5)]:
        before = zoom(page, "fullBox", photo, PANEL, view, 1)
        after = zoom(page, "fullBox", photo, PANEL, moved, 1)
        assert after["left"] - before["left"] == pytest.approx(600 * scale)
        assert after["top"] - before["top"] == pytest.approx(-400 * scale)
    # On a screen of two device pixels to a CSS pixel, half the drag goes as far.
    assert zoom(page, "panBy", view, 300, 0, big, 2)["x"] == pytest.approx(0.4)
    # The view stays on the photo.
    assert zoom(page, "panBy", view, -99999, 99999, big, 1) == {"zoom": "full", "x": 1, "y": 0}
    assert zoom(page, "clampView", {"zoom": "full", "x": -0.2, "y": 1.5}) == {
        "zoom": "full",
        "x": 0,
        "y": 1,
    }
    assert zoom(page, "clampView", {"zoom": "fit", "x": 0.3, "y": 0.7}) == pytest.approx(
        {"zoom": "fit", "x": 0.3, "y": 0.7}
    )


def test_point_at(page: Page) -> None:
    ready(page)
    box = {"left": 100, "top": 50, "width": 400, "height": 200}
    assert zoom(page, "pointAt", box, 300, 150) == pytest.approx({"x": 0.5, "y": 0.5})
    assert zoom(page, "pointAt", box, 200, 100) == pytest.approx({"x": 0.25, "y": 0.25})
    assert zoom(page, "pointAt", box, 0, 900) == pytest.approx({"x": 0, "y": 1})


ASK: Final = """async ([url, tries]) => {
  const { askForPicture } = await import("/app/js/previews.js");
  window.heard = [];
  window.cancel = askForPicture(url, {
    onShown: () => window.heard.push(["shown"]),
    onFailed: (status, code, message) => window.heard.push(["failed", status, code, message]),
    ...(tries ? { tries } : {}),
  });
}"""


def test_ask_for_picture_retries_a_busy_picture(page: Page, problems: list[str]) -> None:
    """B6 for any picture: busy is asked again a second later; a file that can't be read gives
    its reason; a picture the browser can't show (a stream cut short still comes as 200) is a
    failure too; `tries` caps the asking; once cancelled nothing is asked for or heard."""
    ready(page)
    busy = (503, {"error": {"code": "busy_pictures", "message": "Busy."}})
    damaged = (422, {"error": {"code": "unreadable", "message": "It is damaged."}})
    asked: list[int] = []
    plan: dict[int, list[tuple[int, Any]]] = {1: [busy, busy], 2: [damaged] * 2}

    def answer(route: Any) -> None:
        photo = int(route.request.url.split("/")[-2])
        asked.append(photo)
        if photo == 3:  # cut short: a JPEG that stops after its first bytes
            route.fulfill(body=_picture()[:40], content_type="image/jpeg")
        elif photo >= 4 or plan.get(photo):
            status, body = plan[photo].pop(0) if plan.get(photo) else busy
            route.fulfill(status=status, json=body)
        else:
            route.fulfill(body=_picture(), content_type="image/jpeg")

    def heard() -> Any:
        return page.evaluate("window.heard")

    page.route("**/api/photos/*/full", answer)
    page.evaluate(ASK, ["/api/photos/1/full", None])
    until(page, lambda: heard() == [["shown"]])
    assert asked == [1, 1, 1]  # the picture and why, then the picture again a second later

    page.evaluate(ASK, ["/api/photos/2/full", None])
    until(page, lambda: heard() != [])
    assert heard() == [["failed", 422, "unreadable", "It is damaged."]]
    assert asked.count(2) == 2

    page.evaluate(ASK, ["/api/photos/3/full", None])
    until(page, lambda: heard() != [])
    [[said, status, *_]] = heard()
    assert (said, status) == ("failed", 200)
    assert asked.count(3) == 4  # a picture now, so asked once more: twice is no picture

    page.evaluate(ASK, ["/api/photos/4/full", 2])
    until(page, lambda: heard() != [])
    assert heard() == [["failed", 503, "busy_pictures", "Busy."]]
    assert asked.count(4) == 4  # two tries, each the picture and why

    page.evaluate(ASK, ["/api/photos/5/full", None])
    until(page, lambda: asked.count(5) == 2)  # the picture, and why: busy
    page.wait_for_timeout(200)  # the answer is heard of, and the timer set
    page.evaluate("window.cancel()")
    page.wait_for_timeout(1500)  # past the second it would have waited
    assert asked.count(5) == 2
    assert heard() == []
    only_failed_requests(problems)


READS: Final = """() => {
  window.reads = 0;
  for (const name of ["text", "json", "arrayBuffer", "blob"]) {
    const own = Response.prototype[name];
    Response.prototype[name] = function (...args) {
      if (this.url.includes("/full")) window.reads += 1; // the page asks for more
      return own.apply(this, args);
    };
  }
}"""


def test_why_a_picture_failed_stops_at_an_image(page: Page, problems: list[str]) -> None:
    """The request that says why reads the words of an error, but never a picture: an answer
    that is an image stops at its headers (a full picture may be tens of MB)."""
    ready(page)
    asked: list[str] = []

    def answer(route: Any) -> None:
        asked.append(route.request.resource_type)
        photo = int(route.request.url.split("/")[-2])
        if photo == 6:  # a picture the browser can't show, every time
            route.fulfill(body=_picture()[:40] + bytes(2_000_000), content_type="image/jpeg")
        else:
            damaged = {"error": {"code": "unreadable", "message": "It is damaged."}}
            route.fulfill(status=422, json=damaged)

    page.route("**/api/photos/*/full", answer)
    page.evaluate(READS)
    page.evaluate(ASK, ["/api/photos/6/full", None])
    until(page, lambda: page.evaluate("window.heard") != [])
    [[said, status, code, _]] = page.evaluate("window.heard")
    assert (said, status, code) == ("failed", 200, "unexpected")
    assert asked == ["image", "fetch", "image", "fetch"]
    assert page.evaluate("window.reads") == 0  # neither picture was read by the request

    page.evaluate(ASK, ["/api/photos/7/full", None])
    until(page, lambda: page.evaluate("window.heard") != [])
    assert page.evaluate("window.heard") == [["failed", 422, "unreadable", "It is damaged."]]
    assert page.evaluate("window.reads") == 1  # the words of the error
    only_failed_requests(problems)


ASK_WITHIN: Final = """async ([url, limit]) => {
  const { askForPicture } = await import("/app/js/previews.js");
  window.heard = [];
  const began = performance.now();
  askForPicture(url, {
    limit,
    onShown: () => window.heard.push(["shown"]),
    onFailed: (status, code) => window.heard.push([status, code, performance.now() - began]),
  });
}"""


def test_why_a_picture_failed_waits_as_long_as_asked(page: Page, problems: list[str]) -> None:
    """`limit`: the request that says why gives up after that long without an answer."""
    ready(page)
    held: list[Any] = []

    def answer(route: Any) -> None:
        if route.request.resource_type == "fetch":
            held.append(route)  # no answer
        else:
            route.fulfill(status=503, json={"error": {"code": "busy_pictures", "message": "B."}})

    page.route("**/api/photos/*/full", answer)
    page.evaluate(ASK_WITHIN, ["/api/photos/8/full", 300])
    until(page, lambda: page.evaluate("window.heard") != [])
    [[status, code, waited]] = page.evaluate("window.heard")
    assert (status, code) == (0, "no_answer")
    assert 250 <= waited < 5000, waited
    assert len(held) == 1
    problems.clear()  # the 503 and the request given up


CAPTION: Final = """async ([photo, pile]) =>
  (await import("/app/js/screens/pile_cards.js")).captionOf(photo, pile)"""


def test_caption_of(page: Page) -> None:
    """B4's caption under a shot, and how the shots card draws it: our pick or a plain note,
    and the user's mark beside either."""
    ready(page)
    pile = {"pick_photo_id": 1}

    def caption(photo_id: int, note: str | None, mark: str = "none") -> Any:
        photo = {"id": photo_id, "name": f"DSCF{photo_id}.JPG", "note": note, "mark": mark}
        return page.evaluate(CAPTION, [photo, pile])

    assert caption(1, "Our pick") == {"text": "Our pick", "kind": "pick", "mark": None}
    for note in [
        "Just as sharp",
        "A hair softer",
        "Softer",
        "Blurry, probably a miss",
        "Bright parts lost",
        "Dark parts lost",
        "Sharpest",
        "Culler couldn't open it",
    ]:
        assert caption(2, note) == {"text": note, "kind": "note", "mark": None}
    assert caption(2, "Softer", "keep") == {"text": "Softer", "kind": "note", "mark": "kept"}
    assert caption(2, "Softer", "set_aside") == {
        "text": "Softer",
        "kind": "note",
        "mark": "set-aside",
    }
    assert caption(1, "Our pick", "keep") == {"text": "Our pick", "kind": "pick", "mark": "kept"}
    assert caption(1, "Our pick", "set_aside") == {
        "text": "Our pick",
        "kind": "pick",
        "mark": "set-aside",
    }
    assert caption(2, None) == {"text": "", "kind": "note", "mark": None}


FAILING_KEY: Final = """async () => {
  const { openViewer } = await import("/app/js/viewer.js");
  const photo = { id: 7, name: "DSCF0007.JPG", folder: "2024", mark: "none", rating: 0,
                  width: 300, height: 200, has_raw: false, has_thumb: true, error: null };
  const shown = () => ({ photos: [photo], chosen: [7], title: "Full screen" });
  window.ran = 0;
  openViewer({
    ...shown(),
    captions: () => ({ text: "DSCF0007", kind: "note", mark: null }),
    alt: () => "DSCF0007",
    keys: { p: async () => { window.ran += 1; throw new Error("the screen failed"); } },
    current: shown,
  });
}"""


def test_a_key_that_fails_in_the_viewer(page: Page) -> None:
    """K13: a screen's function that fails in Full screen leaves no error unhandled; the
    viewer says so in its own words and still shows the screen's photo."""
    ready(page)
    page.route("**/api/photos/7/*", lambda route: route.fulfill(body=_picture()))
    page.evaluate(FAILING_KEY)
    viewer = page.locator("dialog.viewer[open]")
    expect(viewer).to_be_visible()
    page.keyboard.press("p")
    until(page, lambda: page.evaluate("window.ran") == 1)
    expect(viewer.locator(".toast")).to_have_text("Something went wrong in Culler. Try again.")
    expect(viewer.locator(".viewer-panel img")).to_have_attribute("alt", "DSCF0007")
