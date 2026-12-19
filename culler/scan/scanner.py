"""Add a library and scan it into the catalog, incrementally.

Unchanged files (same size and modified time) cost one stat and no writes. Changed files are
re-queued for analysis. Files that vanished are marked missing, unless their folder couldn't
be read this time. Pairing is recomputed only for folders where files appeared or vanished.

Files in the Holding area are not at their paths on purpose: never missing. A new file at the
old place of a held photo, or one that would pair with it, is a photo of its own: the held
photo gives up its names first (`culler/catalog/names.py`). A held file that was moved back by
hand is still the held photo's, until Put them back.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict
from collections.abc import Container
from dataclasses import dataclass, field
from pathlib import Path

from culler.catalog import names
from culler.catalog.db import Catalog
from culler.catalog.flags import KEEP, NONE, joined, joined_rating
from culler.paths import LibraryUnreachable, check_reachable
from culler.safety.checks import back_by_hand
from culler.safety.returned import pair
from culler.scan.pairing import fold, group_folder, role_of
from culler.scan.walk import Found, WalkResult, walk


@dataclass
class ScanReport:
    library_id: int
    seen: int = 0
    new: int = 0
    changed: int = 0
    returned: int = 0  # were missing, are back
    unchanged: int = 0
    missing: int = 0
    closed_folders: int = 0  # folders Culler wasn't allowed to open, or to look into
    skipped_dirs: list[str] = field(default_factory=list)
    skipped_links: list[str] = field(default_factory=list)
    errors: list[tuple[str, str]] = field(default_factory=list)


def add_library(catalog: Catalog, root: Path) -> int:
    """Register a folder as a library (idempotent). Returns its id."""
    root = root.resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Not a folder: {root}")
    with catalog.write() as conn:
        row = conn.execute("SELECT id FROM libraries WHERE root = ?", (str(root),)).fetchone()
        if row:
            return int(row[0])
        cur = conn.execute(
            "INSERT INTO libraries (root, added_at) VALUES (?, ?)", (str(root), time.time())
        )
        assert cur.lastrowid is not None
        return cur.lastrowid


def _folder_of(rel_path: str) -> str:
    cut = rel_path.rfind("/")
    return rel_path[:cut] if cut >= 0 else ""


def _under(folder: str, parents: list[str]) -> bool:
    return any(p == "" or folder == p or folder.startswith(p + "/") for p in parents)


@dataclass
class _HeldPhoto:
    """A photo in the holding area, or in a batch that was cut short while moving."""

    id: int
    batch_id: int
    batch: str  # the batch's folder name
    folder: str
    key: str
    names: list[str] = field(default_factory=list)  # its files, as the catalog has them now
    files: list[tuple[str, int, int]] = field(default_factory=list)  # journal: path, size, time


def _held_photos(conn: sqlite3.Connection, library_id: int) -> dict[int, _HeldPhoto]:
    photos = {
        int(r[0]): _HeldPhoto(int(r[0]), int(r[1]), str(r[2]), str(r[3]), str(r[4]))
        for r in conn.execute(
            "SELECT p.id, t.id, t.folder, p.folder, p.key FROM batches t "
            "JOIN batch_files b ON b.batch_id = t.id JOIN photos p ON p.id = b.photo_id "
            "WHERE t.library_id = ? AND t.state = 'moving' AND b.moved = 0 "
            "UNION ALL "  # one that is held comes last and counts
            "SELECT p.id, t.id, t.folder, p.folder, p.key FROM photos p "
            "JOIN batches t ON t.id = p.held_batch_id WHERE p.library_id = ?",
            (library_id, library_id),
        )
    }
    if photos:
        for r in conn.execute(
            "SELECT b.photo_id, b.batch_id, b.rel_path, b.size, b.mtime_ns, f.rel_path "
            "FROM batches t JOIN batch_files b ON b.batch_id = t.id "
            "JOIN files f ON f.id = b.file_id "
            "WHERE t.library_id = ? AND t.state IN ('held', 'moving')",
            (library_id,),
        ):
            photo = photos.get(int(r[0]))
            if photo is not None and photo.batch_id == int(r[1]):
                photo.files.append((str(r[2]), int(r[3]), int(r[4])))
                photo.names.append(str(r[5]))
    return photos


def _back_by_hand(
    conn: sqlite3.Connection,
    root: Path,
    library_id: int,
    held: dict[int, _HeldPhoto],
    on_disk: dict[str, Found],
) -> set[str]:
    """The files on the disk that are a held photo's own, moved back to their old place. The
    disk may list one under another spelling of its name (upper and lower case, Unicode). A file
    that the catalog already has, as it is, for a photo that isn't held stays with that photo."""

    def is_known(f: Found) -> bool:
        row = conn.execute(
            "SELECT photo_id FROM files WHERE library_id = ? AND rel_path = ? "
            "AND state = 'present' AND size = ? AND mtime_ns = ?",
            (library_id, f.rel_path, f.size, f.mtime_ns),
        ).fetchone()
        return row is not None and row[0] not in held

    spelt: dict[str, list[str]] = defaultdict(list)
    for rel in on_disk:
        spelt[fold(rel)].append(rel)
    out: set[str] = set()
    for photo in held.values():
        for rel, size, mtime_ns in photo.files:
            same = [
                r
                for r in spelt.get(fold(rel), [])
                if (on_disk[r].size, on_disk[r].mtime_ns) == (size, mtime_ns)
            ]
            if same and back_by_hand(root, photo.batch, rel, size, mtime_ns):
                listed = rel if rel in same else same[0]
                if not is_known(on_disk[listed]):
                    out.add(listed)
    return out


def _respelt(
    new: list[Found], gone: list[str], existing: dict[str, tuple[int, int, str]]
) -> dict[str, str]:
    """Files that are gone under one spelling and new under another (upper and lower case,
    Unicode), with the same size and time: new name to old. They are the same files, so they
    keep their rows and their photo's mark."""
    if not new or not gone:
        return {}
    old = {(fold(rel), *existing[rel][:2]): rel for rel in gone}
    found = ((f.rel_path, old.pop((fold(f.rel_path), f.size, f.mtime_ns), None)) for f in new)
    return {rel: was for rel, was in found if was is not None}


def scan_library(catalog: Catalog, library_id: int) -> ScanReport:
    """Raises LibraryUnreachable, and writes nothing, if the library's folder isn't there."""
    row = catalog.conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,)).fetchone()
    if row is None:
        raise KeyError(f"No library {library_id}")
    started = time.time()
    root = Path(row["root"])
    walked = walk(root)
    # If the drive went away meanwhile, files that were listed but not looked at seem missing.
    check_reachable(root)
    # Photos that came back from the Holding area, if pairing them was cut short.
    if not pair(catalog, root, library_id, keep_rows=False):
        raise LibraryUnreachable(root)
    report = ScanReport(
        library_id,
        seen=len(walked.files),
        skipped_dirs=walked.skipped_dirs,
        skipped_links=walked.skipped_links,
        errors=walked.errors,
        closed_folders=_closed_folders(walked),
    )

    conn = catalog.conn
    held = _held_photos(conn, library_id)
    files = walked.files
    held_names: set[str] = set()  # in the holding area on purpose: not missing
    displaced: list[_HeldPhoto] = []  # a new file has the name of one of its files
    if held:
        on_disk = {f.rel_path: f for f in files}
        back = _back_by_hand(conn, root, library_id, held, on_disk)
        if back:
            files = [f for f in files if f.rel_path not in back]
            report.unchanged = len(back)
        held_names.update(
            str(r[0])
            for r in conn.execute(
                "SELECT f.rel_path FROM files f JOIN photos p ON p.id = f.photo_id "
                "WHERE f.library_id = ? AND p.held_batch_id IS NOT NULL",
                (library_id,),
            )
        )
        for photo in held.values():
            held_names.update(photo.names)
            if any(name in on_disk and name not in back for name in photo.names):
                displaced.append(photo)

    existing = {
        r["rel_path"]: (r["size"], r["mtime_ns"], r["state"])
        for r in conn.execute(
            "SELECT rel_path, size, mtime_ns, state FROM files WHERE library_id = ?", (library_id,)
        )
    }
    for photo in displaced:
        for name in photo.names:
            existing.pop(name, None)  # the new file there is looked up as a name never seen

    new: list[Found] = []
    changed: list[Found] = []
    returned: list[Found] = []
    dirty: set[str] = set()
    names_by_folder: dict[str, list[str]] = defaultdict(list)
    seen: set[str] = set()
    for f in files:
        rel = f.rel_path
        seen.add(rel)
        names_by_folder[f.folder].append(f.name)
        old = existing.get(rel)
        if old is None:
            new.append(f)
            dirty.add(f.folder)
        elif old[2] == "missing":
            returned.append(f)
            dirty.add(f.folder)
        elif (old[0], old[1]) != (f.size, f.mtime_ns):
            changed.append(f)
        else:
            report.unchanged += 1

    for rel in walked.unreadable_files:  # left as it was, so it still pairs as it did
        if rel in existing and existing[rel][2] == "present" and rel not in held_names:
            names_by_folder[_folder_of(rel)].append(rel.rpartition("/")[2])
    gone = [
        rel
        for rel, (_, _, state) in existing.items()
        if state == "present"
        and rel not in seen
        and rel not in held_names
        and rel not in walked.unreadable_files
        and not _under(_folder_of(rel), walked.unreadable_dirs)
    ]
    dirty.update(_folder_of(rel) for rel in gone)
    respelt = _respelt(new, gone, existing)
    if respelt:
        new = [f for f in new if f.rel_path not in respelt]
        old_names = set(respelt.values())
        gone = [rel for rel in gone if rel not in old_names]
        report.unchanged += len(respelt)
    # Were missing, and are back with another size or time.
    other = {f.rel_path for f in returned if existing[f.rel_path][:2] != (f.size, f.mtime_ns)}
    report.new, report.changed = len(new), len(changed)
    report.returned, report.missing = len(returned), len(gone)

    if not (new or changed or returned or gone or respelt):
        _record_scan(catalog, report, started)
        return report

    by_place = {(p.folder, p.key): p for p in held.values()}
    with catalog.write() as conn:
        # The piles and copies were made without these changes (U12).
        conn.execute("UPDATE libraries SET sorted = 0 WHERE id = ?", (library_id,))
        for photo in displaced:
            names.give_up(conn, photo.id, photo.batch_id, photo.batch)
        conn.executemany(
            "UPDATE files SET rel_path = ? WHERE library_id = ? AND rel_path = ?",
            [(rel, library_id, old_name) for rel, old_name in respelt.items()],
        )
        conn.executemany(
            "INSERT INTO files (library_id, rel_path, role, size, mtime_ns) VALUES (?, ?, ?, ?, ?)",
            [(library_id, f.rel_path, role_of(f.name), f.size, f.mtime_ns) for f in new],
        )
        conn.executemany(
            "UPDATE files SET size = ?, mtime_ns = ?, state = 'present', needs_analysis = 1, "
            "quick_hash = NULL, full_hash = NULL "
            "WHERE library_id = ? AND rel_path = ?",
            [(f.size, f.mtime_ns, library_id, f.rel_path) for f in changed + returned],
        )
        # Why it couldn't be read or opened was about the file as it was.
        conn.executemany(
            "DELETE FROM analysis WHERE error IS NOT NULL AND file_id = "
            "(SELECT id FROM files WHERE library_id = ? AND rel_path = ?)",
            [(library_id, f.rel_path) for f in changed + returned],
        )
        conn.executemany(
            "UPDATE files SET state = 'missing' WHERE library_id = ? AND rel_path = ?",
            [(library_id, rel) for rel in gone],
        )
        for folder in sorted(dirty):
            _pair_folder(conn, library_id, folder, names_by_folder.get(folder, []), by_place, other)
    _record_scan(catalog, report, started)
    return report


def _pair_folder(
    conn: sqlite3.Connection,
    library_id: int,
    folder: str,
    file_names: list[str],
    held: dict[tuple[str, str], _HeldPhoto],  # by folder and key
    other: Container[str],  # files that came back with another size or time
) -> None:
    grouped = group_folder(file_names)
    prefix = f"{folder}/" if folder else ""
    kept = {photo.id for photo in held.values()}
    links: list[tuple[int | None, int, str]] = []
    # The photo each picture file was in, its mark and stars: read before anything is linked.
    was = {
        str(r[0]): (int(r[1]), int(r[2]), int(r[3]))
        for r in conn.execute(
            "SELECT f.rel_path, p.id, p.flag, p.rating FROM files f "
            "JOIN photos p ON p.id = f.photo_id "
            "WHERE f.library_id = ? AND f.role != 'xmp' "
            "AND f.rel_path IN (SELECT value FROM json_each(?))",
            (library_id, json.dumps([prefix + name for name in file_names])),
        )
    }
    rows = {
        str(r[0]): int(r[1])
        for r in conn.execute(
            "SELECT key, id FROM photos WHERE library_id = ? AND folder = ?", (library_id, folder)
        )
    }
    for key, files in grouped.photos.items():
        pictures = [prefix + name for name in files if role_of(name) != "xmp"]
        if photo := held.get((folder, key)):  # these files aren't the held photo's
            names.give_up(conn, photo.id, photo.batch_id, photo.batch)
        elif key in rows and all(rel not in was or was[rel][0] != rows[key] for rel in pictures):
            names.retire(conn, rows[key])  # none of these files was in it
        marks = [was[rel][1] if rel in was else NONE for rel in pictures]
        mark = joined(
            m if m == KEEP or rel not in other else NONE
            for rel, m in zip(pictures, marks, strict=True)
        )
        # A file that came back changed lends no stars, as it lends no Set aside.
        rating = joined_rating(was[rel][2] for rel in pictures if rel in was and rel not in other)
        photo_id = conn.execute(
            "INSERT INTO photos (library_id, folder, key, flag, rating) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT (library_id, folder, key) "
            "DO UPDATE SET status = 'present', flag = excluded.flag, rating = excluded.rating "
            "RETURNING id",
            (library_id, folder, key, mark, rating),
        ).fetchone()[0]
        kept.add(photo_id)
        links += [(photo_id, library_id, prefix + name) for name in files]
    links += [(None, library_id, prefix + name) for name in grouped.orphans]
    conn.executemany("UPDATE files SET photo_id = ? WHERE library_id = ? AND rel_path = ?", links)
    # Photos in this folder with no present file left.
    stale = [
        (r[0],)
        for r in conn.execute(
            "SELECT id FROM photos WHERE library_id = ? AND folder = ? AND status = 'present' "
            "AND held_batch_id IS NULL",
            (library_id, folder),
        )
        if r[0] not in kept
    ]
    conn.executemany("UPDATE photos SET status = 'missing' WHERE id = ?", stale)


def _closed_folders(walked: WalkResult) -> int:
    """Folders that couldn't be listed, or whose files couldn't be looked at: each once."""
    dirs = set(walked.unreadable_dirs)
    return len(dirs | {_folder_of(rel) for rel in walked.unreadable_files if rel not in dirs})


def _record_scan(catalog: Catalog, report: ScanReport, started: float) -> None:
    with catalog.write() as conn:
        conn.execute(
            "INSERT INTO scans (library_id, started_at, finished_at, seen, new, changed, missing, "
            "closed_folders) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                report.library_id,
                started,
                time.time(),
                report.seen,
                report.new,
                report.changed,
                report.missing,
                report.closed_folders,
            ),
        )
