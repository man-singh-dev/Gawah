"""The owner fence: uploads share an owner's lock, an erase takes it alone.

No other Python file takes advisory locks.

Always lock in this order: owner, device, derive, entities, audit.
"""

from uuid import UUID

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import TupleRow

from gawah.errors import ApiError

type Connection = psycopg.AsyncConnection[TupleRow]

ALONE = "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))"
SHARED = "SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 0))"


async def _lock(conn: Connection, name: str, *, alone: bool) -> None:
    # These locks last until the transaction ends. Without one, PostgreSQL would release the lock straight away and nobody would notice.
    if conn.info.transaction_status != TransactionStatus.INTRANS:
        raise RuntimeError("a lock needs an open transaction")
    try:
        await conn.execute(ALONE if alone else SHARED, (name,))
    except psycopg.errors.LockNotAvailable:
        raise ApiError(
            503, "BUSY", "Please try again in a moment.", retryable=True, retry_after=1
        ) from None


async def lock_owner(conn: Connection, owner_id: UUID, *, alone: bool) -> None:
    await _lock(conn, f"owner:{owner_id}", alone=alone)


async def lock_device(conn: Connection, device_id: UUID, *, alone: bool) -> None:
    """Shared for uploads, alone for a switch change."""
    await _lock(conn, f"device:{device_id}", alone=alone)


async def lock_derive(conn: Connection, owner_id: UUID) -> None:
    """Keeps two workers from building the same owner's memories."""
    await _lock(conn, f"derive:{owner_id}", alone=True)


async def lock_audit(conn: Connection) -> None:
    """One lock for everybody, because the audit chain is shared by all owners."""
    await _lock(conn, "audit", alone=True)
