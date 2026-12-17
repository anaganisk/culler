"""Removing through the API: plan, confirm, Put them back and Empty (docs/SAFETY.md).

Every library here is a copy under tmp_path, and the Trash is always a stand-in.
"""

from __future__ import annotations

import errno
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from culler.catalog import browse
from culler.catalog.marks import KEEP, SET_ASIDE, set_flag
from culler.safety.checks import Reasons
from culler.safety.holding import NOT_IN_BATCH, empty_batch
from culler.safety.move import holding_root
from culler.safety.plan import PLAN_TTL_S, PlanError
from culler.scan.scanner import add_library, scan_library
from culler.server.guard import TOKEN_HEADER
from culler.server.jobs import JobKind
from tests import test_safety_plan as tsp
from tests import test_server_jobs
from tests.fixtures import assert_in_temp
from tests.server_client import client, make_ctx
from tests.test_safety_holding import FakeTrash
from tests.test_safety_move import (
    SPACES,
    _interrupted,
    batch_state,
    file_snapshot,
    files_of,
    held_in,
    plan_used,
    three,
)
from tests.test_safety_plan import Lib, sidecar_photo
from tests.test_safety_read_only import snapshot
from tests.test_server_jobs import BUSY, REMOVAL_KINDS, Slow, _ended

prepared = tsp.prepared
lib = tsp.lib
slow = test_server_jobs.slow

NOT_FOUND = "Culler can't find that."
INVALID = "Culler didn't understand that request."
TYPE_EMPTY = 'Type "empty" to confirm.'

Files = dict[str, tuple[int, int, bytes]]  # path -> size, modified time, hash


class Remover:
    """The removal API of one library, with a Trash that is a folder under tmp_path."""

    def __init__(self, lib: Lib, bin: Path) -> None:
        assert_in_temp(lib.root)
        self.lib = lib
        self.trash = FakeTrash(bin)
        self.ctx = make_ctx(lib.cat, self.trash)
        self.http = client(self.ctx)

    def plan(self, ids: object) -> Any:
        assert_in_temp(self.lib.root)
        return self.http.post(f"/api/libraries/{self.lib.lib}/plan", json={"photo_ids": ids})

    def confirm(self, plan: str, count: object) -> Any:
        assert_in_temp(self.lib.root)
        return self.http.post(f"/api/plans/{plan}/confirm", json={"typed_count": count})

    def put_back(self, batch: int, ids: object = None) -> Any:
        assert_in_temp(self.lib.root)
        return self.http.post(f"/api/batches/{batch}/put-back", json={"photo_ids": ids})

    def empty(self, batch: int, typed: object = "empty", **more: object) -> Any:
        assert_in_temp(self.lib.root)
        return self.http.post(f"/api/batches/{batch}/empty", json={"typed": typed, **more})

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
def api(lib: Lib, tmp_path: Path) -> Remover:
    return Remover(lib, tmp_path / "bin")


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
    result = api.result(api.confirm(plan["id"], 0), "move")
    assert result == {"batch_id": None, "moved": [], "skipped": []}
    assert snapshot(api.lib.root) == before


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
    assert api.failure(api.confirm(used["id"], 1), "move") == "This plan was already used."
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


def test_a_plan_never_moves_another_librarys_photos(api: Remover, tmp_path: Path) -> None:
    mine = api.lib
    root = tmp_path / "Other"
    assert_in_temp(root)
    (root / "a").mkdir(parents=True)
    shutil.copy2(mine.path(SPACES), root / "a" / "theirs.jpg")
    other = add_library(mine.cat, root)
    scan_library(mine.cat, other)
    theirs = mine.cat.conn.execute("SELECT id FROM photos WHERE library_id = ?", (other,))
    [[photo]] = theirs.fetchall()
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
        {"typed": None},
        {"typed": ["empty"]},
        {"typed": "empty", "permanent": "true"},
        {"typed": "empty", "permanent": 1},
        {"typed": "empty", "permanent": None},
        {"typed": "empty", "permanently": True},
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
    for response in (
        api.confirm("no-such-plan", 0),
        api.put_back(99),
        api.put_back(99, []),
        api.empty(99),
        api.empty(99, permanent=True),
    ):
        _refused(response, 404, "not_found", NOT_FOUND)
    assert api.ctx.jobs.current() is None


# --- While something else runs -------------------------------------------------------------


@pytest.mark.parametrize("kind", REMOVAL_KINDS)
def test_nothing_else_during_a_removal(api: Remover, slow: Slow, kind: JobKind) -> None:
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


def test_planning_during_an_update(api: Remover, slow: Slow) -> None:
    ids = three(api.lib)
    api.ctx.jobs.start("update", api.lib.lib, slow, stoppable=True)
    plan = api.planned(ids)
    _refused(api.confirm(plan["id"], 3), 409, "busy", BUSY)
    slow.leave.set()
    _ended(api.ctx.jobs)
    assert len(api.result(api.confirm(plan["id"], 3), "move")["moved"]) == 3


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
