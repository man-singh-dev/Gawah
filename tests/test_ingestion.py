"""Devices, the switch and uploads."""

from psycopg.conninfo import make_conninfo

from tests.conftest import running_app


async def test_health_when_database_is_down(app_connection_string: str) -> None:
    # Nothing listens on port 1.
    async with running_app(make_conninfo(app_connection_string, port=1)) as client:
        reply = await client.get("/health")
    assert reply.status_code == 503
    assert reply.headers["Retry-After"] == "5"
    body = reply.json()
    assert set(body) == {"code", "message", "retryable", "requestId"}
    assert (body["code"], body["retryable"]) == ("DATABASE_UNAVAILABLE", True)
