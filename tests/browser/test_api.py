"""Talking to the server: requests, the running job, addresses, and the full-page notices."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, Request, Route, expect

from culler.server import errors, folders, guard, jobs, routes_jobs, routes_remove
from tests.browser.conftest import new_tab, running_culler
from tests.browser.shots import shoot
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser

GONE: Final = "Culler isn't running. Start it again, then reload this page."
BACK: Final = "Culler is running again. Reload this page."
NO_ANSWER: Final = "Culler didn't answer. Try again."

# What one request ends in: its JSON, or everything there is to know about the error.
CALL: Final = """async ([method, ...args]) => {
  const api = await import("/app/js/api.js");
  try {
    return await api[method](...args);
  } catch (error) {
    const { status, code, message } = error;
    return { known: error instanceof api.ApiError, status, code, message };
  }
}"""


def _open(page: Page, screen: str = "home") -> None:
    page.goto(f"/#/{screen}")
    expect(page.get_by_role("heading", level=1)).to_be_visible()


def _call(page: Page, *args: object) -> Any:
    return page.evaluate(CALL, list(args))


def _error(status: int, code: str, message: str) -> dict[str, object]:
    return {"known": True, "status": status, "code": code, "message": message}


def _round_trip(page: Page) -> None:
    """Whatever the page has sent by now has been seen by the test, answered or not."""
    page.evaluate("""async () => {
      try { await (await fetch("/api/preferences")).text(); } catch { /* refused */ }
    }""")


def _until(page: Page, true: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not true():
        assert time.monotonic() < deadline, "it never happened"
        _round_trip(page)


def _stop_the_clock(page: Page, screen: str = "home") -> None:
    """Time in the page moves only when a test says so."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    page.clock.install(time=start)
    _open(page, screen)
    page.clock.pause_at(start + timedelta(hours=1))


def _only_failed_requests(problems: list[str]) -> None:
    """The browser's own lines about requests that failed, and nothing else."""
    assert problems
    assert [p for p in problems if not p.startswith("console: Failed to load resource")] == []
    problems.clear()


def _notice(page: Page) -> Any:
    return page.get_by_role("alert")


def _says(page: Page, message: str) -> None:
    """The notice with this message is all there is on the page."""
    title, text = message.split(". ", 1)
    expect(page.get_by_role("heading")).to_have_text([f"{title}."])
    expect(_notice(page).get_by_role("paragraph")).to_have_text([text])
    assert page.evaluate("document.body.innerText").split("\n")[0] == f"{title}."
    expect(page.locator("header, nav, dialog, .toast, .live")).to_have_count(0)


# --- Requests ----------------------------------------------------------------------------


def test_only_changes_carry_the_token(page: Page, problems: list[str]) -> None:
    _open(page)
    token = page.locator('meta[name="culler-token"]').get_attribute("content")
    sent: list[Request] = []
    page.on("request", lambda request: sent.append(request))
    assert _call(page, "get", "/api/job") == {"job": None}
    assert _call(page, "put", "/api/preferences", {"theme": "system"}) == {"theme": "system"}
    mark = {"photo_ids": [1], "mark": "keep"}
    assert _call(page, "post", "/api/photos/mark", mark) == _error(
        404, "not_found", "Culler can't find that."
    )
    assert _call(page, "post", "/api/job/1/stop") == _error(409, "cant_stop", routes_jobs.CANT_STOP)
    assert [(r.method, r.post_data_json) for r in sent] == [
        ("GET", None),
        ("PUT", {"theme": "system"}),
        ("POST", mark),
        ("POST", None),
    ]
    assert [r.all_headers().get("x-culler-token") for r in sent] == [None, token, token, token]
    _only_failed_requests(problems)


@pytest.mark.parametrize("address", ["http://127.0.0.1:1/api/job", "//127.0.0.1:1/api/job"])
def test_the_token_never_goes_anywhere_else(page: Page, problems: list[str], address: str) -> None:
    _open(page)
    for method in ("get", "put", "post"):
        assert _call(page, method, address, {})["known"]
    assert [p for p in problems if p.startswith(("request:", "page:"))] == []
    problems.clear()


def test_the_token_never_follows_a_redirect(page: Page, problems: list[str]) -> None:
    away = {"Location": "http://127.0.0.1:1/api/job"}
    page.route("**/api/away", lambda route: route.fulfill(status=307, headers=away))
    _open(page)
    assert _call(page, "post", "/api/away", {}) == _error(0, "no_answer", NO_ANSWER)
    assert [p for p in problems if p.startswith(("request:", "page:"))] == []
    problems.clear()


@pytest.mark.parametrize(
    ("status", "code", "message"),
    [
        (403, "no_access", folders.NO_ACCESS),
        (403, "forbidden", guard.FORBIDDEN),
        (404, "plan_gone", routes_remove.PLAN_GONE),
        (409, "busy", jobs.BUSY),
        (409, "overlaps", folders.OVERLAPS.format(root="/Photos/<b>2024</b>")),
        (422, "not_a_folder", folders.NOT_A_FOLDER),
        (500, "unexpected", errors.UNEXPECTED),
        (503, "busy_pictures", "Culler is still preparing pictures. Try again in a moment."),
    ],
)
def test_a_refusal_has_the_servers_own_words(
    page: Page, problems: list[str], status: int, code: str, message: str
) -> None:
    answer = {"error": {"code": code, "message": message}}
    page.route("**/api/libraries", lambda route: route.fulfill(status=status, json=answer))
    _open(page)
    assert _call(page, "post", "/api/libraries", {"path": "x"}) == _error(status, code, message)
    _round_trip(page)
    expect(_notice(page)).to_have_count(0)  # a refusal never replaces the page
    expect(page.get_by_role("navigation")).to_be_visible()
    _only_failed_requests(problems)


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (500, "Internal Server Error"),
        (500, ""),
        (502, "{}"),
        (500, "null"),
        (409, '{"error": "busy"}'),
        (409, '{"error": {"code": "busy"}}'),
        (200, "<!doctype html>"),
        (200, ""),
        (200, '{"job": '),
    ],
)
def test_an_answer_that_makes_no_sense(
    page: Page, problems: list[str], status: int, body: str
) -> None:
    page.route("**/api/job", lambda route: route.fulfill(status=status, body=body))
    _open(page)
    assert _call(page, "get", "/api/job") == _error(status, "unexpected", errors.UNEXPECTED)
    if status != 200:
        _only_failed_requests(problems)


def test_no_answer_to_one_request(page: Page, problems: list[str]) -> None:
    """Culler is still there, so the page stays. The change isn't sent twice."""
    tries: list[Route] = []

    def fail(route: Route) -> None:
        tries.append(route)
        route.abort()

    page.route("**/api/photos/mark", fail)
    _open(page)
    assert _call(page, "post", "/api/photos/mark", {}) == _error(0, "no_answer", NO_ANSWER)
    assert len(tries) == 1
    expect(_notice(page)).to_have_count(0)
    _only_failed_requests(problems)


# --- The two notices ---------------------------------------------------------------------

DIALOG_AND_TOAST: Final = """async () => {
  const { openDialog, toast } = await import("/app/js/ui.js");
  openDialog({ title: "Choose a folder", body: "One.", actions: [{ label: "Cancel" }] });
  toast("Kept 2042");
}"""


def _refuse_everything(page: Page) -> list[str]:
    """Culler looks quit. Returns the requests since then, as they come."""
    asked: list[str] = []

    def refuse(route: Route) -> None:
        name = route.request.url.rpartition("/")[2]
        if name != "preferences":  # that is `_round_trip`
            asked.append(f"{route.request.method} {name}")
        route.abort("connectionrefused")

    page.route("**/*", refuse)
    return asked


def test_a_notice_replaces_everything(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page, "copies")
    page.evaluate(DIALOG_AND_TOAST)
    expect(page.get_by_role("dialog")).to_be_visible()
    asked = _refuse_everything(page)
    assert _call(page, "post", "/api/photos/mark", {}) == _error(0, "gone", GONE)
    _says(page, GONE)
    expect(page.get_by_role("button")).to_have_count(0)  # reloading now would only fail
    # Nothing that was under way brings anything back, or asks Culler for more.
    assert asked == ["POST mark", "GET status"]
    assert _call(page, "get", "/api/job")["code"] == "gone"
    assert asked == ["POST mark", "GET status"]
    page.evaluate(DIALOG_AND_TOAST)
    page.evaluate("async () => (await import('/app/js/live.js')).announce('Kept 1')")
    page.evaluate("async () => (await import('/app/js/router.js')).go('home')")
    page.go_back()
    _says(page, GONE)
    expect(page).to_have_title("Culler")
    _only_failed_requests(problems)


def test_the_gone_notice_notices_culler_is_back(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page)
    asked = _refuse_everything(page)
    _call(page, "get", "/api/job")
    _says(page, GONE)
    asked.clear()
    for times in (1, 2, 3):
        page.clock.run_for(2900)
        _round_trip(page)
        assert len(asked) == times - 1  # no more than once every three seconds
        with page.expect_event("requestfailed"):
            page.clock.run_for(100)
    assert asked == ["GET status"] * 3
    _hide(page, True)
    page.clock.run_for(9000)
    _round_trip(page)
    assert len(asked) == 3  # nobody is looking
    _hide(page, False)
    page.unroute("**/*")
    page.clock.run_for(3000)
    expect(_notice(page).get_by_role("button", name="Reload")).to_be_visible()
    _says(page, BACK)
    sent: list[str] = []
    page.on("request", lambda request: sent.append(request.url.rpartition("/")[2]))
    page.clock.run_for(9000)
    _round_trip(page)
    assert sent == ["preferences"]  # it knows enough
    _only_failed_requests(problems)


def test_a_tab_from_an_earlier_run(chromium: Browser, tmp_path: Path, problems: list[str]) -> None:
    """A real Culler that is stopped and started again: one tab notices that it is gone, and
    one only asks when the new one runs."""
    port = _free_port()
    address = f"http://127.0.0.1:{port}"
    with (
        new_tab(chromium, address, problems) as quit_tab,
        new_tab(chromium, address, problems) as old_tab,
    ):
        with running_culler(tmp_path, port):
            for tab in (quit_tab, old_tab):
                _open(tab, "copies")
                tab.evaluate(DIALOG_AND_TOAST)
                tab.keyboard.press("Escape")
        quit_tab.get_by_role("button", name="Dark theme").click()
        expect(_notice(quit_tab)).to_be_visible()
        _says(quit_tab, GONE)
        with running_culler(tmp_path, port):
            # Reading still works in the old tab; a change is refused.
            assert _call(old_tab, "get", "/api/job") == {"job": None}
            expect(_notice(old_tab)).to_have_count(0)
            old_tab.get_by_role("button", name="Dark theme").click()
            expect(_notice(old_tab)).to_be_visible()
            _says(old_tab, guard.OLD_PAGE)
            old_tab.keyboard.press("Tab")  # the first thing that Tab reaches
            expect(old_tab.get_by_role("button", name="Reload")).to_be_focused()
            for tab in (old_tab, quit_tab):
                _notice(tab).get_by_role("button", name="Reload").click()
                expect(tab.get_by_role("heading", level=1)).to_have_text("Copies")
                assert _call(tab, "put", "/api/preferences", {"theme": "system"}) == {
                    "theme": "system"
                }
    _only_failed_requests(problems)


# --- The running job ---------------------------------------------------------------------


def _hide(page: Page, hidden: bool) -> None:
    """What the page sees when its tab goes to the back, or comes to the front."""
    page.evaluate(
        """(hidden) => {
          Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
          document.dispatchEvent(new Event("visibilitychange"));
        }""",
        hidden,
    )


def _job(state: str = "running", done: int = 0, job_id: int = 1) -> dict[str, object]:
    return {"id": job_id, "kind": "update", "state": state, "done": done}


class _Jobs:
    """Answers for /api/job, given one by one. A request waits until there is an answer."""

    def __init__(self, page: Page) -> None:
        self.page = page
        self.waiting: list[Route] = []
        self.asked = 0
        page.route("**/api/job", self._ask)

    def _ask(self, route: Route) -> None:
        self.asked += 1
        self.waiting.append(route)

    def answer(self, job: dict[str, object] | None = None, *, status: int = 200) -> None:
        """Waits for the page to ask, and answers."""
        _until(self.page, lambda: bool(self.waiting))
        assert len(self.waiting) == 1  # one request at a time
        with self.page.expect_response("**/api/job"):
            self.waiting.pop().fulfill(status=status, json={"job": job})
        _round_trip(self.page)  # the page has read it

    def asks_no_more(self) -> None:
        asked = self.asked
        self.page.clock.run_for(5000)
        _round_trip(self.page)
        assert self.asked == asked


WATCH: Final = """async (name) => {
  const { watchJob } = await import("/app/js/job.js");
  window.seen ??= {};
  window.stops ??= {};
  const seen = (window.seen[name] = []);
  window.stops[name] = watchJob((job) => { seen.push(job && `${job.state} ${job.done}`); });
}"""


def _seen(page: Page, name: str = "a") -> Any:
    return page.evaluate("(name) => window.seen[name]", name)


def test_a_job_is_followed_to_its_end(page: Page) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    server.answer(_job(done=0))
    for done in (1, 2):
        page.clock.run_for(499)
        _round_trip(page)
        assert server.waiting == []
        page.clock.run_for(1)
        server.answer(_job(done=done))
    page.clock.run_for(500)
    server.answer(_job(done=2))  # nothing new
    page.clock.run_for(500)
    server.answer(_job("stopping", done=2))
    page.clock.run_for(500)
    server.answer(_job("stopped", done=2))
    assert _seen(page) == ["running 0", "running 1", "running 2", "stopping 2", "stopped 2"]
    server.asks_no_more()


@pytest.mark.parametrize("job", [None, _job("done"), _job("failed"), _job("stopped")])
def test_without_a_running_job_it_is_asked_for_once(
    page: Page, job: dict[str, object] | None
) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    server.answer(job)
    assert _seen(page) == [job and f"{job['state']} 0"]
    server.asks_no_more()


def test_a_hidden_tab_asks_nothing(page: Page) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    server.answer(_job(done=1))
    _hide(page, True)
    server.asks_no_more()
    _hide(page, False)
    server.answer(_job(done=2))  # at once
    page.clock.run_for(500)
    _until(page, lambda: len(server.waiting) == 1)
    _hide(page, True)  # while it waits for the answer
    server.answer(_job("done", done=3))
    server.asks_no_more()
    assert _seen(page) == ["running 1", "running 2", "done 3"]
    _hide(page, False)  # another tab may have started one
    server.answer(_job(job_id=2))
    page.clock.run_for(500)
    server.answer(_job("done", job_id=2))
    assert _seen(page)[3:] == ["running 0", "done 0"]


def test_many_watch_and_one_asks(page: Page) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    page.evaluate(WATCH, "b")  # the request under way was sent before this one watched
    server.answer(_job(done=0))
    assert (_seen(page, "a"), _seen(page, "b")) == (["running 0"], [])
    server.answer(_job(done=0))  # asked again at once
    assert (_seen(page, "a"), _seen(page, "b")) == (["running 0"], ["running 0"])
    page.clock.run_for(500)
    server.answer(_job(done=1))
    page.clock.run_for(499)
    _round_trip(page)
    assert server.asked == 3
    page.evaluate("window.stops.a(); window.stops.a()")
    page.clock.run_for(1)
    server.answer(_job(done=2))
    assert (_seen(page, "a")[1:], _seen(page, "b")[1:]) == (
        ["running 1"],
        ["running 1", "running 2"],
    )
    page.evaluate("window.stops.b()")
    server.asks_no_more()


def test_an_answer_after_stopping_changes_nothing(page: Page) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    _until(page, lambda: len(server.waiting) == 1)
    page.evaluate("window.stops.a()")
    server.answer(_job())
    assert _seen(page) == []
    server.asks_no_more()
    page.evaluate(WATCH, "b")
    server.answer(None)
    assert _seen(page, "b") == [None]


def test_a_slow_answer_is_waited_for(page: Page) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    _until(page, lambda: len(server.waiting) == 1)
    server.asks_no_more()
    _hide(page, True)
    _hide(page, False)
    server.asks_no_more()
    server.answer(_job(done=1))
    assert _seen(page) == ["running 1"]


def test_a_failed_poll_is_not_the_end(page: Page, problems: list[str]) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    server.answer(status=500)  # the very first one
    page.clock.run_for(500)
    server.answer(_job(done=1))
    page.clock.run_for(500)
    server.answer(status=500)
    page.clock.run_for(500)
    _until(page, lambda: len(server.waiting) == 1)
    server.waiting.pop().abort()  # Culler itself still answers
    _round_trip(page)
    page.clock.run_for(500)
    server.answer(_job("done", done=2))
    assert _seen(page) == ["running 1", "done 2"]
    _only_failed_requests(problems)


def test_watching_ends_when_culler_is_gone(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page)
    page.evaluate("async () => { await import('/app/js/job.js'); }")
    asked = _refuse_everything(page)
    page.evaluate(WATCH, "a")
    _says(page, GONE)
    page.clock.run_for(2000)
    _round_trip(page)
    assert asked == ["GET job", "GET status"]
    assert _seen(page) == []
    _only_failed_requests(problems)


def test_one_broken_screen_does_not_stop_the_others(page: Page, problems: list[str]) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate("""async () => {
      const { watchJob } = await import("/app/js/job.js");
      watchJob(() => { throw new Error("broken"); });
    }""")
    page.evaluate(WATCH, "a")
    server.answer(_job(done=0))
    server.answer(_job(done=0))
    page.clock.run_for(500)
    server.answer(_job("done", done=1))
    assert _seen(page) == ["running 0", "done 1"]
    assert problems
    assert all("broken" in problem for problem in problems)
    problems.clear()


def test_starting_and_stopping_a_job(page: Page, problems: list[str]) -> None:
    server = _Jobs(page)
    page.route("**/api/libraries/7/update", lambda route: route.fulfill(status=202, json=_job()))
    page.route("**/api/job/1/stop", lambda route: route.fulfill(json=_job("stopping")))
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    server.answer(None)
    server.asks_no_more()
    start = """async (path) => {
      const { startJob } = await import("/app/js/job.js");
      return startJob(path).catch((error) => error.code);
    }"""
    assert page.evaluate(start, "/api/libraries/7/update") == _job()
    server.answer(_job())  # at once
    stop = "async (id) => (await import('/app/js/job.js')).stopJob(id).catch((e) => e.message)"
    assert page.evaluate(stop, 1) == _job("stopping")
    server.answer(_job("stopping"))
    page.clock.run_for(500)
    server.answer(_job("stopped"))
    server.asks_no_more()
    assert _seen(page) == [None, "running 0", "stopping 0", "stopped 0"]
    # Refused, because another tab has started one: that one is followed.
    page.unroute("**/api/libraries/7/update")
    busy = {"error": {"code": "busy", "message": jobs.BUSY}}
    page.route("**/api/libraries/7/update", lambda route: route.fulfill(status=409, json=busy))
    assert page.evaluate(start, "/api/libraries/7/update") == "busy"
    server.answer(_job(job_id=2))
    page.unroute("**/api/job/1/stop")
    assert page.evaluate(stop, 1) == routes_jobs.CANT_STOP  # from the real Culler
    server.answer(_job("done", job_id=2))
    assert _seen(page)[4:] == ["running 0", "done 0"]
    _only_failed_requests(problems)


# --- Addresses ---------------------------------------------------------------------------


def test_addresses(page: Page) -> None:
    _open(page, "copies")
    page.evaluate("""async () => {
      const { onRoute } = await import("/app/js/router.js");
      window.routes = [];
      window.stopRoutes = onRoute((name) => { window.routes.push(name); });
    }""")
    go = "async (name) => (await import('/app/js/router.js')).go(name)"
    routes = "window.routes"
    assert page.evaluate(routes) == ["copies"]  # where the page is now
    page.evaluate(go, "holding")
    expect(page.get_by_role("heading", level=1)).to_have_text("Holding area")
    assert page.url.endswith("/#/holding")
    page.get_by_role("link", name="Soft").click()
    expect(page.get_by_role("heading", level=1)).to_have_text("Soft")
    page.go_back()
    expect(page.get_by_role("heading", level=1)).to_have_text("Holding area")
    assert page.evaluate(routes) == ["copies", "holding", "soft", "holding"]
    page.evaluate(go, "holding")  # already there: shown again
    page.evaluate("location.hash = '#/nothing'")
    expect(page.get_by_role("heading", level=1)).to_have_text("Home")
    assert page.evaluate(routes)[4:] == ["holding", "home"]
    page.evaluate("window.stopRoutes()")
    page.evaluate(go, "soft")
    expect(page.get_by_role("heading", level=1)).to_have_text("Soft")
    assert len(page.evaluate(routes)) == 6


# --- Buttons that do something -----------------------------------------------------------

# A button that sends a mark each time it is clicked, and opens a dialog that can do it too.
BUTTON: Final = """async (then) => {
  const { el } = await import("/app/js/dom.js");
  const { post } = await import("/app/js/api.js");
  const { setScreen } = await import("/app/js/shell.js");
  const ui = await import("/app/js/ui.js");
  const keep = async () => {
    await post("/api/photos/mark", {});
    if (then === "toast") ui.toast("Kept 2042");
    if (then === "break") throw new Error("broken");
    if (then === "dialog") ui.openDialog({ title: "Next", body: "", actions: [{ label: "OK" }] });
    if (then === "redraw") setScreen(el("h1", {}, "Next"));
  };
  const button = (label) =>
    el("button", { class: "btn", type: "button", onclick: ui.oneAtATime(keep) }, label);
  setScreen(el("h1", {}, "Now"), button("Keep"), button("Other"));
  window.ask = () => ui.openDialog({ title: "Sure?", body: "", actions: [
    { label: "Yes", kind: "primary", onClick: keep }] });
}"""


class _Marks:
    """Holds every mark back until the test answers it."""

    def __init__(self, page: Page) -> None:
        self.waiting: list[Route] = []
        page.route("**/api/photos/mark", lambda route: self.waiting.append(route))


@pytest.mark.parametrize("how", ["mouse", "keyboard"])
def test_two_quick_clicks_send_one_request(page: Page, how: str) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(BUTTON, "toast")
    keep = page.get_by_role("button", name="Keep")
    if how == "mouse":
        keep.dblclick()
    else:
        keep.focus()
        page.keyboard.press("Enter")
        page.keyboard.press("Enter")
    _round_trip(page)
    assert len(marks.waiting) == 1
    expect(keep).to_be_disabled()
    expect(page.get_by_role("button", name="Other")).to_be_enabled()
    marks.waiting.pop().fulfill(json={"changed": 1})
    expect(keep).to_be_enabled()
    expect(keep).to_be_focused()
    expect(page.locator(".toast")).to_have_text("Kept 2042")
    keep.click()
    _until(page, lambda: len(marks.waiting) == 1)  # and again, when the first is through


def test_the_button_comes_back_after_an_error(page: Page, problems: list[str]) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(BUTTON, "break")
    keep = page.get_by_role("button", name="Keep")
    keep.click()
    _until(page, lambda: len(marks.waiting) == 1)
    busy = {"error": {"code": "busy", "message": jobs.BUSY}}
    marks.waiting.pop().fulfill(status=409, json=busy)
    expect(page.locator(".toast")).to_have_text(jobs.BUSY)  # said without any more code
    expect(keep).to_be_enabled()
    _only_failed_requests(problems)
    # A mistake in our own code isn't hidden, but the button comes back too.
    keep.click()
    _until(page, lambda: len(marks.waiting) == 1)
    marks.waiting.pop().fulfill(json={})
    expect(keep).to_be_enabled()
    _until(page, lambda: bool(problems))
    assert problems == ["page: broken"]
    problems.clear()


def test_a_dialogs_button_sends_one_request_too(page: Page, problems: list[str]) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(BUTTON, "")
    page.evaluate("window.ask()")
    yes = page.get_by_role("dialog").get_by_role("button", name="Yes")
    yes.dblclick()
    _round_trip(page)
    assert len(marks.waiting) == 1
    marks.waiting.pop().fulfill(status=500, json={})
    expect(yes).to_be_enabled()
    expect(page.locator("dialog .toast")).to_have_text(errors.UNEXPECTED)
    _only_failed_requests(problems)


@pytest.mark.parametrize(("then", "focused"), [("dialog", "Keep"), ("redraw", "Next")])
def test_the_focus_is_not_lost_while_a_button_works(page: Page, then: str, focused: str) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(BUTTON, then)
    page.get_by_role("button", name="Keep").press("Enter")
    _until(page, lambda: len(marks.waiting) == 1)
    marks.waiting.pop().fulfill(json={})
    expect(page.get_by_role("heading", name="Next")).to_be_visible()
    if then == "dialog":
        page.keyboard.press("Escape")
        expect(page.get_by_role("dialog")).to_have_count(0)
    expect(page.locator(":focus")).to_have_text(focused)


# --- Pictures to look at -----------------------------------------------------------------


def test_screenshots_of_the_notices(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page)
    old = {"error": {"code": "old_page", "message": guard.OLD_PAGE}}
    page.route("**/api/preferences", lambda route: route.fulfill(status=403, json=old))
    _call(page, "put", "/api/preferences", {"theme": "system"})
    _says(page, guard.OLD_PAGE)
    shoot(page, "old-page")
    page.keyboard.press("Tab")
    shoot(page, "old-page-focus")
    page.reload()
    expect(page.get_by_role("navigation")).to_be_visible()
    _refuse_everything(page)
    _call(page, "get", "/api/job")
    _says(page, GONE)
    shoot(page, "gone")
    page.unroute("**/*")
    page.clock.run_for(3000)
    _says(page, BACK)
    shoot(page, "back")
    _only_failed_requests(problems)
