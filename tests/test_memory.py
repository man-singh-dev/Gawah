"""Memories, time phrases and citations."""

import psycopg
import pytest

from tests.conftest import Owner, SyncConnection, act_as


@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO memories (user_id, id, kind) VALUES (%s, gen_random_uuid(), 'DECISION')",
        "DELETE FROM memory_sources WHERE user_id = %s",
    ],
    ids=["new-memory", "last-source-removed"],
)
def test_witness_required(app_conn: SyncConnection, asha: Owner, statement: str) -> None:
    with pytest.raises(psycopg.errors.CheckViolation, match="no source event"):
        with app_conn.transaction():
            act_as(app_conn, asha)
            app_conn.execute(statement.encode(), (asha.user,))


def test_local_date_uses_the_event_offset(admin: SyncConnection, asha: Owner) -> None:
    """00:30 on Wednesday in India is still Tuesday in UTC. The owner's day is Wednesday."""
    row = admin.execute(
        "INSERT INTO events (user_id, captured_at, utc_offset_minutes, sequence, device_id,"
        " event_id, fingerprint, payload)"
        " VALUES (%s, '2026-12-30T00:30:00+05:30', 330, 2, %s, 'e-2', %s, 'x')"
        " RETURNING local_date::text, (captured_at AT TIME ZONE 'UTC')::date::text",
        (asha.user, asha.device, b"f"),
    ).fetchone()
    assert row == ("2026-12-30", "2026-12-29")
