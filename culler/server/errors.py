"""Every error the server sends has one shape: {"error": {"code", "message"}}."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Final

from fastapi import FastAPI
from fastapi.exceptions import RequestValidationError
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from culler.analyze.runner import LibraryUnreachable
from culler.safety.plan import PlanError
from culler.server.jobs import JobBusy

log = logging.getLogger(__name__)

INVALID: Final = "Culler didn't understand that request."
UNEXPECTED: Final = "Something went wrong in Culler. Try again."

# Set on an exception once it is logged. Starlette raises it again after answering, and
# uvicorn would log it a second time (see `quiet` in run.py).
LOGGED: Final = "_culler_logged"

# Errors the web framework raises itself. Any other status gets `_OTHER`.
_HTTP: Final[Mapping[int, tuple[str, str]]] = {
    404: ("not_found", "Culler can't find that."),
    405: ("wrong_method", "Culler can't do that here."),
}
_OTHER: Final = ("http_error", INVALID)


class ApiError(Exception):
    """A refusal a route chose. The message is plain words for the user."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def error_response(
    status: int, code: str, message: str, headers: Mapping[str, str] | None = None
) -> JSONResponse:
    return JSONResponse({"error": {"code": code, "message": message}}, status, headers)


async def _api_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, ApiError)
    return error_response(exc.status, exc.code, exc.message)


async def _plan_error(request: Request, exc: Exception) -> JSONResponse:
    return error_response(409, "refused", str(exc))


async def _unreachable(request: Request, exc: Exception) -> JSONResponse:
    return error_response(409, "unreachable", str(exc))


async def _busy(request: Request, exc: Exception) -> JSONResponse:
    return error_response(409, "busy", str(exc))


async def _invalid(request: Request, exc: Exception) -> JSONResponse:
    return error_response(422, "invalid", INVALID)


async def _http_error(request: Request, exc: Exception) -> JSONResponse:
    assert isinstance(exc, HTTPException)
    code, message = _HTTP.get(exc.status_code, _OTHER)
    return error_response(exc.status_code, code, message, exc.headers)


async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
    log.error("%s %s failed", request.method, request.url.path, exc_info=exc)
    setattr(exc, LOGGED, True)
    return error_response(500, "unexpected", UNEXPECTED)


def install(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(PlanError, _plan_error)
    app.add_exception_handler(LibraryUnreachable, _unreachable)
    app.add_exception_handler(JobBusy, _busy)
    app.add_exception_handler(RequestValidationError, _invalid)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(Exception, _unexpected)
