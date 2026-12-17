"""Names that photos in the Holding area give up, and take back (R22 in docs/DECISIONS.md).

In the catalog a file has its path and a photo its folder and pairing key, and no two can have
the same. While a photo is held, new files may turn up at its old place. Its rows then give up
the name: the files go by where they are, `.culler-holding/<batch>/<old path>`, and the photo's
folder becomes `.culler-holding/<batch>/<old folder>`. So the new files get rows of their own,
and the held photo keeps its mark, time and picture. Put them back gives the names back. A row
that has the name by then, and whose file is gone, moves out of the way in turn.

The batch's journal (`batch_files`) is what says where a file belongs. A name given up is never
used to find a file. Nothing here looks at the disk, and every write needs a transaction.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Container, Iterable, Mapping
from typing import Final

from culler.safety.checks import HOLDING_DIR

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


def _exact_key(conn: sqlite3.Connection, names: Mapping[int, str]) -> str:
    """The key pairing gives a photo that shares its stem with another: its main file's name."""
    row = conn.execute(
        f"SELECT id FROM files WHERE id IN {_IDS} ORDER BY role = 'xmp', "
        "CASE role WHEN 'jpeg' THEN 0 WHEN 'heic' THEN 1 WHEN 'image' THEN 2 ELSE 3 END, id",
        (json.dumps(list(names)),),
    ).fetchone()
    return "\x00" + names[int(row[0])].rpartition("/")[2]


def _rivals(conn: sqlite3.Connection, photo_id: int, names: Mapping[int, str]) -> set[int]:
    """The other photos that have one of these names now, or this photo's folder and key."""
    library, folder, key = conn.execute(
        "SELECT library_id, folder, key FROM photos WHERE id = ?", (photo_id,)
    ).fetchone()
    found = conn.execute(
        f"SELECT photo_id FROM files WHERE library_id = ? AND rel_path IN {_IDS} "
        "AND photo_id IS NOT NULL UNION "
        "SELECT id FROM photos WHERE library_id = ? AND folder = ? AND key IN (?, ?)",
        (
            library,
            json.dumps(list(names.values())),
            library,
            original(str(folder)),
            key,
            _exact_key(conn, names),
        ),
    )
    return {int(r[0]) for r in found} - {photo_id}


def rival_files(conn: sqlite3.Connection, photo_id: int, names: Mapping[int, str]) -> Iterable[str]:
    """The files to look for on the disk before `take_back`: whether they are there decides
    if the photos they belong to are still around."""
    rows = conn.execute(
        f"SELECT rel_path FROM files WHERE state = 'present' AND photo_id IN {_IDS}",
        (json.dumps(list(_rivals(conn, photo_id, names))),),
    )
    return {str(r[0]) for r in rows} - set(names.values())


def take_back(
    conn: sqlite3.Connection, photo_id: int, names: Mapping[int, str], there: Container[str]
) -> None:
    """Give a photo that is back in its place its names again: `names` is the path of each of
    its files (by id), and `there` tells which other files are on the disk.

    Whatever has one of those names now gives it up, because the file there is this photo's: a
    held photo as in `give_up`, anything else as `.culler-gone/<row id>/...`, and missing. If a
    photo with the same pairing key is still around, this one gets the key that pairing gives to
    two photos with the same stem.
    """
    library, folder, key = conn.execute(
        "SELECT library_id, folder, key FROM photos WHERE id = ?", (photo_id,)
    ).fetchone()
    folder = original(str(folder))
    mine = set(names.values())
    for rival in _rivals(conn, photo_id, names):
        batch = _batch_of(conn, rival)
        if batch is not None:
            give_up(conn, rival, *batch)
            continue
        place = conn.execute("SELECT folder FROM photos WHERE id = ?", (rival,)).fetchone()[0]
        files = [
            (int(r[0]), str(r[2]) != "xmp", str(r[1]) in there and str(r[1]) not in mine)
            for r in conn.execute(
                "SELECT id, rel_path, role FROM files WHERE photo_id = ? AND state = 'present'",
                (rival,),
            )
        ]
        if any(image and here for _, image, here in files):
            continue
        for file_id, _, here in files:
            if here:  # a sidecar without its photo
                conn.execute("UPDATE files SET photo_id = NULL WHERE id = ?", (file_id,))
            else:
                conn.execute("UPDATE files SET state = 'missing' WHERE id = ?", (file_id,))
        conn.execute(
            "UPDATE photos SET status = 'missing', folder = ? WHERE id = ?",
            (_under(f"{GONE_DIR}/{rival}", original(str(place))), rival),
        )
    conn.executemany(
        f"UPDATE files SET rel_path = '{GONE_DIR}/' || id || '/' || rel_path, state = 'missing' "
        "WHERE library_id = ? AND rel_path = ? AND id != ?",
        [(library, name, file_id) for file_id, name in names.items()],
    )
    conn.executemany(
        "UPDATE files SET rel_path = ? WHERE id = ?", [(name, i) for i, name in names.items()]
    )
    exact = _exact_key(conn, names)
    for free in (key, exact, f"{exact}\x00{photo_id}"):  # nobody else can have the last one
        if not conn.execute(
            "SELECT 1 FROM photos WHERE library_id = ? AND folder = ? AND key = ? AND id != ?",
            (library, folder, free, photo_id),
        ).fetchone():
            key = free
            break
    conn.execute("UPDATE photos SET folder = ?, key = ? WHERE id = ?", (folder, key, photo_id))
