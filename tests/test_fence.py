"""The owner fence: who waits for whom, and what a request sees after waiting."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from gawah import db, fence
from gawah.errors import ApiError
from tests.conftest import Owner

SHORT_WAIT = 0.2


@pytest.fixture
async def pool(app_connection_string: str) -> AsyncIterator[db.Pool]:
    async with db.create_pool(app_connection_string) as opened:
        yield opened


async def someone_is_waiting(pool: db.Pool) -> bool:
    async with pool.connection() as conn:
        cursor = await conn.execute(
            "SELECT count(*) FROM pg_locks JOIN pg_database ON pg_database.oid = database"
            " WHERE datname = current_database() AND locktype = 'advisory' AND NOT granted"
        )
        return await cursor.fetchone() != (0,)


async def test_upload_notices_an_erase_it_waited_for(pool: db.Pool, asha: Owner) -> None:
    async def upload() -> None:
        async with db.owner_transaction(pool, asha.user, erase_epoch=0):
            pass

    async with asyncio.timeout(10):
        async with db.owner_transaction(pool, asha.user, erase_epoch=0, alone=True) as erase:
            await erase.execute("UPDATE owner_state SET erase_epoch = erase_epoch + 1")
            upload_task = asyncio.create_task(upload())
            # Commit the erase only once the upload is stuck behind it, or already through.
            while not upload_task.done() and not await someone_is_waiting(pool):
                pass
        with pytest.raises(db.EraseStarted):
            await upload_task


@pytest.mark.parametrize(
    ("first_alone", "second_alone", "must_wait"),
    [(False, False, False), (False, True, True), (True, False, True), (True, True, True)],
    ids=["upload-upload", "upload-erase", "erase-upload", "erase-erase"],
)
async def test_owner_lock(
    pool: db.Pool, asha: Owner, first_alone: bool, second_alone: bool, must_wait: bool
) -> None:
    waited = False
    async with db.owner_transaction(pool, asha.user, 0, alone=first_alone):
        try:
            async with db.owner_transaction(
                pool, asha.user, 0, alone=second_alone, wait_seconds=SHORT_WAIT
            ):
                pass
        except ApiError as error:
            assert (error.status, error.code, error.retryable) == (503, "BUSY", True)
            waited = True
    assert waited == must_wait, "got in without waiting" if must_wait else "waited for no reason"


async def test_owners_do_not_wait_for_each_other(pool: db.Pool, asha: Owner, bilal: Owner) -> None:
    async with (
        db.owner_transaction(pool, asha.user, 0, alone=True),
        db.owner_transaction(pool, bilal.user, 0, alone=True, wait_seconds=SHORT_WAIT),
    ):
        pass


async def test_switch_change_waits_for_an_upload(pool: db.Pool, asha: Owner) -> None:
    async with (
        db.owner_transaction(pool, asha.user, 0) as upload,
        db.owner_transaction(pool, asha.user, 0, wait_seconds=SHORT_WAIT) as switch,
    ):
        await fence.lock_device(upload, asha.device, alone=False)
        with pytest.raises(ApiError, match="BUSY"):
            async with switch.transaction():
                await fence.lock_device(switch, asha.device, alone=True)


async def test_only_one_worker_derives_for_an_owner(pool: db.Pool, asha: Owner) -> None:
    async with (
        db.owner_transaction(pool, asha.user, 0) as first_worker,
        db.owner_transaction(pool, asha.user, 0, wait_seconds=SHORT_WAIT) as second_worker,
    ):
        await fence.lock_derive(first_worker, asha.user)
        with pytest.raises(ApiError, match="BUSY"):
            async with second_worker.transaction():
                await fence.lock_derive(second_worker, asha.user)


async def test_audit_lock_is_shared_by_all_owners(
    pool: db.Pool, asha: Owner, bilal: Owner
) -> None:
    async with (
        db.owner_transaction(pool, asha.user, 0) as asha_erase,
        db.owner_transaction(pool, bilal.user, 0, wait_seconds=SHORT_WAIT) as bilal_erase,
    ):
        await fence.lock_audit(asha_erase)
        with pytest.raises(ApiError, match="BUSY"):
            async with bilal_erase.transaction():
                await fence.lock_audit(bilal_erase)


async def test_lock_needs_a_transaction(pool: db.Pool, asha: Owner) -> None:
    """Outside a transaction PostgreSQL would drop the lock at once, without any error."""
    async with pool.connection() as conn:
        with pytest.raises(RuntimeError, match="transaction"):
            await fence.lock_owner(conn, asha.user, alone=True)


async def test_old_erase_epoch_is_refused(pool: db.Pool, asha: Owner) -> None:
    with pytest.raises(db.EraseStarted):
        async with db.owner_transaction(pool, asha.user, erase_epoch=99):
            pass


async def test_owner_transaction_settings(pool: db.Pool, asha: Owner, bilal: Owner) -> None:
    async with db.owner_transaction(pool, asha.user, 0) as conn:
        isolation = await (await conn.execute("SHOW transaction_isolation")).fetchone()
        owners_seen = await (await conn.execute("SELECT user_id FROM events")).fetchall()
    assert isolation == ("read committed",)
    assert owners_seen == [(asha.user,)]
