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
    # 2: analysis results and content hashes
    """
    ALTER TABLE files ADD COLUMN quick_hash BLOB;  -- blake2b(size, first and last 64 KiB)
    ALTER TABLE files ADD COLUMN full_hash BLOB;   -- whole-file blake2b; copy candidates only
    CREATE INDEX files_quick_hash ON files(quick_hash);

    CREATE TABLE analysis (
        file_id      INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
        width        INTEGER,          -- as displayed (orientation applied)
        height       INTEGER,
        taken_at     TEXT,             -- EXIF DateTimeOriginal 'YYYY-MM-DD HH:MM:SS.fff'
        tz_offset    TEXT,             -- EXIF OffsetTimeOriginal, e.g. '+02:00'
        camera       TEXT,             -- 'Make Model'
        phash        INTEGER,          -- 64-bit perceptual hash, stored signed
        sharpness    REAL,             -- mean of the sharpest tiles (higher = sharper)
        sharp_tiles  BLOB,             -- 6x4 tile scores, float32, row-major
        highlights   REAL,             -- share of pixels at or near white
        shadows      REAL,             -- share of pixels at or near black
        noise        REAL,             -- estimated noise sigma, 0-255 scale
        thumb        TEXT,             -- thumbnail path relative to the cache folder
        error        TEXT,             -- why it couldn't be read; NULL if fine
        analyzed_at  REAL NOT NULL
    );
    """,
    # 3: copy sets and stacks (grouping results; rebuilt on every grouping run)
    """
    CREATE TABLE copy_sets (
        id              INTEGER PRIMARY KEY,
        library_id      INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        keeper_photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE
    );
    CREATE TABLE copy_members (
        copy_set_id INTEGER NOT NULL REFERENCES copy_sets(id) ON DELETE CASCADE,
        photo_id    INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE,
        PRIMARY KEY (copy_set_id, photo_id)
    );
    CREATE TABLE stacks (
        id            INTEGER PRIMARY KEY,
        library_id    INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        kind          TEXT NOT NULL CHECK (kind IN ('burst', 'lookalikes')),
        pick_photo_id INTEGER NOT NULL REFERENCES photos(id) ON DELETE CASCADE
    );
    CREATE TABLE stack_members (
        stack_id INTEGER NOT NULL REFERENCES stacks(id) ON DELETE CASCADE,
        photo_id INTEGER NOT NULL UNIQUE REFERENCES photos(id) ON DELETE CASCADE,
        score    REAL NOT NULL,
        PRIMARY KEY (stack_id, photo_id)
    );
    """,
    # 4: photo flags, the holding area (batches) and removal plans
    """
    ALTER TABLE photos ADD COLUMN flag INTEGER NOT NULL DEFAULT 0 CHECK (flag IN (-1, 0, 1));
    CREATE TABLE batches (
        id          INTEGER PRIMARY KEY,
        library_id  INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        folder      TEXT NOT NULL UNIQUE,    -- batch folder name under .culler-holding
        created_at  REAL NOT NULL,
        finished_at REAL,
        state       TEXT NOT NULL CHECK (state IN ('moving', 'held', 'restored', 'emptied'))
    );
    CREATE TABLE batch_files (
        batch_id  INTEGER NOT NULL REFERENCES batches(id) ON DELETE CASCADE,
        photo_id  INTEGER NOT NULL REFERENCES photos(id),
        file_id   INTEGER NOT NULL REFERENCES files(id),
        rel_path  TEXT NOT NULL,             -- original path, '/'-separated
        size      INTEGER NOT NULL,
        mtime_ns  INTEGER NOT NULL,
        moved     INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY (batch_id, file_id)
    );
    ALTER TABLE photos ADD COLUMN held_batch_id INTEGER REFERENCES batches(id);
    CREATE TABLE removal_plans (
        id          TEXT PRIMARY KEY,
        library_id  INTEGER NOT NULL REFERENCES libraries(id) ON DELETE CASCADE,
        created_at  REAL NOT NULL,
        photo_count INTEGER NOT NULL,
        used_at     REAL
    );
    CREATE TABLE removal_plan_photos (
        plan_id  TEXT NOT NULL REFERENCES removal_plans(id) ON DELETE CASCADE,
        photo_id INTEGER NOT NULL REFERENCES photos(id),
        PRIMARY KEY (plan_id, photo_id)
    );
    """,
    # 5: preferences, and finding the files of one held photo without reading its whole batch.
    # Files that couldn't be read are queued again: before, an unplugged drive marked them as
    # unreadable for good. LibRaw says "Input/output error" for damaged files too; looking at
    # those once more does no harm.
    """
    CREATE TABLE preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE INDEX batch_files_photo ON batch_files(batch_id, photo_id);
    UPDATE files SET needs_analysis = 1 WHERE id IN (
        SELECT file_id FROM analysis
        WHERE error LIKE 'Couldn''t read the file: %'
           OR error LIKE 'Couldn''t open the photo: [Errno %'
           OR error LIKE 'Couldn''t open the photo: [WinError %'
           OR error = 'Couldn''t open the photo: Input/output error'
    );
    """,
    # 6: whether a library's piles and copies are final, and how many folders its last scan
    # couldn't open. No library is known to be sorted: earlier versions could be stopped before
    # the piles were made, and didn't note it. The next update finds out.
    """
    ALTER TABLE libraries ADD COLUMN sorted INTEGER NOT NULL DEFAULT 0;
    ALTER TABLE scans ADD COLUMN closed_folders INTEGER NOT NULL DEFAULT 0;
    """,
    # 7: stars, 0 (none) to 5, apart from the mark: a photo set aside may have stars. Every photo
    # starts with none. Only the catalog has them: no file is written.
    """
    ALTER TABLE photos ADD COLUMN rating INTEGER NOT NULL DEFAULT 0 CHECK (rating BETWEEN 0 AND 5);
    """,
    # 8: which way of measuring made each photo's measures (ANALYZER_VERSION). Every row there is
    # was made before it was kept: 1. Nothing is queued here: the analysis compares the number.
    """
    ALTER TABLE analysis ADD COLUMN version INTEGER NOT NULL DEFAULT 1;
    """,
    # 9: one vector per measured photo, made from its cached thumbnail, for finding lookalikes.
    # `version` is EMBEDDER_VERSION. A row holds either a vector or the reason there is none.
    # No index beyond the primary key: the to-do check looks a file up by it.
    """
    CREATE TABLE embeddings (
        file_id  INTEGER PRIMARY KEY REFERENCES files(id) ON DELETE CASCADE,
        model    TEXT NOT NULL,     -- model_tag: id and the first 8 hex of the sha256
        version  INTEGER NOT NULL,  -- EMBEDDER_VERSION
        thumb    TEXT NOT NULL,     -- analysis.thumb it was made from
        vector   BLOB,              -- little-endian float16, L2-normalised; NULL with an error
        error    TEXT,
        made_at  REAL NOT NULL,
        CHECK ((vector IS NULL) <> (error IS NULL))
    );
    """,
)

LATEST = len(MIGRATIONS)
