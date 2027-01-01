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
