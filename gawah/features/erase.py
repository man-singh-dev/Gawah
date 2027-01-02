"""Erasing one event. Erasing everything comes next."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Depends

from gawah import db
from gawah.errors import ApiError
from gawah.features import audit
from gawah.features.account import SignedInOwner, require_owner
from gawah.features.memory import update_repeats
from gawah.rules.event import event_key
from gawah.rules.memory import can_repeat


async def erase_event(
    pool: db.Pool, audit_key: str, owner: SignedInOwner, event_id: UUID, now: datetime
) -> None:
    """Removes the event and everything that depends on it, all in one transaction."""
    # Alone: no upload, question or worker may use this event while it goes.
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch, alone=True) as conn:
        found = await (
            await conn.execute(
                "SELECT id, device_id, event_id FROM events WHERE public_id = %s", (event_id,)
            )
        ).fetchone()
        if found is None:
            raise ApiError(404, "NOT_FOUND", "Not found.")
        event_pk, device_id, device_event_id = found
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
        await audit.add_entry(conn, audit_key, owner.user_id, counts, now)


def routes(pool: db.Pool, audit_key: str) -> APIRouter:
    router = APIRouter(prefix="/v1")
    signed_in_owner = require_owner(pool)

    @router.delete("/events/{event_id}", status_code=204)
    async def erase_one_event(
        event_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> None:
        await erase_event(pool, audit_key, owner, event_id, datetime.now(UTC))

    return router
