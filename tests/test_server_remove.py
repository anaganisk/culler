"""Removing through the API: plan, confirm, Put them back and Empty (docs/SAFETY.md).

Every library here is a copy under tmp_path, and the Trash is always a stand-in.
"""

from __future__ import annotations

import errno
import os
import shutil
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from culler.analyze import runner
from culler.catalog import browse
from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, SET_ASIDE, set_flag
from culler.safety import move as safety_move
from culler.safety.checks import HOLDING_DIR, Reasons
from culler.safety.holding import NOT_IN_BATCH, empty_batch
from culler.safety.move import holding_root, recover_interrupted
from culler.safety.plan import PLAN_TTL_S, PlanError, make_plan
from culler.scan.scanner import add_library, scan_library
from culler.server import routes_jobs, routes_remove
from culler.server.guard import TOKEN_HEADER
from culler.server.jobs import JobControl, JobKind
from culler.server.routes_jobs import start_recovery
from tests import held_library, test_server_jobs
from tests import test_safety_plan as tsp
from tests.fixtures import assert_in_temp
from tests.fixtures.images import fake_raw
from tests.fixtures.library import Manifest
from tests.fixtures.xmp import xmp_sidecar
from tests.held_library import HeldLibrary
from tests.server_client import client, make_ctx
from tests.test_safety_holding import FakeTrash, _unplugged_before_pairing
from tests.test_safety_move import (
    SPACES,
    _interrupted,
    batch_state,
    file_snapshot,
    files_of,
    held_in,
    patch_rename,
    plan_used,
    three,
)
from tests.test_safety_plan import Lib, sidecar_photo
from tests.test_safety_read_only import snapshot
from tests.test_server_jobs import ALL_KINDS, BUSY, REMOVAL_FAILED, Slow, _ended

prepared = tsp.prepared
lib = tsp.lib
slow = test_server_jobs.slow
small = held_library.small

NOT_FOUND = "Culler can't find that."
INVALID = "Culler didn't understand that request."
TYPE_EMPTY = 'Type "empty" to confirm.'
PLAN_GONE = "This plan is out of date. Make a new one."
PLAN_USED = "This plan was already used."
NOTHING_TO_MOVE = "There's nothing to move."
BATCH_CHANGED = "This batch changed. Look at it again."

Files = dict[str, tuple[int, int, bytes]]  # path -> size, modified time, hash


class Remover:
    """The removal API of one library, with a Trash that is a folder under tmp_path."""

    def __init__(self, lib: Lib, bin: Path) -> None:
        assert_in_temp(lib.root)
        self.lib = lib
        self.trash = FakeTrash(bin)
        self._launch()

    def _launch(self) -> None:
        self.ctx = make_ctx(self.lib.cat, self.trash)
        self.http = client(self.ctx)

    def quit(self) -> None:
        self.ctx.jobs.shutdown()
        self.lib.cat.close()

    def restart(self) -> None:
        """Quit Culler and start it again on the same catalog."""
        self.quit()
        self.lib.cat = Catalog(self.lib.cat.path)
        self._launch()

    def update(self, library: int | None = None) -> None:
        assert_in_temp(self.lib.root)
        response = self.http.post(f"/api/libraries/{library or self.lib.lib}/update")
        assert response.status_code == 202, response.text
        ended = _ended(self.ctx.jobs)
        assert (ended.kind, ended.state, ended.error) == ("update", "done", None)

    def plan(self, ids: object) -> Any:
        assert_in_temp(self.lib.root)
        return self.http.post(f"/api/libraries/{self.lib.lib}/plan", json={"photo_ids": ids})

    def confirm(self, plan: str, count: object) -> Any:
        assert_in_temp(self.lib.root)
        return self.http.post(f"/api/plans/{plan}/confirm", json={"typed_count": count})

    def put_back(self, batch: int, ids: object = None) -> Any:
        assert_in_temp(self.lib.root)
        return self.http.post(f"/api/batches/{batch}/put-back", json={"photo_ids": ids})

    def seen(self, batch: int) -> dict[str, object]:
        """What the Holding area shows of this batch, as Empty must send it back."""
        rows = self.http.get(f"/api/libraries/{self.lib.lib}/holding").json()["batches"]
        for row in rows:
            if row["id"] == batch:
                return {"photo_count": row["photo_count"], "contents": row["contents"]}
        return {"photo_count": 0, "contents": ""}

    def shown(self, batch: int) -> object:
        return self.seen(batch)["photo_count"]

    def empty(self, batch: int, typed: object = "empty", **more: object) -> Any:
        """Empty a batch as shown now, unless `more` says something else."""
        assert_in_temp(self.lib.root)
        body = {"typed": typed, **self.seen(batch), **more}
        return self.http.post(f"/api/batches/{batch}/empty", json=body)

    def planned(self, ids: list[int] | None) -> Any:
        response = self.plan(ids)
        assert response.status_code == 200, response.text
        return response.json()

    def job(self, response: Any, kind: JobKind) -> Any:
        """The job this answer started, once it has ended."""
        assert response.status_code == 202, response.text
        started = response.json()
        assert (started["kind"], started["library_id"]) == (kind, self.lib.lib)
        assert started["stoppable"] is False
        _ended(self.ctx.jobs)
        ended = self.http.get("/api/job").json()["job"]
        assert ended["id"] == started["id"]
        return ended

    def result(self, response: Any, kind: JobKind) -> Any:
        ended = self.job(response, kind)
        assert (ended["state"], ended["error"]) == ("done", None)
        return ended["result"]

    def failure(self, response: Any, kind: JobKind) -> str:
        ended = self.job(response, kind)
        assert (ended["state"], ended["result"]) == ("failed", None)
        return str(ended["error"])

    def hold(self, ids: list[int]) -> int:
        """Move these photos to the Holding area. Returns the batch."""
        result = self.result(self.confirm(self.planned(ids)["id"], len(ids)), "move")
        assert (sorted(result["moved"]), result["skipped"]) == (sorted(ids), [])
        return int(result["batch_id"])

    def files(self) -> Files:
        """Every file of the library outside the Holding area."""
        return file_snapshot(self.lib.root, set())

    def held_files(self, batch: int) -> Files:
        row = self.lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,))
        folder = holding_root(self.lib.root) / str(row.fetchone()[0])
        return file_snapshot(folder, set()) if folder.exists() else {}

    def batches(self) -> int:
        return int(self.lib.cat.conn.execute("SELECT count(*) FROM batches").fetchone()[0])


@pytest.fixture
def api(lib: Lib, tmp_path: Path) -> Iterator[Remover]:
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(runner, "default_workers", lambda: 0)  # no worker processes
        remover = Remover(lib, tmp_path / "bin")
        yield remover
        remover.quit()


def _refused(response: Any, status: int, code: str, message: str) -> None:
    assert (response.status_code, response.json()) == (
        status,
        {"error": {"code": code, "message": message}},
    )


def _name(rel: str) -> str:
    return rel.rsplit("/", 1)[-1]


def _main(lib: Lib, pid: int) -> str:
    """The photo's name on every other screen."""
    return browse.photo(lib.cat.conn, pid).photo.name


# --- Plan ----------------------------------------------------------------------------------


def test_a_plan_lists_every_file_and_moves_nothing(api: Remover) -> None:
    lib = api.lib
    ids = three(lib)
    before = snapshot(lib.root)
    plan = api.planned(ids)
    assert snapshot(lib.root) == before
    assert api.batches() == 0

    assert plan.keys() == {
        "id", "photo_count", "file_count", "total_bytes", "expires_at", "photos", "blocked",
    }  # fmt: skip
    assert (plan["photo_count"], plan["blocked"]) == (3, [])
    assert [p["photo_id"] for p in plan["photos"]] == ids
    pair = plan["photos"][0]
    names = ["IMG_0010.CR3", "IMG_0010.JPG", "IMG_0010.xmp"]
    assert pair == {
        "photo_id": ids[0],
        "name": "IMG_0010.JPG",
        "files": [
            {"rel_path": f"sidecars/{n}", "size": lib.path(f"sidecars/{n}").stat().st_size}
            for n in names
        ],
    }
    files = [f for p in plan["photos"] for f in p["files"]]
    assert plan["file_count"] == len(files) == sum(len(files_of(lib, pid)) for pid in ids)
    assert plan["total_bytes"] == sum(f["size"] for f in files)
    created = lib.cat.conn.execute("SELECT created_at FROM removal_plans").fetchone()[0]
    assert plan["expires_at"] == created + PLAN_TTL_S


def test_photos_that_wont_move_say_why(api: Remover) -> None:
    lib = api.lib
    pair, spaces, other = three(lib)
    set_flag(lib.cat, [pair], KEEP)
    with lib.cat.write() as conn:  # an update noticed that its files are gone
        conn.execute("UPDATE files SET state = 'missing' WHERE photo_id = ?", (spaces,))
        conn.execute("UPDATE photos SET status = 'missing' WHERE id = ?", (spaces,))
    unknown = 2**63 - 1
    plan = api.planned([unknown, other, spaces, pair])
    assert [p["photo_id"] for p in plan["photos"]] == [other]
    assert plan["blocked"] == [
        {"photo_id": unknown, "name": None, "reason": Reasons.NOT_IN_LIBRARY},
        {"photo_id": spaces, "name": _name(SPACES), "reason": Reasons.MISSING},
        {"photo_id": pair, "name": "IMG_0010.JPG", "reason": Reasons.KEPT},
    ]


def test_null_plans_every_photo_set_aside_and_an_empty_list_none(api: Remover) -> None:
    ids = sorted(three(api.lib))
    set_flag(api.lib.cat, ids, SET_ASIDE)
    assert [p["photo_id"] for p in api.planned(None)["photos"]] == ids
    before = snapshot(api.lib.root)
    plan = api.planned([])
    assert (plan["photo_count"], plan["photos"], plan["blocked"]) == (0, [], [])
    _refused(api.confirm(plan["id"], 0), 409, "refused", NOTHING_TO_MOVE)
    assert api.ctx.jobs.current() is None
    assert snapshot(api.lib.root) == before


def test_confirming_nothing_leaves_an_interrupted_batch(
    api: Remover, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finishing an earlier move would move photos that nobody asked for."""
    batch, *_ = _interrupted(api.lib, monkeypatch)
    before = snapshot(api.lib.root)
    _refused(api.confirm(api.planned([])["id"], 0), 409, "refused", NOTHING_TO_MOVE)
    assert api.ctx.jobs.current() is None
    assert snapshot(api.lib.root) == before
    assert batch_state(api.lib, batch) == "moving"


# --- Confirm -------------------------------------------------------------------------------


def test_confirm_moves_exactly_the_planned_photos(api: Remover) -> None:
    lib = api.lib
    ids = three(lib)
    rels = {r for pid in ids for r in files_of(lib, pid)}
    set_flag(lib.cat, [lib.photo_of(lib.m.no_exif[0])], SET_ASIDE)  # set aside, but not planned
    before = api.files()
    plan = api.planned(ids)
    result = api.result(api.confirm(plan["id"], 3), "move")
    assert (sorted(result["moved"]), result["skipped"]) == (sorted(ids), [])
    assert api.held_files(result["batch_id"]) == {r: before[r] for r in rels}
    assert api.files() == {r: f for r, f in before.items() if r not in rels}
    assert all(held_in(lib, pid) == result["batch_id"] for pid in ids)
    assert api.trash.paths == []


def test_a_wrong_count_moves_nothing_and_the_plan_still_works(api: Remover) -> None:
    plan = api.planned(three(api.lib))
    before = snapshot(api.lib.root)
    for count in (2, 4, 0, -3, 10**30):
        assert api.failure(api.confirm(plan["id"], count), "move") == "Type 3 to confirm."
    assert snapshot(api.lib.root) == before
    assert not plan_used(api.lib, plan["id"])
    assert len(api.result(api.confirm(plan["id"], 3), "move")["moved"]) == 3


def test_confirming_twice_keeps_the_first_result(
    api: Remover, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = three(api.lib)
    plan = api.planned(ids)["id"]
    first = api.job(api.confirm(plan, 3), "move")
    for count in (3, 2):
        _refused(api.confirm(plan, count), 409, "refused", PLAN_USED)
    assert api.http.get("/api/job").json()["job"] == first

    # Two clicks so close that the first job runs and ends while the second is on its way.
    api.result(api.put_back(first["result"]["batch_id"]), "put_back")
    plan = api.planned(ids)["id"]
    real, jobs = api.ctx.jobs.start, api.ctx.jobs
    firsts: list[Any] = []

    def start(*args: Any, **options: Any) -> Any:
        monkeypatch.setattr(jobs, "start", real)
        firsts.append(api.job(api.confirm(plan, 3), "move"))
        return real(*args, **options)

    monkeypatch.setattr(jobs, "start", start)
    _refused(api.confirm(plan, 3), 409, "refused", PLAN_USED)
    assert firsts[0]["state"] == "done"
    assert api.http.get("/api/job").json()["job"] == firsts[0]


def test_a_used_plan_and_an_expired_plan_move_nothing(api: Remover) -> None:
    lib = api.lib
    pair, spaces, other = three(lib)
    used = api.planned([pair])
    batch = api.result(api.confirm(used["id"], 1), "move")["batch_id"]
    api.result(api.put_back(batch), "put_back")  # so that the photo could move again
    old = api.planned([spaces, other])
    with lib.cat.write() as conn:
        conn.execute(
            "UPDATE removal_plans SET created_at = created_at - ? WHERE id = ?",
            (PLAN_TTL_S + 1, old["id"]),
        )
    before = snapshot(lib.root)
    _refused(api.confirm(used["id"], 1), 409, "refused", PLAN_USED)
    expired = "This plan has expired. Make a new one."
    assert api.failure(api.confirm(old["id"], 2), "move") == expired
    assert snapshot(lib.root) == before


def test_a_photo_that_changed_since_the_plan_is_skipped(api: Remover) -> None:
    lib = api.lib
    pair, spaces, other = ids = three(lib)
    plan = api.planned(ids)
    lib.path(SPACES).write_bytes(b"edited since")
    set_flag(lib.cat, [pair], KEEP)
    before = api.files()
    result = api.result(api.confirm(plan["id"], 3), "move")
    assert result["moved"] == [other]
    reasons = {pair: ("IMG_0010.JPG", Reasons.KEPT), spaces: (_name(SPACES), Reasons.CHANGED)}
    assert result["skipped"] == [
        {"photo_id": pid, "name": reasons[pid][0], "reason": reasons[pid][1]}
        for pid in sorted(reasons)
    ]
    gone = files_of(lib, other)
    assert api.files() == {r: f for r, f in before.items() if r not in gone}


def _second_library(lib: Lib, root: Path) -> tuple[int, int]:
    """Another library in the same catalog, with one photo. Returns both ids."""
    assert_in_temp(root)
    (root / "a").mkdir(parents=True)
    shutil.copy2(lib.path(SPACES), root / "a" / "theirs.jpg")
    other = add_library(lib.cat, root)
    scan_library(lib.cat, other)
    rows = lib.cat.conn.execute("SELECT id FROM photos WHERE library_id = ?", (other,))
    [[photo]] = rows.fetchall()
    return other, int(photo)


def test_a_plan_never_moves_another_librarys_photos(api: Remover, tmp_path: Path) -> None:
    mine = api.lib
    root = tmp_path / "Other"
    _, photo = _second_library(mine, root)
    set_flag(mine.cat, [photo], SET_ASIDE)
    before = snapshot(root)

    assert api.planned(None)["photos"] == []  # null means this library's photos
    blocked = [{"photo_id": photo, "name": "theirs.jpg", "reason": Reasons.NOT_IN_LIBRARY}]
    plan = api.planned([photo, mine.photo_of(SPACES)])
    assert (plan["photo_count"], plan["blocked"]) == (1, blocked)
    with mine.cat.write() as conn:  # even if it got into the plan somehow
        conn.execute("INSERT INTO removal_plan_photos VALUES (?, ?)", (plan["id"], photo))
    result = api.result(api.confirm(plan["id"], 1), "move")
    assert (result["moved"], result["skipped"]) == ([mine.photo_of(SPACES)], blocked)
    assert snapshot(root) == before


def test_a_move_cut_short_can_be_put_back(api: Remover, monkeypatch: pytest.MonkeyPatch) -> None:
    """The second photo fails partway, and so does undoing it. The first is in the Holding
    area, the second is half there. Put them back makes both whole."""
    lib = api.lib
    first, second = sorted(three(lib)[:2])
    rels = files_of(lib, second)
    assert len(rels) > 1
    before = api.files()
    plan = api.planned([first, second])["id"]

    def broken(src: Path) -> BaseException | None:
        undoing = HOLDING_DIR in src.parts and src.name == _name(rels[0])
        stuck = undoing or src == lib.path(rels[1])
        return OSError(errno.EIO, os.strerror(errno.EIO)) if stuck else None

    patch_rename(monkeypatch, broken)
    assert api.failure(api.confirm(plan, 2), "move") == REMOVAL_FAILED
    monkeypatch.undo()
    assert not lib.path(rels[0]).exists() and lib.path(rels[1]).exists()

    here = f"/api/libraries/{lib.lib}"
    [row] = api.http.get(f"{here}/holding").json()["batches"]
    assert (row["state"], row["photo_count"]) == ("moving", 1)
    batch = row["id"]
    [photo] = api.http.get(f"/api/batches/{batch}/photos").json()["photos"]
    assert photo["id"] == first
    [notice] = api.http.get(f"{here}/notices").json()["notices"]
    assert (notice["kind"], notice["photo_ids"]) == ("waiting", [second])

    result = api.result(api.put_back(batch), "put_back")
    assert result == {"restored": [first], "not_restored": []}
    assert api.files() == before
    assert api.held_files(batch) == {}
    assert api.http.get(f"{here}/holding").json() == {"batches": []}
    assert api.http.get(f"{here}/notices").json()["notices"] == []


# --- A plan shows everything it moves ------------------------------------------------------


def _raw_and_sidecar_appear(lib: Lib) -> None:
    """Beside the photo of the plan, as when a card is copied in two goes."""
    photo = lib.path(SPACES)
    photo.with_suffix(".CR3").write_bytes(fake_raw("cr3", seed=4321))
    photo.with_suffix(".xmp").write_text(xmp_sidecar(rating=3), encoding="utf-8")


def _edited(lib: Lib) -> None:
    photo = lib.path(SPACES)
    photo.write_bytes(photo.read_bytes() + b"edited")


@pytest.mark.parametrize("restart", ["never", "before the update", "after the update"])
@pytest.mark.parametrize("change", [_raw_and_sidecar_appear, _edited])
def test_an_update_drops_the_plan(
    api: Remover, change: Callable[[Lib], None], restart: str
) -> None:
    """Confirming reads the files from the catalog, where they may not be the ones shown."""
    photo = api.lib.photo_of(SPACES)
    plan = api.planned([photo])
    assert plan["file_count"] == 1
    change(api.lib)
    before = snapshot(api.lib.root)
    if restart == "before the update":
        api.restart()
    api.update()
    if restart == "after the update":
        api.restart()
    last = api.ctx.jobs.current()
    for count in (1, 2):
        _refused(api.confirm(plan["id"], count), 404, "plan_gone", PLAN_GONE)
    assert api.ctx.jobs.current() == last  # no job
    assert snapshot(api.lib.root) == before
    rows = api.lib.cat.conn.execute("SELECT count(*) FROM removal_plan_photos")
    assert rows.fetchone()[0] == 0

    again = api.planned([photo])  # a new one shows what is there now, and moves just that
    shown = {f["rel_path"]: f["size"] for f in again["photos"][0]["files"]}
    assert shown == {r: api.lib.path(r).stat().st_size for r in files_of(api.lib, photo)}
    assert again["file_count"] == (3 if change is _raw_and_sidecar_appear else 1)
    batch = api.result(api.confirm(again["id"], 1), "move")["batch_id"]
    assert set(api.held_files(batch)) == set(shown)


def test_a_plan_outlives_a_restart_without_an_update(api: Remover) -> None:
    """What turned up since isn't in the plan, so it stays where it is."""
    photo = api.lib.photo_of(SPACES)
    plan = api.planned([photo])
    _raw_and_sidecar_appear(api.lib)
    before = api.files()
    api.restart()
    assert api.result(api.confirm(plan["id"], 1), "move")["moved"] == [photo]
    assert api.files() == {r: f for r, f in before.items() if r != SPACES}


@pytest.mark.parametrize("ends", ["stopped", "failed"])
def test_an_update_that_doesnt_finish_drops_the_plan_first(
    api: Remover, monkeypatch: pytest.MonkeyPatch, ends: str
) -> None:
    plan = api.planned([api.lib.photo_of(SPACES)])["id"]
    entered, leave = threading.Event(), threading.Event()
    real, left = scan_library, []

    def scan(catalog: Catalog, library_id: int) -> Any:
        left.append(catalog.conn.execute("SELECT count(*) FROM removal_plans").fetchone()[0])
        entered.set()
        assert leave.wait(30)
        if ends == "failed":
            raise OSError("the drive is gone")
        return real(catalog, library_id)

    monkeypatch.setattr(routes_jobs, "scan_library", scan)
    job = api.http.post(f"/api/libraries/{api.lib.lib}/update").json()
    assert entered.wait(30)
    if ends == "stopped":
        assert api.http.post(f"/api/job/{job['id']}/stop").status_code == 200
    leave.set()
    assert _ended(api.ctx.jobs).state == ends
    assert left == [0]  # gone before the scan read anything
    _refused(api.confirm(plan, 1), 404, "plan_gone", PLAN_GONE)


def test_an_update_waits_for_a_plan_being_made_then_drops_it(
    api: Remover, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, leave = threading.Event(), threading.Event()
    real = make_plan

    def slowly(*args: Any) -> Any:
        entered.set()
        assert leave.wait(30)
        return real(*args)

    monkeypatch.setattr(routes_remove, "make_plan", slowly)
    with ThreadPoolExecutor(2) as pool:
        planning = pool.submit(api.plan, [api.lib.photo_of(SPACES)])
        assert entered.wait(30)
        updating = pool.submit(api.update)
        try:
            with pytest.raises(FutureTimeout):
                updating.result(timeout=0.2)
            assert api.ctx.jobs.current() is None
        finally:
            leave.set()
        plan = planning.result(timeout=30).json()
        updating.result(timeout=60)
    assert plan["photo_count"] == 1
    _refused(api.confirm(plan["id"], 1), 404, "plan_gone", PLAN_GONE)


def test_an_update_drops_only_its_own_librarys_unused_plans(api: Remover, tmp_path: Path) -> None:
    pair, spaces, _ = three(api.lib)
    other, _ = _second_library(api.lib, tmp_path / "Other")
    used = api.planned([pair])["id"]
    api.result(api.confirm(used, 1), "move")
    plan = api.planned([spaces])["id"]
    api.update(other)
    assert api.result(api.confirm(plan, 1), "move")["moved"] == [spaces]
    api.update()
    for old in (used, plan):  # kept, so that they can say what they are
        _refused(api.confirm(old, 1), 409, "refused", PLAN_USED)


# A photo that leaves the Holding area can be joined with files that are there. A plan made
# before that never showed them, so it goes too (R17).

THREE = ("IMG.CR3", "IMG.jpg", "IMG.png")  # one stem, so three photos


@pytest.fixture
def small_api(small: HeldLibrary, synthetic_library: Manifest, tmp_path: Path) -> Iterator[Remover]:
    """The removal API of the tiny library, with these three photos in it."""
    small.write(*THREE)
    small.scan()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(runner, "default_workers", lambda: 0)
        remover = Remover(Lib(synthetic_library, small.cat, small.lib, small.root), tmp_path / "b")
        yield remover
        remover.ctx.jobs.shutdown()


def _listed(plan: Any) -> list[str]:
    return [file["rel_path"] for photo in plan["photos"] for file in photo["files"]]


def _plan_for_the_raw(api: Remover, small: HeldLibrary) -> str:
    plan = api.planned([small.photo("IMG.CR3")])
    assert _listed(plan) == ["IMG.CR3"]
    return str(plan["id"])


@pytest.mark.parametrize("by_hand", [False, True])
def test_put_back_drops_the_plans_made_before_it(
    small_api: Remover, small: HeldLibrary, tmp_path: Path, by_hand: bool
) -> None:
    raw, png = small.photo("IMG.CR3"), small.photo("IMG.png")
    old = _plan_for_the_raw(small_api, small)
    batch = small_api.hold([raw] if by_hand else [raw, png])
    if by_hand:
        small.take_away(tmp_path, "IMG.png")
    result = small_api.result(small_api.put_back(batch, [raw]), "put_back")
    assert result["restored"] == [raw]
    assert small.photo("IMG.CR3") == small.photo("IMG.jpg")
    disk = small.disk()
    _refused(small_api.confirm(old, 1), 404, "plan_gone", PLAN_GONE)
    assert small.disk() == disk
    new = small_api.planned([raw])
    assert _listed(new) == ["IMG.CR3", "IMG.jpg"]


def test_recovery_at_start_drops_the_plans_made_before_it(
    small_api: Remover, small: HeldLibrary
) -> None:
    raw, png = small.photo("IMG.CR3"), small.photo("IMG.png")
    old = _plan_for_the_raw(small_api, small)
    batch = small_api.hold([raw, png])
    with small.cat.write() as conn:  # put back, and killed after the rename
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (batch,))
    small.back_by_hand(batch, "IMG.CR3")
    start_recovery(small_api.ctx)
    assert _ended(small_api.ctx.jobs).state == "done"
    assert small.in_batch(batch) == [png]
    disk = small.disk()
    _refused(small_api.confirm(old, 1), 404, "plan_gone", PLAN_GONE)
    assert small.disk() == disk


def test_put_back_leaves_another_librarys_plans_and_used_ones(
    small_api: Remover, small: HeldLibrary, tmp_path: Path
) -> None:
    (tmp_path / "Other").mkdir()
    (tmp_path / "Other" / "a.jpg").write_bytes(b"a")
    other = add_library(small.cat, tmp_path / "Other")
    scan_library(small.cat, other)
    photo = small.photo("IMG.png") + 1
    plan = make_plan(small.cat, other, [photo])
    assert plan.photo_count == 1
    used = _plan_for_the_raw(small_api, small)
    batch = small_api.result(small_api.confirm(used, 1), "move")["batch_id"]
    small_api.result(small_api.put_back(batch), "put_back")
    _refused(small_api.confirm(used, 1), 409, "refused", PLAN_USED)
    assert small_api.confirm(plan.id, 1).status_code == 202
    assert _ended(small_api.ctx.jobs).result == {
        "batch_id": batch + 1,
        "moved": [photo],
        "skipped": [],
    }


def test_a_confirm_that_recovers_first_moves_only_what_its_plan_listed(
    small_api: Remover, small: HeldLibrary
) -> None:
    batch = small_api.hold([small.photo("IMG.CR3"), small.photo("IMG.png")])
    with small.cat.write() as conn:
        conn.execute("UPDATE batches SET state = 'moving' WHERE id = ?", (batch,))
    small.back_by_hand(batch, "IMG.CR3")
    small.write("other.jpg")
    small.scan()
    other = small.photo("other.jpg")
    plan = small_api.planned([small.photo("IMG.jpg"), other])
    listed = _listed(plan)
    assert listed == ["IMG.jpg", "other.jpg"]
    before = small.disk()
    result = small_api.result(small_api.confirm(plan["id"], 2), "move")
    left = {rel for rel in before if rel not in small.disk()}
    assert other in result["moved"] and left <= set(listed)
    assert "IMG.CR3" in small.disk()


@pytest.mark.parametrize("by", ["start", "update"])
def test_photos_left_unpaired_are_paired_at_start_and_before_an_update(
    small_api: Remover, small: HeldLibrary, tmp_path: Path, by: str
) -> None:
    """No move was cut short, but the drive was away when the RAW should have been paired."""
    raw = small.photo("IMG.CR3")
    batch = small_api.hold([raw, small.photo("IMG.png")])
    with pytest.MonkeyPatch.context() as mp:
        _unplugged_before_pairing(small, tmp_path, mp)
        small_api.result(small_api.put_back(batch, [raw]), "put_back")
    assert small.photo("IMG.CR3") != small.photo("IMG.jpg")
    if by == "start":
        start_recovery(small_api.ctx)
        ended = _ended(small_api.ctx.jobs)
        assert (ended.kind, ended.state) == ("recover", "done")
    else:
        small_api.update()
    assert small.photo("IMG.CR3") == small.photo("IMG.jpg")


# --- Put them back -------------------------------------------------------------------------


def test_put_back_restores_identical_files(api: Remover) -> None:
    ids = three(api.lib)
    before = api.files()
    batch = api.hold(ids)
    assert api.files() != before
    result = api.result(api.put_back(batch), "put_back")
    assert (sorted(result["restored"]), result["not_restored"]) == (sorted(ids), [])
    assert api.files() == before
    assert api.held_files(batch) == {}


def test_put_back_leaves_a_taken_name_alone(api: Remover) -> None:
    pair, *_ = ids = three(api.lib)
    batch = api.hold(ids)
    taken = api.lib.path("sidecars/IMG_0010.CR3")
    taken.write_bytes(b"something new")
    held = api.held_files(batch)
    result = api.result(api.put_back(batch), "put_back")
    reason = "Something named IMG_0010.CR3 is already where it was."
    assert sorted(result["restored"]) == sorted(i for i in ids if i != pair)
    assert result["not_restored"] == [{"photo_id": pair, "name": "IMG_0010.JPG", "reason": reason}]
    assert taken.read_bytes() == b"something new"
    assert api.held_files(batch) == {r: held[r] for r in files_of(api.lib, pair)}


def test_put_back_only_the_photos_asked_for(api: Remover) -> None:
    pair, spaces, other = three(api.lib)
    batch = api.hold([pair, spaces])
    result = api.result(api.put_back(batch, [spaces, other]), "put_back")
    reason = {"photo_id": other, "name": _main(api.lib, other), "reason": NOT_IN_BATCH}
    assert result == {"restored": [spaces], "not_restored": [reason]}
    assert set(api.held_files(batch)) == set(files_of(api.lib, pair))


def test_put_back_of_an_empty_list_does_nothing(api: Remover) -> None:
    batch = api.hold(three(api.lib))
    before = snapshot(api.lib.root)
    result = api.result(api.put_back(batch, []), "put_back")
    assert result == {"restored": [], "not_restored": []}
    assert snapshot(api.lib.root) == before
    assert batch_state(api.lib, batch) == "held"


def test_put_back_of_an_empty_list_leaves_an_interrupted_batch(
    api: Remover, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Finishing an earlier move would move photos that nobody asked for."""
    batch, *_ = _interrupted(api.lib, monkeypatch)
    before = snapshot(api.lib.root)
    result = api.result(api.put_back(batch, []), "put_back")
    assert result == {"restored": [], "not_restored": []}
    assert snapshot(api.lib.root) == before
    assert batch_state(api.lib, batch) == "moving"


# --- Empty ---------------------------------------------------------------------------------


def test_empty_sends_exactly_the_held_files_to_the_trash(api: Remover) -> None:
    pair, spaces, other = three(api.lib)
    batch, second = api.hold([pair, spaces]), api.hold([other])
    library, kept = api.files(), api.held_files(second)
    held = api.held_files(batch)
    folder = api.lib.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,))
    base = holding_root(api.lib.root) / str(folder.fetchone()[0])
    result = api.result(api.empty(batch), "empty")
    assert result == {"emptied": sorted([pair, spaces]), "refused": []}
    assert sorted(api.trash.paths) == sorted(base.joinpath(*r.split("/")) for r in held)
    binned = file_snapshot(api.trash.bin, set())
    assert sorted(binned.values()) == sorted(held.values())  # in the Trash, not deleted
    assert (api.files(), api.held_files(second)) == (library, kept)
    assert api.held_files(batch) == {}


def test_empty_for_good_never_uses_the_trash(api: Remover) -> None:
    pair, spaces, other = three(api.lib)
    batch, second = api.hold([pair, spaces]), api.hold([other])
    library, kept = api.files(), api.held_files(second)
    result = api.result(api.empty(batch, permanent=True), "empty")
    assert result == {"emptied": sorted([pair, spaces]), "refused": []}
    assert api.trash.paths == []
    assert api.held_files(batch) == {}
    assert (api.files(), api.held_files(second)) == (library, kept)


@pytest.mark.parametrize("more", [{}, {"permanent": False}])
def test_empty_deletes_nothing_unless_told_to(api: Remover, more: dict[str, object]) -> None:
    """The Trash refuses: the files stay. Deleting them instead is never the way out."""
    api.trash.fail = lambda p: PermissionError(errno.EACCES, os.strerror(errno.EACCES))
    batch = api.hold([api.lib.photo_of(SPACES)])
    held = api.held_files(batch)
    result = api.result(api.empty(batch, **more), "empty")
    assert result["emptied"] == []
    [refused] = result["refused"]
    assert (refused["name"], refused["photo_id"]) == (_name(SPACES), api.lib.photo_of(SPACES))
    assert refused["reason"].startswith("Couldn't remove it (")
    assert len(api.trash.paths) == 1
    assert api.held_files(batch) == held


@pytest.mark.parametrize("typed", ["Empty", "empty ", " empty", "EMPTY", "", "1"])
@pytest.mark.parametrize("permanent", [False, True])
def test_empty_needs_the_word(api: Remover, typed: str, permanent: bool) -> None:
    batch = api.hold([api.lib.photo_of(SPACES)])
    before, last = snapshot(api.lib.root), api.ctx.jobs.current()
    _refused(api.empty(batch, typed, permanent=permanent), 409, "refused", TYPE_EMPTY)
    assert api.ctx.jobs.current() == last  # no job
    assert snapshot(api.lib.root) == before
    assert api.trash.paths == []
    with pytest.raises(PlanError) as info:  # the same words as the safety code's own check
        empty_batch(api.lib.cat, batch, typed, trash=api.trash)
    assert str(info.value) == TYPE_EMPTY


def test_a_photo_emptied_in_part_keeps_its_name(api: Remover) -> None:
    """Its JPEG and RAW are gone for good and forgotten; only the sidecar is left."""
    pair = api.lib.photo_of(sidecar_photo(api.lib))
    batch = api.hold([pair])
    api.trash.fail = lambda p: OSError(errno.EIO, "no") if p.suffix == ".xmp" else None
    [refused] = api.result(api.empty(batch), "empty")["refused"]
    assert (refused["photo_id"], refused["name"]) == (pair, "IMG_0010.JPG")
    assert set(api.held_files(batch)) == {"sidecars/IMG_0010.xmp"}


# --- Empty deletes only what was shown -----------------------------------------------------


@pytest.mark.parametrize("permanent", [False, True])
def test_empty_never_deletes_a_photo_that_recovery_adds(
    api: Remover, monkeypatch: pytest.MonkeyPatch, permanent: bool
) -> None:
    """The move was cut short after the third photo's files moved, but before Culler noted it.
    The Holding area showed two photos, and recovery adds the third."""
    ids = three(api.lib)
    _cut_short(api, monkeypatch, ids, renames=sum(len(files_of(api.lib, i)) for i in ids))
    [batch] = _moving(api)
    assert api.shown(batch) == 2
    held = api.held_files(batch)
    answer = api.empty(batch, permanent=permanent)
    assert api.failure(answer, "empty") == BATCH_CHANGED
    assert (api.held_files(batch), api.trash.paths) == (held, [])
    assert (batch_state(api.lib, batch), api.shown(batch)) == ("held", 3)
    # Looked at again, it can go.
    result = api.result(api.empty(batch, permanent=permanent), "empty")
    assert result == {"emptied": sorted(ids), "refused": []}


@pytest.mark.parametrize("permanent", [False, True])
def test_empty_never_deletes_a_photo_that_only_the_second_recovery_adds(
    api: Remover, monkeypatch: pytest.MonkeyPatch, permanent: bool
) -> None:
    """`empty_batch` recovers too. If a photo couldn't be settled a moment before, it might be
    now, so nothing goes while one is still waiting."""
    ids = three(api.lib)
    _cut_short(api, monkeypatch, ids, renames=sum(len(files_of(api.lib, i)) for i in ids))
    [batch] = _moving(api)
    calls: list[int] = []

    def locked_at_first(catalog: Catalog, library_id: int) -> list[int]:
        calls.append(library_id)  # as when a virus scanner has the files open
        return [ids[-1]]

    monkeypatch.setattr(routes_remove, "recover_interrupted", locked_at_first)
    held = api.held_files(batch)
    answer = api.empty(batch, permanent=permanent)
    assert api.failure(answer, "empty") == REMOVAL_FAILED
    assert calls == [api.lib.lib]
    assert (api.held_files(batch), api.trash.paths) == (held, [])
    assert recover_interrupted(api.lib.cat, api.lib.lib) == []


@pytest.mark.parametrize("count", [0, 1, 3, -1, 10**30])
def test_empty_with_a_wrong_count_does_nothing(api: Remover, count: int) -> None:
    batch = api.hold(three(api.lib)[:2])
    before, last = snapshot(api.lib.root), api.ctx.jobs.current()
    _refused(api.empty(batch, photo_count=count), 409, "batch_changed", BATCH_CHANGED)
    assert (snapshot(api.lib.root), api.ctx.jobs.current()) == (before, last)
    assert api.trash.paths == []


@pytest.mark.parametrize("contents", ["", "0", "é", "0" * 10_000])
def test_empty_with_the_wrong_contents_does_nothing(api: Remover, contents: str) -> None:
    batch, other = (api.hold([i]) for i in three(api.lib)[:2])
    assert api.seen(batch)["contents"] != api.seen(other)["contents"]
    before, last = snapshot(api.lib.root), api.ctx.jobs.current()
    for wrong in (contents, api.seen(other)["contents"]):
        _refused(api.empty(batch, contents=wrong), 409, "batch_changed", BATCH_CHANGED)
    assert (snapshot(api.lib.root), api.ctx.jobs.current()) == (before, last)
    assert api.trash.paths == []


@pytest.mark.parametrize("restart", [False, True], ids=["", "restarted"])
@pytest.mark.parametrize("permanent", [False, True])
def test_empty_never_deletes_a_photo_that_took_the_place_of_another(
    api: Remover, monkeypatch: pytest.MonkeyPatch, permanent: bool, restart: bool
) -> None:
    """Two tabs. The first shows two photos. The second puts one back, and recovery adds a
    third. Again there are two, but not the same two."""
    ids = three(api.lib)
    _cut_short(api, monkeypatch, ids, renames=sum(len(files_of(api.lib, i)) for i in ids))
    [batch] = _moving(api)
    seen = api.seen(batch)
    assert seen["photo_count"] == 2
    [first, *_] = api.http.get(f"/api/batches/{batch}/photos").json()["photos"]
    if restart:
        api.restart()
        routes_jobs.start_recovery(api.ctx)
        _ended(api.ctx.jobs)
    assert api.result(api.put_back(batch, [first["id"]]), "put_back")["not_restored"] == []
    assert (api.shown(batch), batch_state(api.lib, batch)) == (2, "held")
    before, last = snapshot(api.lib.root), api.ctx.jobs.current()
    answer = api.empty(batch, permanent=permanent, **seen)
    _refused(answer, 409, "batch_changed", BATCH_CHANGED)
    assert (snapshot(api.lib.root), api.ctx.jobs.current()) == (before, last)
    assert api.trash.paths == []
    # Looked at again, those two can go.
    result = api.result(api.empty(batch, permanent=permanent), "empty")
    assert result == {"emptied": sorted(set(ids) - {first["id"]}), "refused": []}


def test_empty_looks_again_inside_its_job(api: Remover, monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever recovery does there, only the photos shown may go."""
    ids = three(api.lib)
    batch = api.hold(ids)
    seen = api.seen(batch)

    def swaps(catalog: Catalog, library_id: int) -> list[int]:
        with catalog.write() as conn:
            conn.execute("UPDATE photos SET held_batch_id = NULL WHERE id = ?", (ids[0],))
            conn.execute(
                "UPDATE photos SET held_batch_id = ? WHERE id = ?",
                (batch, api.lib.photo_of(api.lib.m.no_exif[0])),
            )
        return []

    monkeypatch.setattr(routes_remove, "recover_interrupted", swaps)
    held = api.held_files(batch)
    assert api.failure(api.empty(batch, **seen), "empty") == BATCH_CHANGED
    assert (api.held_files(batch), api.trash.paths) == (held, [])


# --- A move cut short ----------------------------------------------------------------------


class Killed(BaseException):
    """Culler is gone: nothing after this runs."""


def _cut_short(api: Remover, monkeypatch: pytest.MonkeyPatch, ids: list[int], renames: int) -> None:
    """Confirm these photos. Culler dies right after this many files were renamed."""
    real, count = safety_move.move_no_clobber, 0

    def rename(src: Path, dst: Path) -> None:
        nonlocal count
        real(src, dst)
        count += 1
        if count == renames:
            raise Killed

    plan = api.planned(ids)["id"]
    with monkeypatch.context() as patch:
        patch.setattr(safety_move, "move_no_clobber", rename)
        assert api.failure(api.confirm(plan, len(ids)), "move") == REMOVAL_FAILED
    assert len(_moving(api)) == 1


def _moving(api: Remover) -> list[int]:
    rows = api.lib.cat.conn.execute("SELECT id FROM batches WHERE state = 'moving' ORDER BY id")
    return [int(r[0]) for r in rows]


def _everywhere(api: Remover) -> list[int]:
    """Every photo of the library's list and of the Holding area."""
    here = f"/api/libraries/{api.lib.lib}"
    lists = [f"{here}/photos"]
    lists += [
        f"/api/batches/{b['id']}/photos" for b in api.http.get(f"{here}/holding").json()["batches"]
    ]
    out = []
    for path in lists:
        page = api.http.get(f"{path}?limit=500").json()
        assert page["next"] is None
        out += [p["id"] for p in page["photos"]]
    return sorted(out)


@pytest.mark.parametrize("renames", range(1, 6))
def test_an_update_first_finishes_a_move_cut_short(
    api: Remover, monkeypatch: pytest.MonkeyPatch, renames: int
) -> None:
    ids = three(api.lib)
    everything, files = _everywhere(api), api.files()
    _cut_short(api, monkeypatch, ids, renames)
    [batch] = _moving(api)
    removing: list[tuple[str, bool]] = []
    real = JobControl.step

    def step(self: JobControl, name: str) -> None:
        real(self, name)
        removing.append((name, api.ctx.jobs.removal_running()))

    with monkeypatch.context() as patch:
        patch.setattr(JobControl, "step", step)
        api.update()
    # Photos move in the first step, so marks and notices treat it as a removal.
    assert removing == [("recover", True), ("scan", False), ("analyse", False), ("group", False)]
    assert _moving(api) == []
    assert {**api.files(), **api.held_files(batch)} == files
    assert _everywhere(api) == everything
    for pid in ids:  # whole, in one place
        held = held_in(api.lib, pid) == batch
        place = api.held_files(batch) if held else api.files()
        assert set(files_of(api.lib, pid)) <= place.keys()


def test_an_update_recovers_after_dropping_the_plans_and_before_the_scan(
    api: Remover, monkeypatch: pytest.MonkeyPatch
) -> None:
    _cut_short(api, monkeypatch, three(api.lib), 1)
    api.planned([api.lib.photo_of(api.lib.m.no_exif[0])])
    seen: list[str] = []
    unused = "SELECT count(*) FROM removal_plans WHERE used_at IS NULL"

    def recovering(catalog: Catalog, library_id: int) -> list[int]:
        seen.append(f"recover, {catalog.conn.execute(unused).fetchone()[0]} plans")
        return recover_interrupted(catalog, library_id)

    def scanning(catalog: Catalog, library_id: int) -> Any:
        seen.append("scan")
        return scan_library(catalog, library_id)

    monkeypatch.setattr(routes_jobs, "recover_interrupted", recovering)
    monkeypatch.setattr(routes_jobs, "scan_library", scanning)
    api.update()
    assert seen == ["recover, 0 plans", "scan"]
    api.update()  # nothing to recover now
    assert seen == ["recover, 0 plans", "scan", "scan"]


# --- The drive isn't connected -------------------------------------------------------------


def test_removing_from_an_unplugged_drive_says_so(api: Remover) -> None:
    pair, spaces, _ = three(api.lib)
    batch = api.hold([pair])
    plan = api.planned([spaces])["id"]
    seen = api.seen(batch)
    last, away = api.ctx.jobs.current(), api.lib.root.with_name("unplugged")
    api.lib.root.rename(away)
    before = snapshot(away)
    message = f"Culler can't reach {api.lib.root}. Connect the drive and try again."
    for answer in (
        api.plan(None),
        api.plan([spaces]),
        api.confirm(plan, 1),
        api.put_back(batch),
        api.put_back(batch, [pair]),
        api.empty(batch, **seen),
        api.empty(batch, permanent=True, **seen),
    ):
        _refused(answer, 409, "unreachable", message)
    assert api.ctx.jobs.current() == last  # no job
    assert (snapshot(away), api.trash.paths) == (before, [])
    assert not plan_used(api.lib, plan)
    away.rename(api.lib.root)
    assert api.result(api.confirm(plan, 1), "move")["moved"] == [spaces]


# --- Names ---------------------------------------------------------------------------------


def test_names_are_read_once_however_many_photos(
    api: Remover, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = three(api.lib)
    batch = api.hold(ids)
    for pid in ids:
        api.lib.path(files_of(api.lib, pid)[0]).write_bytes(b"in the way")
    calls: list[int] = []
    real = browse.photo_files

    def counted(*args: Any) -> Any:
        calls.append(1)
        return real(*args)

    monkeypatch.setattr(browse, "photo_files", counted)
    result = api.result(api.put_back(batch), "put_back")
    assert len(result["not_restored"]) == 3 and len(calls) == 1
    calls.clear()
    assert len(api.planned(ids)["blocked"]) == 3 and len(calls) == 1


# --- What a request may say ----------------------------------------------------------------


NOT_IDS: list[object] = [1, "all", ["1"], [1.0], [True], [None], [0], [-1], [2**63], {}]


@pytest.mark.parametrize(
    "body", [{}, [], None, {"photo_ids": None, "all": True}, *({"photo_ids": i} for i in NOT_IDS)]
)
def test_lists_of_photos_are_strict(api: Remover, body: object) -> None:
    batch = api.hold([api.lib.photo_of(SPACES)])
    before, last = snapshot(api.lib.root), api.ctx.jobs.current()
    for path in (f"/api/libraries/{api.lib.lib}/plan", f"/api/batches/{batch}/put-back"):
        _refused(api.http.post(path, json=body), 422, "invalid", INVALID)
    assert (snapshot(api.lib.root), api.ctx.jobs.current()) == (before, last)


def test_lists_of_photos_have_a_limit(api: Remover) -> None:
    photo = api.lib.photo_of(SPACES)
    most = [photo] * 100_000
    _refused(api.plan([*most, photo]), 422, "invalid", INVALID)
    assert api.planned(most)["photo_count"] == 1
    batch = api.hold([photo])
    _refused(api.put_back(batch, [*most, photo]), 422, "invalid", INVALID)
    assert api.result(api.put_back(batch, most), "put_back")["restored"] == [photo]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"typed_count": "1"},
        {"typed_count": 1.0},
        {"typed_count": True},
        {"typed_count": None},
        {"typed_count": 1, "library_id": 1},
    ],
)
def test_the_count_is_strict(api: Remover, body: object) -> None:
    plan = api.planned([api.lib.photo_of(SPACES)])
    before = snapshot(api.lib.root)
    response = api.http.post(f"/api/plans/{plan['id']}/confirm", json=body)
    _refused(response, 422, "invalid", INVALID)
    assert api.ctx.jobs.current() is None
    assert snapshot(api.lib.root) == before
    assert not plan_used(api.lib, plan["id"])


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"contents": "x", "photo_count": 1},
        {"contents": "x", "photo_count": 1, "typed": None},
        {"contents": "x", "photo_count": 1, "typed": ["empty"]},
        {"contents": "x", "photo_count": 1, "typed": "empty", "permanent": "true"},
        {"contents": "x", "photo_count": 1, "typed": "empty", "permanent": 1},
        {"contents": "x", "photo_count": 1, "typed": "empty", "permanent": None},
        {"contents": "x", "photo_count": 1, "typed": "empty", "permanently": True},
        {"contents": "x", "typed": "empty"},
        {"contents": "x", "photo_count": None, "typed": "empty"},
        {"contents": "x", "photo_count": "1", "typed": "empty"},
        {"contents": "x", "photo_count": 1.0, "typed": "empty"},
        {"contents": "x", "photo_count": True, "typed": "empty"},
        {"photo_count": 1, "typed": "empty"},
        {"contents": None, "photo_count": 1, "typed": "empty"},
        {"contents": 1, "photo_count": 1, "typed": "empty"},
        {"contents": ["x"], "photo_count": 1, "typed": "empty"},
    ],
)
def test_empty_is_strict(api: Remover, body: object) -> None:
    batch = api.hold([api.lib.photo_of(SPACES)])
    before, last = snapshot(api.lib.root), api.ctx.jobs.current()
    _refused(api.http.post(f"/api/batches/{batch}/empty", json=body), 422, "invalid", INVALID)
    assert (snapshot(api.lib.root), api.ctx.jobs.current()) == (before, last)
    assert api.trash.paths == []


def test_unknown_libraries_plans_and_batches(api: Remover) -> None:
    for library in (99, 2**63 - 1):
        response = api.http.post(f"/api/libraries/{library}/plan", json={"photo_ids": None})
        _refused(response, 404, "not_found", NOT_FOUND)
    _refused(api.confirm("no-such-plan", 0), 404, "plan_gone", PLAN_GONE)
    for response in (
        api.put_back(99),
        api.put_back(99, []),
        api.empty(99),
        api.empty(99, permanent=True),
    ):
        _refused(response, 404, "not_found", NOT_FOUND)
    assert api.ctx.jobs.current() is None


# --- While something else runs -------------------------------------------------------------


@pytest.mark.parametrize("kind", ALL_KINDS)
def test_nothing_else_while_a_job_runs(api: Remover, slow: Slow, kind: JobKind) -> None:
    pair, spaces, _ = three(api.lib)
    batch = api.hold([pair])
    plan = api.planned([spaces])
    before = snapshot(api.lib.root)
    api.ctx.jobs.start(kind, api.lib.lib, slow, stoppable=False)
    for response in (
        api.plan(None),
        api.confirm(plan["id"], 1),
        api.put_back(batch),
        api.empty(batch),
    ):
        _refused(response, 409, "busy", BUSY)
    assert snapshot(api.lib.root) == before
    assert api.lib.cat.conn.execute("SELECT count(*) FROM removal_plans").fetchone()[0] == 2
    slow.leave.set()
    _ended(api.ctx.jobs)
    assert api.result(api.confirm(plan["id"], 1), "move")["moved"] == [spaces]


# --- The launch token ----------------------------------------------------------------------


ROUTES: list[Callable[[Remover, str, int], Any]] = [
    lambda api, plan, batch: api.plan(None),
    lambda api, plan, batch: api.confirm(plan, 1),
    lambda api, plan, batch: api.put_back(batch),
    lambda api, plan, batch: api.empty(batch),
    lambda api, plan, batch: api.empty(batch, permanent=True),
]


@pytest.mark.parametrize("token", [None, "wrong"])
@pytest.mark.parametrize("ask", ROUTES, ids=["plan", "confirm", "put-back", "empty", "for-good"])
def test_removing_needs_the_token(
    api: Remover, ask: Callable[[Remover, str, int], Any], token: str | None
) -> None:
    pair, spaces, _ = three(api.lib)
    batch = api.hold([pair])
    plan = api.planned([spaces])["id"]
    before, last = snapshot(api.lib.root), api.ctx.jobs.current()
    good: TestClient = api.http
    api.http = client(api.ctx)
    del api.http.headers[TOKEN_HEADER]
    if token is not None:
        api.http.headers[TOKEN_HEADER] = token
    assert ask(api, plan, batch).status_code == 403
    assert (snapshot(api.lib.root), api.ctx.jobs.current()) == (before, last)
    assert api.trash.paths == []
    api.http = good
    assert ask(api, plan, batch).status_code in (200, 202)  # the token was all it lacked
    _ended(api.ctx.jobs)
