"""Start the server, open the browser, and shut everything down on the way out."""

from __future__ import annotations

import errno
import secrets
import socket
import sys
import threading
import webbrowser
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Final

import uvicorn

from culler.catalog.db import Catalog
from culler.paths import catalog_path
from culler.server.app import create_app
from culler.server.context import ServerContext

DEFAULT_PORT: Final = 4680
HOST: Final = "127.0.0.1"


def _listen(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if sys.platform == "win32":
            # There SO_REUSEADDR would let another program take over our port.
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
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


class _Server(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, on_started: Callable[[], None]) -> None:
        super().__init__(config)
        self._on_started = on_started

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        self._on_started()

    @contextmanager
    def capture_signals(self) -> Iterator[None]:
        """Uvicorn stops gracefully on a signal, then raises it again, which for SIGTERM ends
        the process on the spot. Forget it instead, so `serve` always gets to clean up."""
        with super().capture_signals():
            try:
                yield
            finally:
                self._captured_signals.clear()


def serve(port: int | None, *, open_browser: bool) -> int:
    """Run Culler until Ctrl+C and return the exit code. Raises OSError with a plain message
    if the port can't be used. The caller holds the data-folder lock."""
    sock = bind(port)
    try:
        catalog = Catalog(catalog_path())
        try:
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
                proxy_headers=False,
                server_header=False,
                access_log=False,
                log_level="warning",
            )
            _Server(config, started).run(sockets=[sock])
        finally:
            catalog.close()
    except KeyboardInterrupt:  # Ctrl+C just before or after the server itself was running
        pass
    finally:
        sock.close()
    return 0
