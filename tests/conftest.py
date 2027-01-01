"""Shared test setup: a fresh database per run, and two owners, Asha and Bilal."""

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.rows import TupleRow

from gawah import db
from gawah.app import create_app

TEST_DATABASE = "gawah_test"

OWNER_TABLES = [
    "sessions",
    "owner_state",
    "devices",
    "events",
    "memories",
    "memory_sources",
    "answers",
    "answer_citations",
    "entity_links",
    "erase_audit",
]

type SyncConnection = psycopg.Connection[TupleRow]


def admin_connection_string(database: str) -> str:
    return db.connection_string("postgres", db.read_secret("postgres_password"), database)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def database() -> str:
    """Start from an empty test database and run the real migrations on it."""
    connection_details = admin_connection_string("postgres")
    database_name = sql.Identifier(TEST_DATABASE)
    with psycopg.connect(connection_details, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(database_name))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(database_name))
    db.migrate(TEST_DATABASE)
    return TEST_DATABASE


@pytest.fixture(scope="session")
def app_connection_string(database: str) -> str:
    return db.connection_string("app", db.read_secret("app_password"), database)


@pytest.fixture
def admin(database: str) -> Iterator[SyncConnection]:
    """Connected as postgres, only to prepare data and check what was stored."""
    connection_details = admin_connection_string(database)
    with psycopg.connect(connection_details, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(app_connection_string: str) -> Iterator[SyncConnection]:
    """Connected as the app role, like the real app, so row-level security applies."""
    with psycopg.connect(app_connection_string, autocommit=True) as conn:
        yield conn


@asynccontextmanager
async def running_app(connection_details: str) -> AsyncIterator[httpx.AsyncClient]:
    app = create_app(connection_details)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client,
    ):
        yield client


@dataclass(frozen=True)
class Owner:
    """The IDs of one owner who has a single row in every table."""

    user: UUID = field(default_factory=uuid4)
    device: UUID = field(default_factory=uuid4)
    memory: UUID = field(default_factory=uuid4)
    answer: UUID = field(default_factory=uuid4)
    entity: UUID = field(default_factory=uuid4)


def act_as(conn: SyncConnection, owner: Owner) -> None:
    conn.execute("SELECT set_config('app.user_id', %s, true)", (str(owner.user),))


def create_owner(admin: SyncConnection) -> Owner:
    owner = Owner()
    with admin.transaction():
        admin.execute(
            "INSERT INTO users (id, email, password_hash) VALUES (%s, %s, 'not a real hash')",
            (owner.user, f"{owner.user}@example.com"),
        )
        admin.execute(
            "INSERT INTO sessions (user_id, token_hash, expires_at)"
            " VALUES (%s, %s, now() + interval '24 hours')",
            (owner.user, owner.user.bytes),
        )
        admin.execute("INSERT INTO owner_state (user_id) VALUES (%s)", (owner.user,))
        admin.execute(
            "INSERT INTO devices (user_id, id) VALUES (%s, %s)", (owner.user, owner.device)
        )
        row = admin.execute(
            "INSERT INTO events (user_id, captured_at, utc_offset_minutes, sequence, device_id,"
            " event_id, fingerprint, payload)"
            " VALUES (%s, '2026-12-29T18:20:00+05:30', 330, 1, %s, 'e-1', %s, %s) RETURNING id",
            (owner.user, owner.device, b"fingerprint", "I decided to take the job."),
        ).fetchone()
        assert row is not None
        event_pk = row[0]
        admin.execute(
            "INSERT INTO memories (user_id, id, kind) VALUES (%s, %s, 'DECISION')",
            (owner.user, owner.memory),
        )
        admin.execute(
            "INSERT INTO memory_sources (user_id, memory_id, event_pk) VALUES (%s, %s, %s)",
            (owner.user, owner.memory, event_pk),
        )
        admin.execute(
            "INSERT INTO answers (user_id, id) VALUES (%s, %s)", (owner.user, owner.answer)
        )
        admin.execute(
            "INSERT INTO answer_citations (user_id, answer_id, memory_id, event_pk)"
            " VALUES (%s, %s, %s, %s)",
            (owner.user, owner.answer, owner.memory, event_pk),
        )
        admin.execute(
            "INSERT INTO entities (id, key_hmac) VALUES (%s, %s)", (owner.entity, owner.entity.bytes)
        )
        admin.execute(
            "INSERT INTO entity_links (user_id, event_pk, entity_id, label)"
            " VALUES (%s, %s, %s, 'Ravi')",
            (owner.user, event_pk, owner.entity),
        )
        admin.execute(
            "INSERT INTO erase_audit (seq, user_id, erased_at, events, memories, devices, answers,"
            " links, prev_mac, mac)"
            " SELECT coalesce(max(seq), 0) + 1, %s, now(), 0, 0, 0, 0, 0, %s, %s FROM erase_audit",
            (owner.user, owner.user.bytes, owner.memory.bytes),
        )
    return owner


@pytest.fixture
def asha(admin: SyncConnection) -> Owner:
    return create_owner(admin)


@pytest.fixture
def bilal(admin: SyncConnection) -> Owner:
    return create_owner(admin)
