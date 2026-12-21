"""Home's "Finding lookalikes" card, drawn from GET /api/ai as the test makes it up
(docs/CONTRIBUTING.md: no network without consent)."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Locator, Page, Route, expect

from culler.ai import models
from tests.browser.conftest import new_tab
from tests.browser.helpers import (
    card_titled,
    css_of,
    focus_by_keyboard,
    listen,
    only_failed_requests,
    requests_from_now,
    round_trip,
    texts_of,
    toast_of,
    until,
)
from tests.browser.holding_helpers import pictures_shown
from tests.browser.shots import shoot
from tests.browser.test_home import BUSY, FULL, World, _ai, _empty, _job, _library

pytestmark = pytest.mark.browser

Json = dict[str, Any]
TITLE: Final = "Finding lookalikes"
OFF: Final = "A model that runs on this computer helps Culler find lookalikes better."
EACH_TIME: Final = "Culler uses it each time it looks through a library."
NOT_RUN_YET: Final = "On. Culler starts using it the next time it looks through a library."
PROBLEMS: Final = {
    "model_unusable": "At the last update Culler couldn't run the model. culler doctor says why.",
    "stopped_unexpectedly": (
        "At the last update the model stopped unexpectedly. Culler tries again next time."
    ),
    "failed": (
        "At the last update something went wrong with the model. Culler tries again next time."
    ),
}
HERE_NO_ADD_ON: Final = (
    "The model is here, but the add-on it needs isn't installed, so Culler doesn't use it."
)
AT: Final = "2026-12-20T14:02:11+01:00"
READY: Final = {"state": "ready"}


def _day(iso: str) -> str:
    """when.js dayName of the day `iso` was on here: the year too when it isn't this one."""
    at = datetime.fromisoformat(iso).astimezone()
    year = "" if at.year == date.today().year else f" {at.year}"
    return f"{at.strftime('%A')}, {at.day} {at.strftime('%b')}{year}"


# Every state the card can be in, by name, for the tests that go through them all.
STATES: Final[dict[str, Json]] = {
    "off": _ai(),
    "partial": _ai(model={"partial": 41_200_000}),
    "no add-on": _ai(addon={"installed": False}),
    "damaged": _ai(model={"state": "broken", "error": "the file is the wrong size"}),
    "ready on Core ML": _ai(model=READY, device={"runs_on": "CoreML", "ran_at": AT}),
    "not run yet": _ai(model=READY),
    "ready on CPU": _ai(model=READY, device={"runs_on": "CPU", "ran_at": AT}),
    "fell back to CPU": _ai(
        model=READY,
        device={
            "runs_on": "CPU",
            "ran_at": AT,
            "fell_back": {
                "from": "CoreML",
                "at": AT,
                "why": "it stopped Culler's lookalike process",
            },
        },
    ),
    "fell back to OpenVINO": _ai(
        model=READY,
        device={
            "runs_on": "OpenVINO",
            "ran_at": AT,
            "fell_back": {"from": "DirectML", "at": AT, "why": "DirectML wouldn't start: no"},
        },
    ),
    **{
        problem: _ai(model=READY, device={"runs_on": "CoreML", "ran_at": AT, "problem": problem})
        for problem in PROBLEMS
    },
    "ready, no add-on": _ai(
        model=READY, addon={"installed": False}, device={"runs_on": "CoreML", "ran_at": AT}
    ),
    "fell back from itself": _ai(
        model=READY,
        device={
            "runs_on": "CUDA",
            "ran_at": AT,
            "fell_back": {"from": "CUDA", "at": AT, "why": "it stopped Culler's lookalike process"},
        },
    ),
    "downloading": _ai(model={"state": "downloading", "done": 41_200_000}),
}


def _open(page: Page, ai: Json, *libraries: Json, job: Json | None = None) -> Locator:
    world = World(page, *(libraries or [_library()]), job=job)
    world.ai = ai
    world.open()
    card = card_titled(page, TITLE)
    expect(card.locator("p:not([hidden])").first).not_to_be_empty()
    return card


def _buttons(card: Locator) -> list[str]:
    return [button.inner_text() for button in card.get_by_role("button").all()]


def test_off(page: Page) -> None:
    asked = requests_from_now(page)
    card = _open(page, _ai())
    assert texts_of(card) == [TITLE, OFF, "A one-time download of 88.5 MB.", "Get the model"]
    expect(card.get_by_text("A one-time download of 88.5 MB.")).to_have_class("note")
    expect(card.locator("#model-get")).to_have_class(re.compile(r"\bbtn btn-small\b"))
    assert "/api/ai" in asked()
    assert not [path for path in asked() if path.startswith("/api/ai/")]


def test_off_with_a_partial_file(page: Page) -> None:
    card = _open(page, STATES["partial"])
    assert texts_of(card) == [
        TITLE,
        OFF,
        "41.2 of 88.5 MB is downloaded already.",
        "Get the model",
    ]


def test_no_add_on(page: Page) -> None:
    card = _open(page, STATES["no add-on"])
    assert texts_of(card) == [
        TITLE,
        "A model could help Culler find lookalikes better, but the add-on it needs isn't "
        "installed.",
        "culler doctor says how to add it.",
    ]
    expect(card.get_by_role("button")).to_have_count(0)


def test_damaged(page: Page) -> None:
    card = _open(page, STATES["damaged"])
    line = "The model file is damaged, so Culler doesn't use it: the file is the wrong size."
    assert texts_of(card) == [TITLE, line, "Get it again", "Remove the model"]
    expect(card.get_by_text(line)).to_have_class("note trouble")
    assert _buttons(card) == ["Get it again", "Remove the model"]
    shoot(page, "home-model-damaged")


def test_ready_on_core_ml(page: Page) -> None:
    card = _open(page, STATES["ready on Core ML"])
    assert texts_of(card) == [TITLE, "On. Runs on Core ML.", EACH_TIME, "Remove the model"]
    expect(card.get_by_text(EACH_TIME)).to_have_class("note")
    expect(card.locator("#model-remove")).not_to_have_attribute("aria-disabled", "true")


def test_ready_not_run_yet(page: Page) -> None:
    card = _open(page, STATES["not run yet"])
    assert texts_of(card) == [TITLE, NOT_RUN_YET, "Remove the model"]


def test_ready_on_cpu(page: Page) -> None:
    card = _open(page, STATES["ready on CPU"])
    assert texts_of(card) == [
        TITLE,
        "On. Runs on the processor (CPU).",
        EACH_TIME,
        "Remove the model",
    ]
    expect(card).not_to_contain_text("stopped working")


def test_fell_back_to_cpu(page: Page) -> None:
    card = _open(page, STATES["fell back to CPU"])
    line = (
        f"Core ML stopped working on {_day(AT)}, so Culler uses the processor instead. "
        "It is slower."
    )
    assert texts_of(card) == [TITLE, "On. Runs on the processor (CPU).", line, "Remove the model"]
    expect(card.get_by_text(line)).to_have_class("note")


def test_fell_back_to_another_accelerator(page: Page) -> None:
    card = _open(page, STATES["fell back to OpenVINO"])
    line = f"DirectML stopped working on {_day(AT)}, so Culler uses OpenVINO instead."
    assert texts_of(card) == [TITLE, "On. Runs on OpenVINO.", line, "Remove the model"]


def test_a_fall_back_from_the_provider_it_runs_on_is_not_said(page: Page) -> None:
    """Never "Runs on CUDA. CUDA stopped working …, so Culler uses CUDA instead"."""
    card = _open(page, STATES["fell back from itself"])
    assert texts_of(card) == [TITLE, "On. Runs on CUDA.", EACH_TIME, "Remove the model"]


def test_ready_without_the_add_on(page: Page) -> None:
    """The model is there but can't be used: the card doesn't say "On.", and it can be removed."""
    card = _open(page, STATES["ready, no add-on"])
    how = "culler doctor says how to add it."
    assert texts_of(card) == [TITLE, HERE_NO_ADD_ON, how, "Remove the model"]
    expect(card.get_by_text(HERE_NO_ADD_ON)).not_to_have_class(re.compile(r"\bnote\b"))
    expect(card.get_by_text(how)).to_have_class("note")
    remove = card.locator("#model-remove")
    expect(remove).not_to_have_attribute("aria-disabled", "true")
    remove.click()
    expect(page.get_by_role("dialog").get_by_role("heading")).to_have_text(
        "Remove the lookalike model?"
    )


def test_ready_without_the_add_on_while_busy(page: Page) -> None:
    card = _open(page, STATES["ready, no add-on"], job=_job(kind="move"))
    expect(card.locator("#model-remove")).to_have_attribute("aria-disabled", "true")
    assert texts_of(card)[1] == HERE_NO_ADD_ON
    assert texts_of(card)[-1] == BUSY


@pytest.mark.parametrize("problem", PROBLEMS)
def test_the_last_update_had_a_problem(page: Page, problem: str) -> None:
    card = _open(page, STATES[problem])
    line = PROBLEMS[problem]
    assert texts_of(card) == [TITLE, "On. Runs on Core ML.", EACH_TIME, line, "Remove the model"]
    expect(card.get_by_text(line)).to_have_class("note trouble")


def test_remove_is_off_while_busy(page: Page) -> None:
    card = _open(page, STATES["ready on Core ML"], job=_job(kind="move"))
    expect(card.locator("#model-remove")).to_have_attribute("aria-disabled", "true")
    assert texts_of(card)[-1] == BUSY
    round_trip(page)
    card.locator("#model-remove").click(force=True)
    round_trip(page)
    expect(page.get_by_role("dialog")).to_have_count(0)


def test_the_card_never_says_ai(page: Page) -> None:
    world = World(page, _library())
    world.open()
    card = card_titled(page, TITLE)
    for name, ai in STATES.items():
        world.ai = ai
        page.reload()
        expect(card.locator("p:not([hidden])").first).not_to_be_empty()
        text = card.inner_text()
        assert re.search(r"\bAI\b", text) is None, name
        for word in ("embedding", "neural", "delete"):
            assert word not in text.lower(), (name, word)


def _box(page: Page, title: str) -> Any:
    box = card_titled(page, title).bounding_box()
    assert box is not None
    return box


@pytest.mark.parametrize("width", [1440, 1024, 800])
def test_bottom_row_layout(page: Page, width: int) -> None:
    page.set_viewport_size({"width": width, "height": 900})
    _open(page, _ai())
    hill, space, model = (
        _box(page, title) for title in ("Still climbing", "Space you'll get back", TITLE)
    )
    if width == 1440:
        assert round(hill["y"]) == round(space["y"]) == round(model["y"])
        assert {round(box["width"]) for box in (hill, space, model)} == {round(hill["width"])}
    elif width == 1024:
        assert round(hill["y"]) == round(space["y"]) < round(model["y"])
        assert round(hill["width"]) == round(space["width"])
        assert round(model["width"]) == width - 44
    else:
        assert hill["y"] < space["y"] < model["y"]
        assert {round(box["x"]) for box in (hill, space, model)} == {22}


@pytest.mark.parametrize("state", ["off", "fell back + problem", "downloading", "failed"])
def test_home_still_fits_1440(page: Page, state: str) -> None:
    """Four photos on every count card and the longest library lines, whatever the card says."""
    page.set_viewport_size({"width": 1440, "height": 900})
    worst = _ai(
        model=READY,
        device={**STATES["fell back to CPU"]["device"], "problem": "stopped_unexpectedly"},
    )
    failed = _ai(model={"error": models.CERTIFICATE_MESSAGE})  # the longest of the server's
    ai = {
        "off": _ai(),
        "fell back + problem": worst,
        "downloading": STATES["downloading"],
        "failed": failed,
    }[state]
    other = _library(2, "2024", sorted=False, waiting=1)
    card = _open(page, ai, _library(soft=310, shots=FULL), other)
    expect(page.locator(".hero img")).to_have_count(16)
    expect(card.get_by_role("button").first).to_be_visible()
    assert page.evaluate("document.scrollingElement.scrollHeight <= innerHeight")
    shoot(page, f"home-model-{state.replace(' + ', '-').replace(' ', '-')}")


def test_no_photos_home_has_no_card(page: Page) -> None:
    World(page, _empty()).open()
    expect(page.locator("main")).to_contain_text("No photos here")
    expect(card_titled(page, TITLE)).to_have_count(0)
    expect(page.locator("main > .card")).to_have_count(2)


def test_device_names(page: Page) -> None:
    page.goto("/")
    script = """async () => {
      const { deviceName } = await import('/app/js/screens/model_card.js');
      return ["CoreML", "CPU", "CUDA", "DirectML", "OpenVINO", "MIGraphX"].map(deviceName);
    }"""
    assert page.evaluate(script) == [
        "Core ML",
        "the processor (CPU)",
        "CUDA",
        "DirectML",
        "OpenVINO",
        "MIGraphX",
    ]


# --- Getting the model: consent, progress, Stop and what went wrong (sketches AG, AH, AI) ------

GET: Final = "Get the model"
CONSENT: Final = 'ai/download {"consent":true}'  # what the dialog and "Download again" send
DOWNLOADING: Final = "Downloading the model"
MEANWHILE: Final = "You can use Culler meanwhile."
DOWNLOADED: Final = "Downloaded. Culler uses the model the next time it looks through a library."
STOPPED: Final = "Stopped. Download again to go on from 41.2 MB."
FROM: Final = "88.5 MB from Hugging Face."
COULDNT_CHECK: Final = "Culler couldn't check the model just now."
RING: Final = ["solid", "2px", "2px", "rgb(45, 105, 255)"]  # the light theme's --focus


def _home(page: Page, ai: Json | None = None, *, job: Json | None = None) -> World:
    """Home with the card drawn from `ai` (the downloads standing still unless the test moves
    them, so that the numbers can be checked)."""
    world = World(page, _library(), job=job)
    world.ai = ai if ai is not None else _ai()
    world.ai_step = 0
    world.open()
    expect(card_titled(page, TITLE).locator("p:not([hidden])").first).not_to_be_empty()
    return world


def _dialog(page: Page) -> Locator:
    return page.get_by_role("dialog")


def _done(world: World, done: int) -> None:
    """The server's download has got so far."""
    world.ai = {**world.ai, "model": {**world.ai["model"], "done": done}}


def _ai_posts(world: World) -> list[str]:
    return [sent for sent in world.sent if sent.startswith("ai/")]


def test_consent_dialog_says_what_where_and_licence(page: Page) -> None:
    """Every word about the file is the server's, none the page's own."""
    other = {
        "name": "DINOv2-tiny",
        "size": 50_000_000,
        "total": 50_000_000,
        "source": "Elsewhere, someone/dinov2-tiny",
        "licence": "MIT",
        "licence_note": "someone's own, made by some-one",
    }
    world = _home(page, _ai(model=other))
    page.locator("#model-get").click()
    dialog = _dialog(page)
    expect(dialog).to_be_visible()
    install = "Already have the file? In a terminal: culler model install FILE"
    assert texts_of(dialog) == [
        "Download the lookalike model?",
        "Culler downloads one file, once. After that it works without the internet again.",
        "File",
        "DINOv2-tiny, 50 MB",
        "From",
        "Elsewhere, someone/dinov2-tiny",
        "Licence",
        "MIT (someone's own, made by some\u2011one)",  # a hyphen in a word never breaks a line
        "It runs only on this computer. Your photos never leave it.",
        install,
        "Cancel",
        "Download 50 MB",
    ]
    expect(dialog.get_by_text(install)).to_have_class("note")
    expect(dialog.locator("dl")).to_have_class(re.compile(r"\bstat-list\b"))
    expect(dialog.get_by_role("button", name="Download 50 MB")).to_have_class("btn btn-primary")
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    round_trip(page)
    assert _ai_posts(world) == []


def test_cancel_and_escape_send_nothing(page: Page) -> None:
    """No network without consent: opening and closing the dialog downloads nothing."""
    asked = requests_from_now(page)
    world = _home(page)
    get = page.locator("#model-get")
    get.click()
    _dialog(page).get_by_role("button", name="Cancel").click()
    expect(_dialog(page)).to_have_count(0)
    expect(get).to_be_focused()
    get.click()
    expect(_dialog(page)).to_be_visible()
    page.keyboard.press("Escape")
    expect(_dialog(page)).to_have_count(0)
    expect(get).to_be_focused()
    page.wait_for_timeout(600)  # time for a poll, if there were one
    round_trip(page)
    assert _ai_posts(world) == []
    assert not [path for path in asked() if path.startswith("/api/ai/")]
    assert texts_of(card_titled(page, TITLE))[-1] == GET


def test_download_sends_consent(page: Page) -> None:
    """Once, however the button is pressed: a double click and a held Enter are one press."""
    world = _home(page)
    said = listen(page)
    page.locator("#model-get").click()
    _dialog(page).get_by_role("button", name="Download 88.5 MB").dblclick()
    expect(_dialog(page)).to_have_count(0)
    card = card_titled(page, TITLE)
    expect(card.get_by_text(DOWNLOADING)).to_be_visible()
    expect(card.locator("#model-stop")).to_be_visible()
    until(page, lambda: DOWNLOADING in said())
    round_trip(page)
    assert _ai_posts(world) == [CONSENT]

    world.ai = _ai()
    world.sent.clear()
    page.reload()
    page.locator("#model-get").click()
    page.keyboard.press("Tab")  # from Cancel
    expect(_dialog(page).get_by_role("button", name="Download 88.5 MB")).to_be_focused()
    for _ in range(4):
        page.keyboard.down("Enter")  # a held key repeats
    page.keyboard.up("Enter")
    expect(card.get_by_text(DOWNLOADING)).to_be_visible()
    round_trip(page)
    assert _ai_posts(world) == [CONSENT]


def test_progress_moves_in_place(page: Page) -> None:
    world = _home(page, STATES["downloading"])
    world.ai_step = 4_000_000
    card = card_titled(page, TITLE)
    stop = card.locator("#model-stop")
    bar = card.locator("progress")
    of = card.get_by_text(re.compile(r" of 88\.5 MB$"))
    expect(of).to_be_visible()
    assert texts_of(card)[1:2] == [DOWNLOADING]
    assert texts_of(card)[-2:] == ["Stop", MEANWHILE]
    expect(bar).to_have_attribute("aria-label", "Download")
    expect(stop).to_have_class("btn")
    page.evaluate("window.firstStop = document.getElementById('model-stop')")
    stop.focus()
    before = (bar.evaluate("bar => bar.value"), of.inner_text())
    gets = world.ai_gets
    until(page, lambda: world.ai_gets >= gets + 2)
    expect(of).not_to_have_text(before[1])
    assert bar.evaluate("bar => bar.value") > before[0]
    assert page.evaluate("document.getElementById('model-stop') === window.firstStop")
    expect(stop).to_be_focused()
    shoot(page, "home-model-progress")

    world.ai = _ai(model=READY)
    expect(card.get_by_text(NOT_RUN_YET)).to_be_visible()
    page.wait_for_timeout(600)  # an answer that was on its way
    gets = world.ai_gets
    page.wait_for_timeout(2000)
    assert world.ai_gets == gets


def test_ready_after_download_is_announced(page: Page) -> None:
    world = _home(page, STATES["downloading"])
    said = listen(page)
    world.ai = _ai(model=READY)
    card = card_titled(page, TITLE)
    expect(card.get_by_text(NOT_RUN_YET)).to_be_visible()
    until(page, lambda: DOWNLOADED in said())
    assert texts_of(card) == [TITLE, NOT_RUN_YET, "Remove the model"]
    # Ready from the start is no news.
    page.reload()
    said = listen(page)
    expect(card.get_by_text(NOT_RUN_YET)).to_be_visible()
    page.wait_for_timeout(300)
    assert DOWNLOADED not in said()


def test_stop(page: Page) -> None:
    world = _home(page, STATES["downloading"])
    said = listen(page)
    card = card_titled(page, TITLE)
    stop = card.locator("#model-stop")
    held: list[Route] = []
    page.route("**/api/ai/download/stop", held.append)
    stop.click()
    until(page, lambda: len(held) == 1)
    expect(stop).to_have_attribute("aria-disabled", "true")
    expect(stop).to_be_focused()
    stop.click(force=True)
    page.keyboard.press("Enter")
    round_trip(page)
    assert len(held) == 1
    held[0].fallback()  # the server's answer: the download has stopped
    expect(card.get_by_text(STOPPED)).to_be_visible()
    assert texts_of(card) == [TITLE, STOPPED, "Download again", FROM]
    expect(card.get_by_text(STOPPED)).not_to_have_class(re.compile("trouble"))
    expect(card.get_by_text(FROM)).to_have_class("note")
    expect(card.locator("#model-again")).to_be_focused()  # not lost with the button
    until(page, lambda: STOPPED in said())
    assert _ai_posts(world) == ["ai/download/stop"]
    shoot(page, "home-model-stopped")


def test_a_failed_download_says_why(page: Page) -> None:
    """Question 6: "Download again" goes on at once; the user said yes to this file already."""
    offline = models.OFFLINE_MESSAGE
    world = _home(page, _ai(model={"error": offline, "partial": 41_200_000}))
    card = card_titled(page, TITLE)
    assert texts_of(card) == [TITLE, offline, "Download again", FROM]
    expect(card.get_by_text(offline)).to_have_class("note trouble")
    expect(card.locator("#model-again")).to_have_class(re.compile(r"\bbtn btn-small\b"))
    card.locator("#model-again").click()
    expect(card.get_by_text(DOWNLOADING)).to_be_visible()
    expect(card.get_by_text("41.2 of 88.5 MB")).to_be_visible()
    expect(_dialog(page)).to_have_count(0)
    round_trip(page)
    assert _ai_posts(world) == [CONSENT]
    said = listen(page)
    world.ai = _ai(model={"error": offline, "partial": 41_200_000})  # it failed again
    expect(card.get_by_text(offline)).to_be_visible()
    until(page, lambda: offline in said())


def test_a_refused_download_is_a_toast(page: Page, problems: list[str]) -> None:
    world = _home(page)
    busy = {"error": {"code": "busy", "message": models.BUSY_MESSAGE}}
    page.route("**/api/ai/download", lambda route: route.fulfill(status=409, json=busy))
    page.locator("#model-get").click()
    _dialog(page).get_by_role("button", name="Download 88.5 MB").click()
    expect(toast_of(page)).to_have_text(models.BUSY_MESSAGE)
    expect(_dialog(page)).to_have_count(0)
    card = card_titled(page, TITLE)
    assert texts_of(card) == [TITLE, OFF, "A one-time download of 88.5 MB.", GET]
    assert _ai_posts(world) == []
    only_failed_requests(problems)


def _polls_stop(page: Page, world: World) -> None:
    """Away from Home, nobody asks about the model any more: an answer already on its way, at
    most, and then none."""
    page.wait_for_timeout(700)
    gets = world.ai_gets
    page.wait_for_timeout(1500)
    assert world.ai_gets == gets


def _go(page: Page, screen: str) -> None:
    page.evaluate(f"location.hash = '#/{screen}'")


def _left_home(page: Page, problems: list[str]) -> None:
    """The test went to Bursts, whose photos and previews it doesn't make up: Culler has none
    of them (404)."""
    only_failed_requests(problems)


def test_download_goes_on_across_screens(page: Page, problems: list[str]) -> None:
    """Review Focus 3: the download runs on the server; the card shows where it is now."""
    world = _home(page)
    page.locator("#model-get").click()
    _dialog(page).get_by_role("button", name="Download 88.5 MB").click()
    card = card_titled(page, TITLE)
    expect(card.get_by_text(DOWNLOADING)).to_be_visible()
    _go(page, "bursts")
    expect(card).to_have_count(0)
    _polls_stop(page, world)
    _done(world, 70_000_000)
    _go(page, "home")
    expect(card.get_by_text("70 of 88.5 MB")).to_be_visible()
    expect(card.locator("progress")).to_have_js_property("value", 70_000_000 / 88_532_934)
    round_trip(page)
    assert _ai_posts(world) == [CONSENT]
    _left_home(page, problems)


def test_polling_stops_away_from_home_after_it_is_drawn_again(
    page: Page, problems: list[str]
) -> None:
    """Home drawn again (here: a move ended) with the same answer as before, then left."""
    world = _home(page, STATES["downloading"], job=_job(kind="move", step=None))
    look = page.get_by_role("button", name="Look again")
    expect(look).to_be_disabled()
    world.job = _job("done", kind="move", step=None)
    expect(look).to_be_enabled()
    page.wait_for_timeout(700)  # the card has heard of the model again: the same
    _go(page, "bursts")
    expect(card_titled(page, TITLE)).to_have_count(0)
    _polls_stop(page, world)
    _left_home(page, problems)


def test_a_reload_shows_the_download(
    page: Page, chromium: Browser, culler_app: str, problems: list[str]
) -> None:
    """Review Focus 3: a reload or a second tab shows the server's numbers; nothing is sent."""
    world = _home(page, STATES["downloading"])
    shown = [TITLE, DOWNLOADING, "41.2 of 88.5 MB", "Stop", MEANWHILE]
    page.reload()
    card = card_titled(page, TITLE)
    expect(card.get_by_text("41.2 of 88.5 MB")).to_be_visible()
    assert texts_of(card) == shown
    with new_tab(chromium, culler_app, problems) as other:
        second = _home(other, world.ai)
        assert texts_of(card_titled(other, TITLE)) == shown
        round_trip(other)
        assert _ai_posts(second) == []
    round_trip(page)
    assert _ai_posts(world) == []


def test_download_while_an_update_runs(page: Page) -> None:
    """The update has Analysing; the download goes on, untouched, and Home shows it after."""
    world = World(page, _library(), job=_job(step="analyse"))
    world.ai = STATES["downloading"]
    world.ai_step = 0
    world.open()
    expect(page.locator("main h1")).not_to_have_text("Home")
    expect(card_titled(page, TITLE)).to_have_count(0)
    _done(world, 60_000_000)
    world.job = _job("done", step="analyse")
    card = card_titled(page, TITLE)
    expect(card.get_by_text("60 of 88.5 MB")).to_be_visible()
    assert texts_of(card)[1] == DOWNLOADING
    round_trip(page)
    assert _ai_posts(world) == []


def test_focus_ring_on_the_card_buttons(page: Page) -> None:
    world = _home(page)
    card = card_titled(page, TITLE)
    for button in ("#model-get", "#model-stop"):
        if button == "#model-stop":
            world.ai = STATES["downloading"]
            page.reload()
        target = card.locator(button)
        focus_by_keyboard(page, target)
        names = ("outlineStyle", "outlineWidth", "outlineOffset", "outlineColor")
        assert [css_of(target, name) for name in names] == RING, button


def test_a_failed_first_check(page: Page, problems: list[str]) -> None:
    """Culler didn't answer about the model: one muted line, no buttons, until it does."""
    world = World(page, _library())
    world.ai_step = 0
    unexpected = {"error": {"code": "unexpected", "message": "Something went wrong."}}

    def refuse(route: Route) -> None:
        route.fulfill(status=500, json=unexpected)

    page.route("**/api/ai", refuse)
    world.open()
    card = card_titled(page, TITLE)
    expect(card.get_by_text(COULDNT_CHECK)).to_be_visible()
    assert texts_of(card) == [TITLE, COULDNT_CHECK]
    expect(card.get_by_text(COULDNT_CHECK)).to_have_class("note")
    expect(card.get_by_role("button")).to_have_count(0)
    assert re.search(r"\bAI\b", card.inner_text()) is None
    page.unroute("**/api/ai", refuse)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the tab shows again
    expect(card.get_by_text(OFF)).to_be_visible()
    assert texts_of(card) == [TITLE, OFF, "A one-time download of 88.5 MB.", GET]
    only_failed_requests(problems)


def test_a_failed_first_check_is_asked_again_once(page: Page, problems: list[str]) -> None:
    """A blip: the card asks once more by itself (2 s later) and shows the answer."""
    world = World(page, _library())
    world.ai_step = 0
    unexpected = {"error": {"code": "unexpected", "message": "Something went wrong."}}
    refused: list[str] = []

    def refuse_once(route: Route) -> None:
        if refused:
            route.fallback()
            return
        refused.append(route.request.url)
        route.fulfill(status=500, json=unexpected)

    page.route("**/api/ai", refuse_once)
    world.open()
    card = card_titled(page, TITLE)
    expect(card.get_by_text(COULDNT_CHECK)).to_be_visible()
    expect(card.get_by_text(OFF)).to_be_visible(timeout=5000)  # no tab change, no redraw
    assert texts_of(card) == [TITLE, OFF, "A one-time download of 88.5 MB.", GET]
    assert world.ai_gets == 1
    only_failed_requests(problems)


def test_a_failed_check_is_asked_again_only_once(page: Page, problems: list[str]) -> None:
    world = World(page, _library())
    world.ai_step = 0
    unexpected = {"error": {"code": "unexpected", "message": "Something went wrong."}}
    refused: list[str] = []

    def refuse(route: Route) -> None:
        refused.append(route.request.url)
        route.fulfill(status=500, json=unexpected)

    page.route("**/api/ai", refuse)
    world.open()
    card = card_titled(page, TITLE)
    expect(card.get_by_text(COULDNT_CHECK)).to_be_visible()
    until(page, lambda: len(refused) == 2)
    page.wait_for_timeout(2500)  # longer than the retry's wait
    assert len(refused) == 2
    assert texts_of(card) == [TITLE, COULDNT_CHECK]
    only_failed_requests(problems)


REMOVE: Final = "Remove the lookalike model?"
REMOVE_SENT: Final = "ai/remove DELETE"


def _ready(page: Page, state: str = "ready on Core ML") -> World:
    return _home(page, STATES[state])


def test_remove_asks_first(page: Page) -> None:
    """Sketch AL: Cancel has the focus; neither Cancel nor Escape sends anything."""
    world = _ready(page)
    remove = page.locator("#model-remove")
    remove.click()
    dialog = _dialog(page)
    expect(dialog.get_by_role("heading")).to_have_text(REMOVE)
    expect(dialog).to_contain_text("Culler finds lookalikes without it from the next update.")
    expect(dialog).to_contain_text("Your photos, marks and piles stay as they are.")
    expect(dialog).to_contain_text("You can download it again any time.")
    expect(dialog.get_by_role("button", name="Cancel")).to_be_focused()
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    expect(remove).to_be_focused()
    remove.click()
    expect(_dialog(page)).to_be_visible()
    page.keyboard.press("Escape")
    expect(_dialog(page)).to_have_count(0)
    round_trip(page)
    assert world.sent == []


def test_remove(page: Page) -> None:
    world = _ready(page)
    page.locator("#model-remove").click()
    _dialog(page).get_by_role("button", name="Remove the model").dblclick()
    expect(_dialog(page)).to_have_count(0)
    expect(toast_of(page)).to_have_text("Removed the model. 412 MB freed.")
    card = card_titled(page, TITLE)
    expect(card.locator("#model-get")).to_be_visible()
    assert texts_of(card) == [TITLE, OFF, "A one-time download of 88.5 MB.", GET]
    assert world.sent == [REMOVE_SENT]


def test_a_refused_remove_says_why(page: Page, problems: list[str]) -> None:
    world = _ready(page)
    page.locator("#model-remove").click()
    world.ai = {**world.ai, "model": {**world.ai["model"], "state": "downloading", "done": 1}}
    _dialog(page).get_by_role("button", name="Remove the model").click()
    why = "The model is downloading. Stop it first, then remove it."
    expect(toast_of(page)).to_have_text(why)
    expect(_dialog(page)).to_have_count(0)
    assert world.sent == [REMOVE_SENT]
    only_failed_requests(problems)


def test_remove_from_damaged(page: Page) -> None:
    world = _ready(page, "damaged")
    page.locator("#model-remove").click()
    expect(_dialog(page).get_by_role("button", name="Cancel")).to_be_focused()
    _dialog(page).get_by_role("button", name="Remove the model").click()
    expect(toast_of(page)).to_have_text("Removed the model. 412 MB freed.")
    expect(card_titled(page, TITLE).locator("#model-get")).to_be_visible()
    assert world.sent == [REMOVE_SENT]


def test_download_again_is_one_press(page: Page) -> None:
    """The guard holds until the answer shows the download, not just until the POST is through."""
    offline = models.OFFLINE_MESSAGE
    world = _home(page, _ai(model={"error": offline, "partial": 41_200_000}))
    card = card_titled(page, TITLE)
    again = card.locator("#model-again")
    held: list[Route] = []
    page.route("**/api/ai", held.append)  # the answer about the model is late
    again.click()
    until(page, lambda: _ai_posts(world) == [CONSENT])
    round_trip(page)
    again.click(force=True)
    page.keyboard.press("Enter")
    round_trip(page)
    assert _ai_posts(world) == [CONSENT]
    for route in held:
        route.fallback()
    expect(card.get_by_text(DOWNLOADING)).to_be_visible()
    assert _ai_posts(world) == [CONSENT]


def test_a_refused_download_again_leaves_other_dialogs(page: Page, problems: list[str]) -> None:
    """The "Download again" button has no dialog of its own to close on an error."""
    world = _home(page, _ai(model={"error": models.OFFLINE_MESSAGE, "partial": 1}))
    busy = {"error": {"code": "busy", "message": models.BUSY_MESSAGE}}
    page.route("**/api/ai/download", lambda route: route.fulfill(status=409, json=busy))
    page.evaluate(
        "import('/app/js/ui.js').then(ui => ui.openDialog("
        "{title: 'Other', body: 'x', actions: [{label: 'Ok'}]}))"
    )
    expect(_dialog(page)).to_be_visible()
    page.locator("#model-again").evaluate("button => button.click()")  # behind the dialog
    expect(toast_of(page)).to_have_text(models.BUSY_MESSAGE)
    expect(_dialog(page)).to_be_visible()
    assert _ai_posts(world) == []
    only_failed_requests(problems)


def test_download_again_comes_back_if_nothing_changes(page: Page) -> None:
    """The download POST succeeds but the state never changes: the button isn't off for good."""
    failed = _ai(model={"error": models.OFFLINE_MESSAGE, "partial": 41_200_000})
    world = _home(page, failed)
    again = page.locator("#model-again")
    page.route("**/api/ai/download", lambda route: route.fulfill(status=202, json=failed))
    again.click()
    expect(again).to_have_attribute("aria-disabled", "true")
    expect(again).not_to_have_attribute("aria-disabled", "true", timeout=6000)
    assert _ai_posts(world) == []


# --- Screenshots (docs/CONTRIBUTING.md §3) -------------------------------------------------


def _real(**changes: Json) -> Json:
    """GET /api/ai with the registry's own file (models.DEFAULT), as the owner will see it."""
    spec = models.DEFAULT
    real = {
        "id": spec.id,
        "name": spec.name,
        "size": spec.size,
        "total": spec.size,
        "source": spec.source,
        "licence": spec.licence,
        "licence_note": spec.licence_note,
    }
    ai = _ai(**changes)
    return {**ai, "model": {**ai["model"], **real}}


SHOT_STATES: Final[dict[str, Json]] = {
    "home-model-off": _real(),
    "home-model-consent": _real(),
    "home-model-downloading": _real(
        model={"state": "downloading", "done": round(models.DEFAULT.size * 0.45)}
    ),
    "home-model-failed": _real(model={"error": models.OFFLINE_MESSAGE, "partial": 41_200_000}),
    "home-model-ready": _real(model=READY, device={"runs_on": "CoreML", "ran_at": AT}),
    "home-model-fell-back": _real(model=READY, device=STATES["fell back to CPU"]["device"]),
    "home-model-problem": _real(
        model=READY,
        device={"runs_on": "CoreML", "ran_at": AT, "problem": "stopped_unexpectedly"},
    ),
    "home-model-no-add-on": _real(addon={"installed": False}),
    "home-model-remove-confirm": _real(model=READY, device={"runs_on": "CoreML", "ran_at": AT}),
    "home-model-busy": _real(model=READY, device={"runs_on": "CoreML", "ran_at": AT}),
    "home-model-check-failed": _real(),
    "home-model-ready-no-add-on": _real(
        model=READY, addon={"installed": False}, device={"runs_on": "CoreML", "ran_at": AT}
    ),
}
# Where the keyboard focus is in each shot (None: the card has no control to show it on).
SHOT_FOCUS: Final[dict[str, str | None]] = {
    "home-model-off": "#model-get",
    "home-model-consent": "Cancel",
    "home-model-downloading": "#model-stop",
    "home-model-failed": "#model-again",
    "home-model-ready": "#model-remove",
    "home-model-fell-back": "#model-remove",
    "home-model-problem": "#model-remove",
    "home-model-no-add-on": None,
    "home-model-remove-confirm": "Cancel",
    "home-model-busy": None,
    "home-model-check-failed": None,
    "home-model-ready-no-add-on": "#model-remove",
}


@pytest.mark.parametrize("name", SHOT_STATES)
def test_screenshots_of_the_model_card(page: Page, problems: list[str], name: str) -> None:
    """With CULLER_SHOTS set: sketches AE to AL on a full Home, each with the keyboard focus
    on a control reached with Tab, and the real model's name, size, source and licence."""
    job = _job(kind="move") if name == "home-model-busy" else None
    world = World(page, _library(soft=310, shots=FULL), job=job)
    world.ai = SHOT_STATES[name]
    world.ai_step = 0
    if name == "home-model-check-failed":
        unexpected = {"error": {"code": "unexpected", "message": "Something went wrong."}}
        page.route("**/api/ai", lambda route: route.fulfill(status=500, json=unexpected))
    world.open()
    card = card_titled(page, TITLE)
    expect(card.locator("p:not([hidden])").first).not_to_be_empty()
    if name == "home-model-check-failed":
        expect(card.get_by_text(COULDNT_CHECK)).to_be_visible()
    if name == "home-model-consent":
        card.locator("#model-get").click()
        expect(_dialog(page)).to_contain_text("DINOv2-small, 88.5 MB")
    if name == "home-model-remove-confirm":
        card.locator("#model-remove").click()
        expect(_dialog(page).get_by_role("heading")).to_have_text(REMOVE)
    if name == "home-model-busy":
        expect(card.locator("#model-remove")).to_have_attribute("aria-disabled", "true")
    focus = SHOT_FOCUS[name]
    if focus is not None:
        if focus == "Cancel":
            target = _dialog(page).get_by_role("button", name="Cancel")
        else:
            target = card.locator(focus)
        focus_by_keyboard(page, target)
    pictures_shown(page)
    shoot(page, name, show=None if focus else card)
    assert world.sent == []  # no shot downloads or removes anything
    if name == "home-model-check-failed":
        only_failed_requests(problems)
