"""Builds the web application."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import psycopg
from fastapi import FastAPI

from gawah import db, errors, security, web
from gawah.features import account, audit, capture, device, erase, export, recall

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
    passwords = security.Passwords()
    app.include_router(account.routes(pool, passwords))
    master_key = db.read_secret("device_master_key")
    app.include_router(device.routes(pool, master_key))
    app.include_router(capture.routes(pool, master_key))
    app.include_router(recall.routes(pool))
    app.include_router(erase.routes(pool, db.read_secret("audit_key"), passwords))
    app.include_router(audit.routes(pool))
    app.include_router(export.routes(pool))

    @app.get("/health")
    async def health() -> dict[str, str]:
        try:
            async with asyncio.timeout(HEALTH_TIMEOUT_SECONDS), pool.connection() as conn:
                await conn.execute("SELECT 1")
        except (psycopg.OperationalError, TimeoutError) as error:
            log.warning("health check failed: %s", type(error).__name__)
            raise errors.database_unavailable() from None
        return {"status": "ok"}

    web.install(app)
    return app
