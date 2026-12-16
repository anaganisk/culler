"""Catalog schema, one script per version. Never edit a released script: add a new one."""

from __future__ import annotations

MIGRATIONS: tuple[str, ...] = (
    # 1: libraries, scans, photos, files
    """
    CREATE TABLE libraries (
        id          INTEGER PRIMARY KEY,
        root        TEXT NOT NULL UNIQUE,      -- absolute, resolved once when added
        added_at    REAL NOT NULL
    );

    CREATE TABLE scans (
        id          INTEGER PRIMARY KEY,
        library_id  INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        started_at  REAL NOT NULL,
        finished_at REAL,
        seen        INTEGER NOT NULL DEFAULT 0,
        new         INTEGER NOT NULL DEFAULT 0,
        changed     INTEGER NOT NULL DEFAULT 0,
        missing     INTEGER NOT NULL DEFAULT 0
    );

    -- A photo is what the user decides on: a JPEG, a RAW, or a RAW+JPEG pair.
    CREATE TABLE photos (
        id          INTEGER PRIMARY KEY,
        library_id  INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        folder      TEXT NOT NULL,             -- relative to the library root, '/'-separated
        key         TEXT NOT NULL,             -- pairing key, unique per folder
        status      TEXT NOT NULL DEFAULT 'present' CHECK (status IN ('present', 'missing')),
        UNIQUE (library_id, folder, key)
    );

    CREATE TABLE files (
        id              INTEGER PRIMARY KEY,
        library_id      INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        photo_id        INTEGER REFERENCES photos(id) ON DELETE SET NULL,  -- NULL: orphan sidecar
        rel_path        TEXT NOT NULL,         -- exactly as on disk, '/'-separated
        role            TEXT NOT NULL CHECK (role IN ('jpeg', 'heic', 'image', 'raw', 'xmp')),
        size            INTEGER NOT NULL,
        mtime_ns        INTEGER NOT NULL,
        state           TEXT NOT NULL DEFAULT 'present' CHECK (state IN ('present', 'missing')),
        needs_analysis  INTEGER NOT NULL DEFAULT 1,
        UNIQUE (library_id, rel_path)
    );
    CREATE INDEX files_photo ON files(photo_id);
    CREATE INDEX photos_folder ON photos(library_id, folder);
    """,
)

LATEST = len(MIGRATIONS)
