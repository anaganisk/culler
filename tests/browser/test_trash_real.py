"""Send to Trash with a real Culler: the in-process one (inproc.py), whose Trash is a folder
under tmp_path (FakeTrash), on a copy of part of the synthetic library. The only tabs here that
may send Empty are those on that server (H14, H15). The made-up server (hold_world.py) is
checked against it."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

import pytest
from playwright.sync_api import Browser, Page, expect

from culler.safety.checks import HOLDING_DIR
from culler.server import routes_remove
from tests.browser.conftest import new_tab
from tests.browser.helpers import a_library, only_failed_requests
from tests.browser.hold_world import HoldWorld, a_batch, held_photo
from tests.browser.inproc import InProcess, serve_in_process
from tests.browser.test_copies_screen_real import _shape
from tests.browser.test_holding_real import _snapshot
from tests.fixtures import assert_in_temp
from tests.fixtures.library import Manifest
from tests.test_safety_holding import FakeTrash
from tests.test_server_jobs import _ended

pytestmark = pytest.mark.browser

Json = dict[str, Any]
FOLDER: Final = "bursts/fuji"  # three photos, each a JPEG and a RAF
NAME: Final = "Photos"
# A POST as the page makes it, with the launch token: its JSON, or the refusal's.
POST: Final = """async ([path, body]) => {
  const api = await import("/app/js/api.js");
  try {
    return await api.post(path, body);
  } catch (error) {
    return { status: error.status, code: error.code, message: error.message };
  }
}"""
STATUS: Final = "async (path) => (await fetch(path)).status"


@dataclass
class Held:
    """A Culler in this process with two photos of its library in the Holding area."""

    server: InProcess
    page: Page  # a tab on it that may send Empty
    trash: FakeTrash
    folder: Path  # the library
    library_id: int
    photos: list[Json]  # the two, as /photos had them
    files: set[str]  # their files' paths in the library
    before: dict[str, tuple[int, int, str]]  # every file of the library, before the move
    batch_id: int
    batch: Path  # the batch's folder in the Holding area

    def post(self, path: str, body: object = None, page: Page | None = None) -> Any:
        assert_in_temp(self.folder)
        return (page or self.page).evaluate(POST, [path, body])

    def get(self, path: str) -> Any:
        return self.page.request.get(path).json()

    def ended(self, started: Json, kind: str) -> Json:
        """The job `started`, once it has ended: done, without an error."""
        assert started.get("kind") == kind, started
        _ended(self.server.jobs)
        job: Json = self.get("/api/job")["job"]
        assert (job["id"], job["state"], job["error"]) == (started["id"], "done", None), job
        return job

    def held_files(self) -> list[Path]:
        return sorted(p for p in self.batch.rglob("*") if p.is_file())


@pytest.fixture
def held(
    tmp_path: Path, chromium: Browser, problems: list[str], synthetic_library: Manifest
) -> Iterator[Held]:
    """Copies three photos into tmp_path, sets two aside and moves them through the API."""
    root = tmp_path.resolve()
    assert_in_temp(root)
    folder = root / NAME
    shutil.copytree(Path(synthetic_library.root) / FOLDER, folder / FOLDER)
    trash = FakeTrash(root / "bin")
    with (
        serve_in_process(root, trash) as server,
        new_tab(chromium, server.address, problems, allow_empty=True) as page,
    ):
        page.goto("/")
        library_id = page.evaluate(POST, ["/api/libraries", {"path": str(folder)}])["id"]
        started = page.evaluate(POST, [f"/api/libraries/{library_id}/update", None])
        assert started.get("kind") == "update", started
        _ended(server.jobs)
        photos = page.request.get(f"/api/libraries/{library_id}/photos?limit=120").json()
        listed = photos["photos"]
        assert len(listed) == 3
        two = listed[:2]
        ids = [photo["id"] for photo in two]
        files = {
            f["rel_path"]
            for photo in two
            for f in page.request.get(f"/api/photos/{photo['id']}").json()["files"]
        }
        before = _snapshot(folder)
        marked = page.evaluate(POST, ["/api/photos/mark", {"photo_ids": ids, "mark": "set_aside"}])
        assert marked == {"changed": 2}
        plan = page.evaluate(POST, [f"/api/libraries/{library_id}/plan", {"photo_ids": ids}])
        assert plan["photo_count"] == 2, plan
        confirmed = page.evaluate(POST, [f"/api/plans/{plan['id']}/confirm", {"typed_count": 2}])
        _ended(server.jobs)
        job = page.request.get("/api/job").json()["job"]
        assert (job["id"], job["state"]) == (confirmed["id"], "done"), job
        batch_id = job["result"]["batch_id"]
        [batch] = [p for p in (folder / HOLDING_DIR).iterdir() if p.is_dir()]
        assert_in_temp(batch)
        yield Held(server, page, trash, folder, library_id, two, files, before, batch_id, batch)
    assert problems == []


def _screen(app: Held, page: Page | None = None) -> Page:
    """The Holding area, with the batch on it."""
    tab = page or app.page
    tab.goto("/#/holding")
    expect(tab.locator("main .photo-tile")).to_have_count(2)
    return tab


def _others(app: Held) -> dict[str, tuple[int, int, str]]:
    """Every file of the library but the Holding area."""
    return _snapshot(app.folder, leave_out=app.folder / HOLDING_DIR)


def _gone_from_photos(app: Held, problems: list[str]) -> None:
    """The two photos are missing: in no list, and not found."""
    listed = app.get(f"/api/libraries/{app.library_id}/photos?limit=120")["photos"]
    assert {p["id"] for p in listed}.isdisjoint(p["id"] for p in app.photos)
    for photo in app.photos:
        assert app.page.evaluate(STATUS, f"/api/photos/{photo['id']}") == 404
    only_failed_requests(problems)  # the two 404s


def _send(page: Page, *, permanent: bool) -> None:
    page.locator("main .batch-row").get_by_role("button", name="Send to Trash").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Send 2 photos to the Trash?")
    if permanent:
        dialog.get_by_label("Delete them permanently instead").check()
    dialog.locator("input[type=text]").fill("empty")
    name = "Delete permanently" if permanent else "Send to Trash"
    dialog.get_by_role("button", name=name, exact=True).click()


def _empty_screen(page: Page) -> None:
    """Sketch Q: no batch left."""
    expect(page.locator("main .holding-grid h1")).to_have_text("The Holding area is empty")
    expect(page.locator("main .batch-row")).to_have_count(0)
    expect(page.locator("dialog[open]")).to_have_count(0)


def test_send_to_trash_from_the_screen(held: Held, problems: list[str]) -> None:
    """Exactly the batch's files go to the (fake) Trash, each from inside the batch's folder;
    every other file of the library is as it was; the photos are missing now."""
    app = held
    page = _screen(app)
    files = app.held_files()
    assert len(files) == 4 and {f.relative_to(app.batch).as_posix() for f in files} == app.files
    others = _others(app)
    _send(page, permanent=False)
    expect(page.locator(".toast")).to_have_text("Sent 2 photos to the Trash")
    _empty_screen(page)
    assert sorted(p.resolve() for p in app.trash.paths) == files
    for path in app.trash.paths:
        assert_in_temp(path)
        assert path.resolve().is_relative_to(app.batch)
        assert not path.exists()
    binned = sorted(p.name.split("-", 1)[1] for p in app.trash.bin.iterdir())  # "{n}-{name}"
    assert binned == sorted(p.name for p in files)
    assert _others(app) == others
    assert others == {rel: was for rel, was in app.before.items() if rel not in app.files}
    _gone_from_photos(app, problems)


def test_delete_permanently_from_the_screen(held: Held, problems: list[str]) -> None:
    """Ticked: nothing goes to the Trash, the held files are gone, nothing else changed."""
    app = held
    page = _screen(app)
    files = app.held_files()
    others = _others(app)
    _send(page, permanent=True)
    expect(page.locator(".toast")).to_have_text("Deleted 2 photos permanently")
    _empty_screen(page)
    assert app.trash.paths == []
    assert list(app.trash.bin.iterdir()) == []
    for path in files:
        assert_in_temp(path)
        assert not path.exists()
    assert _others(app) == others
    _gone_from_photos(app, problems)


def test_a_batch_changed_in_another_tab(held: Held, chromium: Browser, problems: list[str]) -> None:
    """Review Focus 2: tab A's dialog is open on the batch as it drew it; tab B puts one photo
    back. Tab A's Empty carries the old contents: refused with the server's words, nothing is
    emptied, and tab A shows the batch as it is now."""
    app = held
    page = _screen(app)
    page.locator("main .batch-row").get_by_role("button", name="Send to Trash").click()
    dialog = page.locator("dialog[open]")
    expect(dialog.locator("h2")).to_have_text("Send 2 photos to the Trash?")

    with new_tab(chromium, app.server.address, problems, allow_empty=True) as other:
        _screen(app, other)
        back = app.photos[0]
        other.locator(f"#tile-{back['id']}").click()
        other.get_by_role("button", name="Put this one back").click()
        expect(other.locator(".toast")).to_have_text(f"Put back {Path(back['name']).stem}")
        expect(other.locator("main .photo-tile")).to_have_count(1)
    files = app.held_files()
    assert len(files) == 2
    others = _others(app)

    dialog.locator("input[type=text]").fill("empty")
    dialog.get_by_role("button", name="Send to Trash", exact=True).click()
    expect(page.locator(".toast")).to_have_text("This batch changed. Look at it again.")
    expect(dialog).to_have_count(0)
    expect(page.locator("main .photo-tile")).to_have_count(1)
    expect(page.locator("main .batch-line")).to_contain_text("1 photo \N{MIDDLE DOT} ")
    assert app.trash.paths == []
    assert app.held_files() == files
    assert all(path.exists() for path in files)
    assert _others(app) == others
    only_failed_requests(problems)  # the 409


def test_the_fake_answers_like_the_server(
    held: Held, chromium: Browser, problems: list[str]
) -> None:
    """HoldWorld's Put them back and Empty start and end their jobs with the server's keys at
    every level (a photo that stayed too), and refuse a changed batch with the same status,
    code and words."""
    app = held
    taken_photo, other = app.photos
    rel = app.get(f"/api/photos/{taken_photo['id']}")["files"][0]["rel_path"]
    taken = app.folder / rel
    assert_in_temp(taken)
    taken.write_bytes(b"new")  # a name taken at its old place: that photo stays
    [old] = app.get(f"/api/libraries/{app.library_id}/holding")["batches"]

    def real(path: str, body: Json, kind: str) -> tuple[Json, Json]:
        started: Json = app.post(path, body)
        return started, app.ended(started, kind)

    batch = f"/api/batches/{app.batch_id}"
    real_back = real(f"{batch}/put-back", {"photo_ids": None}, "put_back")
    assert real_back[1]["result"]["restored"] == [other["id"]]
    assert [p["photo_id"] for p in real_back[1]["result"]["not_restored"]] == [taken_photo["id"]]
    real_changed = app.post(f"{batch}/empty", _empty_body(old))
    [row] = app.get(f"/api/libraries/{app.library_id}/holding")["batches"]
    real_empty = real(f"{batch}/empty", _empty_body(row), "empty")
    assert real_empty[1]["result"] == {"emptied": [taken_photo["id"]], "refused": []}
    only_failed_requests(problems)  # the 409

    with new_tab(chromium, app.server.address, problems) as page:
        photos = [held_photo(p["id"], name=p["name"]) for p in app.photos]
        world = HoldWorld(
            page,
            (a_library(app.library_id, NAME), [a_batch(app.batch_id, 1.5, photos)]),
        )
        world.stay = {taken_photo["id"]: "A file with the same name is there now."}
        page.goto("/#/home")
        expect(page.locator("main h1")).to_have_count(1)

        def fake(path: str, body: Json) -> tuple[Json, Json]:
            started: Json = app.post(path, body, page)
            return started, page.evaluate("async () => (await (await fetch('/api/job')).json())")[
                "job"
            ]

        [fake_old] = page.evaluate(
            "async (path) => (await (await fetch(path)).json()).batches",
            f"/api/libraries/{app.library_id}/holding",
        )
        fake_back = fake(f"{batch}/put-back", {"photo_ids": None})
        fake_changed = app.post(f"{batch}/empty", _empty_body(fake_old), page)
        world.stay = {}
        [fake_row] = page.evaluate(
            "async (path) => (await (await fetch(path)).json()).batches",
            f"/api/libraries/{app.library_id}/holding",
        )
        fake_empty = fake(f"{batch}/empty", _empty_body(fake_row))
        only_failed_requests(problems)
    for real_one, fake_one in ((real_back, fake_back), (real_empty, fake_empty)):
        assert [_shape(one) for one in fake_one] == [_shape(one) for one in real_one]
        assert [one["kind"] for one in fake_one] == [one["kind"] for one in real_one]
        assert [one["state"] for one in fake_one] == [one["state"] for one in real_one]
    assert fake_changed == real_changed
    assert real_changed == {
        "status": 409,
        "code": "batch_changed",
        "message": routes_remove.BATCH_CHANGED,
    }


def _empty_body(row: Json) -> Json:
    return {
        "typed": "empty",
        "photo_count": row["photo_count"],
        "contents": row["contents"],
        "permanent": False,
    }
