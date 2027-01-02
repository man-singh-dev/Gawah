"""Background work. For now it builds memories. Exports and unfinished erases come later."""

import asyncio
import logging
import signal
from uuid import UUID

from gawah import db
from gawah.features.memory import derive_waiting

log = logging.getLogger("gawah")

IDLE_SECONDS = 1


async def next_owner(pool: db.Pool, after: UUID) -> tuple[UUID, int] | None:
    async with pool.connection() as conn:
        found = await (
            await conn.execute("SELECT * FROM next_derive_owner(%s)", (after,))
        ).fetchone()
    return None if found is None else (found[0], found[1])


async def work(pool: db.Pool, stop: asyncio.Event) -> None:
    last_owner = UUID(int=0)
    while not stop.is_set():
        try:
            found = await next_owner(pool, last_owner)
            if found is not None:
                # Remember the owner first. If their work fails, the next one still gets a turn.
                last_owner, erase_epoch = found
                await derive_waiting(pool, last_owner, erase_epoch)
                continue
        except Exception as error:
            # The tasks are still in the database, so nothing is lost. Only the type is
            # logged, because the message can contain the owner's words.
            log.warning("worker problem: %s", type(error).__name__)
        try:
            await asyncio.wait_for(stop.wait(), IDLE_SECONDS)
        except TimeoutError:
            pass


async def run() -> None:
    stop = asyncio.Event()
    # Docker sends SIGTERM. Finish the current owner, then leave.
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, stop.set)
    pool = db.create_pool(db.connection_string("app", db.read_secret("app_password")))
    await pool.open(wait=False)
    log.info("worker started")
    try:
        await work(pool, stop)
    finally:
        await pool.close()
    log.info("worker stopped")
