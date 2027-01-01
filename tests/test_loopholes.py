"""One test for each loophole in LOOPHOLES.md."""

import pytest
from psycopg import sql

from tests.conftest import OWNER_TABLES, Owner, SyncConnection, act_as, running_app


@pytest.mark.parametrize("table", OWNER_TABLES)
def test_rls_blocks_unfiltered_query(
    app_conn: SyncConnection, asha: Owner, bilal: Owner, table: str
) -> None:
    """Loophole 1: forgetting the user filter must not show someone else's rows."""
    # The mistake we are testing: no "WHERE user_id = ...".
    query_without_filter = sql.SQL("SELECT user_id FROM {}").format(sql.Identifier(table))

    with app_conn.transaction():
        act_as(app_conn, bilal)
        owners_seen = [row[0] for row in app_conn.execute(query_without_filter)]
    asha_rows = owners_seen.count(asha.user)
    assert asha_rows == 0, f"Bilal's query on {table} returned {asha_rows} of Asha's rows"
    # Bilal must still see their own row, or an empty table would pass too.
    assert owners_seen == [bilal.user]

    # The user setting ended with the transaction, so the connection is nobody again.
    assert app_conn.execute(query_without_filter).fetchall() == []


async def test_log_canary(app_connection_string: str) -> None:
    """Loophole 4: an error reply must not repeat what the user typed."""
    async with running_app(app_connection_string) as client:
        # The email is missing, so the sign-up is refused.
        reply = await client.post("/v1/signup", json={"password": "CANARY-password"})
    assert reply.status_code == 422
    assert "CANARY" not in reply.text, f"the reply repeated the password: {reply.text}"
    # The reply must still say what to fix.
    assert reply.json()["code"] == "INVALID_REQUEST"
    assert "email" in reply.json()["message"]


def test_postgres_log_settings(admin: SyncConnection) -> None:
    """Loophole 4 again: PostgreSQL's own log can repeat private text too."""
    rows = admin.execute(
        "SELECT name, setting FROM pg_settings WHERE name IN ('log_error_verbosity',"
        " 'log_min_error_statement', 'log_parameter_max_length_on_error')"
    )
    assert {row[0]: row[1] for row in rows} == {
        "log_error_verbosity": "terse",
        "log_min_error_statement": "panic",
        "log_parameter_max_length_on_error": "0",
    }
