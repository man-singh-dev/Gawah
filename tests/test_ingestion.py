"""Devices, the switch and uploads."""

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import httpx
import pytest

from gawah import db, fence
from gawah.features import capture
from tests.conftest import (
    SyncConnection,
    Wearable,
    make_event,
    new_email,
    register_device,
    running_app,
    sign_up,
    someone_is_waiting,
)


def payloads(admin: SyncConnection, device: Wearable) -> list[str]:
    rows = admin.execute(
        "SELECT payload FROM events WHERE device_id = %s ORDER BY event_id", (device.id,)
    )
    return [row[0] for row in rows]


@pytest.fixture
async def two_servers(app_connection_string: str) -> AsyncIterator[list[httpx.AsyncClient]]:
    """Two real app processes, because a lock in Python memory would pass with only one."""
    start = (
        "import os, uvicorn; from gawah.app import create_app;"
        "uvicorn.run(create_app(os.environ['TEST_DB']), port=int(os.environ['TEST_PORT']),"
        " log_level='critical')"
    )
    ports = ["9001", "9002"]
    servers = [
        subprocess.Popen(
            [sys.executable, "-c", start],
            env=os.environ | {"TEST_DB": app_connection_string, "TEST_PORT": port},
        )
        for port in ports
    ]
    clients = [httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=20) for port in ports]
    try:
        async with asyncio.timeout(30):
            for client in clients:
                while True:
                    try:
                        if (await client.get("/health")).status_code == 200:
                            break
                    except httpx.TransportError:
                        await asyncio.sleep(0.05)
        yield clients
    finally:
        for client in clients:
            await client.aclose()
        for server in servers:
            server.terminate()
            server.wait()


async def test_identical_batches_race(
    two_servers: list[httpx.AsyncClient], admin: SyncConnection
) -> None:
    first, second = two_servers
    device = await register_device(first, await sign_up(first, new_email()))
    await device.switch("on", 0)
    twin = Wearable(second, device.owner, device.id, device.secret)
    # Half of them send the events in the opposite order.
    events = [make_event(f"e-{number:03}") for number in range(50)]
    replies = await asyncio.gather(
        *(device.upload(*events) for _ in range(10)),
        *(twin.upload(*reversed(events)) for _ in range(10)),
    )
    assert [reply.status_code for reply in replies] == [200] * 20
    statuses = [result["status"] for reply in replies for result in reply.json()["results"]]
    assert (statuses.count("stored"), statuses.count("duplicate")) == (50, 950)
    assert len(payloads(admin, device)) == 50
    tasks = admin.execute(
        "SELECT count(*) FROM derive_tasks JOIN events ON id = event_pk WHERE device_id = %s",
        (device.id,),
    ).fetchone()
    assert tasks == (50,)


async def test_conflict_keeps_first(app_connection_string: str, admin: SyncConnection) -> None:
    async with running_app(app_connection_string) as client:
        device = await register_device(client, await sign_up(client, new_email()))
        await device.switch("on", 0)
        await device.upload(make_event("e-1", text="first words"))
        # Text, capture time and sequence number all count as content.
        for change in (
            {"text": "CANARY second words"},
            {"text": "first words", "sequence": 2},
            {"text": "first words", "capturedAt": "2026-06-01T12:50:00Z"},
        ):
            reply = await device.upload(make_event("e-1", **change))
            assert reply.json()["results"] == [{"eventId": "e-1", "status": "conflict"}]
    assert payloads(admin, device) == ["first words"]
    conflicts = admin.execute(
        "SELECT event_conflicts::text FROM event_conflicts WHERE device_id = %s", (device.id,)
    ).fetchall()
    assert len(conflicts) == 3
    assert "CANARY" not in str(conflicts)


async def test_switch_off_beats_upload(
    app_connection_string: str,
    admin: SyncConnection,
    pool: db.Pool,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    about_to_commit, may_commit = asyncio.Event(), asyncio.Event()
    real_check = capture.final_check

    async def pause_before_commit(conn: db.Connection, erase_epoch: int) -> None:
        about_to_commit.set()
        await may_commit.wait()
        await real_check(conn, erase_epoch)

    monkeypatch.setattr(capture, "final_check", pause_before_commit)
    async with asyncio.timeout(20), running_app(app_connection_string) as client:
        device = await register_device(client, await sign_up(client, new_email()))
        await device.switch("on", 0)

        # "Off" arrives while an upload is about to commit. It waits for that upload.
        upload = asyncio.create_task(device.upload(make_event("before-off")))
        await about_to_commit.wait()
        off = asyncio.create_task(device.switch("off"))
        while not off.done() and not await someone_is_waiting(pool):
            pass
        assert not off.done(), "off was confirmed while an upload could still commit"
        may_commit.set()
        assert (await upload).status_code == 200
        assert (await off).json() == {"state": "off", "version": 2}
        reply = await device.upload(make_event("after-off"))
        assert (reply.status_code, reply.json()["code"]) == (409, "DEVICE_SWITCH_OFF")
        assert reply.headers["Gawah-Switch-Version"] == "2"

        # The other order: an upload that waited for an "off" must see it.
        await device.switch("on", 2)
        row = admin.execute("SELECT user_id FROM devices WHERE id = %s", (device.id,)).fetchone()
        assert row is not None
        async with db.owner_transaction(pool, row[0], 0) as conn:
            await fence.lock_device(conn, UUID(device.id), alone=True)
            await conn.execute("UPDATE devices SET switch_on = false WHERE id = %s", (device.id,))
            upload = asyncio.create_task(device.upload(make_event("waited")))
            while not upload.done() and not await someone_is_waiting(pool):
                pass
        assert (await upload).json()["code"] == "DEVICE_SWITCH_OFF"
    assert len(payloads(admin, device)) == 1


async def test_second_device_cannot_bypass_off(
    app_connection_string: str, admin: SyncConnection
) -> None:
    """Words recorded while the first device was off must not get in through a new one."""
    now = datetime.now(UTC)

    def hours_ago(hours: float) -> datetime:
        return now - timedelta(hours=hours)

    def set_history(device: Wearable, *reported_at: datetime) -> None:
        for version, time in enumerate(reported_at):
            admin.execute(
                "UPDATE switch_reports SET reported_at = %s WHERE device_id = %s AND version = %s",
                (time, device.id, version),
            )

    cases = {
        "before-any-device": (hours_ago(6), "stored"),
        "first-was-on": (hours_ago(3.5), "stored"),
        "first-was-off": (hours_ago(2), "CAPTURED_WHILE_OFF"),
        # The second device is registered and on by now, so the first one no longer matters.
        "second-is-on": (hours_ago(0.25), "stored"),
    }
    async with running_app(app_connection_string) as client:
        owner = await sign_up(client, new_email())
        first = await register_device(client, owner)
        await first.switch("on", 0)
        await first.switch("off")
        set_history(first, hours_ago(5), hours_ago(4), hours_ago(3))
        second = await register_device(client, owner)
        await second.switch("on", 0)
        set_history(second, hours_ago(1), hours_ago(0.5))

        reply = await second.upload(
            *(make_event(name, capturedAt=time.isoformat()) for name, (time, _) in cases.items())
        )
        outcomes = {
            result["eventId"]: result.get("code", result["status"])
            for result in reply.json()["results"]
        }
        assert outcomes == {name: expected for name, (_, expected) in cases.items()}

        # Revoking the first device does not open the door either.
        await client.delete(f"/v1/devices/{first.id}", headers=owner)
        reply = await second.upload(make_event("revoked", capturedAt=hours_ago(2).isoformat()))
        assert reply.json()["results"][0].get("code") == "CAPTURED_WHILE_OFF"


async def test_replay(app_connection_string: str, admin: SyncConnection) -> None:
    async with running_app(app_connection_string) as client:
        device = await register_device(client, await sign_up(client, new_email()))
        path = f"/v1/devices/{device.id}/switch"
        turn_on = b'{"state":"on","version":0}'
        captured = device.sign("PUT", path, turn_on)
        # The signature fits only the exact body it was made for.
        forged = await client.put(path, content=turn_on + b" ", headers=captured)
        assert forged.json()["code"] == "INVALID_SIGNATURE"
        assert (await client.put(path, content=turn_on, headers=captured)).status_code == 200

        batch = {"events": [make_event("e-1")]}
        batch_path = "/v1/events:batch"
        for expected in ("stored", "duplicate"):
            reply = await device.send("POST", batch_path, batch)
            assert reply.json()["results"] == [{"eventId": "e-1", "status": expected}]
        late = await device.send("POST", batch_path, batch, seconds_ago=301)
        assert late.json()["code"] == "CLOCK_SKEW"

        # Once erased, an event cannot come back by being sent again.
        erased = make_event("e-2")
        await device.upload(erased)
        timeline = await client.get("/v1/events", headers=device.owner)
        newest = timeline.json()["events"][0]["eventId"]
        reply = await client.delete(f"/v1/events/{newest}", headers=device.owner)
        assert reply.status_code == 204
        reply = await device.upload(erased)
        assert reply.json()["results"] == [{"eventId": "e-2", "status": "erased"}]

        off = await device.switch("off")
        reply = await device.send("POST", batch_path, batch)
        assert reply.json()["code"] == "DEVICE_SWITCH_OFF"
        assert len(payloads(admin, device)) == 1
        assert off.json() == {"state": "off", "version": 2}

        # The old "on" has a good signature, but it cannot undo the "off".
        stale = await client.put(path, content=turn_on, headers=captured)
        assert (stale.status_code, stale.json()["code"]) == (409, "STALE_SWITCH_VERSION")
        assert stale.headers["Gawah-Switch-Version"] == "2"
        # An "off" while already off still raises the version, so a delayed "on" stays out.
        assert (await device.switch("off")).json() == {"state": "off", "version": 3}
        assert (await device.switch("on", 2)).status_code == 409

        # More than 5 minutes later, nothing captured works. One minute late is fine.
        for seconds_ago in (301, -302):
            late = await device.send("PUT", path, {"state": "off"}, seconds_ago)
            assert (late.status_code, late.json()["code"]) == (401, "CLOCK_SKEW")
            assert int(late.headers["Gawah-Server-Time"]) > 0
        assert (await device.send("PUT", path, {"state": "off"}, 60)).status_code == 200

        # A new secret ends the old one. Revoking ends them all.
        old = Wearable(client, device.owner, device.id, device.secret)
        rotated = await client.post(f"/v1/devices/{device.id}/secret", headers=device.owner)
        device.secret = rotated.json()["secret"]
        assert (await old.switch("off")).json()["code"] == "INVALID_SIGNATURE"
        assert (await device.switch("off")).status_code == 200
        revoked = await client.delete(f"/v1/devices/{device.id}", headers=device.owner)
        assert revoked.status_code == 204
        assert (await device.switch("off")).json()["code"] == "DEVICE_REVOKED"
