"""Receiving events from a device."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, PlainValidator

from gawah import db, security
from gawah.body import parse_json
from gawah.errors import ApiError
from gawah.features.device import (
    SignedRequest,
    check_signature,
    device_transaction,
    switch_version_header,
)
from gawah.rules.event import Event, check_event, event_key, valid_event_id
from gawah.rules.text import split_sentences

MOST_BATCH_BYTES = 2 * 1024 * 1024
MOST_EVENTS = 200


def _any_string(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError("must be a string")
    return value


# Pydantic's own str refuses broken Unicode, which would fail the whole batch We want to refuse only that event.
type AnyString = Annotated[str, PlainValidator(_any_string)]


class SentEvent(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    eventId: AnyString
    sequence: int
    capturedAt: AnyString
    text: AnyString


class Batch(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    events: Annotated[list[SentEvent], Field(min_length=1)]


@dataclass(frozen=True)
class Result:
    status: str
    code: str | None = None


def rejected(code: str) -> Result:
    return Result("rejected", code)


async def _stored_fingerprints(
    conn: db.Connection, device_id: UUID, event_ids: list[str]
) -> dict[str, bytes]:
    rows = await conn.execute(
        "SELECT event_id, fingerprint FROM events WHERE device_id = %s AND event_id = ANY(%s)",
        (device_id, event_ids),
    )
    return {event_id: fingerprint for event_id, fingerprint in await rows.fetchall()}


async def _erased_ids(conn: db.Connection, device_id: UUID, event_ids: list[str]) -> set[str]:
    by_key = {event_key(event_id): event_id for event_id in event_ids}
    rows = await conn.execute(
        "SELECT key_hash FROM erased_event_keys WHERE device_id = %s AND key_hash = ANY(%s)",
        (device_id, list(by_key)),
    )
    return {by_key[key] for (key,) in await rows.fetchall()}


async def _captured_before_erase(conn: db.Connection, events: list[Event]) -> set[Event]:
    """Erasing everything also deletes the devices and the hashes of erased IDs. The time of
    the erase is all we have left to recognise old words sent by a new device."""
    row = await (await conn.execute("SELECT erased_until FROM owner_state")).fetchone()
    erased_until = row[0] if row else None
    if erased_until is None:
        return set()
    return {event for event in events if event.captured_at <= erased_until}


async def _captured_while_off(
    conn: db.Connection, device_id: UUID, events: list[Event]
) -> set[Event]:
    """This device's last switch report at or before the capture time decides.

    With no such report, the event is older than the device. Then none of the owner's
    other devices may have been off, or a new device could send what an old one must not.
    """
    rows = await conn.execute(
        "SELECT place FROM unnest(%s::timestamptz[]) WITH ORDINALITY AS sent(captured_at, place)"
        " LEFT JOIN LATERAL (SELECT switch_on FROM switch_reports"
        "  WHERE device_id = %s AND reported_at <= sent.captured_at"
        "  ORDER BY version DESC LIMIT 1) AS this_device ON true"
        " WHERE NOT this_device.switch_on OR (this_device.switch_on IS NULL AND EXISTS ("
        "  SELECT 1 FROM devices CROSS JOIN LATERAL (SELECT switch_on FROM switch_reports"
        "   WHERE device_id = devices.id AND reported_at <= sent.captured_at"
        "   ORDER BY version DESC LIMIT 1) AS other_device"
        "  WHERE NOT other_device.switch_on))",
        ([event.captured_at for event in events], device_id),
    )
    return {events[place - 1] for (place,) in await rows.fetchall()}


async def _save_phrases(conn: db.Connection, user_id: UUID, texts: dict[int, str]) -> None:
    phrases = [
        (event_pk, place, sentence)
        for event_pk, text in sorted(texts.items())
        for place, sentence in enumerate(split_sentences(text))
    ]
    await conn.execute(
        "INSERT INTO event_phrases (user_id, event_pk, place, normalised, normalised_hash)"
        " SELECT %s::uuid, sent.*"
        " FROM unnest(%s::bigint[], %s::int[], %s::text[], %s::bytea[]) AS sent",
        (
            user_id,
            [event_pk for event_pk, _, _ in phrases],
            [place for _, place, _ in phrases],
            [sentence.normalised for _, _, sentence in phrases],
            [sentence.normalised_hash for _, _, sentence in phrases],
        ),
    )


async def _insert_events(
    conn: db.Connection, signed: SignedRequest, events: list[Event]
) -> set[str]:
    """Returns the IDs that were new. Another upload may have stored the rest a moment ago."""
    # Sorted, so two identical batches wait for each other instead of deadlocking.
    events = sorted(events, key=lambda event: event.event_id)
    rows = await conn.execute(
        "INSERT INTO events (user_id, device_id, event_id, sequence, captured_at,"
        " utc_offset_minutes, fingerprint, payload)"
        " SELECT %s::uuid, %s::uuid, sent.* FROM unnest(%s::text[], %s::bigint[],"
        " %s::timestamptz[], %s::smallint[], %s::bytea[], %s::text[]) AS sent"
        " ON CONFLICT DO NOTHING RETURNING event_id, id",
        (
            signed.user_id,
            signed.device_id,
            [event.event_id for event in events],
            [event.sequence for event in events],
            [event.captured_at for event in events],
            [event.offset_minutes for event in events],
            [event.fingerprint for event in events],
            [event.text for event in events],
        ),
    )
    stored = {event_id: event_pk for event_id, event_pk in await rows.fetchall()}
    await conn.execute(
        "INSERT INTO derive_tasks (user_id, event_pk) SELECT %s::uuid, unnest(%s::bigint[])",
        (signed.user_id, sorted(stored.values())),
    )
    await _save_phrases(
        conn, signed.user_id, {stored[e.event_id]: e.text for e in events if e.event_id in stored}
    )
    return set(stored)


async def _save_conflicts(
    conn: db.Connection, signed: SignedRequest, conflicts: set[tuple[str, bytes]], now: datetime
) -> None:
    for event_id, fingerprint in sorted(conflicts):
        await conn.execute(
            "INSERT INTO event_conflicts (user_id, device_id, event_id, fingerprint, seen_at)"
            " VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (signed.user_id, signed.device_id, event_id, fingerprint, now),
        )


async def final_check(conn: db.Connection, erase_epoch: int) -> None:
    """Did an erase start while we were writing? It raises the epoch before it waits for our lock."""
    await db.check_erase_epoch(conn, erase_epoch)


async def store_batch(
    pool: db.Pool, signed: SignedRequest, checked: list[Event | str], now: datetime
) -> tuple[list[Result], int]:
    """One transaction for the whole batch. Returns a result per event and the switch version."""
    async with device_transaction(pool, signed, alone=False) as (conn, switch):
        if not switch.is_on:
            raise ApiError(
                409,
                "DEVICE_SWITCH_OFF",
                "The device is switched off.",
                headers=switch_version_header(switch.version),
            )
        events = [event for event in checked if isinstance(event, Event)]
        fingerprints = await _stored_fingerprints(
            conn, signed.device_id, [event.event_id for event in events]
        )
        unseen = [event for event in events if event.event_id not in fingerprints]
        erased = await _erased_ids(conn, signed.device_id, [event.event_id for event in unseen])
        before_erase = await _captured_before_erase(conn, unseen)
        while_off = await _captured_while_off(conn, signed.device_id, unseen)
        new: dict[str, Event] = {}
        for event in unseen:
            if event.event_id not in erased and event not in before_erase | while_off:
                new.setdefault(event.event_id, event)  # The first version wins.
        stored = await _insert_events(conn, signed, list(new.values()))
        # Includes what another upload stored while we waited for it.
        fingerprints |= await _stored_fingerprints(conn, signed.device_id, list(new))

        results: list[Result] = []
        conflicts: set[tuple[str, bytes]] = set()
        for item in checked:
            if isinstance(item, str):
                results.append(rejected(item))
            elif new.get(item.event_id) is item and item.event_id in stored:
                results.append(Result("stored"))
            elif item.event_id in erased:
                results.append(Result("erased"))
            elif item in before_erase:
                results.append(rejected("CAPTURED_BEFORE_ERASE"))
            elif item in while_off:
                results.append(rejected("CAPTURED_WHILE_OFF"))
            elif item.fingerprint == fingerprints[item.event_id]:
                results.append(Result("duplicate"))
            else:
                conflicts.add((item.event_id, item.fingerprint))
                results.append(Result("conflict"))
        await _save_conflicts(conn, signed, conflicts, now)
        await final_check(conn, signed.erase_epoch)
    return results, switch.version


def routes(pool: db.Pool, master_key: str) -> APIRouter:
    router = APIRouter(prefix="/v1")
    # Fewer than the pool has, so uploads always leave connections for login and erase.
    turns = security.Turns(at_once=6, wait_seconds=5)

    @router.post("/events:batch")
    async def receive_events(request: Request) -> JSONResponse:
        now = datetime.now(UTC)
        signed = await check_signature(pool, master_key, request, MOST_BATCH_BYTES, now)
        sent = parse_json(Batch, signed.body).events
        if len(sent) > MOST_EVENTS:
            raise ApiError(413, "TOO_MANY_EVENTS", f"Send at most {MOST_EVENTS} events at once.")
        checked = [
            check_event(event.eventId, event.sequence, event.capturedAt, event.text, now)
            for event in sent
        ]
        async with turns.take():
            results, switch_version = await db.retry_deadlocks(
                lambda: store_batch(pool, signed, checked, now)
            )
        replies: list[dict[str, Any]] = []
        for event, result in zip(sent, results, strict=True):
            # A badly formed ID could be any text, so we do not send it back.
            reply = {
                "eventId": event.eventId if valid_event_id(event.eventId) else None,
                "status": result.status,
            }
            replies.append(reply if result.code is None else reply | {"code": result.code})
        all_rejected = all(result.status == "rejected" for result in results)
        return JSONResponse(
            status_code=422 if all_rejected else 200,
            content={"results": replies, "switchVersion": switch_version},
        )

    return router
