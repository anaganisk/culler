"""The Holding area with a real Culler and a copy of the synthetic library in a temp folder:
set-aside photos moved there from the screen, and the made-up server (hold_world.py) checked
against the real one. Nothing is ever emptied: every tab here refuses Empty (H14)."""

from __future__ import annotations

import math
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, Route, expect

from culler.safety.checks import HOLDING_DIR
from culler.safety.holding import NOT_IN_BATCH
from culler.server.jobs import JobControl, JobKind
from tests.browser.conftest import new_tab
from tests.browser.helpers import (
    a_library,
    ended_job,
    only_failed_requests,
    shape_of,
    snapshot,
    until,
)
from tests.browser.hold_world import HoldWorld, a_batch, a_job, a_plan, held_photo
from tests.browser.inproc import serve_in_process
from tests.browser.test_copies_screen_real import NAME, POST, culler
from tests.browser.test_first_run import App
from tests.fixtures import assert_in_temp
from tests.test_safety_holding import FakeTrash

pytestmark = pytest.mark.browser

__all__ = ["culler"]  # the fixture, for these tests too

Json = dict[str, Any]
ANSWER: Final = """async (path) => {
  const response = await fetch(path);
  return [response.status, await response.json()];
}"""
NO_PLAN: Final = "0" * 32


def _loose(app: App, here: str) -> list[Json]:
    """The photos of the library in no pile and no set of copies: setting them aside blocks
    nothing (no pile or set is left without a photo)."""
    photos = app.get(f"{here}/photos?limit=500")["photos"]
    loose = [p for p in photos if p["pile_id"] is None and p["copy_set_id"] is None]
    assert len(loose) >= 4, "the synthetic library has too few photos on their own"
    return loose


def _set_aside(page: Page, photo_ids: list[int]) -> None:
    answer = page.evaluate(
        POST, ["/api/photos/mark", {"photo_ids": photo_ids, "mark": "set_aside"}]
    )
    assert answer == {"changed": len(photo_ids)}


def _job_ended(page: Page, started: Json) -> Json:
    """The job of that id, once it is done or has failed."""
    found: list[Json] = []

    def ended() -> bool:
        job = page.evaluate(ANSWER, "/api/job")[1]["job"]
        if job["id"] == started["id"] and job["state"] in ("done", "failed"):
            found.append(job)
        return bool(found)

    until(page, ended)
    return found[0]


@dataclass
class Moved:
    """Two photos moved to the Holding area from the screen, and the library before."""

    folder: Path  # the library
    photos: list[Json]  # the two, as /photos had them
    files: set[str]  # their files' paths in the library
    before: dict[str, tuple[int, int, str]]  # every file of the library, before the move
    batch: Path  # the batch's folder in the Holding area


def _move_two(app: App) -> Moved:
    """Sets two photos aside and moves them from the screen."""
    page = app.page
    folder = (app.home / NAME).resolve()
    assert_in_temp(folder)
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}"
    two = _loose(app, here)[:2]
    moved = {f["rel_path"] for p in two for f in app.get(f"/api/photos/{p['id']}")["files"]}
    before = snapshot(folder)
    assert moved <= set(before)
    earlier = list((folder / HOLDING_DIR).glob("*"))  # the library comes with one
    _set_aside(page, [p["id"] for p in two])

    app.open("holding")
    card = page.locator("main .card").filter(has_text="Set aside, not moved")
    expect(card).to_contain_text("2 photos · ")
    expect(page.locator("main .holding-grid h1")).to_have_text("The Holding area is empty")
    card.get_by_role("button", name="Move them to the Holding area").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Move 2 photos to the Holding area?")
    dialog.locator("input").fill("2")
    dialog.get_by_role("button", name="Move 2 photos").click()
    expect(page.locator(".toast")).to_have_text("Moved 2 photos to the Holding area")
    expect(page.locator("main .batch-line")).to_have_text([re.compile(r"^2 photos · ")])
    expect(page.locator("main .photo-tile")).to_have_count(2)
    expect(card).to_contain_text("Nothing is set aside yet.")
    holding = folder / HOLDING_DIR
    [batch] = [path for path in holding.iterdir() if path.is_dir() and path not in earlier]
    assert_in_temp(batch)
    return Moved(folder, two, moved, before, batch)


def test_moving_in_a_real_library(culler: tuple[App, str]) -> None:
    """Two photos set aside, moved from the screen: their files are in the batch's folder of
    the Holding area with their paths, as they were; every other file is unchanged."""
    app, _ = culler
    moved = _move_two(app)
    after = snapshot(moved.folder, leave_out=moved.batch)  # the Holding area as it was too
    assert after == {rel: was for rel, was in moved.before.items() if rel not in moved.files}
    held = snapshot(moved.batch)
    assert set(held) == moved.files
    for rel in moved.files:
        assert held[rel] == moved.before[rel]  # size, time and what is in it
        assert not (moved.folder / rel).exists()


def _marks(app: App, photos: list[Json]) -> list[str]:
    return [app.get(f"/api/photos/{p['id']}")["mark"] for p in photos]


def test_a_round_trip_leaves_the_library_as_it_was(culler: tuple[App, str]) -> None:
    """Moved, then put back from the screen: every file of the library is where it was, as it
    was (size, time, what is in it), the batch's folder holds no file, and the photos are still
    set aside (DECISIONS: Put them back never changes marks). The Holding area is empty again."""
    app, _ = culler
    page = app.page
    moved = _move_two(app)
    page.locator("main .batch-row").get_by_role("button", name="Put them back").click()
    expect(page.locator(".toast")).to_have_text("Put back 2 photos")
    expect(page.locator("main .holding-grid h1")).to_have_text("The Holding area is empty")
    expect(page.locator("main .batch-row")).to_have_count(0)
    card = page.locator("main .card").filter(has_text="Set aside, not moved")
    expect(card).to_contain_text("2 photos · ")
    expect(page.locator("dialog[open]")).to_have_count(0)
    assert_in_temp(moved.folder)
    assert snapshot(moved.folder) == moved.before
    assert snapshot(moved.batch) == {}
    assert _marks(app, moved.photos) == ["set_aside", "set_aside"]


def _seen_running(page: Page, kind: str = "move") -> None:
    """The page asks for the job once while it still runs, as on a slow computer (the Windows
    CI flake, G12): the first answer that has a job of `kind` done says it runs."""
    once = [True]

    def answer(route: Route) -> None:
        response = route.fetch()
        job = response.json()["job"]
        if once[0] and job and job["kind"] == kind and job["state"] == "done":
            once[0] = False
            route.fulfill(response=response, json={"job": {**job, "state": "running"}})
        else:
            route.fulfill(response=response)

    page.route("**/api/job", answer)


@pytest.mark.parametrize("seen", [False, True], ids=["move-unseen", "move-seen-running"])
def test_a_press_outlasts_a_redraw(culler: tuple[App, str], seen: bool) -> None:
    """A redraw that lands while Put them back is held down doesn't swallow the click (the Linux CI
    flake, DECISIONS 2026-12-19; on Windows CI the button was off instead, G12). After a move,
    the counts come back a moment after the batch is shown, and the screen draws again with
    them: here they are held until the button is down, and the draw comes in the same task as
    the new count on the pill. They are held at their last step, answered already, so the press
    waits on no server: a press is held back for 1.5 s at most (HOLD_AT_MOST), less than a slow
    runner may take to answer.
    `seen`: the page saw the move run. Its end, which the screen hears from the dialog, turns the
    new batch's buttons on without waiting for the counts (G12)."""
    app, _ = culler
    page = app.page
    if seen:
        _seen_running(page)
    [library] = app.get("/api/libraries")["libraries"]
    two = _loose(app, f"/api/libraries/{library['id']}")[:2]
    _set_aside(page, [p["id"] for p in two])
    app.open("holding")
    card = page.locator("main .card").filter(has_text="Set aside, not moved")
    expect(card).to_contain_text("2 photos · ")
    card.get_by_role("button", name="Move them to the Holding area").click()
    dialog = page.locator("dialog[open]")
    dialog.locator("input").fill("2")
    held: list[Route] = []
    page.route("**/api/libraries", held.append)  # the counts after the move wait
    dialog.get_by_role("button", name="Move 2 photos").click()
    expect(page.locator(".toast")).to_have_text("Moved 2 photos to the Holding area")
    expect(page.locator("main .photo-tile")).to_have_count(2)
    until(page, lambda: bool(held))
    last: list[Route] = []  # each load of the libraries asks for these four after them
    counts = re.compile(r"/api/libraries/\d+/(piles|copies|soft)\?")
    page.route(counts, last.append)
    page.unroute("**/api/libraries", held.append)
    for route in held:
        route.fallback()
    until(page, lambda: len(last) >= 4 * len(held))
    answers = [(route, route.fetch()) for route in last]  # from the server, before the press
    pill = page.locator("nav .nav-pill[aria-current=page]")
    assert "2 photos" not in (pill.text_content() or "")
    button = page.locator("main .batch-row").get_by_role("button", name="Put them back")
    expect(button).not_to_have_attribute("aria-disabled", "true")  # a press of it does something
    box = button.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    # Four per load, as loadLibraries (culler/web/js/libraries.js) sends them: one more would
    # miss `answers` and go to the server during the press, and the flake would be back.
    assert len(last) == 4 * len(held), [route.request.url for route in last]
    page.mouse.down()
    for route, answer in answers:
        route.fulfill(response=answer)
    page.unroute(counts, last.append)
    until(page, lambda: "2 photos" in (pill.text_content() or ""))  # it has drawn again
    page.mouse.up()
    expect(page.locator(".toast")).to_have_text("Put back 2 photos")
    expect(page.locator("main .holding-grid h1")).to_have_text("The Holding area is empty")


def test_the_other_batch_is_on_after_a_put_back_seen_running(culler: tuple[App, str]) -> None:
    """G12: a Put them back the page saw run turns the other batch's buttons on once it is
    through, without waiting for the counts (held here until the end)."""
    app, _ = culler
    page = app.page
    _move_two(app)
    [library] = app.get("/api/libraries")["libraries"]
    two = _loose(app, f"/api/libraries/{library['id']}")[:2]
    _set_aside(page, [p["id"] for p in two])
    page.reload()  # the screen shows them set aside
    card = page.locator("main .card").filter(has_text="Set aside, not moved")
    expect(card).to_contain_text("2 photos · ")
    card.get_by_role("button", name="Move them to the Holding area").click()
    dialog = page.locator("dialog[open]")
    dialog.locator("input").fill("2")
    dialog.get_by_role("button", name="Move 2 photos").click()
    expect(page.locator(".toast")).to_have_text("Moved 2 photos to the Holding area")
    rows = page.locator("main .batch-row")
    expect(rows).to_have_count(2)
    expect(rows.get_by_role("button", name="Put them back")).to_have_count(2)
    for button in rows.get_by_role("button", name="Put them back").all():
        expect(button).not_to_have_attribute("aria-disabled", "true")
    _seen_running(page, "put_back")
    held: list[Route] = []
    page.route("**/api/libraries", held.append)  # the counts after the put back wait
    rows.first.get_by_role("button", name="Put them back").click()
    expect(page.locator(".toast")).to_have_text("Put back 2 photos")
    expect(rows).to_have_count(1)
    other = rows.get_by_role("button", name="Put them back")
    expect(other).not_to_have_attribute("aria-disabled", "true")
    expect(rows.get_by_role("button", name="Send to Trash")).not_to_have_attribute(
        "aria-disabled", "true"
    )
    assert held, "the counts were asked for, and are still held"
    page.unroute("**/api/libraries", held.append)
    for route in held:
        route.fallback()
    other.click()
    expect(page.locator(".toast")).to_have_text("Put back 2 photos")
    expect(page.locator("main .holding-grid h1")).to_have_text("The Holding area is empty")


def test_a_name_taken_meanwhile(culler: tuple[App, str]) -> None:
    """A new file at a held photo's old place: Put them back leaves that photo in the Holding
    area and sketch P gives the server's reason; the other goes back; the new file is as it
    was."""
    app, _ = culler
    page = app.page
    moved = _move_two(app)
    taken_photo, other = moved.photos
    rel = app.get(f"/api/photos/{taken_photo['id']}")["files"][0]["rel_path"]
    taken = moved.folder / rel
    assert_in_temp(taken)
    taken.parent.mkdir(parents=True, exist_ok=True)
    taken.write_bytes(b"new")
    was = taken.stat()
    page.locator("main .batch-row").get_by_role("button", name="Put them back").click()
    expect(page.locator(".toast")).to_have_text("Put back 1 photo")
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Put back 1 photo")
    expect(after).to_contain_text("1 photo is still in the Holding area:")
    name = rel.rsplit("/", 1)[-1]
    expect(after.locator(".reason-why")).to_have_text(
        [f"Something named {name} is already where it was. (1)"]
    )
    expect(after.locator(".reason-names")).to_have_text([taken_photo["name"]])
    after.get_by_role("button", name="Close").click()
    assert taken.read_bytes() == b"new"
    assert taken.stat().st_mtime_ns == was.st_mtime_ns
    expect(page.locator("main .photo-tile")).to_have_count(1)
    for f in app.get(f"/api/photos/{other['id']}")["files"]:
        assert snapshot(moved.folder)[f["rel_path"]] == moved.before[f["rel_path"]]
    assert set(snapshot(moved.batch)) == {
        f["rel_path"] for f in app.get(f"/api/photos/{taken_photo['id']}")["files"]
    }
    assert _marks(app, moved.photos) == ["set_aside", "set_aside"]


def test_put_this_one_back_after_another_tab_did(
    culler: tuple[App, str], chromium: Browser, problems: list[str]
) -> None:
    """Two tabs: one puts a photo back, the other, not knowing, puts the same one back. The
    server says it isn't in this batch; sketch P says so, without saying it is still in the
    Holding area, and nothing else changes. HoldWorld answers that put back as the server
    does."""
    app, address = culler
    page = app.page
    moved = _move_two(app)
    gone, other = moved.photos
    [library] = app.get("/api/libraries")["libraries"]
    [row] = app.get(f"/api/libraries/{library['id']}/holding")["batches"]
    batch_id = row["id"]
    held = app.get(f"/api/batches/{batch_id}/photos?limit=120")["photos"]
    page.locator(f"#tile-{gone['id']}").click()
    put_back = f"/api/batches/{batch_id}/put-back"
    # Not knowing: this tab hears of the other's put back only after its own click. Heard of
    # before, it loads its batch again, and the photo chosen, gone from it, is no longer chosen.
    job_asked: list[Route] = []
    page.route("**/api/job", job_asked.append)
    with new_tab(chromium, address, problems) as elsewhere:
        elsewhere.goto("/")
        started = elsewhere.evaluate(POST, [put_back, {"photo_ids": [gone["id"]]}])
        assert _job_ended(elsewhere, started)["state"] == "done"
    page.locator("main .chosen-line").get_by_role("button", name="Put this one back").click()
    page.unroute("**/api/job", job_asked.append)
    for asked in job_asked:
        asked.fallback()
    after = page.locator("dialog[open]")
    expect(after.locator("h2")).to_have_text("Culler didn't put any photos back")
    expect(after).to_contain_text("1 photo wasn't put back:")
    expect(after).not_to_contain_text("still in the Holding area")
    expect(after.locator(".reason-why")).to_have_text([f"{NOT_IN_BATCH} (1)"])
    expect(after.locator(".reason-names")).to_have_text([gone["name"]])
    real = page.evaluate(ANSWER, "/api/job")[1]["job"]
    assert real["kind"] == "put_back" and real["state"] == "done"
    after.get_by_role("button", name="Close").click()
    expect(page.locator("main .photo-tile")).to_have_count(1)
    assert set(snapshot(moved.batch)) == {
        f["rel_path"] for f in app.get(f"/api/photos/{other['id']}")["files"]
    }
    assert _marks(app, moved.photos) == ["set_aside", "set_aside"]

    with new_tab(chromium, address, problems) as fake_page:
        photos = [held_photo(p["id"], **p) for p in held]
        world = HoldWorld(
            fake_page, (a_library(library["id"], NAME), [a_batch(batch_id, 0, photos)])
        )
        batch = world.batches[library["id"]][0]
        batch["photos"] = [p for p in batch["photos"] if p["id"] != gone["id"]]  # elsewhere
        fake_page.goto("/#/home")
        expect(fake_page.locator("main h1")).to_have_count(1)
        fake_page.evaluate(POST, [put_back, {"photo_ids": [gone["id"]]}])
        fake = fake_page.evaluate(ANSWER, "/api/job")[1]["job"]
    assert fake["result"] == real["result"]
    assert shape_of(fake) == shape_of(real)


def _two_pages(get: Callable[[str], Any], batch_id: int, limit: int) -> list[Any]:
    """The first two pages of a batch, `limit` photos each: their photo ids and `next`."""
    first = get(f"/api/batches/{batch_id}/photos?limit={limit}")[1]
    second = get(f"/api/batches/{batch_id}/photos?after={first['next']}&limit={limit}")[1]
    return [[p["id"] for p in page["photos"]] + [page["next"]] for page in (first, second)]


def test_the_fake_answers_like_the_server(
    culler: tuple[App, str], chromium: Browser, problems: list[str], tmp_path: Path
) -> None:
    """HoldWorld answers /holding, a batch's pages (in the same order, with the same `next`),
    /notices, the plan and the move's job with the server's keys at every level; it refuses a
    plan that is gone, an unknown batch and after=0 as the server does; and it is busy with
    /notices for the same jobs."""
    app, address = culler
    page = app.page
    folder = (app.home / NAME).resolve()
    assert_in_temp(folder)
    [library] = app.get("/api/libraries")["libraries"]
    here = f"/api/libraries/{library['id']}"
    loose = _loose(app, here)
    ids = [p["id"] for p in loose]
    _set_aside(page, ids)

    def real_get(path: str) -> Any:
        return page.evaluate(ANSWER, path)

    plan = page.evaluate(POST, [f"{here}/plan", {"photo_ids": None}])
    assert (plan["photo_count"], plan["blocked"]) == (len(ids), [])
    started = page.evaluate(POST, [f"/api/plans/{plan['id']}/confirm", {"typed_count": len(ids)}])
    job = _job_ended(page, started)
    assert job["state"] == "done" and job["result"]["skipped"] == []
    [row] = real_get(f"{here}/holding")[1]["batches"]
    limit = math.ceil(len(ids) / 2)
    real_pages = _two_pages(real_get, row["id"], limit)
    order = [i for one in real_pages for i in one[:-1]]
    assert sorted(order) == sorted(ids) and order != sorted(ids)  # the order taken, not ids'
    # A name taken at a held photo's old place: a notice.
    first = app.get(f"/api/photos/{loose[0]['id']}")["files"][0]["rel_path"]
    taken = folder / first
    assert_in_temp(taken)
    taken.parent.mkdir(parents=True, exist_ok=True)
    taken.write_bytes(b"new")
    asks = [f"{here}/holding", f"/api/batches/{row['id']}/photos?limit=120", f"{here}/notices"]
    real = [real_get(path) for path in asks]
    assert real[2][1]["notices"], "no notice to compare"
    refusals = [f"/api/batches/{row['id']}/photos?after=0", "/api/batches/999999/photos"]
    real_refusals = [real_get(path) for path in refusals]
    real_gone = page.evaluate(POST, [f"/api/plans/{NO_PLAN}/confirm", {"typed_count": 1}])
    only_failed_requests(problems)  # the refusals

    with new_tab(chromium, address, problems) as fake_page:
        photos = [held_photo(p["id"], **p) for p in real[1][1]["photos"]]
        world = HoldWorld(
            fake_page,
            (a_library(library["id"], NAME), [a_batch(row["id"], row["created_at"], photos)]),
        )
        world.notices[library["id"]] = real[2][1]["notices"]
        world.planned[library["id"]] = a_plan(2, first=ids[0])
        fake_page.goto("/#/home")
        expect(fake_page.locator("main h1")).to_have_count(1)

        def fake_get(path: str) -> Any:
            return fake_page.evaluate(ANSWER, path)

        fake = [fake_get(path) for path in asks]
        fake_pages = _two_pages(fake_get, row["id"], limit)
        fake_plan = fake_page.evaluate(POST, [f"{here}/plan", {"photo_ids": None}])
        fake_started = fake_page.evaluate(
            POST, [f"/api/plans/{fake_plan['id']}/confirm", {"typed_count": 2}]
        )
        fake_job = fake_get("/api/job")[1]["job"]
        fake_refusals = [fake_get(path) for path in refusals]
        fake_gone = fake_page.evaluate(POST, [f"/api/plans/{NO_PLAN}/confirm", {"typed_count": 1}])
        only_failed_requests(problems)
    for (real_status, real_json), (fake_status, fake_json) in zip(real, fake, strict=True):
        assert (fake_status, shape_of(fake_json)) == (real_status, shape_of(real_json))
    assert fake_pages == real_pages
    assert shape_of(fake_plan) == shape_of(plan)
    assert shape_of(fake_started) == shape_of(started)
    assert shape_of(fake_job) == shape_of(job)
    assert fake_refusals == real_refusals
    assert [status for status, _ in real_refusals] == [422, 404]
    assert fake_gone == real_gone
    assert real_gone["status"] == 404 and real_gone["code"] == "plan_gone"
    assert _busy_rule_of_the_fake(chromium, address, problems) == _busy_rule_of_the_server(
        tmp_path, chromium, problems
    )


# (kind, step) of a running job.
JOBS: Final[list[tuple[JobKind, str | None]]] = [
    ("update", None),
    ("update", "recover"),
    ("move", None),
    ("put_back", None),
    ("recover", None),
]


def _busy_rule_of_the_server(tmp_path: Path, chromium: Browser, problems: list[str]) -> list[Any]:
    """Whether GET /notices is busy while each of JOBS runs, on an in-process Culler."""
    root = tmp_path.resolve() / "in process"
    assert_in_temp(root)
    (root / "Photos").mkdir(parents=True)
    found = []
    with (
        serve_in_process(root, FakeTrash(root / "bin")) as server,
        new_tab(chromium, server.address, problems) as page,
    ):
        page.goto("/")
        library_id = page.evaluate(POST, ["/api/libraries", {"path": str(root / "Photos")}])["id"]
        for kind, step in JOBS:
            leave = threading.Event()

            def work(
                control: JobControl, step: str | None = step, leave: threading.Event = leave
            ) -> dict[str, object]:
                if step:
                    control.step(step)
                leave.wait(10)
                return {}

            server.jobs.start(kind, library_id, work, stoppable=False)
            deadline = time.monotonic() + 10
            while (status := server.jobs.current()) is None or status.step != step:
                assert time.monotonic() < deadline
                time.sleep(0.01)
            found.append(page.evaluate(ANSWER, f"/api/libraries/{library_id}/notices"))
            leave.set()
            ended_job(server.jobs)
    return found


def _busy_rule_of_the_fake(chromium: Browser, address: str, problems: list[str]) -> list[Any]:
    found = []
    with new_tab(chromium, address, problems) as page:
        world = HoldWorld(page, (a_library(1, NAME), []))
        page.goto("/#/home")
        for n, (kind, step) in enumerate(JOBS):
            world.job = {**a_job(n + 1, kind, 1), "step": step}
            found.append(page.evaluate(ANSWER, "/api/libraries/1/notices"))
    return found
