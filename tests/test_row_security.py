"""Loophole 1: forgetting the user filter must not show someone else's rows."""

import pytest
from psycopg import sql

from tests.conftest import Owner, SyncConnection, act_as

OWNER_TABLES = [
    "owner_state",
    "devices",
    "events",
    "memories",
    "memory_sources",
    "answers",
    "answer_citations",
    "entity_links",
    "erase_audit",
]


def test_owner_table_list_is_complete(admin: SyncConnection) -> None:
    """Reminds us to add new owner tables to the list above."""
    rows = admin.execute(
        "SELECT table_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND column_name = 'user_id'"
    )
    assert {row[0] for row in rows} == set(OWNER_TABLES)


@pytest.mark.parametrize("table", OWNER_TABLES)
def test_rls_blocks_unfiltered_query(
    app_conn: SyncConnection, asha: Owner, bilal: Owner, table: str
) -> None:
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
