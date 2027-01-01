"""A fresh database for each run, and two owners with one row in every owner table."""

from collections.abc import Iterator
from dataclasses import dataclass, field
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.rows import TupleRow

from gawah import db

TEST_DATABASE = "gawah_test"

type SyncConnection = psycopg.Connection[TupleRow]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(scope="session")
def database() -> str:
    """Rebuild the test database with the real migrations. Returns its name."""
    info = db.conninfo("postgres", db.read_secret("postgres_password"), "postgres")
    name = sql.Identifier(TEST_DATABASE)
    with psycopg.connect(info, autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(name))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(name))
    db.migrate(TEST_DATABASE)
    return TEST_DATABASE


@pytest.fixture(scope="session")
def app_info(database: str) -> str:
    return db.conninfo("app", db.read_secret("app_password"), database)


@pytest.fixture
def admin(database: str) -> Iterator[SyncConnection]:
    """Connects as postgres. Only for preparing data and reading the catalog."""
    info = db.conninfo("postgres", db.read_secret("postgres_password"), database)
    with psycopg.connect(info, autocommit=True) as conn:
        yield conn


@pytest.fixture
def app_conn(app_info: str) -> Iterator[SyncConnection]:
    """Connects as the app role, so row-level security applies."""
    with psycopg.connect(app_info, autocommit=True) as conn:
        yield conn


@dataclass(frozen=True)
class Owner:
    """One owner with one event, one memory and its only source."""

    user: UUID = field(default_factory=uuid4)
    device: UUID = field(default_factory=uuid4)
    memory: UUID = field(default_factory=uuid4)
    answer: UUID = field(default_factory=uuid4)
    entity: UUID = field(default_factory=uuid4)


def act_as(conn: SyncConnection, owner: Owner) -> None:
    conn.execute("SELECT set_config('app.user_id', %s, true)", (str(owner.user),))


def create_owner(admin: SyncConnection) -> Owner:
    o = Owner()
    with admin.transaction():
        admin.execute("INSERT INTO users (id) VALUES (%s)", (o.user,))
        admin.execute("INSERT INTO owner_state (user_id) VALUES (%s)", (o.user,))
        admin.execute("INSERT INTO devices (user_id, id) VALUES (%s, %s)", (o.user, o.device))
        row = admin.execute(
            "INSERT INTO events (user_id, captured_at, utc_offset_minutes, sequence, device_id,"
            " event_id, fingerprint, payload)"
            " VALUES (%s, '2026-12-29T18:20:00+05:30', 330, 1, %s, 'e-1', %s, %s) RETURNING id",
            (o.user, o.device, b"fingerprint", "I decided to take the job."),
        ).fetchone()
        assert row is not None
        event = row[0]
        admin.execute(
            "INSERT INTO memories (user_id, id, kind) VALUES (%s, %s, 'DECISION')",
            (o.user, o.memory),
        )
        admin.execute(
            "INSERT INTO memory_sources (user_id, memory_id, event_pk) VALUES (%s, %s, %s)",
            (o.user, o.memory, event),
        )
        admin.execute("INSERT INTO answers (user_id, id) VALUES (%s, %s)", (o.user, o.answer))
        admin.execute(
            "INSERT INTO answer_citations (user_id, answer_id, memory_id, event_pk)"
            " VALUES (%s, %s, %s, %s)",
            (o.user, o.answer, o.memory, event),
        )
        admin.execute(
            "INSERT INTO entities (id, key_hmac) VALUES (%s, %s)", (o.entity, o.entity.bytes)
        )
        admin.execute(
            "INSERT INTO entity_links (user_id, event_pk, entity_id, label)"
            " VALUES (%s, %s, %s, 'Ravi')",
            (o.user, event, o.entity),
        )
        admin.execute(
            "INSERT INTO erase_audit (seq, user_id, erased_at, events, memories, devices, answers,"
            " links, prev_mac, mac)"
            " SELECT coalesce(max(seq), 0) + 1, %s, now(), 0, 0, 0, 0, 0, %s, %s FROM erase_audit",
            (o.user, o.user.bytes, o.memory.bytes),
        )
    return o


@pytest.fixture
def asha(admin: SyncConnection) -> Owner:
    return create_owner(admin)


@pytest.fixture
def bilal(admin: SyncConnection) -> Owner:
    return create_owner(admin)
