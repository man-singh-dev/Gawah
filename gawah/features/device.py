"""Devices: registering, secrets, signed requests and the switch."""

import hmac
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field

from gawah import db, fence, security
from gawah.body import SMALL_BODY, parse_json, read_body
from gawah.errors import ApiError
from gawah.features.account import SignedInOwner, require_owner

MOST_SECONDS_APART = 5 * 60
AUTHORIZATION = re.compile(
    r"Gawah-HMAC device=([0-9a-f-]{36}), ts=([0-9]{1,12}), sig=([0-9a-f]{64})"
)


class SwitchChange(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    state: Literal["on", "off"]
    # Needed for "on" only. "Off" always works.
    version: Annotated[int, Field(ge=0)] | None = None


@dataclass(frozen=True)
class SignedRequest:
    """A request whose signature we have checked. The body is not parsed yet."""

    user_id: UUID
    device_id: UUID
    secret_version: int
    erase_epoch: int
    body: bytes


@dataclass(frozen=True)
class Switch:
    is_on: bool
    version: int


def switch_version_header(version: int) -> dict[str, str]:
    return {"Gawah-Switch-Version": str(version)}


def _not_this_device() -> ApiError:
    # The same answer for an unknown device and a wrong signature.
    return ApiError(401, "INVALID_SIGNATURE", "The request signature is not valid.")


async def check_signature(
    pool: db.Pool, master_key: str, request: Request, most_bytes: int, now: datetime
) -> SignedRequest:
    header = AUTHORIZATION.fullmatch(request.headers.get("Authorization", ""))
    if header is None:
        raise _not_this_device()
    try:
        device_id = UUID(header[1])
    except ValueError:
        raise _not_this_device() from None
    timestamp, signature = header[2], header[3]
    body = await read_body(request, most_bytes)
    async with pool.connection() as conn:
        found = await (
            await conn.execute("SELECT * FROM find_device(%s)", (device_id,))
        ).fetchone()
    if found is None:
        raise _not_this_device()
    user_id, secret_version, erase_epoch = found
    path = request.scope["raw_path"].decode("ascii")
    if request.url.query:
        path += f"?{request.url.query}"
    expected = security.sign_request(
        security.device_secret(master_key, device_id, secret_version),
        request.method,
        path,
        device_id,
        timestamp,
        body,
    )
    if not hmac.compare_digest(expected, signature):
        raise _not_this_device()
    if abs(now.timestamp() - int(timestamp)) > MOST_SECONDS_APART:
        raise ApiError(
            401,
            "CLOCK_SKEW",
            "The device clock is wrong. Sign again with the server time.",
            retryable=True,
            headers={"Gawah-Server-Time": str(int(now.timestamp()))},
        )
    return SignedRequest(user_id, device_id, secret_version, erase_epoch, body)


@asynccontextmanager
async def device_transaction(
    pool: db.Pool, signed: SignedRequest, *, alone: bool
) -> AsyncIterator[tuple[db.Connection, Switch]]:
    """Uploads share the device lock. A switch change takes it alone."""
    async with db.owner_transaction(pool, signed.user_id, signed.erase_epoch) as conn:
        await fence.lock_device(conn, signed.device_id, alone=alone)
        # Read after the lock. The device may have changed while we waited.
        found = await (
            await conn.execute(
                "SELECT switch_on, switch_version, secret_version, revoked_at FROM devices"
                " WHERE id = %s",
                (signed.device_id,),
            )
        ).fetchone()
        if found is None:
            raise _not_this_device()
        switch_on, switch_version, secret_version, revoked_at = found
        if revoked_at is not None:
            raise ApiError(401, "DEVICE_REVOKED", "This device was revoked.")
        if secret_version != signed.secret_version:
            raise _not_this_device()
        yield conn, Switch(switch_on, switch_version)


async def save_switch_report(
    conn: db.Connection, user_id: UUID, device_id: UUID, switch: Switch, now: datetime
) -> None:
    # "now" was read before the lock wait, so it can be a little older than the last report.
    await conn.execute(
        "INSERT INTO switch_reports (user_id, device_id, version, switch_on, reported_at)"
        " VALUES (%s, %s, %s, %s, greatest(%s,"
        " (SELECT max(reported_at) FROM switch_reports WHERE device_id = %s)))",
        (user_id, device_id, switch.version, switch.is_on, now, device_id),
    )


async def change_switch(
    pool: db.Pool, signed: SignedRequest, change: SwitchChange, now: datetime
) -> Switch:
    async with device_transaction(pool, signed, alone=True) as (conn, current):
        if change.state == "on" and change.version != current.version:
            raise ApiError(
                409,
                "STALE_SWITCH_VERSION",
                "The switch changed since this was sent.",
                headers=switch_version_header(current.version),
            )
        # "Off" raises the version even when already off. Otherwise an "on" sent
        # before it could arrive late and still match.
        new = Switch(change.state == "on", current.version + 1)
        await conn.execute(
            "UPDATE devices SET switch_on = %s, switch_version = %s WHERE id = %s",
            (new.is_on, new.version, signed.device_id),
        )
        await save_switch_report(conn, signed.user_id, signed.device_id, new, now)
        return new


async def register(pool: db.Pool, owner: SignedInOwner, now: datetime) -> UUID:
    device_id = uuid4()
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        await conn.execute(
            "INSERT INTO devices (user_id, id, registered_at) VALUES (%s, %s, %s)",
            (owner.user_id, device_id, now),
        )
        await save_switch_report(conn, owner.user_id, device_id, Switch(False, 0), now)
    return device_id


async def list_devices(pool: db.Pool, owner: SignedInOwner) -> list[dict[str, object]]:
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        rows = await (
            await conn.execute(
                "SELECT id, switch_on, switch_version, registered_at, revoked_at FROM devices"
                " ORDER BY registered_at, id"
            )
        ).fetchall()
    return [
        {
            "deviceId": str(device_id),
            "state": "on" if switch_on else "off",
            "switchVersion": switch_version,
            "registeredAt": registered_at.isoformat(),
            "revokedAt": revoked_at and revoked_at.isoformat(),
        }
        for device_id, switch_on, switch_version, registered_at, revoked_at in rows
    ]


async def rotate_secret(pool: db.Pool, owner: SignedInOwner, device_id: UUID) -> int:
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        await fence.lock_device(conn, device_id, alone=True)
        changed = await (
            await conn.execute(
                "UPDATE devices SET secret_version = secret_version + 1"
                " WHERE id = %s AND revoked_at IS NULL RETURNING secret_version",
                (device_id,),
            )
        ).fetchone()
    if changed is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return int(changed[0])


async def revoke(pool: db.Pool, owner: SignedInOwner, device_id: UUID, now: datetime) -> None:
    async with db.owner_transaction(pool, owner.user_id, owner.erase_epoch) as conn:
        await fence.lock_device(conn, device_id, alone=True)
        # Revoking twice keeps the first time.
        revoked = await conn.execute(
            "UPDATE devices SET revoked_at = coalesce(revoked_at, %s) WHERE id = %s",
            (now, device_id),
        )
    if revoked.rowcount == 0:
        raise ApiError(404, "NOT_FOUND", "Not found.")


def routes(pool: db.Pool, master_key: str) -> APIRouter:
    router = APIRouter(prefix="/v1/devices")
    signed_in_owner = require_owner(pool)

    @router.post("", status_code=201)
    async def register_device(
        owner: SignedInOwner = Depends(signed_in_owner),
    ) -> dict[str, object]:
        device_id = await register(pool, owner, datetime.now(UTC))
        # The only time we show this secret. It is never stored.
        secret = security.device_secret(master_key, device_id, 1)
        return {"deviceId": str(device_id), "secret": secret, "state": "off", "switchVersion": 0}

    @router.get("")
    async def get_devices(
        owner: SignedInOwner = Depends(signed_in_owner),
    ) -> dict[str, list[dict[str, object]]]:
        return {"devices": await list_devices(pool, owner)}

    @router.post("/{device_id}/secret")
    async def new_secret(
        device_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> dict[str, str]:
        version = await rotate_secret(pool, owner, device_id)
        return {
            "deviceId": str(device_id),
            "secret": security.device_secret(master_key, device_id, version),
        }

    @router.delete("/{device_id}", status_code=204)
    async def revoke_device(
        device_id: UUID, owner: SignedInOwner = Depends(signed_in_owner)
    ) -> None:
        await revoke(pool, owner, device_id, datetime.now(UTC))

    @router.put("/{device_id}/switch")
    async def put_switch(device_id: UUID, request: Request) -> dict[str, object]:
        now = datetime.now(UTC)
        signed = await check_signature(pool, master_key, request, SMALL_BODY, now)
        if signed.device_id != device_id:
            raise ApiError(404, "NOT_FOUND", "Not found.")
        change = parse_json(SwitchChange, signed.body)
        switch = await change_switch(pool, signed, change, now)
        return {"state": "on" if switch.is_on else "off", "version": switch.version}

    return router
