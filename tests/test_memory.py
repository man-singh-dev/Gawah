"""Memories, time phrases and citations."""

from datetime import UTC, date, datetime, timedelta
from itertools import permutations
from uuid import UUID

import psycopg
import pytest

from gawah import db
from gawah.features import account, capture, device
from gawah.features.memory import derive_waiting
from gawah.rules.event import check_event
from gawah.rules.memory import repeat_days
from gawah.rules.question import Question, understand
from gawah.rules.text import split_sentences
from gawah.rules.time import DateRange, check_time, find_dates, parse_time
from tests.conftest import (
    Owner,
    SyncConnection,
    act_as,
    make_event,
    new_email,
    register_device,
    running_app,
    sign_up,
)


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


async def new_device(pool: db.Pool, admin: SyncConnection) -> device.SignedRequest:
    """An owner with a device that is on. Skips the slow password hash."""
    now, email = datetime.now(UTC), new_email()
    await account.create_account(pool, email, "not a real hash", now)
    row = admin.execute("SELECT id FROM users WHERE email = %s", (email,)).fetchone()
    assert row is not None
    device_id = await device.register(pool, account.SignedInOwner(row[0], 0, b""), now)
    signed = device.SignedRequest(row[0], device_id, 1, 0, b"")
    await device.change_switch(pool, signed, device.SwitchChange(state="on", version=0), now)
    return signed


def saved_memories(admin: SyncConnection, owner: UUID) -> dict[UUID, tuple[str, set[str]]]:
    rows = admin.execute(
        "SELECT memories.id, kind, array_agg(event_id || ':' || place) FROM memories"
        " JOIN memory_sources ON memory_id = memories.id JOIN events ON events.id = event_pk"
        " WHERE memories.user_id = %s GROUP BY memories.id, kind",
        (owner,),
    )
    return {memory: (kind, set(sources)) for memory, kind, sources in rows}


async def test_late_event(pool: db.Pool, admin: SyncConnection) -> None:
    now = datetime.now(UTC)
    said = {
        "day-1": "I should drink more water.",
        "day-15": "i should drink more WATER",
        "day-30": "I should drink more water!",
        "day-16": "I decided to go. I should drink more water.",
    }
    events = [
        check_event(name, 1, f"2025-12-{int(name[4:]):02}T10:00:00+05:30", text, now)
        for name, text in said.items()
    ]
    expected = [
        ("DECISION", {"day-16:0"}),
        ("REPEAT", {"day-1:0", "day-15:0", "day-16:1", "day-30:0"}),
    ]
    for arrival_order in permutations(events):
        signed = await new_device(pool, admin)
        for event in arrival_order:
            await capture.store_batch(pool, signed, [event], now)
            assert await derive_waiting(pool, signed.user_id, 0) is False
        found = saved_memories(admin, signed.user_id)
        assert sorted(found.values(), key=lambda memory: memory[0]) == expected

    # Building everything again keeps the same IDs, and the citations that point to them.
    with admin.transaction():
        admin.execute(
            "WITH answer AS (INSERT INTO answers (user_id, id, question, asked_at,"
            " utc_offset_minutes, status, more_found, still_building)"
            " VALUES (%s, gen_random_uuid(), 'x', now(), 330, 'ANSWERED', false, false)"
            " RETURNING user_id, id) INSERT INTO answer_citations"
            " SELECT user_id, answer.id, memory_id, event_pk"
            " FROM answer JOIN memory_sources USING (user_id)",
            (signed.user_id,),
        )
        admin.execute(
            "INSERT INTO derive_tasks SELECT user_id, id FROM events WHERE user_id = %s",
            (signed.user_id,),
        )
    await derive_waiting(pool, signed.user_id, 0)
    assert saved_memories(admin, signed.user_id) == found
    citations = admin.execute(
        "SELECT count(*) FROM answer_citations WHERE user_id = %s", (signed.user_id,)
    ).fetchone()
    assert citations == (5,)


TUESDAY = DateRange(date(2026, 12, 29), date(2026, 12, 29))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("What did I decide last Tuesday?", Question("DECISION", TUESDAY, [])),
        ("What did I decide about Pune last Tuesday?", Question("DECISION", TUESDAY, ["pune"])),
        ("What did I promise Ravi?", Question("INTENTION", None, ["ravi"])),
        ("What do I keep saying?", Question("REPEAT", None, [])),
        ("Did I promise to decide?", Question("INTENTION", None, ["decide"])),
        ("Anything about the camera", Question(None, None, ["camera"])),
        ("last Tuesday", Question(None, TUESDAY, [])),
        ("What did I decide?", Question("DECISION", None, [])),
        # Nothing to search for, or two dates to choose from.
        ("What did I say?", None),
        ("?!", None),
        ("What did I decide yesterday or last week?", None),
    ],
)
def test_question_parts(text: str, expected: Question | None) -> None:
    assert understand(text, date(2027, 1, 1)) == expected


@pytest.mark.parametrize(
    ("asked_at", "problem"),
    [
        ("0001-01-01T00:00:00+05:30", "TIME_OUT_OF_RANGE"),
        ("9999-12-31T23:59:59+05:30", "TIME_OUT_OF_RANGE"),
        ("1999-12-31T23:59:59+05:30", "TIME_OUT_OF_RANGE"),
        ("2027-01-01T18:20:01+05:30", "TIME_OUT_OF_RANGE"),
        ("2027-01-01T18:15:00", "INVALID_TIME"),
        # The edges that are allowed must not crash the date phrases.
        ("2000-01-01T00:00:00+05:30", None),
        ("2027-01-01T18:20:00+05:30", None),
    ],
)
def test_asked_at_limits(asked_at: str, problem: str | None) -> None:
    now = datetime.fromisoformat("2027-01-01T18:15:00+05:30")
    time = check_time(asked_at, now)
    if problem is not None:
        assert time == problem
        return
    assert isinstance(time, datetime)
    for phrase in ("yesterday", "last month", "tomorrow", "next Friday"):
        assert len(find_dates(phrase, time.date())) == 1


async def test_answers_have_witnesses(app_connection_string: str, admin: SyncConnection) -> None:
    said_by_asha = {
        "2025-12-30T18:20:00+05:30": "I decided to take the Pune job. Nice day.",
        "2025-12-31T09:00:00+05:30": "Yesterday was long. I decided yesterday to sell the bike.",
        "2025-12-22T09:00:00+05:30": "I\u2019ll call Ravi about the flat.",
        "2025-12-03T09:00:00+05:30": "I should drink more water.",
        "2025-12-15T09:00:00+05:30": "I should drink more water.",
        "2025-12-29T09:00:00+05:30": "I should drink more water!",
    }
    pune, bike = "I decided to take the Pune job.", "I decided yesterday to sell the bike."
    ravi, water = "I\u2019ll call Ravi about the flat.", "I should drink more water."
    # Asked on Friday 2 January 2026, so last Tuesday is 30 December.
    questions = {
        "What did I decide last Tuesday?": {(pune, "SAID"), (bike, "REFERS_TO")},
        "What did I decide about the jobs?": {(pune, None)},
        "What did I decide?": {(pune, None), (bike, None)},
        "What did I promise Ravi?": {(ravi, None)},
        "What do I keep saying?": {(water, None), (water[:-1] + "!", None)},
        # Every word must match: Goa is not Pune, and one of two words is not enough.
        "What did I decide about Goa?": set(),
        "What did I decide about the Pune flat?": set(),
        # Only Bilal spoke about a camera.
        "Anything about the camera?": set(),
    }
    async with running_app(app_connection_string) as client:
        asha, bilal = [await sign_up(client, new_email()) for _ in range(2)]
        for owner, words in (
            (asha, said_by_asha),
            (bilal, {"2025-12-30T10:00:00+05:30": "I decided to lend Ravi the camera."}),
        ):
            wearable = await register_device(client, owner)
            await wearable.switch("on", 0)
            await wearable.upload(
                *(
                    make_event(f"e-{place}", capturedAt=time, text=text)
                    for place, (time, text) in enumerate(words.items())
                )
            )

        async def ask(text: str, asked_at: str = "2026-01-02T18:15:00+05:30") -> dict[str, object]:
            reply = await client.post(
                "/v1/questions", json={"text": text, "askedAt": asked_at}, headers=asha
            )
            body: dict[str, object] = reply.json()
            return body

        for text, expected in questions.items():
            reply = await ask(text)
            citations = reply["citations"]
            assert isinstance(citations, list)
            assert {(each["quote"], each["matchedOn"]) for each in citations} == expected, text
            assert reply["status"] == ("ANSWERED" if expected else "NO_SUPPORT")
            # Opened again later, it is written again and comes out the same.
            again = await client.get(f"/v1/questions/{reply['questionId']}", headers=asha)
            assert again.json() == reply
            for quote, _ in expected - {(water, None)}:
                assert quote in str(reply["answer"])
        assert (await ask("What did I decide last Tuesday?"))["interpretedRange"] == {
            "from": "2025-12-30",
            "to": "2025-12-30",
        }
        assert (await ask("What did I say?"))["status"] == "NEEDS_DETAIL"

        # The timeline goes by capture time, not by arrival.
        events = (await client.get("/v1/events", headers=asha)).json()["events"]
        newest_first = sorted(said_by_asha, reverse=True)
        assert [event["capturedAt"] for event in events] == newest_first
        older = await client.get(f"/v1/events?before={events[2]['eventId']}", headers=asha)
        assert older.json()["events"] == events[3:]
        assert (await ask("yesterday", "0001-01-01T00:00:00+05:30"))["code"] == "TIME_OUT_OF_RANGE"
    # The quotes are not saved with the answer.
    assert "Pune job" not in str(admin.execute("SELECT answers::text FROM answers").fetchall())
