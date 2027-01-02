"""Starting an export and checking on it. The worker will write the file."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends

from gawah import db
from gawah.errors import ApiError
from gawah.features.account import SignedInOwner, require_owner


def _reply(export_id: UUID, status: str, requested_at: datetime) -> dict[str, str]:
    return {
        "exportId": str(export_id),
        "status": status,
        "requestedAt": requested_at.astimezone(UTC).isoformat(),
    }


async def start_export(pool: db.Pool, owner: SignedInOwner, now: datetime) -> dict[str, str]:
    """Fixes what the export will contain. If one is already active, returns that one."""
    # Alone: a running upload already has its numbers but is not saved yet. Without waiting
    # for it, its events would be below the cutoff and still missing when we look.
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch, alone=True) as conn:
        active = await (
            await conn.execute(
                "SELECT id, status, requested_at FROM export_jobs WHERE status <> 'READY'"
            )
        ).fetchone()
        if active is not None:
            return _reply(*active)
        export_id = uuid4()
        # The cutoff is the column's default: the next number of the shared sequence.
        await conn.execute(
            "INSERT INTO export_jobs (user_id, id, requested_at) VALUES (%s, %s, %s)",
            (owner.user_id, export_id, now),
        )
    return _reply(export_id, "QUEUED", now)


async def export_status(pool: db.Pool, owner: SignedInOwner, export_id: UUID) -> dict[str, str]:
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        found = await (
            await conn.execute(
                "SELECT id, status, requested_at FROM export_jobs WHERE id = %s", (export_id,)
            )
        ).fetchone()
    if found is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return _reply(*found)


def routes(pool: db.Pool) -> APIRouter:
    router = APIRouter(prefix="/v1/exports")
    signed_in_owner = require_owner(pool)

    @router.post("", status_code=202)
    async def post_export(owner: SignedInOwner = Depends(signed_in_owner)) -> dict[str, str]:
        return await start_export(pool, owner, datetime.now(UTC))

    @router.get("/{export_id}")
    async def get_export(
        export_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> dict[str, str]:
        return await export_status(pool, owner, export_id)

    return router
