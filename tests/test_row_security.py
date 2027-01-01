"""Loophole 1: a query that forgets its user filter must not show another owner's rows."""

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
    """Fails when a migration adds an owner table that the test below does not cover."""
    rows = admin.execute(
        "SELECT table_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND column_name = 'user_id'"
    )
    assert {row[0] for row in rows} == set(OWNER_TABLES)


@pytest.mark.parametrize("table", OWNER_TABLES)
def test_rls_blocks_unfiltered_query(
    app_conn: SyncConnection, asha: Owner, bilal: Owner, table: str
) -> None:
    # The mistake on purpose: no "WHERE user_id = ...".
    unfiltered = sql.SQL("SELECT user_id FROM {}").format(sql.Identifier(table))

    with app_conn.transaction():
        act_as(app_conn, bilal)
        seen = [row[0] for row in app_conn.execute(unfiltered)]
    asha_rows = seen.count(asha.user)
    assert asha_rows == 0, f"Bilal's query on {table} returned {asha_rows} of Asha's rows"
    # Bilal still sees their own row, so the test does not pass just because nothing works.
    assert seen == [bilal.user]

    # The setting ended with the transaction, so the same connection now sees nothing.
    assert app_conn.execute(unfiltered).fetchall() == []
