"""Accounts, and what the database refuses whatever the Python code does."""

import hashlib
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from fastapi.routing import iter_route_contexts

from gawah.app import create_app
from tests.conftest import (
    OWNER_TABLES,
    PASSWORD,
    Owner,
    SyncConnection,
    Wearable,
    act_as,
    make_event,
    new_email,
    register_device,
    running_app,
    sign_up,
)

# Every endpoint must be in one of these. test_tenant_isolation fails if a new one is missing.
OPEN_ENDPOINTS = {("GET", "/health"), ("POST", "/v1/signup"), ("POST", "/v1/login")}
OWNER_ENDPOINTS = {
    ("POST", "/v1/logout"),
    ("POST", "/v1/devices"),
    ("GET", "/v1/devices"),
    ("POST", "/v1/devices/{device_id}/secret"),
    ("DELETE", "/v1/devices/{device_id}"),
    ("POST", "/v1/questions"),
    ("GET", "/v1/questions/{question_id}"),
    ("GET", "/v1/events"),
    ("DELETE", "/v1/events/{event_id}"),
    ("GET", "/v1/audit"),
    ("POST", "/v1/erasures"),
    ("GET", "/v1/erasures/{request_id}"),
    ("POST", "/v1/exports"),
    ("GET", "/v1/exports/{export_id}"),
    ("GET", "/v1/exports/{export_id}/file"),
}
DEVICE_ENDPOINTS = {("PUT", "/v1/devices/{device_id}/switch"), ("POST", "/v1/events:batch")}


async def test_tenant_isolation(app_connection_string: str, admin: SyncConnection) -> None:
    endpoints = {
        (method, route.path)
        for route in iter_route_contexts(create_app(app_connection_string).routes)
        for method in route.methods or ()
    }
    assert endpoints == OPEN_ENDPOINTS | OWNER_ENDPOINTS | DEVICE_ENDPOINTS

    asha_email, bilal_email = new_email(), new_email()
    async with running_app(app_connection_string) as client:
        asha = await sign_up(client, asha_email)
        bilal = await sign_up(client, bilal_email)
        asha_device = await register_device(client, asha)
        bilal_device = await register_device(client, bilal)
        await asha_device.switch("on", 0)
        await asha_device.upload(make_event("e-1"))
        asked = await client.post(
            "/v1/questions",
            json={"text": "What did I decide?", "askedAt": "2026-06-02T10:00:00+05:30"},
            headers=asha,
        )
        assert asked.json()["status"] == "ANSWERED"
        question_id = asked.json()["questionId"]
        asha_events = (await client.get("/v1/events", headers=asha)).json()["events"]
        request = admin.execute(
            "INSERT INTO erase_requests (user_id, request_id, requested_at, finished_at)"
            " SELECT id, gen_random_uuid(), now(), now() FROM users WHERE email = %s"
            " RETURNING request_id",
            (asha_email,),
        ).fetchone()
        assert request is not None
        export = (await client.post("/v1/exports", headers=asha)).json()
        for method, template in OWNER_ENDPOINTS:
            path = template.format(
                device_id=asha_device.id,
                question_id=question_id,
                event_id=asha_events[0]["eventId"],
                request_id=request[0],
                export_id=export["exportId"],
            )
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": PASSWORD}):
                reply = await client.request(method, path, headers=headers)
                assert (reply.status_code, reply.json()["code"]) == (401, "NOT_SIGNED_IN")
            # Bilal names something of Asha's. The answer is the same as if it did not exist.
            if path != template:
                reply = await client.request(method, path, headers=bilal)
                assert (reply.status_code, reply.json()["code"]) == (404, "NOT_FOUND")
        for method, path in DEVICE_ENDPOINTS:
            path = path.format(device_id=asha_device.id)
            for headers in ({}, asha):
                reply = await client.request(method, path, headers=headers)
                assert (reply.status_code, reply.json()["code"]) == (401, "INVALID_SIGNATURE")
            # Bilal's device cannot sign as Asha's, even for its own endpoint.
            forged = Wearable(client, bilal, asha_device.id, bilal_device.secret)
            assert (await forged.send(method, path, {})).json()["code"] == "INVALID_SIGNATURE"
        reply = await bilal_device.send(
            "PUT", f"/v1/devices/{asha_device.id}/switch", {"state": "on", "version": 0}
        )
        assert reply.status_code == 404
        devices = (await client.get("/v1/devices", headers=bilal)).json()["devices"]
        assert [found["deviceId"] for found in devices] == [bilal_device.id]
        assert (await client.get("/v1/events", headers=bilal)).json()["events"] == []
        assert (await client.get("/v1/audit", headers=bilal)).json()["receipts"] == []
        # Bilal's attempts to erase it changed nothing.
        assert (await client.get("/v1/events", headers=asha)).json()["events"] == asha_events
        stolen = await client.get(f"/v1/events?before={asha_events[0]['eventId']}", headers=bilal)
        assert stolen.status_code == 404
        # Asha's device is untouched and still answers to its own secret.
        assert (await asha_device.switch("on", 1)).json() == {"state": "on", "version": 2}

        # Bilal's logout ends Bilal's session at once, and only that one.
        assert (await client.post("/v1/logout", headers=bilal)).status_code == 204
        assert (await client.post("/v1/logout", headers=bilal)).status_code == 401
        assert (await client.post("/v1/logout", headers=asha)).status_code == 204

        # A token stops working when its 24 hours are over.
        asha = await sign_up(client, late_email := new_email())
        admin.execute(
            "UPDATE sessions SET expires_at = now() FROM users WHERE id = user_id AND email = %s",
            (late_email,),
        )
        assert (await client.post("/v1/logout", headers=asha)).status_code == 401


def test_row_security_is_forced_on_every_owner_table(admin: SyncConnection) -> None:
    """Fails when someone adds an owner table and forgets its policy or the OWNER_TABLES list."""
    with_user_id = admin.execute(
        "SELECT table_name FROM information_schema.columns"
        " WHERE table_schema = 'public' AND column_name = 'user_id'"
    )
    forced = admin.execute(
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace"
        " AND relrowsecurity AND relforcerowsecurity"
    )
    assert {row[0] for row in with_user_id} == set(OWNER_TABLES)
    assert {row[0] for row in forced} == set(OWNER_TABLES)


def test_cannot_save_an_event_for_another_owner(
    app_conn: SyncConnection, asha: Owner, bilal: Owner
) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
        with app_conn.transaction():
            act_as(app_conn, bilal)
            app_conn.execute(
                "INSERT INTO events (user_id, captured_at, utc_offset_minutes, sequence, device_id,"
                " event_id, fingerprint, payload) VALUES (%s, now(), 330, 2, %s, 'e-2', %s, 'x')",
                (asha.user, asha.device, b"fingerprint"),
            )


async def test_sign_up_stores_only_hashes(
    app_connection_string: str, admin: SyncConnection
) -> None:
    email = new_email()
    before = datetime.now(UTC)
    async with running_app(app_connection_string) as client:
        reply = await client.post("/v1/signup", json={"email": email, "password": PASSWORD})
    assert reply.status_code == 201
    row = admin.execute(
        "SELECT password_hash, token_hash, expires_at FROM users"
        " JOIN sessions ON user_id = id WHERE email = %s",
        (email,),
    ).fetchone()
    assert row is not None
    password_hash, token_hash, expires_at = row
    assert password_hash.startswith("$argon2id$v=19$m=65536,t=3,p=4$")
    assert token_hash == hashlib.sha256(reply.json()["token"].encode()).digest()
    day = timedelta(hours=24)
    assert before + day <= expires_at <= datetime.now(UTC) + day
