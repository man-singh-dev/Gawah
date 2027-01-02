"""The record of every erase: who, when and how many rows. Never any words."""

import asyncio
import hashlib
import hmac
import logging
import os
from dataclasses import astuple, dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import psycopg
from fastapi import APIRouter, Depends
from psycopg.rows import TupleRow

from gawah import db, fence
from gawah.features.account import SignedInOwner, require_owner

log = logging.getLogger("gawah")

# One line per entry, on its own volume outside the database: number and code.
CODES_FILE = Path(os.environ.get("GAWAH_AUDIT", "/var/lib/gawah")) / "audit-codes"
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


@dataclass(frozen=True)
class Entry:
    seq: int
    mac: bytes


def entry_mac(
    audit_key: str, seq: int, owner_id: UUID, erased_at: datetime, counts: Counts, prev_mac: bytes
) -> bytes:
    """Covers the entry and the one before it, so changing either no longer fits."""
    fields = [seq, owner_id, erased_at.astimezone(UTC).isoformat(), *astuple(counts), prev_mac.hex()]
    text = "\n".join(str(field) for field in fields)
    return hmac.new(bytes.fromhex(audit_key), text.encode(), hashlib.sha256).digest()


async def add_entry(
    conn: db.Connection, audit_key: str, owner_id: UUID, counts: Counts, now: datetime
) -> Entry:
    """Call this last in the transaction: everybody's erases share one chain, so they wait
    here for each other. After the commit, pass the entry to write_code."""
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
    return Entry(seq, mac)


def _append_code(entry: Entry) -> None:
    with CODES_FILE.open("a", encoding="ascii") as file:
        file.write(f"{entry.seq} {entry.mac.hex()}\n")
        file.flush()
        os.fsync(file.fileno())


async def write_code(entry: Entry) -> None:
    """Call this after the commit. Before it, a crash could leave a code here for an entry
    that was never saved, and the check would report a deletion that never happened.

    Lines are only added. With just the newest code, somebody could delete an entry and
    wait until the next erases replace the one line that proves it.
    """
    try:
        await asyncio.to_thread(_append_code, entry)
    except OSError as error:
        # The erase itself is done, so the owner must not see a failure.
        log.error("could not write the audit code: %s", type(error).__name__)


def read_codes() -> set[Entry]:
    """Every line counts. A number can be there twice: when the newest entry is deleted, the
    next erase gets its number again, and the older line is the proof."""
    if not CODES_FILE.exists():
        return set()
    lines = CODES_FILE.read_text(encoding="ascii").splitlines()
    return {Entry(int(seq), bytes.fromhex(mac)) for seq, mac in (line.split() for line in lines)}


def find_tampering(conn: psycopg.Connection[TupleRow], audit_key: str) -> str | None:
    """Walks everybody's chain from the first entry, then compares it with the codes outside
    the database. Returns what is wrong, or None."""
    next_seq, prev_mac = 1, NOTHING_BEFORE
    chain = set()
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
        chain.add(Entry(seq, mac))
        next_seq, prev_mac = seq + 1, mac
    # The chain cannot show that its own end is missing or was replaced. The file can.
    lost = read_codes() - chain
    return f"entry {min(entry.seq for entry in lost)} is missing or was replaced" if lost else None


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
