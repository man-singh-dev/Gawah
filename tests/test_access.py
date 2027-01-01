"""Accounts, and what the database refuses whatever the Python code does."""

import asyncio
import hashlib
import json
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import argon2
import httpx
import psycopg
import pytest
from fastapi.routing import iter_route_contexts

from gawah.app import create_app
from gawah.errors import ApiError
from gawah.security import AttemptLimit, Passwords
from tests.conftest import OWNER_TABLES, Owner, SyncConnection, act_as, running_app

PASSWORD = "correct horse battery"


def new_email() -> str:
    return f"{uuid4()}@example.com"


async def sign_up(client: httpx.AsyncClient, email: str) -> dict[str, str]:
    """Creates an account and returns the header that signs its requests in."""
    reply = await client.post("/v1/signup", json={"email": email, "password": PASSWORD})
    assert reply.status_code == 201
    return {"Authorization": f"Bearer {reply.json()['token']}"}


def count_accounts(admin: SyncConnection, email: str) -> tuple[int, int]:
    """How many users have this email, and how many owner_state rows belong to them."""
    row = admin.execute(
        "SELECT count(*), count(owner_state.user_id) FROM users"
        " LEFT JOIN owner_state ON user_id = id WHERE email = %s",
        (email,),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


# Every endpoint must be in one of these. test_tenant_isolation fails if a new one is missing.
OPEN_ENDPOINTS = {("GET", "/health"), ("POST", "/v1/signup"), ("POST", "/v1/login")}
OWNER_ENDPOINTS = {("POST", "/v1/logout")}


async def test_tenant_isolation(app_connection_string: str, admin: SyncConnection) -> None:
    endpoints = {
        (method, route.path)
        for route in iter_route_contexts(create_app(app_connection_string).routes)
        for method in route.methods or ()
    }
    assert endpoints == OPEN_ENDPOINTS | OWNER_ENDPOINTS

    asha_email, bilal_email = new_email(), new_email()
    async with running_app(app_connection_string) as client:
        asha = await sign_up(client, asha_email)
        bilal = await sign_up(client, bilal_email)
        for method, path in OWNER_ENDPOINTS:
            for headers in ({}, {"Authorization": "Bearer wrong"}, {"Authorization": PASSWORD}):
                reply = await client.request(method, path, headers=headers)
                assert (reply.status_code, reply.json()["code"]) == (401, "NOT_SIGNED_IN")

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


async def test_failed_logins_look_the_same(
    app_connection_string: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    hashes_checked: list[str] = []
    real_verify = argon2.PasswordHasher.verify

    def remember_and_verify(
        self: argon2.PasswordHasher, password_hash: str, password: str
    ) -> bool:
        hashes_checked.append(password_hash)
        return real_verify(self, password_hash, password)

    monkeypatch.setattr(argon2.PasswordHasher, "verify", remember_and_verify)
    email = new_email()
    async with running_app(app_connection_string) as client:
        await sign_up(client, email)
        wrong_password = await client.post("/v1/login", json={"email": email, "password": "wrong"})
        unknown_email = await client.post(
            "/v1/login", json={"email": new_email(), "password": PASSWORD}
        )
        right = await client.post("/v1/login", json={"email": email.upper(), "password": PASSWORD})
    assert right.status_code == 200
    assert wrong_password.status_code == unknown_email.status_code == 401
    replies = [wrong_password.json(), unknown_email.json()]
    for reply in replies:
        del reply["requestId"]
    assert replies[0] == replies[1]
    # We compare the work done, not the time, because timing differs between runs.
    work = [password_hash.rsplit("$", 2)[0] for password_hash in hashes_checked]
    assert work == ["$argon2id$v=19$m=65536,t=3,p=4"] * 3


@pytest.mark.parametrize(("same_email", "allowed"), [(True, 10), (False, 50)])
async def test_login_limit(
    app_connection_string: str, monkeypatch: pytest.MonkeyPatch, same_email: bool, allowed: int
) -> None:
    """All guesses arrive together, so counting after the password check would let them through."""
    all_sent = asyncio.Event()

    async def wrong_once_all_are_sent(*_: object) -> bool:
        await all_sent.wait()
        return False

    monkeypatch.setattr(Passwords, "matches", wrong_once_all_are_sent)
    email = new_email()
    async with asyncio.timeout(20), running_app(app_connection_string) as client:

        async def guess() -> httpx.Response:
            body = {"email": email if same_email else new_email(), "password": "wrong"}
            reply = await client.post("/v1/login", json=body)
            # Only a refused guess gets here before the others are let go.
            all_sent.set()
            return reply

        replies = await asyncio.gather(*(guess() for _ in range(allowed + 5)))
    statuses = [reply.status_code for reply in replies]
    assert (statuses.count(401), statuses.count(429)) == (allowed, 5)
    refused = next(reply for reply in replies if reply.status_code == 429)
    assert 0 < int(refused.headers["Retry-After"]) <= 15 * 60

    # The limit ends after 15 minutes.
    now = datetime.now(UTC)
    limit = AttemptLimit(most=1)
    limit.count(email, now)
    with pytest.raises(ApiError, match="TOO_MANY_ATTEMPTS"):
        limit.count(email, now + timedelta(minutes=14))
    limit.count(email, now + timedelta(minutes=15))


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


@pytest.mark.parametrize(
    "statement",
    [
        "SELECT id FROM users",
        "UPDATE users SET email = 'x@example.com'",
        "DELETE FROM users",
        # created_at is not one of the columns sign-up may fill in.
        "INSERT INTO users (id, email, password_hash, created_at)"
        " VALUES (gen_random_uuid(), 'early@example.com', 'x', '2000-01-01')",
        "UPDATE erase_audit SET events = 0",
        "DELETE FROM erase_audit",
        "TRUNCATE erase_audit",
        # Evidence is added or erased, never rewritten.
        "UPDATE events SET payload = 'I never said that.'",
        "UPDATE memory_sources SET memory_id = gen_random_uuid()",
        "UPDATE answer_citations SET memory_id = gen_random_uuid()",
        "UPDATE entity_links SET label = 'x'",
    ],
)
def test_app_role_is_refused(app_conn: SyncConnection, statement: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
        app_conn.execute(statement.encode())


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


async def test_two_sign_ups_with_one_email(
    app_connection_string: str, admin: SyncConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    both_have_hashed = asyncio.Barrier(2)
    real_hash = Passwords.hash

    async def hash_then_wait_for_the_other(self: Passwords, password: str) -> str:
        password_hash = await real_hash(self, password)
        await both_have_hashed.wait()
        return password_hash

    monkeypatch.setattr(Passwords, "hash", hash_then_wait_for_the_other)
    email = new_email()
    same_email = f" {email.upper()} "
    async with asyncio.timeout(20), running_app(app_connection_string) as client:
        replies = await asyncio.gather(
            client.post("/v1/signup", json={"email": email, "password": PASSWORD}),
            client.post("/v1/signup", json={"email": same_email, "password": PASSWORD}),
        )
    assert count_accounts(admin, email) == (1, 1)
    assert sorted(reply.status_code for reply in replies) == [201, 409]
    refused = next(reply for reply in replies if reply.status_code == 409)
    assert refused.json()["code"] == "EMAIL_TAKEN"


async def test_failed_sign_up_leaves_no_user(
    app_connection_string: str, admin: SyncConnection
) -> None:
    email = new_email()
    async with running_app(app_connection_string) as client:
        # Makes the second insert fail, after the user row was already added.
        admin.execute("REVOKE INSERT ON owner_state FROM app")
        try:
            reply = await client.post("/v1/signup", json={"email": email, "password": PASSWORD})
        finally:
            admin.execute("GRANT INSERT ON owner_state TO app")
        assert (reply.status_code, reply.json()["code"]) == (500, "INTERNAL_ERROR")
        assert count_accounts(admin, email) == (0, 0)
        # The email is still free, so trying again works.
        reply = await client.post("/v1/signup", json={"email": email, "password": PASSWORD})
    assert reply.status_code == 201
    assert count_accounts(admin, email) == (1, 1)


@pytest.mark.parametrize(
    "change",
    [
        {"email": "no-at-sign"},
        {"email": "nul\0@example.com"},
        {"email": "a" * 250 + "@example.com"},
        {"password": "7 chars"},
        {"password": "x" * 129},
        {"password": 12345678},
        {"password": "CANARY broken \ud800 letter"},
        {"userId": "CANARY", "CANARY name": "x"},
    ],
    ids=["no-at", "nul", "long-email", "short", "long-password", "number", "surrogate", "extra"],
)
async def test_bad_sign_up_is_refused(
    app_connection_string: str, change: dict[str, object]
) -> None:
    body = {"email": new_email(), "password": PASSWORD} | change
    async with running_app(app_connection_string) as client:
        # json.dumps, because httpx cannot send a broken surrogate itself.
        reply = await client.post("/v1/signup", content=json.dumps(body))
    assert (reply.status_code, reply.json()["code"]) == (422, "INVALID_REQUEST")
    # An unknown field's name is also text the sender typed.
    assert "CANARY" not in reply.text


async def test_hashing_does_not_freeze_the_app() -> None:
    passwords = Passwords(at_once=1, wait_seconds=0.01)
    hashing = asyncio.create_task(passwords.hash(PASSWORD))
    turns_for_others = 0
    while not hashing.done():
        await asyncio.sleep(0)
        turns_for_others += 1
    # Without the thread, the whole hash runs in one turn and this stays at 1 or 2.
    assert turns_for_others > 10

    # Only a few may hash at once. The next one waits, then is told to try again.
    async with passwords.wait_for_turn():
        with pytest.raises(ApiError, match="BUSY"):
            await passwords.hash(PASSWORD)
