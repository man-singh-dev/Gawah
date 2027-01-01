"""Loophole 1: forgetting the user filter must not show someone else's rows."""

import psycopg
import pytest
from psycopg import sql

from tests.conftest import Owner, SyncConnection, act_as

OWNER_TABLES = [
    "sessions",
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


def test_row_security_is_forced_on_every_owner_table(admin: SyncConnection) -> None:
    rows = admin.execute(
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace"
        " AND relrowsecurity AND relforcerowsecurity"
    )
    assert {row[0] for row in rows} == set(OWNER_TABLES)


def test_cannot_save_an_event_for_another_owner(
    app_conn: SyncConnection, asha: Owner, bilal: Owner
) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
        with app_conn.transaction():
            act_as(app_conn, bilal)
            app_conn.execute(
                "INSERT INTO events (user_id, captured_at, utc_offset_minutes, sequence, device_id,"
                " event_id, fingerprint, payload) VALUES (%s, now(), 330, 2, %s, 'e-2', %s, 'x')",
                (asha.user, asha.device, b"fingerprint"),
            )
