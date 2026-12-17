"""Start the server, open the browser, and shut everything down on the way out."""

from __future__ import annotations

import asyncio
import errno
import logging
import secrets
import signal
import socket
import sqlite3
import sys
import threading
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Final

import uvicorn

from culler.catalog.db import Catalog
from culler.paths import catalog_path
from culler.server import errors
from culler.server.app import create_app
from culler.server.context import ServerContext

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


@contextmanager
def _stop_like_ctrl_c() -> Iterator[None]:
    """Uvicorn stops gracefully on a signal, then raises it again for whoever handled it
    before. For SIGTERM that would end the process on the spot, so make it a
    KeyboardInterrupt, like Ctrl+C, and `serve` always gets to clean up."""
    if threading.current_thread() is not threading.main_thread():
        yield  # signals only reach the main thread
        return
    signals = [signal.SIGTERM]
    if sys.platform == "win32":
        signals.append(signal.SIGBREAK)
    before = {sig: signal.signal(sig, signal.default_int_handler) for sig in signals}
    try:
        yield
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, on_started: Callable[[], None]) -> None:
        super().__init__(config)
        self._on_started = on_started

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self._on_started()


def serve(port: int | None, *, open_browser: bool) -> int:
    """Run Culler until Ctrl+C and return the exit code. Raises OSError with a plain message
    if the port or the catalog can't be used. The caller holds the data-folder lock."""
    try:
        with (
            _stop_like_ctrl_c(),
            closing(bind(port)) as sock,
            closing(_open_catalog(catalog_path())) as catalog,
        ):
            _run(sock, catalog, open_browser=open_browser)
    except KeyboardInterrupt:  # Ctrl+C, also while starting or once the server has stopped
        pass
    return 0


def _run(sock: socket.socket, catalog: Catalog, *, open_browser: bool) -> None:
    ctx = ServerContext(
        catalog=catalog, token=secrets.token_urlsafe(32), port=sock.getsockname()[1]
    )
    url = f"http://{HOST}:{ctx.port}"

    def started() -> None:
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
    _Server(config, started).run(sockets=[sock])
