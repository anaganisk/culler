"""Who may talk to the server (docs/SAFETY.md, "Local server").

Any web page the user has open can send requests to 127.0.0.1, so before anything else runs:
- Host must be ours, or a hostile domain could point itself at 127.0.0.1 (DNS rebinding);
- an Origin, if sent, must be ours;
- under /api the browser must not say that another site is asking;
- anything but GET and HEAD needs the token made at launch, which only our page holds.

No CORS headers are ever sent, so other sites can't read an answer either.
"""

from __future__ import annotations

import secrets
from typing import Final

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from culler.server.errors import error_response

TOKEN_HEADER: Final = "X-Culler-Token"
FORBIDDEN: Final = "Culler only answers its own page on this computer."
OLD_PAGE: Final = "This page is from an earlier run of Culler. Reload it."
CSP: Final = "default-src 'self'; frame-ancestors 'none'"

_TOKEN_KEY: Final = TOKEN_HEADER.lower().encode("ascii")
_OTHER_SITES: Final = frozenset({b"cross-site", b"same-site"})
_READ_ONLY: Final = frozenset({"GET", "HEAD"})


class Guard:
    """Pure ASGI middleware. It must be the outermost layer, so that it checks every request
    that reaches the app and puts the safe headers on every answer the app gives, errors
    included. Uvicorn answers a malformed request itself, with a bare 400."""

    def __init__(self, app: ASGIApp, *, port: int, token: str) -> None:
        self.app = app
        self._token = token.encode("utf-8")
        self._hosts = frozenset(
            f"{name}:{port}".encode("ascii") for name in ("127.0.0.1", "localhost")
        )
        self._origins = frozenset(b"http://" + host for host in self._hosts)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":  # Culler has no websockets
            await send({"type": "websocket.close", "code": 1008})
            return

        async def safe_send(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Content-Security-Policy"] = CSP
                headers.setdefault("Cache-Control", "no-store")
            await send(message)

        refusal = self._refusal(scope)
        if refusal is None:
            await self.app(scope, receive, safe_send)
        else:
            await error_response(403, *refusal)(scope, receive, safe_send)

    def _refusal(self, scope: Scope) -> tuple[str, str] | None:
        """The error code and message if this request isn't allowed, else None."""

        def values(name: bytes) -> list[bytes]:
            return [value for key, value in scope["headers"] if key.lower() == name]

        forbidden = ("forbidden", FORBIDDEN)
        hosts = values(b"host")
        if len(hosts) != 1 or hosts[0].lower() not in self._hosts:
            return forbidden
        if any(origin not in self._origins for origin in values(b"origin")):
            return forbidden
        path: str = scope["path"]
        if (path == "/api" or path.startswith("/api/")) and any(
            site.strip().lower() in _OTHER_SITES for site in values(b"sec-fetch-site")
        ):
            return forbidden
        if scope["method"] not in _READ_ONLY:
            tokens = values(_TOKEN_KEY)
            # Compared as bytes: compare_digest raises on non-ASCII text.
            if len(tokens) != 1 or not secrets.compare_digest(tokens[0], self._token):
                return "old_page", OLD_PAGE
        return None
