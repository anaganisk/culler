"""SQLite catalog: WAL mode, one connection per thread, one writer at a time."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from culler import instance
from culler.catalog.migrations import LATEST, MIGRATIONS


class CatalogTooNewError(RuntimeError):
    """The catalog was written by a newer Culler. We don't touch it."""


class Catalog:
    def __init__(self, path: Path) -> None:
        self.path = path
        # One Culler per data folder; released in close().
        self._lock: instance.Handle | None = instance.acquire(path.parent)
        self._closed = False
        self._local = threading.local()
        self._write_lock = threading.Lock()
        self._all: list[tuple[threading.Thread, sqlite3.Connection]] = []
        self._all_lock = threading.Lock()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._migrate()
        except BaseException:
            self.close()
            raise

    def _open(self) -> sqlite3.Connection:
        self._close_ended()
        conn = sqlite3.connect(
            self.path, timeout=30.0, isolation_level=None, check_same_thread=False
        )
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA busy_timeout = 30000")
        with self._all_lock:
            self._all.append((threading.current_thread(), conn))
        return conn

    def _close_ended(self) -> None:
        """Close the connections of threads that have ended. Jobs and web requests run on
        threads that come and go, and open files are limited (256 by default on macOS)."""
        with self._all_lock:
            alive = []
            for thread, conn in self._all:
                if thread.is_alive():
                    alive.append((thread, conn))
                else:
                    conn.close()
            self._all = alive

    @property
    def conn(self) -> sqlite3.Connection:
        """This thread's connection. Use it for reads; writes go through `write()`."""
        if self._closed:
            raise RuntimeError("This catalog is closed.")
        conn: sqlite3.Connection | None = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open()
            self._local.conn = conn
        return conn

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """One writer at a time across threads; commits on success, rolls back on error."""
        conn = self.conn
        with self._write_lock:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    @property
    def version(self) -> int:
        row = self.conn.execute("PRAGMA user_version").fetchone()
        return int(row[0])

    def _migrate(self) -> None:
        current = self.version
        if current > LATEST:
            raise CatalogTooNewError(
                f"This catalog was made by a newer version of Culler (schema {current}, "
                f"this version knows {LATEST}). Update Culler to open it."
            )
        for number in range(current + 1, LATEST + 1):
            with self.write() as conn:
                for statement in _split(MIGRATIONS[number - 1]):
                    conn.execute(statement)
                conn.execute(f"PRAGMA user_version = {number}")

    def close(self) -> None:
        """Close every connection and give back the data-folder lock. Using the catalog
        afterwards raises RuntimeError; a second close does nothing."""
        self._closed = True
        with self._all_lock:
            for _, conn in self._all:
                conn.close()
            self._all.clear()
        self._local = threading.local()
        lock, self._lock = self._lock, None
        if lock is not None:
            instance.release(lock)


def _split(script: str) -> list[str]:
    """Split a migration into statements (executescript would commit our transaction)."""
    out: list[str] = []
    buf = ""
    for line in script.splitlines(keepends=True):
        buf += line
        if sqlite3.complete_statement(buf):
            if buf.strip():
                out.append(buf)
            buf = ""
    if buf.strip():
        out.append(buf)
    return out
