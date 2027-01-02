"""Memories, time phrases and citations."""

from datetime import date, timedelta

import psycopg
import pytest

from gawah.rules.memory import repeat_days
from gawah.rules.text import split_sentences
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
        ("2027-01-01T18:15:00+05:30", "today", "2027-01-01", "2027-01-01"),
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


@pytest.mark.parametrize(
    ("days_said", "proof"),
    [
        ([1, 15, 30], {1, 15, 30}),
        ([1, 15, 31], set()),
        ([5, 5, 5], set()),
        # Day 1 is too far from the others, so it is not part of the proof.
        ([1, 40, 41, 42], {40, 41, 42}),
    ],
)
def test_repeat_days(days_said: list[int], proof: set[int]) -> None:
    day_zero = date(2026, 11, 30)  # So day 1 is 1 December.
    found = repeat_days(day_zero + timedelta(days=day) for day in days_said)
    assert {(day - day_zero).days for day in found} == proof


@pytest.mark.parametrize(
    ("text", "sentences"),
    [
        ("I decided to go. Nice.", [("I decided to go.", "DECISION"), ("Nice.", None)]),
        ("I've decided to go.", [("I've decided to go.", "DECISION")]),
        ("I\u2019ll call Ravi!", [("I\u2019ll call Ravi!", "INTENTION")]),
        ("I will NOT go.", [("I will NOT go.", "INTENTION")]),
        ("I have promised Asha.", [("I have promised Asha.", "INTENTION")]),
        ("I willingly helped.", [("I willingly helped.", None)]),
        ("So I decided to go.", [("So I decided to go.", None)]),
        ("I will visit St. Mary.", [("I will visit St. Mary.", "INTENTION")]),
        ("I will call Dr. Rao.", [("I will call Dr. Rao.", "INTENTION")]),
    ],
)
def test_sentence_kinds(text: str, sentences: list[tuple[str, str | None]]) -> None:
    assert [(found.quote, found.kind) for found in split_sentences(text)] == sentences
