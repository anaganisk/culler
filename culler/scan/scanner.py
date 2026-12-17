"""Add a library and scan it into the catalog, incrementally.

Unchanged files (same size and modified time) cost one stat and no writes. Changed files are
re-queued for analysis. Files that vanished are marked missing, unless their folder couldn't
be read this time. Pairing is recomputed only for folders where files appeared or vanished.
"""

from __future__ import annotations

import sqlite3
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from culler.catalog.db import Catalog
from culler.paths import check_reachable
from culler.scan.pairing import group_folder, role_of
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

    existing = {
        r["rel_path"]: (r["size"], r["mtime_ns"], r["state"])
        for r in catalog.conn.execute(
            "SELECT rel_path, size, mtime_ns, state FROM files WHERE library_id = ?", (library_id,)
        )
    }

    new: list[Found] = []
    changed: list[Found] = []
    returned: list[Found] = []
    dirty: set[str] = set()
    names_by_folder: dict[str, list[str]] = defaultdict(list)
    seen: set[str] = set()
    for f in walked.files:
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

    held = {
        r["rel_path"]
        for r in catalog.conn.execute(
            "SELECT f.rel_path FROM files f JOIN photos p ON p.id = f.photo_id "
            "WHERE f.library_id = ? AND p.held_batch_id IS NOT NULL",
            (library_id,),
        )
    }  # in the holding area on purpose: not missing
    gone = [
        rel
        for rel, (_, _, state) in existing.items()
        if state == "present"
        and rel not in seen
        and rel not in held
        and not _under(_folder_of(rel), walked.unreadable_dirs)
    ]
    dirty.update(_folder_of(rel) for rel in gone)
    report.new, report.changed = len(new), len(changed)
    report.returned, report.missing = len(returned), len(gone)

    if not (new or changed or returned or gone):
        _record_scan(catalog, report, started)
        return report

    with catalog.write() as conn:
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
            _pair_folder(conn, library_id, folder, names_by_folder.get(folder, []))
    _record_scan(catalog, report, started)
    return report


def _pair_folder(conn: sqlite3.Connection, library_id: int, folder: str, names: list[str]) -> None:
    grouped = group_folder(names)
    prefix = f"{folder}/" if folder else ""
    keep_keys: list[str] = []
    links: list[tuple[int | None, int, str]] = []
    for key, files in grouped.photos.items():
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
        if r[1] not in present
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
