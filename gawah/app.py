"""Builds the web application."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI

from gawah import db, errors

log = logging.getLogger("gawah")

HEALTH_TIMEOUT_SECONDS = 3


def create_app(connection_details: str | None = None) -> FastAPI:
    pool = db.create_pool(
        connection_details or db.connection_string("app", db.read_secret("app_password"))
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Do not wait here. The app should start even if the database is down, and say so.
        await pool.open(wait=False)
        try:
            yield
        finally:
            await pool.close()

    # No public API docs: this turns off /docs, /redoc and /openapi.json.
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    errors.install(app)

    @app.get("/health")
    async def health() -> dict[str, str]:
        try:
            async with asyncio.timeout(HEALTH_TIMEOUT_SECONDS), pool.connection() as conn:
                await conn.execute("SELECT 1")
        except (psycopg.OperationalError, TimeoutError) as error:
            log.warning("health check failed: %s", type(error).__name__)
            raise errors.ApiError(
                503,
                "DATABASE_UNAVAILABLE",
                "The service is temporarily unavailable.",
                retryable=True,
                retry_after=5,
            ) from None
        return {"status": "ok"}

    return app
