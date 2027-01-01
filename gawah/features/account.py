"""Accounts: sign-up."""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter
from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from gawah import db, security
from gawah.errors import ApiError

SESSION_LENGTH = timedelta(hours=24)


def normalise_email(email: str) -> str:
    """Sign-up and login both use this, so Asha@Example.com and asha@example.com are one account."""
    email = email.strip().lower()
    # Only a rough check. isprintable also refuses NUL, which PostgreSQL cannot store.
    if len(email) > 254 or not email.isprintable() or not re.fullmatch(r"[^@\s]+@[^@\s]+", email):
        raise ValueError("not an email address")
    return email


class SignUp(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    email: Annotated[str, AfterValidator(normalise_email)]
    password: Annotated[str, Field(min_length=8, max_length=128)]


@dataclass(frozen=True)
class Session:
    token: str
    expires_at: datetime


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


def routes(pool: db.Pool, passwords: security.Passwords) -> APIRouter:
    router = APIRouter(prefix="/v1")

    @router.post("/signup", status_code=201)
    async def sign_up(body: SignUp) -> dict[str, str]:
        # Hash first. It is slow, and must not hold a database connection meanwhile.
        password_hash = await passwords.hash(body.password)
        session = await create_account(pool, body.email, password_hash, datetime.now(UTC))
        return {"token": session.token, "expiresAt": session.expires_at.isoformat()}

    return router
