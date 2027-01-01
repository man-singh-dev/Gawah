"""Password hashing, login tokens, login limits and request signatures."""

import asyncio
import hashlib
import hmac
import math
import secrets
from collections import Counter
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

from gawah.errors import ApiError


class Turns:
    """Lets a few requests do the same kind of work at once. The rest wait, then get a 503."""

    def __init__(self, at_once: int, wait_seconds: float) -> None:
        self._free_places = asyncio.Semaphore(at_once)
        self._wait_seconds = wait_seconds

    @asynccontextmanager
    async def take(self) -> AsyncIterator[None]:
        try:
            async with asyncio.timeout(self._wait_seconds):
                await self._free_places.acquire()
        except TimeoutError:
            raise ApiError(
                503, "BUSY", "Please try again in a moment.", retryable=True, retry_after=5
            ) from None
        try:
            yield
        finally:
            self._free_places.release()


class Passwords:
    """Argon2id is slow and uses 64 MiB a time on purpose, so only a few may run at once."""

    def __init__(self, at_once: int = 4, wait_seconds: float = 5) -> None:
        # PasswordHasher uses Argon2id unless told otherwise. memory_cost is in KiB.
        self._hasher = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=4)
        self._nobodys_hash = self._hasher.hash(new_token())
        self.turns = Turns(at_once, wait_seconds)

    async def hash(self, password: str) -> str:
        async with self.turns.take():
            # In a thread, because hashing here would freeze every other request.
            return await asyncio.to_thread(self._hasher.hash, password)

    async def matches(self, password: str, password_hash: str | None) -> bool:
        """Pass None for an unknown email. It does the same slow work, so timing gives little away."""
        async with self.turns.take():
            return await asyncio.to_thread(
                self._check, password, password_hash or self._nobodys_hash
            )

    def _check(self, password: str, password_hash: str) -> bool:
        try:
            return self._hasher.verify(password_hash, password)
        except VerifyMismatchError:
            return False


def device_secret(master_key: str, device_id: UUID, version: int) -> str:
    """Worked out when needed and never stored, so a stolen database has no device secrets."""
    return hmac.new(
        bytes.fromhex(master_key), f"{device_id}:{version}".encode(), hashlib.sha256
    ).hexdigest()


def sign_request(
    secret: str, method: str, path: str, device_id: UUID, timestamp: str, body: bytes
) -> str:
    body_hash = hashlib.sha256(body).hexdigest()
    signed_text = f"{method}\n{path}\n{device_id}\n{timestamp}\n{body_hash}"
    return hmac.new(secret.encode(), signed_text.encode(), hashlib.sha256).hexdigest()


class AttemptLimit:
    """Counts attempts per email or address, and starts again from zero every 15 minutes.

    Each process keeps its own counts, so the limit is approximate.
    """

    WINDOW = timedelta(minutes=15)

    def __init__(self, most: int) -> None:
        self._most = most
        self._counts: Counter[str] = Counter()
        self._window_start = datetime.min.replace(tzinfo=UTC)

    def count(self, key: str, now: datetime) -> None:
        if now - self._window_start >= self.WINDOW:
            self._counts.clear()
            self._window_start = now
        if self._counts[key] >= self._most:
            time_left = self._window_start + self.WINDOW - now
            raise ApiError(
                429,
                "TOO_MANY_ATTEMPTS",
                "Too many attempts. Please wait and try again.",
                retryable=True,
                retry_after=math.ceil(time_left.total_seconds()),
            )
        self._counts[key] += 1

    def forget(self, key: str) -> None:
        del self._counts[key]


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    """Plain SHA-256 is enough here: unlike a password, a random token cannot be guessed."""
    return hashlib.sha256(token.encode()).digest()
