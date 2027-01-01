"""Erase, export and the locks that order them against uploads."""

import asyncio

import pytest

from gawah import db
from tests.conftest import Owner, SyncConnection, someone_is_waiting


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


def test_export_sequence_has_cache_one(admin: SyncConnection) -> None:
    """With a larger cache, numbers could be handed out of order and the cutoff would be wrong."""
    row = admin.execute("SELECT seqcache FROM pg_sequence WHERE seqrelid = 'record_no'::regclass")
    assert row.fetchone() == (1,)
