"""Health check with the database up and down."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from psycopg.conninfo import make_conninfo

from gawah.app import create_app


@asynccontextmanager
async def running_app(connection_details: str) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(connection_details)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        yield client


async def test_health_when_database_is_up(app_connection_string: str) -> None:
    async with running_app(app_connection_string) as client:
        reply = await client.get("/health")
    assert (reply.status_code, reply.json()) == (200, {"status": "ok"})


async def test_health_when_database_is_down(app_connection_string: str) -> None:
    # Nothing listens on port 1.
    async with running_app(make_conninfo(app_connection_string, port=1)) as client:
        reply = await client.get("/health")
    assert reply.status_code == 503
    assert reply.headers["Retry-After"] == "5"
    body = reply.json()
    assert set(body) == {"code", "message", "retryable", "requestId"}
    assert (body["code"], body["retryable"]) == ("DATABASE_UNAVAILABLE", True)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_api_docs_are_off(app_connection_string: str, path: str) -> None:
    async with running_app(app_connection_string) as client:
        reply = await client.get(path)
    assert (reply.status_code, reply.json()["code"]) == (404, "NOT_FOUND")
