"""The model that finds lookalikes: what is on disk, one download at a time with consent, stop
and remove. The download has its own runner, so an update and a download never block each
other."""

from __future__ import annotations

import functools
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Final

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool

from culler.ai import device, models, runtime
from culler.ai.models import DownloadError, DownloadStopped, ModelBusy, ModelSpec
from culler.server.errors import ApiError

if TYPE_CHECKING:
    from culler.server.context import ServerContext

log = logging.getLogger(__name__)

NOTHING_DOWNLOADING: Final = "Nothing is downloading."
QUITTING: Final = "Culler is closing. Try again after it starts."
FAILED: Final = "Culler couldn't download the model. Try again."
CANT_REMOVE: Final = "Culler couldn't remove the model: {why}"
BUSY_REMOVING: Final = "The model is downloading. Stop it first, then remove it."


@dataclass(frozen=True)
class DownloadView:
    running: bool
    done: int
    total: int
    error: str | None  # the last download's message, if it didn't finish
    stopped: bool  # the last download ended because it was stopped


class ModelDownloads:
    """At most one download, on its own non-daemon thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._view = DownloadView(False, 0, 0, None, False)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._closed = False

    def start(self, spec: ModelSpec, home: Path) -> DownloadView:
        """Raises ModelBusy while a download runs, and once Culler is quitting."""
        from culler.ai.download import download  # only here: the server never loads it at start

        with self._lock:
            if self._closed:
                raise ModelBusy(QUITTING)
            if self._view.running:
                raise ModelBusy("Culler is already downloading the model. Wait for it to finish.")
            stop = threading.Event()
            self._view = DownloadView(True, 0, spec.size, None, False)

            def progress(done: int, total: int) -> None:
                with self._lock:
                    self._view = replace(self._view, done=done, total=total)

            def work() -> None:
                error: str | None = None
                stopped = False
                try:
                    download(spec, home, stop=stop, progress=progress)
                except DownloadStopped as exc:
                    error, stopped = str(exc), True
                except DownloadError as exc:
                    error = str(exc)
                except OSError as exc:
                    log.error("The model download failed", exc_info=exc)
                    lines = str(exc).strip().splitlines()
                    error = lines[0] if lines else FAILED
                except Exception as exc:
                    log.error("The model download failed", exc_info=exc)
                    error = FAILED
                with self._lock:
                    self._view = replace(self._view, running=False, error=error, stopped=stopped)

            thread = threading.Thread(target=work, name="culler-download", daemon=False)
            try:
                thread.start()
            except BaseException:
                self._view = DownloadView(False, 0, 0, None, False)
                raise
            self._stop, self._thread = stop, thread
            return self._view

    def stop(self) -> bool:
        """Ask the download to stop. False if none is running."""
        with self._lock:
            if not self._view.running:
                return False
            self._stop.set()
            return True

    def view(self) -> DownloadView:
        with self._lock:
            return self._view

    def clear(self) -> None:
        """Forget the last download's progress and message (the model was removed)."""
        with self._lock:
            if not self._view.running:
                self._view = DownloadView(False, 0, 0, None, False)

    def shutdown(self, on_wait: Callable[[], None] | None = None, *, after: float = 1.0) -> None:
        """Refuse new downloads, stop the running one (its partial file stays) and wait for its
        thread to end. Calls `on_wait` once if that takes longer than `after` seconds."""
        with self._lock:
            self._closed = True
            self._stop.set()
            thread = self._thread
        if thread is None:
            return
        thread.join(after)
        if thread.is_alive():
            if on_wait is not None:
                on_wait()
            thread.join()


@functools.cache
def _addon_installed() -> bool:
    return runtime.load_ort().ort is not None


@functools.cache
def _packages() -> tuple[tuple[str, str], ...]:
    return runtime.installed_packages()


def _device(ctx: ServerContext) -> dict[str, object]:
    """Where the model last ran and whether it fell back. Reads one small file; never downloads."""
    d = device.load(ctx.home, models.model_path(ctx.home, models.DEFAULT), _packages())
    fell_back: dict[str, str] | None = None
    if d.avoid:
        name, entry = list(d.avoid.items())[-1]  # the most recent: `avoid` keeps the order noted
        fell_back = {"from": runtime.SHORT.get(name, name), "at": entry.at, "why": entry.why}
    return {
        "runs_on": runtime.SHORT.get(d.used, d.used) if d.used else None,
        "ran_at": d.ran_at,
        "fell_back": fell_back,
        "problem": d.problem,
    }


class _Consent(BaseModel):
    consent: StrictBool


def _body(ctx: ServerContext) -> dict[str, object]:
    spec = models.DEFAULT
    found = models.status(ctx.home, spec)
    view = ctx.downloads.view()
    if view.running:
        state, error = "downloading", None
    elif found.state == "broken":
        state, error = "broken", found.error
    else:
        state, error = found.state, None if found.state == "ready" else view.error
    return {
        "model": {
            "id": spec.id,
            "name": spec.name,
            "size": spec.size,
            "source": spec.source,
            "licence": spec.licence,
            "licence_note": spec.licence_note,
            "state": state,
            "done": view.done,
            "total": view.total or spec.size,
            "partial": found.partial,
            "error": error,
        },
        "addon": {"installed": _addon_installed()},
        "device": _device(ctx),
    }


def router(ctx: ServerContext) -> APIRouter:
    api = APIRouter(prefix="/api/ai")

    @api.get("")
    def get_model() -> dict[str, object]:
        return _body(ctx)

    @api.post("/download", status_code=202)
    def download(body: _Consent) -> JSONResponse:
        if not body.consent:
            raise ApiError(422, "invalid", "Culler needs your OK before it downloads the model.")
        if models.status(ctx.home, models.DEFAULT).state == "ready":
            return JSONResponse(_body(ctx), 200)
        try:
            ctx.downloads.start(models.DEFAULT, ctx.home)
        except ModelBusy as exc:
            raise ApiError(409, "busy", str(exc)) from exc
        return JSONResponse(_body(ctx), 202)

    @api.post("/download/stop")
    def stop() -> dict[str, object]:
        if not ctx.downloads.stop():
            raise ApiError(409, "cant_stop", NOTHING_DOWNLOADING)
        return _body(ctx)

    @api.delete("/model")
    def remove() -> dict[str, int]:
        if ctx.downloads.view().running:
            raise ApiError(409, "busy", BUSY_REMOVING)
        try:
            freed = models.remove(ctx.home, models.DEFAULT)
            ctx.downloads.clear()  # no stale "Stopped…" or progress for a model that is gone
            return {"freed": freed}
        except ModelBusy as exc:
            raise ApiError(409, "busy", str(exc)) from exc
        except OSError as exc:
            lines = str(exc).strip().splitlines()
            why = lines[0] if lines else type(exc).__name__
            raise ApiError(409, "cant_remove", CANT_REMOVE.format(why=why)) from exc

    return api
