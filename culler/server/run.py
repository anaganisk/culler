"""Start the server, open the browser, and shut everything down on the way out."""

from __future__ import annotations

import asyncio
import errno
import functools
import logging
import secrets
import signal
import socket
import sqlite3
import sys
import threading
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager, suppress
from pathlib import Path
from types import FrameType
from typing import Final

import uvicorn

from culler.catalog.db import Catalog
from culler.paths import catalog_path
from culler.server import errors
from culler.server.app import create_app
from culler.server.context import ServerContext
from culler.server.jobs import JobRunner
from culler.server.work import Work

DEFAULT_PORT: Final = 4680
HOST: Final = "127.0.0.1"


def _answers(port: int) -> bool:
    """True if a program here already takes connections to this port."""
    try:
        with socket.create_connection((HOST, port), timeout=1):
            return True
    except TimeoutError:  # something is there, too busy to answer
        return True
    except OSError:
        return False


def _listen(port: int) -> socket.socket:
    # macOS would let us share a port with a program listening on all interfaces.
    if sys.platform != "win32" and port != 0 and _answers(port):
        raise OSError(errno.EADDRINUSE, "Address already in use")
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # There SO_REUSEADDR would let another program take over our port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:  # start again at once after quitting
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((HOST, port))
        sock.listen()  # with SO_REUSEADDR, Linux only refuses a port once someone listens
    except BaseException:
        sock.close()
        raise
    return sock


def bind(port: int | None) -> socket.socket:
    """A listening socket on this computer only. With no port given, 4680 or any free one;
    a port the user chose is used or refused with a plain OSError."""
    if port is None:
        try:
            return _listen(DEFAULT_PORT)
        except OSError:
            return _listen(0)
    try:
        return _listen(port)
    except OSError as exc:
        if exc.errno == errno.EADDRINUSE:
            message = f"Port {port} is already in use. Try another with --port."
        else:
            message = f"Culler can't use port {port}. Try another with --port."
        raise OSError(message) from exc


def _open_catalog(path: Path) -> Catalog:
    try:
        return Catalog(path)
    except sqlite3.Error as exc:  # damaged, say: leave the file alone
        raise OSError(f"Culler can't read its catalog: {path}") from exc


def quiet(record: logging.LogRecord) -> bool:
    """A filter for uvicorn's log. Drops errors already logged (errors.py) and requests
    cancelled because Culler is quitting; everything else still shows."""
    exc = record.exc_info[1] if record.exc_info else None
    return not (isinstance(exc, asyncio.CancelledError) or getattr(exc, errors.LOGGED, False))


class _Signals:
    """Ctrl+C and SIGTERM for as long as `serve` runs. While Culler starts, either one is a
    KeyboardInterrupt. Uvicorn handles them while it runs, then raises them again for us.
    From then on they do nothing: Culler is quitting already, and must close in order."""

    def __init__(self) -> None:
        self.ignored = False

    def _handle(self, number: int, frame: FrameType | None) -> None:
        if not self.ignored:
            raise KeyboardInterrupt

    @contextmanager
    def handled(self) -> Iterator[None]:
        if threading.current_thread() is not threading.main_thread():
            yield  # signals only reach the main thread
            return
        signals = [signal.SIGINT, signal.SIGTERM]
        if sys.platform == "win32":
            signals.append(signal.SIGBREAK)
        before = {sig: signal.signal(sig, self._handle) for sig in signals}
        try:
            yield
        finally:
            for sig, handler in before.items():
                signal.signal(sig, handler)


class _Server(uvicorn.Server):
    def __init__(
        self,
        config: uvicorn.Config,
        on_started: Callable[[], None],
        on_stopping: Callable[[], None],
    ) -> None:
        super().__init__(config)
        self._on_started = on_started
        self._on_stopping = on_stopping

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self._on_started()

    async def shutdown(self, sockets: list[socket.socket] | None = None) -> None:
        self._on_stopping()  # before uvicorn waits for the open requests
        await super().shutdown(sockets=sockets)


def serve(port: int | None, *, open_browser: bool) -> int:
    """Run Culler until Ctrl+C and return the exit code. Raises OSError with a plain message
    if the port or the catalog can't be used. The caller holds the data-folder lock and
    releases it after this returns."""
    signals = _Signals()
    work = Work()
    jobs = JobRunner()
    try:
        with (
            signals.handled(),
            closing(bind(port)) as sock,
            closing(_open_catalog(catalog_path())) as catalog,
        ):
            try:
                with work.counting():
                    _run(sock, catalog, jobs, signals, open_browser=open_browser)
            finally:
                # The server has stopped. Whatever still uses the catalog ends here, before
                # it closes, however we got here.
                signals.ignored = True
                say_once = functools.cache(_say_finishing)  # whichever we wait for
                work.refuse()
                jobs.shutdown(say_once)  # refuses new jobs before it waits
                work.finish(say_once)
    except KeyboardInterrupt:  # Ctrl+C while starting
        pass
    return 0


def _say_finishing() -> None:
    with suppress(OSError, ValueError):  # the terminal may be gone; the wait goes on
        print("Culler is finishing up. It will close in a moment.", flush=True)


def _run(
    sock: socket.socket,
    catalog: Catalog,
    jobs: JobRunner,
    signals: _Signals,
    *,
    open_browser: bool,
) -> None:
    ctx = ServerContext(
        catalog=catalog,
        token=secrets.token_urlsafe(32),
        port=sock.getsockname()[1],
        jobs=jobs,
    )
    url = f"http://{HOST}:{ctx.port}"

    def started() -> None:
        signals.ignored = True  # uvicorn has them now, and gives them back when it stops
        print(f"Culler is running at {url}. Press Ctrl+C to quit.", flush=True)
        if open_browser:  # on its own thread: some browsers block until they close
            threading.Thread(target=webbrowser.open, args=(url,), daemon=True).start()

    config = uvicorn.Config(
        create_app(ctx),
        lifespan="off",  # unused, and a failed one would exit with our code 3
        workers=1,  # or WEB_CONCURRENCY decides
        timeout_graceful_shutdown=3,  # seconds: a stalled request never keeps Culler alive
        proxy_headers=False,
        server_header=False,
        access_log=False,
        log_level="warning",
    )
    logging.getLogger("uvicorn.error").addFilter(quiet)  # adding it again does nothing
    try:
        _Server(config, started, ctx.previews.close).run(sockets=[sock])
    finally:
        ctx.previews.close()  # however it ended
