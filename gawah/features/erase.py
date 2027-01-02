"""Erasing one event, and erasing everything."""

from datetime import UTC, datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from gawah import db, security
from gawah.body import json_body
from gawah.errors import ApiError
from gawah.features import audit, export
from gawah.features.account import SignedInOwner, require_owner
from gawah.features.memory import update_repeats
from gawah.rules.event import event_key
from gawah.rules.memory import can_repeat


# Long enough for running uploads and answers to finish.
ERASE_WAIT_SECONDS = 30


def _uuid(value: object) -> UUID:
    if not isinstance(value, str):
        raise ValueError("must be a string")
    return UUID(value)


class EraseEverything(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    requestId: Annotated[UUID, BeforeValidator(_uuid)]
    password: Annotated[str, Field(max_length=128)]


async def erase_event(
    pool: db.Pool, audit_key: str, owner: SignedInOwner, event_id: UUID, now: datetime
) -> None:
    """Removes the event and everything that depends on it, all in one transaction."""
    # Alone: no upload, question or worker may use this event while it goes.
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch, alone=True) as conn:
        found = await (
            await conn.execute(
                "SELECT id, device_id, event_id, record_no FROM events WHERE public_id = %s",
                (event_id,),
            )
        ).fetchone()
        if found is None:
            raise ApiError(404, "NOT_FOUND", "Not found.")
        event_pk, device_id, device_event_id, record_no = found
        sentences = await (
            await conn.execute(
                "SELECT DISTINCT normalised_hash, normalised FROM event_phrases WHERE event_pk = %s",
                (event_pk,),
            )
        ).fetchall()
        rows = await conn.execute(
            "SELECT memory_id FROM memory_sources WHERE event_pk = %s", (event_pk,)
        )
        affected = [memory for (memory,) in await rows.fetchall()]
        # Decisions and intentions have only this one source, so they go too.
        await conn.execute(
            "DELETE FROM memories WHERE id = ANY(%s) AND kind <> 'REPEAT'", (affected,)
        )
        # Takes its sentences, sources and citations with it, through the foreign keys.
        await conn.execute("DELETE FROM events WHERE id = %s", (event_pk,))
        await export.forget_event(conn, record_no)
        # A repeat may still be true on the days that are left, or not any more.
        await update_repeats(
            conn, owner.user_id, sorted(found for found, text in sentences if can_repeat(text))
        )
        await conn.execute(
            "INSERT INTO erased_event_keys (user_id, device_id, key_hash) VALUES (%s, %s, %s)",
            (owner.user_id, device_id, event_key(device_event_id)),
        )
        kept = await (
            await conn.execute("SELECT count(*) FROM memories WHERE id = ANY(%s)", (affected,))
        ).fetchone()
        assert kept is not None
        counts = audit.Counts(events=1, memories=len(affected) - kept[0])
        entry = await audit.add_entry(conn, audit_key, owner.user_id, counts, now)
    await audit.write_code(entry)


async def request_erase(pool: db.Pool, owner_id: UUID, request_id: UUID, now: datetime) -> None:
    """Saved at once, before we wait for anybody. From here every running upload is refused."""
    async with db.erase_transaction(pool, owner_id, alone=False) as conn:
        new = await conn.execute(
            "INSERT INTO erase_requests (user_id, request_id, requested_at) VALUES (%s, %s, %s)"
            " ON CONFLICT DO NOTHING",
            (owner_id, request_id, now),
        )
        if new.rowcount == 1:
            await conn.execute("UPDATE owner_state SET erase_epoch = erase_epoch + 1")
            await conn.execute(
                "UPDATE devices SET revoked_at = %s WHERE revoked_at IS NULL", (now,)
            )


async def _count_rows(conn: db.Connection) -> audit.Counts:
    row = await (
        await conn.execute(
            "SELECT (SELECT count(*) FROM events), (SELECT count(*) FROM memories),"
            " (SELECT count(*) FROM devices), (SELECT count(*) FROM answers),"
            " (SELECT count(*) FROM entity_links)"
        )
    ).fetchone()
    assert row is not None
    return audit.Counts(*row)


async def finish_erase(
    pool: db.Pool, audit_key: str, owner_id: UUID, request_id: UUID, now: datetime
) -> None:
    """Deletes everything except the account, its sessions and the record of the erase."""
    async with db.erase_transaction(
        pool, owner_id, alone=True, wait_seconds=ERASE_WAIT_SECONDS
    ) as conn:
        # Ask again now that we have the lock. Another copy of this request may have
        # finished while we waited, and the lock alone would let us run it a second time.
        unfinished = await conn.execute(
            "SELECT 1 FROM erase_requests WHERE request_id = %s AND finished_at IS NULL",
            (request_id,),
        )
        if await unfinished.fetchone() is None:
            return
        counts = await _count_rows(conn)
        entities = await (
            await conn.execute("SELECT DISTINCT entity_id FROM entity_links")
        ).fetchall()
        # No WHERE: row-level security limits these to this owner. The foreign keys
        # delete the sentences, sources, citations, tasks, switch history and export files.
        await conn.execute("DELETE FROM export_jobs")
        await conn.execute("DELETE FROM answers")
        await conn.execute("DELETE FROM memories")
        await conn.execute("DELETE FROM events")
        await conn.execute("DELETE FROM devices")
        await conn.execute("SELECT gc_entities(%s)", ([entity for (entity,) in entities],))
        await conn.execute(
            "UPDATE owner_state SET erased_until = greatest(erased_until, %s)", (now,)
        )
        entry = await audit.add_entry(conn, audit_key, owner_id, counts, now)
        await conn.execute(
            "UPDATE erase_requests SET finished_at = %s, audit_mac = %s WHERE request_id = %s",
            (now, entry.mac, request_id),
        )
    await audit.write_code(entry)


async def erase_status(pool: db.Pool, owner_id: UUID, request_id: UUID) -> dict[str, object]:
    async with db.erase_transaction(pool, owner_id, alone=False) as conn:
        found = await (
            await conn.execute(
                "SELECT finished_at, audit_mac FROM erase_requests WHERE request_id = %s",
                (request_id,),
            )
        ).fetchone()
        if found is None:
            raise ApiError(404, "NOT_FOUND", "Not found.")
        finished_at, mac = found
        receipt = (await audit.receipts(conn, mac))[0] if mac else None
    return {
        "requestId": str(request_id),
        "status": "DONE" if finished_at else "PENDING",
        "receipt": receipt,
    }


def routes(pool: db.Pool, audit_key: str, passwords: security.Passwords) -> APIRouter:
    router = APIRouter(prefix="/v1")
    signed_in_owner = require_owner(pool)
    password_limit = security.AttemptLimit(most=10)

    async def check_password(owner: SignedInOwner, password: str, now: datetime) -> None:
        # A stolen token alone must not be enough to erase a life, or to guess the password.
        password_limit.count(str(owner.user_id), now)
        async with db.erase_transaction(pool, owner.user_id, alone=False) as conn:
            row = await (await conn.execute("SELECT own_password_hash()")).fetchone()
        if not await passwords.matches(password, row[0] if row else None):
            raise ApiError(403, "WRONG_PASSWORD", "Wrong password.")
        password_limit.forget(str(owner.user_id))

    @router.post("/erasures")
    async def erase_all(
        owner: SignedInOwner = Depends(signed_in_owner),
        body: EraseEverything = Depends(json_body(EraseEverything)),
    ) -> dict[str, object]:
        now = datetime.now(UTC)
        await check_password(owner, body.password, now)
        await request_erase(pool, owner.user_id, body.requestId, now)
        await finish_erase(pool, audit_key, owner.user_id, body.requestId, now)
        return await erase_status(pool, owner.user_id, body.requestId)

    @router.get("/erasures/{request_id}")
    async def get_erasure(
        request_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> dict[str, object]:
        return await erase_status(pool, owner.user_id, request_id)

    @router.delete("/events/{event_id}", status_code=204)
    async def erase_one_event(
        event_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> None:
        await erase_event(pool, audit_key, owner, event_id, datetime.now(UTC))

    return router
