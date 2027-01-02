"""Background work: finishes interrupted erases, builds memories and writes exports."""

import asyncio
import logging
import signal
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

from gawah import db
from gawah.features import erase, export
from gawah.features.memory import derive_waiting

log = logging.getLogger("gawah")

IDLE_SECONDS = 1
# The app normally finishes an erase itself, so give it time first.
ERASE_IS_LATE = timedelta(seconds=10)


async def finish_late_erase(pool: db.Pool, audit_key: str, now: datetime) -> bool:
    """Completes one erase that was saved but never finished. Returns False if there is none."""
    async with pool.connection() as conn:
        found = await (
            await conn.execute("SELECT * FROM next_unfinished_erase(%s)", (now - ERASE_IS_LATE,))
        ).fetchone()
    if found is None:
        return False
    owner_id, request_id = found
    await erase.finish_erase(pool, audit_key, owner_id, request_id, now)
    return True


class MemoryBuilder:
    """Takes the owners in turn, so a busy one cannot block the rest."""

    def __init__(self, pool: db.Pool) -> None:
        self._pool = pool
        self._last_owner = UUID(int=0)

    async def build_next(self) -> bool:
        """Builds memories for one owner. Returns False if nobody is waiting."""
        async with self._pool.connection() as conn:
            found = await (
                await conn.execute("SELECT * FROM next_derive_owner(%s)", (self._last_owner,))
            ).fetchone()
        if found is None:
            return False
        # Remember the owner first. If their work fails, the next one still gets a turn.
        self._last_owner, erase_epoch = found
        await derive_waiting(self._pool, self._last_owner, erase_epoch)
        return True


async def work(pool: db.Pool, audit_key: str, stop: asyncio.Event) -> None:
    jobs: dict[str, Callable[[], Awaitable[bool]]] = {
        "erase": lambda: finish_late_erase(pool, audit_key, datetime.now(UTC)),
        "memory": MemoryBuilder(pool).build_next,
        "export": lambda: export.write_next_export(pool),
        "expiry": lambda: export.delete_expired_export(pool, datetime.now(UTC)),
    }
    while not stop.is_set():
        found_work = False
        # One of each per round, so no kind of work can hold up the others.
        for name, job in jobs.items():
            try:
                found_work = await job() or found_work
            except Exception as error:
                # The work is still in the database, so nothing is lost. Only the type is
                # logged, because the message can contain the owner's words.
                log.warning("%s problem: %s", name, type(error).__name__)
        if found_work:
            continue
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
        await work(pool, db.read_secret("audit_key"), stop)
    finally:
        await pool.close()
    log.info("worker stopped")
