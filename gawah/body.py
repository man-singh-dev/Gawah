"""Reads request bodies. Every endpoint uses this, so JSON has only one meaning everywhere."""

import json
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import Request
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ValidationError

from gawah.errors import ApiError

SMALL_BODY = 16 * 1024


async def read_body(request: Request, most_bytes: int) -> bytes:
    if request.headers.get("Content-Encoding", "identity") != "identity":
        raise ApiError(415, "COMPRESSED_BODY", "Send the body without compression.")
    body = bytearray()
    # Count while reading. Content-Length can be missing or wrong.
    async for chunk in request.stream():
        body += chunk
        if len(body) > most_bytes:
            raise ApiError(413, "BODY_TOO_LARGE", "The request body is too large.")
    return bytes(body)


def _refuse_repeated_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    # json keeps the last of two equal keys. Another reader of the same signed body might keep the first.
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("repeated key")
    return found


def _refuse_constant(name: str) -> None:
    raise ValueError("NaN and Infinity are not JSON")


def parse_json[Model: BaseModel](model: type[Model], body: bytes) -> Model:
    try:
        content = json.loads(
            body.decode("utf-8"),
            object_pairs_hook=_refuse_repeated_keys,
            parse_constant=_refuse_constant,
        )
    except (ValueError, RecursionError):
        # "from None", because the original error holds the whole body.
        raise ApiError(400, "INVALID_JSON", "The request body is not valid JSON.") from None
    try:
        return model.model_validate(content)
    except ValidationError as error:
        problems = [{**problem, "loc": ("body", *problem["loc"])} for problem in error.errors()]
        raise RequestValidationError(problems) from None


def json_body[Model: BaseModel](model: type[Model]) -> Callable[[Request], Awaitable[Model]]:
    """For endpoints that are not signed. Use it with Depends."""

    async def read(request: Request) -> Model:
        return parse_json(model, await read_body(request, SMALL_BODY))

    return read
