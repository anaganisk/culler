"""Analyse a library: hash every photo file, measure one file per photo, make thumbnails.

- Work is streamed from the catalog in pages and at most `4 x workers` tasks are in flight,
  so memory stays flat however big the library is.
- Results are committed in batches; a stopped or crashed run resumes where it left off.
- A picture that can't be opened gets an error recorded and the run carries on.
- A file that the disk won't give gets one too, but stays queued: the next run tries again. The
  same if its thumbnail can't be saved. If the library itself is gone (an unplugged drive), the
  run ends there.
- Afterwards, files whose quick hashes collide get a full hash (copy candidates only).
"""

from __future__ import annotations

import multiprocessing
import os
import signal
import sqlite3
import sys
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import (
    FIRST_COMPLETED,
    Executor,
    Future,
    ProcessPoolExecutor,
    ThreadPoolExecutor,
    wait,
)
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from culler.analyze.cache import cache_dir
from culler.analyze.decode import can_open_heic
from culler.analyze.hashing import HashStopped, full_hash
from culler.analyze.worker import Result, Task, run
from culler.catalog.db import Catalog
from culler.paths import LibraryUnreachable, check_reachable, reachable

PAGE = 500
BATCH = 200

# Which file of a photo is measured: JPEG first, then HEIC, other images, RAW.
_RANK = "CASE {c}.role WHEN 'jpeg' THEN 0 WHEN 'heic' THEN 1 WHEN 'image' THEN 2 ELSE 3 END"
# SQL condition, true when file `f` is its photo's measured file: the best-ranked present
# image file, ties to the lowest file id. Use it with the files table aliased `f`.
IS_SOURCE_SQL = f"""NOT EXISTS (
    SELECT 1 FROM files g
    WHERE g.photo_id = f.photo_id AND g.state = 'present' AND g.role != 'xmp' AND g.id != f.id
      AND ({_RANK.format(c="g")} < {_RANK.format(c="f")}
           OR ({_RANK.format(c="g")} = {_RANK.format(c="f")} AND g.id < f.id)))"""
_SOURCE_FILE = f"""
    SELECT f.id, f.rel_path, f.role FROM files f
    WHERE f.photo_id = ? AND f.state = 'present' AND f.role != 'xmp' AND {IS_SOURCE_SQL}"""
# Files of a photo in the holding area aren't at their paths: they wait until put back. Those of
# a photo whose move was cut short may not be either: they wait until that is settled.
_NOT_HELD = """NOT EXISTS (
    SELECT 1 FROM photos hp WHERE hp.id = f.photo_id AND hp.held_batch_id IS NOT NULL)
    AND (f.photo_id IS NULL OR f.photo_id NOT IN (
        SELECT b.photo_id FROM batches t JOIN batch_files b ON b.batch_id = t.id
        WHERE t.state = 'moving' AND b.moved = 0))"""
_TODO = f"""
    FROM files f
    WHERE f.library_id = ? AND f.state = 'present' AND f.role != 'xmp' AND {_NOT_HELD}
      AND (f.needs_analysis = 1
           OR ({IS_SOURCE_SQL} AND NOT EXISTS (SELECT 1 FROM analysis a WHERE a.file_id = f.id)))
"""


def waiting(conn: sqlite3.Connection, library_id: int) -> int:
    """How many files the next run would look at. Not a HEIC that was read before and couldn't
    be opened because the extra is missing: it stays queued, but no run gets any further with
    it. (A changed file has no quick hash, so it counts again.)"""
    stuck = "" if can_open_heic() else "AND NOT (f.role = 'heic' AND f.quick_hash IS NOT NULL)"
    return int(conn.execute(f"SELECT count(*) {_TODO} {stuck}", (library_id,)).fetchone()[0])


def source_file(catalog: Catalog, photo_id: int) -> tuple[int, Path, str] | None:
    """The photo's measured file as (file id, absolute path, role), or None if it has none."""
    row = catalog.conn.execute(_SOURCE_FILE, (photo_id,)).fetchone()
    if row is None:
        return None
    root = catalog.conn.execute(
        "SELECT l.root FROM libraries l JOIN files f ON f.library_id = l.id WHERE f.id = ?",
        (row["id"],),
    ).fetchone()
    return row["id"], Path(root["root"]).joinpath(*row["rel_path"].split("/")), row["role"]


@dataclass
class AnalyzeReport:
    total: int = 0
    hashed: int = 0
    analysed: int = 0
    errors: int = 0
    decoder_missing: int = 0
    full_hashed: int = 0
    stopped: bool = False


Progress = Callable[[int, int], None]


def default_workers() -> int:
    return max(1, (os.cpu_count() or 2) - 1)


def _tasks(catalog: Catalog, library_id: int, root: Path, cache: Path) -> Iterator[Task]:
    last = 0
    while True:
        rows = catalog.conn.execute(
            f"SELECT f.id, f.rel_path, f.role, {IS_SOURCE_SQL} AS is_source {_TODO} "
            "AND f.id > ? ORDER BY f.id LIMIT ?",
            (library_id, last, PAGE),
        ).fetchall()
        if not rows:
            return
        for r in rows:
            path = root.joinpath(*r["rel_path"].split("/"))
            yield Task(r["id"], str(path), r["role"], bool(r["is_source"]), str(cache))
        last = rows[-1]["id"]


def _save(catalog: Catalog, results: list[Result], report: AnalyzeReport) -> None:
    with catalog.write() as conn:
        for res in results:
            report.hashed += res.quick_hash is not None
            if res.decoder_missing or not (res.analysed or res.error):
                # The file could be read: an error from when it couldn't is out of date.
                conn.execute(
                    "DELETE FROM analysis WHERE file_id = ? AND error IS NOT NULL", (res.file_id,)
                )
            if res.decoder_missing:
                report.decoder_missing += 1
                conn.execute(
                    "UPDATE files SET quick_hash = ? WHERE id = ?", (res.quick_hash, res.file_id)
                )
                continue  # stays queued: picked up once the extra is installed
            conn.execute(
                "UPDATE files SET quick_hash = ?, needs_analysis = ? WHERE id = ?",
                (res.quick_hash, res.unread, res.file_id),  # unread: stays queued too
            )
            if res.error:
                report.errors += 1
            if res.analysed or res.error:
                report.analysed += res.analysed and not res.error
                conn.execute(
                    "INSERT OR REPLACE INTO analysis (file_id, width, height, taken_at, tz_offset, "
                    "camera, phash, sharpness, sharp_tiles, highlights, shadows, noise, thumb, "
                    "error, analyzed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, "
                    "unixepoch('subsec'))",
                    (
                        res.file_id,
                        res.width,
                        res.height,
                        res.taken_at,
                        res.tz_offset,
                        res.camera,
                        None if res.phash is None else _signed64(res.phash),
                        res.sharpness,
                        res.sharp_tiles,
                        res.highlights,
                        res.shadows,
                        res.noise,
                        res.thumb,
                        res.error,
                    ),
                )


def _signed64(value: int) -> int:
    return value - (1 << 64) if value >= 1 << 63 else value


def unsigned64(value: int) -> int:
    return value + (1 << 64) if value < 0 else value


# Ctrl+C in a terminal, and closing it (SIGHUP), reach the worker processes too. That would kill
# them and fail the run, but whoever called us decides what it means (`stop`), so the workers
# never see it.


def _ignore_the_terminal() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    if sys.platform != "win32":
        signal.signal(signal.SIGHUP, signal.SIG_IGN)


@contextmanager
def _terminal_signals_blocked() -> Iterator[None]:
    """A process started in here begins with those signals blocked, which covers the moments
    before `_ignore_the_terminal` runs in it, and Python's own helper process, where nothing of
    ours runs. Only this thread is affected. Windows has no such thing."""
    if sys.platform == "win32":
        yield
        return
    before = signal.pthread_sigmask(signal.SIG_BLOCK, ())  # only reads it
    try:  # blocking can itself end in KeyboardInterrupt, once the block is in place
        signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGINT, signal.SIGHUP})
        yield
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def _executor(workers: int) -> Executor:
    if workers == 0:
        return ThreadPoolExecutor(max_workers=1)  # in-process, for tests and tiny jobs
    # spawn everywhere: no inherited SQLite handles, same behaviour on all three OSes
    return ProcessPoolExecutor(
        max_workers=workers,
        mp_context=multiprocessing.get_context("spawn"),
        initializer=_ignore_the_terminal,
    )


def analyze_library(
    catalog: Catalog,
    library_id: int,
    *,
    workers: int | None = None,
    stop: threading.Event | None = None,
    progress: Progress | None = None,
) -> AnalyzeReport:
    """Raises LibraryUnreachable if the library's folder isn't there, or goes away meanwhile.
    What was read before that is saved, and the rest stays queued."""
    row = catalog.conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,)).fetchone()
    if row is None:
        raise KeyError(f"No library {library_id}")
    root = Path(row["root"])
    check_reachable(root)
    cache = cache_dir()
    workers = default_workers() if workers is None else workers
    report = AnalyzeReport()
    report.total = catalog.conn.execute(f"SELECT count(*) {_TODO}", (library_id,)).fetchone()[0]
    done = 0
    pending: list[Result] = []
    in_flight: set[Future[Result]] = set()
    limit = max(1, workers) * 4
    lost = False  # the library's folder is gone

    with _terminal_signals_blocked():  # this starts Python's helper process
        executor = _executor(workers)
    with executor as pool:
        tasks = _tasks(catalog, library_id, root, cache)
        exhausted = False
        while True:
            while (
                not (exhausted or lost) and len(in_flight) < limit and not (stop and stop.is_set())
            ):
                task = next(tasks, None)
                if task is None:
                    exhausted = True
                else:
                    with _terminal_signals_blocked():  # submitting is what starts the workers
                        in_flight.add(pool.submit(run, task))
            if not in_flight:
                break
            finished, in_flight = wait(in_flight, return_when=FIRST_COMPLETED)
            for fut in finished:
                pending.append(fut.result())
                # A file that can't be read may be the first sign of an unplugged drive.
                lost = lost or (pending[-1].unread and not reachable(root))
            if lost:  # nothing is wrong with these files
                pending = [res for res in pending if not res.unread]
            done += len(finished)
            if len(pending) >= BATCH:
                _save(catalog, pending, report)
                pending = []
            if progress:
                progress(done, report.total)
        if any(res.unread for res in pending) and not reachable(root):  # gone since they failed
            lost, pending = True, [res for res in pending if not res.unread]
        if pending:
            _save(catalog, pending, report)
    if lost:
        raise LibraryUnreachable(root)
    if not (stop and stop.is_set()):
        report.full_hashed = confirm_copies(catalog, library_id, stop=stop)
    report.stopped = bool(stop and stop.is_set())
    return report


def confirm_copies(
    catalog: Catalog, library_id: int, *, stop: threading.Event | None = None
) -> int:
    """Full-hash every file whose quick hash matches another's. Returns how many were hashed.

    Candidates are read and saved in pages, so thousands of copies never sit in memory at once.
    Once `stop` is set, the files already hashed are saved and the rest wait for the next run.
    The same when the library's folder goes away, which raises LibraryUnreachable.
    """
    root = Path(
        catalog.conn.execute("SELECT root FROM libraries WHERE id = ?", (library_id,)).fetchone()[0]
    )

    def one(r: tuple[int, str]) -> tuple[bytes | None, int]:
        if stop and stop.is_set():
            return None, r[0]
        try:
            return full_hash(root.joinpath(*r[1].split("/")), stop), r[0]
        except (OSError, HashStopped):
            return None, r[0]

    hashed = 0
    last = 0
    with ThreadPoolExecutor(max_workers=4) as pool:  # hashing releases the GIL; I/O bound
        while True:
            rows = catalog.conn.execute(
                f"""
                SELECT f.id, f.rel_path FROM files f
                WHERE f.library_id = ? AND f.state = 'present' AND f.full_hash IS NULL
                  AND f.id > ? AND {_NOT_HELD}
                  AND f.quick_hash IN (
                      SELECT quick_hash FROM files
                      WHERE library_id = ? AND state = 'present' AND quick_hash IS NOT NULL
                      GROUP BY quick_hash HAVING count(*) > 1)
                ORDER BY f.id LIMIT ?
                """,
                (library_id, last, library_id, PAGE),
            ).fetchall()
            if not rows:
                return hashed
            hashes = list(pool.map(one, [(r[0], r[1]) for r in rows]))
            with catalog.write() as conn:
                conn.executemany("UPDATE files SET full_hash = ? WHERE id = ?", hashes)
            hashed += sum(h is not None for h, _ in hashes)
            last = rows[-1][0]
            if stop and stop.is_set():
                return hashed
            if any(h is None for h, _ in hashes):  # only this once for a whole page
                check_reachable(root)
