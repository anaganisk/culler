"""Talking to the server: requests, the running job, addresses, and the full-page notices."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Locator, Page, Request, Route, expect

from culler.server import errors, folders, guard, jobs, routes_jobs, routes_remove
from tests.browser.conftest import new_tab, running_culler, shell_only
from tests.browser.helpers import only_failed_requests, round_trip, until
from tests.browser.shots import shoot
from tests.test_server_run import _free_port

pytestmark = pytest.mark.browser


@pytest.fixture(autouse=True)
def _shell_only(page: Page) -> None:
    shell_only(page)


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


def _pass_time(page: Page, true: Callable[[], bool]) -> None:
    """Time goes by until it happens. After a request that failed, the test can't know when the
    page has heard of that and set its timer, so one jump ahead could come too early."""

    def happened() -> bool:
        page.clock.run_for(100)
        return true()

    until(page, happened)


def _stop_the_clock(page: Page, screen: str = "home") -> None:
    """Time in the page moves only when a test says so."""
    start = datetime(2026, 1, 1, tzinfo=UTC)
    page.clock.install(time=start)
    _open(page, screen)
    page.clock.pause_at(start + timedelta(hours=1))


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
    assert _call(page, "get", "/api/job")["job"] is None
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
    only_failed_requests(problems)


def test_every_request_stays_at_its_address(page: Page, problems: list[str]) -> None:
    """The CSP is the other lock: it stops a request to another address too, so the two tests
    below pass with either of them."""
    _open(page)
    options = page.evaluate("""async () => {
      const api = await import("/app/js/api.js");
      const real = window.fetch;
      const seen = [];
      window.fetch = (path, options) => {
        seen.push([path, options?.mode, options?.redirect]);
        return real(path, options);
      };
      await api.get("/api/job");
      await api.put("/api/preferences", { theme: "system" });
      await api.post("/api/piles/1/keep-pick", {}).catch(() => {});
      await api.isRunning();
      return seen;
    }""")
    paths = ["/api/job", "/api/preferences", "/api/piles/1/keep-pick", "/api/status"]
    assert options == [[path, "same-origin", "error"] for path in paths]
    only_failed_requests(problems)  # the pile that isn't there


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
    round_trip(page)
    expect(_notice(page)).to_have_count(0)  # a refusal never replaces the page
    expect(page.get_by_role("navigation")).to_be_visible()
    only_failed_requests(problems)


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
        only_failed_requests(problems)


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
    only_failed_requests(problems)


@pytest.mark.parametrize("failures", [1, 2])
def test_a_short_interruption(page: Page, problems: list[str], failures: int) -> None:
    """One look more, a second later, before the page goes."""
    _stop_the_clock(page)
    asked = _refuse_everything(page, failures)
    page.evaluate("""async () => {
      const { get } = await import("/app/js/api.js");
      get("/api/libraries").catch((error) => { window.code = error.code; });
    }""")
    until(page, lambda: len(asked) >= 2)
    round_trip(page)
    if failures == 2:
        assert asked == ["GET libraries", "GET status"]
        page.clock.run_for(900)
        round_trip(page)
        assert len(asked) == 2
    _pass_time(page, lambda: page.evaluate("window.code") is not None)
    assert page.evaluate("window.code") == "no_answer"
    expect(_notice(page)).to_have_count(0)
    assert asked == ["GET libraries", *["GET status"] * failures]
    only_failed_requests(problems)


def test_one_look_for_all_that_fail_together(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page)
    asked = _refuse_everything(page)
    page.evaluate("""async () => {
      const { get } = await import("/app/js/api.js");
      window.codes = [];
      for (let i = 0; i < 3; i += 1) get("/api/job").catch((e) => { window.codes.push(e.code); });
    }""")
    _pass_time(page, lambda: page.evaluate("window.codes.length") == 3)
    assert page.evaluate("window.codes") == ["gone"] * 3
    assert sorted(asked) == ["GET job"] * 3 + ["GET status"] * 2
    only_failed_requests(problems)


@pytest.mark.parametrize("failures", [1, 2])
def test_no_answer_because_another_run_has_started(
    page: Page, problems: list[str], failures: int
) -> None:
    """Culler was quit and started again: it answers, but this page is of no use any more."""
    _stop_the_clock(page)
    asked = _refuse_everything(page, failures)
    newer = {"version": "1", "run": "another", "job": None}

    def status(route: Route) -> None:
        if len(asked) < failures:
            route.fallback()
        else:
            asked.append("GET status")
            route.fulfill(json=newer)

    page.route("**/api/status", status)
    page.evaluate(LOSE, ["post", "/api/photos/mark", {}])
    _pass_time(page, lambda: _notice(page).count() == 1)
    assert page.evaluate("window.ended") == [403, "old_page", guard.OLD_PAGE]
    _says(page, guard.OLD_PAGE)
    assert asked == ["POST mark", *["GET status"] * failures]
    only_failed_requests(problems)


# --- The two notices ---------------------------------------------------------------------

DIALOG_AND_TOAST: Final = """async () => {
  const { openDialog, toast } = await import("/app/js/ui.js");
  openDialog({ title: "Choose a folder", body: "One.", actions: [{ label: "Cancel" }] });
  toast("Kept 2042");
}"""


def _refuse_everything(page: Page, times: int | None = None) -> list[str]:
    """Culler looks quit, for good or for so many requests. Returns the requests since then,
    as they come."""
    asked: list[str] = []

    def refuse(route: Route) -> None:
        name = route.request.url.rpartition("/")[2]
        if name != "preferences":  # that is `round_trip`
            asked.append(f"{route.request.method} {name}")
        if times is not None and len(asked) > times:
            route.continue_()
        else:
            route.abort("connectionrefused")

    page.route("**/*", refuse)
    return asked


LOSE: Final = """async ([method, ...args]) => {
  const api = await import("/app/js/api.js");
  api[method](...args).catch(({ status, code, message }) => {
    window.ended = [status, code, message];
  });
}"""


def _lose(page: Page, asked: list[str], *args: object) -> None:
    """A request that nobody answers. The clock must stand still."""
    page.evaluate(LOSE, list(args))
    _pass_time(page, lambda: _notice(page).count() == 1)
    assert page.evaluate("window.ended") == [0, "gone", GONE]


def test_a_notice_replaces_everything(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page, "copies")
    page.evaluate(DIALOG_AND_TOAST)
    expect(page.get_by_role("dialog")).to_be_visible()
    asked = _refuse_everything(page)
    _lose(page, asked, "post", "/api/photos/mark", {})
    _says(page, GONE)
    expect(page.get_by_role("button")).to_have_count(0)  # reloading now would only fail
    # Nothing that was under way brings anything back, or asks Culler for more.
    assert asked == ["POST mark", "GET status", "GET status"]
    assert _call(page, "get", "/api/job")["code"] == "gone"
    assert asked == ["POST mark", "GET status", "GET status"]
    page.evaluate(DIALOG_AND_TOAST)
    page.evaluate("async () => (await import('/app/js/live.js')).announce('Kept 1')")
    page.evaluate("async () => (await import('/app/js/router.js')).go('home')")
    page.go_back()
    _says(page, GONE)
    expect(page).to_have_title("Culler")
    only_failed_requests(problems)


def test_the_gone_notice_notices_culler_is_back(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page)
    asked = _refuse_everything(page)
    _lose(page, asked, "get", "/api/job")
    _says(page, GONE)
    asked.clear()
    for times in (1, 2, 3):
        page.clock.run_for(2500)
        round_trip(page)
        assert len(asked) == times - 1  # no more than once every three seconds or so
        _pass_time(page, lambda times=times: len(asked) == times)  # type: ignore[misc]
    assert asked == ["GET status"] * 3
    _hide(page, True)
    page.clock.run_for(9000)
    round_trip(page)
    assert len(asked) == 3  # nobody is looking
    _hide(page, False)
    page.unroute("**/*")
    _pass_time(page, lambda: page.get_by_role("button", name="Reload").count() == 1)
    _says(page, BACK)
    sent: list[str] = []
    page.on("request", lambda request: sent.append(request.url.rpartition("/")[2]))
    page.clock.run_for(9000)
    round_trip(page)
    assert sent == ["preferences"]  # it knows enough
    only_failed_requests(problems)


def test_a_tab_from_an_earlier_run(chromium: Browser, tmp_path: Path, problems: list[str]) -> None:
    """A real Culler that is stopped and started again: one tab notices that it is gone,
    one saves something when the new one runs, and one only follows the job."""
    port = _free_port()
    address = f"http://127.0.0.1:{port}"
    with (
        new_tab(chromium, address, problems) as quit_tab,
        new_tab(chromium, address, problems) as old_tab,
        new_tab(chromium, address, problems) as watching_tab,
    ):
        for tab in (quit_tab, old_tab, watching_tab):
            shell_only(tab)
        with running_culler(tmp_path, port):
            for tab in (quit_tab, old_tab, watching_tab):
                _open(tab, "copies")
                tab.evaluate(DIALOG_AND_TOAST)
                tab.keyboard.press("Escape")
        quit_tab.get_by_role("button", name="Dark theme").click()
        expect(_notice(quit_tab)).to_be_visible()
        _says(quit_tab, GONE)
        with running_culler(tmp_path, port):
            # The jobs of the new run are none of this page's business.
            watching_tab.evaluate(WATCH, "a")
            expect(_notice(watching_tab)).to_be_visible()
            _says(watching_tab, guard.OLD_PAGE)
            assert _seen(watching_tab) == []
            assert _call(watching_tab, "get", "/api/job") == _error(403, "old_page", guard.OLD_PAGE)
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
    only_failed_requests(problems)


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
        self.failed = 0  # requests that broke off (abort), as the page has seen them
        page.on("requestfailed", self._broke)
        page.route("**/api/job", self._ask)

    def _broke(self, request: Request) -> None:
        if request.url.endswith("/api/job"):
            self.failed += 1

    def _ask(self, route: Route) -> None:
        self.asked += 1
        self.waiting.append(route)

    def answer(self, job: dict[str, object] | None = None, *, status: int = 200) -> None:
        """Waits for the page to ask, and answers."""
        until(self.page, lambda: bool(self.waiting))
        assert len(self.waiting) == 1  # one request at a time
        with self.page.expect_response("**/api/job"):
            self.waiting.pop().fulfill(status=status, json={"job": job})
        round_trip(self.page)  # the page has read it

    def asks_no_more(self) -> None:
        asked = self.asked
        self.page.clock.run_for(5000)
        round_trip(self.page)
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
        round_trip(page)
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
    until(page, lambda: len(server.waiting) == 1)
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
    round_trip(page)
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
    until(page, lambda: len(server.waiting) == 1)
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
    until(page, lambda: len(server.waiting) == 1)
    server.asks_no_more()
    _hide(page, True)
    _hide(page, False)
    page.clock.run_for(4900)
    round_trip(page)
    assert server.asked == 1
    server.answer(_job(done=1))
    assert _seen(page) == ["running 1"]


def test_a_poll_is_given_up_after_ten_seconds(page: Page, problems: list[str]) -> None:
    """That is a failed poll like any other. Culler isn't gone: something took the request, so
    there is no need to look."""
    looks: list[Route] = []
    page.route("**/api/status", lambda route: looks.append(route))
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    until(page, lambda: len(server.waiting) == 1)
    with page.expect_event("requestfailed"):
        page.clock.run_for(10_000)
    server.waiting.clear()
    round_trip(page)
    expect(_notice(page)).to_have_count(0)
    page.clock.run_for(500)
    server.answer(_job(done=1))
    assert _seen(page) == ["running 1"]
    assert looks == []
    assert problems == []


def test_only_looking_has_a_time_limit(page: Page) -> None:
    """A change is never given up: Culler may be at it, and it would look as if it wasn't."""
    marks = _Marks(page)
    held: list[Route] = []
    page.route("**/api/status", lambda route: held.append(route))
    _stop_the_clock(page)
    page.evaluate("""async () => {
      const { isRunning, post } = await import("/app/js/api.js");
      window.ends = {};
      isRunning().then((answer) => { window.ends.look = answer; });
      post("/api/photos/mark", {}).then((answer) => { window.ends.change = answer; });
    }""")
    until(page, lambda: len(marks.waiting) == len(held) == 1)
    page.clock.run_for(60_000)
    round_trip(page)
    assert page.evaluate("window.ends") == {"look": False}
    marks.waiting.pop().fulfill(json={"changed": 1})
    until(page, lambda: page.evaluate("window.ends.change") == {"changed": 1})


def test_a_failed_poll_is_not_the_end(page: Page, problems: list[str]) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    server.answer(status=500)  # the very first one
    page.clock.run_for(500)
    server.answer(_job(done=1))
    page.clock.run_for(500)
    until(page, lambda: len(server.waiting) == 1)
    server.waiting.pop().abort()  # Culler itself still answers
    until(page, lambda: server.failed == 1)  # the page has handled it before the clock moves
    round_trip(page)
    page.clock.run_for(500)
    server.answer(_job("done", done=2))
    assert _seen(page) == ["running 1", "done 2"]
    only_failed_requests(problems)


def test_after_many_failures_it_asks_less_often(page: Page, problems: list[str]) -> None:
    server = _Jobs(page)
    _stop_the_clock(page)
    page.evaluate(WATCH, "a")
    server.answer(_job(done=1))
    page.clock.run_for(500)
    for wait in (500, 1000, 2000, 4000, 8000, 8000):
        server.answer(status=500)
        page.clock.run_for(wait - 1)
        round_trip(page)
        assert server.waiting == [], wait
        page.clock.run_for(1)
    server.answer(_job(done=2))
    page.clock.run_for(500)  # as before
    server.answer(status=500)
    page.clock.run_for(500)
    server.answer(status=500)
    _hide(page, True)
    _hide(page, False)  # somebody looks: at once
    server.answer(_job("done", done=3))
    assert _seen(page) == ["running 1", "running 2", "done 3"]
    only_failed_requests(problems)


def test_watching_ends_when_culler_is_gone(page: Page, problems: list[str]) -> None:
    _stop_the_clock(page)
    page.evaluate("async () => { await import('/app/js/job.js'); }")
    asked = _refuse_everything(page)
    page.evaluate(WATCH, "a")
    _pass_time(page, lambda: _notice(page).count() == 1)
    _says(page, GONE)
    page.clock.run_for(2000)
    round_trip(page)
    assert asked == ["GET job", "GET status", "GET status"]
    assert _seen(page) == []
    only_failed_requests(problems)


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
    only_failed_requests(problems)


# --- Addresses ---------------------------------------------------------------------------


def test_home_at_the_bare_address_is_already_open(page: Page) -> None:
    page.goto("/")
    expect(page.get_by_role("heading", level=1)).to_have_text("Home")
    found = page.evaluate("""async () => {
      const { go, onRoute } = await import("/app/js/router.js");
      const shown = [];
      onRoute((name) => { shown.push(name); });
      const before = history.length;
      go("home");
      await new Promise((done) => { setTimeout(done, 50); });
      return [shown, history.length - before, location.hash];
    }""")
    assert found == [["home", "home"], 0, ""]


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
    round_trip(page)
    assert len(marks.waiting) == 1
    expect(keep).to_be_disabled()
    expect(page.get_by_role("button", name="Other")).to_be_enabled()
    marks.waiting.pop().fulfill(json={"changed": 1})
    expect(keep).to_be_enabled()
    expect(keep).to_be_focused()
    expect(page.locator(".toast")).to_have_text("Kept 2042")
    page.keyboard.press("Enter")
    until(page, lambda: len(marks.waiting) == 1)  # and again, when the first is through


def _instant_marks(page: Page) -> list[str]:
    """Every mark is answered at once. Returns them, as they come."""
    marks: list[str] = []

    def answer(route: Route) -> None:
        marks.append(route.request.method)
        route.fulfill(json={"changed": 1})

    page.route("**/api/photos/mark", answer)
    return marks


def _clicks(page: Page, at: Locator, times: int, *, counted: bool, gap: int = 120) -> None:
    """Quick clicks with the gap a hand leaves. `counted`: the browser says which click of a
    double click each one is, as with a mouse. A touch screen may not."""
    box = at.bounding_box()
    assert box is not None
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    for i in range(times):
        if i:
            page.wait_for_timeout(gap)
        count = i + 1 if counted else 1
        page.mouse.down(click_count=count)
        page.mouse.up(click_count=count)


@pytest.mark.parametrize("counted", [True, False])
@pytest.mark.parametrize("times", [2, 3])
def test_a_double_click_is_one_press(page: Page, times: int, counted: bool) -> None:
    marks = _instant_marks(page)
    _open(page)
    page.evaluate(BUTTON, "toast")
    keep = page.get_by_role("button", name="Keep")
    _clicks(page, keep, times, counted=counted)
    round_trip(page)
    assert len(marks) == 1
    page.get_by_role("button", name="Other").click()  # another button, straight away
    until(page, lambda: len(marks) == 2)
    page.wait_for_timeout(600)
    _clicks(page, keep, 1, counted=True)  # later: a press of its own
    until(page, lambda: len(marks) == 3)


def test_a_click_that_never_reached_the_page_is_not_half_a_double(page: Page) -> None:
    """A click stopped before it reached anything (as Playwright does when what is under the
    pointer changed just then, before it clicks again) isn't the first of a double click: the
    next quick click on the same spot is a press of its own. Two quick real clicks still count
    as one (test_a_double_click_is_one_press)."""
    marks = _instant_marks(page)
    _open(page)
    page.evaluate(BUTTON, "toast")
    page.evaluate("""() => {
      const stopFirst = (event) => {
        window.removeEventListener("click", stopFirst, true);
        event.stopImmediatePropagation();
        event.preventDefault();
      };
      window.addEventListener("click", stopFirst, true);
    }""")
    keep = page.get_by_role("button", name="Keep")
    _clicks(page, keep, 1, counted=True)  # stopped on its way
    round_trip(page)
    assert marks == []
    _clicks(page, keep, 1, counted=True)  # 0 ms later, the same spot
    until(page, lambda: len(marks) == 1)
    _clicks(page, keep, 1, counted=False)  # and a quick real one after it is one press with it
    round_trip(page)
    assert len(marks) == 1


def test_a_slow_double_click_is_one_press_too(page: Page) -> None:
    """How slow one may be is a setting of the computer. The browser's count knows it."""
    marks = _instant_marks(page)
    _open(page)
    page.evaluate(BUTTON, "toast")
    _clicks(page, page.get_by_role("button", name="Keep"), 2, counted=True, gap=600)
    round_trip(page)
    assert len(marks) == 1


def test_a_double_click_never_confirms_what_it_opened(page: Page) -> None:
    marks = _instant_marks(page)
    _open(page)
    page.evaluate(BUTTON, "")
    page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const { setScreen } = await import("/app/js/shell.js");
      setScreen(el("button", { type: "button", id: "ask", onclick: window.ask }, "Ask"));
      window.ask();
      const { x, y } = document.querySelector("dialog .btn").getBoundingClientRect();
      (await import("/app/js/ui.js")).closeDialog();
      const { style } = document.getElementById("ask");
      Object.assign(style, { position: "fixed", left: `${x}px`, top: `${y}px` });
    }""")
    _clicks(page, page.get_by_role("button", name="Ask"), 2, counted=True)
    expect(page.get_by_role("dialog")).to_be_visible()
    round_trip(page)
    assert marks == []
    page.wait_for_timeout(600)
    page.get_by_role("button", name="Yes").click()
    until(page, lambda: len(marks) == 1)


@pytest.mark.parametrize(("apart", "presses"), [(0, 1), (30, 1), (60, 2)])
def test_two_taps_of_a_finger(
    culler_app: str, chromium: Browser, problems: list[str], apart: int, presses: int
) -> None:
    """A finger lands less exactly than a mouse, also on the button of a dialog that opened."""
    with new_tab(chromium, culler_app, problems, touch=True) as page:
        shell_only(page)
        marks = _instant_marks(page)
        _open(page)
        page.evaluate(BUTTON, "")
        box = page.get_by_role("button", name="Keep").bounding_box()
        assert box is not None
        page.evaluate("document.querySelector('main button').style.width = '200px'")
        x, y = box["x"] + 20, box["y"] + box["height"] / 2
        page.touchscreen.tap(x, y)
        page.wait_for_timeout(100)
        page.touchscreen.tap(x + apart, y)
        round_trip(page)
        assert len(marks) == presses
        page.wait_for_timeout(600)
        page.touchscreen.tap(x, y)
        until(page, lambda: len(marks) == presses + 1)
    assert problems == []


def test_two_clicks_of_a_mouse_apart(page: Page) -> None:
    """Only a finger gets the larger distance."""
    marks = _instant_marks(page)
    _open(page)
    page.evaluate(BUTTON, "")
    page.evaluate("document.querySelector('main button').style.width = '200px'")
    box = page.get_by_role("button", name="Keep").bounding_box()
    assert box is not None
    for apart in (20, 50):
        page.mouse.click(box["x"] + apart, box["y"] + 10)
        round_trip(page)
    until(page, lambda: len(marks) == 2)


def _hold(page: Page, key: str) -> None:
    for _ in range(12):
        page.keyboard.down(key)
        page.wait_for_timeout(15)
    page.keyboard.up(key)
    round_trip(page)


@pytest.mark.parametrize("key", ["Enter", "Space", "NumpadEnter"])
def test_a_held_key_is_one_press(page: Page, key: str) -> None:
    marks = _instant_marks(page)
    _open(page)
    page.evaluate(BUTTON, "toast")
    page.get_by_role("button", name="Keep").focus()
    _hold(page, key)
    assert len(marks) == 1
    for _ in range(2):
        expect(page.get_by_role("button", name="Keep")).to_be_enabled()  # the one before is through
        page.keyboard.press(key)
        round_trip(page)
    until(page, lambda: len(marks) == 3)


@pytest.mark.parametrize("key", ["Enter", "Space"])
@pytest.mark.parametrize("opens", ["at once", "late"])
def test_a_held_key_never_confirms_a_dialog(page: Page, key: str, opens: str) -> None:
    marks = _instant_marks(page)
    _open(page)
    page.evaluate(BUTTON, "")
    page.evaluate(
        """async (opens) => {
          const { el } = await import("/app/js/dom.js");
          const { setScreen } = await import("/app/js/shell.js");
          const button = el("button", { type: "button" }, "Ask");
          if (opens === "at once") button.onclick = window.ask;
          // While the key is down, whatever opened it.
          else button.onkeydown = ({ repeat }) => { if (!repeat) setTimeout(window.ask, 50); };
          setScreen(button);
          button.focus();
        }""",
        opens,
    )
    _hold(page, key)
    expect(page.get_by_role("dialog", name="Sure?")).to_be_visible()
    assert marks == []
    page.keyboard.press(key)  # a press of its own
    until(page, lambda: len(marks) == 1)
    round_trip(page)
    assert len(marks) == 1


def test_a_held_key_still_works_in_a_text_field(page: Page) -> None:
    _open(page)
    page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const { setScreen } = await import("/app/js/shell.js");
      setScreen(el("input", { id: "name", "aria-label": "Name" }));
      document.getElementById("name").focus();
    }""")
    _hold(page, "Space")
    assert page.evaluate("document.getElementById('name').value") == " " * 12


@pytest.mark.parametrize("by", ["setScreen", "the screen itself"])
def test_a_button_drawn_again_stays_busy(page: Page, by: str) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const { post } = await import("/app/js/api.js");
      const { setScreen } = await import("/app/js/shell.js");
      const { oneAtATime } = await import("/app/js/ui.js");
      const keep = oneAtATime(() => post("/api/photos/mark", {}));
      window.draw = (by) => {
        const button = (id, onclick) => el("button", { id, type: "button", onclick }, id);
        const buttons = [button("Keep", oneAtATime(() => post("/api/photos/mark", {}))),
                         button("Other", keep)];
        if (by === "setScreen") setScreen(...buttons);
        else document.querySelector("main").replaceChildren(...buttons);
      };
      window.draw("setScreen");
    }""")
    keep = page.get_by_role("button", name="Keep")
    other = page.get_by_role("button", name="Other")
    keep.press("Enter")
    until(page, lambda: len(marks.waiting) == 1)
    page.evaluate("(by) => window.draw(by)", by)
    if by == "setScreen":
        expect(keep).to_be_disabled()
        expect(keep).to_be_focused()
    expect(other).to_be_enabled()
    keep.focus()
    page.keyboard.press("Enter")
    page.evaluate("document.getElementById('Keep').click()")
    round_trip(page)
    assert len(marks.waiting) == 1
    marks.waiting.pop().fulfill(json={})
    expect(keep).to_be_enabled()
    page.keyboard.press("Enter")
    until(page, lambda: len(marks.waiting) == 1)


# A dialog whose action sends a mark, says so, and closes it, as a screen would write it.
FIRST: Final = """async () => {
  const { post } = await import("/app/js/api.js");
  const { closeDialog, openDialog, toast } = await import("/app/js/ui.js");
  window.second = () => openDialog({ title: "Second", body: "", actions: [{ label: "OK" }] });
  openDialog({ title: "First", body: "", actions: [
    { label: "Cancel" },
    { label: "Yes", onClick: async () => {
      await post("/api/photos/mark", {});
      toast("Kept 2042");
      closeDialog();
    } },
  ] });
}"""


@pytest.mark.parametrize("focus", ["Yes", "page"])
def test_a_dialog_at_work_stays_open(page: Page, problems: list[str], focus: str) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(FIRST)
    dialog = page.get_by_role("dialog", name="First")
    cancel = dialog.get_by_role("button", name="Cancel")
    dialog.get_by_role("button", name="Yes").press("Enter")
    until(page, lambda: len(marks.waiting) == 1)
    expect(cancel).to_be_disabled()
    cancel.click(force=True)
    if focus == "page":
        page.evaluate("document.activeElement.blur()")
    for _ in range(3):  # Chromium closes a dialog at the second Escape, whatever the page says
        page.keyboard.press("Escape")
    page.evaluate("document.querySelector('dialog').requestClose()")  # what Back is on a phone
    round_trip(page)
    expect(dialog).to_be_visible()
    marks.waiting.pop().fulfill(status=500, json={})
    expect(cancel).to_be_enabled()
    expect(dialog).to_be_visible()  # it failed, and now it can be closed
    page.keyboard.press("Escape")
    expect(dialog).to_have_count(0)
    only_failed_requests(problems)


@pytest.mark.parametrize("focus", ["Yes", "Photos"])
def test_the_body_of_a_dialog_at_work_is_still(page: Page, focus: str) -> None:
    """Nobody can open another folder, say, while the one on screen is being added."""
    marks = _Marks(page)
    _open(page)
    page.evaluate("""async () => {
      const { el } = await import("/app/js/dom.js");
      const { post } = await import("/app/js/api.js");
      const { openDialog } = await import("/app/js/ui.js");
      window.opened = 0;
      const onclick = () => { window.opened += 1; };
      openDialog({
        title: "First",
        body: el("button", { type: "button", onclick }, "Photos"),
        actions: [{ label: "Yes", onClick: () => post("/api/photos/mark", {}) }],
      });
    }""")
    photos = page.get_by_role("button", name="Photos")
    box = photos.bounding_box()
    assert box is not None
    photos.focus()
    if focus == "Yes":
        page.get_by_role("button", name="Yes").press("Enter")
    else:  # a browser that doesn't focus a button that is clicked
        page.evaluate("document.querySelector('.dialog-actions button').click()")
    until(page, lambda: len(marks.waiting) == 1)
    page.mouse.click(box["x"] + 5, box["y"] + 5)
    for key in ("Enter", "Tab", "Enter", "Tab", "Enter") if focus == "Yes" else ("Enter",):
        page.keyboard.press(key)
    assert page.evaluate("window.opened") == 0
    if focus == "Yes":
        page.get_by_role("button", name="Yes").focus()
    marks.waiting.pop().fulfill(json={})
    expect(page.get_by_role("button", name="Yes")).to_be_enabled()
    expect(page.get_by_role("button", name=focus)).to_be_focused()
    photos.press("Enter")
    assert page.evaluate("window.opened") == 1


def test_an_action_closes_only_its_own_dialog(page: Page) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(FIRST)
    first = page.get_by_role("dialog", name="First")
    second = page.get_by_role("dialog", name="Second")
    first.get_by_role("button", name="Yes").click()
    until(page, lambda: len(marks.waiting) == 1)
    page.evaluate("window.second()")  # waits for its turn
    expect(first).to_be_visible()
    expect(second).to_have_count(0)
    marks.waiting.pop().fulfill(json={})
    expect(second).to_be_visible()
    round_trip(page)
    expect(first).to_have_count(0)
    expect(second).to_be_visible()
    second.get_by_role("button", name="OK").press("Enter")
    expect(page.get_by_role("dialog")).to_have_count(0)


@pytest.mark.parametrize("status", [200, 500])
def test_a_new_address_waits_for_a_dialog_at_work(
    page: Page, problems: list[str], status: int
) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(FIRST)
    dialog = page.get_by_role("dialog", name="First")
    dialog.get_by_role("button", name="Yes").click()
    until(page, lambda: len(marks.waiting) == 1)
    page.evaluate("location.hash = '#/copies'")
    heading = page.get_by_role("heading", level=1, include_hidden=True)
    expect(heading).to_have_text("Copies")
    expect(dialog).to_be_visible()
    marks.waiting.pop().fulfill(status=status, json={})
    expect(dialog).to_have_count(0)  # it belongs to the screen before
    expect(page.locator(".toast")).to_have_text("Kept 2042" if status == 200 else errors.UNEXPECTED)
    if status != 200:
        only_failed_requests(problems)


def test_the_button_comes_back_after_an_error(page: Page, problems: list[str]) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(BUTTON, "break")
    keep = page.get_by_role("button", name="Keep")
    keep.click()
    until(page, lambda: len(marks.waiting) == 1)
    busy = {"error": {"code": "busy", "message": jobs.BUSY}}
    marks.waiting.pop().fulfill(status=409, json=busy)
    expect(page.locator(".toast")).to_have_text(jobs.BUSY)  # said without any more code
    expect(keep).to_be_enabled()
    only_failed_requests(problems)
    # A mistake in our own code isn't hidden, but the button comes back too.
    keep.press("Enter")
    until(page, lambda: len(marks.waiting) == 1)
    marks.waiting.pop().fulfill(json={})
    expect(keep).to_be_enabled()
    until(page, lambda: bool(problems))
    assert problems == ["page: broken"]
    problems.clear()


def test_a_dialogs_button_sends_one_request_too(page: Page, problems: list[str]) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(BUTTON, "")
    page.evaluate("window.ask()")
    yes = page.get_by_role("dialog").get_by_role("button", name="Yes")
    yes.dblclick()
    round_trip(page)
    assert len(marks.waiting) == 1
    marks.waiting.pop().fulfill(status=500, json={})
    expect(yes).to_be_enabled()
    expect(page.locator("dialog .toast")).to_have_text(errors.UNEXPECTED)
    only_failed_requests(problems)


@pytest.mark.parametrize(("then", "focused"), [("dialog", "Keep"), ("redraw", "Next")])
def test_the_focus_is_not_lost_while_a_button_works(page: Page, then: str, focused: str) -> None:
    marks = _Marks(page)
    _open(page)
    page.evaluate(BUTTON, then)
    page.get_by_role("button", name="Keep").press("Enter")
    until(page, lambda: len(marks.waiting) == 1)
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
    _lose(page, _refuse_everything(page), "get", "/api/job")
    _says(page, GONE)
    shoot(page, "gone")
    page.unroute("**/*")
    _pass_time(page, lambda: page.get_by_role("button", name="Reload").count() == 1)
    _says(page, BACK)
    shoot(page, "back")
    only_failed_requests(problems)
