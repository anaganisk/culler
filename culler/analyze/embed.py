"""The embed step: one lookalike vector per measured photo, made from its cached thumbnail.

It pages the photos to do from the catalog, decodes their thumbnails in a few threads, sends
batches of 16 to the engine (at most IN_FLIGHT at a time, so decoding overlaps the model), and
saves the results every SAVE_EVERY. It reads only thumbnails in Culler's cache, never a library
file. A thumbnail missing from the cache gets no row, so the photo is tried again later; one that
can't be read, or that the model gave nothing usable for, gets an error row, which isn't tried
again until the embedder version, the model or the thumbnail changes.

It remembers in `home/ai/device.json` what each run used and how it ended. If the embed process
dies while an accelerator is opening or running (a native crash Culler can't catch), that
provider is avoided from then on and one new engine, which skips it, does the rest; a provider
that wouldn't start or failed mid-run (the session's own fallback to CPU) is avoided too.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from collections import deque
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Final, cast, get_args

import numpy as np
import numpy.typing as npt

from culler.ai import device, embedder, models, runtime
from culler.ai.embedder import CROP, VECTOR_DTYPE, ThumbError, ThumbMissing, model_tag, prepare
from culler.ai.engine import Engine, EngineFailed, SkipReason, SpawnedEngine
from culler.ai.models import ModelSpec
from culler.analyze.cache import cache_dir
from culler.analyze.runner import _NOT_HELD, IS_SOURCE_SQL, Progress
from culler.catalog.db import Catalog
from culler.paths import data_dir

SAVE_EVERY: Final = 200
PAGE: Final = 500
DECODERS: Final = 3
IN_FLIGHT: Final = 2
NO_RESULT: Final = "The model gave no usable result for this photo"
RESTARTS: Final = 1  # new engines an update may start after a crash
_PROBLEMS: Final = frozenset(get_args(device.Problem))  # the failures a run records

log = logging.getLogger(__name__)

# The measured, present, unheld files of library ? with a thumbnail and no embedding for model ?
# at version ? or later made from that thumbnail. Use it with `f` and `a`.
_EMBED_TODO = f"""
    FROM files f JOIN analysis a ON a.file_id = f.id
    WHERE f.library_id = ? AND f.state = 'present' AND f.role != 'xmp' AND {_NOT_HELD}
      AND {IS_SOURCE_SQL} AND f.needs_analysis = 0 AND a.thumb IS NOT NULL AND a.error IS NULL
      AND NOT EXISTS (
          SELECT 1 FROM embeddings e
          WHERE e.file_id = f.id AND e.model = ? AND e.version >= ? AND e.thumb = a.thumb)
"""

# (file_id, thumb, vector or None, error or None)
_Row = tuple[int, str, bytes | None, str | None]


@dataclass
class EmbedReport:
    total: int = 0
    embedded: int = 0
    errors: int = 0
    provider: str | None = None
    fell_back: str | None = None
    skipped: SkipReason | None = None
    stopped: bool = False
    crashed: str | None = None  # the provider (short name) that stopped the embed process


def _params(library_id: int, spec: ModelSpec) -> tuple[int, str, int]:
    return library_id, model_tag(spec), embedder.EMBEDDER_VERSION


def current_model(home: Path | None = None, spec: ModelSpec | None = None) -> str | None:
    """The tag of the model whose vectors count for grouping: `spec`'s (the default one if None)
    while it is downloaded and its checksum is right, else None."""
    home = data_dir() if home is None else home
    spec = models.DEFAULT if spec is None else spec
    return model_tag(spec) if models.status(home, spec).state == "ready" else None


def embed_todo(conn: sqlite3.Connection, library_id: int, spec: ModelSpec) -> int:
    """How many photos have no up-to-date vector (or error) for `spec`."""
    row = conn.execute(f"SELECT count(*) {_EMBED_TODO}", _params(library_id, spec)).fetchone()
    return int(row[0])


def _todo(conn: sqlite3.Connection, library_id: int, spec: ModelSpec) -> Iterator[tuple[int, str]]:
    """The to-do (file id, thumb) pairs, a page at a time."""
    last = 0
    while True:
        page = conn.execute(
            f"SELECT f.id, a.thumb {_EMBED_TODO} AND f.id > ? ORDER BY f.id LIMIT ?",
            (*_params(library_id, spec), last, PAGE),
        ).fetchall()
        if not page:
            return
        for r in page:
            yield int(r[0]), str(r[1])
        last = int(page[-1][0])


def _thumb_path(cache: Path, rel: str) -> Path:
    return cache.joinpath(*rel.split("/"))


def embed_pending(conn: sqlite3.Connection, library_id: int, spec: ModelSpec, cache: Path) -> int:
    """How many to-do photos have their thumbnail in the cache: the work a run can do now. It
    only looks for the files (no decoding), so a caller can check it before starting anything."""
    return sum(_thumb_path(cache, rel).is_file() for _, rel in _todo(conn, library_id, spec))


def _load(path: Path) -> npt.NDArray[np.uint8] | ThumbError:
    try:
        return prepare(path)
    except ThumbError as exc:
        return exc


def _decoded(
    pool: ThreadPoolExecutor, todo: Iterator[tuple[int, str]], cache: Path, window: int
) -> Iterator[tuple[int, str, npt.NDArray[np.uint8] | ThumbError]]:
    """The to-do thumbnails decoded in order, with at most `window` decoded ahead."""
    ahead: deque[tuple[int, str, Future[npt.NDArray[np.uint8] | ThumbError]]] = deque()
    for file_id, rel in todo:
        ahead.append((file_id, rel, pool.submit(_load, _thumb_path(cache, rel))))
        if len(ahead) > window:
            fid, r, fut = ahead.popleft()
            yield fid, r, fut.result()
    while ahead:
        fid, r, fut = ahead.popleft()
        yield fid, r, fut.result()


def _save(
    catalog: Catalog, library_id: int, spec: ModelSpec, rows: list[_Row], report: EmbedReport
) -> None:
    tag, version = model_tag(spec), embedder.EMBEDDER_VERSION
    with catalog.write() as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO embeddings "
            "(file_id, model, version, thumb, vector, error, made_at) "
            "VALUES (?, ?, ?, ?, ?, ?, unixepoch('subsec'))",
            [(fid, tag, version, thumb, vec, err) for fid, thumb, vec, err in rows],
        )
        if any(vec is not None for _, _, vec, _ in rows):
            # The piles were made without these vectors; the update groups again right after.
            conn.execute("UPDATE libraries SET sorted = 0 WHERE id = ?", (library_id,))
    report.embedded += sum(vec is not None for _, _, vec, _ in rows)
    report.errors += sum(vec is None for _, _, vec, _ in rows)


def embed_library(
    catalog: Catalog,
    library_id: int,
    *,
    home: Path | None = None,
    cache: Path | None = None,
    spec: ModelSpec | None = None,
    stop: threading.Event | None = None,
    progress: Progress | None = None,
    engine: Callable[[Path, Path], Engine] | None = None,
) -> EmbedReport:
    """Make the library's missing vectors. Skips, saying why in `skipped`, if the model isn't
    there or is damaged, or the add-on isn't installed. Starts no engine if nothing is to do.
    If the engine fails, what it had made is saved and `skipped` names the reason. If it dies
    on an accelerator (not after Stop), that provider is avoided, named in `crashed`, and one
    new engine goes on with the rest. Records the last engine's provider and problem in
    `home/ai/device.json` once an engine started (or failed with a problem); no provider when
    the last engine crashed on one too."""
    home = data_dir() if home is None else home
    cache = cache_dir() if cache is None else cache
    spec = models.DEFAULT if spec is None else spec
    stop = threading.Event() if stop is None else stop
    report = EmbedReport()

    state = models.status(home, spec)
    if state.state == "not_downloaded":
        report.skipped = "no_model"
        return report
    if state.state == "broken":
        report.skipped = "model_damaged"
        return report
    if not runtime.installed_packages():
        report.skipped = "no_add_on"
        return report

    report.total = embed_pending(catalog.conn, library_id, spec, cache)
    if report.total == 0:
        return report
    if progress:
        progress(0, report.total)

    make = engine or SpawnedEngine
    restarts = 0
    ran = False  # some engine started (opened the model) in this update
    last_crashed = False  # the last engine crashed too (at the restart limit): no provider ran
    while True:
        eng = make(state.path, home)
        started, failed = _attempt(catalog, library_id, spec, cache, eng, stop, progress, report)
        ran = ran or started
        if eng.fell_back_from is not None:
            _note(device.avoid(home, state.path, eng.fell_back_from, eng.fell_back or ""))
        provider = eng.current_provider
        crashed = (
            failed is not None
            and failed.reason == "stopped_unexpectedly"
            and not stop.is_set()
            and provider not in (None, runtime.CPU)
        )
        if not crashed or provider is None:
            break
        _note(device.avoid(home, state.path, provider, device.CRASHED))
        report.crashed = report.crashed or runtime.SHORT.get(provider, provider)
        if restarts == RESTARTS:
            last_crashed = True
            break
        restarts += 1  # the new engine's probe skips the provider just avoided

    report.skipped = None if failed is None else failed.reason
    problem: device.Problem | None = None
    if failed is not None and failed.reason in _PROBLEMS and not stop.is_set():
        problem = cast(device.Problem, failed.reason)  # a Stop isn't the model's problem
    if ran or problem is not None:
        used = None if last_crashed else eng.current_provider
        _note(device.record_run(home, state.path, used=used, problem=problem))
    report.stopped = stop.is_set()
    return report


def _note(note: str | None) -> None:
    """Log a note from saving `device.json`; never fails the step (docs/CONTRIBUTING.md §2)."""
    if note:
        log.warning("Couldn't remember what the lookalike model ran on: %s", note)


def _attempt(
    catalog: Catalog,
    library_id: int,
    spec: ModelSpec,
    cache: Path,
    eng: Engine,
    stop: threading.Event,
    progress: Progress | None,
    report: EmbedReport,
) -> tuple[bool, EngineFailed | None]:
    """Start `eng` and do what is still to do with it, then close it. Returns whether it
    started (opened the model) and how it failed, if it did."""
    started = False
    now = True
    try:
        provider = eng.start(stop)
        if provider is None:
            return False, None
        started = True
        report.provider = provider
        done_before = report.embedded + report.errors  # saved by an engine before this one
        _run(catalog, library_id, spec, cache, eng, stop, progress, report, done_before)
        now = False
        return True, None
    except EngineFailed as exc:
        return started, exc
    finally:
        report.fell_back = eng.fell_back
        eng.close(now=now)


def _run(
    catalog: Catalog,
    library_id: int,
    spec: ModelSpec,
    cache: Path,
    eng: Engine,
    stop: threading.Event,
    progress: Progress | None,
    report: EmbedReport,
    done_before: int = 0,
) -> None:
    """Embed what is to do with a started engine. Progress counts on from `done_before`."""
    batch = runtime.BATCH
    waiting: list[_Row] = []
    in_flight: dict[int, list[tuple[int, str]]] = {}
    pixels = np.zeros((batch, CROP, CROP, 3), dtype=np.uint8)
    members: list[tuple[int, str]] = []
    next_id = 0
    done = done_before
    told = done_before  # the last `done` passed to progress

    def save() -> None:
        nonlocal waiting
        if waiting:
            _save(catalog, library_id, spec, waiting, report)
            waiting = []

    def receive() -> None:
        nonlocal done, told
        batch_id, vecs, bad = eng.receive()
        sent = in_flight.pop(batch_id)
        vecs = vecs.astype(VECTOR_DTYPE, copy=False)
        for i, (fid, rel) in enumerate(sent):
            if i in bad:
                waiting.append((fid, rel, None, NO_RESULT))
            else:
                waiting.append((fid, rel, vecs[i].tobytes(), None))
        done += len(sent)
        if len(waiting) >= SAVE_EVERY:
            save()
        if progress:
            progress(done, report.total)
            told = done

    def send() -> bool:
        """Send the batch being filled; False (and nothing sent) if stop was set meanwhile."""
        nonlocal next_id, pixels, members
        while len(in_flight) >= IN_FLIGHT:
            receive()
        if stop.is_set():
            return False
        eng.send(next_id, pixels, len(members))
        in_flight[next_id] = members
        next_id += 1
        pixels = np.zeros((batch, CROP, CROP, 3), dtype=np.uint8)
        members = []
        return True

    try:
        with ThreadPoolExecutor(DECODERS, thread_name_prefix="culler-thumbs") as pool:
            todo = _todo(catalog.conn, library_id, spec)
            for fid, rel, result in _decoded(pool, todo, cache, batch):
                if stop.is_set():
                    break
                if isinstance(result, ThumbMissing):
                    continue  # no row: tried again once the thumbnail is back
                if isinstance(result, ThumbError):
                    waiting.append((fid, rel, None, str(result)))
                    done += 1
                    continue
                pixels[len(members)] = result
                members.append((fid, rel))
                if len(members) == batch and not send():
                    break
            if members and not stop.is_set():
                send()
        while in_flight:
            receive()
        if progress and done != told:  # errors after the last batch
            progress(done, report.total)
    finally:
        save()
