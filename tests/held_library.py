"""A tiny library for the tests about the Holding area and scans: made-up files, with a picture
and a capture time for each in the catalog, so what a screen shows can be compared."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest

from culler.analyze.metrics import ANALYZER_VERSION
from culler.catalog import browse
from culler.catalog.db import Catalog
from culler.catalog.marks import SET_ASIDE, set_flag
from culler.safety.checks import HOLDING_DIR
from culler.safety.move import confirm_and_move
from culler.safety.plan import make_plan
from culler.scan.scanner import ScanReport, add_library, scan_library
from tests.fixtures import assert_in_temp

Disk = dict[str, tuple[bytes, int]]


class HeldLibrary:
    def __init__(self, catalog: Catalog, root: Path) -> None:
        assert_in_temp(root)
        root.mkdir()
        self.root = root.resolve()
        self.cat = catalog
        self.lib = add_library(catalog, self.root)
        self._made = 0

    def path(self, rel: str) -> Path:
        return self.root.joinpath(*rel.split("/"))

    def held_path(self, batch: int, rel: str) -> Path:
        folder = self.cat.conn.execute("SELECT folder FROM batches WHERE id = ?", (batch,))
        return self.path(f"{HOLDING_DIR}/{folder.fetchone()[0]}/{rel}")

    def write(self, *rels: str) -> None:
        """New files. No two ever have the same content, size or modified time."""
        for rel in rels:
            self._made += 1
            path = self.path(rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"{rel} {self._made} ".encode() + b"x" * self._made)
            at = 1_700_000_000_000_000_000 + self._made * 1_000_000_000
            os.utime(path, ns=(at, at))

    def scan(self) -> ScanReport:
        """Scan, then give every file that has no picture yet one of its own."""
        report = scan_library(self.cat, self.lib)
        with self.cat.write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO analysis (file_id, taken_at, thumb, version, analyzed_at) "
                "SELECT id, '2024-06-01 10:00:' || id, 'thumbs/' || id || '-' || size, ?, 1 "
                "FROM files WHERE needs_analysis = 1 AND role != 'xmp'",
                (ANALYZER_VERSION,),
            )
            conn.execute("UPDATE files SET needs_analysis = 0")
        return report

    def photo(self, rel: str) -> int:
        """The photo of the catalog's file with this name."""
        row = self.cat.conn.execute(
            "SELECT photo_id FROM files WHERE library_id = ? AND rel_path = ?", (self.lib, rel)
        ).fetchone()
        assert row is not None and row[0] is not None, rel
        return int(row[0])

    def hold(self, *photos: int) -> int:
        """Set photos aside and move them. Returns the batch."""
        set_flag(self.cat, photos, SET_ASIDE)
        plan = make_plan(self.cat, self.lib, photos)
        assert plan.blocked == []
        done = confirm_and_move(self.cat, plan.id, len(photos))
        assert sorted(done.moved) == sorted(photos) and done.batch_id is not None
        return done.batch_id

    def shown(self, photo: int) -> browse.PhotoDetail:
        """All that a screen shows of a photo: name, folder, mark, time, picture, files."""
        return browse.photo(self.cat.conn, photo)

    def current(self) -> dict[str, int]:
        """The files of the photos on screen outside the Holding area, with their photo."""
        page = browse.photos_page(self.cat.conn, self.lib, limit=100)
        files = browse.photo_files(self.cat.conn, [p.id for p in page.photos])
        assert len(files) == len(page.photos)  # no photo without files
        return {f.rel_path: photo for photo, mine in files.items() for f in mine}

    def in_batch(self, batch: int) -> list[int]:
        page = browse.batch_photos_page(self.cat.conn, batch, limit=100)
        return sorted(p.id for p in page.photos)

    def disk(self) -> Disk:
        """Every file, the Holding area included: its content and modified time."""
        return {
            p.relative_to(self.root).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns)
            for p in sorted(self.root.rglob("*"))
            if p.is_file()
        }

    def rows(self) -> dict[str, list[tuple[object, ...]]]:
        return {
            table: sorted(tuple(r) for r in self.cat.conn.execute(f"SELECT * FROM {table}"))
            for table in ("photos", "files", "batch_files")
        } | {"batches": [tuple(r) for r in self.cat.conn.execute("SELECT id, state FROM batches")]}

    def names(self, photo: int) -> tuple[str, str, list[str]]:
        """The photo's folder and key, and its files' names, as the catalog has them."""
        row = self.cat.conn.execute("SELECT folder, key FROM photos WHERE id = ?", (photo,))
        files = self.cat.conn.execute(
            "SELECT rel_path FROM files WHERE photo_id = ? ORDER BY rel_path", (photo,)
        )
        folder, key = row.fetchone()
        return str(folder), str(key), [str(r[0]) for r in files]

    def mark(self, rel: str, flag: int) -> None:
        set_flag(self.cat, [self.photo(rel)], flag)

    def marks(self) -> dict[str, int]:
        """The mark of every picture file on screen outside the Holding area."""
        return {
            rel: self.shown(photo).photo.flag
            for rel, photo in self.current().items()
            if not rel.endswith(".xmp")
        }

    def blocked(self, *rels: str) -> dict[str, str]:
        """Why a plan won't move the photos of these files, by file."""
        plan = make_plan(self.cat, self.lib, [self.photo(rel) for rel in rels])
        reasons = {b.photo_id: b.reason for b in plan.blocked}
        return {rel: reasons[self.photo(rel)] for rel in rels if self.photo(rel) in reasons}

    def set_aside_files(self) -> set[str]:
        """What a plan of every set-aside photo would move."""
        return {f.rel_path for p in make_plan(self.cat, self.lib).photos for f in p.files}

    def take_away(self, tmp_path: Path, *rels: str) -> None:
        """Move files out of the library."""
        away = tmp_path / "away"
        assert_in_temp(away)
        away.mkdir(exist_ok=True)
        for rel in rels:
            self._made += 1
            self.path(rel).rename(away / f"{self._made} {self.path(rel).name}")

    def back_by_hand(self, batch: int, *rels: str) -> None:
        """What a user does in the file manager: drag files out of the Holding area."""
        for rel in rels:
            assert not self.path(rel).exists()
            self.held_path(batch, rel).rename(self.path(rel))


def nothing_new(report: ScanReport) -> bool:
    return (report.new, report.changed, report.returned, report.missing) == (0, 0, 0, 0)


@pytest.fixture
def small(catalog: Catalog, tmp_path: Path) -> Iterator[HeldLibrary]:
    yield HeldLibrary(catalog, tmp_path / "Photos")
