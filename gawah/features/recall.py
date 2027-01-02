"""Answering a question from the owner's own memories."""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from gawah import db, security
from gawah.body import json_body
from gawah.errors import ApiError
from gawah.features.account import SignedInOwner, require_owner
from gawah.features.memory import derive_waiting
from gawah.rules import answer
from gawah.rules.question import Question, understand
from gawah.rules.text import split_sentences
from gawah.rules.time import check_time

MOST_MEMORIES = 20
# "Last month" can point 62 days back and "next Friday" 7 days ahead. Words said
# further away than this cannot talk about the days in the question.
DAYS_BACK, DAYS_AHEAD = timedelta(days=62), timedelta(days=7)


def _no_nul(text: str) -> str:
    if "\0" in text:
        raise ValueError("PostgreSQL cannot store NUL")
    return text


class Ask(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    text: Annotated[str, Field(max_length=1000), AfterValidator(_no_nul)]
    askedAt: str


@dataclass(frozen=True)
class SavedAnswer:
    id: UUID
    question: str
    asked_at: datetime  # With the offset the owner was in.
    status: str
    more_found: bool
    still_building: bool


async def _find_memories(conn: db.Connection, question: Question) -> tuple[list[UUID], bool]:
    """The newest memories that match, and whether there are more. Row-level security keeps
    this to the owner's own rows."""
    days, words = question.days, " ".join(question.words)
    found: list[UUID] = []
    # A named cursor reads a few rows at a time, so we can stop early.
    async with conn.cursor(name="matching_memories") as rows:
        await rows.execute(
            "SELECT memories.id, payload, memory_sources.place, local_date FROM memories"
            " JOIN memory_sources ON memory_sources.user_id = memories.user_id"
            "  AND memory_id = memories.id"
            " JOIN events ON events.user_id = memories.user_id AND events.id = event_pk"
            " JOIN event_phrases ON event_phrases.user_id = memories.user_id"
            "  AND event_phrases.event_pk = events.id"
            "  AND event_phrases.place = memory_sources.place"
            " WHERE (%(kind)s::text IS NULL OR kind = %(kind)s)"
            # plainto_tsquery joins the words with AND, so every one must match.
            " AND (%(words)s = '' OR"
            "  to_tsvector('english', normalised) @@ plainto_tsquery('english', %(words)s))"
            " AND (%(first)s::date IS NULL OR local_date BETWEEN %(first)s AND %(last)s)"
            " ORDER BY captured_at DESC, device_id, sequence DESC, event_id DESC, memories.id",
            {
                "kind": question.kind,
                "words": words,
                "first": days and days.first - DAYS_AHEAD,
                "last": days and days.last + DAYS_BACK,
            },
        )
        async for memory, payload, place, said_on in rows:
            if memory in found:
                continue
            quote = split_sentences(payload)[place].quote
            if days and answer.matched_on(quote, said_on, days) is None:
                continue
            if len(found) == MOST_MEMORIES:
                return found, True
            found.append(memory)
    return found, False


async def _load_witnesses(conn: db.Connection, answer_id: UUID) -> list[answer.Witness]:
    rows = await conn.execute(
        "SELECT memories.id, kind, public_id, captured_at, utc_offset_minutes, local_date,"
        " payload, place FROM answer_citations"
        " JOIN memory_sources USING (user_id, memory_id, event_pk)"
        " JOIN memories ON memories.user_id = memory_sources.user_id AND memories.id = memory_id"
        " JOIN events ON events.user_id = memory_sources.user_id AND events.id = event_pk"
        " WHERE answer_id = %s"
        " ORDER BY captured_at DESC, device_id, sequence DESC, event_id DESC, memories.id",
        (answer_id,),
    )
    return [
        answer.Witness(
            memory,
            kind,
            event_id,
            captured_at.astimezone(timezone(timedelta(minutes=offset))),
            said_on,
            split_sentences(payload)[place].quote,
        )
        for memory, kind, event_id, captured_at, offset, said_on, payload, place
        in await rows.fetchall()
    ]


def _reply(saved: SavedAnswer, witnesses: list[answer.Witness]) -> dict[str, object]:
    question = understand(saved.question, saved.asked_at.date())
    days = question.days if question else None
    status = saved.status
    if status == "NEEDS_DETAIL":
        text = answer.NEEDS_DETAIL
    elif status == "NO_SUPPORT":
        text = answer.NO_SUPPORT
    elif witnesses:
        text = answer.write_answer(witnesses, days)
    else:
        status, text = "EVIDENCE_ERASED", answer.ERASED
    return {
        "questionId": str(saved.id),
        "question": saved.question,
        "askedAt": saved.asked_at.isoformat(),
        "status": status,
        "interpretedRange": days and {"from": str(days.first), "to": str(days.last)},
        "answer": text,
        "citations": [
            {
                "memoryId": str(witness.memory_id),
                "eventId": str(witness.event_id),
                "kind": witness.kind,
                "capturedAt": witness.captured_at.isoformat(),
                "quote": witness.quote,
                "matchedOn": days and answer.matched_on(witness.quote, witness.said_on, days),
            }
            for witness in witnesses
        ],
        "moreFound": saved.more_found,
        "mayBeIncomplete": saved.still_building,
    }


async def ask(
    pool: db.Pool, owner: SignedInOwner, text: str, asked_at: datetime
) -> dict[str, object]:
    question = understand(text, asked_at.date())
    # Recent events may still be waiting for the worker.
    still_building = await derive_waiting(pool, owner.user_id, owner.erase_epoch)
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        memories, more_found = await _find_memories(conn, question) if question else ([], False)
        status = "NEEDS_DETAIL" if question is None else "ANSWERED" if memories else "NO_SUPPORT"
        saved = SavedAnswer(uuid4(), text, asked_at, status, more_found, still_building)
        offset = asked_at.utcoffset() or timedelta()
        await conn.execute(
            "INSERT INTO answers (user_id, id, question, asked_at, utc_offset_minutes, status,"
            " more_found, still_building) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                owner.user_id,
                saved.id,
                text,
                asked_at,
                offset // timedelta(minutes=1),
                status,
                more_found,
                still_building,
            ),
        )
        # A repeat is proved by all its days together, so we cite every source of a memory.
        await conn.execute(
            "INSERT INTO answer_citations (user_id, answer_id, memory_id, event_pk)"
            " SELECT user_id, %s, memory_id, event_pk FROM memory_sources"
            " WHERE memory_id = ANY(%s) ORDER BY memory_id, event_pk",
            (saved.id, memories),
        )
        witnesses = await _load_witnesses(conn, saved.id)
    return _reply(saved, witnesses)


def routes(pool: db.Pool) -> APIRouter:
    router = APIRouter(prefix="/v1/questions")
    signed_in_owner = require_owner(pool)
    turns = security.Turns(at_once=3, wait_seconds=5)

    @router.post("")
    async def ask_question(
        owner: SignedInOwner = Depends(signed_in_owner), body: Ask = Depends(json_body(Ask))
    ) -> dict[str, object]:
        asked_at = check_time(body.askedAt, datetime.now(UTC))
        if isinstance(asked_at, str):
            raise ApiError(422, asked_at, "Check these fields: askedAt.")
        async with turns.take():
            return await ask(pool, owner, body.text, asked_at)

    return router
