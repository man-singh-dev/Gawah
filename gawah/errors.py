"""Every error leaves here in the same shape: code, message, retryable, requestId."""

import logging
import uuid

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

log = logging.getLogger("gawah")


class ApiError(Exception):
    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        retry_after: int | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(code)
        self.status = status
        self.code = code
        self.message = message
        self.retryable = retryable
        # The body has one fixed shape, so anything extra travels in a header.
        self.headers = dict(headers or {})
        if retry_after is not None:
            self.headers["Retry-After"] = str(retry_after)


def database_unavailable() -> ApiError:
    return ApiError(
        503,
        "DATABASE_UNAVAILABLE",
        "The service is temporarily unavailable.",
        retryable=True,
        retry_after=5,
    )


def error_response(error: ApiError, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=error.status,
        headers=error.headers,
        content={
            "code": error.code,
            "message": error.message,
            "retryable": error.retryable,
            "requestId": request_id,
        },
    )


class ErrorBoundary:
    """Gives each request an ID and catches whatever nobody else caught.

    Uvicorn would log the full traceback, and a database error in there can contain
    the owner's words. So we log only the type of error.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request_id = str(uuid.uuid4())
        scope.setdefault("state", {})["request_id"] = request_id
        reply_started = False

        async def send_and_remember(message: Message) -> None:
            nonlocal reply_started
            reply_started = reply_started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, send_and_remember)
        except Exception as error:
            log.error("unexpected %s, request %s", type(error).__name__, request_id)
            if not reply_started:
                failure = ApiError(500, "INTERNAL_ERROR", "Something went wrong.", retryable=True)
                await error_response(failure, request_id)(scope, receive, send)


async def _api_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ApiError)
    return error_response(error, request.state.request_id)


async def _invalid_request(request: Request, error: Exception) -> JSONResponse:
    """FastAPI's own reply repeats the input, such as a password. This one only names our fields."""
    assert isinstance(error, RequestValidationError)
    fields: set[str] = set()
    message = "The request body must be a JSON object."
    for problem in error.errors():
        if problem["type"] == "extra_forbidden":
            # The sender chose this name, so it could be private text too.
            fields.add("an unknown field")
        elif len(problem["loc"]) > 1:
            # The first part only says "body".
            fields.add(".".join(str(part) for part in problem["loc"][1:]))
    if fields:
        message = f"Check these fields: {', '.join(sorted(fields))}."
    return error_response(ApiError(422, "INVALID_REQUEST", message), request.state.request_id)


async def _database_error(request: Request, error: Exception) -> JSONResponse:
    # Only the type. The message can contain row values.
    log.warning("database problem: %s", type(error).__name__)
    return error_response(database_unavailable(), request.state.request_id)


async def _http_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)
    names = {404: ("NOT_FOUND", "Not found."), 405: ("METHOD_NOT_ALLOWED", "Method not allowed.")}
    code, message = names.get(error.status_code, ("REQUEST_FAILED", "The request failed."))
    return error_response(ApiError(error.status_code, code, message), request.state.request_id)


def install(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error)
    app.add_exception_handler(HTTPException, _http_error)
    app.add_exception_handler(RequestValidationError, _invalid_request)
    # Connection lost, no free connection or a lock wait that took too long.
    app.add_exception_handler(psycopg.OperationalError, _database_error)
    app.add_middleware(ErrorBoundary)
