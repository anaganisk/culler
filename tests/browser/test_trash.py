"""The Send to Trash dialog (H7 to H9, H11, H12, sketches O and P): SAFETY step 3, which only
the word "empty" confirms, to the Trash unless "Delete them permanently instead" is ticked.
With a made-up server (hold_world.py), on the Holding area screen. A real library, whose Trash
is a fake, is in test_trash_real.py."""

from __future__ import annotations

import re
from typing import Any, Final

import pytest
from playwright.sync_api import Locator, Page, Route, expect

from culler.safety.checks import Reasons
from culler.server import jobs, routes_remove
from tests.browser.helpers import (
    focus_by_keyboard,
    only_failed_requests,
    requests_from_now,
    round_trip,
    toast_of,
    until,
)
from tests.browser.hold_world import EXPIRED, HoldWorld, a_batch, a_job, a_plan, blocked
from tests.browser.holding_helpers import (
    NEWEST,
    WEDDING,
    batch_pages,
    batch_rows,
    grid_title,
    held_photos,
    open_holding,
    pictures_shown,
    put_back_button,
    reasons_in,
    set_aside_card,
    wedding_copy,
)
from tests.browser.shots import shoot
from tests.browser.test_holding import BUSY, HTML, TAKEN, TITLES

pytestmark = pytest.mark.browser

Json = dict[str, Any]
SENT: Final = "Sent 312 photos to the Trash"
DELETED: Final = "Deleted 312 photos permanently"
PERMANENTLY: Final = "Delete them permanently instead"
TRASH_WHAT: Final = (
    "312 photos, 4.1 GB, moved on {title}. They go to your computer's Trash (the Recycle Bin "
    "on Windows), where you can still get them back until you empty it."
)
GONE_WHAT: Final = (
    "312 photos, 4.1 GB, moved on {title}. They won't go to the Trash. This can't be undone."
)


def _send_to_trash(page: Page, n: int = 0) -> Locator:
    return batch_rows(page).nth(n).get_by_role("button", name="Send to Trash")


def _open_dialog(page: Page, n: int = 0) -> Locator:
    """Opens the dialog of the `n`th batch row."""
    _send_to_trash(page, n).click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_be_visible()
    return dialog


def _field(dialog: Locator) -> Locator:
    return dialog.locator("input[type=text]")


def _box(dialog: Locator) -> Locator:
    return dialog.get_by_label(PERMANENTLY)


def _confirm(dialog: Locator) -> Locator:
    return dialog.locator(".dialog-actions .btn-set-aside")


def _buttons(dialog: Locator) -> list[str]:
    return dialog.locator(".dialog-actions button").all_inner_texts()


def _newest(world: HoldWorld) -> Json:
    """Batch 12 as GET /holding has it: what the dialog of the first row sends."""
    return world.batch_row(world.batches[WEDDING][2])


def _body(row: Json, permanent: bool) -> Json:
    return {
        "typed": "empty",
        "photo_count": row["photo_count"],
        "contents": row["contents"],
        "permanent": permanent,
    }


# --- Safety: SAFETY.md step 3 ---------------------------------------------------------------


def test_nothing_is_emptied_without_the_word(page: Page) -> None:
    world = open_holding(page)
    dialog = _open_dialog(page)
    for text in ["", "empt", "empty!", "yes", "emptyy", "e mpty"]:
        _field(dialog).fill(text)
        expect(_confirm(dialog)).to_have_attribute("aria-disabled", "true")
        _confirm(dialog).click(force=True)  # Playwright waits for an aria-disabled one otherwise
        _field(dialog).press("Enter")
        page.wait_for_timeout(600)  # the next click is not part of a double click
    round_trip(page)
    assert world.posted("empty") == []
    assert world.sent == []
    expect(dialog).to_be_visible()
    assert len(world.batches[WEDDING][2]["photos"]) == 312


def test_the_trash_by_default(page: Page) -> None:
    """The word, in any case and with spaces around it: exactly one request, to the Trash,
    with the batch as the row drew it."""
    world = open_holding(page)
    row = _newest(world)
    dialog = _open_dialog(page)
    expect(_box(dialog)).not_to_be_checked()
    _field(dialog).fill(" Empty ")
    expect(_confirm(dialog)).not_to_have_attribute("aria-disabled", "true")
    _confirm(dialog).click()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(SENT)
    assert world.sent == [("/api/batches/12/empty", _body(row, permanent=False))]
    assert type(world.sent[0][1]["photo_count"]) is int
    assert world.sent[0][1]["permanent"] is False


def test_permanent_only_when_ticked(page: Page) -> None:
    """Ticked, the title, the words, the label and the button say so, and only then is the
    request permanent. Unticked again, all is back; a new dialog starts unticked."""
    world = open_holding(page)
    newest = _newest(world)
    dialog = _open_dialog(page)
    title = dialog.locator("h2")
    _box(dialog).check()
    expect(title).to_have_text("Delete 312 photos permanently?")
    expect(dialog.locator(".trash-what")).to_have_text(GONE_WHAT.format(title=TITLES[0]))
    expect(dialog.get_by_label('Type "empty" to delete them permanently')).to_have_count(1)
    assert _buttons(dialog) == ["Cancel", "Delete permanently"]
    _box(dialog).uncheck()
    expect(title).to_have_text("Send 312 photos to the Trash?")
    expect(dialog.locator(".trash-what")).to_have_text(TRASH_WHAT.format(title=TITLES[0]))
    expect(dialog.get_by_label('Type "empty" to send them to the Trash')).to_have_count(1)
    assert _buttons(dialog) == ["Cancel", "Send to Trash"]
    _box(dialog).check()
    dialog.get_by_role("button", name="Cancel").click()
    dialog = _open_dialog(page)
    expect(_box(dialog)).not_to_be_checked()
    expect(dialog.locator("h2")).to_have_text("Send 312 photos to the Trash?")
    _box(dialog).check()
    _box(dialog).uncheck()
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    expect(toast_of(page)).to_have_text(SENT)
    assert world.posted("empty") == [_body(newest, permanent=False)]

    # The next batch is shown first now; ticked, its request is permanent.
    expect(grid_title(page)).to_have_text(f"Batch of {TITLES[1]}")
    older = world.batch_row(world.batches[WEDDING][1])
    dialog = _open_dialog(page)
    expect(_box(dialog)).not_to_be_checked()
    _box(dialog).check()
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text("Deleted 12 photos permanently")
    assert world.posted("empty")[-1] == _body(older, permanent=True)
    assert len(world.posted("empty")) == 2


def test_cancel_and_escape_send_nothing(page: Page) -> None:
    world = open_holding(page)
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    dialog.get_by_role("button", name="Cancel").click()
    expect(dialog).to_have_count(0)
    dialog = _open_dialog(page)
    _box(dialog).check()
    _field(dialog).fill("empty")
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    round_trip(page)
    assert world.sent == []
    assert len(world.batches[WEDDING][2]["photos"]) == 312
    expect(_send_to_trash(page)).to_be_focused()  # the focus goes back where it was


def test_one_press_one_empty(page: Page) -> None:
    """One request for a double click and for a held Enter (U10, Review Focus 5)."""
    world = open_holding(page)
    world.hold_jobs = True
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    _confirm(dialog).dblclick()
    until(page, lambda: len(world.posted("empty")) == 1)
    page.wait_for_timeout(300)
    round_trip(page)
    assert len(world.posted("empty")) == 1
    world.finish()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(SENT)

    expect(batch_rows(page)).to_have_count(2)
    dialog = _open_dialog(page)
    _field(dialog).fill("EMPTY")
    _field(dialog).focus()
    for _ in range(5):
        page.keyboard.down("Enter")  # held: the downs after the first are repeats
    page.keyboard.up("Enter")
    until(page, lambda: len(world.posted("empty")) == 2)
    page.wait_for_timeout(300)
    round_trip(page)
    assert [path for path, _ in world.sent] == [
        "/api/batches/12/empty",
        "/api/batches/11/empty",
    ]
    world.finish()
    expect(dialog).to_have_count(0)


def test_the_dialog_waits_for_the_job(page: Page) -> None:
    """Locked until the job is done (H7, U10): no button, no field, no Escape."""
    world = open_holding(page)
    world.hold_jobs = True
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    _confirm(dialog).click()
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
    expect(toast_of(page)).to_have_text(SENT)
    assert len(world.posted("empty")) == 1


def test_a_batch_that_changed(page: Page, problems: list[str]) -> None:
    """Review Focus 2: the batch changed after it was drawn (a photo put back in another tab).
    The request carries what was drawn, the server refuses it, the dialog closes with its
    words, the screen loads again from the start, and nothing is emptied."""
    world = open_holding(page)
    drawn = _newest(world)
    page.get_by_role("button", name="Next page").click()
    expect(page.locator("main .page-count")).to_have_text("Photos 121\N{EN DASH}240 of 312")
    asked = requests_from_now(page)
    dialog = _open_dialog(page)
    world.batches[WEDDING][2]["photos"].pop(0)  # put back elsewhere
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(routes_remove.BATCH_CHANGED)
    assert world.posted("empty") == [_body(drawn, permanent=False)]
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    expect(page.locator("main .page-count")).to_have_text("Photos 1\N{EN DASH}120 of 311")
    assert batch_pages(asked())[-1] == {"batch": "12", "limit": "120"}
    assert len(world.batches[WEDDING][2]["photos"]) == 311
    assert world.job is None  # nothing started
    only_failed_requests(problems)  # the 409


def test_an_empty_that_failed_keeps_the_dialog(page: Page) -> None:
    """H7: a job that failed leaves the dialog open with its words, in bold right above the
    buttons, and what was typed and ticked stays; without words, Culler's own."""
    world = open_holding(page)
    world.ending = {"state": "failed", "error": HTML}
    dialog = _open_dialog(page)
    _box(dialog).check()
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    message = dialog.locator(".dialog-message")
    expect(message).to_have_text(HTML)
    assert dialog.locator("img, b").count() == 0
    expect(dialog).to_be_visible()
    expect(_field(dialog)).to_have_value("empty")
    expect(_box(dialog)).to_be_checked()
    assert int(message.evaluate("(m) => getComputedStyle(m).fontWeight")) >= 700
    words = message.bounding_box()
    actions = dialog.locator(".dialog-actions").bounding_box()
    assert words is not None and actions is not None
    assert 0 <= actions["y"] - (words["y"] + words["height"]) < 40  # right above them
    expect(toast_of(page)).to_have_count(0)
    expect(_confirm(dialog)).not_to_have_attribute("aria-disabled", "true")
    world.ending = {"state": "failed", "error": None}
    _field(dialog).press("Enter")
    expect(message).to_have_text("Culler couldn't empty them.")
    assert world.posted("empty") == [_body(_newest(world), permanent=True)] * 2


def test_a_batch_that_changed_while_the_job_ran(page: Page) -> None:
    """The batch changed after the server's first look, while the job ran: the job fails with
    batch_changed's words. The dialog closes, the words are a toast and the screen loads again,
    as for the refusal, rather than the dialog staying open on a batch that is no more."""
    world = open_holding(page)
    world.ending = {"state": "failed", "error": routes_remove.BATCH_CHANGED}
    asked = requests_from_now(page)
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(routes_remove.BATCH_CHANGED)
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    assert len(world.posted("empty")) == 1


def test_a_refusal_closes_the_dialog(page: Page, problems: list[str]) -> None:
    """Another tab started a job meanwhile: the server's words, and the dialog closes."""
    world = open_holding(page)
    dialog = _open_dialog(page)
    world.job = a_job(7, "update", WEDDING)
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    expect(dialog).to_have_count(0)
    expect(toast_of(page)).to_have_text(jobs.BUSY)
    assert len(world.batches[WEDDING][2]["photos"]) == 312
    only_failed_requests(problems)  # the 409


def test_no_answer_keeps_the_dialog(page: Page, problems: list[str]) -> None:
    world = open_holding(page)
    page.route(re.compile(r"/api/batches/\d+/empty$"), lambda route: route.abort())
    asked = requests_from_now(page)
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    expect(dialog.locator(".dialog-message")).to_have_text("Culler didn't answer. Try again.")
    expect(dialog).to_be_visible()
    expect(_field(dialog)).to_have_value("empty")
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    assert len(world.batches[WEDDING][2]["photos"]) == 312
    only_failed_requests(problems)


def test_an_empty_another_job_replaced(page: Page) -> None:
    """The empty ended unseen and another job runs now: the dialog closes without a toast, and
    the screen loads again what it shows."""
    world = open_holding(page)
    world.hold_jobs = True
    asked = requests_from_now(page)
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    until(page, lambda: world.job is not None)
    assert world.job is not None
    world.job = a_job(world.job["id"] + 1, "update", WEDDING)
    expect(dialog).to_have_count(0)
    until(page, lambda: f"/api/libraries/{WEDDING}/holding" in asked())
    page.wait_for_timeout(300)
    expect(toast_of(page)).to_have_count(0)


def test_send_to_trash_while_busy(page: Page) -> None:
    """H12: while any job runs, Send to Trash is off, says why, and opens nothing."""
    world = open_holding(page)
    world.job = a_job(5, "update", WEDDING)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")  # the job, asked
    expect(set_aside_card(page)).to_contain_text(BUSY)
    for n in range(3):
        button = _send_to_trash(page, n)
        expect(button).to_have_attribute("aria-disabled", "true")
        expect(button).to_have_class(re.compile(r"\boff\b"))
        button.click(force=True)
    page.wait_for_timeout(300)
    expect(page.locator("dialog[open]")).to_have_count(0)
    world.job = {**world.job, "state": "done"}
    expect(_send_to_trash(page)).not_to_have_attribute("aria-disabled", "true")


def test_send_to_trash_while_a_plan_is_made(page: Page) -> None:
    """U10: while Move's plan is being made, Send to Trash opens nothing; the Move dialog then
    opens alone."""
    world = open_holding(page, wedding_copy(set_aside=312, set_aside_bytes=4_100_000_000))
    world.planned[WEDDING] = a_plan(312, first=2001)
    held: list[Route] = []
    page.route(re.compile(r"/api/libraries/\d+/plan$"), held.append)
    set_aside_card(page).get_by_role("button", name="Move them to the Holding area").click()
    until(page, lambda: len(held) == 1)
    _send_to_trash(page).click(force=True)
    page.wait_for_timeout(300)
    expect(page.locator("dialog[open]")).to_have_count(0)
    held[0].fallback()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Move 312 photos to the Holding area?")
    round_trip(page)
    assert world.posted("empty") == []


def test_a_repeated_enter_alone_sends_nothing(page: Page) -> None:
    """U10: an Enter that is a repeat (a key held from before) sends nothing, even with the
    word typed."""
    world = open_holding(page)
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    expect(_confirm(dialog)).not_to_have_attribute("aria-disabled", "true")
    _field(dialog).dispatch_event(
        "keydown", {"key": "Enter", "repeat": True, "bubbles": True, "cancelable": True}
    )
    page.wait_for_timeout(300)
    round_trip(page)
    assert world.posted("empty") == []
    expect(dialog).to_be_visible()


# --- How it looks: sketches O and P ---------------------------------------------------------


def test_the_trash_dialog_words(page: Page) -> None:
    """Sketch O, unticked and ticked; Send to Trash beside Put them back on each row."""
    open_holding(page)
    row = batch_rows(page).nth(0)
    assert row.locator(".batch-actions button").all_inner_texts() == [
        "Put them back",
        "Send to Trash",
    ]
    expect(_send_to_trash(page)).to_have_attribute("aria-describedby", "batch-12")
    expect(_send_to_trash(page)).to_have_class("btn btn-small btn-set-aside")
    dialog = _open_dialog(page)
    expect(dialog.locator("h2")).to_have_text("Send 312 photos to the Trash?")
    expect(dialog.locator(".trash-what")).to_have_text(TRASH_WHAT.format(title=TITLES[0]))
    expect(_box(dialog)).to_have_attribute("type", "checkbox")
    expect(_box(dialog)).not_to_be_checked()
    expect(dialog.get_by_label('Type "empty" to send them to the Trash')).to_have_count(1)
    expect(_field(dialog)).to_have_value("")
    assert _buttons(dialog) == ["Cancel", "Send to Trash"]
    expect(_confirm(dialog)).to_have_class("btn btn-set-aside off")
    texts = dialog.locator(".dialog-body").inner_text()
    assert texts.index(PERMANENTLY) < texts.index('Type "empty"')  # the order of sketch O
    _field(dialog).fill("empty")
    focus_by_keyboard(page, _confirm(dialog))
    _box(dialog).check()
    expect(dialog.locator(".trash-what")).to_have_text(GONE_WHAT.format(title=TITLES[0]))
    focus_by_keyboard(page, _box(dialog))


def test_one_photo_words(page: Page) -> None:
    """A batch of one photo, from another year."""
    open_holding(page)
    dialog = _open_dialog(page, 2)
    expect(dialog.locator("h2")).to_have_text("Send 1 photo to the Trash?")
    expect(dialog.locator(".trash-what")).to_have_text(
        f"1 photo, 26 MB, moved on {TITLES[2]}. It goes to your computer's Trash (the Recycle "
        "Bin on Windows), where you can still get it back until you empty it."
    )
    expect(dialog.get_by_label('Type "empty" to send it to the Trash')).to_have_count(1)
    expect(dialog.get_by_label("Delete it permanently instead")).to_have_count(1)
    dialog.get_by_label("Delete it permanently instead").check()
    expect(dialog.locator("h2")).to_have_text("Delete 1 photo permanently?")
    expect(dialog.locator(".trash-what")).to_have_text(
        f"1 photo, 26 MB, moved on {TITLES[2]}. It won't go to the Trash. This can't be undone."
    )
    expect(dialog.get_by_label('Type "empty" to delete it permanently')).to_have_count(1)


def test_photos_left_in_the_holding_area(page: Page) -> None:
    """H8 and H9: sketch P lists the photos still in the Holding area, grouped by why, with
    the toast for those sent; the list and the grid load again from the start."""
    world = open_holding(page)
    world.stay = {3: TAKEN, 5: HTML, 7: TAKEN}
    page.get_by_role("button", name="Next page").click()
    expect(page.locator("main .page-count")).to_have_text("Photos 121\N{EN DASH}240 of 312")
    asked = requests_from_now(page)
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Sent 309 photos to the Trash")
    expect(after.locator(".dialog-body > .stack > p").first).to_have_text(
        "3 photos are still in the Holding area:"
    )
    assert reasons_in(after) == [
        (f"{TAKEN} (2)", "DSCF0003.JPG, DSCF0007.JPG"),
        (f"{HTML} (1)", "DSCF0005.JPG"),
    ]
    assert after.locator("img, b").count() == 0
    assert _buttons(after) == ["Close"]
    expect(toast_of(page)).to_have_text("Sent 309 photos to the Trash")
    after.get_by_role("button", name="Close").click()
    expect(page.locator("dialog")).to_have_count(0)
    expect(page.locator("main .page-count")).to_have_text("Photos 1\N{EN DASH}3 of 3")
    assert batch_pages(asked())[-1] == {"batch": "12", "limit": "120"}
    assert f"/api/libraries/{WEDDING}/holding" in asked()
    assert f"/api/libraries/{WEDDING}/notices" in asked()

    # Deleted permanently, the same words but the verb.
    dialog = _open_dialog(page)
    world.stay = {3: TAKEN}
    _box(dialog).check()
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Deleted 2 photos permanently")
    expect(after).to_contain_text("1 photo is still in the Holding area:")
    expect(toast_of(page)).to_have_text("Deleted 2 photos permanently")


def test_nothing_emptied_at_all(page: Page) -> None:
    """H8: with no photo emptied, no toast; only sketch P, which says so."""
    world = open_holding(
        page, wedding_copy([a_batch(12, NEWEST, held_photos(2, 1, size=1_000_000))])
    )
    world.stay = {1: TAKEN, 2: TAKEN}
    dialog = _open_dialog(page)
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Culler didn't send any photos to the Trash")
    expect(after).to_contain_text("2 photos are still in the Holding area:")
    after.get_by_role("button", name="Close").click()
    dialog = _open_dialog(page)
    _box(dialog).check()
    _field(dialog).fill("empty")
    _confirm(dialog).click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Culler didn't delete any photos")
    page.wait_for_timeout(300)
    expect(toast_of(page)).to_have_count(0)
    expect(put_back_button(page)).to_be_visible()


# --- Screenshots ---------------------------------------------------------------------------


def _three_blocked() -> list[Json]:
    """Sketch N's: two photos last in their pile, one changed."""
    return [
        blocked(2044, "DSCF2044.JPG", Reasons.LAST_IN_STACK),
        blocked(42, "IMG_0042.JPG", Reasons.CHANGED),
        blocked(2101, "DSCF2101.JPG", Reasons.LAST_IN_STACK),
    ]


def _move_dialog(page: Page, world: HoldWorld, plan: Json) -> Locator:
    """The Move dialog of `plan`, opened from the Holding area."""
    world.planned[WEDDING] = plan
    set_aside_card(page).get_by_role("button", name="Move them to the Holding area").click()
    dialog = page.locator("dialog[open]")
    expect(dialog).to_be_visible()
    return dialog


def _close(page: Page) -> None:
    page.locator("dialog[open]").get_by_role("button", name=re.compile("Cancel|Close")).click()
    expect(page.locator("dialog[open]")).to_have_count(0)


def test_screenshots_of_the_removal_dialogs(page: Page) -> None:
    """With CULLER_SHOTS set: sketches N, O and P, each with the keyboard focus on a control
    reached with Tab, opened from the Holding area."""
    world = open_holding(page, wedding_copy(set_aside=312, set_aside_bytes=4_100_000_000))
    plan = a_plan(312, first=2001, total_bytes=4_100_000_000, blocked=_three_blocked())

    dialog = _open_dialog(page)
    expect(dialog.locator("h2")).to_have_text("Send 312 photos to the Trash?")
    focus_by_keyboard(page, _box(dialog))
    pictures_shown(page)
    shoot(page, "trash-dialog")
    _box(dialog).check()
    _field(dialog).fill("empty")
    expect(dialog.locator("h2")).to_have_text("Delete 312 photos permanently?")
    focus_by_keyboard(page, _confirm(dialog))
    pictures_shown(page)
    shoot(page, "trash-dialog-permanent")
    _close(page)
    dialog = _move_dialog(page, world, plan)
    dialog.locator("input").fill("312")
    focus_by_keyboard(page, dialog.locator("input"))
    page.keyboard.press("End")  # Tab selects what is typed; the shot shows it as typed
    pictures_shown(page)
    shoot(page, "move-dialog")
    _close(page)

    stuck = [
        *[blocked(n, f"A{n:05d}.JPG", Reasons.LAST_IN_STACK) for n in range(20_001, 20_201)],
        *[blocked(n, f"B{n:05d}.JPG", Reasons.CHANGED) for n in range(30_001, 30_151)],
        *[blocked(n, None, Reasons.MISSING) for n in range(40_001, 40_051)],
        *[blocked(n, f"C{n:05d}.JPG", Reasons.NO_ACCESS) for n in range(50_001, 50_004)],
    ]
    dialog = _move_dialog(page, world, a_plan(12_600, files_each=1, blocked=stuck))
    focus_by_keyboard(page, dialog.locator("input"))
    pictures_shown(page)
    shoot(page, "move-dialog-blocked")
    _close(page)

    dialog = _move_dialog(page, world, a_plan(0, blocked=_three_blocked()))
    expect(dialog.locator("h2")).to_have_text("Culler can't move these photos")
    focus_by_keyboard(page, dialog.get_by_role("button", name="Close"))
    pictures_shown(page)
    shoot(page, "move-dialog-nothing")
    _close(page)

    dialog = _move_dialog(page, world, plan)
    world.expired.add(list(world.plans)[-1])
    dialog.locator("input").fill("312")
    dialog.locator(".dialog-actions .btn-set-aside").click()
    expect(dialog.locator(".dialog-message")).to_have_text(EXPIRED)
    focus_by_keyboard(page, dialog.locator(".dialog-actions .btn-set-aside"))
    pictures_shown(page)
    shoot(page, "move-failed")
    _close(page)

    world.skip = {2001: Reasons.CHANGED, 2002: Reasons.MISSING, 2003: Reasons.CHANGED}
    dialog = _move_dialog(page, world, a_plan(312, first=2001, total_bytes=4_100_000_000))
    dialog.locator("input").fill("312")
    dialog.locator(".dialog-actions .btn-set-aside").click()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Moved 309 photos")
    focus_by_keyboard(page, after.get_by_role("button", name="Close"))
    pictures_shown(page)
    shoot(page, "moved-some-skipped")
    _close(page)

    assert world.posted("empty") == []
