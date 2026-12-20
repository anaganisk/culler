"""Home's "Finding lookalikes" card, drawn from GET /api/ai as the test makes it up
(docs/CONTRIBUTING.md: no network without consent)."""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any, Final

import pytest
from playwright.sync_api import Locator, Page, expect

from tests.browser.helpers import card_titled, requests_from_now, texts_of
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
    shoot(page, "home-model-no-add-on")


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
    shoot(page, "home-model-ready")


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


@pytest.mark.parametrize("state", ["off", "fell back + problem", "downloading"])
def test_home_still_fits_1440(page: Page, state: str) -> None:
    """Four photos on every count card and the longest library lines, whatever the card says."""
    page.set_viewport_size({"width": 1440, "height": 900})
    worst = _ai(
        model=READY,
        device={**STATES["fell back to CPU"]["device"], "problem": "stopped_unexpectedly"},
    )
    ai = {"off": _ai(), "fell back + problem": worst, "downloading": STATES["downloading"]}[state]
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
