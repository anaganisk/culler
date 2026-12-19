from __future__ import annotations

import sqlite3
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

import pytest

from culler.catalog import marks
from culler.catalog.browse import NotFound
from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, NONE, SET_ASIDE, set_aside_ids, set_flag
from tests import test_browse
from tests.test_browse import Rows

rows = test_browse.rows


def seed(cat: Catalog, n: int = 4) -> int:
    with cat.write() as conn:
        conn.execute("INSERT INTO libraries (root, added_at) VALUES ('/x', 1.0)")
        for i in range(n):
            conn.execute(
                "INSERT INTO photos (library_id, folder, key) VALUES (1, '', ?)", (f"k{i}",)
            )
    return 1


def flags(cat: Catalog) -> list[int]:
    return [int(r[0]) for r in cat.conn.execute("SELECT flag FROM photos ORDER BY id")]


def test_set_and_clear(catalog: Catalog) -> None:
    seed(catalog)
    assert set_flag(catalog, [1, 2], SET_ASIDE) == 2
    assert set_flag(catalog, [3], KEEP) == 1
    assert flags(catalog) == [-1, -1, 1, 0]
    assert set_flag(catalog, [1, 3], NONE) == 2
    assert flags(catalog) == [0, -1, 0, 0]


def test_set_flag_rejects_a_bad_flag(catalog: Catalog) -> None:
    seed(catalog)
    with pytest.raises(ValueError):
        set_flag(catalog, [1], 2)
    assert flags(catalog) == [0, 0, 0, 0]


def test_database_rejects_a_bad_flag(catalog: Catalog) -> None:
    seed(catalog)
    with pytest.raises(sqlite3.IntegrityError), catalog.write() as conn:
        conn.execute("UPDATE photos SET flag = 5 WHERE id = 1")


def test_set_aside_ids_skips_missing_and_held(catalog: Catalog) -> None:
    lib = seed(catalog, 5)
    set_flag(catalog, [5, 4, 3, 2, 1], SET_ASIDE)
    set_flag(catalog, [], SET_ASIDE)
    with catalog.write() as conn:
        conn.execute("UPDATE photos SET status = 'missing' WHERE id = 2")
        conn.execute(
            "INSERT INTO batches (id, library_id, folder, created_at, state) "
            "VALUES (1, 1, 'b', 1.0, 'held')"
        )
        conn.execute("UPDATE photos SET held_batch_id = 1 WHERE id = 3")
    assert set_aside_ids(catalog.conn, lib) == [1, 4, 5]


# --- Marking what the user sees -------------------------------------------------------------


def test_mark_photos(rows: Rows) -> None:
    library = rows.library()
    a, b, c = (rows.photo(library) for _ in range(3))
    assert marks.mark_photos(rows.catalog, [a, b, a], KEEP) == 2
    assert marks.mark_photos(rows.catalog, [b, c], KEEP) == 1  # only those that changed
    assert marks.mark_photos(rows.catalog, [b], SET_ASIDE) == 1
    assert marks.mark_photos(rows.catalog, [c], NONE) == 1
    assert flags(rows.catalog) == [KEEP, SET_ASIDE, NONE]
    with pytest.raises(ValueError):
        marks.mark_photos(rows.catalog, [a], 2)


def test_mark_photos_is_all_or_nothing(rows: Rows) -> None:
    library = rows.library()
    here, held = rows.photo(library), rows.photo(library, flag=SET_ASIDE)
    gone = rows.photo(library, missing=True)
    rows.hold(library, held)
    for other in (held, gone, 99):
        for ids in ([here, other], [other, here]):
            with pytest.raises(NotFound):
                marks.mark_photos(rows.catalog, ids, KEEP)
    assert flags(rows.catalog) == [NONE, SET_ASIDE, NONE]


# --- Stars ----------------------------------------------------------------------------------


def ratings(cat: Catalog) -> list[int]:
    return [int(r[0]) for r in cat.conn.execute("SELECT rating FROM photos ORDER BY id")]


def test_rate_photos(rows: Rows) -> None:
    library = rows.library()
    a, b, c = (rows.photo(library) for _ in range(3))
    assert marks.rate_photos(rows.catalog, [a, b, a], 4) == 2
    assert marks.rate_photos(rows.catalog, [b, c], 4) == 1  # only those that changed
    assert marks.rate_photos(rows.catalog, [b], 1) == 1
    assert marks.rate_photos(rows.catalog, [c], 5) == 1
    assert ratings(rows.catalog) == [4, 1, 5]
    assert marks.rate_photos(rows.catalog, [a, c], 0) == 2
    assert ratings(rows.catalog) == [0, 1, 0]
    for bad in (-1, 6):
        with pytest.raises(ValueError):
            marks.rate_photos(rows.catalog, [a], bad)
    assert ratings(rows.catalog) == [0, 1, 0]


def test_rate_photos_is_all_or_nothing(rows: Rows) -> None:
    library = rows.library()
    here, held = rows.photo(library), rows.photo(library, flag=SET_ASIDE)
    gone = rows.photo(library, missing=True)
    rows.hold(library, held)
    for other in (held, gone, 99):
        for ids in ([here, other], [other, here]):
            with pytest.raises(NotFound):
                marks.rate_photos(rows.catalog, ids, 3)
    assert ratings(rows.catalog) == [0, 0, 0]


def test_stars_and_marks_are_independent(rows: Rows) -> None:
    """Stars never mark, a mark never stars, and a set-aside photo may have stars."""
    library = rows.library()
    a, b = rows.photo(library), rows.photo(library)
    marks.rate_photos(rows.catalog, [a, b], 5)
    assert flags(rows.catalog) == [NONE, NONE]
    marks.mark_photos(rows.catalog, [a], SET_ASIDE)
    marks.mark_photos(rows.catalog, [b], KEEP)
    assert ratings(rows.catalog) == [5, 5]
    marks.rate_photos(rows.catalog, [a, b], 0)
    assert flags(rows.catalog) == [SET_ASIDE, KEEP]
    marks.rate_photos(rows.catalog, [a], 2)
    marks.mark_photos(rows.catalog, [a, b], NONE)
    assert (flags(rows.catalog), ratings(rows.catalog)) == ([NONE, NONE], [2, 0])
    assert set_aside_ids(rows.conn, library) == []


# --- Keep our pick --------------------------------------------------------------------------


def make_pile(rows: Rows, *given: int) -> tuple[int, list[int]]:
    """A pile with these marks, best first. Its first photo is Our pick."""
    library = rows.library()
    photos = [rows.photo(library, flag=flag) for flag in given]
    return rows.pile(library, {p: 1.0 - i / 10 for i, p in enumerate(photos)}, photos[0]), photos


def test_keep_pick_keeps_it_and_sets_the_rest_aside(rows: Rows) -> None:
    pile, photos = make_pile(rows, NONE, NONE, NONE)
    rows.photo(1)  # not in the pile
    result = marks.keep_pick(rows.catalog, pile, photos[0], photos[::-1])  # in any order
    assert result == marks.KeepPickResult(kept=photos[:1], set_aside=photos[1:])
    assert flags(rows.catalog) == [KEEP, SET_ASIDE, SET_ASIDE, NONE]
    assert marks.keep_pick(rows.catalog, pile, photos[0], photos) == marks.KeepPickResult([], [])


def test_keep_pick_leaves_earlier_marks(rows: Rows) -> None:
    pile, photos = make_pile(rows, NONE, KEEP, SET_ASIDE, NONE)
    result = marks.keep_pick(rows.catalog, pile, photos[0], photos)
    assert result == marks.KeepPickResult(kept=[photos[0]], set_aside=[photos[3]])
    assert flags(rows.catalog) == [KEEP, KEEP, SET_ASIDE, SET_ASIDE]


def test_keep_pick_when_it_was_kept_already(rows: Rows) -> None:
    pile, photos = make_pile(rows, KEEP, NONE)
    result = marks.keep_pick(rows.catalog, pile, photos[0], photos)
    assert result == marks.KeepPickResult(kept=[], set_aside=[photos[1]])


def test_keep_pick_refuses_a_pick_that_was_set_aside(rows: Rows) -> None:
    pile, photos = make_pile(rows, SET_ASIDE, NONE, KEEP)
    with pytest.raises(marks.PickSetAside):
        marks.keep_pick(rows.catalog, pile, photos[0], photos)
    assert flags(rows.catalog) == [SET_ASIDE, NONE, KEEP]


def test_keep_pick_refuses_anything_but_the_pile_as_it_is(rows: Rows) -> None:
    pile, photos = make_pile(rows, NONE, NONE, NONE)
    stranger = rows.photo(1)
    a, b, c = photos
    for pile_id, pick, ids in (
        (pile + 1, a, photos),  # no such pile
        (pile, b, photos),  # another pick
        (pile, stranger, [*photos, stranger]),
        (pile, a, [a, b]),  # one more has joined
        (pile, a, [*photos, stranger]),  # one has left
        (pile, a, [a, b, stranger]),
        (pile, a, [a, b, b]),
        (pile, a, [a, b, c, c]),
        (pile, a, []),
    ):
        with pytest.raises(marks.PileChanged):
            marks.keep_pick(rows.catalog, pile_id, pick, ids)
    assert flags(rows.catalog) == [NONE] * 4


def test_keep_pick_goes_by_the_pile_as_it_is_shown(rows: Rows) -> None:
    """Without the photos that are held or gone. The best one left takes the pick's place."""
    pile, photos = make_pile(rows, NONE, NONE, NONE, NONE)
    pick, best, gone, last = photos
    rows.hold(1, pick)
    rows.conn.execute("UPDATE photos SET status = 'missing' WHERE id = ?", (gone,))
    for wrong_pick, ids in ((pick, photos), (pick, [best, last]), (best, photos)):
        with pytest.raises(marks.PileChanged):
            marks.keep_pick(rows.catalog, pile, wrong_pick, ids)
    result = marks.keep_pick(rows.catalog, pile, best, [best, last])
    assert result == marks.KeepPickResult(kept=[best], set_aside=[last])
    assert flags(rows.catalog) == [NONE, KEEP, NONE, SET_ASIDE]
    rows.hold(1, last)  # one photo is no pile
    with pytest.raises(marks.PileChanged):
        marks.keep_pick(rows.catalog, pile, best, [best])


# --- Keep this copy -------------------------------------------------------------------------


def make_copies(rows: Rows, *given: int) -> tuple[int, list[int]]:
    """A copy set with these marks. Its first photo is the keeper."""
    library = rows.library()
    photos = [rows.photo(library, flag=flag) for flag in given]
    return rows.copies(library, photos, photos[0]), photos


def test_keep_copy_keeps_it_and_sets_the_rest_aside(rows: Rows) -> None:
    copy_set, (a, b, c) = make_copies(rows, NONE, NONE, NONE)
    rows.photo(1)  # not in the set
    result = marks.keep_copy(rows.catalog, copy_set, a, [c, b, a])  # in any order
    assert result == marks.KeepPickResult(kept=[a], set_aside=[b, c])
    assert flags(rows.catalog) == [KEEP, SET_ASIDE, SET_ASIDE, NONE]
    assert marks.keep_copy(rows.catalog, copy_set, a, [a, b, c]) == marks.KeepPickResult([], [])


def test_keep_copy_keeps_a_copy_that_was_set_aside(rows: Rows) -> None:
    copy_set, (a, b, c) = make_copies(rows, NONE, SET_ASIDE, NONE)
    result = marks.keep_copy(rows.catalog, copy_set, b, [a, b, c])
    assert result == marks.KeepPickResult(kept=[b], set_aside=[a, c])
    assert flags(rows.catalog) == [SET_ASIDE, KEEP, SET_ASIDE]


def test_keep_copy_leaves_other_marks(rows: Rows) -> None:
    copy_set, (a, b, c) = make_copies(rows, NONE, NONE, KEEP)
    result = marks.keep_copy(rows.catalog, copy_set, a, [a, b, c])
    assert result == marks.KeepPickResult(kept=[a], set_aside=[b])
    assert flags(rows.catalog) == [KEEP, SET_ASIDE, KEEP]


def test_keep_copy_refuses_anything_but_the_set_as_it_is(rows: Rows) -> None:
    copy_set, (a, b, c) = make_copies(rows, NONE, NONE, NONE)
    stranger = rows.photo(1)
    for set_id, photo, ids in (
        (copy_set + 1, a, [a, b, c]),  # no such set
        (copy_set, a, [a, b]),  # one more has joined
        (copy_set, a, [a, b, c, stranger]),  # one has left
        (copy_set, a, [a, b, stranger]),
        (copy_set, a, [a, b, b]),
        (copy_set, stranger, [a, b, c]),  # not one of them
        (copy_set, a, []),
    ):
        with pytest.raises(marks.CopiesChanged):
            marks.keep_copy(rows.catalog, set_id, photo, ids)
    rows.hold(1, c)  # held copies are not shown
    with pytest.raises(marks.CopiesChanged):
        marks.keep_copy(rows.catalog, copy_set, a, [a, b, c])
    rows.hold(1, b)  # one copy is no set
    with pytest.raises(marks.CopiesChanged):
        marks.keep_copy(rows.catalog, copy_set, a, [a])
    assert flags(rows.catalog) == [NONE] * 4


def test_a_copy_set_is_compared_in_the_transaction_that_marks_it(rows: Rows) -> None:
    copy_set, (a, b, c) = make_copies(rows, NONE, NONE, NONE)
    with pytest.raises(marks.CopiesChanged):
        _while_waiting(
            rows.catalog,
            "DELETE FROM copy_members WHERE photo_id = ?",
            (c,),
            lambda: marks.keep_copy(rows.catalog, copy_set, a, [a, b, c]),
        )
    assert flags(rows.catalog) == [NONE] * 3


def _while_waiting(
    catalog: Catalog, change: str, args: tuple[int, ...], mark: Callable[[], object]
) -> None:
    """Make a change that `mark` only finds out about once it has the write lock."""
    entered = threading.Event()

    def call() -> object:
        assert catalog.conn  # opened before it has to be quick
        entered.set()
        return mark()

    with ThreadPoolExecutor(1) as pool:
        with catalog.write() as conn:
            conn.execute(change, args)
            waiting = pool.submit(call)
            assert entered.wait(30)
            with pytest.raises(TimeoutError):
                waiting.result(0.2)
        waiting.result(30)


def test_a_pile_is_compared_in_the_transaction_that_marks_it(rows: Rows) -> None:
    pile, photos = make_pile(rows, NONE, NONE, NONE)
    with pytest.raises(marks.PileChanged):
        _while_waiting(
            rows.catalog,
            "UPDATE stacks SET pick_photo_id = ?",
            (photos[1],),
            lambda: marks.keep_pick(rows.catalog, pile, photos[0], photos),
        )
    assert flags(rows.catalog) == [NONE] * 3


def test_a_mark_saved_meanwhile_survives_keep_pick(rows: Rows) -> None:
    pile, photos = make_pile(rows, NONE, NONE, NONE)
    _while_waiting(
        rows.catalog,
        "UPDATE photos SET flag = 1 WHERE id = ?",
        (photos[2],),
        lambda: marks.keep_pick(rows.catalog, pile, photos[0], photos),
    )
    assert flags(rows.catalog) == [KEEP, SET_ASIDE, KEEP]


def test_photos_are_looked_up_in_the_transaction_that_marks_them(rows: Rows) -> None:
    library = rows.library()
    photos = [rows.photo(library) for _ in range(2)]
    with pytest.raises(NotFound):
        _while_waiting(
            rows.catalog,
            "UPDATE photos SET status = 'missing' WHERE id = ?",
            (photos[1],),
            lambda: marks.mark_photos(rows.catalog, photos, KEEP),
        )
    assert flags(rows.catalog) == [NONE, NONE]
