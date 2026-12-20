"""What a screen shows: libraries, photos, piles, copies and held photos, a page at a time.

Nothing here writes or looks at the disk. Each page takes a handful of statements however long
it is, all reading the catalog as it was at one moment. Soft reads one small row per current
photo of the library; nothing loads cards or files for a whole library.

A pile's *current* photos are the ones present and not held. A pile or copy set with fewer
than two of them is not shown, counted or pointed to: there is nothing left to choose.
"""

from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import struct
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Final, Literal, Protocol

from culler.analyze.runner import IS_SOURCE_SQL, heic_waiting, unopened, waiting
from culler.catalog.flags import KEEP, SET_ASIDE
from culler.catalog.names import original
from culler.group.notes import Measures, Note, pile_notes
from culler.group.soft import ALONE_LINE, PILE_LINE, soft_alone, soft_in_pile

PileKind = Literal["burst", "lookalikes"]

# SQL condition, true when photo `p` is here to look at and decide on.
CURRENT_SQL: Final = "p.status = 'present' AND p.held_batch_id IS NULL"

_IDS: Final = "(SELECT value FROM json_each(?))"  # one parameter, however many ids
_RANK: Final = {"jpeg": 0, "heic": 1, "image": 2, "raw": 3}  # as analysis ranks them
_TILES: Final = struct.Struct("24f")

_LAST: Final = "~"  # an unknown capture time: after every digit, so it sorts last
_UNKNOWN: Final = f"'{_LAST}'"  # the same in SQL

# When photo `p`, which isn't held, was taken, as text that sorts. Read from its measured file,
# or for a photo that went missing from any file that has a time, so a page can still go on
# after it.
_TAKEN: Final = f"""coalesce((
    SELECT a.taken_at FROM files f LEFT JOIN analysis a ON a.file_id = f.id
    WHERE f.photo_id = p.id AND f.role != 'xmp' AND {IS_SOURCE_SQL}
    ORDER BY f.state = 'present' DESC, a.taken_at IS NULL, f.id LIMIT 1), {_UNKNOWN})"""

# The measured file of photo `p`, chosen as `_TAKEN` does. Time and camera of the photos that
# are listed come from it through one join. It is `_measured`'s file for a current photo that has
# a present image file.
_PICK: Final = f"""(
    SELECT f.id FROM files f LEFT JOIN analysis a ON a.file_id = f.id
    WHERE f.photo_id = p.id AND f.role != 'xmp' AND {IS_SOURCE_SQL}
    ORDER BY f.state = 'present' DESC, a.taken_at IS NULL, f.id LIMIT 1)"""
_FROM_PICK: Final = f"photos p LEFT JOIN analysis a ON a.file_id = {_PICK}"
# What analysis measured of current photo `p`: `_measured`'s file, only ever a present one, as
# `piles_page` reads it. A photo with no present image file measured nothing.
_FROM_MEASURED: Final = f"""photos p LEFT JOIN analysis a ON a.file_id = (
    SELECT f.id FROM files f
    WHERE f.photo_id = p.id AND f.state = 'present' AND f.role != 'xmp' AND {IS_SOURCE_SQL})"""
_AT: Final = f"coalesce(a.taken_at, {_UNKNOWN})"
_CAMERA: Final = "coalesce(a.camera, '')"
# True when the time `at` starts with a real year and month, as the month filter accepts them.
# EXIF can say 13, 00 or "0a" (which sorts between '01' and '12'); such a time is no time here.
_HAS_MONTH: Final = (
    "substr(at, 1, 7) GLOB '[0-9][0-9][0-9][0-9]-[01][0-9]' "
    "AND substr(at, 6, 2) BETWEEN '01' AND '12'"
)

# The same for every photo of one batch, from the best file the batch holds (`_measured`'s
# rule). Read in one go, which is quicker than asking for one photo at a time.
_BATCH_TAKEN: Final = f"""
    SELECT photo_id AS id, coalesce(taken_at, {_UNKNOWN}) AS at FROM (
        SELECT b.photo_id, a.taken_at, row_number() OVER (PARTITION BY b.photo_id ORDER BY
            CASE f.role WHEN 'jpeg' THEN 0 WHEN 'heic' THEN 1 WHEN 'image' THEN 2 ELSE 3 END,
            f.id) AS place
        FROM batch_files b CROSS JOIN files f ON f.id = b.file_id
        LEFT JOIN analysis a ON a.file_id = f.id
        WHERE b.batch_id = ? AND f.role != 'xmp')
    WHERE place = 1"""


@dataclass(frozen=True)
class LibrarySummary:
    id: int
    root: str
    photos: int  # current photos, as are `keep` and `set_aside`
    keep: int
    set_aside: int
    set_aside_bytes: int  # every present file of the photos set aside (sidecars too)
    held: int
    bursts: int
    lookalikes: int
    copy_sets: int
    waiting: int  # files that an update would still get further with
    sorted: bool  # the piles and copies are final (U12)
    unopened: int  # photos Culler couldn't read or open (U13)
    heic: int  # HEIC photos that need an extra Culler doesn't have
    closed_folders: int  # folders the last scan couldn't open
    last_scan: float | None  # when the last scan finished


@dataclass(frozen=True)
class PhotoFile:
    id: int
    rel_path: str
    role: str
    size: int


@dataclass(frozen=True)
class PhotoCard:
    id: int
    library_id: int
    name: str
    folder: str
    flag: int
    rating: int  # stars, 0 (none) to 5
    taken_at: str | None
    camera: str | None
    width: int | None
    height: int | None
    has_raw: bool
    thumb: str | None  # relative to the cache folder; the file itself may be gone
    pile_id: int | None
    copy_set_id: int | None
    error: str | None


@dataclass(frozen=True)
class PhotoDetail:
    photo: PhotoCard
    files: tuple[PhotoFile, ...]
    sharpness: float | None
    highlights: float | None
    shadows: float | None
    noise: float | None
    sharp_tiles: tuple[float, ...] | None  # 6 across, 4 down, row by row


@dataclass(frozen=True)
class PhotoPage:
    photos: tuple[PhotoCard, ...]
    next: int | None  # pass it as `after` for the next page; None at the end
    total: int


@dataclass(frozen=True)
class HeldPage(PhotoPage):
    contents: str  # see `contents_of`


@dataclass(frozen=True)
class PileMember:
    photo: PhotoCard
    score: float
    measures: Measures
    note: Note


@dataclass(frozen=True)
class Pile:
    id: int
    kind: PileKind
    pick_photo_id: int
    left: bool  # some photo has no mark yet
    place: int  # 1-based among all shown piles of the kind asked for, decided or not
    photos: tuple[PileMember, ...]  # best first


@dataclass(frozen=True)
class PilePage:
    piles: tuple[Pile, ...]
    next: int | None
    total: int
    left: int


@dataclass(frozen=True)
class CurrentPile:
    library_id: int
    pick_photo_id: int
    photo_ids: tuple[int, ...]  # best first


@dataclass(frozen=True)
class CopyMember:
    photo: PhotoCard
    bytes: int  # its present files, sidecars too


@dataclass(frozen=True)
class CopySet:
    id: int
    keeper_photo_id: int
    place: int  # 1-based among all shown sets of the library, decided or not
    left: bool  # some copy has no mark yet
    why: str  # what follows our pick's name (C3)
    photos: tuple[CopyMember, ...]  # our pick first, then the rest in the order they rank


@dataclass(frozen=True)
class CopyPage:
    sets: tuple[CopySet, ...]
    next: int | None
    total: int
    left: int  # sets with a copy without a mark, in the whole library
    bytes_back: int  # the size of every copy except the keepers


class NotFound(KeyError):
    """No such library, batch or photo, or the photo is gone for good."""


class _HasPath(Protocol):
    @property
    def rel_path(self) -> str: ...
    @property
    def role(self) -> str: ...


@contextmanager
def one_moment(conn: sqlite3.Connection) -> Iterator[None]:
    """Every read in here sees the catalog as it was at the first one."""
    if conn.in_transaction:
        yield
        return
    conn.execute("BEGIN")
    try:
        yield
    finally:
        conn.execute("ROLLBACK")  # nothing was written


# --- Names and files -----------------------------------------------------------------------


def main_name(files: Iterable[_HasPath]) -> str:
    """The name a photo goes by, from its files (at least one): the JPEG's, then HEIC, other
    image, RAW, ties by path."""
    main = min(files, key=lambda f: (_RANK.get(f.role, len(_RANK)), f.rel_path))
    return main.rel_path.rsplit("/", 1)[-1]


def photo_files(conn: sqlite3.Connection, photo_ids: Iterable[int]) -> dict[int, list[PhotoFile]]:
    """The present files of each photo, in id order. For a held photo, the files its batch
    holds: a new file at its old place may be linked to it too, but isn't in the batch."""
    ids = json.dumps(list(photo_ids))
    out: dict[int, list[PhotoFile]] = {}
    for r in conn.execute(
        f"""
        SELECT f.photo_id, f.id, f.rel_path, f.role, f.size
        FROM photos p JOIN files f ON f.photo_id = p.id
        WHERE p.id IN {_IDS} AND p.held_batch_id IS NULL AND f.state = 'present'
        UNION ALL
        SELECT b.photo_id, b.file_id, b.rel_path, f.role, b.size
        FROM batch_files b  -- read once per batch, not once per photo (see _BATCH_TAKEN)
        CROSS JOIN photos p ON p.id = b.photo_id AND p.held_batch_id = b.batch_id
        CROSS JOIN files f ON f.id = b.file_id
        WHERE b.batch_id IN (SELECT held_batch_id FROM photos WHERE id IN {_IDS})
          AND b.photo_id IN {_IDS}
        ORDER BY 1, 2
        """,
        (ids, ids, ids),
    ):
        file = PhotoFile(int(r[1]), original(str(r[2])), str(r[3]), int(r[4]))
        out.setdefault(int(r[0]), []).append(file)
    return out


def _measured(files: Iterable[PhotoFile]) -> int | None:
    """The file analysis measured. IS_SOURCE_SQL's rule, for files already read."""
    images = [f for f in files if f.role != "xmp"]
    return min(images, key=lambda f: (_RANK.get(f.role, 3), f.id)).id if images else None


# --- Photos --------------------------------------------------------------------------------


def _groups_of(conn: sqlite3.Connection, ids: str, table: str, group: str) -> dict[int, int]:
    """Photo id -> its pile or copy set, if that is shown."""
    return {
        int(r[0]): int(r[1])
        for r in conn.execute(
            f"""
            WITH mine AS MATERIALIZED (
                SELECT m.photo_id, m.{group} AS gid
                FROM {table} m JOIN photos p ON p.id = m.photo_id
                WHERE m.photo_id IN {_IDS} AND {CURRENT_SQL}
            )
            SELECT photo_id, gid FROM mine WHERE gid IN (
                SELECT m.{group} FROM {table} m JOIN photos p ON p.id = m.photo_id
                WHERE m.{group} IN (SELECT gid FROM mine) AND {CURRENT_SQL}
                GROUP BY m.{group} HAVING count(*) > 1)
            """,
            (ids,),
        )
    }


def _read_analysis(
    conn: sqlite3.Connection, photo_ids: Sequence[int]
) -> tuple[dict[int, list[PhotoFile]], dict[int, int | None], dict[int, sqlite3.Row]]:
    """The files of the photos, the file of each that analysis measures, and what analysis
    stored of those files: read once for both the cards and the measures."""
    files = photo_files(conn, photo_ids)
    measured = {pid: _measured(fs) for pid, fs in files.items()}
    analysis = {
        int(r["file_id"]): r
        for r in conn.execute(
            "SELECT file_id, taken_at, camera, width, height, thumb, error, "
            "sharpness, highlights, shadows FROM analysis "
            f"WHERE file_id IN {_IDS}",
            (json.dumps([f for f in measured.values() if f is not None]),),
        )
    }
    return files, measured, analysis


def _cards(conn: sqlite3.Connection, photo_ids: Sequence[int]) -> dict[int, PhotoCard]:
    files, measured, analysis = _read_analysis(conn, photo_ids)
    return _cards_from(conn, photo_ids, files, measured, analysis)


def _cards_from(
    conn: sqlite3.Connection,
    photo_ids: Sequence[int],
    files: dict[int, list[PhotoFile]],
    measured: dict[int, int | None],
    analysis: dict[int, sqlite3.Row],
) -> dict[int, PhotoCard]:
    ids = json.dumps(photo_ids)
    piles = _groups_of(conn, ids, "stack_members", "stack_id")
    copies = _groups_of(conn, ids, "copy_members", "copy_set_id")
    out: dict[int, PhotoCard] = {}
    for r in conn.execute(
        f"SELECT id, library_id, folder, key, flag, rating FROM photos WHERE id IN {_IDS}", (ids,)
    ):
        pid = int(r["id"])
        mine = files.get(pid, [])
        a = analysis.get(measured.get(pid) or 0)
        out[pid] = PhotoCard(
            id=pid,
            library_id=int(r["library_id"]),
            name=main_name(mine) if mine else str(r["key"]),
            folder=original(str(r["folder"])),  # a held photo may have given it up
            flag=int(r["flag"]),
            rating=int(r["rating"]),
            taken_at=a["taken_at"] if a else None,
            camera=a["camera"] if a else None,
            width=a["width"] if a else None,
            height=a["height"] if a else None,
            has_raw=any(f.role == "raw" for f in mine),
            thumb=a["thumb"] if a else None,
            pile_id=piles.get(pid),
            copy_set_id=copies.get(pid),
            error=a["error"] if a else None,
        )
    return out


def _cut(ids: list[int], limit: int) -> tuple[list[int], int | None]:
    """The page, read with one row to spare, and where the next one starts."""
    page = ids[:limit]
    return page, page[-1] if len(ids) > limit else None


def _batch_time(conn: sqlite3.Connection, batch_id: int, photo_id: int) -> str | None:
    """When a photo of this batch was taken. None if the batch has no picture of it."""
    row = conn.execute(
        f"SELECT at FROM ({_BATCH_TAKEN}) WHERE id = ?", (batch_id, photo_id)
    ).fetchone()
    return None if row is None else str(row[0])


def _in_batch(conn: sqlite3.Connection, batch_id: int, photo_id: int) -> bool:
    """Whether the batch holds or held the photo, even with no picture of it left."""
    row = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM photos WHERE id = ? AND held_batch_id = ?) "
        "OR EXISTS (SELECT 1 FROM batch_files WHERE batch_id = ? AND photo_id = ?)",
        (photo_id, batch_id, batch_id, photo_id),
    ).fetchone()
    return bool(row[0])


def _count(conn: sqlite3.Connection, listed: str, args: tuple[int | str, ...]) -> int:
    return int(conn.execute(f"SELECT count(*) FROM ({listed})", args).fetchone()[0])


def _photo_page(
    conn: sqlite3.Connection,
    listed: str,
    args: tuple[int | str, ...],
    start: tuple[str, int],
    total: int | None,
    limit: int,
) -> PhotoPage:
    """The photos that `listed` selects as (id, at), in order, after `start`. With no `total`
    it is counted from the same pass over `listed`."""
    rows = conn.execute(
        f"""
        WITH listed AS MATERIALIZED ({listed})
        SELECT id, (SELECT count(*) FROM listed) FROM listed WHERE (at, id) > (?, ?)
        ORDER BY at, id LIMIT ?
        """,
        (*args, *start, limit + 1),
    ).fetchall()
    if total is None:
        total = int(rows[0][1]) if rows else _count(conn, listed, args)
    ids, next_id = _cut([int(r[0]) for r in rows], limit)
    cards = _cards(conn, ids)
    return PhotoPage(tuple(cards[i] for i in ids), next_id, total)


def _filtered(month: str | None, camera: str | None) -> tuple[str, tuple[str, ...]]:
    """The tests on `at` and `camera` for these filters, and their arguments. `""` is the
    photos without a time (or with no real month) or without a camera."""
    tests, args = [], []
    if month == "":
        tests.append(f"NOT ({_HAS_MONTH})")
    elif month is not None:
        tests.append("substr(at, 1, 7) = ?")
        args.append(month)
    if camera is not None:
        tests.append("camera = ?")
        args.append(camera)
    return " AND ".join(tests), tuple(args)


def photos_page(
    conn: sqlite3.Connection,
    library_id: int,
    *,
    flag: int | None = None,
    month: str | None = None,
    camera: str | None = None,
    rating_at_least: int | None = None,
    no_stars: bool = False,
    after: int | None = None,
    limit: int,
) -> PhotoPage:
    """Current photos by capture time, then id; photos without a time come last. `month` is
    `YYYY-MM` and `camera` exact text; `""` for either means the photos without one. Only those
    with `rating_at_least` stars or more, or with none if `no_stars`. `after` may have left the
    list since. Raises NotFound if it isn't a photo of this library."""
    where = f"p.library_id = ? AND {CURRENT_SQL}"
    args: tuple[int | str, ...] = (library_id,)
    if flag is not None:
        where, args = f"{where} AND p.flag = ?", (*args, flag)
    if rating_at_least is not None:
        where, args = f"{where} AND p.rating >= ?", (*args, rating_at_least)
    if no_stars:
        where = f"{where} AND p.rating = 0"
    with one_moment(conn):
        start = ("", 0)
        if after is not None:
            row = conn.execute(
                f"SELECT {_TAKEN}, p.held_batch_id FROM photos p WHERE p.id = ? "
                "AND p.library_id = ?",
                (after, library_id),
            ).fetchone()
            if row is None:
                raise NotFound(f"No photo {after} in library {library_id}")
            at = None if row[1] is None else _batch_time(conn, int(row[1]), after)
            start = (at or str(row[0]), after)
        if month is None and camera is None:
            total = conn.execute(f"SELECT count(*) FROM photos p WHERE {where}", args).fetchone()[0]
            listed = f"SELECT p.id, {_TAKEN} AS at FROM photos p WHERE {where}"
            return _photo_page(conn, listed, args, start, int(total), limit)
        tests, more = _filtered(month, camera)
        listed = (
            f"SELECT id, at FROM (SELECT p.id, {_AT} AS at, {_CAMERA} AS camera "
            f"FROM {_FROM_PICK} WHERE {where}) WHERE {tests}"
        )
        return _photo_page(conn, listed, (*args, *more), start, None, limit)


@dataclass(frozen=True)
class PhotoFilters:
    months: tuple[tuple[str, int], ...]  # (YYYY-MM, photos), oldest first
    no_time: int
    cameras: tuple[tuple[str, int], ...]  # most photos first, then by name
    no_camera: int
    ratings: tuple[tuple[int, int], ...]  # (stars, photos) for 0 to 5, each of them


def photo_filters(
    conn: sqlite3.Connection, library_id: int, *, flag: int | None = None
) -> PhotoFilters:
    """The months, cameras and stars of a library's current photos (only those with this mark,
    if `flag` is given), and how many have no month or camera. A time with no real month counts
    as no time."""
    marked = "" if flag is None else "AND p.flag = ?"
    args = (library_id,) if flag is None else (library_id, flag)
    with one_moment(conn):
        found = conn.execute(
            f"SELECT CASE WHEN {_HAS_MONTH} THEN substr(at, 1, 7) END, camera, rating, count(*) "
            f"FROM (SELECT {_AT} AS at, {_CAMERA} AS camera, p.rating FROM {_FROM_PICK} "
            f"WHERE p.library_id = ? AND {CURRENT_SQL} {marked}) GROUP BY 1, 2, 3",
            args,
        ).fetchall()
    months: dict[str, int] = {}
    cameras: dict[str, int] = {}
    ratings = dict.fromkeys(range(6), 0)
    no_time = no_camera = 0
    for month, camera, rating, n in found:
        ratings[int(rating)] += int(n)
        if month is None:
            no_time += int(n)
        else:
            months[month] = months.get(month, 0) + int(n)
        if camera:
            cameras[camera] = cameras.get(camera, 0) + int(n)
        else:
            no_camera += int(n)
    return PhotoFilters(
        months=tuple(sorted(months.items())),
        no_time=no_time,
        cameras=tuple(sorted(cameras.items(), key=lambda c: (-c[1], c[0]))),
        no_camera=no_camera,
        ratings=tuple(ratings.items()),
    )


def contents_of(batch_id: int, photo_ids: Iterable[int]) -> str:
    """A short hash that stands for exactly these photos in this batch. Empty sends back the
    one it was shown: a number alone could hide that one photo took the place of another."""
    text = f"{batch_id}:{','.join(str(i) for i in sorted(photo_ids))}"
    return hashlib.blake2b(text.encode(), digest_size=16).hexdigest()


def held_photos(conn: sqlite3.Connection, batch_ids: Iterable[int]) -> dict[int, list[int]]:
    """The photos each of these batches holds."""
    held: dict[int, list[int]] = {i: [] for i in batch_ids}
    for batch_id, photo_id in conn.execute(
        "SELECT held_batch_id, id FROM photos "
        "WHERE held_batch_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(held)),),
    ):
        held[int(batch_id)].append(int(photo_id))
    return held


def batch_photos_page(
    conn: sqlite3.Connection, batch_id: int, *, after: int | None = None, limit: int
) -> HeldPage:
    """The photos a batch of the holding area still holds, in the same order. `after` may have
    been put back since. Raises NotFound for an unknown batch, or if `after` was never in it."""
    with one_moment(conn):
        if conn.execute("SELECT 1 FROM batches WHERE id = ?", (batch_id,)).fetchone() is None:
            raise NotFound(f"No batch {batch_id}")
        start = ("", 0)
        if after is not None:
            at = _batch_time(conn, batch_id, after)
            if at is None and not _in_batch(conn, batch_id, after):
                raise NotFound(f"No photo {after} in batch {batch_id}")
            start = (at or _LAST, after)
        held = held_photos(conn, [batch_id])[batch_id]
        listed = f"""
            SELECT p.id, coalesce(t.at, {_UNKNOWN}) AS at
            FROM photos p LEFT JOIN ({_BATCH_TAKEN}) t ON t.id = p.id
            WHERE p.held_batch_id = ?"""
        page = _photo_page(conn, listed, (batch_id, batch_id), start, len(held), limit)
    return HeldPage(page.photos, page.next, page.total, contents_of(batch_id, held))


def is_held(conn: sqlite3.Connection, photo_id: int) -> bool:
    """Whether the photo is in the holding area. Raises NotFound if it is unknown or gone."""
    row = conn.execute(
        "SELECT held_batch_id IS NOT NULL FROM photos "
        "WHERE id = ? AND (status = 'present' OR held_batch_id IS NOT NULL)",
        (photo_id,),
    ).fetchone()
    if row is None:
        raise NotFound(f"No photo {photo_id}")
    return bool(row[0])


def photo(conn: sqlite3.Connection, photo_id: int) -> PhotoDetail:
    """Everything about one photo, held or not. Raises NotFound as `is_held` does."""
    with one_moment(conn):
        is_held(conn, photo_id)
        files = photo_files(conn, [photo_id]).get(photo_id, [])
        a = conn.execute(
            "SELECT sharpness, highlights, shadows, noise, sharp_tiles FROM analysis "
            "WHERE file_id = ?",
            (_measured(files),),
        ).fetchone()
        return PhotoDetail(
            photo=_cards(conn, [photo_id])[photo_id],
            files=tuple(files),
            sharpness=a["sharpness"] if a else None,
            highlights=a["highlights"] if a else None,
            shadows=a["shadows"] if a else None,
            noise=a["noise"] if a else None,
            sharp_tiles=_tiles(a["sharp_tiles"]) if a else None,
        )


def _tiles(blob: bytes | None) -> tuple[float, ...] | None:
    if blob is None or len(blob) != _TILES.size:
        return None
    tiles: tuple[float, ...] = _TILES.unpack(blob)
    return tiles if all(math.isfinite(t) for t in tiles) else None


def thumb(conn: sqlite3.Connection, photo_id: int) -> str | None:
    """Where the photo's thumbnail is, relative to the cache folder. None if it has none.
    Raises NotFound as `is_held` does."""
    with one_moment(conn):
        is_held(conn, photo_id)
        file_id = _measured(photo_files(conn, [photo_id]).get(photo_id, []))
        row = conn.execute("SELECT thumb FROM analysis WHERE file_id = ?", (file_id,)).fetchone()
        return None if row is None or row[0] is None else str(row[0])


# --- Piles ---------------------------------------------------------------------------------


def _members(
    conn: sqlite3.Connection, pile_ids: Sequence[int]
) -> dict[int, list[tuple[int, float]]]:
    """(photo id, score) of each pile's current photos, best first, then lowest id."""
    out: dict[int, list[tuple[int, float]]] = {}
    for r in conn.execute(
        "SELECT m.stack_id, m.photo_id, m.score FROM stack_members m "
        f"JOIN photos p ON p.id = m.photo_id WHERE m.stack_id IN {_IDS} AND {CURRENT_SQL} "
        "ORDER BY m.stack_id, m.score DESC, m.photo_id",
        (json.dumps(pile_ids),),
    ):
        out.setdefault(int(r[0]), []).append((int(r[1]), float(r[2])))
    return out


def _measures(
    photo_ids: Sequence[int],
    measured: dict[int, int | None],
    analysis: dict[int, sqlite3.Row],
) -> dict[int, Measures]:
    """What analysis measured of each photo's measured file, as `photo` reads it."""
    none = Measures(None, None, None, None)
    out: dict[int, Measures] = {}
    for pid in photo_ids:
        r = analysis.get(measured.get(pid) or 0)
        out[pid] = (
            none
            if r is None
            else Measures(r["sharpness"], r["highlights"], r["shadows"], r["error"])
        )
    return out


def _pick(stored: int, members: list[tuple[int, float]]) -> int:
    """Our pick, or the best photo left once the pick itself is gone from the pile."""
    return stored if any(pid == stored for pid, _ in members) else members[0][0]


def current_pile(conn: sqlite3.Connection, pile_id: int) -> CurrentPile | None:
    """The pile as `piles_page` shows it: Our pick and the current photos. None if the pile
    is unknown or not shown."""
    with one_moment(conn):
        row = conn.execute(
            "SELECT library_id, pick_photo_id FROM stacks WHERE id = ?", (pile_id,)
        ).fetchone()
        members = _members(conn, [pile_id]).get(pile_id, [])
        if row is None or len(members) < 2:
            return None
        return CurrentPile(int(row[0]), _pick(int(row[1]), members), tuple(p for p, _ in members))


def piles_page(
    conn: sqlite3.Connection,
    library_id: int,
    *,
    kind: PileKind | None = None,
    after: int | None = None,
    limit: int,
    left_only: bool = False,
) -> PilePage:
    """Piles in id order. `total` and `left` count every pile of this kind (or of both),
    whatever `left_only` and `after` say. `place` is a pile's position among all of them."""
    shown = f"""
        WITH shown AS (
            SELECT s.id, s.kind, s.pick_photo_id, max(p.flag = 0) AS unmarked
            FROM stacks s JOIN stack_members m ON m.stack_id = s.id
            JOIN photos p ON p.id = m.photo_id
            WHERE s.library_id = ? AND (? IS NULL OR s.kind = ?) AND {CURRENT_SQL}
            GROUP BY s.id HAVING count(*) > 1
        ), numbered AS (SELECT *, row_number() OVER (ORDER BY id) AS place FROM shown)"""
    with one_moment(conn):
        total, left = conn.execute(
            f"{shown} SELECT count(*), total(unmarked) FROM shown", (library_id, kind, kind)
        ).fetchone()
        rows = conn.execute(
            f"{shown} SELECT id, kind, pick_photo_id, place FROM numbered "
            "WHERE id > ? AND (NOT ? OR unmarked) ORDER BY id LIMIT ?",
            (library_id, kind, kind, after or 0, left_only, limit + 1),
        ).fetchall()
        ids, next_id = _cut([int(r[0]) for r in rows], limit)
        members = _members(conn, ids)
        photo_ids = [pid for pile in members.values() for pid, _ in pile]
        files, by_file, analysis = _read_analysis(conn, photo_ids)
        cards = _cards_from(conn, photo_ids, files, by_file, analysis)
        measured = _measures(photo_ids, by_file, analysis)
        piles = []
        for r in rows[:limit]:
            mine = members[int(r[0])]
            pick = _pick(int(r[2]), mine)
            notes = pile_notes({pid: measured[pid] for pid, _ in mine}, pick)
            piles.append(
                Pile(
                    id=int(r[0]),
                    kind=r[1],
                    pick_photo_id=pick,
                    left=any(cards[pid].flag == 0 for pid, _ in mine),
                    place=int(r[3]),
                    photos=tuple(
                        PileMember(cards[pid], score, measured[pid], notes[pid])
                        for pid, score in mine
                    ),
                )
            )
        return PilePage(tuple(piles), next_id, int(total), int(left))


# --- Soft ----------------------------------------------------------------------------------


@dataclass(frozen=True)
class SoftPhoto:
    photo: PhotoCard
    place: int  # 1-based among the library's soft photos in id order, decided or not
    left: bool  # it has no mark yet
    why: Literal["pile", "alone"]
    line: str  # what follows its name in the reason line
    pile_kind: PileKind | None  # None when alone
    sharpest: PhotoCard | None  # its pile's sharpest measured photo; None when alone


@dataclass(frozen=True)
class SoftPage:
    photos: tuple[SoftPhoto, ...]
    next: int | None
    total: int  # every soft photo of the library, whatever `after` and `left_only` say
    left: int  # those of them without a mark


@dataclass(frozen=True)
class _Soft:
    photo_id: int
    unmarked: bool
    pile_kind: PileKind | None
    sharpest: int | None


def _find_soft(conn: sqlite3.Connection, library_id: int) -> list[_Soft]:
    """Every soft photo of the library, in id order (culler/group/soft.py). One statement reads
    each current photo with its pile and what analysis measured of it; the rest is Python."""
    photos: dict[int, tuple[bool, Measures]] = {}
    piles: dict[int, tuple[PileKind, int, list[tuple[int, float]]]] = {}
    for r in conn.execute(
        f"""
        SELECT p.id, p.flag = 0, a.sharpness, a.highlights, a.shadows, a.error,
               m.stack_id, m.score, s.kind, s.pick_photo_id
        FROM {_FROM_MEASURED}
        LEFT JOIN stack_members m ON m.photo_id = p.id LEFT JOIN stacks s ON s.id = m.stack_id
        WHERE p.library_id = ? AND {CURRENT_SQL}
        """,
        (library_id,),
    ):
        pid = int(r[0])
        photos[pid] = (bool(r[1]), Measures(r[2], r[3], r[4], r[5]))
        if r[6] is not None:
            pile = piles.setdefault(int(r[6]), (r[8], int(r[9]), []))
            pile[2].append((pid, float(r[7])))
    found: dict[int, _Soft] = {}
    in_piles: set[int] = set()
    for kind, stored, members in piles.values():
        if len(members) < 2:
            continue  # not shown: its photo is on its own
        members.sort(key=lambda m: (-m[1], m[0]))  # best first, as `_members`
        order = [pid for pid, _ in members]
        in_piles.update(order)
        soft, sharpest = soft_in_pile(
            {pid: photos[pid][1] for pid in order}, _pick(stored, members), order
        )
        for pid in soft:
            found[pid] = _Soft(pid, photos[pid][0], kind, sharpest)
    for pid, (unmarked, measures) in photos.items():
        if pid not in in_piles and soft_alone(measures):
            found[pid] = _Soft(pid, unmarked, None, None)
    return [found[pid] for pid in sorted(found)]


def soft_page(
    conn: sqlite3.Connection,
    library_id: int,
    *,
    after: int | None = None,
    limit: int,
    left_only: bool = False,
) -> SoftPage:
    """A library's soft photos in id order, after the photo id `after` (which may have left the
    list since). `place`, `total` and `left` count every one of them."""
    with one_moment(conn):
        every = _find_soft(conn, library_id)
        listed = [
            (place, s)
            for place, s in enumerate(every, 1)
            if s.photo_id > (after or 0) and (s.unmarked or not left_only)
        ][: limit + 1]
        ids, next_id = _cut([s.photo_id for _, s in listed], limit)
        page = listed[:limit]
        cards = _cards(
            conn,
            sorted({*ids, *(s.sharpest for _, s in page if s.sharpest is not None)}),
        )
        photos = tuple(
            SoftPhoto(
                photo=cards[s.photo_id],
                place=place,
                left=s.unmarked,
                why="alone" if s.pile_kind is None else "pile",
                line=ALONE_LINE if s.pile_kind is None else PILE_LINE,
                pile_kind=s.pile_kind,
                sharpest=None if s.sharpest is None else cards[s.sharpest],
            )
            for place, s in page
        )
        return SoftPage(photos, next_id, len(every), sum(s.unmarked for s in every))


# --- Copies --------------------------------------------------------------------------------


# Each current photo of the library's copy sets: its size, what ranks it and its place in the
# set (1 is the one to keep). `scope` narrows the sets. If the keeper itself is gone from the
# set, the next best is kept, by the rule that chose it (culler/group/copies.py).
def _ranked(scope: str) -> str:
    return f"""
    WITH copies AS (
        SELECT m.copy_set_id AS set_id, p.id AS photo_id, p.id = s.keeper_photo_id AS chosen,
               p.flag = 0 AS unmarked,
               sum(f.size) AS bytes, max(f.role = 'raw') AS raw, max(f.role = 'xmp') AS xmp,
               min(f.mtime_ns) FILTER (WHERE f.role != 'xmp') AS mtime,
               min(f.rel_path) FILTER (WHERE f.role != 'xmp') AS path
        FROM copy_sets s
        JOIN copy_members m ON m.copy_set_id = s.id
        JOIN photos p ON p.id = m.photo_id
        JOIN files f ON f.photo_id = p.id AND f.state = 'present'
        WHERE s.library_id = ? AND {scope} AND {CURRENT_SQL}
        GROUP BY m.copy_set_id, p.id
    ), ranked AS (
        SELECT set_id, photo_id, bytes, raw, xmp, mtime, count(*) OVER (PARTITION BY set_id) AS n,
               max(unmarked) OVER (PARTITION BY set_id) AS undecided,
               row_number() OVER (PARTITION BY set_id ORDER BY
                   chosen DESC, raw DESC, xmp DESC, mtime, length(path), path) AS place
        FROM copies
    )"""


_ALL_SETS: Final = "1"
_THESE_SETS: Final = f"s.id IN {_IDS}"


def current_copy_set(conn: sqlite3.Connection, set_id: int) -> tuple[int, ...] | None:
    """The set's current photos as `copies_page` shows them (any order), or None if the set is
    unknown or has fewer than two."""
    row = conn.execute("SELECT library_id FROM copy_sets WHERE id = ?", (set_id,)).fetchone()
    if row is None:
        return None
    ids = [
        int(r[0])
        for r in conn.execute(
            f"{_ranked('s.id = ?')} SELECT photo_id FROM ranked WHERE n > 1 ORDER BY place",
            (int(row[0]), set_id),
        )
    ]
    return tuple(ids) if ids else None


def _why(members: Sequence[sqlite3.Row]) -> str:
    """Why the first of these is our pick (C3): the first row that applies."""
    pick, others = members[0], members[1:]
    if pick["raw"] and not all(o["raw"] for o in others):
        return "is our pick: it has its RAW file with it."
    if pick["xmp"] and not all(o["xmp"] for o in others):
        return "is our pick: it has an edits file (XMP) beside it."
    if pick["mtime"] is not None and all(
        o["mtime"] is not None and pick["mtime"] < o["mtime"] for o in others
    ):
        return "is our pick: it is the oldest copy."
    return "is our pick. The copies are all the same."


def copies_page(
    conn: sqlite3.Connection,
    library_id: int,
    *,
    after: int | None = None,
    limit: int,
    left_only: bool = False,
) -> CopyPage:
    """Copy sets in id order. `total`, `left` and `bytes_back` cover the whole library;
    `place` is a set's position among all of them."""
    with one_moment(conn):
        # One pass over the library's sets (`whole`, worked out once): the totals are one row
        # over all of them, and the page is joined to it, so a page past the end or with
        # nothing left still has its totals, from the same pass.
        found = conn.execute(
            f"{_ranked(_ALL_SETS)}, whole AS MATERIALIZED (SELECT * FROM ranked WHERE n > 1), "
            "totals AS (SELECT count(*) FILTER (WHERE place = 1) AS total, "
            "count(*) FILTER (WHERE place = 1 AND undecided) AS left_, "
            "coalesce(sum(bytes) FILTER (WHERE place > 1), 0) AS back FROM whole), "
            "numbered AS (SELECT set_id, photo_id, undecided, "
            "row_number() OVER (ORDER BY set_id) AS sno FROM whole WHERE place = 1), "
            "page AS (SELECT set_id, photo_id, sno FROM numbered "
            "WHERE set_id > ? AND (NOT ? OR undecided) ORDER BY set_id LIMIT ?) "
            "SELECT page.set_id, page.photo_id, page.sno, totals.total, totals.left_, "
            "totals.back FROM totals LEFT JOIN page ORDER BY page.set_id",
            (library_id, after or 0, left_only, limit + 1),
        ).fetchall()
        total, left, bytes_back = found[0]["total"], found[0]["left_"], found[0]["back"]
        rows = [r for r in found if r["set_id"] is not None]
        ids, next_id = _cut([int(r[0]) for r in rows], limit)
        members: dict[int, list[sqlite3.Row]] = {i: [] for i in ids}
        for r in conn.execute(
            f"{_ranked(_THESE_SETS)} SELECT set_id, photo_id, bytes, raw, xmp, mtime FROM ranked "
            "WHERE n > 1 ORDER BY set_id, place",
            (library_id, json.dumps(ids)),
        ):
            members[int(r["set_id"])].append(r)
        cards = _cards(conn, [int(m["photo_id"]) for mine in members.values() for m in mine])
        sets = []
        for r in rows[:limit]:
            mine = members[int(r["set_id"])]
            photos = tuple(CopyMember(cards[int(m["photo_id"])], int(m["bytes"])) for m in mine)
            sets.append(
                CopySet(
                    id=int(r["set_id"]),
                    keeper_photo_id=int(r["photo_id"]),
                    place=int(r["sno"]),
                    left=any(p.photo.flag == 0 for p in photos),
                    why=_why(mine),
                    photos=photos,
                )
            )
        return CopyPage(tuple(sets), next_id, int(total), int(left), int(bytes_back))


# --- Libraries -----------------------------------------------------------------------------


def check_library(conn: sqlite3.Connection, library_id: int) -> None:
    """Raises NotFound for an unknown library. The pages don't: theirs is just empty."""
    if conn.execute("SELECT 1 FROM libraries WHERE id = ?", (library_id,)).fetchone() is None:
        raise NotFound(f"No library {library_id}")


def libraries(conn: sqlite3.Connection) -> list[LibrarySummary]:
    """Every library with its counts, in the order they were added."""
    with one_moment(conn):
        photos = {
            int(r[0]): r
            for r in conn.execute(
                f"""
                SELECT p.library_id,
                       count(*) FILTER (WHERE {CURRENT_SQL}) AS photos,
                       count(*) FILTER (WHERE {CURRENT_SQL} AND p.flag = ?) AS keep,
                       count(*) FILTER (WHERE {CURRENT_SQL} AND p.flag = ?) AS set_aside,
                       count(p.held_batch_id) AS held
                FROM photos p GROUP BY p.library_id
                """,
                (KEEP, SET_ASIDE),
            )
        }
        set_aside_bytes = {
            int(r[0]): int(r[1])
            for r in conn.execute(
                "SELECT p.library_id, sum(f.size) FROM photos p "
                "JOIN files f ON f.photo_id = p.id AND f.state = 'present' "
                f"WHERE {CURRENT_SQL} AND p.flag = ? GROUP BY p.library_id",
                (SET_ASIDE,),
            )
        }
        groups = {
            (int(r[0]), str(r[1])): int(r[2])
            for r in conn.execute(
                f"""
                SELECT library_id, kind, count(*) FROM (
                    SELECT s.library_id, s.kind FROM stacks s
                    JOIN stack_members m ON m.stack_id = s.id JOIN photos p ON p.id = m.photo_id
                    WHERE {CURRENT_SQL} GROUP BY s.id HAVING count(*) > 1
                    UNION ALL
                    SELECT c.library_id, 'copies' FROM copy_sets c
                    JOIN copy_members m ON m.copy_set_id = c.id JOIN photos p ON p.id = m.photo_id
                    WHERE {CURRENT_SQL} GROUP BY c.id HAVING count(*) > 1
                ) GROUP BY library_id, kind
                """
            )
        }
        out: list[LibrarySummary] = []
        for r in conn.execute(
            "SELECT l.id, l.root, l.sorted, max(s.finished_at) AS last_scan, "
            "(SELECT closed_folders FROM scans c WHERE c.library_id = l.id "
            " ORDER BY c.finished_at DESC, c.id DESC LIMIT 1) AS closed_folders "
            "FROM libraries l LEFT JOIN scans s ON s.library_id = l.id GROUP BY l.id ORDER BY l.id"
        ):
            library_id = int(r["id"])
            counts = photos.get(library_id)
            out.append(
                LibrarySummary(
                    id=library_id,
                    root=str(r["root"]),
                    photos=int(counts["photos"]) if counts else 0,
                    keep=int(counts["keep"]) if counts else 0,
                    set_aside=int(counts["set_aside"]) if counts else 0,
                    set_aside_bytes=set_aside_bytes.get(library_id, 0),
                    held=int(counts["held"]) if counts else 0,
                    bursts=groups.get((library_id, "burst"), 0),
                    lookalikes=groups.get((library_id, "lookalikes"), 0),
                    copy_sets=groups.get((library_id, "copies"), 0),
                    waiting=waiting(conn, library_id),
                    sorted=bool(r["sorted"]),
                    unopened=unopened(conn, library_id),
                    heic=heic_waiting(conn, library_id),
                    closed_folders=int(r["closed_folders"] or 0),
                    last_scan=r["last_scan"],
                )
            )
        return out
