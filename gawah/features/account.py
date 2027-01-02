"""Accounts: sign-up, login, logout, and finding out who sent a request."""

import re
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from gawah import db, security
from gawah.body import json_body
from gawah.errors import ApiError

SESSION_LENGTH = timedelta(hours=24)


def normalise_email(email: str) -> str:
    """Sign-up and login both use this, so Asha@Example.com and asha@example.com are one account."""
    email = email.strip().lower()
    # Only a rough check. isprintable also refuses NUL, which PostgreSQL cannot store.
    if len(email) > 254 or not email.isprintable() or not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
        raise ValueError("not an email address")
    return email


type Email = Annotated[str, AfterValidator(normalise_email)]


class SignUp(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    email: Email
    password: Annotated[str, Field(min_length=8, max_length=128)]


class Login(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    email: Email
    password: Annotated[str, Field(max_length=128)]


@dataclass(frozen=True)
class Session:
    token: str
    expires_at: datetime

    def as_reply(self) -> dict[str, str]:
        return {"token": self.token, "expiresAt": self.expires_at.isoformat()}


@dataclass(frozen=True)
class SignedInOwner:
    user_id: UUID
    erase_epoch: int
    token_hash: bytes


async def start_session(conn: db.Connection, user_id: UUID, now: datetime) -> Session:
    session = Session(security.new_token(), now + SESSION_LENGTH)
    await conn.execute(
        "INSERT INTO sessions (user_id, token_hash, expires_at) VALUES (%s, %s, %s)",
        (user_id, security.hash_token(session.token), session.expires_at),
    )
    return session


async def create_account(pool: db.Pool, email: str, password_hash: str, now: datetime) -> Session:
    user_id = uuid4()
    async with db.new_owner_transaction(pool, user_id) as conn:
        # The app role cannot read users, so no RETURNING and no column after ON CONFLICT.
        # If someone else is signing up with this email, this waits for them to finish.
        created = await conn.execute(
            "INSERT INTO users (id, email, password_hash) VALUES (%s, %s, %s)"
            " ON CONFLICT DO NOTHING",
            (user_id, email, password_hash),
        )
        if created.rowcount == 0:
            raise ApiError(409, "EMAIL_TAKEN", "This email already has an account.")
        await conn.execute("INSERT INTO owner_state (user_id) VALUES (%s)", (user_id,))
        return await start_session(conn, user_id, now)


async def log_in(
    pool: db.Pool, passwords: security.Passwords, email: str, password: str, now: datetime
) -> Session:
    async with pool.connection() as conn:
        found = await (await conn.execute("SELECT * FROM find_login(%s)", (email,))).fetchone()
    user_id, password_hash, erase_epoch = found or (None, None, None)
    # The connection is back in the pool by now, because checking a password is slow.
    if not await passwords.matches(password, password_hash) or user_id is None:
        raise ApiError(401, "INVALID_LOGIN", "Wrong email or password.")
    async with db.owner_transaction(pool, user_id, erase_epoch, while_erasing=True) as conn:
        await conn.execute("DELETE FROM sessions WHERE expires_at <= %s", (now,))
        return await start_session(conn, user_id, now)


async def log_out(pool: db.Pool, owner: SignedInOwner) -> None:
    async with db.owner_transaction(
        pool, owner.user_id, owner.erase_epoch, while_erasing=True
    ) as conn:
        await conn.execute("DELETE FROM sessions WHERE token_hash = %s", (owner.token_hash,))


def require_owner(pool: db.Pool) -> Callable[[Request], Awaitable[SignedInOwner]]:
    """Every owner endpoint depends on this. The owner comes from the token and nowhere else."""

    async def signed_in_owner(request: Request) -> SignedInOwner:
        scheme, _, token = request.headers.get("Authorization", "").partition(" ")
        if scheme.lower() == "bearer":
            token_hash = security.hash_token(token)
            async with pool.connection() as conn:
                found = await (
                    await conn.execute(
                        "SELECT * FROM find_session(%s, %s)", (token_hash, datetime.now(UTC))
                    )
                ).fetchone()
            if found is not None:
                user_id, erase_epoch = found
                return SignedInOwner(user_id, erase_epoch, token_hash)
        raise ApiError(401, "NOT_SIGNED_IN", "Please log in.")

    return signed_in_owner


def routes(pool: db.Pool, passwords: security.Passwords) -> APIRouter:
    router = APIRouter(prefix="/v1")
    signed_in_owner = require_owner(pool)
    email_limit = security.AttemptLimit(most=10)
    address_limit = security.AttemptLimit(most=50)

    def count_address(request: Request, now: datetime) -> None:
        address_limit.count(request.client.host if request.client else "unknown", now)

    @router.post("/signup", status_code=201)
    async def sign_up(
        request: Request, body: SignUp = Depends(json_body(SignUp))
    ) -> dict[str, str]:
        now = datetime.now(UTC)
        count_address(request, now)
        # Hash first. It is slow, and must not hold a database connection meanwhile.
        password_hash = await passwords.hash(body.password)
        return (await create_account(pool, body.email, password_hash, now)).as_reply()

    @router.post("/login")
    async def login(
        request: Request, body: Login = Depends(json_body(Login))
    ) -> dict[str, str]:
        now = datetime.now(UTC)
        # Count before checking the password, or many guesses at once would all get through.
        count_address(request, now)
        email_limit.count(body.email, now)
        session = await log_in(pool, passwords, body.email, body.password, now)
        email_limit.forget(body.email)
        return session.as_reply()

    @router.post("/logout", status_code=204)
    async def logout(owner: SignedInOwner = Depends(signed_in_owner)) -> None:
        await log_out(pool, owner)

    return router
