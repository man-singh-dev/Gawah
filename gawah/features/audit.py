"""The record of every erase: who, when and how many rows. Never any words."""

import hashlib
import hmac
from dataclasses import astuple, dataclass
from datetime import UTC, datetime
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import TupleRow

from gawah import db, fence
from gawah.features.account import SignedInOwner, require_owner

# What the very first entry has in place of the entry before it.
NOTHING_BEFORE = bytes(32)


@dataclass(frozen=True)
class Counts:
    """How many rows an erase removed."""

    events: int = 0
    memories: int = 0
    devices: int = 0
    answers: int = 0
    links: int = 0


def entry_mac(
    audit_key: str, seq: int, owner_id: UUID, erased_at: datetime, counts: Counts, prev_mac: bytes
) -> bytes:
    """Covers the entry and the one before it, so changing either no longer fits."""
    fields = [seq, owner_id, erased_at.astimezone(UTC).isoformat(), *astuple(counts), prev_mac.hex()]
    text = "\n".join(str(field) for field in fields)
    return hmac.new(bytes.fromhex(audit_key), text.encode(), hashlib.sha256).digest()


async def add_entry(
    conn: db.Connection, audit_key: str, owner_id: UUID, counts: Counts, now: datetime
) -> bytes:
    """Returns the entry's own HMAC. Call this last: everybody's erases share one chain,
    so they wait here for each other."""
    await fence.lock_audit(conn)
    newest = await (await conn.execute("SELECT * FROM audit_head()")).fetchone()
    last_seq, prev_mac = newest if newest and newest[0] is not None else (0, NOTHING_BEFORE)
    seq = last_seq + 1
    mac = entry_mac(audit_key, seq, owner_id, now, counts, prev_mac)
    await conn.execute(
        "INSERT INTO erase_audit (seq, user_id, erased_at, events, memories, devices, answers,"
        " links, prev_mac, mac) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (seq, owner_id, now, *astuple(counts), prev_mac, mac),
    )
    return mac


def find_tampering(conn: psycopg.Connection[TupleRow], audit_key: str) -> str | None:
    """Walks everybody's chain from the first entry. Returns what is wrong, or None."""
    next_seq, prev_mac = 1, NOTHING_BEFORE
    rows = conn.execute(
        "SELECT seq, prev_mac, mac, user_id, erased_at, events, memories, devices, answers, links"
        " FROM erase_audit ORDER BY seq"
    )
    for seq, saved_prev_mac, mac, owner_id, erased_at, *counts in rows:
        if seq != next_seq:
            return f"entry {next_seq} is missing"
        expected = entry_mac(audit_key, seq, owner_id, erased_at, Counts(*counts), prev_mac)
        if saved_prev_mac != prev_mac or not hmac.compare_digest(mac, expected):
            return f"entry {seq} was changed"
        next_seq, prev_mac = seq + 1, mac
    return None


async def receipts(conn: db.Connection, mac: bytes | None = None) -> list[dict[str, object]]:
    """All of the signed-in owner's receipts, newest first, or only the one with this HMAC."""
    rows = await (
        await conn.execute(
            "SELECT erased_at, events, memories, devices, answers, links, mac FROM erase_audit"
            " WHERE %(mac)s::bytea IS NULL OR mac = %(mac)s ORDER BY seq DESC",
            {"mac": mac},
        )
    ).fetchall()
    # No sequence number here. It would show how many erases other people made.
    return [
        {
            "erasedAt": erased_at.isoformat(),
            "events": events,
            "memories": memories,
            "devices": devices,
            "answers": answers,
            "linksRemoved": links,
            "hash": mac.hex(),
        }
        for erased_at, events, memories, devices, answers, links, mac in rows
    ]


def routes(pool: db.Pool) -> APIRouter:
    router = APIRouter(prefix="/v1")
    signed_in_owner = require_owner(pool)

    @router.get("/audit")
    async def get_receipts(
        owner: SignedInOwner = Depends(signed_in_owner),
    ) -> dict[str, list[dict[str, object]]]:
        async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
            return {"receipts": await receipts(conn)}

    return router
