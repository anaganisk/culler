"""The guard in front of every route: Host, Origin, Sec-Fetch-Site and the launch token."""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import MutableMapping
from typing import Any
from urllib.parse import quote

import pytest
from fastapi import FastAPI
from opentelemetry.trace import NoOpTracer, Tracer, TracerProvider
from pydantic import BaseModel
from starlette.testclient import TestClient

from culler.catalog.db import Catalog
from culler.safety.plan import PlanError
from culler.server.app import create_app
from culler.server.context import ServerContext
from culler.server.errors import ApiError
from culler.server.guard import TOKEN_HEADER
from tests.server_client import BASE_URL, PORT, TOKEN, client, make_ctx

OWN = f"127.0.0.1:{PORT}"
OLD_PAGE = "This page is from an earlier run of Culler. Reload it."
CSP = "default-src 'self'; frame-ancestors 'none'"
CHANGING = ("POST", "PUT", "DELETE", "PATCH", "OPTIONS")


class Body(BaseModel):
    count: int


class Probe:
    """The app with probe routes that record whether they ran."""

    def __init__(self, ctx: ServerContext) -> None:
        self.ran: list[str] = []
        self.app: FastAPI = create_app(ctx)

        @self.app.get("/api/probe")
        def read() -> dict[str, bool]:
            self.ran.append("GET")
            return {"ok": True}

        @self.app.api_route("/api/probe", methods=list(CHANGING))
        def change() -> dict[str, bool]:
            self.ran.append("change")
            return {"ok": True}

        @self.app.post("/api/body")
        def body(body: Body) -> dict[str, int]:
            return {"count": body.count}

        @self.app.get("/api/raise/{kind}")
        def fail(kind: str) -> None:
            if kind == "api":
                raise ApiError(409, "busy", "Culler is busy.")
            if kind == "plan":
                raise PlanError("This plan is too old.")
            raise ValueError("a secret detail")

        self.client: TestClient = client(ctx, self.app)
        # The same app with no token header.
        self.bare = TestClient(self.app, base_url=BASE_URL, raise_server_exceptions=False)


@pytest.fixture
def probe(catalog: Catalog) -> Probe:
    return Probe(make_ctx(catalog))


def _assert_error(response: Any, status: int, code: str, message: str | None = None) -> None:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}
    assert set(body["error"]) == {"code", "message"}
    assert body["error"]["code"] == code
    assert body["error"]["message"]
    if message is not None:
        assert body["error"]["message"] == message
    _assert_safe_headers(response)


def _assert_safe_headers(response: Any) -> None:
    assert "access-control-allow-origin" not in response.headers
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["content-security-policy"] == CSP


# --- Host ----------------------------------------------------------------------------

BAD_HOSTS = [
    "example.com",
    f"example.com:{PORT}",
    "127.0.0.1",
    "localhost",
    "127.0.0.1:4681",
    "localhost:80",
    f"evil.localhost:{PORT}",
    f"localhost.evil.com:{PORT}",
    f"127.0.0.1:{PORT}.evil.com",
    f"user@127.0.0.1:{PORT}",
    f"127.0.0.1:{PORT},evil.com",
    f"0.0.0.0:{PORT}",
    f"[::1]:{PORT}",
    "",
]


@pytest.mark.parametrize("host", BAD_HOSTS)
@pytest.mark.parametrize("path", ["/", "/api/probe", "/nothing-here"])
def test_wrong_host_is_refused(probe: Probe, host: str, path: str) -> None:
    _assert_error(probe.client.get(path, headers={"Host": host}), 403, "forbidden")
    _assert_error(probe.client.post(path, headers={"Host": host}), 403, "forbidden")
    assert probe.ran == []


@pytest.mark.parametrize("host", [OWN, f"localhost:{PORT}", f"LOCALHOST:{PORT}"])
def test_own_host_is_accepted(probe: Probe, host: str) -> None:
    assert probe.client.get("/api/probe", headers={"Host": host}).status_code == 200
    assert probe.client.post("/api/probe", headers={"Host": host}).status_code == 200


# --- Origin --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "origin",
    [
        "null",
        "",
        "https://example.com",
        "http://localhost",
        "http://localhost:3000",
        f"https://127.0.0.1:{PORT}",
        f"http://evil.localhost:{PORT}",
        f"http://127.0.0.1:{PORT}/",
        OWN,
    ],
)
def test_foreign_origin_is_refused(probe: Probe, origin: str) -> None:
    _assert_error(probe.client.get("/api/probe", headers={"Origin": origin}), 403, "forbidden")
    _assert_error(probe.client.post("/api/probe", headers={"Origin": origin}), 403, "forbidden")
    _assert_error(probe.client.get("/", headers={"Origin": origin}), 403, "forbidden")
    assert probe.ran == []


@pytest.mark.parametrize("origin", [f"http://{OWN}", f"http://localhost:{PORT}"])
def test_own_origin_is_accepted(probe: Probe, origin: str) -> None:
    assert probe.client.get("/api/probe", headers={"Origin": origin}).status_code == 200
    assert probe.client.post("/api/probe", headers={"Origin": origin}).status_code == 200


# --- Sec-Fetch-Site ------------------------------------------------------------------


@pytest.mark.parametrize("site", ["cross-site", "same-site", "Cross-Site"])
def test_api_calls_from_other_sites_are_refused(probe: Probe, site: str) -> None:
    headers = {"Sec-Fetch-Site": site}
    _assert_error(probe.client.get("/api/probe", headers=headers), 403, "forbidden")
    _assert_error(probe.client.post("/api/probe", headers=headers), 403, "forbidden")
    _assert_error(probe.client.get("/api", headers=headers), 403, "forbidden")
    assert probe.ran == []
    assert probe.client.get("/", headers=headers).status_code == 200  # a link to Culler works


@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_api_calls_from_our_page_are_accepted(probe: Probe, site: str) -> None:
    headers = {"Sec-Fetch-Site": site}
    assert probe.client.get("/api/probe", headers=headers).status_code == 200


# --- Token ---------------------------------------------------------------------------


@pytest.mark.parametrize("method", CHANGING)
def test_changes_need_the_token(probe: Probe, method: str) -> None:
    _assert_error(probe.bare.request(method, "/api/probe"), 403, "old_page", OLD_PAGE)
    for wrong in (
        b"",
        b"wrong",
        TOKEN.encode() + b"x",
        TOKEN[:-1].encode(),
        b"caf\xc3\xa9",
        b"\xff",
    ):
        response = probe.bare.request(
            method, "/api/probe", headers=[(TOKEN_HEADER.encode(), wrong)]
        )
        _assert_error(response, 403, "old_page", OLD_PAGE)
    assert probe.ran == []
    right = probe.bare.request(method, "/api/probe", headers={TOKEN_HEADER: TOKEN})
    assert right.status_code == 200
    assert probe.ran == ["change"]


def test_any_other_method_needs_the_token(probe: Probe) -> None:
    for method in ("TRACE", "PROPFIND", "get"):
        _assert_error(asyncio_call(probe.app, method=method), 403, "old_page", OLD_PAGE)


def test_reading_needs_no_token(probe: Probe) -> None:
    assert probe.bare.get("/api/probe").status_code == 200


def test_token_is_needed_on_unknown_routes_too(probe: Probe) -> None:
    _assert_error(probe.bare.post("/nothing-here"), 403, "old_page", OLD_PAGE)


# --- Raw requests a normal client can't send -----------------------------------------


class RawResponse:
    def __init__(self, messages: list[MutableMapping[str, Any]]) -> None:
        start = messages[0]
        self.status_code: int = start["status"]
        self.headers = {k.decode().lower(): v.decode() for k, v in start["headers"]}
        self.text = b"".join(m.get("body", b"") for m in messages[1:]).decode()

    def json(self) -> Any:
        return json.loads(self.text)


def _send(app: FastAPI, scope: dict[str, Any]) -> list[MutableMapping[str, Any]]:
    sent: list[MutableMapping[str, Any]] = []

    async def receive() -> MutableMapping[str, Any]:
        if scope["type"] == "websocket":
            return {"type": "websocket.connect"}
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    return sent


def asyncio_call(
    app: FastAPI,
    *,
    method: str = "GET",
    path: str = "/api/probe",
    headers: list[tuple[bytes, bytes]] | None = None,
) -> RawResponse:
    if headers is None:
        headers = [(b"host", OWN.encode())]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": quote(path).encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", PORT),
    }
    return RawResponse(_send(app, scope))


HOST = (b"host", OWN.encode())
GOOD_TOKEN = (TOKEN_HEADER.lower().encode(), TOKEN.encode())
OWN_ORIGIN = (b"origin", f"http://{OWN}".encode())


def test_missing_or_repeated_host_is_refused(probe: Probe) -> None:
    for headers in ([], [HOST, HOST], [HOST, (b"host", b"example.com")], [(b"host", b"\xff")]):
        _assert_error(asyncio_call(probe.app, headers=headers), 403, "forbidden")
    assert probe.ran == []


def test_repeated_token_is_refused(probe: Probe) -> None:
    for tokens in ([GOOD_TOKEN, GOOD_TOKEN], [GOOD_TOKEN, (GOOD_TOKEN[0], b"wrong")]):
        response = asyncio_call(probe.app, method="POST", headers=[HOST, *tokens])
        _assert_error(response, 403, "old_page", OLD_PAGE)
    assert probe.ran == []
    assert asyncio_call(probe.app, method="POST", headers=[HOST, GOOD_TOKEN]).status_code == 200


def test_one_foreign_origin_among_several_is_refused(probe: Probe) -> None:
    headers = [HOST, GOOD_TOKEN, OWN_ORIGIN, (b"origin", b"https://example.com")]
    _assert_error(asyncio_call(probe.app, headers=headers), 403, "forbidden")


def test_one_foreign_fetch_site_among_several_is_refused(probe: Probe) -> None:
    headers = [HOST, (b"sec-fetch-site", b"same-origin"), (b"sec-fetch-site", b"cross-site")]
    _assert_error(asyncio_call(probe.app, headers=headers), 403, "forbidden")


def test_websockets_are_refused(probe: Probe) -> None:
    @probe.app.websocket("/ws")
    async def ws() -> None:
        probe.ran.append("ws")

    scope = {
        "type": "websocket",
        "asgi": {"version": "3.0"},
        "scheme": "ws",
        "path": "/ws",
        "raw_path": b"/ws",
        "query_string": b"",
        "root_path": "",
        "headers": [HOST, GOOD_TOKEN],
        "subprotocols": [],
    }
    assert [m["type"] for m in _send(probe.app, scope)] == ["websocket.close"]
    assert probe.ran == []


# --- Errors all have one shape, and the guard's headers ------------------------------


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json", "/api", "/api/nothing"])
def test_unknown_routes(probe: Probe, path: str) -> None:
    _assert_error(probe.client.get(path), 404, "not_found")


def test_wrong_method(probe: Probe) -> None:
    response = probe.client.post("/")
    _assert_error(response, 405, "wrong_method")
    assert response.headers["allow"] == "GET"


def test_api_error(probe: Probe) -> None:
    _assert_error(probe.client.get("/api/raise/api"), 409, "busy", "Culler is busy.")


def test_plan_error(probe: Probe) -> None:
    _assert_error(probe.client.get("/api/raise/plan"), 409, "refused", "This plan is too old.")


@pytest.mark.parametrize("content", [b'{"count": "many"}', b"{}", b"not json", b""])
def test_invalid_body(probe: Probe, content: bytes) -> None:
    response = probe.client.post(
        "/api/body", content=content, headers={"Content-Type": "application/json"}
    )
    _assert_error(response, 422, "invalid")


def test_unexpected_error_is_logged_not_shown(
    probe: Probe, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.ERROR):
        response = probe.client.get("/api/raise/other")
    message = "Something went wrong in Culler. Try again."
    _assert_error(response, 500, "unexpected", message)
    assert "secret" not in response.text
    records = [r for r in caplog.records if r.name.startswith("culler.")]
    assert len(records) == 1
    assert records[0].exc_info is not None
    assert isinstance(records[0].exc_info[1], ValueError)


# --- The page, and what the app never does -------------------------------------------


def test_page(probe: Probe) -> None:
    response = probe.bare.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["cache-control"] == "no-store"
    _assert_safe_headers(response)
    assert f'<meta name="culler-token" content="{TOKEN}">' in response.text
    assert "<title>Culler</title>" in response.text


def test_good_responses_have_the_safe_headers(probe: Probe) -> None:
    response = probe.client.get("/api/probe")
    _assert_safe_headers(response)
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("streamed", [False, True])
def test_a_route_can_choose_its_own_caching(probe: Probe, streamed: bool) -> None:
    from fastapi import Response
    from fastapi.responses import StreamingResponse

    headers = {"Cache-Control": "private, no-cache"}

    @probe.app.get("/api/picture")
    def picture() -> Response:
        if streamed:  # as a full-size picture is answered
            return StreamingResponse(iter([b"x", b"y"]), headers=headers)
        return Response(b"x", headers=headers)

    response = probe.client.get("/api/picture")
    assert response.headers.get_list("cache-control") == ["private, no-cache"]


def test_context_is_on_the_app_and_hides_the_token(catalog: Catalog) -> None:
    ctx = make_ctx(catalog)
    assert create_app(ctx).state.ctx is ctx
    assert TOKEN not in repr(ctx)


class _Recorder(TracerProvider):
    """A telemetry provider set up by someone else, such as another library."""

    def __init__(self) -> None:
        self.used = 0

    def get_tracer(self, *args: Any, **kwargs: Any) -> Tracer:
        self.used += 1
        return NoOpTracer()


def test_no_telemetry_even_if_a_provider_is_set_up(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    provider = _Recorder()
    monkeypatch.setattr("opentelemetry.trace.get_tracer_provider", lambda: provider)
    plain = FastAPI()
    TestClient(plain).get("/")
    assert provider.used > 0  # FastAPI alone does send traces: this test can fail
    provider.used = 0
    assert client(make_ctx(catalog)).get("/").status_code == 200
    assert provider.used == 0


def test_no_telemetry_even_if_the_environment_asks(
    catalog: Catalog, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FastAPI sets up its own exporters at startup when these are set. Culler never does."""
    asked: list[str] = []

    def endpoint(signal: str) -> str | None:
        asked.append(signal)
        return None

    monkeypatch.setenv("FASTAPI_OTEL_AUTO_CONFIGURE", "true")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://127.0.0.1:9")
    monkeypatch.setattr("fastapi.telemetry._runtime._export_endpoint", endpoint)
    with TestClient(FastAPI()):  # runs startup
        pass
    assert asked  # FastAPI alone does look for where to send: this test can fail
    asked.clear()
    with client(make_ctx(catalog)) as c:
        assert c.get("/").status_code == 200
    assert asked == []
