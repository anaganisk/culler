"""The test harness itself: no tab can send Empty to a real Culler, and the in-process server
sends what it empties to a Trash that is a folder under tmp_path."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page

from culler.safety.checks import HOLDING_DIR
from tests.browser.conftest import EMPTY_SENT, new_tab
from tests.browser.helpers import ended_job
from tests.browser.inproc import InProcess, serve_in_process
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest
from tests.test_safety_holding import FakeTrash

pytestmark = pytest.mark.browser

FOLDER: Final = "bursts/fuji"  # three photos, each a JPEG and a RAF

# A POST as the page makes it, with the launch token: its JSON, or the refusal's.
POST: Final = """async ([path, body]) => {
  const api = await import("/app/js/api.js");
  try {
    return await api.post(path, body);
  } catch (error) {
    return { status: error.status, code: error.code, message: error.message };
  }
}"""

SEND: Final = """async (path) => {
  try {
    return (await fetch(path, { method: "POST" })).status;
  } catch (error) {
    return error.name;
  }
}"""


def test_a_tab_never_sends_empty_to_a_real_culler(page: Page, problems: list[str]) -> None:
    page.goto("/")
    assert page.evaluate(SEND, "/api/batches/1/empty") == "TypeError"
    assert page.evaluate(SEND, "/api/batches/1/empty?x=1") == "TypeError"
    assert page.evaluate(SEND, "/api/batches/1/put-back") == 403  # no token: refused there
    assert [p for p in problems if p == EMPTY_SENT] == [EMPTY_SENT, EMPTY_SENT]
    others = [p for p in problems if p != EMPTY_SENT]
    failed = [p for p in others if p.startswith("console: Failed to load resource")]
    assert len(failed) == 3, others  # the two that never left, and the 403
    assert len(others) == len(failed), others
    problems.clear()


# Text that would bypass the Empty guard, split so that this file doesn't match itself.
CONTEXT: Final = "new_" + "context("
PAGE: Final = "new_" + "page("
DIRECT: Final = re.compile(r"\.request\.(post|fetch)" + r"\(")
# Python's own HTTP clients reach the server without a tab, so past the guard too.
CLIENT: Final = re.compile(
    r"\b(htt" + r"px|urllib\." + r"request|from urllib import [\w, ]*\b" + r"request"
    r"|http\." + r"client|from http import [\w, ]*\b" + r"client)\b"
)
# Empty, as a word or a path; not Playwright's to_be_empty, which test_shell.py uses beside its
# own urllib request (a PUT of the theme).
MENTIONS_EMPTY: Final = re.compile(r"\bempty", re.IGNORECASE)
# The one tab made elsewhere than new_tab: the time-format tests, in another time zone. It
# never sends anything but GETs to the shared Culler.
MADE_ELSEWHERE: Final = {"test_web_units.py": 1}


@pytest.mark.parametrize(
    "line",
    [
        "import htt" + "px",
        "import urllib." + "request",
        "from urllib import " + "request",
        "import http." + "client",
        "from http import " + "client",
    ],
)
def test_the_scan_knows_the_clients(line: str) -> None:
    assert CLIENT.search(line), line


def test_no_test_bypasses_the_empty_guard() -> None:
    """Every tab comes from new_tab, which refuses Empty, and no test sends a POST past the
    page, or through a Python HTTP client, in a file that speaks of Empty."""
    here = Path(__file__).parent
    found: dict[str, int] = {}
    direct: list[str] = []
    clients: list[str] = []
    for path in sorted(here.glob("*.py")):
        if path.name == "conftest.py":
            continue
        text = path.read_text(encoding="utf-8")
        made = text.count(CONTEXT)
        if made:
            found[path.name] = made
        assert text.count(PAGE) == made, path.name  # a page only from a context made there
        if MENTIONS_EMPTY.search(text) and DIRECT.search(text):
            direct.append(path.name)
        if MENTIONS_EMPTY.search(text) and CLIENT.search(text):
            clients.append(path.name)
    assert found == MADE_ELSEWHERE
    assert direct == []
    assert clients == []


def _bytes(folder: Path) -> dict[str, bytes]:
    """Every file under `folder` but the Holding area, with what is in it."""
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in folder.rglob("*")
        if p.is_file() and HOLDING_DIR not in p.relative_to(folder).parts
    }


class Driver:
    """The removal API of one in-process Culler, through a tab that may send Empty."""

    def __init__(self, server: InProcess, page: Page, root: Path) -> None:
        self.server = server
        self.page = page
        self.root = root

    def post(self, path: str, body: object = None) -> Any:
        assert_in_temp(self.root)
        return self.page.evaluate(POST, [path, body])

    def get(self, path: str) -> Any:
        return self.page.request.get(path).json()

    def ended(self, started: Any, kind: str) -> Any:
        assert started.get("kind") == kind, started
        ended_job(self.server.jobs)
        job = self.get("/api/job")["job"]
        assert (job["id"], job["state"], job["error"]) == (started["id"], "done", None), job
        return job["result"]


def _held_and_emptied(
    tmp_path: Path, chromium: Browser, problems: list[str], library: Manifest, permanent: bool
) -> tuple[FakeTrash, list[Path], Path, dict[str, bytes]]:
    """Copies three photos into tmp_path, sets two aside, moves them to the Holding area and
    empties it. The Trash, the held files, the library and its other files as they were."""
    root = tmp_path.resolve()
    assert_in_temp(root)
    photos = root / "Photos"
    shutil.copytree(Path(library.root) / FOLDER, photos / FOLDER)
    trash = FakeTrash(root / "bin")
    with (
        serve_in_process(root, trash) as server,
        new_tab(chromium, server.address, problems, allow_empty=True) as page,
    ):
        page.goto("/")
        app = Driver(server, page, root)
        library_id = app.post("/api/libraries", {"path": str(photos)})["id"]
        app.ended(app.post(f"/api/libraries/{library_id}/update"), "update")
        listed = app.get(f"/api/libraries/{library_id}/photos?limit=120")["photos"]
        assert len(listed) == 3
        two = [photo["id"] for photo in listed[:2]]
        assert app.post("/api/photos/mark", {"photo_ids": two, "mark": "set_aside"}) == {
            "changed": 2
        }
        others = _bytes(photos)
        plan = app.post(f"/api/libraries/{library_id}/plan", {"photo_ids": two})
        assert plan["photo_count"] == 2, plan
        confirmed = app.post(f"/api/plans/{plan['id']}/confirm", {"typed_count": 2})
        batch = app.ended(confirmed, "move")["batch_id"]
        held = sorted(p for p in (photos / HOLDING_DIR).rglob("*") if p.is_file())
        assert len(held) == 4  # two JPEGs and their RAFs
        [row] = app.get(f"/api/libraries/{library_id}/holding")["batches"]
        body = {
            "typed": "empty",
            "photo_count": row["photo_count"],
            "contents": row["contents"],
            "permanent": permanent,
        }
        result = app.ended(app.post(f"/api/batches/{batch}/empty", body), "empty")
        assert sorted(result["emptied"]) == sorted(two)
        assert result["refused"] == []
    assert problems == []
    return trash, held, photos, others


def test_the_in_process_server_uses_the_fake_trash(
    tmp_path: Path, chromium: Browser, problems: list[str], synthetic_library: Manifest
) -> None:
    trash, held, photos, before = _held_and_emptied(
        tmp_path, chromium, problems, synthetic_library, permanent=False
    )
    assert sorted(p.resolve() for p in trash.paths) == held
    for path in held:
        assert_in_temp(path)
        assert path.is_relative_to(photos / HOLDING_DIR)
        assert not path.exists()
    binned = sorted(p.name.split("-", 1)[1] for p in trash.bin.iterdir())  # "{n}-{name}"
    assert binned == sorted(p.name for p in held)
    assert_in_temp(trash.bin)
    left = _bytes(photos)
    assert len(left) == 2
    assert all(before[rel] == data for rel, data in left.items())


def test_the_in_process_server_deletes_permanently_without_the_trash(
    tmp_path: Path, chromium: Browser, problems: list[str], synthetic_library: Manifest
) -> None:
    trash, held, photos, before = _held_and_emptied(
        tmp_path, chromium, problems, synthetic_library, permanent=True
    )
    assert trash.paths == []
    assert list(trash.bin.iterdir()) == []
    for path in held:
        assert_in_temp(path)
        assert not path.exists()
    left = _bytes(photos)
    assert len(left) == 2
    assert all(before[rel] == data for rel, data in left.items())
