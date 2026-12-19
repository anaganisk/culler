"""Deciding through the API: marks, Keep our pick and preferences."""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from starlette.testclient import TestClient

from culler.catalog.marks import KEEP, NONE, SET_ASIDE
from culler.group.stacks import group_library
from culler.server.context import ServerContext
from culler.server.guard import TOKEN_HEADER
from culler.server.jobs import JobControl, JobKind
from tests import test_browse, test_server_jobs, test_server_read
from tests.server_client import client, make_ctx
from tests.test_browse import Rows
from tests.test_marks import flags, make_copies, make_pile, ratings
from tests.test_server_jobs import BUSY, REMOVAL_KINDS, Slow, _ended, _until
from tests.test_server_read import Api

prepared = test_server_read.prepared
lib = test_server_read.lib
api = test_server_read.api
rows = test_browse.rows
slow = test_server_jobs.slow

CHANGED = "This pile changed. Look at it again."
COPIES_CHANGED = "These copies changed. Look at them again."
PICK_ASIDE = "You set our pick aside. Choose one to keep first."
NOT_FOUND = "Culler can't find that."


@pytest.fixture
def ctx(rows: Rows) -> ServerContext:
    return make_ctx(rows.catalog)


@pytest.fixture
def http(ctx: ServerContext) -> TestClient:
    return client(ctx)


def _mark(http: TestClient, ids: object, mark: object) -> Any:
    return http.post("/api/photos/mark", json={"photo_ids": ids, "mark": mark})


def _rate(http: TestClient, ids: object, rating: object) -> Any:
    return http.post("/api/photos/rate", json={"photo_ids": ids, "rating": rating})


def _keep_pick(http: TestClient, pile: int, pick: object, ids: object) -> Any:
    body = {"pick_photo_id": pick, "photo_ids": ids}
    return http.post(f"/api/piles/{pile}/keep-pick", json=body)


def _keep_copy(http: TestClient, copy_set: int, photo: object, ids: object) -> Any:
    return http.post(f"/api/copy-sets/{copy_set}/keep", json={"photo_id": photo, "photo_ids": ids})


def _is(response: Any, status: int, body: object) -> None:
    assert (response.status_code, response.json()) == (status, body)


def _refused(response: Any, status: int, code: str, message: str) -> None:
    _is(response, status, {"error": {"code": code, "message": message}})


def _invalid(response: Any) -> None:
    _refused(response, 422, "invalid", "Culler didn't understand that request.")


# --- Marks ----------------------------------------------------------------------------------


def test_mark(rows: Rows, http: TestClient) -> None:
    library = rows.library()
    a, b, c = (rows.photo(library) for _ in range(3))
    _is(_mark(http, [a, b], "keep"), 200, {"changed": 2})
    _is(_mark(http, [b, c], "set_aside"), 200, {"changed": 2})
    _is(_mark(http, [a, b, c], "set_aside"), 200, {"changed": 1})
    assert flags(rows.catalog) == [SET_ASIDE] * 3
    _is(_mark(http, [b], "none"), 200, {"changed": 1})
    assert flags(rows.catalog) == [SET_ASIDE, NONE, SET_ASIDE]
    assert http.get(f"/api/photos/{a}").json()["mark"] == "set_aside"


def test_one_photo_that_cant_be_marked_stops_them_all(rows: Rows, http: TestClient) -> None:
    library = rows.library()
    here, held = rows.photo(library), rows.photo(library, flag=SET_ASIDE)
    gone = rows.photo(library, missing=True)
    rows.hold(library, held)
    for other in (held, gone, 99, 2**63 - 1):
        _refused(_mark(http, [here, other], "keep"), 404, "not_found", NOT_FOUND)
    assert flags(rows.catalog) == [NONE, SET_ASIDE, NONE]


def test_mark_takes_up_to_10000_photos(rows: Rows, http: TestClient) -> None:
    library = rows.library()
    with rows.catalog.write() as conn:
        conn.executemany(
            "INSERT INTO photos (id, library_id, folder, key) VALUES (?, ?, '', ?)",
            [(i, library, str(i)) for i in range(1, 10_002)],
        )
    ids = list(range(1, 10_002))
    _invalid(_mark(http, ids, "keep"))
    _invalid(_mark(http, [], "keep"))
    assert set(flags(rows.catalog)) == {NONE}
    _is(_mark(http, ids[:-1], "keep"), 200, {"changed": 10_000})
    assert flags(rows.catalog) == [KEEP] * 10_000 + [NONE]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"photo_ids": [1]},
        {"mark": "keep"},
        {"photo_ids": [1], "mark": "keep", "all": True},
        {"photo_ids": 1, "mark": "keep"},
        {"photo_ids": ["1"], "mark": "keep"},
        {"photo_ids": [1.0], "mark": "keep"},
        {"photo_ids": [True], "mark": "keep"},
        {"photo_ids": [None], "mark": "keep"},
        {"photo_ids": [0], "mark": "keep"},
        {"photo_ids": [1, -1], "mark": "keep"},
        {"photo_ids": [2**63], "mark": "keep"},
        {"photo_ids": [1], "mark": 1},
        {"photo_ids": [1], "mark": "Keep"},
        {"photo_ids": [1], "mark": None},
    ],
)
def test_mark_is_strict(rows: Rows, http: TestClient, body: object) -> None:
    rows.photo(rows.library())
    _invalid(http.post("/api/photos/mark", json=body))
    assert flags(rows.catalog) == [NONE]


# --- Stars ----------------------------------------------------------------------------------


def test_rate(rows: Rows, http: TestClient) -> None:
    library = rows.library()
    a, b, c = (rows.photo(library) for _ in range(3))
    _is(_rate(http, [a, b], 4), 200, {"changed": 2})
    _is(_rate(http, [b, c], 4), 200, {"changed": 1})
    _is(_rate(http, [c], 5), 200, {"changed": 1})
    _is(_rate(http, [a], 0), 200, {"changed": 1})
    assert ratings(rows.catalog) == [0, 4, 5]
    assert flags(rows.catalog) == [NONE] * 3  # stars never mark
    assert http.get(f"/api/photos/{c}").json()["rating"] == 5


def test_one_photo_that_cant_be_rated_stops_them_all(rows: Rows, http: TestClient) -> None:
    library = rows.library()
    here, held = rows.photo(library), rows.photo(library, flag=SET_ASIDE)
    gone = rows.photo(library, missing=True)
    rows.hold(library, held)
    for other in (held, gone, 99, 2**63 - 1):
        _refused(_rate(http, [here, other], 3), 404, "not_found", NOT_FOUND)
    assert ratings(rows.catalog) == [0, 0, 0]


def test_rate_takes_up_to_1000_photos(rows: Rows, http: TestClient) -> None:
    library = rows.library()
    with rows.catalog.write() as conn:
        conn.executemany(
            "INSERT INTO photos (id, library_id, folder, key) VALUES (?, ?, '', ?)",
            [(i, library, str(i)) for i in range(1, 1_002)],
        )
    ids = list(range(1, 1_002))
    _invalid(_rate(http, ids, 2))
    _invalid(_rate(http, [], 2))
    assert set(ratings(rows.catalog)) == {0}
    _is(_rate(http, ids[:-1], 2), 200, {"changed": 1_000})
    assert ratings(rows.catalog) == [2] * 1_000 + [0]


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"photo_ids": [1]},
        {"rating": 3},
        {"photo_ids": [1], "rating": 3, "all": True},
        {"photo_ids": [1], "rating": 6},
        {"photo_ids": [1], "rating": -1},
        {"photo_ids": [1], "rating": "4"},
        {"photo_ids": [1], "rating": 4.0},
        {"photo_ids": [1], "rating": True},
        {"photo_ids": [1], "rating": None},
        {"photo_ids": 1, "rating": 3},
        {"photo_ids": ["1"], "rating": 3},
        {"photo_ids": [0], "rating": 3},
        {"photo_ids": [2**63], "rating": 3},
    ],
)
def test_rate_is_strict(rows: Rows, http: TestClient, body: object) -> None:
    rows.photo(rows.library())
    _invalid(http.post("/api/photos/rate", json=body))
    assert ratings(rows.catalog) == [0]


def test_rate_needs_the_token(rows: Rows, http: TestClient) -> None:
    photo = rows.photo(rows.library())
    del http.headers[TOKEN_HEADER]
    assert _rate(http, [photo], 3).status_code == 403
    assert ratings(rows.catalog) == [0]


@pytest.mark.parametrize("kind", REMOVAL_KINDS)
def test_no_stars_during_a_removal(
    rows: Rows, ctx: ServerContext, http: TestClient, slow: Slow, kind: JobKind
) -> None:
    """As marks: a removal goes by what the user saw, so nothing is saved meanwhile."""
    photo = rows.photo(rows.library())
    ctx.jobs.start(kind, 1, slow, stoppable=False)
    _refused(_rate(http, [photo], 3), 409, "busy", BUSY)
    assert ratings(rows.catalog) == [0]
    slow.leave.set()
    _ended(ctx.jobs)
    _is(_rate(http, [photo], 3), 200, {"changed": 1})


# --- Keep our pick --------------------------------------------------------------------------


def test_keep_our_pick(rows: Rows, http: TestClient) -> None:
    pile, photos = make_pile(rows, NONE, NONE, KEEP, SET_ASIDE)
    answer = {"kept": photos[:1], "set_aside": photos[1:2]}
    _is(_keep_pick(http, pile, photos[0], photos), 200, answer)
    assert flags(rows.catalog) == [KEEP, SET_ASIDE, KEEP, SET_ASIDE]
    _is(_keep_pick(http, pile, photos[0], photos), 200, {"kept": [], "set_aside": []})


def test_keep_our_pick_refusals(rows: Rows, http: TestClient) -> None:
    pile, photos = make_pile(rows, SET_ASIDE, NONE)
    _refused(_keep_pick(http, pile, photos[0], photos), 409, "pick_set_aside", PICK_ASIDE)
    for pile_id, pick, ids in (
        (pile + 1, photos[0], photos),
        (pile, photos[1], photos),
        (pile, photos[0], photos[:1]),
    ):
        _refused(_keep_pick(http, pile_id, pick, ids), 409, "pile_changed", CHANGED)
    assert flags(rows.catalog) == [SET_ASIDE, NONE]


@pytest.mark.parametrize(
    "body",
    [
        {"photo_ids": [1, 2]},
        {"pick_photo_id": 1},
        {"pick_photo_id": 1, "photo_ids": [1, 2], "mark": "keep"},
        {"pick_photo_id": "1", "photo_ids": [1, 2]},
        {"pick_photo_id": True, "photo_ids": [1, 2]},
        {"pick_photo_id": 1, "photo_ids": [1, 2.0]},
        {"pick_photo_id": 1, "photo_ids": []},
        {"pick_photo_id": 2**63, "photo_ids": [1, 2]},
    ],
)
def test_keep_our_pick_is_strict(rows: Rows, http: TestClient, body: object) -> None:
    pile, _ = make_pile(rows, NONE, NONE)
    _invalid(http.post(f"/api/piles/{pile}/keep-pick", json=body))
    assert flags(rows.catalog) == [NONE, NONE]


def test_a_pile_regrouped_since_it_was_read(api: Api) -> None:
    """The new pile can have the old one's id. Only what is in it tells them apart."""
    here = f"/api/libraries/{api.lib.lib}/piles"
    pile = api.get(here, limit=1)["piles"][0]
    pick, ids = pile["pick_photo_id"], [p["id"] for p in pile["photos"]]
    with api.lib.cat.write() as conn:
        conn.execute(
            "UPDATE analysis SET sharpness = 0, highlights = 1 "
            "WHERE file_id IN (SELECT id FROM files WHERE photo_id = ?)",
            (pick,),
        )
    group_library(api.lib.cat, api.lib.lib)
    now = api.get(here, limit=1)["piles"][0]
    assert now["id"] == pile["id"]
    assert now["pick_photo_id"] != pick
    _refused(_keep_pick(api.http, pile["id"], pick, ids), 409, "pile_changed", CHANGED)
    assert set(flags(api.lib.cat)) == {NONE}

    ids = [p["id"] for p in now["photos"]]
    answer = _keep_pick(api.http, now["id"], now["pick_photo_id"], ids).json()
    assert answer["kept"] == [now["pick_photo_id"]]
    assert sorted([*answer["kept"], *answer["set_aside"]]) == sorted(ids)
    assert not api.get(here, limit=1)["piles"][0]["left"]


# --- Keep this copy -------------------------------------------------------------------------


def test_a_copy_set_regrouped_since_it_was_read(api: Api) -> None:
    """The twin of the pile test: the set keeps its id but not its copies."""
    here = f"/api/libraries/{api.lib.lib}/copies"
    sets = api.get(here, limit=100)["sets"]
    [big] = [s for s in sets if len(s["photos"]) == 3]
    pick, ids = big["keeper_photo_id"], [p["id"] for p in big["photos"]]
    with api.lib.cat.write() as conn:  # one copy has left the set
        conn.execute(
            "DELETE FROM copy_members WHERE copy_set_id = ? AND photo_id = ?", (big["id"], ids[-1])
        )
    now = {s["id"]: s for s in api.get(here, limit=100)["sets"]}
    assert len(now[big["id"]]["photos"]) == 2
    _refused(_keep_copy(api.http, big["id"], pick, ids), 409, "copies_changed", COPIES_CHANGED)
    assert set(flags(api.lib.cat)) == {NONE}

    fresh = [p["id"] for p in now[big["id"]]["photos"]]
    answer = _keep_copy(api.http, big["id"], pick, fresh).json()
    assert answer["kept"] == [pick] and answer["set_aside"] == fresh[1:]


def test_keep_this_copy(rows: Rows, http: TestClient) -> None:
    copy_set, (a, b, c) = make_copies(rows, NONE, SET_ASIDE, KEEP)
    _is(_keep_copy(http, copy_set, b, [a, b, c]), 200, {"kept": [b], "set_aside": [a]})
    assert flags(rows.catalog) == [SET_ASIDE, KEEP, KEEP]
    _is(_keep_copy(http, copy_set, b, [a, b, c]), 200, {"kept": [], "set_aside": []})


def test_keep_this_copy_refusals(rows: Rows, http: TestClient) -> None:
    copy_set, (a, b, c) = make_copies(rows, NONE, NONE, NONE)
    for set_id, photo, ids in (
        (copy_set + 1, a, [a, b, c]),  # no such set
        (copy_set, a, [a, b]),  # one more has joined
        (copy_set, a, [a, b, c, 99]),  # one has left
        (copy_set, 99, [a, b, c]),  # not one of them
    ):
        _refused(_keep_copy(http, set_id, photo, ids), 409, "copies_changed", COPIES_CHANGED)
    rows.hold(1, c)
    _refused(_keep_copy(http, copy_set, a, [a, b, c]), 409, "copies_changed", COPIES_CHANGED)
    assert flags(rows.catalog) == [NONE] * 3


@pytest.mark.parametrize(
    "body",
    [
        {"photo_ids": [1, 2]},
        {"photo_id": 1},
        {"photo_id": 1, "photo_ids": [1, 2], "mark": "keep"},
        {"photo_id": "1", "photo_ids": [1, 2]},
        {"photo_id": 0, "photo_ids": [1, 2]},
        {"photo_id": True, "photo_ids": [1, 2]},
        {"photo_id": 1, "photo_ids": ["1", 2]},
        {"photo_id": 1, "photo_ids": []},
        {"photo_id": 1, "photo_ids": "12"},
    ],
)
def test_keep_this_copy_is_strict(rows: Rows, http: TestClient, body: object) -> None:
    copy_set, _ = make_copies(rows, NONE, NONE)
    _invalid(http.post(f"/api/copy-sets/{copy_set}/keep", json=body))
    assert flags(rows.catalog) == [NONE, NONE]


def test_keep_this_copy_needs_the_token(rows: Rows, http: TestClient) -> None:
    copy_set, (a, b) = make_copies(rows, NONE, NONE)
    del http.headers[TOKEN_HEADER]
    assert _keep_copy(http, copy_set, a, [a, b]).status_code == 403
    assert flags(rows.catalog) == [NONE, NONE]


@pytest.mark.parametrize("kind", REMOVAL_KINDS)
def test_no_keep_copy_during_a_removal(
    rows: Rows, ctx: ServerContext, http: TestClient, slow: Slow, kind: JobKind
) -> None:
    copy_set, (a, b) = make_copies(rows, NONE, NONE)
    ctx.jobs.start(kind, 1, slow, stoppable=False)
    _refused(_keep_copy(http, copy_set, a, [a, b]), 409, "busy", BUSY)
    assert flags(rows.catalog) == [NONE, NONE]
    slow.leave.set()
    _ended(ctx.jobs)
    _is(_keep_copy(http, copy_set, a, [a, b]), 200, {"kept": [a], "set_aside": [b]})


# --- While something else runs --------------------------------------------------------------


@pytest.mark.parametrize("kind", REMOVAL_KINDS)
def test_no_marks_during_a_removal(
    rows: Rows, ctx: ServerContext, http: TestClient, slow: Slow, kind: JobKind
) -> None:
    pile, photos = make_pile(rows, NONE, NONE)
    ctx.jobs.start(kind, 1, slow, stoppable=False)
    _refused(_mark(http, photos, "keep"), 409, "busy", BUSY)
    _refused(_keep_pick(http, pile, photos[0], photos), 409, "busy", BUSY)
    assert flags(rows.catalog) == [NONE, NONE]
    slow.leave.set()
    _ended(ctx.jobs)
    _is(_mark(http, photos, "keep"), 200, {"changed": 2})


def test_marks_during_an_update(
    rows: Rows, ctx: ServerContext, http: TestClient, slow: Slow
) -> None:
    pile, photos = make_pile(rows, NONE, NONE)
    ctx.jobs.start("update", 1, slow, stoppable=True)
    _is(_mark(http, photos[1:], "keep"), 200, {"changed": 1})
    _is(_keep_pick(http, pile, photos[0], photos), 200, {"kept": photos[:1], "set_aside": []})
    assert flags(rows.catalog) == [KEEP, KEEP]
    slow.leave.set()
    _ended(ctx.jobs)


@pytest.mark.parametrize(
    "decide",
    [
        lambda http, pile, photos: _mark(http, photos[:1], "keep"),
        lambda http, pile, photos: _keep_pick(http, pile, photos[0], photos),
    ],
    ids=["mark", "keep-pick"],
)
def test_a_removal_waits_for_a_mark_being_saved(
    rows: Rows,
    ctx: ServerContext,
    http: TestClient,
    decide: Callable[[TestClient, int, list[int]], Any],
) -> None:
    pile, photos = make_pile(rows, NONE, NONE)
    seen: list[list[int]] = []

    def removal(control: JobControl) -> dict[str, object]:
        seen.append(flags(rows.catalog))
        return {}

    with ThreadPoolExecutor(2) as pool:
        with rows.catalog.write():  # the mark gets this far and waits
            marking = pool.submit(decide, http, pile, photos)
            _until(lambda: ctx.jobs._marking, "the route to start marking")
            started = pool.submit(ctx.jobs.start, "move", 1, removal, stoppable=False)
            with pytest.raises(TimeoutError):
                started.result(0.2)
        assert marking.result(30).status_code == 200
        started.result(30)
    _ended(ctx.jobs)
    assert seen[0][0] == KEEP


# --- Preferences ----------------------------------------------------------------------------


def test_preferences(http: TestClient) -> None:
    _is(http.get("/api/preferences"), 200, {"theme": "system"})
    for theme in ("dark", "light", "system", "dark"):
        _is(http.put("/api/preferences", json={"theme": theme}), 200, {"theme": theme})
        _is(http.get("/api/preferences"), 200, {"theme": theme})


@pytest.mark.parametrize(
    "body", [{}, {"theme": "sepia"}, {"theme": None}, {"theme": "dark", "size": 1}, []]
)
def test_preferences_are_strict(http: TestClient, body: object) -> None:
    http.put("/api/preferences", json={"theme": "light"})
    _invalid(http.put("/api/preferences", json=body))
    _is(http.get("/api/preferences"), 200, {"theme": "light"})


# --- The launch token -----------------------------------------------------------------------


def test_deciding_needs_the_token(rows: Rows, http: TestClient) -> None:
    pile, photos = make_pile(rows, NONE, NONE)
    del http.headers[TOKEN_HEADER]
    for response in (
        _mark(http, photos, "keep"),
        _keep_pick(http, pile, photos[0], photos),
        http.put("/api/preferences", json={"theme": "dark"}),
    ):
        assert response.status_code == 403
    assert flags(rows.catalog) == [NONE, NONE]
    assert http.get("/api/preferences").json() == {"theme": "system"}
