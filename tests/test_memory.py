"""Memories, time phrases and citations."""

import psycopg
import pytest

from gawah.rules.time import find_dates, parse_time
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


@pytest.mark.parametrize(
    ("said_at", "phrase", "first", "last"),
    [
        ("2027-01-01T18:15:00+05:30", "last Tuesday", "2026-12-29", "2026-12-29"),
        ("2026-12-29T18:15:00+05:30", "last Tuesday", "2026-12-22", "2026-12-22"),
        ("2027-01-01T18:15:00+05:30", "next Friday", "2027-01-08", "2027-01-08"),
        ("2027-01-01T18:15:00+05:30", "yesterday", "2026-12-31", "2026-12-31"),
        ("2027-01-01T18:15:00+05:30", "tomorrow", "2027-01-02", "2027-01-02"),
        ("2027-01-01T18:15:00+05:30", "last week", "2026-12-21", "2026-12-27"),
        ("2027-01-01T18:15:00+05:30", "last month", "2026-12-01", "2026-12-31"),
        # Wednesday 00:30 in India is still Tuesday in UTC. The owner's own day decides.
        ("2026-12-30T00:30:00+05:30", "last Tuesday", "2026-12-29", "2026-12-29"),
        ("2026-12-29T19:00:00Z", "last Tuesday", "2026-12-22", "2026-12-22"),
    ],
)
def test_last_tuesday(said_at: str, phrase: str, first: str, last: str) -> None:
    time = parse_time(said_at)
    assert time is not None
    [(words, days)] = find_dates(f"What did I decide {phrase}?", time.date())
    assert (words, str(days.first), str(days.last)) == (phrase, first, last)
