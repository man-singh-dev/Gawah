"""Password hashing and login tokens."""

import asyncio
import hashlib
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from argon2 import PasswordHasher

from gawah.errors import ApiError


class Passwords:
    """Argon2id is slow and uses 64 MiB a time on purpose, so only a few may run at once."""

    def __init__(self, at_once: int = 4, wait_seconds: float = 5) -> None:
        # PasswordHasher uses Argon2id unless told otherwise. memory_cost is in KiB.
        self._hasher = PasswordHasher(time_cost=3, memory_cost=64 * 1024, parallelism=4)
        self._free_places = asyncio.Semaphore(at_once)
        self._wait_seconds = wait_seconds

    @asynccontextmanager
    async def wait_for_turn(self) -> AsyncIterator[None]:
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

    async def hash(self, password: str) -> str:
        async with self.wait_for_turn():
            # In a thread, because hashing here would freeze every other request.
            return await asyncio.to_thread(self._hasher.hash, password)


def new_token() -> str:
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> bytes:
    """Plain SHA-256 is enough here: unlike a password, a random token cannot be guessed."""
    return hashlib.sha256(token.encode()).digest()
