"""Names that photos in the Holding area give up, and take back (R22 in docs/DECISIONS.md).

In the catalog a file has its path and a photo its folder and pairing key, and no two can have
the same. While a photo is held, new files may turn up at its old place. Its rows then give up
the name: the files go by where they are, `.culler-holding/<batch>/<old path>`, and the photo's
folder becomes `.culler-holding/<batch>/<old folder>`. So the new files get rows of their own,
and the held photo keeps its mark, time and picture. When the photo is in its place again,
it takes them back. A row that has the name by then, and whose file is gone, moves out of the way
in turn.

The batch's journal (`batch_files`) is what says where a file belongs. A name given up is never
used to find a file. Nothing here looks at the disk, and every write needs a transaction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass
from typing import Final

from culler.catalog.flags import joined
from culler.safety.checks import HOLDING_DIR
from culler.scan.pairing import fold, group_folder, role_of, stem_of_key

# Names only: no such folder is ever made.
GONE_DIR: Final = ".culler-gone"  # of a row whose file or photo is gone, and its place taken
BACK_DIR: Final = ".culler-back"  # of a photo that came back and is not paired yet

_IDS: Final = "(SELECT value FROM json_each(?))"


def _under(place: str, path: str) -> str:
    return f"{place}/{path}" if path else place


def original(path: str) -> str:
    """The path or folder that a name belongs to, whether it was given up or not."""
    parts = path.split("/", 2)
    if parts[0] not in (HOLDING_DIR, GONE_DIR, BACK_DIR):
        return path
    return parts[2] if len(parts) > 2 else ""


def gave_up(conn: sqlite3.Connection, photo_id: int) -> bool:
    """Whether the photo gave up its names. It does so as a whole, with all its files."""
    row = conn.execute("SELECT folder FROM photos WHERE id = ?", (photo_id,)).fetchone()
    return row is not None and str(row[0]).startswith(f"{HOLDING_DIR}/")


def give_up(conn: sqlite3.Connection, photo_id: int, batch_id: int, batch: str) -> None:
    """Free the names of a photo that is in this batch, whose folder is called `batch`."""
    if gave_up(conn, photo_id):
        return
    place = f"{HOLDING_DIR}/{batch}"
    conn.executemany(
        "UPDATE files SET rel_path = ? WHERE id = ? AND rel_path = ?",
        [
            (_under(place, str(r[1])), int(r[0]), str(r[1]))
            for r in conn.execute(
                "SELECT file_id, rel_path FROM batch_files WHERE batch_id = ? AND photo_id = ?",
                (batch_id, photo_id),
            ).fetchall()
        ],
    )
    row = conn.execute("SELECT folder FROM photos WHERE id = ?", (photo_id,)).fetchone()
    folder = _under(place, original(str(row[0])))
    conn.execute("UPDATE photos SET folder = ? WHERE id = ?", (folder, photo_id))


def retire(conn: sqlite3.Connection, photo_id: int) -> None:
    """Free the place of a photo that has no picture file there any more. Its files keep their
    names, so one that comes back still has its mark."""
    folder = conn.execute("SELECT folder FROM photos WHERE id = ?", (photo_id,)).fetchone()[0]
    conn.execute(
        "UPDATE photos SET status = 'missing', folder = ? WHERE id = ?",
        (_under(f"{GONE_DIR}/{photo_id}", original(str(folder))), photo_id),
    )


def _forget(conn: sqlite3.Connection, file_id: int) -> None:
    """Free the name of a file that is gone for good. It is part of no photo any more."""
    conn.execute(
        f"UPDATE files SET rel_path = '{GONE_DIR}/' || id || '/' || rel_path, "
        "state = 'missing', photo_id = NULL WHERE id = ?",
        (file_id,),
    )


def _batch_of(conn: sqlite3.Connection, photo_id: int) -> tuple[int, str] | None:
    """The batch that holds the photo, or was about to when it was cut short."""
    row = conn.execute(
        "SELECT t.id, t.folder FROM photos p JOIN batches t ON t.id = p.held_batch_id "
        "WHERE p.id = ? UNION ALL "
        "SELECT t.id, t.folder FROM batches t JOIN batch_files b ON b.batch_id = t.id "
        "WHERE t.state = 'moving' AND b.photo_id = ? AND b.moved = 0 LIMIT 1",
        (photo_id, photo_id),
    ).fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


def is_taken(conn: sqlite3.Connection, photo_id: int, rel_path: str) -> bool:
    """Whether the catalog has this file for another photo, maybe under another spelling (upper
    and lower case, Unicode) that the disk takes for the same name."""
    library, folder, key = conn.execute(
        "SELECT library_id, folder, key FROM photos WHERE id = ?", (photo_id,)
    ).fetchone()
    if conn.execute(
        "SELECT 1 FROM files WHERE library_id = ? AND rel_path = ? AND photo_id IS NOT ?",
        (library, rel_path, photo_id),
    ).fetchone():
        return True
    stem = stem_of_key(str(key))
    names = conn.execute(
        "SELECT f.rel_path FROM photos p JOIN files f ON f.photo_id = p.id "
        "WHERE p.library_id = ? AND p.folder = ? AND (p.key = ? OR (p.key > ? AND p.key < ?)) "
        "AND p.id != ? AND p.held_batch_id IS NULL AND f.state = 'present'",
        (library, original(str(folder)), stem, "\x00", "\x01", photo_id),
    )
    return any(fold(str(name)) == fold(rel_path) for (name,) in names)


def take_back(conn: sqlite3.Connection, photo_id: int, paths: Mapping[int, str]) -> None:
    """A photo leaves the holding area and has its names again: `paths` says where each of its
    files is (by id). Its other files are gone, and no part of it any more.

    Whatever has one of those names now gives it up, because the file there is this photo's: a
    held photo as in `give_up`, any other row as `.culler-gone/<row id>/...`, missing and part of
    no photo. `pair_again` comes next: until then the photo's folder is `.culler-back/<id>/...`,
    so that its key is in nobody's way. If no picture file is left, the photo is gone.
    """
    conn.execute(
        "UPDATE files SET photo_id = NULL, state = 'missing' WHERE photo_id = ? "
        f"AND id NOT IN {_IDS}",
        (photo_id, json.dumps(list(paths))),
    )
    library, folder, flag = conn.execute(
        "SELECT library_id, folder, flag FROM photos WHERE id = ?", (photo_id,)
    ).fetchone()
    mark = int(flag)
    for file_id, rel in paths.items() if gave_up(conn, photo_id) else ():
        taker = conn.execute(
            "SELECT f.id, f.photo_id, p.flag, f.state = 'present' AND f.size = m.size "
            "AND f.mtime_ns = m.mtime_ns FROM files f JOIN files m ON m.id = ? "
            "LEFT JOIN photos p ON p.id = f.photo_id "
            "WHERE f.library_id = ? AND f.rel_path = ? AND f.id != m.id",
            (file_id, library, rel),
        ).fetchone()
        if taker is not None:
            taker_id, its_photo, its_mark, same_file = taker
            batch = None if its_photo is None else _batch_of(conn, its_photo)
            if batch is not None:
                give_up(conn, its_photo, *batch)
            elif same_file and its_mark is not None:  # this very file, catalogued as another photo
                mark = joined((mark, int(its_mark)))
            if (
                conn.execute("SELECT rel_path FROM files WHERE id = ?", (taker_id,)).fetchone()[0]
                == rel
            ):
                _forget(conn, taker_id)
            if batch is None and its_photo is not None and not _has_picture(conn, its_photo):
                retire(conn, its_photo)
        conn.execute("UPDATE files SET rel_path = ? WHERE id = ?", (rel, file_id))
    if _has_picture(conn, photo_id):
        place = _under(f"{BACK_DIR}/{photo_id}", original(str(folder)))
        conn.execute("UPDATE photos SET folder = ?, flag = ? WHERE id = ?", (place, mark, photo_id))
    else:
        conn.execute("UPDATE files SET photo_id = NULL WHERE photo_id = ?", (photo_id,))
        retire(conn, photo_id)


def _has_picture(conn: sqlite3.Connection, photo_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM files WHERE photo_id = ? AND state = 'present' AND role != 'xmp' LIMIT 1",
        (photo_id,),
    ).fetchone()
    return row is not None


# --- Pairing on the way back ---------------------------------------------------------------


@dataclass
class Stem:
    """Files of one stem in one folder, where photos came back."""

    library: int
    folder: str
    stem: str
    back: list[int]  # the photos that came back
    others: list[int]  # the photos that are there already, held ones too


def stems_of(conn: sqlite3.Connection, photo_ids: Iterable[int]) -> list[Stem]:
    """What has to be paired for these photos, which were just released. Each folder is read
    once, however many photos came back to it."""
    found: dict[tuple[int, str, str], Stem] = {}
    for photo_id in photo_ids:
        library, folder, key, status = conn.execute(
            "SELECT library_id, folder, key, status FROM photos WHERE id = ?", (photo_id,)
        ).fetchone()
        place = (int(library), original(str(folder)), stem_of_key(str(key)))
        stem = found.setdefault(place, Stem(*place, [], []))
        if status == "present":  # else it has no picture: only its sidecars may have come back
            stem.back.append(photo_id)
    for library, folder in {place[:2] for place in found}:
        for photo_id, key in conn.execute(
            "SELECT id, key FROM photos WHERE library_id = ? AND folder = ?", (library, folder)
        ):
            here = found.get((library, folder, stem_of_key(str(key))))
            if here is not None:
                here.others.append(int(photo_id))
    return list(found.values())


def _loose(conn: sqlite3.Connection, stem: Stem) -> dict[str, int]:
    """Sidecars of these photos that belong to no photo: path to file id."""
    prefix = f"{stem.folder}/" if stem.folder else ""
    pictures = [
        str(r[0]).removeprefix(prefix)
        for r in conn.execute(
            f"SELECT rel_path FROM files WHERE photo_id IN {_IDS} AND state = 'present' "
            "AND role != 'xmp'",
            (json.dumps(stem.back + stem.others),),
        )
    ]
    # As cameras and programs spell them. The next scan that pairs this folder finds any other.
    sidecars = {
        prefix + spelt + ext
        for picture in pictures
        for name in (picture, picture.rpartition(".")[0])
        for spelt in (name, name.lower(), name.upper())
        for ext in (".xmp", ".XMP")
    }
    rows = conn.execute(
        f"SELECT rel_path, id FROM files WHERE library_id = ? AND rel_path IN {_IDS} "
        "AND photo_id IS NULL AND state = 'present'",
        (stem.library, json.dumps(list(sidecars))),
    )
    return {str(r[0]): int(r[1]) for r in rows}


def _present(conn: sqlite3.Connection, photo_ids: Iterable[int]) -> list[str]:
    rows = conn.execute(
        f"SELECT rel_path FROM files WHERE state = 'present' AND photo_id IN {_IDS}",
        (json.dumps(list(photo_ids)),),
    )
    return [str(r[0]) for r in rows]


def files_of(conn: sqlite3.Connection, stem: Stem) -> tuple[list[str], list[str]]:
    """The files of the photos that came back, and the others that `pair_again` needs to know
    about: are they on the disk?"""
    others = [p for p in stem.others if _batch_of(conn, p) is None]
    return _present(conn, stem.back), [*_present(conn, others), *_loose(conn, stem)]


def pair_again(
    conn: sqlite3.Connection,
    stem: Stem,
    there: Container[str],
    same: Mapping[str, str],
    *,
    keep_rows: bool,
) -> None:
    """Pair the files of a stem as a scan would, so that the next one has nothing to rearrange.

    `there` says which of the other files are on the disk. `same` are those that turned out to be
    a file that came back, under another spelling of its name: other name to its own.

    A photo that came back may be joined with files that are there (R24 gives the mark), or the
    stem may not be its own any more. Photos keep their rows as far as possible, those that came
    back first. Without `keep_rows` one whose files change gets a new row: recovery runs inside
    the confirming of a plan, which must move exactly the files it showed.
    """
    folder, back = stem.folder, set(stem.back)
    prefix = f"{folder}/" if folder else ""
    loose = _loose(conn, stem)
    if not stem.others and not loose and len(back) == 1:
        (photo_id,) = back
        if len(group_folder([r.removeprefix(prefix) for r in _present(conn, back)]).photos) == 1:
            conn.execute(
                "UPDATE photos SET folder = ?, key = ? WHERE id = ?", (folder, stem.stem, photo_id)
            )
            return
    ids = {rel: file_id for rel, file_id in loose.items() if rel in there}
    owner: dict[str, int] = {}
    marks: dict[int, int] = {}  # of the photos whose files are paired again
    for photo in [*stem.back, *sorted(stem.others)]:
        batch = _batch_of(conn, photo) if photo not in back else None
        if batch is not None:
            give_up(conn, photo, *batch)
            continue
        row = conn.execute("SELECT flag FROM photos WHERE id = ?", (photo,)).fetchone()
        marks[photo] = int(row[0])
    had: dict[int, set[str]] = {photo: set() for photo in marks}  # file names
    sizes: dict[str, tuple[int, int]] = {}
    for photo in marks:  # those that came back come first
        for file_id, rel, size, mtime_ns in conn.execute(
            "SELECT id, rel_path, size, mtime_ns FROM files "
            "WHERE photo_id = ? AND state = 'present'",
            (photo,),
        ).fetchall():
            if photo in back or rel in there:
                ids[rel], owner[rel], sizes[rel] = file_id, photo, (size, mtime_ns)
                had[photo].add(rel.rpartition("/")[2])
            elif (mine := same.get(rel)) is not None and sizes.get(mine) == (size, mtime_ns):
                marks[owner[mine]] = joined((marks[owner[mine]], marks[photo]))
                _forget(conn, file_id)
            else:
                conn.execute("UPDATE files SET state = 'missing' WHERE id = ?", (file_id,))
    for photo in marks:  # out of the way of each other's keys; one without pictures stays there
        retire(conn, photo)

    grouped = group_folder([rel.removeprefix(prefix) for rel in ids])
    conn.executemany(
        "UPDATE files SET photo_id = NULL WHERE id = ?",
        [(ids[prefix + name],) for name in grouped.orphans],
    )
    groups = [
        (key, files, sorted((prefix + f for f in files if role_of(f) != "xmp"), key=_rank))
        for key, files in grouped.photos.items()
    ]
    free = set(marks)
    for key, files, pictures in sorted(groups, key=lambda group: _rank(group[2][0])):
        owners = [
            owner[rel]
            for rel in pictures
            if owner[rel] in free and (keep_rows or had[owner[rel]] == set(files))
        ]
        if owners:
            row_id = next((photo for photo in owners if photo in back), owners[0])
            free.remove(row_id)
        else:
            row_id = conn.execute(
                "INSERT INTO photos (library_id, folder, key) VALUES (?, ?, ?) RETURNING id",
                (stem.library, folder, key),
            ).fetchone()[0]
        conn.execute(
            "UPDATE photos SET folder = ?, key = ?, status = 'present', flag = ? WHERE id = ?",
            (folder, key, joined(marks[owner[rel]] for rel in pictures), row_id),
        )
        conn.executemany(
            "UPDATE files SET photo_id = ? WHERE id = ?", [(row_id, ids[prefix + f]) for f in files]
        )


def _rank(rel_path: str) -> tuple[int, str]:
    """Which file a photo goes by comes first: JPEG, HEIC, other image, RAW."""
    return ("jpeg", "heic", "image", "raw").index(role_of(rel_path) or ""), rel_path


def unpaired(conn: sqlite3.Connection, library_id: int) -> list[tuple[int, str]]:
    """Photos that came back but were never paired, because Culler died or the drive went away:
    (id, folder)."""
    rows = conn.execute(
        "SELECT id, folder FROM photos WHERE library_id = ? AND folder >= ? AND folder < ? "
        "AND status = 'present' AND held_batch_id IS NULL",
        (library_id, f"{BACK_DIR}/", f"{BACK_DIR}0"),  # '0' comes right after '/'
    )
    return [(int(r[0]), original(str(r[1]))) for r in rows]


def settle(conn: sqlite3.Connection, photo_id: int, folder: str) -> None:
    """Give an unpaired photo its place, if that is free, before a scan pairs its folder."""
    conn.execute(
        "UPDATE photos SET folder = ? WHERE id = ? AND NOT EXISTS (SELECT 1 FROM photos o "
        "WHERE o.library_id = photos.library_id AND o.folder = ? AND o.key = photos.key)",
        (folder, photo_id, folder),
    )
