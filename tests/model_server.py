"""A tiny local file server for the model download tests: 127.0.0.1 only, never the internet.

It can honour or ignore `Range`, drop the connection part-way (once), redirect, answer a fixed
status, and go slowly so a test can stop a download mid-way.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

PIECE = 64 * 1024


@dataclass
class ModelServer:
    url: str
    # The headers of every request seen (title-cased names), plus ":path".
    requests: list[dict[str, str]] = field(default_factory=list)


@contextmanager
def serve_bytes(
    payload: bytes,
    *,
    ranges: bool = True,
    cut_after: int | None = None,
    redirect: bool = False,
    redirect_to: str | None = None,
    status: int | None = None,
    delay: float = 0.0,
) -> Iterator[ModelServer]:
    """Serve `payload`. `status` answers that code to every request, except 416, which is
    answered only to a request that carries `Range`. `cut_after` closes the connection after
    that many body bytes, once only. `delay` sleeps after each 64 KB piece. `redirect` makes
    `/start` answer 302 to `/file`; `redirect_to` sends it somewhere else (implies redirect)."""
    redirecting = redirect or redirect_to is not None
    cut = {"left": cut_after}
    server_info = ModelServer(url="")

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            pass

        def do_GET(self) -> None:
            headers = {k.title(): v for k, v in self.headers.items()}
            headers[":path"] = self.path
            server_info.requests.append(headers)
            try:
                self._answer(headers)
            except (ConnectionError, TimeoutError):
                self.close_connection = True

        def _answer(self, headers: dict[str, str]) -> None:
            if redirecting and self.path == "/start":
                self.send_response(302)
                self.send_header("Location", redirect_to or "/file")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            wants_range = "Range" in headers
            if status is not None and (status != 416 or wants_range):
                self.send_response(status)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            total = len(payload)
            start = 0
            if ranges and wants_range:
                match = re.fullmatch(r"bytes=(\d+)-", headers["Range"])
                start = int(match.group(1)) if match else 0
                if start >= total:
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{total - 1}/{total}")
            else:
                self.send_response(200)
            self.send_header("Accept-Ranges", "bytes" if ranges else "none")
            self.send_header("Content-Length", str(total - start))
            self.end_headers()
            body = payload[start:]
            sent = 0
            while sent < len(body):
                piece = body[sent : sent + PIECE]
                left = cut["left"]
                if left is not None:
                    if left <= 0:
                        cut["left"] = None
                        self.close_connection = True
                        return
                    if len(piece) > left:
                        piece = piece[:left]
                self.wfile.write(piece)
                self.wfile.flush()
                sent += len(piece)
                if left is not None:
                    cut["left"] = left - len(piece)
                if delay:
                    time.sleep(delay)

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    httpd.daemon_threads = True
    port = httpd.server_address[1]
    server_info.url = f"http://127.0.0.1:{port}" + ("/start" if redirecting else "/file")
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield server_info
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join(timeout=5)


@contextmanager
def serve_garbage() -> Iterator[str]:
    """A server that answers every request with bytes that are not HTTP. Yields its URL."""
    import socketserver

    class Handler(socketserver.BaseRequestHandler):
        def handle(self) -> None:
            self.request.recv(4096)
            self.request.sendall(b"this is not http\r\n\r\n")

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
    srv.daemon_threads = True
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{srv.server_address[1]}/file"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)
