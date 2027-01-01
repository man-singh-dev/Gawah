"""The owner fence from DESIGN.md section 3. No other Python file takes advisory locks.

Always lock in this order: owner, device, derive, entities, audit.
"""

from uuid import UUID

import psycopg
from psycopg.rows import TupleRow

type Connection = psycopg.AsyncConnection[TupleRow]


# These do nothing yet. tests/test_fence.py shows what goes wrong without them.
async def lock_owner(conn: Connection, owner_id: UUID, *, alone: bool) -> None:
    pass


async def lock_device(conn: Connection, device_id: UUID, *, alone: bool) -> None:
    pass


async def lock_derive(conn: Connection, owner_id: UUID) -> None:
    pass


async def lock_audit(conn: Connection) -> None:
    pass
