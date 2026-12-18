"""The Move dialog (H5 to H9, sketches N and P): SAFETY step 1's plan, shown, and step 2, which
only the typed number confirms. With a made-up server (hold_world.py); the screen that opens it
comes later, so a small module opens it here."""

from __future__ import annotations

from typing import Any, Final

import pytest
from playwright.sync_api import Locator, Page, expect

from culler.safety.checks import Reasons
from culler.server import jobs, routes_remove
from tests.browser.conftest import shell_only
from tests.browser.helpers import (
    a_library,
    only_failed_requests,
    round_trip,
    toast_of,
    until,
)
from tests.browser.hold_world import EXPIRED, HoldWorld, a_job, a_plan, blocked
from tests.browser.holding_helpers import (
    reasons_in,
)

pytestmark = pytest.mark.browser

Json = dict[str, Any]
WEDDING: Final = 2
HTML: Final = "<img src=x onerror=\"console.error('run')\"><b>Anna & Ben</b>"
TOAST: Final = "Moved 312 photos to the Holding area"

# What opens the dialog until the Holding area does: a button, the plan, then the dialog.
TRY_MOVE: Final = """
import { get, post } from "./api.js";
import { el } from "./dom.js";
import { openMoveDialog } from "./screens/move_dialog.js";

window.moveDone = [];

export function install(libraryId) {
  const onclick = () => tryMove(libraryId);
  const opener = el("button", { class: "btn", type: "button", id: "try-move", onclick }, "Try");
  document.querySelector("main").append(opener);
}

async function tryMove(libraryId) {
  const { libraries } = await get("/api/libraries");
  const library = libraries.find((row) => row.id === libraryId);
  const plan = await post(`/api/libraries/${libraryId}/plan`, { photo_ids: null });
  openMoveDialog({ library, plan, onDone: (job) => window.moveDone.push(job) });
}
"""


def _three_blocked() -> list[Json]:
    """Sketch N's: two photos last in their pile, one changed."""
    return [
        blocked(2044, "DSCF2044.JPG", Reasons.LAST_IN_STACK),
        blocked(42, "IMG_0042.JPG", Reasons.CHANGED),
        blocked(2101, "DSCF2101.JPG", Reasons.LAST_IN_STACK),
    ]


def _world(page: Page, plan: Json, name: str = "Wedding copy") -> HoldWorld:
    world = HoldWorld(page, (a_library(WEDDING, name, set_aside=plan["photo_count"]), []))
    world.planned[WEDDING] = plan
    page.route(
        "**/app/js/try_move.js",
        lambda route: route.fulfill(body=TRY_MOVE, content_type="text/javascript"),
    )
    shell_only(page)
    page.goto("/")
    expect(page.locator("main h1")).to_have_count(1)
    page.evaluate(f"async () => (await import('/app/js/try_move.js')).install({WEDDING})")
    return world


def _open(page: Page) -> Locator:
    """Opens the dialog for the plan the world makes next."""
    page.locator("#try-move").click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_be_visible()
    return dialog


def _field(dialog: Locator) -> Locator:
    return dialog.locator("input")


def _move(dialog: Locator) -> Locator:
    return dialog.locator(".dialog-actions .btn-set-aside")


def _buttons(dialog: Locator) -> list[str]:
    return dialog.locator(".dialog-actions button").all_inner_texts()


def _done(page: Page) -> list[Json | None]:
    done: list[Json | None] = page.evaluate("() => window.moveDone")
    return done


def _plan_path(world: HoldWorld) -> str:
    return f"/api/libraries/{WEDDING}/plan"


def _confirm_path(world: HoldWorld) -> str:
    plan_id = list(world.plans)[-1]
    return f"/api/plans/{plan_id}/confirm"


def _sent_paths(world: HoldWorld) -> list[str]:
    return [path for path, _ in world.sent]


# --- Safety: SAFETY.md step 2 ---------------------------------------------------------------


def test_nothing_moves_without_the_number(page: Page) -> None:
    world = _world(page, a_plan(312))
    dialog = _open(page)
    for text in ["", "31", "3120", "abc", "31 2.0", "312.0", "-312"]:
        _field(dialog).fill(text)
        expect(_move(dialog)).to_have_attribute("aria-disabled", "true")
        _move(dialog).click(force=True)  # Playwright waits for an aria-disabled one otherwise
        _field(dialog).press("Enter")
        page.wait_for_timeout(600)  # the next click is not part of a double click
    round_trip(page)
    assert world.posted("confirm") == []
    assert _sent_paths(world) == [_plan_path(world)]
    expect(dialog).to_be_visible()


def test_the_number_confirms_once(page: Page) -> None:
    """One confirm, with the count as a number, for a double click and for a held Enter (U10,
    Review Focus 5)."""
    world = _world(page, a_plan(312))
    world.hold_jobs = True
    dialog = _open(page)
    _field(dialog).fill("312")
    expect(_move(dialog)).not_to_have_attribute("aria-disabled", "true")
    _move(dialog).dblclick()
    until(page, lambda: len(world.posted("confirm")) == 1)
    page.wait_for_timeout(300)
    round_trip(page)
    assert world.sent[-1] == (_confirm_path(world), {"typed_count": 312})
    assert type(world.sent[-1][1]["typed_count"]) is int
    world.finish()
    expect(dialog).to_have_count(0)

    dialog = _open(page)
    _field(dialog).fill("3,12")
    _field(dialog).focus()
    for _ in range(5):
        page.keyboard.down("Enter")  # held: the downs after the first are repeats
    page.keyboard.up("Enter")
    until(page, lambda: len(world.posted("confirm")) == 2)
    page.wait_for_timeout(300)
    round_trip(page)
    assert world.posted("confirm") == [{"typed_count": 312}, {"typed_count": 312}]
    assert world.sent[-1][0] == _confirm_path(world)
    world.finish()
    expect(dialog).to_have_count(0)


def test_thousands_typed_with_a_comma_or_a_space(page: Page) -> None:
    """H6 and question 7: "13,000" and "13 000" confirm 13,000 photos, with the count as a
    number."""
    world = _world(page, a_plan(13_000, files_each=1))
    for typed in ("13,000", "13 000"):
        dialog = _open(page)
        _field(dialog).fill(typed)
        expect(_move(dialog)).not_to_have_attribute("aria-disabled", "true")
        _move(dialog).click()
        expect(dialog).to_have_count(0)
    assert world.posted("confirm") == [{"typed_count": 13000}, {"typed_count": 13000}]
    assert all(type(body["typed_count"]) is int for body in world.posted("confirm"))


def test_a_repeated_enter_alone_sends_nothing(page: Page) -> None:
    """U10: an Enter that is a repeat (a key held from before) sends nothing, even with the
    number typed."""
    world = _world(page, a_plan(312))
    dialog = _open(page)
    _field(dialog).fill("312")
    expect(_move(dialog)).not_to_have_attribute("aria-disabled", "true")
    _field(dialog).dispatch_event(
        "keydown", {"key": "Enter", "repeat": True, "bubbles": True, "cancelable": True}
    )
    page.wait_for_timeout(300)
    round_trip(page)
    assert world.posted("confirm") == []
    expect(dialog).to_be_visible()


def test_cancel_and_escape_send_nothing(page: Page) -> None:
    world = _world(page, a_plan(312))
    dialog = _open(page)
    _field(dialog).fill("312")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    dialog = _open(page)
    _field(dialog).fill("312")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    round_trip(page)
    assert world.posted("confirm") == []
    assert _sent_paths(world) == [_plan_path(world)] * 2
    assert _done(page) == []


def test_nothing_to_move(page: Page) -> None:
    world = _world(page, a_plan(0, blocked=_three_blocked()))
    dialog = _open(page)
    expect(dialog.locator("h2")).to_have_text("Culler can't move these photos")
    expect(_field(dialog)).to_have_count(0)
    assert _buttons(dialog) == ["Close"]
    expect(dialog.locator(".reason")).to_have_count(2)
    dialog.get_by_role("button", name="Close").click()
    expect(dialog).to_have_count(0)
    round_trip(page)
    assert world.posted("confirm") == []


def test_nothing_to_move_and_nothing_blocked(page: Page) -> None:
    """The set-aside photos went meanwhile: the server's words for an empty plan."""
    world = _world(page, a_plan(0))
    dialog = _open(page)
    expect(dialog.locator("h2")).to_have_text("Culler can't move these photos")
    expect(dialog.locator(".dialog-body")).to_have_text(routes_remove.NOTHING_TO_MOVE)
    assert _buttons(dialog) == ["Close"]
    assert world.posted("confirm") == []


def test_the_dialog_waits_for_the_move(page: Page) -> None:
    world = _world(page, a_plan(312))
    world.hold_jobs = True
    dialog = _open(page)
    _field(dialog).fill("312")
    _move(dialog).click()
    until(page, lambda: world.job is not None)
    for button in dialog.locator(".dialog-actions button").all():
        expect(button).to_have_attribute("aria-disabled", "true")
    assert dialog.locator(".dialog-body").evaluate("(body) => body.inert") is True
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    dialog.get_by_role("button", name="Cancel").click(force=True)
    expect(dialog).to_be_visible()
    world.finish()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(TOAST)
    done = _done(page)
    assert len(done) == 1 and done[0] is not None and done[0]["state"] == "done"
    assert world.posted("confirm") == [{"typed_count": 312}]


def test_a_move_that_failed_keeps_the_dialog(page: Page) -> None:
    """Review Focus 1: a plan left open past 15 minutes. Nothing moves; the words stand in bold
    right above the buttons, and what was typed stays."""
    world = _world(page, a_plan(312))
    dialog = _open(page)
    world.expired.add(list(world.plans)[-1])
    _field(dialog).fill("312")
    _move(dialog).click()
    message = dialog.locator(".dialog-message")
    expect(message).to_have_text(EXPIRED)
    expect(dialog).to_be_visible()
    expect(_field(dialog)).to_have_value("312")
    assert int(message.evaluate("(m) => getComputedStyle(m).fontWeight")) >= 700
    words = message.bounding_box()
    actions = dialog.locator(".dialog-actions").bounding_box()
    assert words is not None and actions is not None
    assert words["y"] + words["height"] <= actions["y"]
    assert actions["y"] - (words["y"] + words["height"]) < 40  # right above them
    expect(toast_of(page)).to_have_count(0)
    assert world.batches[WEDDING] == []  # nothing moved
    expect(_move(dialog)).not_to_have_attribute("aria-disabled", "true")


def test_a_plan_that_is_gone(page: Page, problems: list[str]) -> None:
    """Review Focus 1: an update in another tab dropped the plan. Nothing moves."""
    world = _world(page, a_plan(312))
    dialog = _open(page)
    world.plans.clear()
    _field(dialog).fill("312")
    _move(dialog).click()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(routes_remove.PLAN_GONE)
    assert _done(page) == [None]  # the screen loads again what it shows
    assert world.batches[WEDDING] == []
    only_failed_requests(problems)  # the 404


def test_a_refusal_closes_the_dialog(page: Page, problems: list[str]) -> None:
    """Another tab started a job meanwhile: the server's words, and the dialog closes."""
    world = _world(page, a_plan(312))
    dialog = _open(page)
    world.job = a_job(7, "update", WEDDING)
    _field(dialog).fill("312")
    _move(dialog).click()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(jobs.BUSY)
    only_failed_requests(problems)  # the 409


def test_a_move_another_job_replaced(page: Page) -> None:
    """The move ended unseen and another job runs now: the dialog closes without a toast, and
    the screen loads again what it shows."""
    world = _world(page, a_plan(312))
    world.hold_jobs = True
    dialog = _open(page)
    _field(dialog).fill("312")
    _move(dialog).click()
    until(page, lambda: world.job is not None)
    world.job = a_job(world.job["id"] + 1 if world.job else 2, "update", WEDDING)
    expect(dialog).to_have_count(0)
    until(page, lambda: len(_done(page)) == 1)
    done = _done(page)[0]
    assert done is not None and done["state"] == "lost"
    expect(toast_of(page)).to_have_count(0)


def test_no_answer_keeps_the_dialog(page: Page, problems: list[str]) -> None:
    world = _world(page, a_plan(312))
    page.route("**/api/plans/*/confirm", lambda route: route.abort())
    dialog = _open(page)
    _field(dialog).fill("312")
    _move(dialog).click()
    expect(dialog.locator(".dialog-message")).to_have_text("Culler didn't answer. Try again.")
    expect(dialog).to_be_visible()
    expect(_field(dialog)).to_have_value("312")
    assert _done(page) == [None]  # the screen asks again for the job and the lists
    assert world.batches[WEDDING] == []
    only_failed_requests(problems)


# --- How it looks: sketches N and P ---------------------------------------------------------


def _size(page: Page, total_bytes: int) -> str:
    size: str = page.evaluate("async (n) => (await import('/app/js/text.js')).size(n)", total_bytes)
    return size


def test_the_move_dialog_words(page: Page) -> None:
    """Sketch N, with three photos Culler won't move."""
    _world(page, a_plan(312, total_bytes=4_100_000_000, blocked=_three_blocked()))
    dialog = _open(page)
    size = _size(page, 4_100_000_000)
    assert size == "4.1 GB"
    expect(dialog.locator("h2")).to_have_text("Move 312 photos to the Holding area?")
    expect(dialog.locator(".move-what")).to_have_text(
        f"312 photos, 624 files, {size}, from Wedding copy. They go to a folder named "
        ".culler-holding inside it. You can put them back at any time. Nothing is deleted "
        "until you say so."
    )
    expect(dialog.locator(".move-blocked")).to_have_text("Culler won't move 3 photos:")
    assert reasons_in(dialog) == [
        (f"{Reasons.LAST_IN_STACK} (2)", "DSCF2044.JPG, DSCF2101.JPG"),
        (f"{Reasons.CHANGED} (1)", "IMG_0042.JPG"),
    ]
    expect(dialog.get_by_label("Type 312 to move them")).to_have_count(1)
    expect(_field(dialog)).to_have_value("")
    assert _buttons(dialog) == ["Cancel", "Move 312 photos"]
    expect(_move(dialog)).to_have_class("btn btn-set-aside off")
    names = dialog.locator(".reason-names").first
    assert names.evaluate("(n) => getComputedStyle(n).color") != names.evaluate(
        "(n) => getComputedStyle(n.previousElementSibling).color"
    )  # the names are muted under their reason
    _field(dialog).fill("312")


def test_one_photo_and_nothing_blocked(page: Page) -> None:
    _world(page, a_plan(1, files_each=1, total_bytes=24_000_000))
    dialog = _open(page)
    expect(dialog.locator("h2")).to_have_text("Move 1 photo to the Holding area?")
    expect(dialog.locator(".move-what")).to_contain_text("1 photo, 1 file, 24 MB, from Wedding")
    expect(dialog.locator(".move-blocked")).to_have_count(0)
    expect(dialog.locator(".reasons")).to_have_count(0)
    expect(dialog.get_by_label("Type 1 to move it")).to_have_count(1)
    assert _buttons(dialog) == ["Cancel", "Move 1 photo"]


def test_reasons_are_grouped_and_capped(page: Page) -> None:
    """Review Focus 3: 13,000 photos and 400 that won't move: at most 5 names a reason, the
    body scrolls, and Tab reaches the field."""
    stuck = [
        *[blocked(n, f"A{n:05d}.JPG", Reasons.LAST_IN_STACK) for n in range(20_001, 20_201)],
        *[blocked(n, f"B{n:05d}.JPG", Reasons.CHANGED) for n in range(30_001, 30_151)],
        *[blocked(n, None, Reasons.MISSING) for n in range(40_001, 40_051)],
    ]
    world = _world(page, a_plan(13_000, files_each=1, blocked=stuck))
    world.hold_jobs = True
    page.set_viewport_size({"width": 1024, "height": 480})
    dialog = _open(page)
    expect(dialog.locator(".move-blocked")).to_have_text("Culler won't move 400 photos:")
    first = ", ".join(f"A{n:05d}.JPG" for n in range(20_001, 20_006))
    second = ", ".join(f"B{n:05d}.JPG" for n in range(30_001, 30_006))
    unknown = ", ".join(["A photo Culler no longer knows"] * 5)
    assert reasons_in(dialog) == [
        (f"{Reasons.LAST_IN_STACK} (200)", f"{first} and 195 more"),
        (f"{Reasons.CHANGED} (150)", f"{second} and 145 more"),
        (f"{Reasons.MISSING} (50)", f"{unknown} and 45 more"),
    ]
    body = dialog.locator(".dialog-body")
    assert body.evaluate("(b) => b.scrollHeight > b.clientHeight")
    box = dialog.bounding_box()
    assert box is not None and box["y"] >= 0 and box["y"] + box["height"] <= 480
    # Question 7: the number to type has no separators; one typed with them still counts.
    expect(dialog.get_by_label("Type 13000 to move them")).to_have_count(1)
    for _ in range(6):
        if _field(dialog).evaluate("(f) => f === document.activeElement"):
            break
        page.keyboard.press("Tab")
    expect(_field(dialog)).to_be_focused()
    page.keyboard.type("13,000")
    page.keyboard.press("Enter")
    until(page, lambda: world.posted("confirm") == [{"typed_count": 13_000}])


def test_names_and_reasons_with_html_in_them(page: Page) -> None:
    """Review Focus 4: a library, a file name or a reason with HTML in it is text."""
    stuck = [blocked(7, HTML, HTML), blocked(8, f"{HTML}.JPG", Reasons.CHANGED)]
    world = _world(page, a_plan(3, blocked=stuck), name=HTML)
    world.skip = {1: HTML}
    dialog = _open(page)
    expect(dialog.locator(".move-what")).to_contain_text(f"from {HTML}.")
    assert reasons_in(dialog) == [
        (f"{HTML} (1)", HTML),
        (f"{Reasons.CHANGED} (1)", f"{HTML}.JPG"),
    ]
    assert dialog.locator("img, b").count() == 0
    _field(dialog).fill("3")
    _move(dialog).click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Moved 2 photos")
    assert reasons_in(after) == [(f"{HTML} (1)", "DSCF0001.JPG")]
    assert after.locator("img, b").count() == 0


def test_skipped_photos_after_a_move(page: Page) -> None:
    """Sketch P: three photos stayed where they were. The toast says what moved."""
    world = _world(page, a_plan(312))
    world.skip = {1: Reasons.CHANGED, 2: Reasons.MISSING, 3: Reasons.CHANGED}
    dialog = _open(page)
    _field(dialog).fill("312")
    _move(dialog).click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Moved 309 photos")
    expect(after.locator(".dialog-body > .stack > p").first).to_have_text(
        "3 photos stayed where they were:"
    )
    assert reasons_in(after) == [
        (f"{Reasons.CHANGED} (2)", "DSCF0001.JPG, DSCF0003.JPG"),
        (f"{Reasons.MISSING} (1)", "DSCF0002.JPG"),
    ]
    assert _buttons(after) == ["Close"]
    expect(toast_of(page)).to_have_text("Moved 309 photos to the Holding area")
    after.get_by_role("button", name="Close").click()
    expect(page.locator("dialog")).to_have_count(0)
    assert len(world.batches[WEDDING][0]["photos"]) == 309


def test_nothing_moved_at_all(page: Page) -> None:
    """H8: with no photo moved, no toast; only sketch P."""
    world = _world(page, a_plan(2))
    world.skip = {1: Reasons.CHANGED, 2: Reasons.CHANGED}
    dialog = _open(page)
    _field(dialog).fill("2")
    _move(dialog).click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Culler didn't move any photos")
    expect(after).to_contain_text("2 photos stayed where they were:")
    page.wait_for_timeout(300)
    expect(toast_of(page)).to_have_count(0)


def test_a_failure_without_words(page: Page) -> None:
    """A move that failed and said nothing still says something."""
    world = _world(page, a_plan(312))
    world.ending = {"state": "failed", "error": None}
    dialog = _open(page)
    _field(dialog).fill("312")
    _move(dialog).click()
    expect(dialog.locator(".dialog-message")).to_have_text("Culler couldn't move them.")
    expect(dialog).to_be_visible()


def test_a_new_plan_has_a_new_id(page: Page) -> None:
    """After the plans are gone, the next one is not one of theirs."""
    world = _world(page, a_plan(312))
    dialog = _open(page)
    first = list(world.plans)
    world.plans.clear()
    dialog.get_by_role("button", name="Cancel").click()
    _open(page)
    assert list(world.plans) != first
