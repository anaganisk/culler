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

import sqlite3
import time
from collections import defaultdict
from collections.abc import Container, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from culler.catalog import names
from culler.catalog.db import Catalog
from culler.paths import check_reachable
from culler.safety.checks import HOLDING_DIR, back_by_hand
from culler.scan.pairing import fold, group_folder, role_of
from culler.scan.walk import Found, walk


@dataclass
class ScanReport:
    library_id: int
    seen: int = 0
    new: int = 0
    changed: int = 0
    returned: int = 0  # were missing, are back
    unchanged: int = 0
    missing: int = 0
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


def _back_by_hand(root: Path, held: Iterable[_HeldPhoto], on_disk: dict[str, Found]) -> set[str]:
    """The files on the disk that are a held photo's own, moved back to their old place. The
    disk may list one under another spelling of its name (upper and lower case, Unicode)."""
    spelt: dict[str, list[str]] = defaultdict(list)
    for rel in on_disk:
        spelt[fold(rel)].append(rel)
    out: set[str] = set()
    for photo in held:
        for rel, size, mtime_ns in photo.files:
            same = [
                r
                for r in spelt.get(fold(rel), [])
                if (on_disk[r].size, on_disk[r].mtime_ns) == (size, mtime_ns)
            ]
            if same and back_by_hand(root, photo.batch, rel, size, mtime_ns):
                out.add(rel if rel in same else same[0])
    return out


def _strays(conn: sqlite3.Connection, library_id: int, held: Container[int]) -> list[int]:
    """Photos that gave up their names and then left the holding area without Put them back:
    recovery returned their files after a move was cut short."""
    rows = conn.execute(
        "SELECT id FROM photos WHERE library_id = ? AND folder >= ? AND folder < ? "
        "AND status = 'present' AND held_batch_id IS NULL",
        (library_id, f"{HOLDING_DIR}/", f"{HOLDING_DIR}0"),  # '0' comes right after '/'
    )
    return [int(r[0]) for r in rows if r[0] not in held]


def _return_names(
    conn: sqlite3.Connection, library_id: int, photo_id: int, on_disk: dict[str, Found]
) -> None:
    """Give a stray photo its names back, for the files that are in their place. What's left
    under a name given up goes missing in this scan."""
    back: dict[int, str] = {}
    for r in conn.execute(
        "SELECT id, rel_path, size, mtime_ns FROM files WHERE photo_id = ? AND state = 'present'",
        (photo_id,),
    ).fetchall():
        rel = names.original(str(r[1]))
        found = on_disk.get(rel)
        if found is not None and (
            (found.size, found.mtime_ns) == (r[2], r[3])
            or not conn.execute(
                "SELECT 1 FROM files WHERE library_id = ? AND rel_path = ?", (library_id, rel)
            ).fetchone()
        ):
            back[int(r[0])] = rel
    if back:
        names.take_back(conn, photo_id, back, on_disk)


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
    report = ScanReport(
        library_id,
        seen=len(walked.files),
        skipped_dirs=walked.skipped_dirs,
        skipped_links=walked.skipped_links,
        errors=walked.errors,
    )

    conn = catalog.conn
    held = _held_photos(conn, library_id)
    strays = _strays(conn, library_id, held)
    files = walked.files
    held_names: set[str] = set()  # in the holding area on purpose: not missing
    displaced: list[_HeldPhoto] = []  # a new file has the name of one of its files
    if held or strays:
        on_disk = {f.rel_path: f for f in files}
        if strays:
            with catalog.write() as w:
                for photo_id in strays:
                    _return_names(w, library_id, photo_id, on_disk)
            held = _held_photos(conn, library_id)  # one may have given up its names for that
        back = _back_by_hand(root, held.values(), on_disk)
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
    report.new, report.changed = len(new), len(changed)
    report.returned, report.missing = len(returned), len(gone)

    if not (new or changed or returned or gone):
        _record_scan(catalog, report, started)
        return report

    by_place = {(p.folder, p.key): p for p in held.values()}
    with catalog.write() as conn:
        for photo in displaced:
            names.give_up(conn, photo.id, photo.batch_id, photo.batch)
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
        conn.executemany(
            "UPDATE files SET state = 'missing' WHERE library_id = ? AND rel_path = ?",
            [(library_id, rel) for rel in gone],
        )
        for folder in sorted(dirty):
            _pair_folder(conn, library_id, folder, names_by_folder.get(folder, []), by_place)
    _record_scan(catalog, report, started)
    return report


def _pair_folder(
    conn: sqlite3.Connection,
    library_id: int,
    folder: str,
    file_names: list[str],
    held: dict[tuple[str, str], _HeldPhoto],  # by folder and key
) -> None:
    grouped = group_folder(file_names)
    prefix = f"{folder}/" if folder else ""
    keep_keys: list[str] = []
    links: list[tuple[int | None, int, str]] = []
    for key, files in grouped.photos.items():
        if photo := held.get((folder, key)):  # these files aren't the held photo's
            names.give_up(conn, photo.id, photo.batch_id, photo.batch)
        photo_id = conn.execute(
            "INSERT INTO photos (library_id, folder, key) VALUES (?, ?, ?) "
            "ON CONFLICT (library_id, folder, key) DO UPDATE SET status = 'present' RETURNING id",
            (library_id, folder, key),
        ).fetchone()[0]
        keep_keys.append(key)
        links += [(photo_id, library_id, prefix + name) for name in files]
    links += [(None, library_id, prefix + name) for name in grouped.orphans]
    conn.executemany("UPDATE files SET photo_id = ? WHERE library_id = ? AND rel_path = ?", links)
    # Photos in this folder with no present file left.
    present = set(keep_keys)
    stale = [
        (r[0],)
        for r in conn.execute(
            "SELECT id, key FROM photos WHERE library_id = ? AND folder = ? AND status = 'present' "
            "AND held_batch_id IS NULL",
            (library_id, folder),
        )
        if r[1] not in present and (folder, r[1]) not in held
    ]
    conn.executemany("UPDATE photos SET status = 'missing' WHERE id = ?", stale)


def _record_scan(catalog: Catalog, report: ScanReport, started: float) -> None:
    with catalog.write() as conn:
        conn.execute(
            "INSERT INTO scans (library_id, started_at, finished_at, seen, new, changed, missing) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                report.library_id,
                started,
                time.time(),
                report.seen,
                report.new,
                report.changed,
                report.missing,
            ),
        )
