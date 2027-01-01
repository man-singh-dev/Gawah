"""The health check, with the database up and down."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from psycopg.conninfo import make_conninfo

from gawah.app import create_app


@asynccontextmanager
async def running(info: str) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(info)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        yield client


async def test_health_when_database_is_up(app_info: str) -> None:
    async with running(app_info) as client:
        reply = await client.get("/health")
    assert (reply.status_code, reply.json()) == (200, {"status": "ok"})


async def test_health_when_database_is_down(app_info: str) -> None:
    # Port 1 has nothing listening.
    async with running(make_conninfo(app_info, port=1)) as client:
        reply = await client.get("/health")
    assert reply.status_code == 503
    assert reply.headers["Retry-After"] == "5"
    body = reply.json()
    assert set(body) == {"code", "message", "retryable", "requestId"}
    assert (body["code"], body["retryable"]) == ("DATABASE_UNAVAILABLE", True)


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_api_docs_are_off(app_info: str, path: str) -> None:
    async with running(app_info) as client:
        reply = await client.get(path)
    assert (reply.status_code, reply.json()["code"]) == (404, "NOT_FOUND")
