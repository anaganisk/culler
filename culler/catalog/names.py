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
from collections.abc import Container, Mapping
from typing import Final

from culler.catalog.flags import joined
from culler.safety.checks import HOLDING_DIR
from culler.scan.pairing import group_folder, role_of, stem_of_key

GONE_DIR: Final = ".culler-gone"  # names only: no such folder is ever made

_IDS: Final = "(SELECT value FROM json_each(?))"


def _under(place: str, path: str) -> str:
    return f"{place}/{path}" if path else place


def original(path: str) -> str:
    """The path or folder that a name belongs to, whether it was given up or not."""
    parts = path.split("/", 2)
    if parts[0] not in (HOLDING_DIR, GONE_DIR):
        return path
    return parts[2] if len(parts) > 2 else ""


def gave_up(conn: sqlite3.Connection, photo_id: int) -> bool:
    """Whether the photo gave up its names. It does so as a whole, with all its files."""
    row = conn.execute("SELECT folder FROM photos WHERE id = ?", (photo_id,)).fetchone()
    return row is not None and original(str(row[0])) != str(row[0])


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
    folder = conn.execute("SELECT folder FROM photos WHERE id = ?", (photo_id,)).fetchone()[0]
    conn.execute("UPDATE photos SET folder = ? WHERE id = ?", (_under(place, folder), photo_id))


def retire(conn: sqlite3.Connection, photo_id: int) -> None:
    """Free the place of a photo that has no picture file there any more. Its files keep their
    names, so one that comes back still has its mark."""
    folder = conn.execute("SELECT folder FROM photos WHERE id = ?", (photo_id,)).fetchone()[0]
    conn.execute(
        "UPDATE photos SET status = 'missing', folder = ? WHERE id = ?",
        (_under(f"{GONE_DIR}/{photo_id}", original(str(folder))), photo_id),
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


def _around(conn: sqlite3.Connection, photo_id: int) -> tuple[set[int], dict[str, int]]:
    """What may pair with this photo: the other photos with its stem, and sidecars that belong to
    no photo (path to file id)."""
    library, folder, key = conn.execute(
        "SELECT library_id, folder, key FROM photos WHERE id = ?", (photo_id,)
    ).fetchone()
    stem = stem_of_key(str(key))
    photos = {
        int(r[0])
        for r in conn.execute(
            "SELECT id, key FROM photos WHERE library_id = ? AND folder = ? AND key = ? UNION ALL "
            "SELECT id, key FROM photos "
            "WHERE library_id = ? AND folder = ? AND key > ? AND key < ?",
            (library, folder, stem, library, folder, "\x00", "\x01"),
        )
        if stem_of_key(str(r[1])) == stem
    }
    photos.discard(photo_id)
    pictures = {
        str(r[0])
        for r in conn.execute(
            f"SELECT rel_path FROM files WHERE photo_id IN {_IDS} AND state = 'present' "
            "AND role != 'xmp'",
            (json.dumps([photo_id, *photos]),),
        )
    }
    # As cameras and programs spell them. The next scan that pairs this folder finds any other.
    prefix = f"{folder}/" if folder else ""
    sidecars = {
        prefix + spelt + ext
        for rel in pictures
        for name in (rel.removeprefix(prefix), rel.removeprefix(prefix).rpartition(".")[0])
        for spelt in (name, name.lower(), name.upper())
        for ext in (".xmp", ".XMP")
    }
    loose = conn.execute(
        f"SELECT rel_path, id FROM files WHERE library_id = ? AND rel_path IN {_IDS} "
        "AND photo_id IS NULL AND state = 'present'",
        (library, json.dumps(list(sidecars))),
    )
    return photos, {str(r[0]): int(r[1]) for r in loose}


def neighbours(conn: sqlite3.Connection, photo_id: int) -> set[str]:
    """The files to look for on the disk before `pair_again`, which needs to know which of them
    are there."""
    photos, loose = _around(conn, photo_id)
    rows = conn.execute(
        f"SELECT rel_path FROM files WHERE state = 'present' AND photo_id IN {_IDS}",
        (json.dumps([p for p in photos if _batch_of(conn, p) is None]),),
    )
    return {str(r[0]) for r in rows} | set(loose)


def is_taken(conn: sqlite3.Connection, photo_id: int, rel_path: str) -> bool:
    """Whether the catalog has the name for a file that isn't this photo's."""
    row = conn.execute(
        "SELECT 1 FROM photos p JOIN files f ON f.library_id = p.library_id "
        "WHERE p.id = ? AND f.rel_path = ? AND f.photo_id IS NOT p.id",
        (photo_id, rel_path),
    ).fetchone()
    return row is not None


def take_back(conn: sqlite3.Connection, photo_id: int, paths: Mapping[int, str]) -> None:
    """A photo leaves the holding area and has its names again: `paths` says where each of its
    files is (by id). Its other files are gone, and no part of it any more.

    Whatever has one of those names now gives it up, because the file there is this photo's: a
    held photo as in `give_up`, any other row as `.culler-gone/<row id>/...`, missing and part of
    no photo. `pair_again` comes next: until then the key may be a makeshift one.
    """
    conn.execute(
        "UPDATE files SET photo_id = NULL, state = 'missing' WHERE photo_id = ? "
        f"AND id NOT IN {_IDS}",
        (photo_id, json.dumps(list(paths))),
    )
    if not gave_up(conn, photo_id):
        return  # nobody else can have them
    library, folder, key, flag = conn.execute(
        "SELECT library_id, folder, key, flag FROM photos WHERE id = ?", (photo_id,)
    ).fetchone()
    folder = original(str(folder))
    mark = int(flag)
    for file_id, rel in paths.items():
        taker = conn.execute(
            "SELECT f.id, f.photo_id, p.flag, f.state = 'present' AND f.size = m.size "
            "AND f.mtime_ns = m.mtime_ns FROM files f JOIN files m ON m.id = ? "
            "LEFT JOIN photos p ON p.id = f.photo_id "
            "WHERE f.library_id = ? AND f.rel_path = ? AND f.id != m.id",
            (file_id, library, rel),
        ).fetchone()
        if taker is None:
            continue
        taker_id, its_photo, its_mark, same_file = taker
        batch = None if its_photo is None else _batch_of(conn, its_photo)
        if batch is not None:
            give_up(conn, its_photo, *batch)
        elif same_file and its_mark is not None:  # this very file, catalogued as another photo
            mark = joined((mark, int(its_mark)))
        # Unless it just gave the name up.
        conn.execute(
            f"UPDATE files SET rel_path = '{GONE_DIR}/' || id || '/' || rel_path, "
            "state = 'missing', photo_id = NULL WHERE id = ? AND rel_path = ?",
            (taker_id, rel),
        )
        if batch is None and its_photo is not None and not _has_picture(conn, its_photo):
            retire(conn, its_photo)
    conn.executemany(
        "UPDATE files SET rel_path = ? WHERE id = ?", [(rel, i) for i, rel in paths.items()]
    )
    other = conn.execute(
        "SELECT id FROM photos WHERE library_id = ? AND folder = ? AND key = ?",
        (library, folder, key),
    ).fetchone()
    if other is not None:
        batch = _batch_of(conn, other[0])
        if batch is not None:
            give_up(conn, other[0], *batch)
        else:
            key = f"\x00{stem_of_key(str(key))}.\x00{photo_id}"  # no file can have this name
    conn.execute(
        "UPDATE photos SET folder = ?, key = ?, flag = ? WHERE id = ?",
        (folder, key, mark, photo_id),
    )


def _has_picture(conn: sqlite3.Connection, photo_id: int) -> bool:
    row = conn.execute(
        "SELECT 1 FROM files WHERE photo_id = ? AND state = 'present' AND role != 'xmp' LIMIT 1",
        (photo_id,),
    ).fetchone()
    return row is not None


def needs_pairing(conn: sqlite3.Connection, photo_id: int) -> bool:
    """Whether `pair_again` might change anything for a photo that was just released."""
    row = conn.execute("SELECT folder, key FROM photos WHERE id = ?", (photo_id,)).fetchone()
    if original(str(row[0])) != str(row[0]):
        return False  # joined with another photo already
    photos, loose = _around(conn, photo_id)
    return bool(photos or loose) or "\x00" in str(row[1]) or not _has_picture(conn, photo_id)


def pair_again(
    conn: sqlite3.Connection, photo_id: int, there: Container[str], *, keep_row: bool
) -> None:
    """Pair the files with this photo's stem as a scan would, so that the next one has nothing
    to rearrange. `there` says which of the `neighbours` are on the disk; the photo's own are.

    The photo may be joined with files that came meanwhile (R24 gives the mark), or its stem may
    no longer be its own. Photos keep their rows as far as possible, this one first. But one that
    gains a file gets a new row, so that no plan made before moves a file it didn't show. With
    `keep_row` this photo is an exception: it was held, so it is in no plan.
    """
    library, folder, flag = conn.execute(
        "SELECT library_id, folder, flag FROM photos WHERE id = ?", (photo_id,)
    ).fetchone()
    photos, loose = _around(conn, photo_id)
    ids = {rel: file_id for rel, file_id in loose.items() if rel in there}
    owner: dict[str, int] = {}
    marks = {photo_id: int(flag)}  # of the photos whose files are paired again
    for other in sorted(photos):
        batch = _batch_of(conn, other)
        if batch is not None:
            give_up(conn, other, *batch)
            continue
        row = conn.execute("SELECT flag FROM photos WHERE id = ?", (other,)).fetchone()
        marks[other] = int(row[0])
    had: dict[int, set[str]] = {photo: set() for photo in marks}  # file names
    for photo in marks:
        for file_id, rel in conn.execute(
            "SELECT id, rel_path FROM files WHERE photo_id = ? AND state = 'present'", (photo,)
        ).fetchall():
            if photo == photo_id or rel in there:
                ids[rel], owner[rel] = file_id, photo
                had[photo].add(rel.rpartition("/")[2])
            else:
                conn.execute("UPDATE files SET state = 'missing' WHERE id = ?", (file_id,))
    for photo in marks:  # out of the way of each other's keys; one without pictures stays there
        retire(conn, photo)

    prefix = f"{folder}/" if folder else ""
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
            if owner[rel] in free
            and ((keep_row and owner[rel] == photo_id) or had[owner[rel]].issuperset(files))
        ]
        if owners:
            row_id = photo_id if photo_id in owners else owners[0]
            free.remove(row_id)
        else:
            row_id = conn.execute(
                "INSERT INTO photos (library_id, folder, key) VALUES (?, ?, ?) RETURNING id",
                (library, folder, key),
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
