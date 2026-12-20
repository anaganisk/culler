"""Browsing queries (culler/catalog/browse.py) on small catalogs written by hand."""

from __future__ import annotations

import ast
import itertools
import sqlite3
import struct
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from culler.analyze import decode, hashing, worker
from culler.analyze.metrics import ANALYZER_VERSION
from culler.analyze.runner import analyze_library, source_file
from culler.catalog import browse
from culler.catalog.browse import PhotoFile
from culler.catalog.db import Catalog
from culler.catalog.marks import KEEP, NONE, SET_ASIDE, set_flag
from culler.group.notes import Measures, pile_notes
from culler.scan.pairing import role_of
from culler.scan.scanner import add_library, scan_library
from tests.bench import limit as time_limit
from tests.fixtures import assert_in_temp
from tests.fixtures.images import encode_heic, encode_jpeg, fake_raw, resize, scene
from tests.fixtures.library import build_stub_library
from tests.server_client import client, make_ctx


class Rows:
    """Writes catalog rows. No files exist: browsing never looks at the disk."""

    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog
        self.conn = catalog.conn
        self._n = itertools.count(1)

    def library(self, root: str = "/photos/Trips") -> int:
        return self._insert("INSERT INTO libraries (root, added_at) VALUES (?, 1)", root)

    def photo(
        self,
        library: int,
        *names: str,
        folder: str = "",
        taken: str | None = None,
        camera: str | None = None,
        flag: int = NONE,
        size: int = 10,
        missing: bool = False,
        rating: int = 0,
    ) -> int:
        """A photo with these files. The measured one gets an analysis row."""
        names = names or (f"IMG_{next(self._n):04d}.JPG",)
        photo = self._insert(
            "INSERT INTO photos (library_id, folder, key, flag, status, rating) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            library,
            folder,
            f"key {next(self._n)}",
            flag,
            "missing" if missing else "present",
            rating,
        )
        for name in names:
            self.file(library, photo, f"{folder}/{name}" if folder else name, size, missing)
        found = source_file(self.catalog, photo)
        if found is not None:
            self._insert(
                "INSERT INTO analysis (file_id, taken_at, camera, thumb, version, analyzed_at) "
                "VALUES (?, ?, ?, ?, ?, 1)",
                found[0],
                taken,
                camera,
                f"thumbs/{found[0]}.jpg",
                ANALYZER_VERSION,
            )
        return photo

    def measure(
        self,
        photo: int,
        sharpness: float | None,
        highlights: float | None = 0.0,
        shadows: float | None = 0.0,
        error: str | None = None,
    ) -> None:
        """What analysis measured of the photo's measured file."""
        self.conn.execute(
            "UPDATE analysis SET sharpness = ?, highlights = ?, shadows = ?, error = ? "
            "WHERE file_id IN (SELECT id FROM files WHERE photo_id = ?)",
            (sharpness, highlights, shadows, error, photo),
        )

    def file(
        self, library: int, photo: int, rel: str, size: int = 10, missing: bool = False
    ) -> int:
        return self._insert(
            "INSERT INTO files (library_id, photo_id, rel_path, role, size, mtime_ns, state) "
            "VALUES (?, ?, ?, ?, ?, 1, ?)",
            library,
            photo,
            rel,
            role_of(rel),
            size,
            "missing" if missing else "present",
        )

    def pile(self, library: int, scores: dict[int, float], pick: int, kind: str = "burst") -> int:
        pile = self._insert(
            "INSERT INTO stacks (library_id, kind, pick_photo_id) VALUES (?, ?, ?)",
            library,
            kind,
            pick,
        )
        for photo, score in scores.items():
            self._insert("INSERT INTO stack_members VALUES (?, ?, ?)", pile, photo, score)
        return pile

    def copies(self, library: int, photos: list[int], keeper: int) -> int:
        copy_set = self._insert(
            "INSERT INTO copy_sets (library_id, keeper_photo_id) VALUES (?, ?)", library, keeper
        )
        for photo in photos:
            self._insert("INSERT INTO copy_members VALUES (?, ?)", copy_set, photo)
        return copy_set

    def hold(self, library: int, *photos: int) -> int:
        batch = self._insert(
            "INSERT INTO batches (library_id, folder, created_at, state) VALUES (?, ?, 1, 'held')",
            library,
            f"batch {next(self._n)}",
        )
        for photo in photos:
            self._insert(
                "INSERT INTO batch_files SELECT ?, photo_id, id, rel_path, size, mtime_ns, 1 "
                "FROM files WHERE photo_id = ?",
                batch,
                photo,
            )
            self._insert("UPDATE photos SET held_batch_id = ? WHERE id = ?", batch, photo)
        return batch

    def _insert(self, sql: str, *args: object) -> int:
        return int(self.conn.execute(sql, args).lastrowid or 0)


@pytest.fixture
def rows(catalog: Catalog) -> Rows:
    return Rows(catalog)


def _ids(page: browse.PhotoPage) -> list[int]:
    return [p.id for p in page.photos]


# --- The main file's name ------------------------------------------------------------------


def _files(*paths: str) -> list[PhotoFile]:
    return [PhotoFile(i, p, role_of(p) or "", 1) for i, p in enumerate(paths, 1)]


@pytest.mark.parametrize(
    ("paths", "name"),
    [
        (["a/IMG.CR3", "a/IMG.HEIC", "a/IMG.png", "a/IMG.JPG"], "IMG.JPG"),
        (["a/IMG.CR3", "a/IMG.png", "a/IMG.HEIC"], "IMG.HEIC"),
        (["a/IMG.CR3", "a/IMG.png"], "IMG.png"),
        (["a/IMG.xmp", "a/IMG.CR3"], "IMG.CR3"),
        (["a/IMG.jpg", "a/IMG.JPG"], "IMG.JPG"),  # a tie: by path
        (["été/Jalapeño 1.jpg"], "Jalapeño 1.jpg"),
    ],
)
def test_main_name(paths: list[str], name: str) -> None:
    assert browse.main_name(_files(*paths)) == name


def test_photo_files_of_more_photos_than_one_statement_takes(rows: Rows) -> None:
    library = rows.library()
    photo = rows.photo(library, "a.jpg", "a.cr3", "a.xmp")
    files = browse.photo_files(rows.conn, [*range(1_000, 40_000), photo])
    assert {k: [f.rel_path for f in v] for k, v in files.items()} == {
        photo: ["a.jpg", "a.cr3", "a.xmp"]
    }


@pytest.mark.parametrize(
    "names",
    [
        ("a.cr3", "a.jpg"),
        ("a.cr3", "a.png", "a.heic"),
        ("a.xmp", "a.cr3"),
        ("a.jpg", "a.JPG", "a.cr3"),  # a tie: the file catalogued first
        ("a.nef", "a.cr3"),
    ],
)
def test_pictures_come_from_the_file_analysis_measured(rows: Rows, names: tuple[str, ...]) -> None:
    photo = rows.photo(rows.library(), *names)
    source = source_file(rows.catalog, photo)
    assert source is not None
    assert browse.thumb(rows.conn, photo) == f"thumbs/{source[0]}.jpg"


# --- Photos --------------------------------------------------------------------------------


def test_photos_in_capture_order_then_id_without_a_time_last(rows: Rows) -> None:
    library = rows.library()
    late = rows.photo(library, taken="2024-06-01 10:00:01")
    unknown = rows.photo(library)
    subsecond = rows.photo(library, taken="2024-06-01 10:00:00.500")
    tie_a = rows.photo(library, taken="2024-06-01 10:00:00")
    tie_b = rows.photo(library, taken="2024-06-01 10:00:00")
    other = rows.photo(rows.library("/photos/Other"), taken="2024-06-01 10:00:00")
    order = [tie_a, tie_b, subsecond, late, unknown]
    assert _ids(browse.photos_page(rows.conn, library, limit=10)) == order
    for limit in (1, 2, 3, 5):
        seen: list[int] = []
        after: int | None = None
        while True:
            page = browse.photos_page(rows.conn, library, after=after, limit=limit)
            assert page.total == 5
            assert len(page.photos) <= limit
            seen += _ids(page)
            after = page.next
            if after is None:
                break
        assert seen == order
    with pytest.raises(browse.NotFound):
        browse.photos_page(rows.conn, library, after=other, limit=1)
    with pytest.raises(browse.NotFound):
        browse.photos_page(rows.conn, library, after=999, limit=1)


def test_photos_leave_out_held_and_missing_and_filter_by_mark(rows: Rows) -> None:
    library = rows.library()
    keep = rows.photo(library, flag=KEEP)
    none = rows.photo(library)
    aside = rows.photo(library, flag=SET_ASIDE)
    rows.photo(library, missing=True)
    rows.hold(library, rows.photo(library, flag=SET_ASIDE))
    assert _ids(browse.photos_page(rows.conn, library, limit=9)) == [keep, none, aside]
    for flag, photo in ((KEEP, keep), (NONE, none), (SET_ASIDE, aside)):
        page = browse.photos_page(rows.conn, library, flag=flag, limit=9)
        assert (_ids(page), page.total, page.next) == ([photo], 1, None)


def _by(rows: Rows, library: int, limit: int = 9, **kw: Any) -> list[int]:
    return _ids(browse.photos_page(rows.conn, library, limit=limit, **kw))


def test_photos_by_month(rows: Rows) -> None:
    library = rows.library()
    june = [rows.photo(library, taken=f"2024-06-0{i} 10:00:00") for i in (3, 1, 2)]
    rows.photo(library, taken="2024-05-31 23:59:59.999")
    rows.photo(library, taken="2024-07-01 00:00:00")
    rows.photo(library)
    rows.photo(rows.library("/photos/Other"), taken="2024-06-01 10:00:00")
    in_time = [june[1], june[2], june[0]]
    assert _by(rows, library, month="2024-06") == in_time
    assert browse.photos_page(rows.conn, library, month="2024-06", limit=9).total == 3
    first = browse.photos_page(rows.conn, library, month="2024-06", limit=2)
    assert (_ids(first), first.next, first.total) == (in_time[:2], in_time[1], 3)
    second = browse.photos_page(rows.conn, library, month="2024-06", after=first.next, limit=2)
    assert (_ids(second), second.next, second.total) == (in_time[2:], None, 3)
    assert _by(rows, library, month="2023-06") == []


def test_photos_without_a_time(rows: Rows) -> None:
    library = rows.library()
    rows.photo(library, taken="2024-06-01 10:00:00")
    a, b = rows.photo(library), rows.photo(library)
    page = browse.photos_page(rows.conn, library, month="", limit=9)
    assert (_ids(page), page.total) == ([a, b], 2)


def test_photos_by_camera(rows: Rows) -> None:
    library = rows.library()
    odd = "Canon <b>R5</b> \u00e9"
    canon = rows.photo(library, camera="Canon R5", taken="2024-06-01 10:00:00")
    lower = rows.photo(library, camera="canon r5", taken="2024-06-01 10:00:01")
    html = rows.photo(library, camera=odd, taken="2024-06-01 10:00:02")
    none = rows.photo(library, taken="2024-06-01 10:00:03")
    empty = rows.photo(library, camera="", taken="2024-06-01 10:00:04")
    assert _by(rows, library, camera="Canon R5") == [canon]  # exact, case-sensitive
    assert _by(rows, library, camera="canon r5") == [lower]
    assert _by(rows, library, camera=odd) == [html]
    assert _by(rows, library, camera="Canon") == []
    assert _by(rows, library, camera="") == [none, empty]
    page = browse.photos_page(rows.conn, library, camera="", limit=1)
    assert (page.total, page.next) == (2, none)
    assert [
        p.camera for p in browse.photos_page(rows.conn, library, camera=odd, limit=9).photos
    ] == [odd]


def test_a_time_with_no_real_month_counts_as_no_time(rows: Rows) -> None:
    """EXIF can say month 13 or 00. Nothing the month filter accepts matches it."""
    library = rows.library()
    good = rows.photo(library, taken="2024-06-01 10:00:00")
    bad = [rows.photo(library, taken=t) for t in ("2024-13-01 10:00:00", "2024-00-09 10:00:00")]
    none = rows.photo(library)
    assert _by(rows, library, month="") == [bad[1], bad[0], none]  # by time, then none
    assert _by(rows, library, month="2024-06") == [good]
    found = browse.photo_filters(rows.conn, library)
    assert (found.months, found.no_time) == ((("2024-06", 1),), 3)


def test_a_month_that_isnt_digits_counts_as_no_time(rows: Rows) -> None:
    """'0a' sorts between '01' and '12' as text; it is still no month the filter accepts."""
    library = rows.library()
    good = rows.photo(library, taken="2024-06-01 10:00:00")
    odd = ("2024-0a-01 10:00:00", "2024-1:-01 10:00:00", "20x4-06-01 10:00:00")
    bad = [rows.photo(library, taken=t) for t in odd]
    assert _by(rows, library, month="") == bad  # by time, as text
    assert _by(rows, library, month="2024-06") == [good]
    found = browse.photo_filters(rows.conn, library)
    assert (found.months, found.no_time) == ((("2024-06", 1),), 3)


def test_filters_together(rows: Rows) -> None:
    library = rows.library()
    want = rows.photo(library, camera="A", taken="2024-06-01 10:00:00")
    rows.photo(library, camera="A", taken="2024-06-01 10:00:01", flag=KEEP)
    rows.photo(library, camera="B", taken="2024-06-01 10:00:02")
    rows.photo(library, camera="A", taken="2024-07-01 10:00:00")
    rows.photo(library, camera="A")
    page = browse.photos_page(rows.conn, library, month="2024-06", camera="A", flag=NONE, limit=9)
    assert (_ids(page), page.total) == ([want], 1)
    page = browse.photos_page(rows.conn, library, month="", camera="A", limit=9)
    assert page.total == 1
    page = browse.photos_page(rows.conn, library, month="2024-06", camera="A", limit=9)
    assert page.total == 2


def test_photo_filters_counts(rows: Rows) -> None:
    library = rows.library()
    for taken, camera in (
        ("2024-07-02 10:00:00", "Pixel 8"),
        ("2024-06-02 10:00:00", "Canon R5"),
        ("2024-06-03 10:00:00", "Canon R5"),
        ("2024-06-04 10:00:00", "Pixel 8"),
        ("2024-06-05 10:00:00", "A7"),
        ("2023-12-31 23:59:59", "A7"),
        (None, "Pixel 8"),
        ("2024-06-06 10:00:00", None),
        (None, None),
    ):
        rows.photo(library, taken=taken, camera=camera, flag=KEEP if taken is None else NONE)
    rows.photo(library, taken="2020-01-01 00:00:00", camera="Gone", missing=True)
    rows.hold(library, rows.photo(library, taken="2021-01-01 00:00:00", camera="Held"))
    rows.photo(rows.library("/photos/Other"), taken="2019-01-01 00:00:00", camera="Other")
    assert browse.photo_filters(rows.conn, library) == browse.PhotoFilters(
        months=(("2023-12", 1), ("2024-06", 5), ("2024-07", 1)),
        no_time=2,
        cameras=(("Pixel 8", 3), ("A7", 2), ("Canon R5", 2)),
        no_camera=2,
        ratings=_stars(9),
    )
    empty = rows.library("/photos/Empty")
    assert browse.photo_filters(rows.conn, empty) == browse.PhotoFilters((), 0, (), 0, _stars(0))


def test_photo_filters_by_mark(rows: Rows) -> None:
    library = rows.library()
    rows.photo(library, taken="2024-06-02 10:00:00", camera="Canon R5", flag=KEEP)
    rows.photo(library, taken="2024-06-03 10:00:00", camera="A7", flag=KEEP)
    rows.photo(library, camera="A7", flag=KEEP)
    rows.photo(library, taken="2023-01-01 10:00:00", camera="Pixel 8")
    rows.photo(library, taken="2022-01-01 10:00:00", camera="Nikon", flag=SET_ASIDE)
    rows.hold(library, rows.photo(library, taken="2021-01-01 00:00:00", camera="Held", flag=KEEP))
    kept = browse.PhotoFilters(
        months=(("2024-06", 2),),
        no_time=1,
        cameras=(("A7", 2), ("Canon R5", 1)),
        no_camera=0,
        ratings=_stars(3),
    )
    assert browse.photo_filters(rows.conn, library, flag=KEEP) == kept
    aside = browse.photo_filters(rows.conn, library, flag=SET_ASIDE)
    assert aside == browse.PhotoFilters((("2022-01", 1),), 0, (("Nikon", 1),), 0, _stars(1))
    none = browse.photo_filters(rows.conn, library, flag=NONE)
    assert none == browse.PhotoFilters((("2023-01", 1),), 0, (("Pixel 8", 1),), 0, _stars(1))
    every = browse.photo_filters(rows.conn, library)
    assert sum(n for _, n in every.months) + every.no_time == 5


def _stars(none: int, **rated: int) -> tuple[tuple[int, int], ...]:
    """Rating counts for 0 to 5: `none` without stars, `rated` as s1=..., s5=..."""
    return ((0, none), *((n, rated.get(f"s{n}", 0)) for n in range(1, 6)))


# --- Stars ----------------------------------------------------------------------------------


def test_cards_have_their_rating(rows: Rows) -> None:
    """Pages, piles, copies, soft photos, held photos and one photo."""
    library = rows.library()
    a, b, c = (rows.photo(library, rating=r) for r in (4, 0, 2))
    for photo, sharp in ((a, 40.0), (b, 30.0), (c, 2.0)):
        rows.measure(photo, sharp)
    pile = rows.pile(library, {a: 0.9, b: 0.5, c: 0.2}, pick=a)
    d, e = rows.photo(library, rating=5), rows.photo(library, rating=1)
    rows.copies(library, [d, e], keeper=d)
    held = rows.photo(library, flag=SET_ASIDE, rating=3)
    batch = rows.hold(library, held)
    want = {a: 4, b: 0, c: 2, d: 5, e: 1}
    page = browse.photos_page(rows.conn, library, limit=9)
    assert {p.id: p.rating for p in page.photos} == want
    [shown] = browse.piles_page(rows.conn, library, limit=9).piles
    assert shown.id == pile
    assert {m.photo.id: m.photo.rating for m in shown.photos} == {a: 4, b: 0, c: 2}
    [copies] = browse.copies_page(rows.conn, library, limit=9).sets
    assert {m.photo.id: m.photo.rating for m in copies.photos} == {d: 5, e: 1}
    soft = browse.soft_page(rows.conn, library, limit=9)
    assert [(s.photo.id, s.photo.rating) for s in soft.photos] == [(c, 2)]
    assert soft.photos[0].sharpest is not None and soft.photos[0].sharpest.rating == 4
    assert [p.rating for p in browse.batch_photos_page(rows.conn, batch, limit=9).photos] == [3]
    for photo, rating in (*want.items(), (held, 3)):
        assert browse.photo(rows.conn, photo).photo.rating == rating


def test_the_stars_filter(rows: Rows) -> None:
    library = rows.library()
    by = {r: rows.photo(library, rating=r, taken=f"2024-06-0{r + 1} 10:00:00") for r in range(6)}
    rows.photo(library, rating=5, missing=True)
    rows.hold(library, rows.photo(library, rating=5))
    rows.photo(rows.library("/photos/Other"), rating=5)
    everything = [by[r] for r in range(6)]
    assert _by(rows, library) == everything
    assert _by(rows, library, no_stars=True) == [by[0]]
    assert _by(rows, library, rating_at_least=3) == [by[3], by[4], by[5]]
    assert _by(rows, library, rating_at_least=1) == everything[1:]
    assert _by(rows, library, rating_at_least=5) == [by[5]]
    page = browse.photos_page(rows.conn, library, rating_at_least=3, limit=2)
    assert (page.total, page.next) == (3, by[4])
    after = browse.photos_page(rows.conn, library, rating_at_least=3, after=by[4], limit=2)
    assert (_ids(after), after.total, after.next) == ([by[5]], 3, None)
    # With a mark, a month or a camera too.
    set_flag(rows.catalog, [by[4], by[0]], KEEP)
    assert _by(rows, library, flag=KEEP, rating_at_least=3) == [by[4]]
    assert _by(rows, library, flag=KEEP, no_stars=True) == [by[0]]
    assert _by(rows, library, month="2024-06", rating_at_least=4) == [by[4], by[5]]
    assert _by(rows, library, month="2024-06", no_stars=True) == [by[0]]
    assert _by(rows, library, camera="", rating_at_least=2) == [by[2], by[3], by[4], by[5]]


def test_rating_counts(rows: Rows) -> None:
    library = rows.library()
    for rating, flag in ((0, NONE), (0, KEEP), (3, KEEP), (3, SET_ASIDE), (5, KEEP), (1, NONE)):
        rows.photo(library, rating=rating, flag=flag)
    rows.photo(library, rating=4, missing=True)
    rows.hold(library, rows.photo(library, rating=4))
    rows.photo(rows.library("/photos/Other"), rating=2)
    assert browse.photo_filters(rows.conn, library).ratings == _stars(2, s1=1, s3=2, s5=1)
    kept = browse.photo_filters(rows.conn, library, flag=KEEP)
    assert kept.ratings == _stars(1, s3=1, s5=1)
    assert browse.photo_filters(rows.conn, library, flag=SET_ASIDE).ratings == _stars(0, s3=1)


def test_paging_goes_on_after_a_photo_that_left_the_list(rows: Rows) -> None:
    """Marked, held or gone since the last page: the next page starts where it was."""
    library = rows.library()
    photos = [rows.photo(library, taken=f"2024-06-01 10:00:0{i}") for i in range(4)]
    set_flag(rows.catalog, [photos[0]], KEEP)
    page = browse.photos_page(rows.conn, library, flag=NONE, after=photos[0], limit=1)
    assert _ids(page) == [photos[1]]
    rows.hold(library, photos[1])
    assert _ids(browse.photos_page(rows.conn, library, after=photos[1], limit=9)) == photos[2:]
    rows.conn.execute("UPDATE photos SET status = 'missing' WHERE id = ?", (photos[2],))
    rows.conn.execute("UPDATE files SET state = 'missing' WHERE photo_id = ?", (photos[2],))
    assert _ids(browse.photos_page(rows.conn, library, after=photos[2], limit=9)) == photos[3:]


def test_a_held_photo_shows_what_was_moved(rows: Rows) -> None:
    """A new file at its old place can be linked to it by a scan. It isn't in the batch."""
    library = rows.library()
    photo = rows.photo(library, "IMG.CR3", folder="a")
    rows.photo(library)
    batch = rows.hold(library, photo)
    rows.file(library, photo, "a/IMG.JPG")
    page = browse.batch_photos_page(rows.conn, batch, limit=9)
    assert [(p.id, p.name) for p in page.photos] == [(photo, "IMG.CR3")]
    assert page.photos[0].thumb is not None
    detail = browse.photo(rows.conn, photo)
    assert [f.rel_path for f in detail.files] == ["a/IMG.CR3"]
    assert browse.thumb(rows.conn, photo) == page.photos[0].thumb


@pytest.mark.parametrize("folder", ["a/b", ""])
def test_a_held_photo_shows_its_folder_after_giving_it_up(rows: Rows, folder: str) -> None:
    """A new file took its name, so the catalog has it under the Holding area (R22)."""
    library = rows.library()
    photo = rows.photo(library, "IMG.jpg", folder=folder)
    batch = rows.hold(library, photo)
    before = browse.photo(rows.conn, photo)
    where = f".culler-holding/some batch/{folder}".rstrip("/")
    rows.conn.execute("UPDATE photos SET folder = ? WHERE id = ?", (where, photo))
    rows.conn.execute(
        "UPDATE files SET rel_path = ? WHERE photo_id = ?", (f"{where}/IMG.jpg", photo)
    )
    assert before.photo.folder == folder
    assert browse.photo(rows.conn, photo) == before
    assert browse.batch_photos_page(rows.conn, batch, limit=9).photos == (before.photo,)


def test_held_photos_are_in_the_order_of_the_times_they_show(rows: Rows) -> None:
    """Not the time of a newer file that now sits at the old place of one of them."""
    library = rows.library()
    late = rows.photo(library, "a.cr3", taken="2024-06-01 10:00:09")
    early = rows.photo(library, "b.cr3", taken="2024-06-01 10:00:01")
    unknown = rows.photo(library, "c.cr3")
    batch = rows.hold(library, late, early, unknown)
    for photo, name in ((late, "a.jpg"), (unknown, "c.jpg")):
        stray = rows.file(library, photo, name)
        rows.conn.execute(
            "INSERT INTO analysis (file_id, taken_at, analyzed_at) VALUES (?, '2001-01-01', 1)",
            (stray,),
        )
    page = browse.batch_photos_page(rows.conn, batch, limit=9)
    assert _ids(page) == [early, late, unknown]
    assert [p.taken_at for p in page.photos] == [
        "2024-06-01 10:00:01",
        "2024-06-01 10:00:09",
        None,
    ]
    for i, photo in enumerate((early, late, unknown), 1):
        rest = browse.batch_photos_page(rows.conn, batch, after=photo, limit=9)
        assert _ids(rest) == [early, late, unknown][i:]


def test_a_held_photo_keeps_its_files_and_time_whatever_a_scan_links(rows: Rows) -> None:
    """New files at its old place can make its name ambiguous. The next scan then gives its own
    file rows to another photo, or a sidecar to none. The batch still says what it holds."""
    library = rows.library()
    late = rows.photo(library, "b.jpg", taken="2024-06-01 10:00:09")
    early = rows.photo(library, "a.jpg", "a.xmp", taken="2024-06-01 10:00:01")
    batch = rows.hold(library, late, early)
    other = rows.photo(library, "a.heic")
    rows.conn.execute("UPDATE files SET photo_id = ? WHERE rel_path = 'a.jpg'", (other,))
    rows.conn.execute("UPDATE files SET photo_id = NULL WHERE rel_path = 'a.xmp'")
    page = browse.batch_photos_page(rows.conn, batch, limit=9)
    assert [(p.id, p.name, p.taken_at) for p in page.photos] == [
        (early, "a.jpg", "2024-06-01 10:00:01"),
        (late, "b.jpg", "2024-06-01 10:00:09"),
    ]
    files = browse.photo_files(rows.conn, [early])[early]
    assert [f.rel_path for f in files] == ["a.jpg", "a.xmp"]
    assert _ids(browse.batch_photos_page(rows.conn, batch, after=early, limit=9)) == [late]


def test_paging_a_batch_goes_on_after_a_photo_that_was_put_back(rows: Rows) -> None:
    library = rows.library()
    photos = [rows.photo(library, taken=f"2024-06-01 10:00:0{i}") for i in range(3)]
    batch = rows.hold(library, *photos)
    rows.conn.execute("UPDATE photos SET held_batch_id = NULL WHERE id = ?", (photos[1],))
    page = browse.batch_photos_page(rows.conn, batch, after=photos[1], limit=9)
    assert (_ids(page), page.total) == (photos[2:], 2)
    with pytest.raises(browse.NotFound):  # of this library, but never in this batch
        browse.batch_photos_page(rows.conn, batch, after=rows.photo(library), limit=9)


def test_paging_a_batch_goes_on_after_a_photo_with_no_picture_left(rows: Rows) -> None:
    """Emptying can stop partway through a photo, with only its sidecar or nothing left."""
    library = rows.library()
    first, second, third = [
        rows.photo(library, f"{n}.jpg", f"{n}.xmp", taken=f"2024-06-01 10:00:0{n}")
        for n in range(3)
    ]
    batch = rows.hold(library, first, second, third)
    rows.conn.execute("DELETE FROM batch_files WHERE rel_path IN ('0.jpg', '1.jpg', '1.xmp')")
    assert _ids(browse.batch_photos_page(rows.conn, batch, limit=9)) == [third, first, second]
    for i, photo in enumerate((third, first, second), 1):
        rest = browse.batch_photos_page(rows.conn, batch, after=photo, limit=9)
        assert _ids(rest) == [third, first, second][i:]


def test_a_missing_photo_is_not_found(rows: Rows) -> None:
    photo = rows.photo(rows.library(), missing=True)
    for unknown in (photo, 999):
        for read in (browse.photo, browse.thumb, browse.is_held):
            with pytest.raises(browse.NotFound):
                read(rows.conn, unknown)


def test_sharp_tiles(rows: Rows) -> None:
    photo = rows.photo(rows.library())
    tiles = [i / 4 for i in range(24)]
    for blob, expected in (
        (struct.pack("24f", *tiles), tuple(tiles)),
        (None, None),
        (b"short", None),
        (struct.pack("24f", *tiles[:-1], float("nan")), None),
    ):
        rows.conn.execute("UPDATE analysis SET sharp_tiles = ?", (blob,))
        detail = browse.photo(rows.conn, photo)
        assert detail.sharp_tiles == expected


# --- Piles ---------------------------------------------------------------------------------


def test_piles_hold_current_photos_best_first(rows: Rows) -> None:
    library = rows.library()
    a, b, c, held, gone = (rows.photo(library) for _ in range(5))
    pile = rows.pile(library, {a: 0.2, b: 0.9, c: 0.2, held: 1.0, gone: 0.95}, pick=b)
    rows.hold(library, held)
    rows.conn.execute("UPDATE photos SET status = 'missing' WHERE id = ?", (gone,))
    page = browse.piles_page(rows.conn, library, limit=9)
    assert (page.total, page.left, page.next) == (1, 1, None)
    [only] = page.piles
    assert (only.id, only.kind, only.pick_photo_id, only.left) == (pile, "burst", b, True)
    assert [(m.photo.id, m.score) for m in only.photos] == [(b, 0.9), (a, 0.2), (c, 0.2)]
    assert {m.photo.pile_id for m in only.photos} == {pile}
    assert browse.current_pile(rows.conn, pile) == browse.CurrentPile(library, b, (b, a, c))
    assert browse.current_pile(rows.conn, 999) is None


def test_our_pick_is_always_a_photo_of_the_pile(rows: Rows) -> None:
    """The pick was moved away: the best photo left takes its place, lowest id on a tie."""
    library = rows.library()
    a, b, pick = (rows.photo(library) for _ in range(3))
    pile = rows.pile(library, {a: 0.5, b: 0.5, pick: 0.9}, pick=pick)
    rows.hold(library, pick)
    assert browse.piles_page(rows.conn, library, limit=9).piles[0].pick_photo_id == a
    assert browse.current_pile(rows.conn, pile) == browse.CurrentPile(library, a, (a, b))


def test_a_pile_of_one_is_no_pile(rows: Rows) -> None:
    library = rows.library()
    a, b = rows.photo(library), rows.photo(library)
    pile = rows.pile(library, {a: 1, b: 0.5}, pick=a)
    copies = rows.copies(library, [a, b], keeper=a)
    card = browse.photos_page(rows.conn, library, limit=1).photos[0]
    assert (card.pile_id, card.copy_set_id) == (pile, copies)
    rows.hold(library, b)
    page = browse.piles_page(rows.conn, library, limit=9)
    assert (page.piles, page.total, page.left) == ((), 0, 0)
    assert browse.current_pile(rows.conn, pile) is None
    sets = browse.copies_page(rows.conn, library, limit=9)
    assert (sets.sets, sets.total, sets.bytes_back) == ((), 0, 0)
    for photo in (a, b):
        detail = browse.photo(rows.conn, photo)
        assert (detail.photo.pile_id, detail.photo.copy_set_id) == (None, None)
    [summary] = browse.libraries(rows.conn)
    assert (summary.bursts, summary.copy_sets) == (0, 0)


def test_piles_left_kinds_and_pages(rows: Rows) -> None:
    library, other = rows.library(), rows.library("/photos/Other")
    piles = []
    for i in range(6):
        photos = [rows.photo(library) for _ in range(2)]
        kind = "burst" if i % 2 else "lookalikes"
        piles.append(rows.pile(library, dict.fromkeys(photos, 1.0), photos[0], kind))
        if i < 2:  # both marked: decided
            set_flag(rows.catalog, photos, KEEP)
        elif i == 2:  # one marked: still left
            set_flag(rows.catalog, photos[:1], SET_ASIDE)
    strangers = [rows.photo(other) for _ in range(2)]
    rows.pile(other, dict.fromkeys(strangers, 1.0), strangers[0])
    page = browse.piles_page(rows.conn, library, limit=4)
    assert [p.id for p in page.piles] == piles[:4]
    assert [p.left for p in page.piles] == [False, False, True, True]
    assert (page.total, page.left, page.next) == (6, 4, piles[3])
    last = browse.piles_page(rows.conn, library, after=page.next, limit=4)
    assert ([p.id for p in last.piles], last.total, last.next) == (piles[4:], 6, None)
    bursts = browse.piles_page(rows.conn, library, kind="burst", limit=9)
    assert ([p.id for p in bursts.piles], bursts.total, bursts.left) == (piles[1::2], 3, 2)


def _piles(rows: Rows, library: int, count: int, kinds: tuple[str, ...] = ("burst",)) -> list[int]:
    piles = []
    for i in range(count):
        photos = [rows.photo(library) for _ in range(2)]
        piles.append(
            rows.pile(library, dict.fromkeys(photos, 1.0), photos[0], kinds[i % len(kinds)])
        )
    return piles


def _decide(rows: Rows, pile: int) -> None:
    ids = [
        r[0]
        for r in rows.conn.execute("SELECT photo_id FROM stack_members WHERE stack_id = ?", (pile,))
    ]
    set_flag(rows.catalog, ids, KEEP)


def test_left_only_skips_decided_piles(rows: Rows) -> None:
    library = rows.library()
    piles = _piles(rows, library, 4)
    _decide(rows, piles[0])
    every = browse.piles_page(rows.conn, library, limit=9)
    left = browse.piles_page(rows.conn, library, limit=9, left_only=True)
    assert [p.id for p in every.piles] == piles
    assert [p.id for p in left.piles] == piles[1:]
    assert (left.total, left.left) == (every.total, every.left) == (4, 3)
    paged = browse.piles_page(rows.conn, library, limit=1, left_only=True)
    assert (paged.piles[0].id, paged.next) == (piles[1], piles[1])
    after = browse.piles_page(rows.conn, library, after=piles[1], limit=9, left_only=True)
    assert [p.id for p in after.piles] == piles[2:]


def test_place_counts_every_shown_pile_decided_or_not(rows: Rows) -> None:
    library = rows.library()
    piles = _piles(rows, library, 6, ("burst", "lookalikes", "lookalikes"))
    _decide(rows, piles[0])
    _decide(rows, piles[3])

    def places(**kw: object) -> list[tuple[int, int]]:
        page = browse.piles_page(rows.conn, library, limit=9, **kw)  # type: ignore[arg-type]
        return [(p.id, p.place) for p in page.piles]

    both = [(pile, i) for i, pile in enumerate(piles, 1)]
    assert places() == both
    assert places(left_only=True) == [x for x in both if x[0] not in (piles[0], piles[3])]
    bursts = [(piles[i], n) for n, i in enumerate((0, 3), 1)]
    assert places(kind="burst") == bursts
    assert places(kind="burst", left_only=True) == []
    looks = [(piles[i], n) for n, i in enumerate((1, 2, 4, 5), 1)]
    assert places(kind="lookalikes", left_only=True) == looks
    assert places(kind="lookalikes", after=piles[2]) == looks[2:]


def test_pile_members_carry_what_photo_measures(rows: Rows) -> None:
    library = rows.library()
    a, b, c, bad = (rows.photo(library) for _ in range(4))
    bare = rows.photo(library, "NOANALYSIS.JPG")
    rows.conn.execute(
        "DELETE FROM analysis WHERE file_id IN (SELECT id FROM files WHERE photo_id = ?)", (bare,)
    )
    for photo, sharp, hi, sh in ((a, 90.0, 0.0, 0.0), (b, 60.0, 0.07, 0.0), (c, 10.0, 0.0, 0.1)):
        rows.conn.execute(
            "UPDATE analysis SET sharpness = ?, highlights = ?, shadows = ? WHERE file_id IN "
            "(SELECT id FROM files WHERE photo_id = ?)",
            (sharp, hi, sh, photo),
        )
    rows.conn.execute(
        "UPDATE analysis SET error = 'Couldn''t analyse the photo: x' WHERE file_id IN "
        "(SELECT id FROM files WHERE photo_id = ?)",
        (bad,),
    )
    rows.pile(library, {a: 1.0, b: 0.8, c: 0.5, bad: 0.4, bare: 0.3}, pick=a)
    [pile] = browse.piles_page(rows.conn, library, limit=9).piles
    for m in pile.photos:
        d = browse.photo(rows.conn, m.photo.id)
        assert (m.measures.sharpness, m.measures.highlights, m.measures.shadows) == (
            d.sharpness,
            d.highlights,
            d.shadows,
        )
    assert pile.photos[3].measures.error is not None
    assert pile.photos[4].measures == Measures(None, None, None, None)
    notes = pile_notes({m.photo.id: m.measures for m in pile.photos}, pile.pick_photo_id)
    assert {m.photo.id: m.note for m in pile.photos} == notes
    assert notes[a].note == "Our pick" and notes[bad].note == "Culler couldn't open it"


def test_set_aside_bytes_counts_present_files_of_current_photos(rows: Rows) -> None:
    library, other = rows.library(), rows.library("/photos/Other")
    both = rows.photo(library, "A.CR3", "A.JPG", flag=SET_ASIDE, size=100)
    rows.file(library, both, "A.xmp", 5)
    rows.file(library, both, "A_old.JPG", 1000, missing=True)
    rows.photo(library, "B.JPG", flag=SET_ASIDE, size=7)
    rows.photo(library, "K.JPG", flag=KEEP, size=999)
    rows.photo(library, "M.JPG", flag=SET_ASIDE, size=999, missing=True)
    rows.hold(library, rows.photo(library, "H.JPG", flag=SET_ASIDE, size=999))
    rows.photo(other, "O.JPG", flag=SET_ASIDE, size=3)
    first, second = browse.libraries(rows.conn)
    assert (first.set_aside_bytes, second.set_aside_bytes) == (212, 3)
    assert browse.libraries(rows.conn)[0].set_aside == 2


# --- Copies --------------------------------------------------------------------------------


def test_copies_count_every_file_except_the_keepers(rows: Rows) -> None:
    library = rows.library()
    keeper = rows.photo(library, "a.jpg", "a.cr3", size=1_000)
    pair = rows.photo(library, "b.jpg", "b.cr3", "b.xmp", size=100)
    single = rows.photo(library, "c.jpg", size=7)
    held = rows.photo(library, "d.jpg", size=50_000)
    first = rows.copies(library, [keeper, pair, single, held], keeper=keeper)
    rows.hold(library, held)
    more = [rows.photo(library, size=3) for _ in range(2)]
    second = rows.copies(library, more, keeper=more[1])
    page = browse.copies_page(rows.conn, library, limit=1)
    assert (page.total, page.next, page.bytes_back) == (2, first, 307 + 3)
    [only] = page.sets
    assert (only.id, only.keeper_photo_id) == (first, keeper)
    assert [m.photo.id for m in only.photos] == [keeper, pair, single]
    page = browse.copies_page(rows.conn, library, after=page.next, limit=1)
    assert (page.total, page.next, page.bytes_back) == (2, None, 310)
    assert (page.sets[0].id, page.sets[0].keeper_photo_id) == (second, more[1])


def test_a_set_whose_keeper_was_moved_away_keeps_another(rows: Rows) -> None:
    """One copy always stays out of `bytes_back`: the next best by the grouping's own rule."""
    library = rows.library()
    keeper = rows.photo(library, "k/a.jpg")
    plain = rows.photo(library, "a.jpg", size=5)
    raw = rows.photo(library, "much longer name.jpg", "much longer name.cr3", size=40)
    rows.copies(library, [keeper, plain, raw], keeper=keeper)
    rows.hold(library, keeper)
    page = browse.copies_page(rows.conn, library, limit=9)
    assert (page.sets[0].keeper_photo_id, page.bytes_back) == (raw, 5)
    assert [m.photo.id for m in page.sets[0].photos] == [raw, plain]


def test_copies_left_only_and_place(rows: Rows) -> None:
    library = rows.library()
    sets = [
        rows.copies(library, [a, b], keeper=a)
        for a, b in ((rows.photo(library), rows.photo(library)) for _ in range(4))
    ]
    for photo in (1, 2):  # the first set is decided
        rows.conn.execute("UPDATE photos SET flag = ? WHERE id = ?", (KEEP, photo))
    rows.conn.execute("UPDATE photos SET flag = ? WHERE id = 3", (SET_ASIDE,))  # half of the 2nd

    def seen(**kw: Any) -> list[tuple[int, int, bool]]:
        page = browse.copies_page(rows.conn, library, limit=9, **kw)
        assert (page.total, page.left) == (4, 3)
        return [(s.id, s.place, s.left) for s in page.sets]

    every = seen()
    assert every == [
        (sets[0], 1, False),
        (sets[1], 2, True),
        (sets[2], 3, True),
        (sets[3], 4, True),
    ]
    assert seen(left_only=True) == every[1:]
    paged = browse.copies_page(rows.conn, library, after=sets[1], limit=1, left_only=True)
    assert [(s.id, s.place) for s in paged.sets] == [(sets[2], 3)]
    assert paged.next == sets[2]  # the cursor is the last one shown
    end = browse.copies_page(rows.conn, library, after=sets[3], limit=9)
    assert (end.sets, end.total, end.left, end.bytes_back) == ((), 4, 3, 40)
    rows.hold(library, 7)  # a set of one is no set: the later ones keep counting from 1
    page = browse.copies_page(rows.conn, library, limit=9)
    assert [(s.id, s.place) for s in page.sets] == [(sets[0], 1), (sets[1], 2), (sets[2], 3)]


def test_an_empty_page_of_copies_reads_the_library_once(rows: Rows) -> None:
    """Past the end, or with nothing left, the totals come from the same one pass over the
    library's sets as a page with sets in it."""
    library = rows.library()
    sets = [
        rows.copies(library, [a, b], keeper=a)
        for a, b in ((rows.photo(library), rows.photo(library)) for _ in range(3))
    ]
    rows.conn.execute("UPDATE photos SET flag = ? WHERE id IN (1, 2)", (KEEP,))
    seen: list[str] = []
    rows.conn.set_trace_callback(seen.append)
    try:
        end = browse.copies_page(rows.conn, library, after=sets[2], limit=9)
        rows.conn.execute("UPDATE photos SET flag = ?", (KEEP,))
        none_left = browse.copies_page(rows.conn, library, limit=9, left_only=True)
    finally:
        rows.conn.set_trace_callback(None)
    assert (end.sets, end.next, end.total, end.left, end.bytes_back) == ((), None, 3, 2, 30)
    assert (none_left.sets, none_left.total, none_left.left) == ((), 3, 0)
    whole = [sql for sql in seen if "FROM copy_sets s" in sql and "s.id IN" not in sql]
    assert len(whole) == 2  # one each
    empty = rows.library("/photos/Empty")
    nothing = browse.copies_page(rows.conn, empty, limit=9)
    assert (nothing.sets, nothing.total, nothing.left, nothing.bytes_back) == ((), 0, 0, 0)


def test_copy_members_in_rank_order_with_bytes(rows: Rows) -> None:
    library = rows.library()
    plain = rows.photo(library, "a.jpg", size=5)
    raw = rows.photo(library, "b.jpg", "b.cr3", "b.xmp", size=40)
    keeper = rows.photo(library, "c.jpg", size=7)
    rows.copies(library, [plain, raw, keeper], keeper=keeper)
    [only] = browse.copies_page(rows.conn, library, limit=9).sets
    assert only.keeper_photo_id == keeper
    assert [(m.photo.id, m.bytes) for m in only.photos] == [(keeper, 7), (raw, 120), (plain, 5)]


_LIBRARIES = itertools.count(1)


def _copies_of(rows: Rows, *each: tuple[list[str], int]) -> browse.CopySet:
    """One copy set; each copy is its files and their mtime. The first is our pick."""
    library = rows.library(f"/photos/set {next(_LIBRARIES)}")
    photos = [rows.photo(library, *files) for files, _ in each]
    for photo, (_, mtime) in zip(photos, each, strict=True):
        rows.conn.execute("UPDATE files SET mtime_ns = ? WHERE photo_id = ?", (mtime, photo))
    rows.copies(library, photos, keeper=photos[0])
    return browse.copies_page(rows.conn, library, limit=9).sets[0]


def _two_copies(
    rows: Rows, ours: list[str], other: list[str], ours_mtime: int, other_mtime: int
) -> browse.CopySet:
    return _copies_of(rows, (ours, ours_mtime), (other, other_mtime))


@pytest.mark.parametrize(
    ("ours", "other", "mine", "theirs", "why"),
    [
        (["a.jpg", "a.cr3"], ["b.jpg"], 9, 1, "is our pick: it has its RAW file with it."),
        (["a.jpg", "a.xmp"], ["b.jpg"], 9, 1, "is our pick: it has an edits file (XMP) beside it."),
        (["a.jpg"], ["b.jpg"], 1, 9, "is our pick: it is the oldest copy."),
        (["a.jpg"], ["b.jpg"], 5, 5, "is our pick. The copies are all the same."),
    ],
)
def test_why_our_pick(
    rows: Rows, ours: list[str], other: list[str], mine: int, theirs: int, why: str
) -> None:
    assert _two_copies(rows, ours, other, mine, theirs).why == why


def test_why_when_every_copy_has_a_raw(rows: Rows) -> None:
    both = _two_copies(rows, ["a.jpg", "a.cr3"], ["b.jpg", "b.cr3"], 1, 9)
    assert both.why == "is our pick: it is the oldest copy."
    both = _two_copies(rows, ["a.jpg", "a.cr3", "a.xmp"], ["b.jpg", "b.cr3", "b.xmp"], 5, 5)
    assert both.why == "is our pick. The copies are all the same."


def test_why_when_only_our_pick_has_an_xmp_beside_a_raw_in_each(rows: Rows) -> None:
    both = _two_copies(rows, ["a.jpg", "a.cr3", "a.xmp"], ["b.jpg", "b.cr3"], 5, 5)
    assert both.why == "is our pick: it has an edits file (XMP) beside it."


def test_why_oldest_needs_to_be_older_than_every_other_copy(rows: Rows) -> None:
    one = ["a.jpg"]
    tie = _copies_of(rows, (one, 5), (["b.jpg"], 5), (["c.jpg"], 9))
    assert tie.why == "is our pick. The copies are all the same."
    older = _copies_of(rows, (one, 1), (["b.jpg"], 5), (["c.jpg"], 9))
    assert older.why == "is our pick: it is the oldest copy."
    newer = _copies_of(rows, (one, 5), (["b.jpg"], 9), (["c.jpg"], 1))
    assert newer.why == "is our pick. The copies are all the same."


def test_copies_left_only_with_nothing_left_still_has_the_totals(rows: Rows) -> None:
    library = rows.library()
    a, b, c, d = (rows.photo(library, size=s) for s in (1, 2, 3, 4))
    rows.copies(library, [a, b], keeper=a)
    rows.copies(library, [c, d], keeper=c)
    rows.conn.execute("UPDATE photos SET flag = ?", (KEEP,))
    page = browse.copies_page(rows.conn, library, limit=9, left_only=True)
    assert (page.sets, page.next, page.total, page.left, page.bytes_back) == ((), None, 2, 0, 6)


# --- Libraries -----------------------------------------------------------------------------


def test_library_counts(rows: Rows) -> None:
    assert browse.libraries(rows.conn) == []
    one, two = rows.library(), rows.library("/photos/Empty")
    keep = [rows.photo(one, flag=KEEP) for _ in range(3)]
    aside = [rows.photo(one, flag=SET_ASIDE) for _ in range(2)]
    rows.photo(one)
    rows.photo(one, flag=KEEP, missing=True)
    rows.hold(one, rows.photo(one, flag=SET_ASIDE))
    rows.pile(one, dict.fromkeys(keep, 1.0), keep[0], "lookalikes")
    rows.copies(one, aside, aside[0])
    for started, finished, closed in ((1, 5.5, 9), (6, 7.5, 3)):
        rows.conn.execute(
            "INSERT INTO scans (library_id, started_at, finished_at, closed_folders) "
            "VALUES (1, ?, ?, ?)",
            (started, finished, closed),
        )
    rows.conn.execute("UPDATE libraries SET sorted = 1 WHERE id = ?", (two,))
    assert browse.libraries(rows.conn) == [
        browse.LibrarySummary(
            id=one,
            root="/photos/Trips",
            photos=6,
            keep=3,
            set_aside=2,
            set_aside_bytes=20,
            held=1,
            bursts=0,
            lookalikes=1,
            copy_sets=1,
            waiting=6,
            sorted=False,
            unopened=0,
            heic=0,
            closed_folders=3,
            last_scan=7.5,
        ),
        browse.LibrarySummary(two, "/photos/Empty", 0, 0, 0, 0, 0, 0, 0, 0, 0, True, 0, 0, 0, None),
    ]
    browse.check_library(rows.conn, one)
    with pytest.raises(browse.NotFound):
        browse.check_library(rows.conn, 99)


class Update:
    """A library of a few real files, and what Home says about those Culler can't open."""

    def __init__(self, root: Path, catalog: Catalog) -> None:
        assert_in_temp(root)
        root.mkdir()
        self.root, self.catalog = root, catalog
        self.library = add_library(catalog, root)

    def write(self, **files: bytes) -> None:
        for name, data in files.items():
            (self.root / name.replace("_", ".")).write_bytes(data)

    def says(self) -> tuple[int, int, int]:
        """waiting, unopened, heic"""
        [row] = browse.libraries(self.catalog.conn)
        return row.waiting, row.unopened, row.heic

    def look(self) -> int:
        """How many files an update looks at."""
        return analyze_library(self.catalog, self.library, workers=0).total


@pytest.fixture
def update(tmp_path: Path, catalog: Catalog) -> Update:
    return Update(tmp_path / "Trips", catalog)


def test_waiting_is_what_an_update_would_look_at(
    update: Update, catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Counted as the analysis counts its work, except for what it can't get further with."""
    update.write(
        damaged_jpg=b"not a photo",
        pair_jpg=encode_jpeg(scene(1, 160, 128)),
        pair_cr3=fake_raw("CR3", 1),
        pair_xmp=b"<x:xmpmeta/>",
        one_heic=encode_heic(scene(1, 160, 128)),
        two_heic=encode_heic(scene(2, 160, 128)),
    )
    assert update.says() == (0, 0, 0)  # not looked for yet
    scan_library(catalog, update.library)
    assert update.says() == (5, 0, 0)  # the sidecar never counts
    stop = threading.Event()
    stop.set()
    analyze_library(catalog, update.library, workers=0, stop=stop)
    assert update.says() == (5, 0, 0)
    with monkeypatch.context() as patched:
        patched.setattr(decode, "_heif_registered", False)
        patched.setattr(decode, "_optional", lambda name: None)
        assert update.says() == (5, 0, 0)  # nobody knows yet that two can't be opened
        assert update.look() == 5
        assert update.says() == (0, 1, 2)
        assert update.look() == 2  # they stay queued, but no update gets any further
        assert update.says() == (0, 1, 2)
        update.write(one_heic=encode_heic(scene(3, 160, 128)))  # another picture
        scan_library(catalog, update.library)
        assert update.says() == (1, 1, 1)
        update.look()
        assert update.says() == (0, 1, 2)
    assert update.says() == (2, 1, 0)  # the extra is there now
    assert update.look() == 2
    assert update.says() == (0, 1, 0)
    (update.root / "pair.jpg").unlink()  # its RAW is what is measured from now on
    scan_library(catalog, update.library)
    assert update.says() == (1, 1, 0)
    assert update.look() == 1
    assert update.says() == (0, 2, 0)  # a kind of RAW it doesn't know


def test_old_measures_count_as_waiting(
    update: Update, catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Photos measured by an older Culler wait for the next update, like new ones. A photo
    Culler couldn't open still counts as that meanwhile. A HEIC measured before waits for the
    extra if it has gone: it can't be measured again without it."""
    update.write(
        damaged_jpg=b"not a photo",
        pair_jpg=encode_jpeg(scene(1, 160, 128)),
        pair_cr3=fake_raw("CR3", 1),
        one_heic=encode_heic(scene(2, 160, 128)),
    )
    scan_library(catalog, update.library)
    assert update.look() == 4
    assert update.says() == (0, 1, 0)
    with catalog.write() as conn:
        conn.execute("UPDATE analysis SET version = 1")
    assert update.says() == (3, 1, 0)  # not the RAW half of the pair: it has no measures
    with monkeypatch.context() as patched:
        patched.setattr(decode, "_heif_registered", False)
        patched.setattr(decode, "_optional", lambda name: None)
        assert update.says() == (2, 1, 1)
        assert update.look() == 3
        assert update.says() == (0, 1, 1)
        assert update.look() == 1  # stays queued, but no update gets any further
    assert update.says() == (1, 1, 0)  # the extra is there now
    assert update.look() == 1
    assert update.says() == (0, 1, 0)
    assert update.look() == 0


def test_photos_that_the_disk_refuses(
    update: Update, catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each update tries them again, but they aren't "still to look at"."""
    update.write(
        alone_jpg=encode_jpeg(scene(1, 160, 128)),
        pair_jpg=encode_jpeg(scene(2, 160, 128)),
        pair_cr3=fake_raw("CR3", 1),
        both_jpg=encode_jpeg(scene(3, 160, 128)),
        both_cr3=fake_raw("CR3", 2),
        fine_jpg=encode_jpeg(scene(4, 160, 128)),
    )
    locked = {"alone.jpg", "pair.cr3", "both.jpg", "both.cr3"}
    real = hashing.quick_hash

    def refuse(path: Path) -> bytes:
        if path.name in locked:
            raise PermissionError(13, "Permission denied")
        return real(path)

    monkeypatch.setattr(worker, "quick_hash", refuse)
    scan_library(catalog, update.library)
    assert update.look() == 6
    assert update.says() == (0, 3, 0)  # photos, not files
    assert update.look() == 4
    assert update.says() == (0, 3, 0)
    update.write(alone_jpg=encode_jpeg(scene(5, 160, 128)))  # changed: worth another look
    scan_library(catalog, update.library)
    assert update.says() == (1, 2, 0)
    locked.clear()
    update.look()
    assert update.says() == (0, 0, 0)


def test_what_isnt_a_photo_culler_cant_open(
    update: Update, catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    update.write(
        tiny_jpg=encode_jpeg(resize(scene(1), 8, 8)), fine_jpg=encode_jpeg(scene(2, 160, 128))
    )

    def full(*args: object) -> None:
        raise OSError(28, "No space left on device")

    scan_library(catalog, update.library)
    with monkeypatch.context() as patched:
        patched.setattr(worker, "write_jpeg", full)
        update.look()
    assert update.says() == (1, 0, 0)  # Culler's own disk was full: the next update goes on
    update.look()
    assert update.says() == (0, 0, 0)  # the tiny one was opened. There is little to judge.
    catalog.conn.execute("UPDATE analysis SET error = 'Couldn''t open the photo: cut'")
    assert update.says() == (0, 2, 0)
    Rows(catalog).hold(update.library, 1)
    assert update.says() == (0, 1, 0)  # held photos aren't on Home


def test_a_page_is_read_from_one_moment(rows: Rows, monkeypatch: pytest.MonkeyPatch) -> None:
    """Grouping deletes and rebuilds every pile. A page never mixes before and after."""
    library = rows.library()
    photos = [rows.photo(library) for _ in range(2)]
    pile = rows.pile(library, dict.fromkeys(photos, 1.0), photos[0])
    real = browse.photo_files
    writer = sqlite3.connect(rows.catalog.path, isolation_level=None)

    def regrouped(*args: object) -> object:
        writer.execute("DELETE FROM stack_members")
        writer.execute("DELETE FROM stacks")
        return real(*args)  # type: ignore[arg-type]

    with monkeypatch.context() as patched:
        patched.setattr(browse, "photo_files", regrouped)
        page = browse.piles_page(rows.conn, library, limit=9)
    writer.close()
    assert [m.photo.pile_id for m in page.piles[0].photos] == [pile, pile]
    assert not rows.conn.in_transaction
    assert browse.piles_page(rows.conn, library, limit=9).total == 0


def test_the_engine_has_no_web_code() -> None:
    web = {"fastapi", "starlette", "uvicorn"}
    tree = ast.parse(Path(browse.__file__).read_text(encoding="utf-8"))
    names = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    names += [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not [n for n in names if n.split(".")[0] in web or n.startswith("culler.server")]


# --- Soft ----------------------------------------------------------------------------------


def _soft(rows: Rows, library: int, limit: int = 99, **kw: Any) -> browse.SoftPage:
    return browse.soft_page(rows.conn, library, limit=limit, **kw)


def _soft_ids(page: browse.SoftPage) -> list[int]:
    return [s.photo.id for s in page.photos]


def _loner(rows: Rows, library: int, sharpness: float | None = 1.0, **kw: Any) -> int:
    photo = rows.photo(library)
    rows.measure(photo, sharpness, **kw)
    return photo


def test_soft_photos_of_a_pile_and_alone(rows: Rows) -> None:
    library = rows.library()
    a, b, c = (rows.photo(library) for _ in range(3))
    for photo, sharp in ((a, 40.0), (b, 30.0), (c, 12.0)):  # c is 0.3 of the sharpest
        rows.measure(photo, sharp)
    rows.pile(library, {a: 0.9, b: 0.5, c: 0.2}, pick=a, kind="lookalikes")
    blurry = _loner(rows, library, 2.0)
    _loner(rows, library, 2.0, shadows=0.3)  # dark parts lost: that explains it
    _loner(rows, library, 50.0)
    rows.photo(rows.library("/photos/Other"))
    page = _soft(rows, library)
    assert (_soft_ids(page), page.next, page.total, page.left) == ([c, blurry], None, 2, 2)
    in_pile, alone = page.photos
    assert in_pile.photo == browse.photo(rows.conn, c).photo
    assert (in_pile.place, in_pile.left, in_pile.why, in_pile.line, in_pile.pile_kind) == (
        1,
        True,
        "pile",
        "is blurry, probably a miss.",
        "lookalikes",
    )
    assert in_pile.sharpest == browse.photo(rows.conn, a).photo
    assert alone.photo == browse.photo(rows.conn, blurry).photo
    assert (alone.place, alone.left, alone.why, alone.line, alone.pile_kind, alone.sharpest) == (
        2,
        True,
        "alone",
        "has little sharp detail anywhere.",
        None,
        None,
    )


def test_soft_reads_what_piles_read(rows: Rows) -> None:
    """In a pile, Soft lists exactly what Bursts captions "Blurry, probably a miss"."""
    library = rows.library()
    # (measures, our pick, kind, the sharpest): each as a place in the pile, best first.
    shapes: list[tuple[list[tuple[float | None, str | None]], int, str, int]] = [
        ([(40.0, None), (30.0, None), (2.0, None)], 0, "burst", 0),
        # Our pick isn't the sharpest.
        ([(5.0, None), (40.0, None), (1.0, None), (15.9, None)], 0, "burst", 1),
        ([(40.0, None), (40.0, None), (16.0, None)], 1, "lookalikes", 1),  # a tie, 0.4 exactly
        (
            [(30.0, None), (1.0, "Couldn't open the photo: x"), (None, None), (3.0, None)],
            0,
            "burst",
            0,
        ),
        ([(0.0, None), (0.0, None)], 1, "burst", 1),
    ]
    sharpest_of: dict[int, int] = {}  # photo -> its pile's sharpest
    for measures, pick, kind, top in shapes:
        photos = [rows.photo(library) for _ in measures]
        for photo, (sharp, error) in zip(photos, measures, strict=True):
            rows.measure(photo, sharp, error=error)
            sharpest_of[photo] = photos[top]
        scores = {p: 1.0 - i / 10 for i, p in enumerate(photos)}
        rows.pile(library, scores, pick=photos[pick], kind=kind)
    soft = _soft(rows, library)
    by_photo = {s.photo.id: s for s in soft.photos}
    misses = set()
    for pile in browse.piles_page(rows.conn, library, limit=99).piles:
        for m in pile.photos:
            if m.note.note == "Blurry, probably a miss":
                misses.add(m.photo.id)
                assert by_photo[m.photo.id].pile_kind == pile.kind
                assert by_photo[m.photo.id].line == m.note.line
                sharpest = by_photo[m.photo.id].sharpest
                assert sharpest is not None
                assert sharpest.id == sharpest_of[m.photo.id]
    assert set(by_photo) == misses
    assert len(misses) == 4
    assert all(s.why == "pile" for s in soft.photos)


def test_a_pile_whose_pick_has_left(rows: Rows) -> None:
    library = rows.library()
    pick, a, b, c = (rows.photo(library) for _ in range(4))
    for photo, sharp in ((pick, 40.0), (a, 5.0), (b, 30.0), (c, 4.0)):
        rows.measure(photo, sharp)
    rows.pile(library, {pick: 0.9, a: 0.5, b: 0.4, c: 0.3}, pick=pick)
    rows.hold(library, pick)
    [pile] = browse.piles_page(rows.conn, library, limit=9).piles
    assert pile.pick_photo_id == a  # the best left: soft as it is, it is our pick now
    page = _soft(rows, library)
    assert _soft_ids(page) == [c]
    assert page.photos[0].sharpest == browse.photo(rows.conn, b).photo
    # A pile left with one current photo is no pile: its photo is on its own.
    x, y = rows.photo(library), rows.photo(library)
    rows.measure(x, 1.0)
    rows.measure(y, 40.0)
    rows.pile(library, {x: 0.2, y: 0.9}, pick=y)
    assert _soft_ids(_soft(rows, library)) == [c, x]
    rows.hold(library, y)
    page = _soft(rows, library)
    assert _soft_ids(page) == [c, x]
    alone = page.photos[1]
    assert (alone.why, alone.pile_kind, alone.sharpest, alone.photo.pile_id) == (
        "alone",
        None,
        None,
        None,
    )


def test_soft_leaves_out_held_missing_and_unmeasured(rows: Rows) -> None:
    library = rows.library()
    soft = _loner(rows, library)
    rows.hold(library, _loner(rows, library))
    gone = _loner(rows, library)
    rows.conn.execute("UPDATE photos SET status = 'missing' WHERE id = ?", (gone,))
    rows.conn.execute("UPDATE files SET state = 'missing' WHERE photo_id = ?", (gone,))
    _loner(rows, library, error="Couldn't analyse the photo: x")
    _loner(rows, library, None)
    _loner(rows, library, highlights=None)
    _loner(rows, library, shadows=None)
    _loner(rows, library, highlights=0.2)  # a blown sky
    _loner(rows, library, shadows=0.6)  # a night sky
    bare = rows.photo(library, "NOANALYSIS.JPG")
    rows.conn.execute(
        "DELETE FROM analysis WHERE file_id IN (SELECT id FROM files WHERE photo_id = ?)", (bare,)
    )
    _loner(rows, rows.library("/photos/Other"))
    # In a pile: a held miss is gone, a missing one too.
    sharp, held, missing, miss = (rows.photo(library) for _ in range(4))
    for photo, s in ((sharp, 40.0), (held, 1.0), (missing, 1.0), (miss, 1.0)):
        rows.measure(photo, s)
    rows.pile(library, {sharp: 0.9, held: 0.5, missing: 0.4, miss: 0.3}, pick=sharp)
    rows.hold(library, held)
    rows.conn.execute("UPDATE photos SET status = 'missing' WHERE id = ?", (missing,))
    page = _soft(rows, library)
    assert (_soft_ids(page), page.total, page.left) == ([soft, miss], 2, 2)


def test_soft_reads_measures_through_a_present_file(rows: Rows) -> None:
    """As piles do: a current photo whose image files are all missing measured nothing here
    (Bursts says Culler couldn't open it), so it is neither soft nor a pile's sharpest."""
    library = rows.library()
    lost = _loner(rows, library, 1.0)
    gone, pick, low, lower = (rows.photo(library) for _ in range(4))
    for photo, sharp in ((gone, 40.0), (pick, 10.0), (low, 5.0), (lower, 2.0)):
        rows.measure(photo, sharp)
    rows.pile(library, {gone: 0.9, pick: 0.8, low: 0.5, lower: 0.3}, pick=pick)
    for photo in (lost, gone):
        rows.conn.execute("UPDATE files SET state = 'missing' WHERE photo_id = ?", (photo,))
    [pile] = browse.piles_page(rows.conn, library, limit=9).piles
    notes = {m.photo.id: m.note.note for m in pile.photos}
    assert [p for p, n in notes.items() if n == "Blurry, probably a miss"] == [lower]
    page = _soft(rows, library)
    assert (_soft_ids(page), page.total, page.left) == ([lower], 1, 1)
    assert page.photos[0].sharpest == browse.photo(rows.conn, pick).photo


def test_soft_place_left_and_pages(rows: Rows) -> None:
    library = rows.library()
    photos = [_loner(rows, library) for _ in range(5)]
    set_flag(rows.catalog, [photos[0]], KEEP)
    set_flag(rows.catalog, [photos[2]], SET_ASIDE)
    every = _soft(rows, library)
    assert [(s.photo.id, s.place, s.left) for s in every.photos] == [
        (photos[0], 1, False),
        (photos[1], 2, True),
        (photos[2], 3, False),
        (photos[3], 4, True),
        (photos[4], 5, True),
    ]
    assert (every.total, every.left, every.next) == (5, 3, None)
    left = _soft(rows, library, left_only=True)
    assert [(s.photo.id, s.place) for s in left.photos] == [
        (photos[1], 2),
        (photos[3], 4),
        (photos[4], 5),
    ]
    assert (left.total, left.left) == (5, 3)
    seen, after = [], None
    for expect in (photos[:2], photos[2:4], photos[4:]):
        page = _soft(rows, library, limit=2, after=after)
        assert (_soft_ids(page), page.total, page.left) == (expect, 5, 3)
        seen += _soft_ids(page)
        after = page.next
    assert (seen, after) == (photos, None)
    first = _soft(rows, library, limit=2, left_only=True)
    assert (_soft_ids(first), first.next) == ([photos[1], photos[3]], photos[3])
    rest = _soft(rows, library, limit=2, left_only=True, after=first.next)
    assert (_soft_ids(rest), rest.next, rest.total, rest.left) == ([photos[4]], None, 5, 3)
    past = _soft(rows, library, limit=2, after=10**9)
    assert (past.photos, past.next, past.total, past.left) == ((), None, 5, 3)
    assert _soft(rows, rows.library("/photos/Empty")) == browse.SoftPage((), None, 0, 0)


def test_soft_is_read_from_one_moment(rows: Rows) -> None:
    library = rows.library()
    _loner(rows, library)
    seen: list[str] = []
    rows.conn.set_trace_callback(seen.append)
    try:
        page = _soft(rows, library)
    finally:
        rows.conn.set_trace_callback(None)
    assert page.total == 1
    assert seen[0] == "BEGIN" and seen[-1] == "ROLLBACK"
    assert not rows.conn.in_transaction


# --- Speed ---------------------------------------------------------------------------------


def _big_library(tmp_path: Path, catalog: Catalog, photos: int) -> int:
    """Stub photos with marks, piles of 4 and sets of 2 copies written straight in."""
    assert_in_temp(tmp_path)
    files = photos * 3 // 2  # 10 photos of the stub library are 15 files
    stub = build_stub_library(tmp_path / "lib", files)
    rows = Rows(catalog)
    library = rows.library(stub.root)
    scan_library(catalog, library)
    with catalog.write() as conn:
        conn.execute(
            "INSERT INTO analysis (file_id, width, height, taken_at, camera, sharpness, "
            "highlights, shadows, sharp_tiles, thumb, version, analyzed_at) "
            "SELECT id, 6000, 4000, strftime('%Y-%m-%d %H:%M:%S', 1700000000 + id * 7919 % 900000, "
            "'unixepoch'), 'Canon EOS R5', 1.0 + id % 50, 0.0, 0.0, zeroblob(96), "
            f"'thumbs/00/' || id || '.jpg', {ANALYZER_VERSION}, 1 "
            "FROM files WHERE role = 'jpeg'"
        )
        conn.execute("UPDATE photos SET flag = id % 3 - 1, rating = id % 6")
        conn.execute(
            "INSERT INTO stacks (id, library_id, kind, pick_photo_id) "
            "SELECT id / 4 + 1, library_id, iif(id % 8, 'burst', 'lookalikes'), id "
            "FROM photos WHERE id % 4 = 0"
        )
        conn.execute(
            "INSERT INTO stack_members (stack_id, photo_id, score) SELECT id / 4 + 1, id, "
            "(id % 4) / 4.0 FROM photos WHERE id / 4 + 1 IN (SELECT id FROM stacks)"
        )
        conn.execute(
            "INSERT INTO copy_sets (id, library_id, keeper_photo_id) "
            "SELECT id / 2 + 1, library_id, id FROM photos WHERE id % 2 = 0"
        )
        conn.execute(
            "INSERT INTO copy_members (copy_set_id, photo_id) SELECT id / 2 + 1, id FROM photos "
            "WHERE id / 2 + 1 IN (SELECT id FROM copy_sets)"
        )
    [summary] = browse.libraries(catalog.conn)
    assert summary.photos >= photos
    assert min(summary.bursts, summary.lookalikes, summary.copy_sets) > photos // 10
    return library


def _seconds(read: Callable[[], object]) -> float:
    start = time.perf_counter()
    assert read()
    return time.perf_counter() - start


def _get(http: TestClient, path: str) -> object:
    response = http.get(path)
    assert response.status_code == 200
    return response.json()


@pytest.mark.slow
def test_a_batch_of_10k_is_quick_to_browse(tmp_path: Path, catalog: Catalog) -> None:
    """10,000 held RAW+JPEG photos."""
    library = _big_library(tmp_path, catalog, 10_000)
    conn = catalog.conn
    with catalog.write():
        conn.execute("UPDATE files SET photo_id = NULL WHERE role != 'jpeg'")
        conn.execute(
            "INSERT INTO files (library_id, photo_id, rel_path, role, size, mtime_ns) "
            "SELECT library_id, photo_id, rel_path || '.CR3', 'raw', 9, 1 FROM files "
            "WHERE role = 'jpeg'"
        )
        conn.execute(
            "INSERT INTO batches (id, library_id, folder, created_at, state) "
            "VALUES (1, ?, 'big', 1, 'held')",
            (library,),
        )
        conn.execute(
            "INSERT INTO batch_files SELECT 1, photo_id, id, rel_path, size, mtime_ns, 1 "
            "FROM files WHERE photo_id IS NOT NULL"
        )
        conn.execute("UPDATE photos SET held_batch_id = 1")
    http = client(make_ctx(catalog))
    middle = browse.batch_photos_page(conn, 1, limit=500).next
    assert middle is not None
    times = {
        "GET batch": _seconds(lambda: _get(http, "/api/batches/1/photos")),
        "GET batch, 500 from the middle": _seconds(
            lambda: _get(http, f"/api/batches/1/photos?limit=500&after={middle}")
        ),
        "GET photo": _seconds(lambda: _get(http, f"/api/photos/{middle}")),
        "GET photos after a held one": _seconds(
            lambda: _get(http, f"/api/libraries/{library}/photos?after={middle}")
        ),
        "GET holding": _seconds(lambda: _get(http, f"/api/libraries/{library}/holding")),
        "GET libraries": _seconds(lambda: _get(http, "/api/libraries")),
    }
    page = browse.batch_photos_page(conn, 1, limit=1)
    assert page.total >= 10_000
    print("\n10k held: " + ", ".join(f"{k} {v * 1000:.0f} ms" for k, v in times.items()))
    print(f"limit {time_limit(0.5) * 1000:.0f} ms")
    assert max(times.values()) < time_limit(0.5)


@pytest.mark.slow
def test_20k_photos_are_quick_to_browse(tmp_path: Path, catalog: Catalog) -> None:
    library = _big_library(tmp_path, catalog, 20_000)
    conn = catalog.conn
    with catalog.write():  # every tenth pile broken up: photos on their own, for Soft
        conn.execute("DELETE FROM stack_members WHERE stack_id % 10 = 3")
    http = client(make_ctx(catalog))
    here = f"/api/libraries/{library}"
    middle = browse.photos_page(conn, library, limit=500).next
    mid_pile = int(conn.execute("SELECT max(id) / 2 FROM stacks").fetchone()[0])
    mid_set = int(conn.execute("SELECT max(id) / 2 FROM copy_sets").fetchone()[0])
    every = browse.soft_page(conn, library, limit=10**9)
    assert every.total > 1_000
    assert {s.pile_kind is None for s in every.photos} == {True, False}  # in piles, and alone
    mid_soft = every.photos[every.total // 2].photo.id
    times = {
        "GET photos": _seconds(lambda: _get(http, f"{here}/photos")),
        "GET piles": _seconds(lambda: _get(http, f"{here}/piles")),
        "GET piles left_only, from the middle": _seconds(
            lambda: _get(http, f"{here}/piles?left_only=true&after={mid_pile}&limit=100")
        ),
        "GET copies": _seconds(lambda: _get(http, f"{here}/copies")),
        "GET copies left_only, from the middle": _seconds(
            lambda: _get(http, f"{here}/copies?left_only=true&after={mid_set}&limit=100")
        ),
        "GET photos, a month": _seconds(
            lambda: _get(http, f"{here}/photos?month=2023-11&limit=120")
        ),
        "GET photos, a camera, from the middle": _seconds(
            lambda: _get(http, f"{here}/photos?camera=Canon EOS R5&limit=120&after={middle}")
        ),
        "GET photos, 3 stars or more": _seconds(lambda: _get(http, f"{here}/photos?stars=3")),
        "GET photos, no stars, a month": _seconds(
            lambda: _get(http, f"{here}/photos?stars=0&month=2023-11&limit=120")
        ),
        "GET photo-filters": _seconds(lambda: _get(http, f"{here}/photo-filters")),
        "GET photo-filters, kept": _seconds(lambda: _get(http, f"{here}/photo-filters?show=keep")),
        "GET soft": _seconds(lambda: _get(http, f"{here}/soft")),
        "GET soft left_only, from the middle": _seconds(
            lambda: _get(http, f"{here}/soft?left_only=true&after={mid_soft}&limit=100")
        ),
        "GET soft, limit 1": _seconds(lambda: _get(http, f"{here}/soft?limit=1")),
        "GET libraries": _seconds(lambda: _get(http, "/api/libraries")),
        "photos": _seconds(lambda: browse.photos_page(conn, library, limit=200)),
        "photos, 500 from the middle": _seconds(
            lambda: browse.photos_page(conn, library, after=middle, limit=500)
        ),
        "photo_filters": _seconds(lambda: browse.photo_filters(conn, library)),
        "photos, 3 stars or more": _seconds(
            lambda: browse.photos_page(conn, library, rating_at_least=3, limit=200)
        ),
        "piles": _seconds(lambda: browse.piles_page(conn, library, limit=20)),
        "piles, 100": _seconds(lambda: browse.piles_page(conn, library, limit=100)),
        "piles, left_only": _seconds(
            lambda: browse.piles_page(conn, library, limit=20, left_only=True)
        ),
        "copies": _seconds(lambda: browse.copies_page(conn, library, limit=20)),
        "copies, left_only": _seconds(
            lambda: browse.copies_page(conn, library, limit=20, left_only=True)
        ),
        "copies, past the end": _seconds(
            lambda: browse.copies_page(conn, library, after=10**9, limit=2)
        ),
        "soft": _seconds(lambda: browse.soft_page(conn, library, limit=20)),
        "soft, left_only": _seconds(
            lambda: browse.soft_page(conn, library, limit=20, left_only=True)
        ),
        "photo_filters, kept": _seconds(lambda: browse.photo_filters(conn, library, flag=KEEP)),
        "libraries": _seconds(lambda: browse.libraries(conn)),
    }
    print("\n20k photos: " + ", ".join(f"{k} {v * 1000:.0f} ms" for k, v in times.items()))
    print(f"limit {time_limit(0.5) * 1000:.0f} ms")
    assert max(times.values()) < time_limit(0.5)


def test_a_page_of_piles_reads_files_and_analysis_once(rows: Rows) -> None:
    library = rows.library()
    a, b, c = (rows.photo(library) for _ in range(3))
    rows.pile(library, {a: 0.5, b: 0.9, c: 0.2}, pick=b)
    seen: list[str] = []
    rows.conn.set_trace_callback(seen.append)
    try:
        page = browse.piles_page(rows.conn, library, limit=9)
    finally:
        rows.conn.set_trace_callback(None)
    assert len(page.piles) == 1
    assert sum("FROM analysis" in q for q in seen) == 1
    assert sum("JOIN files f ON f.photo_id" in q for q in seen) == 1
