"""Sign-up, password hashing and tokens."""

import asyncio
import hashlib
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from gawah.errors import ApiError
from gawah.features.account import normalise_email
from gawah.security import Passwords
from tests.conftest import SyncConnection, running_app

PASSWORD = "correct horse battery"


def new_email() -> str:
    return f"{uuid4()}@example.com"


def count_accounts(admin: SyncConnection, email: str) -> tuple[int, int]:
    """How many users have this email, and how many owner_state rows belong to them."""
    row = admin.execute(
        "SELECT count(*), count(owner_state.user_id) FROM users"
        " LEFT JOIN owner_state ON user_id = id WHERE email = %s",
        (email,),
    ).fetchone()
    assert row is not None
    return row[0], row[1]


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
    assert datetime.fromisoformat(reply.json()["expiresAt"]) == expires_at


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
    async with asyncio.timeout(20), running_app(app_connection_string) as client:
        # Different capitals, same account.
        replies = await asyncio.gather(
            client.post("/v1/signup", json={"email": email, "password": PASSWORD}),
            client.post("/v1/signup", json={"email": email.upper(), "password": PASSWORD}),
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
        {"userId": "someone-else"},
    ],
    ids=["no-at", "nul", "long-email", "short", "long-password", "number", "extra-field"],
)
async def test_bad_sign_up_is_refused(
    app_connection_string: str, change: dict[str, object]
) -> None:
    body = {"email": new_email(), "password": PASSWORD} | change
    async with running_app(app_connection_string) as client:
        reply = await client.post("/v1/signup", json=body)
    assert reply.status_code == 422


def test_normalise_email() -> None:
    assert normalise_email(" Asha@Example.com ") == "asha@example.com"


async def test_hashing_does_not_freeze_the_app() -> None:
    hashing = asyncio.create_task(Passwords().hash(PASSWORD))
    turns_for_others = 0
    while not hashing.done():
        await asyncio.sleep(0)
        turns_for_others += 1
    # Without the thread, the whole hash runs in one turn and this stays at 1 or 2.
    assert turns_for_others > 10


async def test_too_many_hashes_at_once() -> None:
    passwords = Passwords(at_once=1, wait_seconds=0.05)
    async with passwords.wait_for_turn():
        with pytest.raises(ApiError, match="BUSY"):
            await passwords.hash(PASSWORD)
    await passwords.hash(PASSWORD)
