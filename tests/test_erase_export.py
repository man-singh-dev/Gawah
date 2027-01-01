"""Erase, export and the locks that order them against uploads."""

import asyncio
from collections.abc import AsyncIterator

import pytest

from gawah import db, fence
from gawah.errors import ApiError
from tests.conftest import Owner, SyncConnection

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
    ("first_alone", "second_alone", "same_owner", "must_wait"),
    [
        (False, False, True, False),
        (False, True, True, True),
        (True, False, True, True),
        (True, True, True, True),
        (True, True, False, False),
    ],
    ids=["upload-upload", "upload-erase", "erase-upload", "erase-erase", "two-owners"],
)
async def test_owner_lock(
    pool: db.Pool,
    asha: Owner,
    bilal: Owner,
    first_alone: bool,
    second_alone: bool,
    same_owner: bool,
    must_wait: bool,
) -> None:
    second_owner = asha if same_owner else bilal
    waited = False
    async with db.owner_transaction(pool, asha.user, 0, alone=first_alone):
        try:
            async with db.owner_transaction(
                pool, second_owner.user, 0, alone=second_alone, wait_seconds=SHORT_WAIT
            ):
                pass
        except ApiError as error:
            assert (error.status, error.code, error.retryable) == (503, "BUSY", True)
            waited = True
    assert waited == must_wait, "got in without waiting" if must_wait else "waited for no reason"


@pytest.mark.parametrize("lock", ["device", "derive", "audit"])
async def test_inner_locks_make_others_wait(
    pool: db.Pool, asha: Owner, bilal: Owner, lock: str
) -> None:
    """A switch change waits for an upload, a worker for a worker, and an erase for an erase."""
    # The audit chain is shared by everybody, so there the second owner is someone else.
    second_owner = bilal if lock == "audit" else asha

    async def take(conn: db.Connection, *, alone: bool) -> None:
        if lock == "device":
            await fence.lock_device(conn, asha.device, alone=alone)
        elif lock == "derive":
            await fence.lock_derive(conn, asha.user)
        else:
            await fence.lock_audit(conn)

    async with (
        db.owner_transaction(pool, asha.user, 0) as first,
        db.owner_transaction(pool, second_owner.user, 0, wait_seconds=SHORT_WAIT) as second,
    ):
        await take(first, alone=False)
        with pytest.raises(ApiError, match="BUSY"):
            async with second.transaction():
                await take(second, alone=True)


def test_export_sequence_has_cache_one(admin: SyncConnection) -> None:
    """With a larger cache, numbers could be handed out of order and the cutoff would be wrong."""
    row = admin.execute("SELECT seqcache FROM pg_sequence WHERE seqrelid = 'record_no'::regclass")
    assert row.fetchone() == (1,)
